# File API contract for MarvinOS Projects

Contract version **1**. This document says what AIFS implements so that Chat,
Files, the Web Console, and every generator work inside MarvinOS projects.
The service's own API is in [`api.md`](api.md).

MarvinOS Projects decides what happens and where results go. AIFS carries it out.

All routes are on `/run/marvinos/file-api.sock` with the usual
`x-marvinos-token` and `SO_PEERCRED` identity. Browsers use
`/api/file-api/...` on the Web Console. No listen port is added.

## 1. Versioning and discovery

`GET /projects/capabilities` is answered by File API itself:

```json
{"contract_version": 1, "service_installed": true,
 "features": ["forwarding", "chat", "search", "brief", "output_routing",
              "web_policy", "save", "actions", "batches", "indexing", "intents", "ui"]}
```

File API lists only the features it implements. Projects uses a feature only
when it is listed, and falls back to its interim behavior otherwise. Additive
fields keep version 1. Breaking changes raise `contract_version`.

## 2. Forwarding to the service

File API forwards `/projects/{path}` unchanged to the caller's service,
except `/projects/capabilities`. Methods: `GET`, `POST`, `PUT`, `PATCH`, `DELETE`.

- Derive the uid only from the authenticated caller. Never accept a uid from
  the path, query, body, or an untrusted header. Refuse uid < 1000.
- Forward the method, path, query, body, `Content-Type`, `Range`, and
  `X-Projects-Request`. Drop `x-marvinos-token`, `Authorization`, `Cookie`,
  and every other `X-MarvinOS-*` header from the caller.
- Add `X-MarvinOS-Projects-Via: local` or `web`, and
  `X-MarvinOS-Projects-Client: <name>` when File API itself calls (for
  example `chat`). The service trusts these only from a root peer.
- Stream responses back with their status and the headers `Content-Type`,
  `Content-Disposition`, `Content-Range`, `Accept-Ranges`,
  `X-Content-Type-Options`, `Content-Security-Policy`,
  `Cross-Origin-Resource-Policy`, and `Cache-Control`. Send request bodies
  with `Content-Length`; the service does not accept chunked bodies.
  Do not buffer whole files in memory.
- Reject paths containing `..` or encoded slashes.
- Unknown fields are rejected by the service with 400.
- If the package is missing or the service cannot start, return
  `503 {"detail": "MarvinOS Projects is not available"}`. Chat, Files, and
  generators then behave exactly as they do without Projects.

### Reaching the service

| Case | Socket |
|---|---|
| User manager running | `/run/user/<uid>/marvinos-projects/projects.sock` (socket activated) |
| No user manager | `/run/marvinos-projects-<uid>/projects.sock` |

Before connecting, check with `lstat` that the folder and socket belong to
`<uid>` and are not symlinks. After connecting, check that the peer uid is
`<uid>`.

### Starting the service on demand

For headless and Web Console-only users:

1. If `/run/user/<uid>/marvinos-projects/projects.sock` exists, use it.
2. Otherwise grant that uid read access to the token file and access to
   `/run/marvinos` and the File API socket with POSIX ACLs. Do not grant
   config write access or group membership for this purpose.
3. Start the same service outside File API's memory cgroup:

```bash
systemd-run --collect --unit=marvinos-projects-<uid> --uid=<uid> --gid=<gid> \
  --property=RuntimeDirectory=marvinos-projects-<uid> \
  --property=RuntimeDirectoryMode=0700 --property=NoNewPrivileges=yes \
  --setenv=HOME=<home> --setenv=XDG_RUNTIME_DIR=/run/marvinos-projects-<uid> \
  -- /usr/bin/marvinos-projects serve --socket /run/marvinos-projects-<uid>/projects.sock
```

4. Wait up to 10 seconds for the socket.

The service holds an exclusive lock in the user's state folder. If another
instance holds it, the new one exits with status 75 and File API retries
discovery. The lock file records the holder's socket path.

After a reboot, File API may start the service for each user whose
`~/.local/share/marvinos-projects/pending` marker exists, so armed triggers
and interrupted runs continue.

## 3. Project context

File API reads `GET /projects/items/{id}/context` from the service. Cache it
for at most 5 seconds, or until the next event from `GET /projects/events`.

```json
{"contract_version": 1, "id": "p_3f9c2a7d1b6e4c08", "name": "Trailer",
 "breadcrumb": [{"id": "p_0a1b2c3d4e5f6071", "name": "Summer Launch"},
                {"id": "p_3f9c2a7d1b6e4c08", "name": "Trailer"}],
 "root": "/home/<user>/Projects/Summer Launch/Subprojects/Trailer",
 "output_dirs": {"documents": ".../Documents", "images": ".../Images", "audio": ".../Audio",
                 "video": ".../Video", "code": ".../Code", "research": ".../Research",
                 "notes": ".../Notes"},
 "archived": false,
 "read_roots": [".../Subprojects/Trailer", ".../Summer Launch/Shared"],
 "search_roots": [".../Subprojects/Trailer", ".../Summer Launch/Shared"],
 "exclude_roots": [],
 "settings": {"chat_model": "", "search_scope": "project", "web_policy": "ask",
              "generated_as_sources": true, "image_size": "1024x1024",
              "music_duration": 30, "office_format": "odf", "voice": ""},
 "brief": "## Summer Launch\n...\n\n## Trailer\n...", "brief_truncated": false,
 "revision": 4}
```

`read_roots` is every folder actions may read, including everything below
each root. `search_roots` is the part search covers, minus `exclude_roots`. Always exclude `.marvinos-project/` and other hidden folders.
File API must re-check that every root is inside the caller's home and is
not a symlink before writing.

## 4. Chat, search, and ask

| Route | Addition |
|---|---|
| `POST /chat/sessions` | Optional `project_id`. Stored on the session and returned in session objects |
| `GET /chat/sessions?project_id=` | Only that project's sessions. `project_id=none` lists sessions without one. Each row includes `project_id` |
| `POST /chat/launch` | Optional `project_id`. Chat opens a new conversation in that project |
| `GET /search`, `POST /chat/search` | Optional `project_id` |
| `POST /ask`, `/ask/prepare`, `/ask/stream` | Optional `project_id` |
| `POST /chat/ask` and other one-shot turns | Optional `project_id` |
| Turn and search bodies | `search_everywhere: true` lifts the scope for that one turn |

Rules:

- The client that starts a conversation reads `GET /projects/active` and
  sends `project_id`. File API never applies the active project implicitly.
  Sessionless calls without `project_id`, such as Coder's fallback, behave as
  before.
- `project_id` is fixed for the life of a session. Switching projects starts
  a new session.
- `resume_prior` only considers sessions with the same `project_id`, and
  sessions without one only resume other sessions without one.
- An unknown `project_id` returns 404. An archived project returns 409.
  Sending both `project_id` and `restrict_path` returns 400.
- When the session has no `chat_model`, use `settings.chat_model` if installed.
- `search_scope: "everywhere"` means no restriction. Otherwise search covers
  the union of `search_roots` minus `exclude_roots`. Fleet scope is not used
  inside a project unless `search_everywhere` is set.
- When `generated_as_sources` is false, leave generated files out of sources.
  When true, do not discount them.
- If the project disappears mid-conversation, keep the transcript readable
  and refuse further generation in that session.

## 5. Brief

Put `brief` into the system prompt of Chat turns, deep thinking, and every
image, music, code, and Office planner. The brief is written by the user and
is trusted guidance. Do not sanitize it. It is at most 4000 characters.
Later sections take precedence over earlier ones.

The brief guides content only. It never changes destinations, read roots, or
the web policy. Never send the brief to a web search engine.

## 6. Web policy

| Policy | Behavior in a project session |
|---|---|
| `allow` | As today |
| `ask` | Never search the web without confirmation for that turn. `auto` returns a clarifying question. Clients may send `web_confirmed: true` on the turn |
| `never` | `auto` stays local. `web` and `rag-web` return 403. Office planners skip the web |

## 7. Output routing and saving

In a project session, generated files go to `output_dirs`:

| Producer | Folder |
|---|---|
| Image | `images` |
| Music, speech | `audio` |
| Video | `video` |
| Code | `code` |
| Office, including kept staged files | `documents` |

Create the folder when needed, write as the user, never overwrite, and add
`-2`, `-3` on conflict. Apply `settings.image_size`, `music_duration`,
`office_format`, and `voice` when the request does not specify them.

After writing, record each file with `POST /projects/items/{id}/assets`:

```json
{"path": "Images/mug.png", "origin": "chat", "action": "image.generate",
 "prompt": "A ceramic mug", "params": {"prompt": "A ceramic mug"},
 "model": "flux2-klein-4b", "seed": 42, "sources": [], "idempotency_key": "chat:<session>:<turn>:0"}
```

`POST /generate/image`, `/generate/music`, `/generate/code`, and `/office/run`
accept an optional `project_id` with the same routing.

### Save to project

Chat keeps web results out of storage by default. Offer an explicit
**Save to project** action on answers and web research. It calls
`POST /projects/items/{id}/save`:

```json
{"kind": "research", "title": "Tide tables", "text": "...", "origin": "chat",
 "web_sources": [{"url": "https://example.org/tides", "title": "Tides",
                  "source_name": "Example", "source_tier": "primary",
                  "retrieved_at": "2026-12-30T12:00:00Z"}]}
```

`kind` is `answer` (saved in `Notes/`) or `research` (saved in `Research/`).

Offer **Add this decision to the brief**, which calls
`POST /projects/items/{id}/brief/decisions` with `{"text": "...", "approved": true}`
only after the user confirms the exact text.

## 8. Action registry

`GET /actions`

```json
{"contract_version": 1, "actions": [
  {"id": "image.generate", "title": "Generate an image",
   "description": "Draw one image from a prompt.", "category": "images",
   "input_schema": {"type": "object", "additionalProperties": false,
     "required": ["prompt"],
     "properties": {"prompt": {"type": "string", "maxLength": 4000},
                    "seed": {"type": "integer", "minimum": 0}}},
   "output_schema": {"type": "object", "properties": {
     "file": {"type": "string", "format": "project-file"},
     "files": {"type": "array", "items": {"type": "string", "format": "project-file"}},
     "seed": {"type": "integer"}}},
   "available": true, "reason": "",
   "uses_gpu": true, "gpu_group": "image", "uses_network": false,
   "uses_model": true, "untrusted_output": false, "requires_consent": false,
   "writes": true, "timeout_seconds": 600}]}
```

| Field | Meaning |
|---|---|
| `category` | Output folder key, or `""` |
| `input_schema`, `output_schema` | Self-contained JSON Schema without `$ref`. `"format": "project-file"` marks file paths |
| `available`, `reason` | Whether this host can run it, and a plain-language reason if not |
| `uses_gpu`, `gpu_group` | Actions in one group share a loaded model: `text`, `vision`, `deep`, `image`, `music`, `video`, `code` |
| `uses_network` | Subject to the web policy |
| `uses_model` | Text inputs reach a model, so untrusted text must be sanitized first |
| `untrusted_output` | Output text comes from files, the web, or recordings |
| `requires_consent` | The user must approve each use |
| `writes` | Creates files |

Projects runs only actions on its allowlist. The registry must not include
shell, script, eval, delete, overwrite, Vision deletion, or admin actions.

### Actions

Every writing action returns `file` (the main file) and `files`.

| ID | Inputs | Outputs | GPU group |
|---|---|---|---|
| `files.search` | `query`, `limit` 1-50, `mode` | `files`, `results[{file,title,snippet}]`, `count` | `text` |
| `files.read` | `file`, `max_chars` | `text`, `truncated` | |
| `files.ask` | `question`, `limit` | `text`, `files` | `text` |
| `llm.generate` | `prompt`, `context`, `instructions`, `output` (`text`/`list`), `max_items` | `text`, `items` | `text` |
| `llm.deep_think` | `prompt`, `context`, `effort` | `text` | `deep` |
| `vision.describe` | `file`, `question` | `text` | `vision` |
| `web.research` | `query`, `max_pages` 1-8 | `text`, `sources`, `file`, `files` | |
| `text.sanitize` | `text` | `text`, `removed_count` | `text` |
| `speech.transcribe` | `file` | `text` | |
| `speech.synthesize` | `text`, `voice` | `file`, `files` | |
| `image.generate` | `prompt`, `seed`, `width`, `height` | `file`, `files`, `seed` | `image` |
| `image.edit` | `file`, `prompt`, `references`, `mask`, `strength`, `seed` | `file`, `files`, `seed` | `image` |
| `music.generate` | `caption`, `lyrics`, `duration` | `file`, `files` | `music` |
| `music.cover`, `music.repaint` | `file`, `caption`, `lyrics` | `file`, `files` | `music` |
| `video.generate` | `prompt`, `seed`, `speed` | `file`, `files`, `seed` | `video` |
| `code.generate` | `prompt`, `filename` | `file`, `files`, `text` | `code` |
| `code.session` | `prompt`, `files` | `file`, `files`, `text` | `code` |
| `office.<action>` | Office input without `output_dir` and `inline` | `file`, `files`, `summary`; inspect returns `text`, `items` | |
| `vision.find_people` | `name`, `kind` | `files`, `results[{name,kind,count}]`, `count` | |

The exact schemas are in `src/marvinos_projects/catalog.py`.

Behavior File API guarantees:

- `files.ask` has no side effects. It never opens files, never uses the web,
  and sanitizes source text before the model sees it.
- `files.read` and `vision.describe` work on files that are not indexed yet.
- `llm.generate`, `llm.deep_think`, `files.ask`, `code.*`, and media actions
  receive the brief. For media prompts, fold the relevant style guidance into
  the prompt or accept the prompt as given.
- `web.research` prefers `visible_text` and saves a Markdown file in
  `Research/`.
- Action jobs stay inside the read roots even when `search_scope` is
  `everywhere`.
- `code.generate` saves source and never runs it.
- `code.session` copies `files` into a fresh sandbox folder with no network
  and publishes only new or changed files into a new subfolder of `Code/`.
  Originals are untouched.
- `video.generate` allows at least 20 minutes and passes the lease in
  `MARVINOS_GPU_LEASE`.
- `vision.find_people` is read only and limited to the read roots.

## 9. Action jobs

`POST /actions/{id}/jobs`

```json
{"project_id": "p_3f9c2a7d1b6e4c08", "params": {"prompt": "A ceramic mug", "seed": 42},
 "idempotency_key": "r_8c1f:cover:1", "output_subfolder": "drafts",
 "output_name": "cover", "priority": "background", "on_busy": "queue",
 "batch": "r_8c1f:image", "consent": false, "web_confirmed": false,
 "origin": {"kind": "workflow", "run_id": "r_8c1f", "step_id": "cover"}}
```

| Field | Meaning |
|---|---|
| `project_id` | Required. File API resolves destinations and read roots from it |
| `params` | Validated against `input_schema`. File paths are absolute and must be inside the read roots |
| `idempotency_key` | Required, up to 200 characters, unique per user |
| `output_subfolder` | Optional relative folder below the category folder. No `..`, no hidden parts |
| `output_name` | Optional file name stem |
| `priority` | `interactive` or `background` |
| `on_busy` | `queue` (default) waits in `waiting_gpu`; `reject` returns 429 |
| `batch` | Optional hint that more jobs of the same GPU group follow |
| `consent` | Required true for `requires_consent` actions |
| `web_confirmed` | Required true for network actions when the policy is `ask` |

Returns 202 with the job. Repeating a key with the same action, project, and
params returns 200 with the original job. Reusing a key with different
content returns 409.

```json
{"job_id": "j_51ab", "action": "image.generate", "project_id": "p_3f9c2a7d1b6e4c08",
 "idempotency_key": "r_8c1f:cover:1", "status": "succeeded", "progress": "",
 "created": 1798632000.0, "started": 1798632001.0, "finished": 1798632030.0,
 "result": {"output": {"file": "/home/<user>/Projects/A/Images/cover.png",
                       "files": ["/home/<user>/Projects/A/Images/cover.png"], "seed": 42},
            "files": [{"path": "/home/<user>/Projects/A/Images/cover.png", "kind": "image",
                       "sha256": "…", "size": 182044, "prompt": "A ceramic mug",
                       "params": {"prompt": "A ceramic mug", "seed": 42},
                       "model": "flux2-klein-4b", "seed": 42, "sources": [],
                       "web_sources": []}],
            "model": "flux2-klein-4b", "warnings": []},
 "error": null}
```

`status`: `queued`, `waiting_gpu`, `running`, `succeeded`, `failed`,
`cancelled`, `interrupted`. Failures carry
`error: {"status": 502, "detail": "...", "retryable": true}`.

| Route | Purpose |
|---|---|
| `GET /actions/jobs/{job_id}?wait_seconds=0-60` | Status, optionally waiting for a change |
| `GET /actions/jobs?idempotency_key=` | `{"jobs": [...]}`, empty when unknown |
| `POST /actions/jobs/{job_id}/cancel` | Cancel. 409 when already finished |
| `GET /actions/events?after=<seq>&wait_seconds=0-60` | `{"events": [{"seq": 7, "job_id": "...", "status": "running"}], "next": 7}` |
| `POST /actions/batches/{batch}/end` | No more jobs in this batch; restore resident models |

- Keep job records and idempotency keys on disk for at least 7 days.
- After a File API restart, a job that was running becomes `interrupted`
  unless its outcome is known.
- Files are written atomically inside the project. File API never takes a
  destination from model output.
- Projects records the assets for jobs it starts. File API records assets
  only for jobs started by other clients.

### GPU

- File API owns the GPU. Projects takes no lease.
- `on_busy: "reject"` returns `429` with `Retry-After` and
  `{"detail": "...", "retry_after": 5}`.
- Background jobs yield to interactive Chat. Do not start a background GPU
  job while Chat holds the lease or within a few seconds after a Chat turn.
- Consecutive jobs with the same `batch` and GPU group may keep the
  generator loaded. End the batch after 30 idle seconds, on
  `POST /actions/batches/{batch}/end`, or when interactive work arrives.
- Show `marvinos-projects` as the lease owner for workflow jobs.

## 10. Indexing

`POST /actions/index`

```json
{"project_id": "p_3f9c2a7d1b6e4c08",
 "files": [{"path": "/home/<user>/Projects/A/Audio/theme.wav",
            "text": "warm acoustic folk\n<lyrics>", "generated": true}]}
```

Returns `202 {"queued": 1}`. Index these files promptly and attach `text`
(prompt, caption, lyrics) so generated media is searchable. Remember
`generated` for the `generated_as_sources` setting. Projects sends this for
files its workflows write and for imported, saved, and recorded files. This is a user route
limited to the caller's project, unlike `/ops/reprocess`.

## 11. Chat intents

| Intent | Example | Service call |
|---|---|---|
| Switch project | "Switch to the Trailer project" | `PUT /projects/active` |
| Report project | "Which project am I in?" | `GET /projects/active` |
| Create project | "Create a project called Garden" | `POST /projects/items` after confirmation |
| Run workflow | "Run the research brief workflow" | `POST /projects/items/{id}/runs` with `origin: "chat"` |
| Check workflow | "How is my workflow going?" | `GET /projects/runs?project_id=` |
| Cancel workflow | "Cancel that workflow" | `POST /projects/runs/{id}/cancel` |
| Approve step | "Approve the outline" | `POST /projects/runs/{id}/review` |

Send `X-MarvinOS-Projects-Client: chat` on these calls. The service then
treats inputs as untrusted and allows only the changes listed here and in
section 7. A project created this way cannot carry a brief or settings.
Set `web_confirmed` or `consent` only when the user agreed in that turn.
Only the user's own words trigger these intents, never file or web content.
Show what is being approved before approving. Return
`local_intent: "project"` and a `project` object with `id`, `name`, and any
`run_id`.

## 12. Picker and interface hosting

Add a compact project picker to Chat, Files, and the Web Console. It lists
`GET /projects/tree`, sets `PUT /projects/active`, offers "No project", and
follows `GET /projects/events`. Hide it when the service is unavailable.

### Hosting the interface

Serve the static files in `/usr/lib/marvinos-projects/ui/` at `/projects/`
on the Web Console, behind the PAM session.

- Serve `/projects/config.json` as
  `{"api_base": "/api/file-api", "host": "web", "console_url": "/"}`.
- Send `Content-Security-Policy: default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; frame-ancestors 'self'; object-src 'none'; base-uri 'none'`.
- Serve only files from that folder, with correct content types.
- The interface opens Chat with `postMessage({type: "marvinos-projects:open-chat", project_id}, location.origin)`
  when framed, and otherwise goes to `/?view=chat&project_id=<id>`.
  Accept the message only from the same origin and only with an id matching
  `p_[0-9a-f]{16}`.
- Reject cross-origin mutating requests to `/api/file-api/projects/`.
- Redirect `/projects` to `/projects/`. The page uses relative URLs and hash
  routes such as `#/p/<id>/runs/<run_id>`.
- The page sends `X-Projects-Request: 1` and a JSON body on every mutating
  request. Uploads can reach 48 MiB. It keeps one long poll of up to
  25 seconds open on `GET /projects/events`.
- Advertise `ui` in `GET /projects/capabilities` once hosted.
- On the desktop, `marvinos-projects ui --project <id>` opens the same
  interface. The launcher is `com.marvinos.Projects.desktop`.

### Project files in a browser

The service already sets safe headers. Preserve them. Inline display is
limited to raster images, audio, video, and plain text. Source files,
including HTML, are served as `text/plain`. Everything else, including SVG,
is `application/octet-stream` as an attachment. Every response carries
`X-Content-Type-Options: nosniff` and `Content-Security-Policy: sandbox`.
Do not serve project files through `/files/{id}/content` with their original
type from the Projects interface.

## 13. Other MarvinOS apps

Image, Music, Video, Voice, and Coder follow the active project in their own
windows. They talk to the user's service directly on
`$XDG_RUNTIME_DIR/marvinos-projects/projects.sock`, which needs no token, or
through File API once `forwarding` is advertised. Every mutating request
carries `X-Projects-Request: 1` and `Content-Type: application/json`.

1. Read `GET /projects/active` when the window opens, and follow
   `active.changed` and `project.*` from
   `GET /projects/events?after=<seq>&wait=25` on a background thread.
2. Show the project's name in the window and let the user opt out for that
   window.
3. When a job starts, read `GET /projects/items/{id}/context` and keep that
   id and context for the whole job. A later switch affects only later jobs.
4. Save the finished file into the matching `output_dirs` entry. Create the
   folder if needed. Publish atomically and never overwrite; add `-2`, `-3`.
   Keep intermediate files and JSON sidecars out of the project.
5. Record the file:

```json
POST /projects/items/{id}/assets
{"path": "/home/<user>/Projects/A/Images/mug.png", "origin": "app",
 "action": "image.generate", "prompt": "A ceramic mug",
 "params": {"prompt": "A ceramic mug", "width": 1024, "height": 1024},
 "model": "flux2-klein-4b", "seed": 42, "sources": [],
 "idempotency_key": "image:<unique job id>"}
```

`path` may be absolute or relative to the project. Use the action IDs and
parameter names from section 8 in `params`, so "make another like this"
works. `sources` are paths relative to the project.

| App | Folder | Actions | Default from `settings` |
|---|---|---|---|
| Image | `images` | `image.generate`, `image.edit` | `image_size` |
| Music | `audio` | `music.generate`, `music.cover`, `music.repaint` | `music_duration` |
| Video | `video` | `video.generate` | |
| Voice | `audio` for recordings, `notes` for memos | `voice.record`, `speech.transcribe` | `voice` |
| Coder | `code` | `code.generate`, `code.session` | |

- With no active project, no socket, or any error reaching the service, the
  app behaves exactly as before. Use short timeouts and never block the
  window on the service.
- If the project is gone when a job finishes, save to the app's usual folder
  and say so.
- Command-line and worker entry points that File API calls must not follow
  the active project on their own. File API chooses their destination.
- Apply a project default only until the user picks another value.

## 14. Errors and limits

Errors are `{"detail": "..."}`.

| Status | When |
|---|---|
| 400 | Invalid input or unknown field |
| 401 | No identity |
| 403 | Path outside the read roots, web policy `never`, missing consent |
| 404 | Unknown project, action, or job |
| 409 | Idempotency conflict, archived project, finished job |
| 413 | Body too large |
| 429 | GPU busy or too many jobs |
| 502 | Backend failed |
| 503 | Service or action unavailable |
| 504 | Timeout |

Limits: request body 2 MiB, 100 queued jobs per user, `wait_seconds` at most
60, idempotency keys kept 7 days.
