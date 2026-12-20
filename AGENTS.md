# AGENTS.md

`entirius-django-enrichment` (Django app `django_enrichment`).

Horizontal content-quality bus of Entirius: an accept-before-write enrichment loop for product content (descriptions,
attributes, SEO, media). The CMS spawns typed tasks, a worker (external, e.g. n8n, or the internal AI runner)
generates proposals, an operator reviews them, and accepted proposals are written back to the source module (PIM
first) through a per-module adapter.

## Commands

| Command | Meaning |
|---|---|
| `make help` | list targets |
| `make install` | sync dependencies (uv, incl. extras) |
| `make check` | lint + format-check (ruff); fails without the canonical `.gitleaks.toml` |
| `make fix` | auto-fix lint + format |
| `make test` | test suite (pytest + pytest-django, sqlite in memory, `--no-migrations`) |
| `make test-postgres` | PostgreSQL tier (`tests/postgres`); needs `DATABASE_URL` or `ENRICHMENT_TEST_DATABASE_URL` |

Management commands (`prune_enrichment`, `seed_demo_proposals`, `enrichment_grounding_report`) and the Celery beat
schedule the host wires: `docs/commands.md`.

## Conventions

- English only: code, docs, commits, branches, PRs.
- MPL-2.0: every non-trivial source file carries the license header (pre-commit inserts it).
- Toolchain: uv + ruff + hatchling + pytest; all config in `pyproject.toml`; `uv.lock` committed.
- Git flow: `master` (production) + `develop` (integration); changes land via PR; semver tag on `master`.
- Default: do not commit. Git is the user's call.
- No AI attribution in commits or PR descriptions: no `Co-Authored-By` trailer for an agent, no "Generated with" footer.
- Never rename the package / Django app_label / DB table prefix `django_enrichment`: it is a schema contract.
- Migrations are part of the public contract: never edit an already released migration.
- Access: areas live on the AppConfig (`access_areas`, `access_route_rules`), every admin view carries `access_area`;
  a new admin route without one fails `tests/test_access_ownership.py`.
- Layer rules: models (ORM only) → schemas (Pydantic, no Django imports) → services (business logic) → api (thin DRF).

## Architecture

```
src/django_enrichment/
├── models/             # EnrichmentTask, ContentProposal, ProposalRevision, SpawnRule, TaskTemplate, Worker,
│                       # WorkerInstance, WorkUnit, WorkflowDefinition, WorkflowRun, Profile, ProfileVersion,
│                       # MemoryEntry, ComfyResult
├── enums.py            # TaskStatus, TaskLane, UnitStatus, ProposalStatus, ... + *_STATUS_TRANSITIONS
├── kinds/              # Kind base + registry; translate, field, video, image, write, pick, generate, sections,
│                       # questions, compose, cover, comfy; extras.py, step.py, seams.py, field_limits.py
├── workflow_spec.py    # workflow definition shape + validation (WorkflowDefinition.clean)
├── schemas/            # profile.py (PROFILE_SCHEMA), requests.py, responses.py (Pydantic, with the API)
├── services/           # task_service, run_service, proposal_service, revision_service, apply_service,
│                       # undo_service, worker_service, runner_service, toolbox_calls (the only AI toolbox door),
│                       # unit_planner + work_queue_service + queue_* (work queue), qa_*, profile_*, memory_*,
│                       # workflow_*, comfy*, spawn_rule_service, csv_import, staging_store, cost_service, ...
├── augmentations/      # registry (register_augmentation, run_all, params.augment) + seo_brief, cover_product
├── adapters/           # registry (get_adapter, lazy/DIP) + base.py (Protocol) + artifact.py (built-in "enrichment")
├── tasks/              # Celery: worker_runner (plan_task, consume, reap, run_task), apply_tasks (canvas),
│                       # cleanup, gap_autospawn, comfy_tasks, qa_tasks, revise_tasks
├── api/admin/          # JWT + IsAdminUser ViewSets: views/, urls, permissions, throttling, pagination
├── admin/              # Django admin of tasks, proposals, spawn rules, workers, templates, workflows, comfy results
├── testing/            # adapter_conformance: shared adapter test kit other modules subclass
├── management/commands/
├── migrations/
├── apps.py             # EnrichmentConfig (is_volkanos=True): access areas, registers kinds + augmentations
├── settings.py         # ENRICHMENT_* defaults
└── urls.py             # api/enrichment/v2/admin/ → api.admin.urls
```

- **Bus vs adapter.** The bus owns tasks, proposals, the state machine, review/intake and batch apply; it knows
  nothing about PIM or ContentDB. Per-module read/write lives in an adapter module registered under a key in
  `ENRICHMENT_ADAPTERS` and resolved by `adapters/registry.get_adapter` on every call. Dependency points one way:
  bus → contract (`adapters/base.EnrichmentAdapter`), never bus → PIM.
- **Flow.** `task_service.spawn` (params validated by the active `Worker`'s kind) → `unit_planner` splits targets into
  `WorkUnit`s on the task's lane → an internal consumer or an external worker claims units through
  `work_queue_service` → the kind returns `ProposalDraft`s → `proposal_service.intake` → operator review →
  `apply_service` → `adapter.apply`.
- **Kinds are code**, workers are rows: a `Worker` (Django admin only) picks a kind, model, prompt and options; a kind
  never writes proposals itself.
- **Workflows** chain steps (templates) through artifact proposals of the built-in `"enrichment"` adapter; approving a
  step = accepting its proposal.

The detail behind each point (registry, optional adapter hooks and extras, media staging, revisions, generic kinds,
workflows, tests): `docs/architecture.md`.

## Settings

`ENRICHMENT_ADAPTERS` (adapter key → dotted module path, e.g. `{"pim": "django_pim.services.enrichment_adapter"}`) is
the one setting a working bus needs. The host also wires Celery workers on `ENRICHMENT_INTERACTIVE_QUEUE`
(`enrichment_interactive`), `ENRICHMENT_BULK_QUEUE` (`enrichment_bulk`, concurrency 1) and `ENRICHMENT_CELERY_QUEUE`
(`enrichment`). Every other `ENRICHMENT_*` setting with its default: `docs/settings.md`.

## Gotchas

- The PIM adapter lives in `django-pim`, not here. Never `if target_module == "pim"` in the bus; route by
  `proposal.target_module` through the registry.
- `proposed_value` / `current_snapshot` are opaque to the bus. Per-module keys go in `target_locator`, never in new
  `ContentProposal` columns.
- The host MUST run workers on both lane queues and on `enrichment`, and schedule `enrichment.reap` (60 s); without
  them tasks stay `open` forever and bulk apply never runs.
- Never write `proposed_value` directly: `revision_service.add_revision` writes the value, the revision and the QA
  warnings together.
- Never apply from a kind: a person accepts, or a draft sets `auto_apply` and the runner applies it after intake.
- Kind `Params` drop unknown keys. A bus-level param joins the carriers in `task_service._carried_params`; a key the
  bus writes during a run joins `retry_service.RUNTIME_PARAMS`.
- Gap resolve is a work queue: re-pull page 1 until empty (`page++` skips items); the dedup key is
  `(target_module, subject_ref, target_kind)`, not `locator_hash`.
- `SpawnRule.check_key`, not `check` (it shadows `Model.check()`); the `scope_spec` key stays `"check"`.
- Every toolbox call goes through `toolbox_calls` with `task=`, so it is costed; `task.errors` holds a stable code +
  error id, never `str(exc)`.
- A kind that waits without toolbox calls must call `lease_keepalive.beat()`, or its unit's lease expires.
- Workflow runs change only in `workflow_service`; the profile only in `profile_service`.

The rest, by area (adapters and spawn modes, apply and undo, work queue, params, toolbox and media, workflows):
`docs/gotchas.md`.

## Reference docs

| File | Read it when |
|---|---|
| `docs/architecture.md` | you change the registry, an adapter hook or extra, a kind, revisions, templates or workflows |
| `docs/gotchas.md` | you touch one of its areas, or a test fails in a way the list above does not explain |
| `docs/settings.md` | you add, read or document an `ENRICHMENT_*` setting |
| `docs/index.md` | you need the overview: entities, why a separate module, review in the CMS |
| `docs/data-model.md`, `docs/erd.md`, `docs/erd-config.yaml` | you change a model, the state machine, `SpawnRule` or an index |
| `docs/api.md` | you change an endpoint, the worker pull API, idempotency, filters, drift, QA, augmentations, costs or error codes |
| `docs/services.md` | you change a service contract, the `scope_spec` shape, the `filter ⇄ gap` decision or the work queue |
| `docs/adapter-guide.md` | you write or change an adapter |
| `docs/workflows.md` | you change workflows, artifacts, the step kinds or seams |
| `docs/profile.md` | you touch the company profile (schema, versions, prompt context) or memory |
| `docs/media.md` | you touch media staging or media intake |
| `docs/comfy.md` | you touch kind `comfy`, `ComfyResult` or its spawn beat |
| `docs/scale-and-undo.md` | you touch async apply, undo or retention |
| `docs/spawn-rules.md`, `docs/spawn-surfaces.md` | you touch spawn rules or a spawn surface (CSV, gap, list) |
| `docs/commands.md` | you need a management command or the Celery beat schedule |
| `docs/testing.md` | you add tests or use the fake adapter |
| `README.md` | you need installation, grounding setup or the sibling packages |
