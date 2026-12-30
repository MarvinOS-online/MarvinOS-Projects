# Security notes

## Trust

The service runs as one user and has that user's rights. Any program running
as the same user can call it. The boundaries it defends are:

- **Other users** cannot reach the socket.
- **Web pages** cannot drive the service through a browser.
- **Untrusted content** (file contents, web pages, model output, imported
  workflows, project folders copied from elsewhere) cannot escape the
  project, change a workflow, or loosen the web policy.
- **Chat** can make only the changes the contract gives it.

## Paths and files

- Relative paths reject `..`, absolute paths, `~`, backslashes, NUL, and
  hidden parts. This keeps tools out of `.marvinos-project/`.
- Files are opened one folder at a time with `O_NOFOLLOW`, so symlinks are
  never followed inside a project. Only regular files are opened, without
  blocking on pipes.
- The project root itself is checked against the resolved path, in case a
  parent folder was swapped for a link.
- New files are written to a temporary name and published without replacing
  anything. Only files the service owns are replaced, atomically.
- The asset log refuses hard links.
- Projects and imports are limited to visible folders in the home folder.
- Results reported by File API are accepted only inside the same project and
  outside `Workflows/`, `Subprojects/`, and `PROJECT.md`. The interim adapter
  copies only image and audio files from generators.
- Generated code gets a source or text extension, so it cannot be a launcher.

## Stored data

Manifests, asset records, and workflow files may have been edited by hand or
come from someone else. They are size limited and validated on read. A
damaged web policy becomes `never`. JSON parsing refuses non-finite numbers,
broken Unicode, and nesting deeper than 64 levels. Text extraction from
office files caps decompressed size and refuses DTDs.

## API

- Unix socket, mode 0600. The peer uid must be the owner or root.
- Every change needs `X-Projects-Request: 1` and a JSON body. Unknown fields
  are rejected.
- `X-MarvinOS-*` headers are honored only from root, which is File API.
- Bodies, connections, simultaneous uploads, and long polls are capped.
- The File API token is read for each call and is never stored, logged, or
  returned.
- The command line strips terminal control characters from its output.

## Interface

- The page inserts all content as text and loads nothing from the network.
- Project files are served inline only as raster images, audio, video, or
  plain text, always with `nosniff` and a sandboxing policy.
- The desktop host answers a private scheme, refuses navigation away from
  the page, denies permission requests, and opens only known document and
  media types in other apps.

## Workflows

The rules are in [workflows.md](workflows.md). In short: an allowlist of
actions whose safety properties File API cannot loosen, references with no
expression language, typed file parameters, sanitizing that fails closed,
approval tied to the workflow's hash, and limits on steps, loops, time, disk,
and the size of filled-in values.

## Known limits

- Sanitizing lowers the risk of prompt injection and does not remove it.
  Images and audio reach models unchecked. A misled model can still produce
  poor content inside a step.
- The disk limit is checked before each step, so one step can pass it.
- Read-only access follows hard links that the user placed in a project.
- A brief in a project folder copied from someone else is trusted like any
  other brief. Read it before working in that project.
- The allowlist for Chat applies only when File API marks the call.
