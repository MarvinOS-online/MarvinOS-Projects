# Requests to MarvinOS-Coder

## Request from Projects agent (2026-12-30) — work inside the active project

MarvinOS Projects lets the user choose one active project. Please follow it
in your own window. Contract: `docs/file-api-projects.md`, section 13.
Service API: `docs/api.md`.

### Common behavior

- Connect to `$XDG_RUNTIME_DIR/marvinos-projects/projects.sock` (HTTP over a
  Unix socket, no token). Send `X-Projects-Request: 1` and
  `Content-Type: application/json` on writes. `src/marvinos_projects/client.py`
  and `httpunix.py` in MarvinOS-Projects show how.
- Read `GET /projects/active` at startup and follow
  `GET /projects/events?after=<seq>&wait=25` in the background.
- Show the active project's name and let the user opt out in this window.
- Capture `GET /projects/items/{id}/context` when a job starts. Switching
  projects later must not redirect that job.
- Never overwrite. Publish finished files atomically with a numeric suffix
  on conflict.
- Record each file with `POST /projects/items/{id}/assets`, `origin: "app"`,
  and an `idempotency_key`.
- With no project or no service, behave exactly as today. If the project is
  gone when the job ends, use the usual folder and tell the user.
- Do not make `marvinos-projects` a hard dependency.

### Coder

- When `marvinos-coder-ide` is opened without a folder and a project is
  active, offer `output_dirs.code`. When `marvinos-coder` is started without
  a folder from the home folder, mention that choice. Never silently take
  over an explicit folder.
- Work only inside `Code/`. Never open the project root for writing, so
  `.marvinos-project/`, `PROJECT.md`, and `Workflows/` stay out of reach.
- Pass the context `brief` to the coding agent as background guidance.
- After a session in `Code/`, record new files with action `code.session`.
- `marvinos-coder generate` run by hand without `--out-dir` may default to
  `output_dirs.code` and record `code.generate`. An explicit `--out-dir`
  always wins, because File API passes one.
- Keep the `/chat/ask` fallback in `generate.py` free of any implicit
  project. Pass `project_id` only when the caller chose one.
- For the `code.session` action File API will offer, support a
  non-interactive run in a fresh sandbox folder with no network, so that
  only new or changed files are published.

### Note appended to MarvinOS-Coder/AGENTS.md

> Please let MarvinOS Coder follow the active MarvinOS project: when no folder is given, offer the project's `output_dirs.code`, work only inside it, pass the project `brief` as guidance, and record new files. Explicit folders and `--out-dir` always win, and the `/chat/ask` fallback gets no implicit project.
>
> Connect to `$XDG_RUNTIME_DIR/marvinos-projects/projects.sock`, follow `GET /projects/active` and `GET /projects/events`, capture `GET /projects/items/{id}/context` when a job starts, never overwrite, and record results with `POST /projects/items/{id}/assets` (`origin: "app"`, header `X-Projects-Request: 1`). With no active project or no service, behave as today. Contract: `../MarvinOS-Projects/docs/file-api-projects.md` section 13. Full request: `../MarvinOS-Projects/docs/requests/MarvinOS-Coder.md`.
