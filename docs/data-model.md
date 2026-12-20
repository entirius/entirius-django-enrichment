---
title: Data Model
description: EnrichmentTask and proposal rows — the work order and its per-field results.
---

Two models carry the whole bus: a thin work order and its row-per-field results. Both inherit
`BaseModel` (`created_at` / `modified_at` from `django-utils`). The models hold **no business
logic** — transitions, superseding and drift detection live in services (next stage). The state
machines are declared as data in `enums.py` so they're testable and reusable.

## EnrichmentTask

A thin, self-describing work order. "Regenerate 50k descriptions" is **one row**; the worker
resolves targets lazily through the adapter, so the table grows with the number of commands, not
the size of the catalogue.

| Field | Type | Purpose |
|-------|------|---------|
| `type` | Char (indexed) | Category label for display/reporting (`fix-attribute`, `translate`, …). Does not constrain which fields proposals touch. |
| `params` | JSON | Opaque instruction for the worker (n8n). The bus never interprets it — except `context_numbers` `{subject_ref: [values]}`, which the internal kinds add for the QA number check. |
| `scope_spec` | JSON | Three modes: `{mode:"filter",…}`, `{mode:"csv",file:…}`, `{mode:"list",refs:[…]}`. |
| `batch_key` | Char (indexed) | Find-or-append: the analyzer coalesces per run instead of one task per product. |
| `status` | Char (indexed) | `open → in_progress → done \| cancelled \| failed`. |
| `lane` | Char | `now` (interactive Celery queue) \| `queue` (bulk queue, default); set at spawn by `lane_service.resolve` (migration `0013`). |
| `requested_by` | FK User (SET_NULL) | Who spawned it. |
| `counts` | JSON | Progress `{targets, proposed, applied, rejected}`. |
| `cost_usd` / `cost_breakdown` / `cost_complete` | Decimal (null) / JSON / Bool | Cost ledger (contract A4 § 1), written only by `cost_service.charge`: sum of the costs the toolbox reported, per source `{completion, translate, seo, media}` (decimal strings); `cost_complete` turns false once a call reported no cost or failed after its request left. Null = nothing known — an unknown cost is never counted as 0. |
| `errors` | JSON | Why subjects failed: `[{subject_ref, code, error_id, message?, exception?}]`, first 20 (`task_service.ERRORS_CAP`). `code` = a stable code (toolbox error code, `TIMEOUT`, `PICTURE_UNREADABLE`, ... - `docs/api.md` § Failure codes) or `INTERNAL_ERROR`, never exception text; `error_id` finds the trace in the `process` log; `exception` (only with `INTERNAL_ERROR`) is the exception class name. |

The task itself carries no lease. After commit it is planned into `WorkUnit`s (see Work queue below): leases,
attempts and retry backoff live on the unit, and the task status is derived from its units (`task_progress_service`).

## ContentProposal

A row-per-field result with a **generic, module-agnostic target** (decision #11). The bus owns the
shape; it never reads the content.

| Group | Fields | Purpose |
|-------|--------|---------|
| Link | `task` (FK, SET_NULL) | Where the work came from. |
| Target | `target_module` (indexed), `target_type`, `subject_ref` (indexed), `subject_label`, `subject_url`, `target_kind`, `target_locator`, `locator_hash` (indexed) | `target_module` keys the adapter in the registry. `subject_label`/`subject_url` are denormalised so the review queue needs no joins. `target_locator` holds the precise address (PIM `{channel,language,feature_idx}`; CDB `{block,lang}`). |
| Value | `proposed_value`, `staged_file`, `current_snapshot` | Opaque to the bus — only the adapter writer reads them. `staged_file` references a staging store for media; `current_snapshot` powers diff / drift / undo. |
| Metadata | `status` (indexed), `source`, `confidence` (Decimal 0.000–1.000), `batch_id` (indexed), `external_ref` (indexed), `reviewed_by/at`, `applied_at`, `reject_reason` | `external_ref` (worker execution id) gives idempotency. |
| Cost | `cost_usd` (Decimal, null) | Cost of the toolbox call that produced the proposal, split evenly across that call's drafts; null = unknown. `ProposalRevision.cost_usd` is the cost of the completion behind a revision (revision 1 = the proposal's cost; user edits and restores have none). |

| Result | `result_ref` | What applying it created when the adapter's `apply` returned `{"subject_ref"}` (a workflow document); blank otherwise. |
| QA | `warnings` (JSON list) | QA warnings of the current value `[{code, message, span}]` (contract A4 § 4) — equal to the latest `ProposalRevision.warnings`; written by `revision_service` / `qa_service` only. |

### `locator_hash` — why a column

The superseded lookup keys on `(target_module, subject_ref, target_kind, hash(target_locator))`.
`target_locator` is JSON, so it can't sit in a btree index directly. `locator_hash` materialises it:
a sha1 of canonical JSON (`sort_keys=True`, no whitespace) computed in `save()`, so the hash is
independent of key order. It's non-cryptographic — purely a dedup/index key.

There is **no DB unique constraint** on it: superseded rows and one pending row must coexist on the
same target. Enforcing "only one live proposal per target" is the service's job (next stage), which
marks the older row `superseded` when a newer proposal arrives.

> Reminder: `save()` recomputes `locator_hash` from `target_locator`. A service using
> `save(update_fields=[…])` that changes `target_locator` must include `locator_hash` in the list,
> and `bulk_create` (which bypasses `save()`) must set it explicitly.

### State machine

```
pending ─┬─► applied
         ├─► rejected
         ├─► superseded
         └─► drifted ─┬─► applied
                      └─► rejected
```

`drifted` (D2): on apply, the service re-checks `adapter.snapshot` against `current_snapshot`. If the
live value changed since the proposal was made, it does **not** overwrite — it sets `drifted`, and
the CMS shows a re-confirm view (proposed vs the *new* current). The operator confirms (→ applied) or
rejects.

## Why a generic target

PIM-shaped columns (`real_product_sku` / `channel_idx` / `feature_idx`) would weld the bus to PIM.
Enrichment is a horizontal content-quality bus; PIM is just the first client. Keeping the target
generic (`target_module` + `subject_ref` + `target_locator`) is cheap now and saves a nightmare
migration of the core table once a second module (contentdb, blog) needs an adapter. `apply_service`
routes by `target_module` to the registered adapter — never `if target_module == "pim"`.

## SpawnRule

`SpawnRule` is standalone operator config (no FK to either model above — it references tasks only through the
deterministic `gaprule:` batch_key). Fields and semantics: `docs/spawn-rules.md`.

## WorkflowDefinition / WorkflowRun

A definition lists steps (templates) with `needs` and gates; a run freezes them in `steps_state` (ordered list
with `status`, `task_id`, `proposal_id`), keeps the brief (`inputs`), the created `subject_ref` and the summed
`cost_usd` / `cost_complete`. Step outputs are ordinary proposals on the subject `run:<uid>`. Flow, validation
and API: `docs/workflows.md`.

## Profile / ProfileVersion / MemoryEntry

`Profile` is one row per scope (`channel` blank = instance, else an overlay) with schema-validated `data` and a
`version`; every save adds a `ProfileVersion` snapshot. `EnrichmentTask.profile_versions` and
`ProposalRevision.profile_versions` hold the `ProfileVersion` ids behind their prompts. `MemoryEntry` is what the
studio remembers (`seo_brief | answer | rule_suggestion | fact_suggestion`), indexed by
`(channel, subject_module, subject_ref, kind)`. Details: `docs/profile.md`.

## Indexes

Sized for a million-row proposal table: task `(status, type)` + `batch_key`; proposal `(status, subject_ref)`,
`(target_module, subject_ref, target_kind, locator_hash)`, `(status, applied_at)` + `subject_ref` /
`target_module` / `batch_id` / `external_ref`. No partitioning yet (deferred); `(status, applied_at)`
keeps the cleanup beat and a future partition cheap.

## Work queue (plan 23)

| Model | Key fields |
|---|---|
| `WorkUnit` | `task` (related name `work_units`), `worker_key`, `subject_refs` (≤ `ENRICHMENT_UNIT_SIZE`), `lane`, `status` (queued / leased / done / failed / cancelled), `attempts`, `lease_token` (unique, cleared on a lost lease), `leased_by`, `lease_until`, `not_before` (backoff), `last_error` `{code, message}`, `outcome`, `events` (last 20) |
| `WorkerInstance` | `worker`, `instance`, `version`, `last_seen`, `units_done`, `units_failed`, `consecutive_failures` — unique (worker, instance) |
| `Worker` (added) | `paused_reason` (blank = running), `paused_at` |

## ComfyUI results (kind `comfy`)

| Model | Key fields |
|---|---|
| `ComfyResult` | `subject_ref`, `input_sha1`, `worker_key`, `run_hash` (sha256 of `workflow.json` and the run-shaping options) — unique together; `source` (prefilter / workflow), `metrics`, `score` (the worker's score metric as a number, null otherwise; 2.5.0), `verdict`, `reason`, `worker_version`, `task` (nullable FK, the task that judged the file last; 2.5.0). Only `comfy_result_service` writes it; a row exists only after an answer (`docs/comfy.md`) |
