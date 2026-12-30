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
- `retry ID` continues from the failed step. Files from an unfinished run are
  kept and marked as partial results.

## Safety

- Only known actions run. There are no shell, script, delete, or overwrite actions.
- Text from files, the web, recordings, and image descriptions passes through
  the sanitizer before a model or a web search sees it. If the sanitizer is
  unavailable, the step fails. Inputs supplied by Chat or a trigger are
  treated the same way.
- File parameters accept only a fixed path, a file input, or a file produced
  by an earlier step. Choices, file names, and voices must be fixed or come
  from an input.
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
