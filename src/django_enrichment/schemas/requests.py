# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Pydantic request schemas for the enrichment admin API (etap-05).

Validation happens at the API boundary; the service layer owns business rules (scope_spec
validity, state-machine edges). These schemas keep the wire contract explicit and feed the
OpenAPI schema via drf-spectacular.
"""

import json
import uuid
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StrictBool, StringConstraints, field_validator


class TaskSpawnRequest(BaseModel):
    """`POST /tasks/` — spawn a typed work order. `scope_spec` is opaque to the bus but the
    service validates `mode` + `module` (the adapter key)."""

    type: str = Field(
        "", max_length=64, description="Task type; blank when `template` is given", examples=["pim.writer"]
    )
    scope_spec: dict = Field(examples=[{"mode": "list", "module": "pim", "channel": "default", "refs": ["SKU-1"]}])
    params: dict = Field(default_factory=dict, examples=[{"channel": "default", "languages": ["*"]}])
    batch_key: str = Field("", max_length=128, description="Analyzer coalescing key (find-or-append)")
    template: str = Field(
        "", max_length=64, description="Template key: sets `type`, presets params and rules", examples=["meta"]
    )
    lane: Literal["now", "queue"] | None = Field(
        None,
        description="`now` = run now (interactive lane, capped), `queue` = the queue; omitted = by size "
        "(one subject → now, more → queue)",
        examples=["now"],
    )


class TaskCSVImportRequest(BaseModel):
    """`POST /tasks/import-csv/` — multipart CSV import (etap-11).

    The CSV arrives as the multipart `file` part (handled in the view); these are the metadata form
    fields. One file = one channel + one language. The task work-type is NOT here — it comes from the
    CSV's `type` column (rows grouped by it → N tasks). In multipart `params` arrives as a string, so
    a `before` validator parses it (mirrors `ProposalMediaIntakeRequest`)."""

    module: str = Field("pim", min_length=1, max_length=32, examples=["pim"])
    channel: str = Field(min_length=1, max_length=128, examples=["default"])
    language: str = Field(min_length=1, max_length=8, examples=["pl"])
    params: dict = Field(default_factory=dict)

    @field_validator("params", mode="before")
    @classmethod
    def _parse_json(cls, v):
        if isinstance(v, str):
            if not v:
                return {}
            try:
                return json.loads(v)
            except json.JSONDecodeError as exc:
                raise ValueError(f"params must be valid JSON: {exc}") from exc
        return v


class TaskUpdateRequest(BaseModel):
    """`PATCH /tasks/{id}/` — drive the task state machine (e.g. in_progress, done, cancelled)."""

    status: str = Field(examples=["in_progress", "done"])


# DoS guard on the opaque proposal body: a single product field (description, SEO copy) is far
# smaller than this. JSONField itself is unbounded, so the cap lives here at the API boundary.
_MAX_PROPOSED_VALUE_BYTES = 65536  # 64 KiB


def _check_proposed_value_size(v: dict) -> dict:
    if len(json.dumps(v, ensure_ascii=False).encode("utf-8")) > _MAX_PROPOSED_VALUE_BYTES:
        raise ValueError(f"proposed_value exceeds the {_MAX_PROPOSED_VALUE_BYTES}-byte limit")
    return v


class ProposalIntakeRequest(BaseModel):
    """`POST /proposals/` — a worker submits one proposal. Idempotent on `external_ref`."""

    target_module: str = Field(min_length=1, max_length=32, examples=["pim"])
    subject_ref: str = Field(min_length=1, max_length=255, examples=["SKU-1"])
    target_kind: str = Field(min_length=1, max_length=64, examples=["attribute_value"])
    target_locator: dict = Field(examples=[{"channel": "default", "language": "pl", "feature_idx": "description"}])
    proposed_value: dict = Field(examples=[{"text": "A better description."}])
    task_id: int | None = Field(None, description="Owning task; links progress counts")
    target_type: str = Field("", max_length=64)
    subject_label: str = Field("", max_length=512, description="Denormalised label for the review queue")
    subject_url: str = Field("", max_length=2048, description="Denormalised deep-link to the source editor")
    source: str = Field("", max_length=128, examples=["n8n:describe-v2"])
    confidence: Decimal | None = Field(None, ge=0, le=1, examples=["0.900"])
    batch_id: str = Field("", max_length=128)
    external_ref: str = Field("", max_length=255, description="Worker execution id — intake idempotency key")
    # `staged_file` is intentionally NOT accepted here — media goes through `upload-media/`, which
    # stages the binary itself. A client-settable ref would let a text proposal point at an arbitrary
    # staged file (security review etap-08).

    @field_validator("proposed_value")
    @classmethod
    def _cap_proposed_value_size(cls, v: dict) -> dict:
        return _check_proposed_value_size(v)


class ProposalUpdateRequest(BaseModel):
    """`PATCH /proposals/{id}/` — the operator edits a pending proposal's value before accepting it."""

    proposed_value: dict = Field(description="Replacement value (opaque to the bus)", examples=[{"text": "Edited."}])

    @field_validator("proposed_value")
    @classmethod
    def _cap_proposed_value_size(cls, v: dict) -> dict:
        return _check_proposed_value_size(v)


class ProposalMediaIntakeRequest(BaseModel):
    """`POST /proposals/upload-media/` — multipart media intake (etap-08).

    The binary arrives as the multipart `file` part (handled in the view); these are the metadata
    form fields. `target_kind` is fixed to `"picture"` by the service. In multipart the JSON-typed
    fields (`target_locator`, `proposed_value`) arrive as strings, so a `before` validator parses
    them. `proposed_value` carries `{"op": "replace_main", "alt_t9n": {...}}` — `alt_t9n` optional.
    """

    target_module: str = Field("pim", min_length=1, max_length=32, examples=["pim"])
    subject_ref: str = Field(min_length=1, max_length=255, examples=["SKU-1"])
    target_locator: dict = Field(examples=[{"channel": "default"}])
    proposed_value: dict = Field(default_factory=lambda: {"op": "replace_main"})
    task_id: int | None = None
    target_type: str = Field("", max_length=64)
    subject_label: str = Field("", max_length=512)
    subject_url: str = Field("", max_length=2048)
    source: str = Field("", max_length=128, examples=["n8n:comfyui-v1"])
    confidence: Decimal | None = Field(None, ge=0, le=1)
    batch_id: str = Field("", max_length=128)
    external_ref: str = Field("", max_length=255)

    @field_validator("target_locator", "proposed_value", mode="before")
    @classmethod
    def _parse_json(cls, v):
        if isinstance(v, str):
            try:
                return json.loads(v)
            except json.JSONDecodeError as exc:
                raise ValueError(f"must be valid JSON: {exc}") from exc
        return v


class ProposalAcceptRequest(BaseModel):
    """`POST /proposals/{id}/accept/` — the body is optional."""

    mode: Literal["add", "replace"] | None = Field(
        None,
        description="Media: add next to the original or replace it; only a mode in the proposal's `apply_modes` "
        "is accepted. Blank = add",
        examples=["add"],
    )
    override_reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = Field(
        None, description="Required in enforce mode to accept a proposal without exact-variant source evidence."
    )


class RejectRequest(BaseModel):
    """`POST /proposals/{id}/reject/`."""

    reason: str = Field("", max_length=512)


class BulkAcceptRequest(BaseModel):
    """`POST /proposals/bulk-accept/` — filters select the PENDING set to apply (async).

    Field names mirror the `GET /proposals/` query params so a client can copy filters verbatim;
    `to_filters` maps `target_module` → the service's `module` kwarg.
    """

    target_module: str | None = None
    target_kind: str | None = None
    batch_id: str | None = None
    source: str | None = None
    confidence_min: Decimal | None = Field(None, ge=0, le=1)
    search: str | None = None

    def _filters(self, *, exclude: set[str]) -> dict:
        data = self.model_dump(exclude_none=True, exclude=exclude)
        if "target_module" in data:
            data["module"] = data.pop("target_module")  # list_for_review kwarg name
        return data

    def to_filters(self) -> dict:
        """Filters for `list_for_review` — unset keys dropped so service defaults apply."""
        return self._filters(exclude=set())


class BulkRejectRequest(BulkAcceptRequest):
    """`POST /proposals/bulk-reject/` — same filter set plus a reason."""

    reason: str = Field("", max_length=512)

    def to_filters(self) -> dict:
        return self._filters(exclude={"reason"})


class BulkUndoRequest(BulkAcceptRequest):
    """`POST /proposals/bulk-undo/` — the filter set selecting the APPLIED proposals to revert (etap-09).

    Same fields as bulk-accept so a client copies filters verbatim; the service scopes to `applied`.
    """


class SpawnRuleCreateRequest(BaseModel):
    """`POST /spawn-rules/` — operator config mapping a module quality check to a work-type
    (etap-13). `check_key` is NOT validated against the module here (decoupling) — an unknown key
    fails loud at resolve time, inside the adapter."""

    key: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$", examples=["desc-pl"])
    module: str = Field("pim", min_length=1, max_length=32, examples=["pim"])
    check_key: str = Field(min_length=1, max_length=64, examples=["pl-description"])
    params: dict = Field(default_factory=dict, description="Forwarded to find_gaps (reserved)")
    scope: dict = Field(default_factory=dict, examples=[{"channel": "default", "language": "pl"}])
    task_type: str = Field(min_length=1, max_length=64, examples=["fix-attribute"])
    task_params: dict = Field(default_factory=dict, examples=[{"feature": "description"}])
    limit: int | None = Field(None, ge=1, description="Max targets per task (null = module default)")
    cooldown_days: int | None = Field(None, ge=0, description="Rejected/applied cooldown (null = module default)")
    auto: bool = Field(False, description="Spawn automatically via the gap_autospawn beat")
    active: bool = True


class SpawnRuleUpdateRequest(BaseModel):
    """`PATCH /spawn-rules/{key}/` — all fields optional; `key` is immutable (not present here)."""

    module: str | None = Field(None, min_length=1, max_length=32)
    check_key: str | None = Field(None, min_length=1, max_length=64)
    params: dict | None = None
    scope: dict | None = None
    task_type: str | None = Field(None, min_length=1, max_length=64)
    task_params: dict | None = None
    limit: int | None = Field(None, ge=1)
    cooldown_days: int | None = Field(None, ge=0)
    auto: bool | None = None
    active: bool | None = None


QuickAction = Literal["shorten", "expand", "formal", "casual", "fit_limit", "variants"]
# One proposal only: `check_standard` (checklist warnings, no revision) and `fix_warnings` (corrects its warnings).
ProposalQuickAction = Literal[
    "shorten", "expand", "formal", "casual", "fit_limit", "variants", "check_standard", "fix_warnings"
]


class ReviseScope(BaseModel):
    type: Literal["all", "selection"] = Field("all", examples=["selection"])
    text: str = Field("", max_length=20000, description="The selected fragment (selection scope)")


class ReviseRequest(BaseModel):
    """`POST proposals/{id}/revise/` — one AI correction (instruction and/or quick action)."""

    instruction: str = Field("", max_length=2000, examples=["Mention the 2-year warranty."])
    quick_action: ProposalQuickAction | None = Field(None, examples=["shorten"])
    scope: ReviseScope | None = None


class TaskReviseRequest(BaseModel):
    """`POST tasks/{id}/revise/` — correct every pending proposal of a task (async)."""

    instruction: str = Field("", max_length=2000, examples=["Use the informal 'you'."])
    quick_action: QuickAction | None = Field(None, examples=["formal"])


class FactSuggestRequest(BaseModel):
    """`POST proposals/{id}/facts/suggest/` — the operator vouches for a number QA flagged ("Add to facts")."""

    value: str = Field(min_length=1, max_length=200, examples=["12,5%"])
    label: str = Field("", max_length=200, examples=["Energy saving"])


class RulesUpdateRequest(BaseModel):
    """`PUT proposals/{id}/rules/` — replace the proposal's correction rules (limits enforced by the service)."""

    rules: list[str] = Field(examples=[["Never mention the price."]])


class RulePromoteRequest(BaseModel):
    """`POST proposals/{id}/rules/promote/` — copy one rule to the task's template or to the worker, or leave it
    as a rule suggestion for the company profile (`profile`, memory)."""

    rule: str = Field(min_length=1, examples=["Never mention the price."])
    target: Literal["template", "worker", "profile"] = Field(examples=["worker"])


class TemplateCreateRequest(BaseModel):
    """`POST templates/` — a saved worker run; `params` are validated against the worker kind (channel optional)."""

    key: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_.-]*$", examples=["meta"])
    label: str = Field(min_length=1, max_length=128, examples=["Meta descriptions"])
    worker_key: str = Field(min_length=1, max_length=64, examples=["pim.writer"])
    params: dict = Field(default_factory=dict, examples=[{"fields": ["meta_title"], "languages": ["*"]}])
    rules: list[str] = Field(default_factory=list, examples=[["Brand name first."]])
    position: int = Field(0, examples=[10])
    active: bool = True


class TemplateUpdateRequest(BaseModel):
    """`PATCH templates/{key}/` — all fields optional; `key` is immutable."""

    label: str | None = Field(None, min_length=1, max_length=128)
    worker_key: str | None = Field(None, min_length=1, max_length=64)
    params: dict | None = None
    rules: list[str] | None = None
    position: int | None = None
    active: bool | None = None


class CatalogQuery(BaseModel):
    """`GET fields/` and `GET languages/` query parameters."""

    target_module: str = Field(min_length=1, max_length=32, examples=["pim"])
    channel: str = Field(min_length=1, max_length=64, examples=["default"])
    language: str = Field("", max_length=8, description="Label language (fields only)", examples=["pl"])


class SubjectResolveRequest(BaseModel):
    """`POST subjects/resolve/` — which of the pasted refs (SKUs) exist in a module's channel."""

    module: str = Field(min_length=1, max_length=32, examples=["pim"])
    channel: str = Field(min_length=1, max_length=64, examples=["default"])
    refs: list[Annotated[str, Field(max_length=128)]] = Field(
        min_length=1, max_length=500, examples=[["SKU-1", "SKU-2"]]
    )


class SubjectPicturesQuery(BaseModel):
    """`GET subjects/pictures/` — the pictures of one subject (SKU) in a module's channel."""

    module: str = Field(min_length=1, max_length=32, examples=["pim"])
    channel: str = Field(min_length=1, max_length=64, examples=["default"])
    ref: str = Field(min_length=1, max_length=128, examples=["SKU-1"])


class RunStartRequest(BaseModel):
    """`POST runs/` — start a workflow; `inputs` (the brief) is validated against the definition's `inputs_schema`."""

    definition: str = Field(min_length=1, max_length=64, examples=["article"])
    inputs: dict = Field(default_factory=dict, examples=[{"topic": "How to care for a linen sofa"}])
    channel: str = Field("", max_length=64, examples=["default"])


class StepRegenerateRequest(BaseModel):
    """`POST runs/{uid}/steps/{key}/regenerate/` — optional operator instruction for the new version."""

    instruction: str = Field("", max_length=2000, examples=["Shorter, and lead with the main benefit."])


class ProfileUpdateRequest(BaseModel):
    """`PUT profile/?channel=` — the scope's whole `data` (validated against the profile schema) as a new version."""

    data: dict = Field(examples=[{"brand": {"differentiators": ["Made to order"]}, "always_rules": ["No prices."]}])
    note: str = Field("", max_length=255, examples=["Added the warranty fact"])


class ProfileSettingsRequest(BaseModel):
    """`PUT profile/settings/` — the instance's AI settings that are not profile content."""

    qa_check: StrictBool = Field(
        description="Check every new AI text proposal against the checklists (a run may override it)", examples=[True]
    )


class MemoryUpdateRequest(BaseModel):
    """`PATCH memory/{id}/` — dismiss or re-activate an entry."""

    status: Literal["active", "dismissed"] = Field(examples=["dismissed"])


class MemoryPromoteRequest(BaseModel):
    """`POST memory/{id}/promote/` — rule → `always_rules` (default) or `rules`; fact → `facts` (default)."""

    target: Literal["always_rules", "rules", "facts"] | None = Field(None, examples=["always_rules"])


class ClaimRequest(BaseModel):
    """`POST /workers/claim/` — ask for one unit of work."""

    worker: str = Field(min_length=1, max_length=64, description="Worker key = task type", examples=["pim.writer"])
    instance: str = Field(
        min_length=1, max_length=128, description="Who asks (host + pid, an n8n id)", examples=["n8n-1"]
    )
    version: str = Field("", max_length=32, description="Version of the asking process", examples=["1.4.0"])
    lane: Literal["", "now", "queue"] = Field("", description="Limit to one lane; blank = any, interactive first")


class LeaseRequest(BaseModel):
    """`POST /workers/heartbeat/` — keep a lease alive."""

    token: uuid.UUID = Field(description="Lease token from claim")


class DraftIn(BaseModel):
    target_kind: str = Field(min_length=1, max_length=64, examples=["attribute_value"])
    target_locator: dict = Field(examples=[{"channel": "default", "language": "pl", "feature_idx": "meta_title"}])
    proposed_value: dict = Field(examples=[{"text": "New title"}])
    subject_label: str = Field("", max_length=255)


class SubjectResultIn(BaseModel):
    subject_ref: str = Field(min_length=1, max_length=255, examples=["SKU-1"])
    drafts: list[DraftIn] = Field(default_factory=list, max_length=50)
    error_code: str = Field("", max_length=64, description="Set when this subject failed", examples=["TIMEOUT"])
    error_id: str = Field("", max_length=64, description="Id of the worker's own log trace")


class CompleteRequest(LeaseRequest):
    """`POST /workers/complete/` — report the results of a unit; a subject without a result counts as failed."""

    results: list[SubjectResultIn] = Field(max_length=100)


class FailRequest(LeaseRequest):
    """`POST /workers/fail/` — the unit could not be done."""

    code: str = Field(pattern=r"^[A-Z0-9_]{1,64}$", examples=["TIMEOUT"])
    message: str = Field(max_length=300, description="Plain words for the operator, never raw exception text")
    retryable: bool = True


class ComfyResultsQuery(BaseModel):
    """`GET comfy-results/` and `comfy-results/verdicts/` query parameters; blank = any."""

    worker: str = Field("", max_length=64, description="Worker key", examples=["pim.packshot_quality"])
    verdict: str = Field("", max_length=32, description="set | review | escalate | pass | propose_picture")
    source: Literal["", "prefilter", "workflow"] = ""
    reason: str = Field("", max_length=64, description="Escalation reason", examples=["replace_size"])
    subject_ref: str = Field("", max_length=255, description="Exact SKU", examples=["SKU-1"])
    search: str = Field("", max_length=255, description="Part of the SKU", examples=["GIFT"])
    task: int | None = Field(None, ge=1, description="Task that judged the file last")
    score_min: float | None = Field(None, description="Score at least (compares within one worker)", examples=[0.12])
    score_max: float | None = Field(None, description="Score at most (compares within one worker)", examples=[0.18])
    latest: bool = Field(True, description="Only the latest check of each product; false = the history too")
    ordering: Literal["-checked_at", "checked_at", "score", "-score"] = Field(
        "-checked_at", description="`score` / `-score`: results without a score last"
    )
