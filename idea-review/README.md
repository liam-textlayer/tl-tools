# idea-review

Review Markdown files with a human in a local browser and any agent on the command line.
The tool never writes the reviewed file.

## Start

    ./idea-review serve docs/plan.md [--root DIR] [--port N] [--resume] [--open]

The server listens on `127.0.0.1` only (no authentication) and prints its URL. State lives in
`<root>/.idea-review/<file>.db` (SQLite), one database per file, with the file's folders kept
(`docs/plan.md` is stored in `.idea-review/docs/plan.md.db`). Run one server per file, as many as you
like in the same root; their data is fully separate. Stopping the server keeps the session, and
`--resume` reactivates a session the human stopped.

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

The document is shown as readable Markdown with the discussion beside it. Select any passage,
press **Comment**, and write a draft; the comment is anchored to the exact text of the file
(including emoji and other non-ASCII text), even when the selection crosses formatting. Drafts,
including replies, are private until **Send**. Threads can be resolved and reopened. Clicking a
highlight or a thread's quote jumps between the two. **Show changes** switches the document to its
Markdown source with live word changes against the latest accepted version (added words
highlighted, removed words struck through) and thread line numbers; selecting and commenting work
there too. **Commit** accepts the file as it is now as a new version (the initial file is the
baseline). **Stop** ends the review and releases anyone waiting.

## Agent (command line)

Run from the root, or pass `--root`. `--file FILE` (relative to the root, as for `serve`) says which
reviewed file a command is about and is required for `list`, `show`, `reply` and `wait`. Every command prints one JSON document; failures go to
stderr as `{"ok": false, "error": {...}}`. Exit codes: 0 ok, 1 failure, 2 usage, 3 wait timeout.

    idea-review list --file FILE [--status pending|open|resolved|all]
    idea-review show --file FILE THREAD_ID
    idea-review reply --file FILE THREAD_ID MESSAGE
    idea-review new FILE L1 L2 MESSAGE        # inclusive 1-based lines
    idea-review wait --file FILE [--after EVENT_ID] [--timeout SECONDS|none]

`pending` (the default) lists open threads whose last sent message is the human's. `wait` returns
`send`, `commit` and `stop` events (each with the `file` it belongs to); pass the returned `cursor` as `--after` to replay anything
missed. `--timeout none` waits with no time limit. A stopped session always yields its stop event.

Each thread stores its quoted text plus surrounding context. After edits the quote is followed to
its new lines; if it is gone or cannot be told apart from a repeat, the thread is `outdated`
(`missing` or `ambiguous`) and keeps its original line numbers.

## Limits

- Files must be UTF-8, non-empty and at most 5 MiB; line endings are normalized to `\n`.
- The rendered view supports CommonMark and GitHub-flavoured Markdown: headings, paragraphs,
  lists (including task lists), block quotes, emphasis, strong text, strikethrough, inline and
  fenced code, rules, tables, footnotes, autolinks and hard breaks. Links show their label only
  (the target is in the tooltip); images show their alt text as a link and are never fetched. Raw
  HTML is shown as plain text and never interpreted, with one exception: a block consisting of a
  single `<iframe src="path/to/page.html" height="400"></iframe>` with a relative `src` is shown
  as a live sandboxed frame (scripts allowed, `height` in pixels, default 600; other attributes
  are ignored). The page is served from `/files/` and must sit in the reviewed document's folder
  or below; anything outside that folder is refused.
- The browser polls about once a second.

## Rebuilding the Markdown bundle

The browser page parses Markdown with a bundled copy of `mdast-util-from-markdown` and the GFM
extensions, checked in as `idea_review/web/vendor/markdown-lib.js`. After changing the entry file in
`build/` or the dependency versions, rebuild it (Node required):

    npm install && npm run build

## Tests

    python3 -m unittest discover -s tests -t .

Node, when installed, also runs the syntax check and the helper tests in `tests/js`.
