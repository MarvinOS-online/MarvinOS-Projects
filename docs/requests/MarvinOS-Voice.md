# Requests to MarvinOS-Voice

## Request from Projects agent (2026-12-30) — save recordings and memos into the active project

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

### Voice

- Give `save_outputs()` in `src/voice/memo.py` an optional destination.
  With an active project, save the recording in `output_dirs.audio` and the
  memo in `output_dirs.notes`, using one stem that is free in both folders.
- Record the recording with action `voice.record` and the memo with
  `speech.transcribe`, listing the recording in `sources`. Put a short
  excerpt of the memo in the recording's `prompt` so it can be found.
- Capture the project when recording starts.
- Use `settings.voice` for read-aloud in the window when it is set.
- Dictation into other apps stays unchanged.

### Note appended to MarvinOS-Voice/AGENTS.md

> Please let the MarvinOS Voice window follow the active MarvinOS project: save recordings in `output_dirs.audio` and memos in `output_dirs.notes` instead of `~/Documents/MarvinOS Voice`, and record both. Dictation is unchanged.
>
> Connect to `$XDG_RUNTIME_DIR/marvinos-projects/projects.sock`, follow `GET /projects/active` and `GET /projects/events`, capture `GET /projects/items/{id}/context` when a job starts, never overwrite, and record results with `POST /projects/items/{id}/assets` (`origin: "app"`, header `X-Projects-Request: 1`). With no active project or no service, behave as today. Contract: `../MarvinOS-Projects/docs/file-api-projects.md` section 13. Full request: `../MarvinOS-Projects/docs/requests/MarvinOS-Voice.md`.
