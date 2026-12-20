---
title: Architecture
description: How the enrichment bus is put together - adapters, workers and kinds, revisions, generic kinds, workflows, tests.
---

The short version (package tree, layer rules, the flow) is in [AGENTS.md](../AGENTS.md#architecture). This page holds
the detail behind it. Per-service contracts: [services.md](services.md); endpoints: [api.md](api.md).

## The bus vs the adapter

The bus (this module) is module-agnostic: it owns tasks, proposals, the state machine, review/intake and batch apply.
It knows nothing about PIM or ContentDB. Per-module read/write logic lives in an *adapter* registered under a key
(`"pim"`, `"contentdb"`) in `ENRICHMENT_ADAPTERS`. The PIM adapter lives in `django-pim`, not here. `apply_service`
routes by `proposal.target_module` to the registered adapter, never `if target_module == "pim"`.

## Adapter registry (DIP)

`adapters/registry.get_adapter(target_module)` reads `settings.ENRICHMENT_ADAPTERS` on **every call** (a constant
snapshotted at import time would diverge once the PIM adapter self-registers), lazy-imports the dotted module path,
and caches by path. An adapter is a *module* exposing five duck-typed callables (`adapters/base.EnrichmentAdapter`
Protocol): `resolve_targets`, `find_gaps`, `read_current`, `apply`, `revert`. No entry → `ValueError` (a client without
the module simply has no entry). The bus never imports a source module: dependency points one way, bus → contract,
never bus → PIM. `adapters/artifact.py` is the built-in `"enrichment"` adapter that stores workflow step artifacts.

Writing a new adapter: [adapter-guide.md](adapter-guide.md) has the contract, registration, and the PIM adapter as the
worked reference. The cross-module pattern behind it (quality flags, `GapDefinition`, candidate → proposal mapping) is
described in the Entirius documentation, https://docs.entirius.com/.

## Optional adapter hooks

Two callables are looked up with `getattr`, so an adapter may simply not have them: `release_undo_anchor` (cleanup GC)
and `on_reject`. `on_reject(proposal)` fires after a proposal is rejected (single **and** bulk) for the modules that
implement it; the atlas duplicate adapter uses it to remember "these two are NOT the same product" durably, because the
bus's own reject cooldown expires. Best-effort: the rejection is already committed, so a failing hook is logged and
swallowed. `bulk_reject` stays a single UPDATE for adapters without the hook; it only re-reads the rows when some
module in the batch implements it.

Optional adapter extras, also read with `getattr`: `build_context` (field kind), `main_picture` / `picture` (video
kind, the latter for `params.picture_ref`; absent → the subject fails), `list_pictures` + `picture` (image and comfy
kinds), `main_pictures` (comfy spawn) and `apply_modes` (add / replace on accept, [api.md](api.md) § Accept / drift).

## Media staging (`target_kind=picture`)

A media proposal's binary lives in the bus's own `staging_store` (filesystem behind `save` / `open_file` / `delete` /
`exists`), never the target module, until accept. Intake is multipart (`POST proposals/upload-media/`, size +
magic-byte MIME caps); reject and apply both drop the staged file; the displaced source object (the old PIM `Picture`)
is the undo anchor. The adapter reads the bytes via `proposal.open_staged_file()`, so a source module never imports
`staging_store`. Full flow: [media.md](media.md).

## AI workers and kinds

A `Worker` row (Django admin only) configures the executor of one task type: `key == task.type`, a `kind`, `mode`
(`internal` | `external`), `system_prompt`, `model` (blank = the toolbox channel's first catalogue model), `options`
(validated by the kind's `Options` in `clean()`; the admin's `save_model` goes through `worker_service.save_worker` →
`full_clean`). `version` bumps when `system_prompt` / `model` / `options` change (except a kind's
`unversioned_options`) and is stamped into every proposal's `source` (`worker:<key>@v<version>`). Worker keys allow
dots (`pim.translate`).

A kind (`kinds/`) is code: `Options`, `Params` (validates `task.params`),
`run(worker, task, subject_ref) -> list[ProposalDraft]`. It never writes proposals: the runner hands drafts to
`proposal_service.intake` (`intake_media` when a draft carries `media_file`). `EnrichmentConfig.ready()` registers the built-in kinds (`translate`, `field`,
`video`, `image`, `write`, `pick`, `generate`, `sections`, `questions`, `compose`, `cover`, `comfy`) and the
augmentations; other modules register their kinds from their own `ready()`.

From spawn to proposals: `task_service.spawn` validates `params` against the active Worker's kind, then
`worker_service.dispatch` queues `enrichment.plan_task` after commit on the task's lane (`queue_dispatch`). The planner
(`unit_planner`) splits the targets into `WorkUnit`s; an internal worker gets a consumer (`enrichment.consume`), an
external one pulls the same units through the worker API. Both paths share `work_queue_service` (claim, heartbeat,
fail) and `unit_result_service.complete`. `enrichment.run_task` is a shim that plans the task. Work queue services and
logger: [services.md](services.md) § Work queue; pull API: [api.md](api.md) § Work queue.

## Revisions and corrections

`proposed_value` always equals the latest `ProposalRevision`; only `revision_service.add_revision` writes both (intake
writes revision 1). A correction is one stateless completion (`revise_service`); the answer schema depends on the value
shape (`revise_values`). Full flow: [api.md](api.md) § Revisions and corrections.

## Generic kinds and templates

`write` (text fields, one call per subject × language) and `pick` (select values, one call per subject) read the
optional adapter extras through `kinds/extras.py` (`describe_fields`, `channel_languages`, `make_locator`,
`field_key`, `build_context`, each with a fallback; catalog memoised per task); a kind refuses a subject with
`SubjectError(code)` → `task.errors`. `TaskTemplate` presets a worker's params/rules; `POST tasks/` with `template`
merges them (`template_service.merge_into_task`). `write` takes `options.field_limits` (a `{min, max}` character range
per field, `kinds/field_limits.py`): shown in the prompt, one corrective call for a short field outside it, `LIMIT`
warning from QA ([api.md](api.md) § Field length). Details: [api.md](api.md) § Generic kinds, § Templates.

## Workflows

A `WorkflowDefinition` lists steps (templates) with `needs` and gates (`review` | `auto`); a `WorkflowRun` freezes them
in `steps_state`. Each step is a task on the subject `run:<uid>`; its output is a proposal: an artifact of the built-in
`"enrichment"` adapter, or a document for the target module. Approving = accepting that proposal (`apply_service` →
`workflow_service.on_proposal_applied` spawns the next steps); the runner hands finished step tasks to
`on_task_finished`. Kinds `generate` / `sections` / `questions` / `compose` / `cover` (step output `image`: picture
variants in one staged bundle, the operator picks one); profile, memory and augmentations reach prompts through
`kinds/seams.py`. `adapter.apply` may return `{"subject_ref"}` → `ContentProposal.result_ref`. Full flow:
[workflows.md](workflows.md).

## Tests

`tests/settings.py` is a standalone Django config (sqlite in-memory; `ENRICHMENT_TEST_DATABASE_URL` switches it to
PostgreSQL). `tests/fake_adapter.py` is the module-as-adapter that lets the whole bus flow run without a source module.
`tests/postgres_settings.py` + `tests/postgres/` are the PostgreSQL tier (`make test-postgres`). More:
[testing.md](testing.md).
