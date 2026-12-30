# MarvinOS Projects

`marvinos-projects` gives MarvinOS projects, an active project that Chat and
its tools work inside, nested sub-projects, and saved workflows.

- Each project is an ordinary folder in `~/Projects` with a brief that guides
  the tools working in it.
- Sub-projects inherit settings, the brief, and workflows.
- Generated files keep a record of how they were made.
- Workflows chain research, writing, images, speech, music, and documents,
  with review steps, retries, and recovery after a restart.
- One interface serves the desktop and the Web Console, and the
  `marvinos-projects` command covers the same operations.

Start with the [user guide](docs/user-guide.md).

## Documentation

| Document | Contents |
|---|---|
| [docs/user-guide.md](docs/user-guide.md) | Using Projects |
| [docs/workflows.md](docs/workflows.md) | Workflow format, running, and automation |
| [docs/api.md](docs/api.md) | This service's API |
| [docs/file-api-projects.md](docs/file-api-projects.md) | What File API implements for Projects |
| [docs/plan.md](docs/plan.md) | Architecture and decisions |
| [docs/security.md](docs/security.md) | Security notes |

## Build and install

```bash
./build.sh
sudo apt install ./dist/marvinos-projects_*_all.deb
```

The package needs `marvinos-desktop`. Each user gets a private service,
started on demand by `marvinos-projects.socket`. Removing the package keeps
all projects and history.

Until File API offers the `/actions` registry, Projects uses the routes File
API has today. Actions that need the registry are shown as unavailable.

## Development

```bash
./test.sh
python3 devfake/devserver.py
MARVINOS_PROJECTS_LIVE=1 python3 tests/live_smoke.py
```

`./test.sh` needs only Python 3. The development server runs the interface
against a fake File API. `devfake/desktop_check.py --full` exercises the
desktop window against it. The live smoke test makes a few short calls to
the real File API. To run the contract tests against a real `/actions`, set
`MARVINOS_PROJECTS_LIVE=1` and `MARVINOS_PROJECTS_LIVE_PROJECT=<id>` before
`./test.sh test_contract`.

## License

MarvinOS-authored code is AGPLv3. See `LICENSE`, `AS-IS.txt`, and
`THIRD-PARTY-LICENSES.md`.
