# MarvinOS Projects plan

MarvinOS Projects gives each piece of work one folder, lets the user choose
which project Chat and its tools work inside, nests projects, and runs saved
workflows.

## Architecture

MarvinOS Projects decides what happens and where results go. AIFS carries it out.

```text
 Desktop window (GTK + WebKitGTK)        Browser -> Web Console :8444
        |  private bridge                              |
        |  (custom URI scheme)                         v
        v                                  File API /projects/*  (forwards)
 marvinos-projects CLI ------------->  per-user service  <------+
                                        marvinos-projects serve
                                          |            |
                         project folders  |            v  adapter
                         + SQLite state   v       File API /actions (native)
                                                   or today's routes (interim)
```

| Part | Owner |
|---|---|
| Storage, manifests, sub-projects, inheritance, active project, asset records | Projects |
| Workflow format, runner, queue, triggers, CLI, interface | Projects |
| `/projects/*` forwarding, `project_id` in Chat, scoped search, brief injection | AIFS |
| Generator output routing, `/actions` registry and jobs, GPU handoff, permissions | AIFS |
| Project picker in Chat, Files, and the Web Console; hosting the interface | AIFS |

### Code layout

| Path | Contents |
|---|---|
| `src/marvinos_projects/` | Service, store, adapters, runner, CLI, desktop host |
| `src/marvinos_projects/data/` | Workflow JSON Schema, workflow templates, project templates |
| `ui/` | The single web interface |
| `tests/` | unittest suite, shared contract suite, opt-in live smoke test |
| `devfake/` | Fake File API and development helpers. Never packaged |
| `packaging/marvinos-projects/` | Build script, systemd units, launcher, icon |

## Decisions

1. **Standard library only** for the service and CLI. GTK and WebKitGTK are
   needed only by the desktop window, so headless hosts can skip them.
2. **Same paths on both sockets.** The service serves `/projects/...`, so File
   API forwards the path unchanged.
3. **JSON workflows.** No YAML parser is in the standard library, and JSON
   avoids parser surprises. A small built-in validator covers the JSON Schema
   subset used by the workflow schema and by Office action schemas.
4. **One execution path.** Running a single action creates a one-step workflow
   run, so single actions get the same validation, web policy, sanitizing,
   GPU backoff, and recovery as workflows.
5. **The fake is a fake File API.** `devfake/` serves the proposed `/actions`
   contract on a Unix socket. Tests therefore exercise the real native adapter,
   and one contract suite runs against either server.
6. **File references.** Inside a project, files are named by a path relative
   to the project root. Files in an ancestor's `Shared/` folder are named
   `@shared/<ancestor id>/Shared/<path>`. The `/actions` contract uses absolute
   paths, which File API checks against the project's read roots.
7. **Web policy.** Order of strictness is `allow` < `ask` < `never`. The
   default is `ask`. A child may tighten the policy and may not loosen it. A
   looser value found in a manifest, for example after a move, is clamped.
   Moving a project never loosens its effective policy.
8. **Search scope.** `project` (own files, descendants, ancestors' `Shared/`),
   `own` (only files owned by this project), or `everywhere`. A child may not
   widen to `everywhere` unless its parent allows that.
9. **Depth.** At most four levels, counting the top-level project.
10. **Parentage comes from the folder layout.** A project directly inside
    another project's `Subprojects/` folder is its child. The `parent_id` in
    the manifest is informational and is corrected on read.
11. **Untrusted text.** Text from files, the web, transcripts, and image
    descriptions is sanitized before it reaches any model. If the sanitizer is
    needed and unavailable, the step fails. File-path parameters accept only
    literals, file inputs, and file outputs of earlier steps. Output folders
    are always literals.
12. **Consent.** `llm.deep_think` and `code.session` always wait for the
    user's approval unless the user granted it when starting that run.
13. **Convenience actions.** `office.document_from_text` and
    `office.deck_from_text` are provided by Projects on top of the Office
    create actions. They turn plain Markdown from a small model into valid
    Office input with fixed rules.
14. **Events** use long polling. It works through the Web Console proxy and
    the desktop bridge alike.
15. **Dependencies.** A step without `depends_on` follows the step before it.
    A step with `depends_on` (possibly empty) follows only those steps and the
    steps it references.
16. **Approval is tied to content.** The hash of each approved workflow is
    kept in per-user state. Any workflow file that was imported, copied in, or
    edited by hand must be reviewed before it runs. Triggers live only in
    per-user state, so a workflow file cannot carry them.
17. **Derived web searches ask first.** A web query built from an earlier
    step's output waits for approval even when the policy is `allow`, so
    project content is not sent out unseen.
18. **Inputs from Chat and triggers are untrusted** and are sanitized like
    file text.
19. **Drafting** uses `/llm/chat` with a compact list of the actions this
    computer offers. Mechanical slips are fixed with fixed rules, then the
    model gets two chances to repair what validation found. Deep thinking
    writes only the first attempt. Drafts stay in per-user state until
    approved.
20. **Triggers** poll every 20 seconds. Polling needs no extra dependency and
    survives folders being created or renamed. A trigger is tied to the hash
    of the workflow it was turned on for and turns itself off when that
    changes. Missed schedules are skipped by default.
21. **Chat gets an allowlist.** Calls File API marks as coming from Chat may
    make only the changes the contract gives Chat. Moving, trashing,
    settings, briefs, workflow approval, and triggers stay with the user in
    Projects.
22. **Workflows stay inside the project.** `search_scope: "everywhere"`
    widens Chat only, because workflow steps accept only project files.
23. **Packaging without scripts.** The user units are enabled by static
    links in the package. With no maintainer scripts, removal cannot touch
    user data. A running service picks up an upgrade when it next starts.
24. **Migrations keep a copy.** Older manifests, workflow files, and the
    state database are upgraded one version at a time. The original manifest
    and database are kept beside the new ones. Data from a newer version is
    refused and left alone.

### Interface evaluation

The preferred approach is used: one self-contained web interface in plain
HTML, CSS, and JavaScript with no build step and no CDN.

- On the desktop, a GTK window hosts WebKitGTK. The page loads from a private
  `marvinos-projects://` scheme that the host process answers. API calls go
  through a script message handler in the host, which talks to the user's
  Unix socket. No TCP port is opened and the page never sees a token.
- The host supports WebKitGTK 6.0 with GTK 4 and WebKit2GTK 4.1 with GTK 3.
  `marvinos-desktop` does not depend on WebKitGTK, so it is a recommended
  dependency. Headless hosts do not need it. The package prefers 4.1, the
  version the host was tested with.
- In the browser, the Web Console serves the same files and the page calls
  `/api/file-api/projects/...`.

A native GTK interface plus a separate web interface was rejected because the
two would drift.

## Changes from the original brief

| Brief | What was found | Choice |
|---|---|---|
| Interim `files.ask` calls `/ask` with `restrict_path` | `/ask` can open or play files on the desktop, takes one root, cannot include the brief, and does not sanitize | Interim `files.ask` searches each read root with `restrict_path`, reads the hits, sanitizes them, and answers with `/llm/chat` |
| Interim adapter marks everything else unavailable | `/chat/sessions/{id}/deep-thinking` is a plain prompt with no side effects, and drafting should offer deep thinking | Interim deep thinking is available only for drafting, after the user opts in. `llm.deep_think` stays unavailable as a workflow step |
| `office.render_page` writes into the project | Office always writes previews to its cache | The interim adapter copies the preview into `Images/` |
| Open folder through File API | `/open` and `/reveal` need an indexed file | The desktop host opens the folder itself. In the browser the button shows the project files |
| Image seed defaults to 0 | Every "make another" would repeat the same image | When no seed is given, Projects picks a random one and records it |
| Socket activation only | Triggers and interrupted runs must come back after a reboot | A second user unit starts the service at login only when a marker file says work is pending |
| No TCP port | Browsers cannot reach a Unix socket while the interface is being developed | `devfake/devserver.py` bridges loopback HTTP to the service for development only. It is never packaged |
| Headless users | `grant_desktop_user` also grants write access to config | The contract asks AIFS for the narrower grant: socket and token ACLs only |

## Data model

### Manifest `.marvinos-project/project.json`

```json
{"schema_version": 2, "id": "p_3f9c2a7d1b6e4c08", "name": "Summer Launch",
 "description": "", "created_at": "2026-12-30T12:00:00Z", "updated_at": "2026-12-30T12:00:00Z",
 "revision": 3, "archived": false, "removed": false, "parent_id": null,
 "template": "blank", "settings": {"web_policy": "ask"}}
```

`settings` holds only values set on this project. `revision` guards
concurrent edits. Version 1 manifests are migrated on read.

### Asset record `.marvinos-project/assets.jsonl`

One JSON object per line. Later lines with the same `id` replace earlier
ones. A torn last line is ignored. Fields: `id`, `path`, `sha256`, `size`,
`kind`, `created_at`, `origin`, `action`, `prompt`, `params`, `model`, `seed`,
`sources`, `run_id`, `step_id`, `workflow_id`, `web_sources`,
`idempotency_key`, `status`.

### Per-user state `~/.local/share/marvinos-projects/`

| File | Contents |
|---|---|
| `state.db` | Project index, active project, events, runs, logs, jobs, approvals, triggers, drafts |
| `library/` | Shared workflow templates |
| `locations.json` | Folders outside `~/Projects` that hold adopted projects |
| `pending` | Marker that makes the service start at login |
| `service.lock` | Keeps one service per user |
| `service.log` | Log when the service was started without systemd |

### Workflow run

`runs` stores the project id, a snapshot of the definition, inputs, state,
timing, and every step's state, attempt, idempotency key, job id, inputs,
and outputs in one row, so each transition is a single atomic write. `logs`
stores timestamped lines. `jobs` is the interim adapter's journal.

## Risks

| Risk | Mitigation |
|---|---|
| AIFS changes land late or partially | Capability detection per action; interim adapter fills gaps |
| Path escapes and races | Directory file descriptors with `O_NOFOLLOW`; no symlinks inside projects |
| Duplicate output after a crash | Idempotency keys in jobs and asset records; unknown outcomes stop and ask |
| Prompt injection through files and the web | Sanitizing, fail closed, fixed workflow, typed file references |
| Small models draft poor workflows | Validation, bounded repair, mandatory review |
| GPU contention with Chat | One GPU step at a time, backoff on 429, no lease held by Projects |
| Runaway disk or time use | Limits on steps, loops, run time, and bytes written |
| Cross-site requests through the Web Console | Custom header required on every change |
| Headless service and desktop service both start | Exclusive lock in the state folder |
| Hand-edited or hostile project folders | Manifests and asset records are validated on read; see `security.md` |

## Phases and acceptance criteria

0. **Plan.** This file, `docs/api.md`, and `docs/file-api-projects.md` exist.
1. **One complete path.** Create a project, activate it, read its context,
   generate a file into it, and see the asset record, from the CLI and the
   API, with the fake and the interim adapter. Path safety, duplicates,
   corruption, and concurrency are tested. First AIFS request filed.
2. **Sub-projects and actions.** Inheritance with sources, moves, templates,
   and the registry client are tested. A basic interface lists and creates
   projects.
3. **Workflows.** Schema, validation, durable runner, review, retries,
   recovery at each state, and templates are tested. The action registry
   request is filed at the start of the phase.
4. **Full interface.** A real session creates a project and sub-project,
   builds and runs a workflow, approves a review, and checks the output. The
   desktop host loads the interface. Hosting request filed.
5. **Authoring and triggers.** Drafts are repaired and need approval.
   Schedules and folder triggers obey their limits. App requests filed.
6. **Hardening.** The package builds and its contents are verified.
   Migrations, limits, and the security review are covered. User docs exist.

## Future work

- Media assembly with `ffmpeg` (video, music, and narration in one file)
- Projects outside the home folder
- Sharing projects between users
- Syncing projects across machines
