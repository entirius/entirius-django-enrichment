# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

import pytest
from django.contrib import admin
from django.urls import path

from django_enrichment.models import ContentProposal
from django_enrichment.services import proposal_service, qa_service
from tests.test_typed_grounding import grounding_provider as grounding_provider
from tests.test_typed_grounding import intake

urlpatterns = [path("admin/", admin.site.urls)]


def _missing_numeric_claim():
    return intake("EXACT", {"value": 60}, feature_idx="battery_voltage")


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_automated_apply_refuses_even_with_an_override_reason(admin_user):
    from django_enrichment.services.apply_service import apply

    proposal = _missing_numeric_claim()
    with pytest.raises(ValueError, match="source evidence"):
        apply(proposal, user=admin_user, automated=True, override_reason="Manufacturer confirmed")
    proposal.refresh_from_db()
    assert proposal.status == "pending"
    assert proposal.override_reason is None


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_apply_rechecks_locked_numeric_value_with_empty_warnings():
    from django_enrichment.services.apply_service import apply

    proposal = intake("EXACT", {"value": 48}, feature_idx="battery_voltage")
    ContentProposal.objects.filter(pk=proposal.pk).update(proposed_value={"value": 60}, warnings=[])
    with pytest.raises(ValueError, match="source evidence"):
        apply(proposal, automated=True)
    proposal.refresh_from_db()
    assert proposal.status == "pending"
    assert qa_service.has_no_evidence(proposal.warnings)


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_explicit_id_apply_many_rechecks_numeric_field():
    proposal = _missing_numeric_claim()
    ContentProposal.objects.filter(pk=proposal.pk).update(warnings=[])
    assert proposal_service.apply_many([proposal.pk]) == {"applied": [], "drifted": [], "failed": [proposal.pk]}
    proposal.refresh_from_db()
    assert qa_service.has_no_evidence(proposal.warnings)


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_fresh_grounding_overrules_stale_negative_warning():
    from django_enrichment.services.apply_service import apply

    proposal = _missing_numeric_claim()
    ContentProposal.objects.filter(pk=proposal.pk).update(proposed_value={"value": 48})
    result = apply(proposal, automated=True)
    assert result.status == "applied"
    assert not qa_service.has_no_evidence(result.warnings)


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
@pytest.mark.parametrize("reason", [None, "", "   "])
def test_manual_apply_requires_reason_after_stale_warnings(reason, admin_user):
    from django_enrichment.services import apply_service

    proposal = _missing_numeric_claim()
    ContentProposal.objects.filter(pk=proposal.pk).update(warnings=[])
    with pytest.raises(ValueError, match="override reason") as exc:
        apply_service.apply(proposal, user=admin_user, override_reason=reason)
    assert type(exc.value).__name__ == "GroundingOverrideRequired"
    proposal.refresh_from_db()
    assert qa_service.has_no_evidence(proposal.warnings)
    assert proposal.warnings == proposal.revisions.get().warnings
    assert proposal.status == "pending"


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_external_ref_replay_refreshes_existing_value_warnings():
    proposal = intake("EXACT", {"value": 48}, feature_idx="battery_voltage", external_ref="worker:replay")
    proposal = proposal_service.reject(proposal, "Reviewed already")
    original_modified_at = proposal.modified_at
    revision_modified_at = proposal.revisions.get().modified_at
    ContentProposal.objects.filter(pk=proposal.pk).update(proposed_value={"value": 60})
    replay = intake("EXACT", {"value": 48}, feature_idx="battery_voltage", external_ref="worker:replay")
    assert replay.pk == proposal.pk
    assert replay.status == "rejected"
    assert replay.modified_at == original_modified_at
    assert replay.revisions.get().modified_at == revision_modified_at
    assert replay.proposed_value == {"value": 60}
    assert qa_service.has_no_evidence(replay.warnings)
    assert replay.warnings == replay.revisions.get().warnings


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_report_mode_applies_and_logs_each_unmatched_claim(settings, caplog, admin_user):
    from django_enrichment.services.apply_service import apply

    settings.ENRICHMENT_GROUNDING_MODE = "report"
    proposal = intake("EXACT", {"text": "60 V and 25 Ah"})
    with caplog.at_level("INFO", logger="process"):
        assert apply(proposal, user=admin_user, automated=True).status == "applied"
    proposal.refresh_from_db()
    assert qa_service.has_no_evidence(proposal.warnings)
    record = next(record for record in caplog.records if record.msg == "enrichment grounding decision %s")
    assert record.grounding_decision == {
        "proposal_id": proposal.pk,
        "subject_ref": "EXACT",
        "target_module": "pim",
        "channel": "default",
        "field": "battery_config",
        "unmatched": ["60 V", "25 Ah"],
        "verdict": "NO_EVIDENCE",
        "mode": "report",
        "automated": True,
        "user_id": admin_user.pk,
    }


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_report_is_the_default_mode(settings, admin_user):
    """A host that configures sources but no mode is not blocked: enforce is opt-in."""
    del settings.ENRICHMENT_GROUNDING_MODE
    proposal = _missing_numeric_claim()
    assert proposal_service.accept(proposal, user=admin_user).status == "applied"
    proposal.refresh_from_db()
    assert qa_service.has_no_evidence(proposal.warnings)
    assert proposal.override_reason in (None, "")


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_report_mode_bulk_includes_warned_proposals(settings, admin_user):
    settings.ENRICHMENT_GROUNDING_MODE = "report"
    proposal = _missing_numeric_claim()
    assert proposal_service.bulk_accept({"module": "pim"}, user=admin_user)["applied"] == [proposal.pk]


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
@pytest.mark.parametrize("mode", ["enforce", "report"])
def test_accept_api_audits_trimmed_reason(mode, settings, admin_client, admin_user, regular_user):
    settings.ENRICHMENT_GROUNDING_MODE = mode
    proposal = _missing_numeric_claim()
    detail_url = f"/api/enrichment/v2/admin/proposals/{proposal.pk}/"
    url = f"{detail_url}accept/"
    assert admin_client.post(url, {"override_reason": "x" * 501}, format="json").status_code == 400
    response = admin_client.post(
        url,
        {"override_reason": "  Manufacturer confirmed  ", "override_by": regular_user.get_username()},
        format="json",
    )
    assert response.status_code == 200
    assert response.json()["override_reason"] == "Manufacturer confirmed"
    assert response.json()["override_by_id"] == admin_user.pk
    assert response.json()["override_at"]
    proposal.refresh_from_db()
    assert proposal.override_reason == "Manufacturer confirmed"
    assert proposal.override_by == admin_user
    assert proposal.override_at is not None
    username = admin_user.get_username()
    assert response.json()["override_by"] == username
    detail = admin_client.get(detail_url)
    assert detail.status_code == 200
    assert detail.json()["override_by"] == username
    listing = admin_client.get("/api/enrichment/v2/admin/proposals/", {"status": "applied"})
    assert listing.status_code == 200
    assert [(item["id"], item["override_by"]) for item in listing.json()["results"]] == [(proposal.pk, username)]


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_proposal_list_serializes_override_authors_in_page_query(admin_client, admin_user, django_assert_num_queries):
    from django_enrichment.services.apply_service import apply

    overridden = apply(_missing_numeric_claim(), user=admin_user, override_reason="Manufacturer confirmed")
    plain = intake("EXACT", {"value": 48}, feature_idx="battery_voltage")

    # Pagination issues one count query and one page query, including the override authors.
    with django_assert_num_queries(2):
        response = admin_client.get("/api/enrichment/v2/admin/proposals/", {"status": "all"})

    assert response.status_code == 200
    assert {item["id"]: item["override_by"] for item in response.json()["results"]} == {
        overridden.pk: admin_user.get_username(),
        plain.pk: None,
    }


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_proposal_api_override_by_is_null_without_override(admin_client):
    proposal = intake("EXACT", {"value": 48}, feature_idx="battery_voltage")
    detail_url = f"/api/enrichment/v2/admin/proposals/{proposal.pk}/"
    pending = admin_client.get(detail_url)
    assert pending.status_code == 200
    accepted = admin_client.post(f"{detail_url}accept/", {"override_by": "forged"}, format="json")
    assert accepted.status_code == 200
    proposal.refresh_from_db()
    assert proposal.override_by_id is None
    assert pending.json()["override_by"] is None
    assert accepted.json()["override_by"] is None


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_admin_accept_action_requires_and_records_reason(client, admin_user, settings):
    from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
    from django.urls import reverse

    settings.ROOT_URLCONF = __name__
    admin_user.is_superuser = True
    admin_user.save(update_fields=["is_superuser"])
    client.force_login(admin_user)
    proposal = _missing_numeric_claim()
    url = reverse("admin:django_enrichment_contentproposal_changelist")
    body = {"action": "accept_selected", ACTION_CHECKBOX_NAME: str(proposal.pk), "index": "0"}
    assert client.post(url, body).status_code == 302
    proposal.refresh_from_db()
    assert proposal.status == "pending"
    assert client.post(url, {**body, "override_reason": "  Manufacturer confirmed  "}).status_code == 302
    proposal.refresh_from_db()
    assert proposal.status == "applied"
    assert proposal.override_reason == "Manufacturer confirmed"
    assert proposal.override_by == admin_user
