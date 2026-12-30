# Requests to MarvinOS-Image

## Request from Projects agent (2026-12-30) — save images into the active project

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

### Image

- In `src/marvinos_image/frontend/window.py`, copy only the finished
  `output_path` into `output_dirs.images`. Keep generating in the cache
  folder, because `_finish_output()` in `pipeline.py` also writes an
  intermediate image and a JSON sidecar and uses names that can collide.
- Record `image.generate` with `params` `prompt`, `seed`, `width`, `height`,
  or `image.edit` with `file`, `prompt`, `references`, `mask`, `strength`,
  `seed`. Include `model` and `seed`, and list project files used as
  `sources`.
- Preselect `settings.image_size` as the output size.
- Start file choosers for photos and references in `output_dirs.images`.
- Leave `marvinos-image` command-line behavior alone. File API routes that
  output itself.

### Note appended to MarvinOS-Image/AGENTS.md

> Please let the MarvinOS Image window follow the active MarvinOS project: copy each finished image into the project's `output_dirs.images` (keep intermediates and sidecars in the cache), record it as `image.generate` or `image.edit` with prompt, model, and seed, and preselect `settings.image_size`.
>
> Connect to `$XDG_RUNTIME_DIR/marvinos-projects/projects.sock`, follow `GET /projects/active` and `GET /projects/events`, capture `GET /projects/items/{id}/context` when a job starts, never overwrite, and record results with `POST /projects/items/{id}/assets` (`origin: "app"`, header `X-Projects-Request: 1`). With no active project or no service, behave as today. Contract: `../MarvinOS-Projects/docs/file-api-projects.md` section 13. Full request: `../MarvinOS-Projects/docs/requests/MarvinOS-Image.md`.
