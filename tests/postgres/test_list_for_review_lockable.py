# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

import pytest
from django.db import connection, transaction

from django_enrichment.models import ContentProposal
from django_enrichment.services import proposal_service


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_list_for_review_supports_row_locks(admin_user):
    assert connection.vendor == "postgresql"
    with_override = ContentProposal.objects.create(
        target_module="pim", target_kind="description", subject_ref="with-override", override_by=admin_user
    )
    without_override = ContentProposal.objects.create(
        target_module="pim", target_kind="description", subject_ref="without-override"
    )
    expected_ids = {with_override.pk, without_override.pk}

    with transaction.atomic():
        proposals = list(proposal_service.list_for_review(module="pim").filter(pk__in=expected_ids).select_for_update())

    assert {proposal.pk for proposal in proposals} == expected_ids
