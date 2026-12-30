# Workflows

A workflow is a saved list of steps that runs inside a project. Each one is a
JSON file in the project's `Workflows/` folder, named `<id>.json`, and follows
[`workflow.schema.json`](../src/marvinos_projects/data/workflow.schema.json).

```json
{
  "version": 1,
  "id": "summary",
  "name": "Summarize a file",
  "description": "Read a file and save a short summary.",
  "inputs": {"source": {"type": "file", "title": "File to summarize"}},
  "steps": [
    {"id": "read", "action": "files.read", "params": {"file": "${inputs.source}"}},
    {"id": "sum", "action": "llm.generate",
     "params": {"prompt": "Summarize this in five bullets.", "context": "${steps.read.text}"},
     "retry": {"attempts": 2, "delay": 10}},
    {"id": "ok", "action": "review", "params": {"message": "Keep this?", "show": "${steps.sum.text}"}},
    {"id": "save", "action": "note", "params": {"title": "Summary", "text": "${steps.ok.text}"}}
  ]
}
```

Definitions without `version` are read as version 1. Definitions from a
newer version are refused and left untouched.

## Inputs

Types: `string`, `text`, `number`, `integer`, `boolean`, `file`, `list`.
Each input may have `title`, `description`, `default`, `choices`, and
`required` (true unless set to false).

## Steps

| Field | Meaning |
|---|---|
| `id` | Lowercase letters, digits, and `_` |
| `title` | Label shown to people |
| `action` | An action from `marvinos-projects actions` |
| `params` | Inputs for the action |
| `depends_on` | Steps to wait for. Without it, a step follows the one before. Steps it refers to are always awaited |
| `timeout` | Seconds for one attempt, up to 3600 |
| `retry` | `{"attempts": 1-5, "delay": seconds}` for temporary failures |
| `on_failure` | `stop` (default) or `continue` |
| `if` | `{"left": ..., "op": ..., "right": ...}`. The step is skipped when false |
| `output_subfolder`, `output_name` | Fixed text. Results always land in the action's category folder |

Operators: `eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `contains`, `not_contains`,
`empty`, `not_empty`.

## References

`${inputs.NAME}`, `${steps.ID.OUTPUT}`, `${steps.ID.files.0}`, `${item}`,
`${index}`, `${project.name}`, `${project.date}`.

A value that is only a reference keeps its type. A reference inside other
text is inserted as text. Add one filter if needed: `| first`, `| last`,
`| count`, `| join`, `| lines`. Write `$${` for a literal `${`.

When a required input comes from a skipped or failed step, or from an empty
list, the step is skipped too.

## Built-in steps

| Action | Params | Outputs |
|---|---|---|
| `review` | `message`, `show`, or `choices` to pick one | `approved`, `value`, `text`, and `file` when reviewing files |
| `note` | `title`, `text`, `folder` (`notes` or `research`) | `file`, `files` |
| `for_each` | `items`, `max_items` (default 5, at most 20), plus `steps` on the step | `results`, `files`, `texts`, `count` |

`office.document_from_text` and `office.deck_from_text` turn Markdown into
documents and slides.

## Running

`marvinos-projects plan ID` checks the workflow and prints the plan.
`marvinos-projects run ID key=value` starts it.

- A run keeps a copy of the workflow and the project it started in.
- Independent steps may run in a different order so that prompts are written
  first and steps using the same model run together.
- One GPU step runs at a time. A busy GPU is retried with growing pauses for
  up to an hour.
- Waiting for review holds no GPU and survives restarts. Rejecting cancels
  the run unless the step says `on_failure: continue`.
- After a restart, runs continue. Finished work is reused. If it is unknown
  whether a step finished, the run is `interrupted` and waits for
  `resume ID retry` or `resume ID skip`.
- A run may be active for four hours and write 2 GiB. Time spent waiting for
  review does not count.
- `retry ID` continues from the failed step. Files from an unfinished run are
  kept and marked as partial results.

## Safety

- Only known actions run. There are no shell, script, delete, or overwrite actions.
- Text from files, the web, recordings, and image descriptions passes through
  the sanitizer before a model or a web search sees it. If the sanitizer is
  unavailable, the step fails. Inputs supplied by Chat or a trigger are
  treated the same way.
- File parameters accept only a fixed path, a file input, or a file produced
  by an earlier step. Choices, file names, voices, and spreadsheet formulas
  must be fixed or come from an input. Structured Office input that holds
  files or choices is written out, with references in its fields.
- Generated code is saved with a source or text extension.
- With web access set to `ask`, web steps wait for approval. A web search
  built from an earlier step's output always waits for approval, unless web
  access was allowed when the run started.
- Deep thinking and coding sessions wait for approval.
- Imported workflows, and workflow files changed outside MarvinOS Projects,
  must be reviewed before they run. Workflow files cannot contain triggers.

## Where workflows live

Workflows in a parent project are available in its sub-projects. Saving one
with the same id in a sub-project overrides it there. The library holds
built-in templates and your own, stored in
`~/.local/share/marvinos-projects/library/`. Removed workflows are kept in
`.marvinos-project/removed-workflows/`.

## Drafting from a description

Choose **Describe it**, or run `marvinos-projects draft "..."`. The language
model proposes a workflow using only actions this computer offers. Projects
checks it and asks the model to fix problems up to two times. Deep thinking
is used only when you choose it for that draft.

The draft opens in the editor. Nothing is saved or run until you approve it.
Unreviewed drafts are kept for seven days.

## Automation

A trigger runs a workflow on a schedule or when a file is added to a folder.

```bash
marvinos-projects trigger-add digest --at 08:30 --days 0,1,2,3,4
marvinos-projects trigger-add meeting-notes --folder Audio/Inbox --pattern '*.wav'
marvinos-projects trigger t_5e6f7a8b9c0d on
```

- Triggers are off until you turn them on, and only for an approved workflow.
- At most 20 can be on. Each allows 10 runs a day by default (up to 100) and
  at least 60 seconds between runs (30 at the least). Schedules are at least
  15 minutes apart.
- A trigger never starts a workflow that is already running or waiting in
  that project.
- Review, web approval, and consent steps still wait for you.
- Changing the workflow, or archiving the project, turns its triggers off.
  So do three failed starts in a row.

**Missed schedules.** Triggers run while you are logged in. If the computer
was off, asleep, or logged out more than five minutes past a scheduled time,
that run is skipped and the trigger says so. With `missed: "once"`
(`--catch-up`), one run starts as soon as possible if the missed time is
within the last day. Several missed times never produce several runs. A
scheduled run is also skipped when the previous run is unfinished or a limit
is reached.

**Folder triggers** watch files directly inside one folder. Files present
when the trigger is turned on are ignored. Files added while the computer was
off are picked up afterwards. Each file starts one run, oldest first, after
it stops changing. Files wait their turn while another run is active or a
limit is reached. Files the same workflow produced are ignored.
