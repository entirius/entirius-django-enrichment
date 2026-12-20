---
title: Settings
description: Every ENRICHMENT_* setting the module reads, with its default.
---

All optional except `ENRICHMENT_ADAPTERS` for a working bus. Defaults live in `src/django_enrichment/settings.py`;
the ComfyUI and grounding settings are read where they are used (`services/comfyui_client.py`,
`services/qa_grounding.py`). Every setting is read at call time, so a host override or a test `settings` fixture wins.

## Adapters and media

| Setting | Default | Purpose |
|---|---|---|
| `ENRICHMENT_ADAPTERS` | `{}` | adapter key → dotted module path (`{"pim": "django_pim.services.enrichment_adapter"}`) |
| `ENRICHMENT_STAGING_DIR` | `<MEDIA_ROOT>/enrichment_staging` | filesystem root of staged binaries (`staging_store`) |
| `ENRICHMENT_MAX_IMAGE_BYTES` | 25 MB | media intake size cap |
| `ENRICHMENT_ALLOWED_IMAGE_MIME` | jpeg, png, webp, gif, avif | media intake MIME allowlist (magic bytes) |
| `ENRICHMENT_MAX_VIDEO_BYTES` | 100 MB | video intake size cap (mp4 only) |
| `ENRICHMENT_MAX_CSV_BYTES` | 10 MB | CSV import size cap |

## Toolbox and kinds

| Setting | Default | Purpose |
|---|---|---|
| `ENRICHMENT_VIDEO_TIMEOUT_S` | `900` | how long the `video` kind polls a toolbox media job |
| `ENRICHMENT_IMAGE_TIMEOUT_S` | `300` | how long the `image` kind polls a toolbox image job |
| `ENRICHMENT_VIDEO_TOOLBOX_URL` / `_API_KEY` / `_CHANNEL` | the `AI_TOOLBOX_*` value | toolbox media job endpoint (escape hatch, see [gotchas.md](gotchas.md)) |
| `ENRICHMENT_COMPLETION_MAX_TOKENS` | `8192` | `max_tokens` sent on every completion (the toolbox default truncates long drafts) |
| `ENRICHMENT_TRANSIENT_RETRIES` | `1` | extra in-place attempts per subject after a transient toolbox failure (`0` = none) |
| `ENRICHMENT_TRANSIENT_ERROR_CODES` | 502 / 503 / 504, `TIMEOUT` | failure codes treated as transient |
| `ENRICHMENT_REVISE_BATCH_MAX` | `200` | most pending proposals one batch correction covers |
| `ENRICHMENT_REVISE_LOCK_SECONDS` | `3600` | how long a task's batch-correction lock outlives a dead worker |
| `ENRICHMENT_COMFYUI_URL` / `_TIMEOUT_S` | `""` / `180` | ComfyUI of the `comfy` kind (blank = off) and how long one prompt may take |

## Apply, undo, retention

| Setting | Default | Purpose |
|---|---|---|
| `ENRICHMENT_ASYNC_APPLY_THRESHOLD` | `50` | bulk accept/undo above this size goes to Celery |
| `ENRICHMENT_APPLY_BATCH_SIZE` | `500` | batch size of the async apply |
| `ENRICHMENT_CELERY_QUEUE` | `"enrichment"` | queue of the bulk apply / undo canvas |
| `ENRICHMENT_RETENTION_DAYS` | `30` | undo window = retention; `0` = pruning off (nothing deleted, undo never expires, storage unbounded) |

## Run lanes and work queue

| Setting | Default | Purpose |
|---|---|---|
| `ENRICHMENT_INTERACTIVE_QUEUE` | `"enrichment_interactive"` | runner queue of `lane=now` runs, workflow steps, batch corrections |
| `ENRICHMENT_BULK_QUEUE` | `"enrichment_bulk"` | runner queue of `lane=queue` runs (worker concurrency 1) |
| `ENRICHMENT_RUN_NOW_MAX_SUBJECTS` | `20` | most subjects of one `lane=now` run |
| `ENRICHMENT_QUEUE_MAX_SUBJECTS` | `500` | most subjects of one run (list scope refused at spawn, planner caps all scopes) |
| `ENRICHMENT_UNIT_SIZE` | `5` | subjects per work unit |
| `ENRICHMENT_MAX_INFLIGHT_PER_WORKER` | `2` | leases one worker may hold (per lane for a lane-scoped claim) |
| `ENRICHMENT_LEASE_S` | `300` | lease length (a heartbeat extends it) |
| `ENRICHMENT_MAX_ATTEMPTS` | `3` | claims of a unit before it fails for good |
| `ENRICHMENT_RETRY_BACKOFF_S` | `60` | wait before a retried unit, × attempt |
| `ENRICHMENT_INSTANCE_ONLINE_S` | `120` | an instance is online when seen within this |
| `ENRICHMENT_STALE_QUEUE_S` | `900` | queued this long with nobody online → "Nobody is taking work" |
| `ENRICHMENT_PAUSE_AFTER_FAILURES` | `5` | failed units in a row (one instance) that pause the worker |
| `ENRICHMENT_AUTO_PAUSE` | `True` | `False` = notify only |
| `ENRICHMENT_BUDGET_ERROR_CODES` | 4 toolbox codes | error codes that pause the worker at once |
| `ENRICHMENT_NOTIFY_CHANNEL` / `_ROLE` | `"default-europe"` / `"operator"` | `django_notifications` channel idx and recipient role (missing → log only) |
| `ENRICHMENT_PLAN_BATCH` / `_EVENTS_CAP` / `_CONSUME_MAX_UNITS` | `200` / `20` / `10` | units per insert, events kept per unit, units per consume run |
| `ENRICHMENT_TASK_MAX_COST_USD` | `"5.00"` | a task at this cost stops (queued units cancelled, notification) |

## Spawn rules

| Setting | Default | Purpose |
|---|---|---|
| `ENRICHMENT_SPAWN_DEFAULT_LIMIT` | `200` | gap-task budget when a rule sets no `limit` |
| `ENRICHMENT_SPAWN_COOLDOWN_DAYS` | `7` | gap cooldown when a rule sets no `cooldown_days` |

## Grounding (QA)

| Setting | Default | Purpose |
|---|---|---|
| `ENRICHMENT_GROUNDING_SOURCES` | `{}` | target module → dotted evidence provider callable (none = grounding off) |
| `ENRICHMENT_GROUNDING_CHANNELS` | `{}` | target module → channels grounding covers |
| `ENRICHMENT_GROUNDING_UNITS` | `{}` | feature key → unit of a structured numeric value |
| `ENRICHMENT_GROUNDING_IDENTIFIERS` | `()` | regexes of catalogue model / part codes grounded as identifiers |
| `ENRICHMENT_GROUNDING_MODE` | `"report"` | `"enforce"` blocks automated writes without evidence |

How grounding uses them: `README.md` § Installation.
