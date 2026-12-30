# Using MarvinOS Projects

A project is one folder that holds everything for a piece of work: notes,
documents, images, audio, research, and code. You tell MarvinOS what the
project is about once, and the tools you use inside it follow that and save
their results there.

Open **MarvinOS Projects** from the app grid, or run `marvinos-projects ui`.

## Start a project

1. Choose **New project**.
2. Give it a name and pick a template. Templates fill in a starter brief and
   often add a ready-made workflow.
3. Leave **Make this my active project** checked to start working in it.

New projects go in the `Projects` folder in your home. Folders such as
`Images` and `Notes` appear the first time something is saved in them. These
are ordinary files, and you can open them in any app.

To use a folder you already have, choose **Add existing folder**. Your files
stay where they are. MarvinOS Projects never takes over other folders on its
own.

## The active project

Choose **Make active**, or pick a project under **Active project**. One
project can be active at a time. With **No project**, MarvinOS works as it
did before.

Switching affects only new work. A workflow or conversation that has already
started finishes in the project it started in.

**Open in Chat** starts a conversation about the project. How much Chat and
the other MarvinOS apps know about projects depends on your MarvinOS
version. On older versions, Chat searches the project's folder, and results
from Chat go to their usual places.

## The brief

The brief on the **Overview** tab says what the project is for, who it is
for, and how it should look or sound. It is the file `PROJECT.md` in the
project folder. Writing and generation steps read it before they start.

Keep it short. About 4,000 characters are used. **Add decision** appends one
line under a Decisions heading. MarvinOS Projects never rewrites your brief
by itself, and it keeps the previous version when you save a change.

## Files

The **Files** tab shows what is in the project.

- **Add files** copies files in. For files over 32 MB, use **Copy from home
  folder**. The original is left alone.
- **New note** saves a quick note in `Notes`.
- Select a file to preview it and see how it was made: the prompt, the
  model, the files it came from, and any web sources.
- **Make another like this** repeats the action that made a file.
- **History** lists everything created or added, and you can search it by
  prompt.

Tools never overwrite a file. A second `cover.png` becomes `cover-2.png`.
If you move a file inside the project, its history follows it.

The **Create** tab runs a single action, such as drawing an image or reading
text aloud. Actions this computer cannot run are marked unavailable with the
reason.

## Sub-projects

Choose **New sub-project** on the Overview tab. Projects can be nested four
levels deep.

- A sub-project inherits its parent's settings. The **Settings** tab shows
  where each value comes from. **Inherit** drops your own value.
- Its brief is added after the parent's brief and wins where they disagree.
- It can read its own files and anything in a folder named `Shared` in its
  parent projects. It cannot see the rest of the parent or its siblings.
- A parent can read everything in its sub-projects.
- Results are always saved in the project you are working in.
- Workflows from a parent are available in its sub-projects.

**Move** on the Settings tab puts a project under another one or back at the
top level.

## Settings

| Setting | What it does |
|---|---|
| Chat model | The model used for Chat and writing steps |
| Search scope | Which files search covers. **Everywhere** applies to Chat only |
| Web access | **Allow**, **Ask first** (the default), or **Never**. A sub-project can only be stricter |
| Use generated files as sources | Whether answers may draw on files that tools created |
| Image size, Music length, Document format, Voice | Defaults for new results |

## Workflows

A workflow is a saved series of steps, such as researching a topic, writing
a summary, and turning it into a document.

Start with **From template** on the **Workflows** tab:

| Template | What it does |
|---|---|
| Research brief | Researches a topic on the web and writes a short brief |
| Illustrated slide deck | Outlines a talk, draws an image per slide, and builds a deck |
| Meeting notes | Turns a recording into notes with decisions and action items |
| Narrated script | Writes a script, records narration, and composes music |
| Project digest | Summarizes what the project contains on a subject |

### Build your own

- **New workflow** opens the editor. Add inputs you want to fill in each
  time, then add steps. The menu beside a field inserts an input or the
  result of an earlier step.
- **Ask me to review** pauses until you approve, reject, or pick a result.
- **Repeat for each item** runs a few steps for every item in a list.
- **Condition and options** on a step covers conditions, retries, time
  limits, and what happens on failure.
- **Describe it** lets you explain the workflow in your own words. You get a
  draft to check and edit. Nothing is saved until you choose **Approve and
  save**.
- **Preview plan** shows what will run and where results go, without running.

**Save to library** makes a workflow available in all your projects.
**Export** and **Import** move workflows between people. An imported
workflow, or one edited outside the app, must be reviewed before it runs.

### Run it

Choose **Run** and fill in the inputs. The **Runs** tab shows progress, the
files created, and a log. You can close the window while a run continues.
You get a notification when it finishes or needs you.

- **Waiting for GPU** means another app is using the graphics card. The run
  continues by itself.
- **Retry from failed step** keeps the finished work and tries again.
- **Interrupted** means the computer stopped during a step and the outcome is
  unknown. Look at the files, then retry or skip that step.
- Files from a run that did not finish are kept and marked **Partial
  result**.

### Automation

**Add automation** runs a workflow on a schedule or whenever a file is added
to a folder. Automation stays off until you turn it on. It has daily limits,
never overlaps itself, and still waits for you at review steps. If your
computer was off at a scheduled time, that run is skipped unless you chose
**Run once when possible**. Editing the workflow turns its automation off.

See [workflows.md](workflows.md) for the full details and the file format.

## Safety and privacy

- Everything runs on your computer. Only web research uses the internet.
- Text from files, recordings, and web pages is checked for hidden
  instructions before a model reads it in a workflow. If that check is
  unavailable, the step stops.
- Workflows cannot run programs, delete files, or overwrite files. Code they
  write is saved and never run.

## Put a project away

On the **Settings** tab:

- **Archive** hides the project and makes it read only. Turn on **Show
  archived** to find and restore it.
- **Remove from list** forgets the project and keeps its files. **Add
  existing folder** brings it back.
- **Move to Trash** moves the whole folder to the Trash after you type its
  name.

## Command line

Every feature is also available as `marvinos-projects`. Commands use the
active project unless you add `-p NAME`. Add `--json` for scripts.

```bash
marvinos-projects create "Summer Launch" --template research --use
marvinos-projects create Trailer --parent "Summer Launch"
marvinos-projects decide "Use a warm, informal tone"
marvinos-projects set web_policy=allow
marvinos-projects import ~/Downloads/notes.pdf
marvinos-projects do image.generate prompt="A ceramic mug on a table"
marvinos-projects workflows
marvinos-projects run research-brief topic="tide tables"
marvinos-projects runs
```

Run `marvinos-projects --help` for all commands and
`marvinos-projects COMMAND --help` for one.

## Troubleshooting

| Problem | What to try |
|---|---|
| "This account cannot reach MarvinOS File API" | Log in to the desktop once with that account |
| An action is unavailable | Read the reason shown. Some actions need a newer MarvinOS or a supported graphics card |
| A copied project is reported as a copy | Choose **Give this copy its own identity** |
| A project you moved by hand is missing | Choose **Look for it again**, or run `marvinos-projects rescan --deep` |
| The window does not open | Install `python3-gi` and `gir1.2-webkit2-4.1`, or use the command line |
| Something else | Run `marvinos-projects status` and `journalctl --user -u marvinos-projects` |

Run history and automation live in `~/.local/share/marvinos-projects`.
Removing the `marvinos-projects` package leaves your projects and that
history in place.
