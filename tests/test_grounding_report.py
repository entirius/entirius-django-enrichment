# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

import json
from io import StringIO

import pytest
from django.core.management import call_command

from django_enrichment.models import ContentProposal
from django_enrichment.services import proposal_service
from tests.test_typed_grounding import grounding_provider as grounding_provider
from tests.test_typed_grounding import intake, source_for


def source_that_writes(proposal):
    ContentProposal.objects.filter(pk=proposal.pk).update(subject_label="Provider side effect")
    return source_for(proposal)


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_grounding_report_filters_and_rolls_back_provider_writes(settings):
    supported = intake("EXACT", {"value": 48}, feature_idx="battery_voltage")
    unsupported = intake("EXACT", {"value": 60}, feature_idx="other")
    rejected = intake("WRONG_UNIT", {"value": 60}, feature_idx="battery_voltage")
    proposal_service.reject(rejected, "Not applicable")
    settings.ENRICHMENT_GROUNDING_SOURCES = {"pim": f"{__name__}.source_that_writes"}
    before = list(ContentProposal.objects.order_by("pk").values())
    revisions_before = list(supported.revisions.model.objects.order_by("pk").values())

    output = StringIO()
    ids = ",".join(str(proposal.pk) for proposal in (supported, unsupported, rejected))
    call_command("enrichment_grounding_report", "--ids", ids, "--status", "pending", "--limit", "2", stdout=output)
    assert [json.loads(line) for line in output.getvalue().splitlines()] == [
        {
            "id": supported.pk,
            "subject_ref": "EXACT",
            "target_module": "pim",
            "field": "battery_voltage",
            "proposed": {"value": 48},
            "verdict": "grounded",
            "unmatched": [],
            "evidence_count": 1,
        },
        {
            "id": unsupported.pk,
            "subject_ref": "EXACT",
            "target_module": "pim",
            "field": "other",
            "proposed": {"value": 60},
            "verdict": "NO_EVIDENCE",
            "unmatched": ["60"],
            "evidence_count": 1,
        },
    ]
    assert list(ContentProposal.objects.order_by("pk").values()) == before
    assert list(supported.revisions.model.objects.order_by("pk").values()) == revisions_before

    settings.ENRICHMENT_GROUNDING_SOURCES = {}
    output = StringIO()
    call_command("enrichment_grounding_report", "--limit", "1", stdout=output)
    row = json.loads(output.getvalue())
    assert row["id"] == supported.pk
    assert row["verdict"] == "not_enabled"
    assert row["evidence_count"] == 0
