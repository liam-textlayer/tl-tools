# idea-review

Review Markdown files with a human in a local browser and any agent on the command line.
The tool never writes the reviewed file.

## Start

    ./idea-review serve docs/plan.md [--root DIR] [--resume] [--open] [--transcript LOG.jsonl]

`serve` prints one JSON line with the page's full address
(`http://127.0.0.1:8737/s/<id>/docs/plan.md`) and then runs until interrupted or terminated. State lives in
`<root>/.idea-review/<file>.db` (SQLite), one database per file, with the file's folders kept
(`docs/plan.md` is stored in `.idea-review/docs/plan.md.db`); each file's data is fully separate.
Ending `serve` keeps the session, and `--resume` reactivates a session the human stopped. `--open` opens a
browser tab only when no review tab is open; a tab counts as open until it is closed, or for 90 seconds
after it last asked the server for updates.

### The shared server

Every `serve` command joins one background server, which listens on `127.0.0.1` only (no
authentication). The first command starts it, ending a command does not stop it, and while a command
runs it checks about every 2 seconds that the server answers and starts it again if it does not. A
`serve` whose Python source differs from the running server's stops that server and starts its own.
Starting fails with `port_in_use` when something else holds the port.

| Variable | Default | Meaning |
| --- | --- | --- |
| `IDEA_REVIEW_HOME` | `~/.idea-review` | State folder: `registrations/`, `server.log` and lock files; created readable only by you |
| `IDEA_REVIEW_PORT` | `8737` | Port of the shared server |

To stop the server, end every `serve` command and then kill the process whose number
`http://127.0.0.1:8737/_idea-review/api/health` reports.

Each `serve` writes a registration (page id, root, file, transcript, time joined) to the state folder and
holds a lock on it while it runs. One session handles every document in its folder, so a page is *live* while
any `serve` for its folder runs. A page takes its transcript from its own `serve` while that runs, else from the
latest running one in the folder, else from its own last one. Registrations are kept after the
command ends, so its page stays reachable. The page id is derived from the root folder's real path, so a
folder always has the same address. `GET /_idea-review/api/pages` lists every registered page with `id`,
`file`, `address`, `name`, `folder`, `live`, `needs_input` (a task is waiting on you) and `joined`.

One server serves every `.md` file under each registered root. Each is a full review page at
`/s/<id>/<path relative to the root>`, so a relative link from one document to another
resolves to the other's review page. `/` redirects to the page of the most recently joined `serve` that is
still running, else to the most recently joined page.

The **Sessions** button in a page's top bar lists every registered page, live ones first, with its folder,
whether it is live or ended and whether it needs your input; choosing one opens it in the same tab. Arrow
keys move through the list and Esc closes it. Leaving a page with typed, unsaved text asks first. When a
page is ended, a banner says so; you can still comment, and the banner goes away when a `serve` for its
folder joins again.

The **Keys** button beside it, or the `?` key, lists all the keys in a dropdown under the button; Esc, the
button, **Close** or a click elsewhere closes it.

A file's session (and its database) is created the first time its page is opened.
Paths that leave the root, point into `.idea-review/`, are not `.md` files or do not exist get a 403 or
404 page, as does an unknown id. The app's own assets live under `/_idea-review/` and each page's API under
`/s/<id>/_idea-review/`, so documents cannot be served from a folder of that name.

A root-wide `<root>/.idea-review/threads.db` from an earlier version is renamed to the database of
the file it belongs to the first time that file is opened. It is moved only if no other process has it
open and the file has no database yet; otherwise it is left untouched (with a warning, or an error
asking you to stop the old server). Nothing is deleted.

### Upgrading from `code-review`

This tool was previously named `code-review` (launcher `code-review-cli`) and stored its data in
`<root>/.code-review/threads.db`. Nothing is migrated automatically and the old directory is never
touched. To keep an existing session, move it by hand:

    mv <root>/.code-review <root>/.idea-review

## Human (browser)

The document is shown as readable Markdown with the discussion beside it. Text between `$…$` or `$$…$$` renders as a math formula (KaTeX), so a literal dollar sign must be written `\$`. When the file starts with a `#` heading, the header and browser tab show that heading's text instead of the file name; click the name to rename the session by hand (the name is kept in the review database, a blank name clears it, and a manual name wins over the heading); when the server was started with `--transcript`, the open rename field also shows the Claude Code session ID (the log's file name) with a **Copy** button. Select any passage,
press **Comment**, and write a draft; the comment is anchored to the exact text of the file
(including emoji and other non-ASCII text), even when the selection crosses formatting. Drafts,
including replies, are private until **Send**; Ctrl+Enter saves the draft being typed and
Ctrl+Shift+Enter saves it and then sends all drafts. Threads can be resolved and reopened. The agent cannot resolve a
thread, except that replying to a general thread in which you only dismissed a status page item
resolves it (`reply` then prints `"resolved": true`). Clicking an
underlined passage or a thread's quote jumps between the two. The message box at the top of the discussion
panel starts a general thread that is not tied to any passage; it works like any other thread. A thread whose
quote is no longer in the file is listed under **No longer on the page** and can still be replied to and
resolved. **Show changes** switches the document to its
Markdown source with live word changes against the latest accepted version (added words
in green, removed words in yellow and struck through) and thread line numbers; selecting and commenting work
there too. **Commit** accepts the file as it is now as a new version (the initial file is the
baseline). **Stop** ends the review and releases anyone waiting.

## Agent (command line)

Run from the root, or pass `--root`. `--file FILE` (relative to the root, as for `serve`) says which
reviewed file a command is about and is required for `show` and `reply`; `new` takes the file as
its first argument. `list` and `wait` cover every file under the root that has a review session
when `--file` is omitted. Every command prints one JSON document; failures go to
stderr as `{"ok": false, "error": {...}}`. Exit codes: 0 ok, 1 failure, 2 usage, 3 wait timeout.

    idea-review list [--file FILE] [--status pending|open|resolved|all]
    idea-review show --file FILE THREAD_ID
    idea-review reply --file FILE THREAD_ID MESSAGE
    idea-review new FILE L1 L2 MESSAGE        # inclusive 1-based lines
    idea-review wait [--file FILE] [--after CURSOR] [--timeout SECONDS|none]

    idea-review task add --file FILE TEXT
    idea-review task set --file FILE ID open|done|needs_input
    idea-review task edit --file FILE ID TEXT
    idea-review task list --file FILE

    idea-review recycle-ready --file FILE     # the handover for a requested recycle is written

A general thread (started from the message box) has `"general": true`, `"quote"` (`"quote_preview"` in `list`)
`null` and a `position` of `{"state": "general", "start_line": null, "end_line": null}`; every other thread has
`"general": false`. Answer it with `reply` like any other thread.

`pending` (the default) lists open threads whose last sent message is the human's. Every listed
thread names its `file`; without `--file`, `sessions` also maps each file to its session state.
`wait` returns `send`, `commit` and `stop` events, each with the `file` it belongs to. Pass the
returned `cursor` as `--after` to replay anything missed. With `--file`, the cursor is that file's
event id and a stopped session always yields its stop event. Without `--file`, the cursor is an
opaque text (pass it back unchanged), events are listed oldest first, files that gain a session
while waiting are included, and stop events are reported only when they happen. `--timeout none`
waits with no time limit.

Each thread stores its quoted text plus surrounding context. After edits the quote is followed to
its new lines; if it is gone or cannot be told apart from a repeat, the thread is `outdated`
(`missing` or `ambiguous`) and keeps its original line numbers.

## Tasks

Each file's review keeps a task list, stored in its database and shown in a **Tasks** panel on the left,
below the table of contents ("No tasks yet" when empty). The agent keeps it with `idea-review task`:
`add` appends an open task and returns its `task_id` and `task`, `set` changes a task's state
(`open`, `done` or `needs_input`), `edit` rewords it, and `list` prints every task in order; each
`task` has `id`, `text`, `state`, `position`, `created_at` and `updated_at`. The agent cannot remove
tasks. In the browser a task shows a read-only checkbox (checked when done), its text as inline
Markdown, and a "needs you" badge when it is `needs_input`; **×** clears one task and **Clear done**
clears every done task. Databases from before tasks existed gain the task table automatically.

## Line anchors

A review page opened with `#L<n>` or `#L<a>-L<b>` (1-based, inclusive source lines, e.g.
`/s/<id>/sources/s1.md#L40-L47`) scrolls to the rendered text of those lines and highlights it, in a colour
separate from comment highlights. The highlight follows later changes to the fragment and goes away
when it is cleared; a fragment that is malformed or beyond the end of the file does nothing.

## Limits

- Files must be UTF-8, non-empty and at most 5 MiB; line endings are normalized to `\n`.
- The rendered view supports CommonMark and GitHub-flavoured Markdown: headings, paragraphs,
  lists (including task lists), block quotes, emphasis, strong text, strikethrough, inline and
  fenced code, rules, tables, footnotes, autolinks and hard breaks. Links with an `http(s)` or relative
  target are real links that open in a new tab; relative targets resolve against the current
  document's URL, so `sources/s1.md#L40-L47` opens that file's review page. Links with any other
  scheme (such as `javascript:`) show their label only. Selecting link text still creates a
  comment; only a plain click follows the link. Images show their alt text as a link and are never fetched. Raw
  HTML is shown as plain text and never interpreted, with one exception: a block consisting of a
  single `<iframe src="path/to/page.html" height="400"></iframe>` with a relative `src` is shown
  as a live sandboxed frame (scripts allowed, `height` in pixels, default 600; other attributes
  are ignored). The page is served from the page id's `/_idea-review/files/` and must sit in the reviewed document's folder
  or below; anything outside that folder is refused.
- The browser polls about once a second.

## Rebuilding the Markdown bundle

The browser page parses Markdown with a bundled copy of `mdast-util-from-markdown` and the GFM
extensions, checked in as `idea_review/web/vendor/markdown-lib.js`. After changing the entry file in
`build/` or the dependency versions, rebuild it (Node required):

    npm install && npm run build

## Status page

`/status-page` (a skill) turns a Claude Code session into a conversation through one Markdown page,
`<cwd>/.status-page/STATUS.md`, that Claude keeps rewriting with the sections `Working on`, `Right now`,
and `Needs your input`. The page is served by this tool; comment on it as above and the terminal keeps
working as usual. The agent also keeps the page's task list with `idea-review task` (see Tasks).

The skill passes `--transcript` the session log recorded in the session's marker, so the page
shows the conversation and recent activity beside it.

Four hooks keep the page current. `./install` links them into `~/.claude/hooks` and adds any that
`~/.claude/settings.json` does not already run (writing `settings.json.bak-<timestamp>` first; a file that
is not valid JSON is left alone). The snippet below shows the entries it adds, for reference or for adding
by hand; the hooks do nothing in a session that has not run `/status-page`.
The Stop hook blocks the end of a turn until the page has been rewritten and every pending comment is
answered, and allows stopping when idea-review cannot be reached. The hooks also keep
`claude-state.json` (`{"state": "working" or "idle", "at": epoch seconds}`) beside the page, and the page
header shows a spinner and "Claude is working" or "Claude is idle" from it; a `working` state older than
15 minutes shows "Claude may have stopped".

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "Skill",
        "hooks": [{ "type": "command", "command": "~/.claude/hooks/mark-status-page-active.sh" }]
      },
      {
        "hooks": [{ "type": "command", "command": "bash ~/.claude/hooks/mark-status-page-working.sh" }]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [{ "type": "command", "command": "~/.claude/hooks/record-status-page-prompt.sh" }]
      }
    ],
    "Stop": [
      {
        "hooks": [{ "type": "command", "command": "~/.claude/hooks/require-status-page-update.sh" }]
      }
    ]
  }
}
```

### Session panel

`serve --transcript PATH` takes a Claude Code session log (JSONL) and shows a collapsible **Session** panel
under the page, refreshed every 3 seconds; without the option there is no panel. **Conversation** lists the
user's typed messages and Claude's text replies, oldest first, the last 40 (each cut to 2000 characters);
tool calls and results, system and meta entries, injected skill text and side-thread entries are left out.
**Activity** lists the last 15 steps, newest first, with their time: each tool call as one line (the tool
name and its main argument, cut to 160 characters) and Claude's reasoning text where the log has it (cut to
400 characters). Only the last 4 MiB of the log is read. Lines that do not parse are skipped, and a log that
cannot be read gives empty lists and a note in the panel header. The panel is fed by the read-only route
`GET /s/<id>/_idea-review/api/session`, which answers `{"enabled": false}` without `--transcript`. A `serve` that
joins the same file again replaces the transcript.

### Recycling a long session

With a session panel (`--transcript`), the page header has a **Recycle** button. Pressing it (after a
confirmation) writes `<root>/recycle.json` (`{"state": "requested", "session_id", "at"}`, the session id being
the transcript's file name without `.jsonl`) and records a `recycle` event, which `idea-review wait` returns.
The skill then brings the page and tasks up to date, writes a handover note at the top of `Right now`, answers
pending comments and runs `idea-review recycle-ready --file STATUS.md`, which sets the state to `ready`. **Cancel**
beside "Handing over…" removes the request (`POST /s/<id>/_idea-review/api/recycle/cancel`).

`claudec` (linked into `~/bin` by `./install`) is `claudes` with this built in: run it instead of `claudes`, with
the same arguments. While it runs it records its pid in `<cwd>/.status-page/claudec.json`. When `recycle.json` turns
`ready` it ends the running session (SIGINT, then SIGTERM after 5 seconds, then SIGKILL), deletes `recycle.json`
and runs `claudes-from SESSION_ID --then ...` in the same terminal, so the continuing session's first instruction is
to invoke `status-page`, which reuses the existing page. It repeats this for every recycle; when a session ends any
other way, `claudec` exits with its exit code. If `claudes-from` fails to start it prints the command and exits
non-zero.

The page's address does not change, so the open browser tab carries on into the continuing session.

Without `claudec` (the session route reports `claudec: false` when `claudec.json` is missing or names a dead
process), the `serve` command keeps running after `ready` and the page shows `claudes-from SESSION_ID` with a **Copy** button:
quit Claude and paste it into a terminal in the same folder.

`GET /s/<id>/_idea-review/api/session` reports `recycle` (`null`, `"requested"` or `"ready"`, only for a request made for
the session it shows) and `claudec`.

## Tests

    python3 -m unittest discover -s tests -t .

Node, when installed, also runs the syntax check and the helper tests in `tests/js`.
