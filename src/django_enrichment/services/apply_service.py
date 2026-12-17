# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Apply service — the bus's single write choke point (module-agnostic, drift-aware).

`apply` routes by `proposal.target_module` to the registered adapter's `apply()` — there is no
`if target_module == "pim"` anywhere. The drift contract (D2) lives here:

- `pending` proposal: re-read the live value; if it diverged from `current_snapshot`, mark the
  proposal `drifted` and DO NOT write (the CMS re-confirm view, etap-06, asks the operator).
- `drifted` proposal being accepted: the operator has re-confirmed, so refresh `current_snapshot`
  to the live value and write.

The adapter's `apply()` body for PIM lands in `django-pim` (etap-04). Until then the test fake
implements it in memory, so drift + apply are fully exercised at this stage.
"""

import logging

from django.contrib.auth.models import AbstractBaseUser
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.utils import timezone

from django_enrichment.adapters import get_adapter
from django_enrichment.enums import ApplyMode, ProposalStatus
from django_enrichment.models import ContentProposal
from django_enrichment.services import proposal_scope, qa_grounding, qa_service, staging_store

_logger = logging.getLogger("process")

_ARTIFACT_KIND = "artifact"
_APPLYABLE_STATUSES = frozenset({ProposalStatus.PENDING.value, ProposalStatus.DRIFTED.value})


def _target_missing_error(proposal: ContentProposal) -> ValueError:
    """Adapter could not locate the proposal's target (deleted SKU / channel).

    Any adapter resolves the target by `subject_ref` + `target_locator` and raises Django's
    `ObjectDoesNotExist` (e.g. `Channel.DoesNotExist`) when it is gone. That is a normal operator
    situation — the SKU or channel was removed after the proposal was created — NOT a server fault,
    so the bus turns it into a readable `ValueError` (→ 400 via `raise_as_drf`) instead of letting
    the bare `DoesNotExist` surface as a 500.
    """
    channel = (proposal.target_locator or {}).get("channel")
    where = f"channel {channel!r}" if channel else "the target module"
    return ValueError(
        f"Cannot apply: SKU {proposal.subject_ref!r} on {where} no longer exists in "
        f"{proposal.target_module!r} (it may have been deleted) — nothing was written."
    )


def _result_ref(outcome: object) -> str:
    """`adapter.apply` may return `{"subject_ref"}` — the subject it created (contract A4 § 6) — or `{"ref"}`, another
    object it created (the gallery link of an added picture)."""
    if not isinstance(outcome, dict):
        return ""
    return str(outcome.get("subject_ref") or outcome.get("ref") or "")


def apply_modes(proposal: ContentProposal) -> list[str]:
    """The ways the target module can apply this proposal (`["add", "replace"]`), from the adapter's optional
    `apply_modes(*, target_kind, target_locator)`; `[]` = no choice (one fixed way)."""
    try:
        offered = getattr(get_adapter(proposal.target_module), "apply_modes", None)
    except ValueError:
        return []
    if offered is None:
        return []
    modes = offered(target_kind=proposal.target_kind, target_locator=proposal.target_locator)
    return [mode for mode in modes if mode in ApplyMode.values]


def _chosen_mode(proposal: ContentProposal, mode: str | None) -> str:
    """The mode stored on the proposal: the request's (default `add`) when the adapter offers a choice, else blank.

    Raises `ValueError` for a mode the adapter does not offer — `replace` is never silently turned into `add`."""
    modes = apply_modes(proposal)
    chosen = mode or ApplyMode.ADD.value
    if not modes and chosen == ApplyMode.ADD.value:
        return ""
    if chosen not in modes:
        raise ValueError(f"this proposal cannot be applied as {chosen!r} (offered: {modes or ['add']})")
    return chosen


class GroundingOverrideRequired(ValueError):
    """Manual acceptance needs an operator's reason for proceeding without exact evidence."""


def apply(
    proposal: ContentProposal,
    *,
    user: AbstractBaseUser | None = None,
    mode: str | None = None,
    automated: bool = False,
    override_reason: str | None = None,
) -> ContentProposal:
    """Recheck grounding under lock, then drift-check and write through the source adapter."""
    from django_enrichment.services import workflow_service

    if proposal.status not in _APPLYABLE_STATUSES:
        raise ValueError(f"cannot apply proposal in status {proposal.status!r}")
    with transaction.atomic():
        workflow_service.guard_apply(proposal)  # Run first, then proposal, as in workflow cancellation.
        current = _lock_for_apply(proposal, automated)
        override = _grounding_policy(current, user, automated, override_reason)
        if not isinstance(override, ValueError):
            result = _apply_value(current, user, mode)
            if override and result.status == ProposalStatus.APPLIED.value:
                _record_override(result, user, override)
            if result is not proposal:
                proposal.refresh_from_db()
    if isinstance(override, ValueError):
        raise override  # Commit refreshed QA warnings even when the adapter write was refused.
    if result.status == ProposalStatus.APPLIED.value:
        _clean_staging(result)
    return proposal


def _lock_for_apply(proposal: ContentProposal, automated: bool) -> ContentProposal:
    locked = ContentProposal.objects.select_for_update().get(pk=proposal.pk)
    if locked.status != proposal.status:
        raise ValueError(f"proposal changed meanwhile: it is {locked.status} now")
    target_fields = ("target_module", "target_kind", "subject_ref", "target_locator")
    if any(getattr(locked, field) != getattr(proposal, field) for field in target_fields):
        raise ValueError("proposal target changed meanwhile")
    if qa_grounding.enabled(locked):
        return locked
    if automated and locked.proposed_value != proposal.proposed_value:
        raise ValueError("proposal changed while preparing automated apply")
    return proposal


def _grounding_policy(
    proposal: ContentProposal, user: AbstractBaseUser | None, automated: bool, override_reason: str | None
) -> str | ValueError | None:
    decision = qa_service.grounding_decision(proposal, proposal.proposed_value)
    if decision.verdict == "not_enabled":
        return None
    grounding_mode = qa_grounding.mode()
    _log_grounding(proposal, decision, grounding_mode, automated, user)
    qa_service.write_locked_warnings(proposal, qa_service.check(proposal, proposal.proposed_value, decision=decision))
    reason = "" if automated else (override_reason or "").strip()
    if len(reason) > 500:
        return ValueError("The grounding override reason must be at most 500 characters.")
    if decision.verdict == qa_grounding.NO_EVIDENCE and grounding_mode == "enforce":
        if automated:
            return ValueError("This proposal has no exact-variant source evidence. Review it manually.")
        if not reason:
            return GroundingOverrideRequired(
                "An override reason is required to apply without exact-variant source evidence."
            )
    if reason and (grounding_mode == "report" or decision.verdict == qa_grounding.NO_EVIDENCE):
        return reason
    return None


def _record_override(proposal: ContentProposal, user: AbstractBaseUser | None, reason: str) -> None:
    proposal.override_reason, proposal.override_by, proposal.override_at = reason, user, timezone.now()
    proposal.save(update_fields=["override_reason", "override_by", "override_at", "modified_at"])


def _log_grounding(proposal, decision, mode, automated, user) -> None:
    event = {
        "proposal_id": proposal.pk,
        "target_module": proposal.target_module,
        "subject_ref": proposal.subject_ref,
        "channel": proposal_scope.channel_of(proposal),
        "field": qa_grounding.field_of(proposal),
        "unmatched": [claim.label for claim in decision.unmatched],
        "verdict": decision.verdict,
        "mode": mode,
        "automated": automated,
        "user_id": getattr(user, "pk", None),
    }
    _logger.info("enrichment grounding decision %s", event, extra={"grounding_decision": event})


def _read_current(adapter, proposal: ContentProposal) -> dict:
    try:
        return adapter.read_current(
            subject_ref=proposal.subject_ref, target_kind=proposal.target_kind, target_locator=proposal.target_locator
        )
    except ObjectDoesNotExist as exc:
        raise _target_missing_error(proposal) from exc


def _apply_value(proposal: ContentProposal, user: AbstractBaseUser | None, mode: str | None) -> ContentProposal:
    from django_enrichment.services import proposal_service, workflow_service

    chosen_mode = _chosen_mode(proposal, mode)
    adapter = get_adapter(proposal.target_module)
    live = _read_current(adapter, proposal)
    if proposal.status == ProposalStatus.PENDING.value and live != proposal.current_snapshot:
        proposal.current_snapshot = live
        proposal.save(update_fields=["current_snapshot", "modified_at"])
        return proposal_service.transition_status(proposal, ProposalStatus.DRIFTED.value, user=user)
    if proposal.status == ProposalStatus.DRIFTED.value:
        proposal.current_snapshot = live
        proposal.save(update_fields=["current_snapshot", "modified_at"])
    proposal.apply_mode = chosen_mode
    _write_value(adapter, proposal)
    result = proposal_service.transition_status(proposal, ProposalStatus.APPLIED.value, user=user)
    workflow_service.on_proposal_applied(result)
    return result


def _write_value(adapter, proposal: ContentProposal) -> None:
    try:
        proposal.result_ref = _result_ref(adapter.apply(proposal))
    except ObjectDoesNotExist as exc:
        raise _target_missing_error(proposal) from exc
    # The post-write adapter value is the undo anchor, including when a media value becomes a digest.
    proposal.applied_snapshot = _read_current(adapter, proposal)
    proposal.save(update_fields=["applied_snapshot", "result_ref", "apply_mode", "modified_at"])


def _clean_staging(proposal: ContentProposal) -> None:
    # An artifact bundle is read by a later step and stays until the prune. Everything else is
    # safe to delete here, after the write, since the displaced source object is the undo anchor.
    if not proposal.staged_file or proposal.target_kind == _ARTIFACT_KIND:
        return
    try:
        staging_store.delete(proposal.staged_file)
    except Exception:  # noqa: BLE001 — staged cleanup must never fail a committed apply
        _logger.exception("staged-file cleanup failed for proposal %s", proposal.pk)
