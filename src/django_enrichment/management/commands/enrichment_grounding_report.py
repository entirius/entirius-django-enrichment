# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

import json
from argparse import ArgumentTypeError

from django.core.management.base import BaseCommand
from django.db import transaction

from django_enrichment.enums import ProposalStatus
from django_enrichment.models import ContentProposal
from django_enrichment.services import qa_grounding, qa_service


def _positive_int(value: str) -> int:
    try:
        number = int(value)
        if number > 0:
            return number
    except ValueError:
        pass
    raise ArgumentTypeError("must be a positive integer")


def _ids(value: str) -> list[int]:
    return [_positive_int(part) for part in value.split(",")]


class Command(BaseCommand):
    help = "Evaluate current proposal grounding and print one JSON object per proposal."

    def add_arguments(self, parser):
        parser.add_argument("--ids", type=_ids, help="Comma-separated proposal IDs.")
        parser.add_argument("--status", choices=ProposalStatus.values, help="Only report proposals with this status.")
        parser.add_argument("--limit", type=_positive_int, default=100, help="Maximum rows to report (default 100).")

    def handle(self, *args, **options):
        proposals = ContentProposal.objects.order_by("pk")
        if options["ids"] is not None:
            proposals = proposals.filter(pk__in=options["ids"])
        if options["status"] is not None:
            proposals = proposals.filter(status=options["status"])
        with transaction.atomic():
            for proposal in proposals[: options["limit"]].iterator():
                self.stdout.write(json.dumps(_row(proposal)))
            transaction.set_rollback(True)


def _row(proposal: ContentProposal) -> dict:
    decision = qa_service.grounding_decision(proposal, proposal.proposed_value)
    return {
        "id": proposal.pk,
        "subject_ref": proposal.subject_ref,
        "target_module": proposal.target_module,
        "field": qa_grounding.field_of(proposal),
        "proposed": proposal.proposed_value,
        "verdict": decision.verdict,
        "unmatched": [claim.label for claim in decision.unmatched],
        "evidence_count": decision.evidence_count,
    }
