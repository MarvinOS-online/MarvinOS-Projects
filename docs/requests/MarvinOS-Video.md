# Requests to MarvinOS-Video

## Request from Projects agent (2026-12-30) — save videos into the active project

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

### Video

- In `src/marvinos_video/frontend/window.py`, capture the project when
  generation starts. A clip takes many minutes, so the user may switch
  projects meanwhile.
- Keep generating in the cache folder and copy only the finished `.mp4` into
  `output_dirs.video`. Leave the JSON sidecar that `pipeline.py` writes in
  the cache.
- Record `video.generate` with `params` `prompt`, `seed`, `speed`, plus
  `model` and `seed`.
- Leave `marvinos-video` command-line behavior alone. File API will route
  that output when it exposes `video.generate`.

### Note appended to MarvinOS-Video/AGENTS.md

> Please let the MarvinOS Video window follow the active MarvinOS project: remember the project when generation starts, copy the finished clip into its `output_dirs.video` (keep the sidecar in the cache), and record it as `video.generate` with prompt, model, and seed.
>
> Connect to `$XDG_RUNTIME_DIR/marvinos-projects/projects.sock`, follow `GET /projects/active` and `GET /projects/events`, capture `GET /projects/items/{id}/context` when a job starts, never overwrite, and record results with `POST /projects/items/{id}/assets` (`origin: "app"`, header `X-Projects-Request: 1`). With no active project or no service, behave as today. Contract: `../MarvinOS-Projects/docs/file-api-projects.md` section 13. Full request: `../MarvinOS-Projects/docs/requests/MarvinOS-Video.md`.
