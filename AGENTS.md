# Notes for coding agents (MarvinOS Projects)

MarvinOS Projects owns projects, sub-projects, the active project, asset
records, workflows, triggers, the `marvinos-projects` CLI, and the Projects
interface. It decides what happens and where results go. AIFS carries it out
through File API.

This tree ships the separate package `marvinos-projects`. Do **not** fold it
into `marvinos-desktop`. Work on branch **`nextgen`**.

## Cross-repo rule

When another MarvinOS repo must change, append a dated note titled
`## Request from Projects agent (YYYY-MM-DD) — <topic>` to the end of that
repo's working-tree `AGENTS.md`, keep the full text in
`docs/requests/<repo>.md`, and tell the owner which agent has to act. Append
only. Never edit, build, test, or commit anything else in sibling repos.

## Runtime

- System `python3` and the standard library. GTK and WebKitGTK only for the
  desktop window. No venv, Docker, cloud services, or telemetry.
- Per-user socket `$XDG_RUNTIME_DIR/marvinos-projects/projects.sock` (0600).
  Headless: `/run/marvinos-projects-<uid>/projects.sock`.
- User units `marvinos-projects.socket`, `marvinos-projects.service`,
  `marvinos-projects-resume.service`.
- State `~/.local/share/marvinos-projects/`. Projects default to `~/Projects`.
- Installed under `/usr/lib/marvinos-projects`.

## Rules

- No TCP listen port in shipped code.
- Reach models, search, speech, web, sanitizer, Office, and generators only
  through File API, behind `src/marvinos_projects/adapters/`.
- Never take a GPU lease. Never run as root.
- Never put the local API token in a browser, URL, log, project, or config.
- Never overwrite user files. Never follow symlinks inside a project.
- No shell, script, eval, delete, or overwrite actions in workflows.
- Sanitize untrusted text before it reaches a model and fail closed.
- Never change a brief without the user's approval.
- Keep `docs/api.md` and `docs/file-api-projects.md` in sync with the code.
- `devfake/` is development only and is never packaged.
- Keep docs, tests, and fixtures generic.

## Build and test

```bash
./test.sh                      # default suite, no GPU or network
./test.sh test_store           # one module
./build.sh                     # dist/marvinos-projects_<version>_all.deb
python3 devfake/devserver.py   # interface with a fake File API
MARVINOS_PROJECTS_LIVE=1 python3 tests/live_smoke.py   # opt-in, real File API
```

Changing a stored format needs a migration: `MIGRATIONS` in `manifest.py`,
`workflow.py`, and `db.py`. `docs/security.md` records the security review.
