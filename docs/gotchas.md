---
title: Gotchas
description: Traps a change to the enrichment bus runs into, by area.
---

The ones every session needs are in [AGENTS.md](../AGENTS.md#gotchas). Read the area you are about to touch.
Architecture: [architecture.md](architecture.md); settings: [settings.md](settings.md).

## Bus and adapters

- The PIM adapter does NOT live here: it lives in `django-pim` (`services/enrichment_adapter.py`), duck-typed,
  self-registering. The bus never imports a source module directly.
- `proposed_value` / `current_snapshot` are opaque to the bus: only the adapter's writer reads them. Don't add
  per-module columns (PIM `feature_idx`, etc.) to `ContentProposal`; they go in `target_locator`.
- **`scope_spec.module` is required**: `EnrichmentTask` has no `target_module` column, so
  `task_service.resolve_targets` reads the adapter key from `scope_spec["module"]`. The request schema carries it.
- **`mode: "gap"` ⇄ `find_gaps`**: `resolve_targets` routes `gap` to `adapter.find_gaps` and `filter` / `list` to
  `adapter.resolve_targets`. `filter` is a simplified `gap` (no named check).
- **`mode: "csv"` is parsed by the BUS, not the adapter.** The CSV lives in the bus's own `staging_store`, which a
  source module must never import, and `sku,field,type` is generic. So `resolve_targets` streams the staged CSV itself
  (`services/csv_import.stream_targets`) and never hands the ref to `adapter.resolve_targets`. One upload stages one
  file shared by N tasks (grouped by the `type` work-type); each task filters to its `scope_spec.row_type`. Full
  surface map: [spawn-surfaces.md](spawn-surfaces.md).
- **Gap-mode resolve is a work queue.** `resolve_targets` for `mode:"gap"` routes through `resolve_gap_page`:
  candidates with a `pending` / `drifted` proposal (or `rejected` / `applied` inside `cooldown_days`) drop off, and
  `params.limit` caps the budget (`counts["proposed"] >= limit` → empty). The worker re-pulls **page=1 until empty**:
  `page++` silently skips items. Dedup key is the coarse generic `(target_module, subject_ref, target_kind)`, NOT
  `locator_hash`; don't "fix" it, the bus never reads the opaque locator. Non-dict candidates pass through untouched.
- **`SpawnRule.check_key`, not `check`**: `check` shadows `Model.check()` (models.E020), the same trap
  `GapDefinition` hit. The scope_spec key stays `"check"` (cross-module contract, a dict key).
- **The PIM adapter ignores `SpawnRule.params`**: PIM's rule parameters live on the `GapDefinition` row keyed by
  `check_key`; `params` is forwarded per the contract but reserved.
- **`run_rule` dedups against `open` AND `in_progress`**: the generic `spawn()` coalesces only `open`; a claimed gap
  task can run for hours and the beat must not stack a second one behind it.
- **`tasks/?subject_ref=` sees list-mode tasks only**: a text match of `"<ref>"` in `scope_spec.refs` (SQLite-safe, no
  JSON containment); filter/gap/csv tasks carry no refs. Full note: [api.md](api.md) § Per-product view.

## Proposals, apply and undo

- **`intake` snapshots via `adapter.read_current`**, never the worker's "before": drift needs ground truth. A new
  proposal supersedes older `pending` ones on the same `(target_module, subject_ref, target_kind, locator_hash)`;
  `external_ref` makes intake idempotent.
- **Never write `proposed_value` directly**: go through `revision_service.add_revision`, or the revision history drifts
  from the value.
- **QA warnings ride on revisions**: `revision_service` runs `qa_service.check` for every new revision and copies the
  result to `proposal.warnings`; never write `warnings` elsewhere (`qa_service.store` keeps both equal). Numbers from a
  subject's source context reach the check only through `seams.record_context` (`params.context_numbers`). Details:
  [api.md](api.md) § QA checks.
- **`auto_apply` is the only write without a person**: a `ProposalDraft` flag the runner applies right after intake
  (kind `comfy`'s `set` / `escalate`); a media draft refuses it. A refused write leaves the proposal pending. Never apply
  from a kind.
- **Accept mode is stored, not passed**: `apply_service` sets `proposal.apply_mode` (`add` | `replace`, blank = no
  choice offered) before `adapter.apply`; `revert` reads the same field. Bulk accept never passes a mode → add.
- **`bulk_accept` / `bulk_undo` route sync→async by size; `bulk_reject` is always sync.** At/below
  `ENRICHMENT_ASYNC_APPLY_THRESHOLD` the apply/undo core runs in-request (counts inline, `mode: "sync"`); above it
  `dispatch_canvas` fans out (`mode: "async"`, `enqueued`). Both touch only `pending` (accept) / `applied` (undo):
  drifted needs the conscious per-item re-confirm. The cores (`apply_many` / `revert_many`) stay sync and directly
  testable, and stream with `.iterator()` (no full-queryset materialisation, OOM). Reject is a single `.update()`.
  Tests force the Celery app eager (`conftest._celery_eager`).
- **Single-level undo (`undo_service`).** `applied → reverted` only (terminal); deeper history is `django-history`.
  Undo is drift-blocked: `apply_service` stores the post-write live value in `applied_snapshot`, and
  `undo_service.revert` refuses (`UndoBlockedError`) if the live value no longer matches it, so it never clobbers a
  post-apply edit. `applied_snapshot` stores the adapter's own `read_current` result, so the check is generic across
  text and picture (no per-module branching). Undo expires with retention: once the retention beat GC-s the old PIM
  `Picture`, the way back is gone.
- **Mass apply/undo runs on the `enrichment` Celery queue.** `dispatch_canvas` sets `queue=` per signature from
  `ENRICHMENT_CELERY_QUEUE`; the host must run a worker that consumes it (`celery -A main worker -Q ...,enrichment`).
  Re-running a bulk is idempotent: already applied → status guard → `failed` bucket, no double-write. Full design:
  [scale-and-undo.md](scale-and-undo.md).

## Work queue and runner

- **`EnrichmentTask` carries no lease.** A task becomes `WorkUnit`s (`work_units`) after commit; leases, attempts and
  backoff live on the unit, internal and external workers use the same `work_queue_service`, and the task status is
  derived from its units (`task_progress_service`). The host MUST schedule `enrichment.reap` (60 s) and run workers on
  both lane queues. A lost lease clears `lease_token`; a done unit keeps it (idempotent `complete`). Details:
  [services.md](services.md) § Work queue and [api.md](api.md) § Work queue.
- **The internal runner runs on two lanes** (`lane_service`): `task.lane` `now` → `enrichment_interactive`, `queue` →
  `enrichment_bulk` (worker with concurrency 1); never the default `celery` queue or `enrichment` (apply canvas). A host
  without a worker on both lanes leaves tasks `open` forever. Workflow steps and batch corrections are always `now`.
- **In-flight dedupe lives in `run_service`, not `task_service.spawn`**: only `POST tasks/` (and `tasks/{id}/retry/`,
  which spawns through it) dedupes; internal spawns (workflow steps, spawn rules, CSV import) and `batch_key` calls must
  keep spawning unchanged. Details: [api.md](api.md) § Run lanes.
- **Planner paging (`unit_planner`):** gap tasks re-pull page 1 (work queue), others page++; a seen-set stops the loop
  when a page brings no new subject (a failed gap subject never drops off the queue). A target is a SKU string or a
  dict with `subject_ref`. A subject failure is logged with an error id; its reason lands in `task.errors` as a stable
  code (`toolbox_calls.failure_code`) + error id, never `str(exc)`; an `INTERNAL_ERROR` adds the exception class name
  (`failure_exception`), still never the text. Retries: a transient toolbox failure is retried in place
  (`ENRICHMENT_TRANSIENT_RETRIES`), a failed unit up to `ENRICHMENT_MAX_ATTEMPTS`; `cost_guard_service` stops a task
  at `ENRICHMENT_TASK_MAX_COST_USD`. Codes: [api.md](api.md) § Failure codes.
- **A long subject keeps its lease through `lease_keepalive`**: every toolbox call beats first; `runner_service` lets
  `LeaseLost` through (never a subject failure). A kind that waits without toolbox calls must call
  `lease_keepalive.beat()` itself.
- **A kind can pin its lane, hold a task back and keep scheduling options out of the version**: `Kind.lane`
  (`task_service.spawn` takes it over any asked lane), `Kind.may_start(worker)` (checked by `unit_planner` before
  planning; a held task stays `open` without units and the reaper's unplanned kick asks again every minute) and
  `Kind.unversioned_options` (`worker_service` ignores them in the version bump); `Kind.skip_edited_subjects = False`
  runs a subject despite an operator's edit (intake still keeps the edited target). Kind `comfy` uses all four: bulk
  lane, the worker's `window`, `window` / `batch` / `auto_spawn`, every picture recorded. The hooks are read with
  `getattr`, so a kind registered without the `Kind` base keeps the defaults.

## Params that must survive kind validation

Kind `Params` drop unknown keys. A key the bus needs in `task.params` survives only when something carries it.

- **A key the bus writes into `task.params` while a run goes must be listed in `retry_service.RUNTIME_PARAMS`**
  (`context_numbers`, `retry_of`). A retry copies the original's params and would carry the key into the new run.
  `retry_of` survives kind validation only because `task_service.spawn(retry_of=)` adds it after. Details:
  [api.md](api.md) § Retry a task.
- **`params.template` survives kind validation only because `task_service` re-adds it**
  (`resolve_type_and_params`); corrections find the template's rules through that key.
- **`limit` / `cooldown_days` / `spawn_rule` survive only because `task_service` carries them**
  (`gap_params.carried_params`, validated). A spawn rule's run sets all three; without them the gap resolve sees no
  budget and no cooldown ("Run now" takes every gap). A new bus-level param joins the carriers in
  `task_service._carried_params`, never a special case in `spawn`.
- **`params.augment` / `seo_scope` survive only because `task_service` re-adds them** (`augmentations.carried_params`,
  validated against the registry). `seo_brief` SEO calls go through `toolbox_calls.seo`; tests mock
  `ai-seo/.../search-volume|keyword-ideas|serp/` with respx next to `mock_toolbox`.
- **Step params ride on `StepParams`**: `run` / `step` / `inputs` survive only on the four step kinds; a definition
  step must use one of them (`clean()` enforces it).

## Toolbox, media and costs

- **Every toolbox call returns `toolbox_calls.Costed(value, cost)` and charges its task** (`cost_service`); pass
  `task=` and (completions) `kind=` so the call is tagged and costed. `None` cost never becomes 0. Details:
  [api.md](api.md) § Costs.
- **`translate` posts via `ToolboxClient._post` / `_url`** (`retry=False`): the client has no translator method. Tests:
  `mock_toolbox` plus a respx route for `ai-translator/.../translate/`.
- **The video toolbox endpoint is an escape hatch**: `ENRICHMENT_VIDEO_TOOLBOX_*` let media jobs hit a local toolbox
  while text uses the shared test toolbox; remove it once the shared toolbox serves media jobs. Video and image calls
  use plain httpx (not `ToolboxClient`, which is pinned to `AI_TOOLBOX_*`), so `_toolbox_transport_errors` turns httpx
  timeouts and connection errors into the typed toolbox errors a text call raises.
- **The `video` kind blocks a Celery worker**: it polls the media job (10 s interval) up to
  `ENRICHMENT_VIDEO_TIMEOUT_S` inside the consumer. Tests patch `toolbox_calls.time.sleep`.
- **Kind `comfy` writes `ComfyResult` only after ComfyUI answered**: a failure leaves no row so the spawn retries; the
  bus knows no metric, the host registers it (`register_comfy_metric`) before any comfy `Worker` is saved (options
  validation checks the name). Details: [comfy.md](comfy.md).

## Workflows and profile

- **Never move a run by hand**: `steps_state` and `status` change only in `workflow_service`, under the run's row lock;
  an approved step cannot be regenerated or undone (artifact `revert` refuses).
- **The profile is written only by `profile_service`** (validate → version bump → `ProfileVersion` snapshot); operator
  text goes to the system message, facts and memory to fenced data blocks. Rule promotion target `profile` writes a
  memory `rule_suggestion`, never the profile; `POST memory/{id}/promote/` does that.
