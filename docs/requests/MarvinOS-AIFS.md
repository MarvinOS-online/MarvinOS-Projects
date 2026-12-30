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
