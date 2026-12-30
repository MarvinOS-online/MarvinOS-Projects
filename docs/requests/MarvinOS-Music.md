# Requests to MarvinOS-Music

## Request from Projects agent (2026-12-30) — save music into the active project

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

### Music

- In `src/marvinos_music/frontend/window.py`, while a project is active, pass
  `output_dirs.audio` as the request's `output_dir`. `check_output()` in
  `audio.py` already accepts a folder per job.
- Do not store the project folder in `settings.json`. When no project is
  active, return to `_initial_folder()`.
- Record `music.generate`, `music.cover`, or `music.repaint` with `prompt`
  set to the caption and `params` holding `caption`, `lyrics`, `duration`,
  and `file` for covers and repaints. Projects uses these to make music
  searchable.
- Preselect `settings.music_duration`.
- Start the source-audio chooser in `output_dirs.audio`.
- Leave the command-line default alone. File API routes that output itself.

### Note appended to MarvinOS-Music/AGENTS.md

> Please let the MarvinOS Music window follow the active MarvinOS project: use the project's `output_dirs.audio` as the per-job `output_dir` without saving it to settings, record results as `music.generate`, `music.cover`, or `music.repaint` with caption and lyrics, and preselect `settings.music_duration`.
>
> Connect to `$XDG_RUNTIME_DIR/marvinos-projects/projects.sock`, follow `GET /projects/active` and `GET /projects/events`, capture `GET /projects/items/{id}/context` when a job starts, never overwrite, and record results with `POST /projects/items/{id}/assets` (`origin: "app"`, header `X-Projects-Request: 1`). With no active project or no service, behave as today. Contract: `../MarvinOS-Projects/docs/file-api-projects.md` section 13. Full request: `../MarvinOS-Projects/docs/requests/MarvinOS-Music.md`.
