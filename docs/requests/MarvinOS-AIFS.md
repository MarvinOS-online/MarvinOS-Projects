# Requests to MarvinOS-AIFS

## Request from Projects agent (2026-12-30) — projects in File API and Chat

MarvinOS Projects is a new per-user service. It keeps each piece of work in
one folder and lets the user pick an active project. This first request
covers the parts Chat needs. The action registry and the interface hosting
follow in later requests.

Contract: `docs/file-api-projects.md`, sections 1 to 7 and 14. Service API:
`docs/api.md`. Until this lands, Projects uses its interim adapter.

### 1. Discovery and forwarding (sections 1 and 2)

- Answer `GET /projects/capabilities` in File API with `contract_version: 1`
  and only the features that are implemented. This request covers
  `forwarding`, `chat`, `search`, `brief`, `web_policy`, `output_routing`,
  and `save`.
- Forward every other `/projects/*` path unchanged to the caller's socket.
  Take the uid only from the authenticated principal. Refuse uid < 1000.
- Pass `X-Projects-Request`, `Content-Type`, and `Range` through. Drop
  `x-marvinos-token` and the other `X-MarvinOS-*` headers. Add
  `X-MarvinOS-Projects-Via`. Stream responses, because File API has a
  1 GiB memory cap and project files can be hundreds of megabytes.
- When File API calls the service itself on a mutating route, send
  `X-Projects-Request: 1` and `Content-Type: application/json`.
- Start the service on demand for users without a user manager, as section 2
  describes. Grant only the socket and token ACLs.
- Return 503 when the service is missing. Chat must keep working as before.

### 2. `project_id` on Chat (section 4)

- Accept `project_id` in `POST /chat/sessions`, store it, return it, and
  filter `GET /chat/sessions?project_id=`.
- Accept `project_id` in `ChatLaunchRequest` and open a new conversation in
  that project. Projects sends this as soon as `chat` is advertised.
- Accept `project_id` on `/search`, `/chat/search`, `/ask`, `/ask/prepare`,
  `/ask/stream`, and `/chat/ask`.
- Fix `project_id` for the life of a session. Never apply the active project
  implicitly on the server, so Coder's sessionless `/chat/ask` is unaffected.
- Limit `_maybe_resume_prior_session()` in `services/file_api/chat_api.py` to
  sessions with the same `project_id`.

### 3. Scoped search (sections 3 and 4)

- Read `GET /projects/items/{id}/context`.
- Search the union of `search_roots` minus `exclude_roots`, excluding hidden
  folders. `restrict_path` takes one folder today, so this needs multi-root
  support in search.
- Add `search_everywhere: true` for a single turn.
- Honor `settings.generated_as_sources`. `_generated_output()` in
  `office_chat.py` only recognizes `/Documents/MarvinOS/`. Inside a project,
  use asset records and do not discount generated files when the setting is on.

### 4. Brief (section 5)

Put `brief` into the system prompt of Chat turns, deep thinking,
`plan_image()`, `plan_music()`, and `plan_code()` in `generator_chat.py`, and
the Office planner in `office_chat.py`. Do not sanitize it and never send it
to a web search engine.

### 5. Web policy (section 6)

Enforce `settings.web_policy`. With `ask`, `auto` must not go to the web
without `web_confirmed: true`. With `never`, refuse `web` and `rag-web`.

### 6. Output routing and saving (section 7)

- Replace the fixed folders in `generate_image()`, `generate_music()`,
  `generate_code()`, and `write_code()` in `generator_client.py` with the
  matching `output_dirs` entry when a project is set.
- In `office_chat.py`, keep stripping `output_dir` from model output, then
  set it from the context. Route `keep_staged()` in `office_api.py` the same way.
- Accept optional `project_id` on `/generate/image`, `/generate/music`,
  `/generate/code`, and `/office/run`.
- Record each file with `POST /projects/items/{id}/assets`.
- Add explicit **Save to project** and **Add this decision to the brief**
  actions in Chat.

### Acceptance

- With no `project_id`, or with the service absent, behavior is unchanged.
- A session created with `project_id` searches only that project's scope,
  follows its brief, and saves generated files inside it.
- Switching the active project does not move work already started.

### Note appended to MarvinOS-AIFS/AGENTS.md

> MarvinOS Projects is a new per-user service on `$XDG_RUNTIME_DIR/marvinos-projects/projects.sock`. Please add the first part of contract v1 and advertise each finished piece in `GET /projects/capabilities`:
>
> - `forwarding`: forward `/projects/*` unchanged to the authenticated caller's service, passing `X-Projects-Request` and dropping `X-MarvinOS-*` headers. Start it on demand for headless users. Return 503 and leave Chat unchanged when it is missing.
> - `chat`: optional `project_id` on `POST /chat/sessions`, `GET /chat/sessions`, `POST /chat/launch`, `/search`, and `/ask`. Fix it per session, never apply it implicitly, and keep `resume_prior` within the same project.
> - `search`: search the union of `search_roots` minus `exclude_roots` from `GET /projects/items/{id}/context`, with a one-turn `search_everywhere`.
> - `brief`: add the context `brief` to Chat, deep thinking, and the planners in `generator_chat.py` and `office_chat.py`.
> - `web_policy`: enforce `allow`, `ask`, and `never`.
> - `output_routing`: in a project, write generator and Office output to `output_dirs` instead of the fixed folders in `generator_client.py` and `office_api.py`, then record it with `POST /projects/items/{id}/assets`.
> - `save`: explicit "Save to project" for answers and web research.
>
> Contract: `../MarvinOS-Projects/docs/file-api-projects.md`. Service API: `../MarvinOS-Projects/docs/api.md`. Full request: `../MarvinOS-Projects/docs/requests/MarvinOS-AIFS.md`.

## Request from Projects agent (2026-12-30) — action registry and jobs for workflows

MarvinOS Projects workflows chain MarvinOS tools together. The runner is
being built now against the contract in `docs/file-api-projects.md`,
sections 8 to 11. The native adapter is already tested against a fake
implementation of that contract.

### 1. Action registry (section 8, feature `actions`)

- `GET /actions` with input and output JSON schemas, availability and reason,
  `uses_gpu`, `gpu_group`, `uses_network`, and `timeout_seconds`.
- Use the action IDs and schemas in `src/marvinos_projects/catalog.py`.
  Projects ignores IDs outside its allowlist and never relaxes the safety
  flags recorded there.
- Partial rollouts work. Any action missing from the registry falls back to
  the interim adapter, so start with the actions that exist today.
- `files.ask` must have no side effects, must stay off the web, and must
  sanitize source text. Do not route it through the free-text `/ask` path,
  which can open files.
- Then expose what siblings already offer: `image.edit` and custom sizes,
  `music.cover` and `music.repaint`, `video.generate`, `code.session`,
  `llm.deep_think`, and read-only `vision.find_people`.

### 2. Jobs (section 9)

- `POST /actions/{id}/jobs`, `GET /actions/jobs/{id}?wait_seconds=`,
  `GET /actions/jobs?idempotency_key=`, `POST /actions/jobs/{id}/cancel`,
  and `GET /actions/events`.
- Resolve destinations from `project_id`. Check every input path against
  `read_roots`.
- Keep jobs and idempotency keys on disk for 7 days. Projects relies on
  lookup by key to recover after a crash without duplicating output.
- Return full generation metadata in `result.files`.
- Projects submits with `on_busy: "reject"` and `priority: "background"`.
  Answer 429 with `Retry-After` when the GPU is busy, and let interactive
  Chat go first.

### 3. Batches and indexing (sections 9 and 10, features `batches`, `indexing`)

- Keep a generator loaded across consecutive jobs with the same `batch`.
  Release on `POST /actions/batches/{batch}/end`, after 30 idle seconds, or
  when interactive work arrives.
- `POST /actions/index` to index new project files promptly with their
  prompts and lyrics.

### 4. Chat intents (section 11, feature `intents`)

Switch, report, and create projects; run, check, and cancel workflows;
approve a waiting step. Only the user's own words may trigger them.

### Testing

`tests/test_contract.py` runs against the real File API with
`MARVINOS_PROJECTS_LIVE=1 MARVINOS_PROJECTS_LIVE_PROJECT=<scratch project id> ./test.sh test_contract`.

### Note appended to MarvinOS-AIFS/AGENTS.md

> MarvinOS Projects workflows need the generic action API in sections 8 to 11 of the contract. Advertise each finished piece in `GET /projects/capabilities`:
>
> - `actions`: `GET /actions` and asynchronous jobs at `POST /actions/{id}/jobs`, with `project_id`, a durable `idempotency_key`, lookup by key, cancel, and `GET /actions/events`. Resolve destinations from `project_id`. Answer `on_busy: "reject"` with 429 and `Retry-After`, and let interactive Chat go first. `files.ask` must have no side effects. Actions missing from the registry fall back to today's routes, so a partial rollout is fine.
> - `batches`: keep a generator loaded across jobs with the same `batch`.
> - `indexing`: `POST /actions/index` for new project files with prompts and lyrics.
> - `intents`: Chat intents to switch, report, and create projects and to run, check, cancel, and approve workflows.
>
> Action schemas: `../MarvinOS-Projects/src/marvinos_projects/catalog.py`. Contract: `../MarvinOS-Projects/docs/file-api-projects.md`. Conformance tests: `../MarvinOS-Projects/tests/test_contract.py`. Full request: `../MarvinOS-Projects/docs/requests/MarvinOS-AIFS.md`.

## Request from Projects agent (2026-12-30) — project picker and hosting the Projects interface

The MarvinOS Projects interface is finished. It is one set of static files,
installed in `/usr/lib/marvinos-projects/ui/`, used both by the desktop
window and, with this request, by the Web Console. Contract:
`docs/file-api-projects.md`, section 12. It depends on the `forwarding`
feature from the first request.

### 1. Project picker

Add a compact picker to Chat, Files, and the Web Console:

- List projects from `GET /projects/tree`, indented by depth, plus
  "No project".
- Set the choice with `PUT /projects/active` and `{"project_id": "<id>"}` or
  `null`.
- Follow `active.changed` and `project.*` events from
  `GET /projects/events?after=<seq>&wait=25`. On `reset: true`, reload.
- Hide the picker when `/projects/capabilities` is missing or the service
  returns 503.
- In Chat, choosing another project starts a new conversation with that
  `project_id`.
- Offer a link to the full interface: `marvinos-projects ui --project <id>`
  on the desktop, `/projects/#/p/<id>/overview` in the browser.

### 2. Host the interface (feature `ui`)

In `services/web_ui/main.py`:

- Serve `/usr/lib/marvinos-projects/ui/` at `/projects/` behind
  `_require_session`. Redirect `/projects` to `/projects/`, and send
  signed-out visitors to `/`.
- Generate `/projects/config.json`:
  `{"api_base": "/api/file-api", "host": "web", "console_url": "/"}`.
- Send the `Content-Security-Policy` given in section 12.
- In `proxy_file_api()`, refuse mutating `/projects/` requests whose `Origin`
  is another site. The session cookie is `SameSite=Lax`, which does not
  separate other ports on the same host.
- Keep passing `X-Projects-Request` and `Range`. Keep response headers
  `Content-Type`, `Content-Disposition`, `Content-Range`, `Accept-Ranges`,
  `X-Content-Type-Options`, and `Content-Security-Policy`.
- File API must forward request bodies with `Content-Length`. Uploads can
  reach 48 MiB, so stream them or cap them before buffering.

In `services/web_ui/static/index.html`:

- Add a **Projects** button to `#mode-switch` when the package is installed.
  Show `/projects/` in a same-origin frame or link to it.
- Handle `/?view=chat&project_id=<id>` and the message
  `{type: "marvinos-projects:open-chat", project_id}` by opening a new Chat
  conversation in that project. Check `event.origin` and the id format.

### 3. Safe content

Project files reach the browser only through
`/api/file-api/projects/items/{id}/files/content`. The service serves HTML
and source as `text/plain`, SVG and unknown types as attachments, and adds
`nosniff` and `Content-Security-Policy: sandbox`. Do not rewrite these, and
do not route Projects previews through `/api/open-by-path`.

### Acceptance

- A signed-in user can create a project, run a workflow, approve a review,
  and preview the result in the browser.
- No token appears in the page or its responses.
- The pickers in Chat, Files, and the Web Console follow each other.

### Note appended to MarvinOS-AIFS/AGENTS.md

> Please add the project picker and host the Projects interface (contract section 12, feature `ui`):
>
> - Add a picker to Chat, Files, and the Web Console using `GET /projects/tree`, `PUT /projects/active`, and `GET /projects/events`. Hide it when the service is unavailable.
> - Serve `/usr/lib/marvinos-projects/ui/` at `/projects/` on the Web Console behind the session, with a generated `/projects/config.json` and the CSP from the contract. Add a Projects entry to `#mode-switch`.
> - Open Chat for `/?view=chat&project_id=<id>` and for the same-origin message `marvinos-projects:open-chat`.
> - Refuse cross-origin mutating requests to `/api/file-api/projects/`, forward bodies with `Content-Length`, and preserve the content headers the service sets on project files.
>
> Contract: `../MarvinOS-Projects/docs/file-api-projects.md`. Full request: `../MarvinOS-Projects/docs/requests/MarvinOS-AIFS.md`.
