# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.helpers import ActionForm

from django_enrichment.models import ContentProposal
from django_enrichment.services import proposal_service


class ProposalActionForm(ActionForm):
    override_reason = forms.CharField(label="Grounding override reason", required=False, max_length=500)


@admin.register(ContentProposal)
class ContentProposalAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "subject_label",
        "target_module",
        "target_kind",
        "subject_ref",
        "status",
        "confidence",
        "batch_id",
        "created_at",
    )
    list_filter = ("status", "target_module", "target_kind")
    search_fields = ("subject_ref", "subject_label", "batch_id", "external_ref")
    readonly_fields = ("locator_hash", "override_reason", "override_by", "override_at", "created_at", "modified_at")
    raw_id_fields = ("task", "reviewed_by")
    actions = ("accept_selected",)
    action_form = ProposalActionForm

    @admin.action(description="Accept selected proposals", permissions=["change"])
    def accept_selected(self, request, queryset):
        reason = request.POST.get("override_reason")
        for proposal in queryset.iterator():
            try:
                proposal_service.accept(proposal, user=request.user, override_reason=reason)
            except ValueError as exc:
                self.message_user(request, f"Proposal {proposal.pk}: {exc}", level=messages.ERROR)
