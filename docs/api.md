# MarvinOS Projects API

API version **1**.

## Transport

HTTP/1.1 over a Unix socket, one service per user.

| Item | Value |
|---|---|
| Socket | `$XDG_RUNTIME_DIR/marvinos-projects/projects.sock`, mode 0600 |
| Headless socket | `/run/marvinos-projects-<uid>/projects.sock` |
| Through File API | Same paths on `/run/marvinos/file-api.sock` |
| Browser | `/api/file-api/projects/...` on the Web Console |

The service accepts peers with its own uid and root (File API). It needs no
token. Every `POST`, `PUT`, `PATCH`, and `DELETE` must carry
`X-Projects-Request: 1` and, when it has a body, `Content-Type: application/json`.

Unknown fields are rejected. Times are UTC ISO 8601. The service exits after
five idle minutes unless a run is active or a trigger is armed.

```bash
curl -sS --unix-socket "$XDG_RUNTIME_DIR/marvinos-projects/projects.sock" \
  -H 'X-Projects-Request: 1' -H 'Content-Type: application/json' \
  -d '{"name": "Summer Launch"}' http://localhost/projects/items
```

## Errors

```json
{"detail": "Unknown field: colour", "code": "invalid"}
```

Validation errors for workflows add `errors: [{"path": "steps[1].params.query", "message": "..."}]`.

| Status | Code | When |
|---|---|---|
| 400 | `invalid` | Bad input, unknown field, or invalid JSON |
| 403 | `forbidden` | Path not allowed, web policy, missing confirmation |
| 404 | `not_found` | Unknown project, file, workflow, or run |
| 405 | `method` | Method not allowed on that route |
| 409 | `conflict` | Name taken, stale revision, wrong state, duplicate id |
| 413 | `too_large` | Over a size limit |
| 415 | `unsupported` | Body is not JSON |
| 422 | `corrupt` | A manifest cannot be read |
| 428 | `needs_confirmation` | The web policy or an action needs approval |
| 429 | `busy` | Too many runs or GPU busy |
| 502 | `backend` | File API or a backend failed |
| 503 | `unavailable` | File API or an action is unavailable |
| 507 | `no_space` | Disk limit reached |

## Service

| Route | Purpose |
|---|---|
| `GET /projects/health` | `{"ok": true, "service": "marvinos-projects", "version": "...", "api_version": 1}` |
| `GET /projects/status` | Adapter in use, File API features, limits |
| `GET /projects/options` | Chat models and voices for settings |
| `GET /projects/events?after=<seq>&wait=25` | Change events |

```json
{"events": [{"seq": 12, "type": "active.changed", "time": "...", "data": {"project_id": "p_3f9c2a7d1b6e4c08"}}],
 "next": 12, "reset": false}
```

Types: `active.changed`, `project.created`, `project.changed`,
`project.removed`, `asset.added`, `workflow.changed`, `run.changed`,
`trigger.changed`, `draft.changed`. Without `after`, only the current `next`
is returned. `reset: true` means events were missed and the client should
reload. `wait` is at most 60 seconds.

## Projects

| Route | Body |
|---|---|
| `GET /projects/items?archived=false` | `archived=true` includes archived projects |
| `POST /projects/items` | `{name, description?, brief?, parent_id?, template?, settings?, activate?}` |
| `POST /projects/adopt` | `{path, name?}` |
| `POST /projects/rescan` | `{deep?}` rebuilds the index from manifests |
| `POST /projects/duplicates/resolve` | `{path}` gives the copy at `path` a new id |
| `GET /projects/tree?archived=false` | `{"tree": [...], "active": "p_…", "problems": [...]}` with nested `children` |
| `GET /projects/templates` | `{"templates": [{id, name, description, brief, settings, folders, workflows}]}` |
| `GET /projects/items/{id}` | One project |
| `PATCH /projects/items/{id}` | `{description?, settings?, revision?}` |
| `POST /projects/items/{id}/rename` | `{name}` |
| `POST /projects/items/{id}/move` | `{parent_id}` or `{parent_id: null, location?}` |
| `POST /projects/items/{id}/archive` | |
| `POST /projects/items/{id}/restore` | |
| `POST /projects/items/{id}/remove` | Removes from the list and keeps files |
| `POST /projects/items/{id}/trash` | `{confirm: "<project name>"}` |

```json
{"id": "p_3f9c2a7d1b6e4c08", "name": "Summer Launch", "description": "",
 "root": "/home/<user>/Projects/Summer Launch", "parent_id": null, "depth": 1,
 "archived": false, "created_at": "...", "updated_at": "...", "revision": 3,
 "template": "blank", "settings": {"web_policy": "never"},
 "effective_settings": {"web_policy": {"value": "never", "source": "p_3f9c2a7d1b6e4c08",
                                       "source_name": "Summer Launch"}},
 "children": []}
```

`GET /projects/items` returns `{"projects": [...], "problems": [...]}`.
A problem is `{"kind": "duplicate|corrupt|missing|unsupported", "path": "...", "id": "...", "detail": "..."}`.

In `PATCH`, a setting value of `null` removes the override. A stale
`revision` returns 409.

| Setting | Values | Default |
|---|---|---|
| `chat_model` | Model name or `""` | `""` |
| `search_scope` | `project`, `own`, `everywhere` | `project` |
| `web_policy` | `allow`, `ask`, `never` | `ask` |
| `generated_as_sources` | boolean | `true` |
| `image_size` | `WxH`, 256-2048 | `1024x1024` |
| `music_duration` | 5-60 | `30` |
| `office_format` | `odf`, `ooxml` | `odf` |
| `voice` | Voice id or `""` | `""` |

`source` is the id of the project that set the value, or `"default"`.
`everywhere` applies to Chat. Workflows always stay inside the project.
Moving a project keeps its effective web policy when the new place would
loosen it.

### Active project

`GET /projects/active` returns `{"project_id": "p_…", "project": {...}, "changed_at": "..."}`.
`PUT /projects/active` takes `{"project_id": "p_…"}` or `{"project_id": null}`.

### Brief and context

| Route | Body |
|---|---|
| `GET /projects/items/{id}/brief` | Returns `{text, hash, effective, truncated}` |
| `PUT /projects/items/{id}/brief` | `{text, hash}`. A stale `hash` returns 409 |
| `POST /projects/items/{id}/brief/decisions` | `{text, approved: true}` |
| `GET /projects/items/{id}/context` | Resolved context, see `file-api-projects.md` |
| `POST /projects/items/{id}/open-chat` | Opens desktop Chat in this project |

## Files and assets

File references are relative to the project root, such as `Images/mug.png`.
Files in an ancestor's `Shared/` folder are `@shared/<ancestor id>/Shared/<name>`.

| Route | Body |
|---|---|
| `GET /projects/items/{id}/files?path=Images` | Folder listing |
| `GET /projects/items/{id}/files/recent?limit=10` | Newest files |
| `GET /projects/items/{id}/files/content?path=` | Bytes, with `Range` support |
| `GET /projects/items/{id}/files/preview?path=` | `{kind, text?, asset?}` |
| `POST /projects/items/{id}/files/import` | `{source, folder?}` copies a file from the home folder |
| `POST /projects/items/{id}/files/upload` | `{name, content_base64, folder?}` |
| `POST /projects/items/{id}/save` | `{kind: "answer"|"research"|"note", title, text, origin?, web_sources?}` |
| `GET /projects/items/{id}/assets?q=&limit=` | Asset records, newest first |
| `POST /projects/items/{id}/assets` | Record a file another app wrote |
| `GET /projects/items/{id}/assets/{asset_id}` | One record with `history` |
| `GET /projects/items/{id}/assets/{asset_id}/again` | `{action, params}` to make another |

A listing entry is `{"name", "path", "type": "file"|"folder", "size", "modified", "kind", "asset_id", "project_id"}`.

An asset record:

```json
{"id": "a_91c0d2e3f4a5", "path": "Images/mug.png", "sha256": "…", "size": 182044,
 "kind": "image", "created_at": "...", "origin": "workflow", "action": "image.generate",
 "prompt": "A ceramic mug", "params": {"prompt": "A ceramic mug"}, "model": "flux2-klein-4b",
 "seed": 42, "sources": [], "run_id": "r_…", "step_id": "cover", "workflow_id": "deck",
 "web_sources": [], "status": "present"}
```

`status` is `present`, `modified`, `missing`, or `replaced`. A file moved inside the
project is found again by its hash.

## Actions

`GET /projects/actions` returns `{"adapter": "native|interim|none", "actions": [...]}`
in the shape of the `/actions` registry, plus the built-in steps.
`?refresh=1` checks availability again.

`POST /projects/items/{id}/actions/{action}` with
`{params, output_subfolder?, output_name?, web_confirmed?, consent?}` starts a
one-step run and returns it.

## Workflows

The format is defined by [`workflow.schema.json`](../src/marvinos_projects/data/workflow.schema.json)
and described in [`workflows.md`](workflows.md).

| Route | Body |
|---|---|
| `GET /projects/workflow-schema` | JSON Schema |
| `GET /projects/items/{id}/workflows` | `{"workflows": [...]}`, own and inherited |
| `POST /projects/items/{id}/workflows` | `{workflow}` or `{template}` creates one under a free id |
| `GET /projects/items/{id}/workflows/{wid}` | `{id, workflow, source, source_name, inherited, approved, hash, input_schema}` |
| `PUT /projects/items/{id}/workflows/{wid}` | `{workflow, hash?}` saves and approves. `hash: ""` requires that it is new |
| `DELETE /projects/items/{id}/workflows/{wid}` | Moves the file to the project's history |
| `POST /projects/items/{id}/workflows/validate` | `{workflow, inputs?}` dry run |
| `POST /projects/items/{id}/workflows/import` | `{workflow}` saved unapproved |
| `POST /projects/items/{id}/workflows/{wid}/approve` | `{hash}` |
| `GET /projects/library` | `{"templates": [...]}` |
| `GET /projects/library/{wid}` | One template |
| `PUT /projects/library/{wid}` | `{workflow, imported?}` |
| `DELETE /projects/library/{wid}` | Remove a user template |

Saving accepts workflows whose actions are unavailable right now. Starting one does not.

A dry run returns `{"valid": true, "errors": [], "warnings": [], "plan": [{"step": "...", "action": "...", "title": "...", "depends_on": [], "gpu_group": "text", "needs_approval": "", "destination": "Notes"}]}`.

## Runs

| Route | Body |
|---|---|
| `POST /projects/items/{id}/runs` | `{workflow_id, inputs?, origin?: "manual"|"chat"|"cli", web_confirmed?, consent?}` |
| `GET /projects/runs?project_id=&state=&limit=` | `{"runs": [...]}`, newest first, without step details |
| `GET /projects/runs/{rid}` | Run with steps and logs |
| `POST /projects/runs/{rid}/cancel` | |
| `POST /projects/runs/{rid}/retry` | Retry from the failed step |
| `POST /projects/runs/{rid}/resume` | `{step?, decision?: "retry"|"skip"}` |
| `POST /projects/runs/{rid}/review` | `{step, decision: "approve"|"reject", choice?}` where `choice` is an index into `review.choices` |

```json
{"id": "r_8c1f0a2b3c4d", "project_id": "p_…", "workflow_id": "research-brief",
 "name": "Research brief", "state": "waiting_review", "origin": "manual",
 "inputs": {"topic": "tides"}, "created_at": "...", "started_at": "...", "finished_at": null,
 "error": "", "partial": false,
 "steps": [{"id": "check", "action": "review", "state": "waiting_review", "attempt": 1,
            "inputs": {}, "outputs": {}, "error": "", "started_at": "...", "finished_at": null,
            "review": {"kind": "review", "message": "Use this outline?", "show": "...", "choices": []}}],
 "files": [{"path": "Research/tides.md", "step": "research", "partial": false}],
 "logs": [{"time": "...", "step": "research", "level": "info", "message": "Started"}]}
```

Run states: `queued`, `running`, `waiting_gpu`, `waiting_review`,
`succeeded`, `failed`, `cancelled`, `interrupted`. Steps also use `pending`
and `skipped`. Steps inside a `for_each` are named `<loop>.<index>.<step>`.
`review.kind` is `review`, `web`, or `consent`. `review.files` is true when
the choices or the shown value are files.

## Drafts

| Route | Body |
|---|---|
| `POST /projects/items/{id}/drafts` | `{description, deep_thinking?}`. Returns 202 with the draft |
| `GET /projects/drafts?project_id=&options=1` | `{"drafts": [...]}`, plus `options` on request |
| `GET /projects/drafts/{did}` | One draft |
| `POST /projects/drafts/{did}/approve` | `{workflow?}` saves the reviewed draft, or the edited version given |
| `DELETE /projects/drafts/{did}` | Discard, or stop drafting |

```json
{"id": "d_1a2b3c4d5e6f", "project_id": "p_…", "state": "ready", "description": "...",
 "deep_thinking": false, "workflow": {...}, "errors": [], "warnings": [], "attempts": 2,
 "error": "", "created_at": "..."}
```

`state` is `drafting`, `ready`, or `failed`. A `ready` draft may still list
`errors` that the user has to fix. One draft is written at a time (429
otherwise). `deep_thinking: true` is the user's consent for that one draft.

## Triggers

| Route | Body |
|---|---|
| `GET /projects/triggers?project_id=` | `{"triggers": [...]}` |
| `POST /projects/items/{id}/triggers` | `{workflow_id, kind, schedule?, folder?, pattern?, file_input?, inputs?, min_interval?, max_per_day?, missed?, enabled?}` |
| `GET /projects/triggers/{tid}` | One trigger |
| `PATCH /projects/triggers/{tid}` | Any of the fields above |
| `DELETE /projects/triggers/{tid}` | |

```json
{"id": "t_5e6f7a8b9c0d", "project_id": "p_…", "workflow_id": "digest", "kind": "schedule",
 "schedule": {"daily_at": "08:30", "days": [0, 1, 2, 3, 4]}, "folder": "", "pattern": "",
 "file_input": "", "inputs": {}, "min_interval": 60, "max_per_day": 10, "missed": "skip",
 "enabled": true, "summary": "Mon, Tue, Wed, Thu, Fri at 08:30", "status": "",
 "next_run": "...", "last_run": null, "last_run_id": "", "runs_today": 0, "created_at": "..."}
```

- `kind: "schedule"` takes `{"every_minutes": 15-43200}` or
  `{"daily_at": "HH:MM", "days": [0-6]}`, in local time with 0 as Monday.
- `kind: "folder"` takes `folder`, an optional glob `pattern`, and
  `file_input`, the workflow input that receives the file (default: the first
  file input).
- `min_interval` is 30-86400 seconds. `max_per_day` is 1-100.
- `missed` is `skip` (default) or `once`.
- Triggers are off unless `enabled` is true. Turning one on needs an approved
  workflow (428 otherwise).

## Calls from Chat

When File API marks a call with `X-MarvinOS-Projects-Client: chat`, reads are
allowed and changes are limited to: setting the active project, creating a
project without a brief or settings, starting, cancelling, and reviewing runs,
validating a workflow, saving text, recording assets, and adding a confirmed
decision. Everything else returns 403. Runs started this way have origin
`chat`.

## Limits

| Limit | Value |
|---|---|
| JSON body | 2 MiB (upload 48 MiB, three at a time), 64 levels deep |
| Connections | 64 at once, of which 40 may wait on `/events` (429 beyond that) |
| Projects | 2000 |
| Workflows | 500 per project and 500 in the library, 512 KiB each |
| Imported file | 2 GiB |
| Served file | 512 MiB |
| Brief file / effective brief | 100,000 / 4,000 characters |
| Project depth | 4 |
| Steps per workflow | 40 |
| `for_each` items | 20 |
| Executed steps per run | 200 |
| Active time per run | 4 hours, and 1 hour per step |
| Filled-in value of one parameter | 4,000,000 characters |
| Text passed through the sanitizer | 12,000 characters per value |
| Free disk space kept | 512 MiB |
| Run history | The last 500 finished runs |
| Waiting for the GPU | 1 hour per step |
| Bytes written per run | 2 GiB |
| Concurrent runs | 3, with 50 queued |
| Triggers turned on | 20 |
