"""SQLite persistence for one file's review session: versions, threads, messages and events.

Every operation opens its own short-lived connection. Write operations run in a single
IMMEDIATE transaction and never wait while holding it, so separate processes (the server and
any number of command line invocations) can share the database file safely.
"""

import contextlib
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone

from .errors import ReviewError
from .files import STATE_DIRECTORY, real_root

DATABASE_SUFFIX = ".db"
LEGACY_DATABASE_NAME = "threads.db"
BUSY_TIMEOUT_SECONDS = 10
LEGACY_LOCK_TIMEOUT_SECONDS = 1
LEGACY_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
MAX_MESSAGE_CHARS = 20000
MAX_NAME_CHARS = 200
MAX_TASK_CHARS = 500
TASK_STATES = ("open", "done", "needs_input")
# A thread about the document as a whole stores an empty quote and line 0; a real quote is never empty.
GENERAL_QUOTE = ""
GENERAL_LINE = 0
# How the body of a message that only reports a dismissed item starts.
DISMISSAL_PREFIX = "Dismissed: "

TASKS_TABLE = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'done', 'needs_input')),
    position INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

EVENTS_TABLE = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL CHECK (type IN ('send', 'commit', 'stop', 'recycle')),
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS session (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    file TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('active', 'stopped')),
    revision INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    name TEXT
);
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('baseline', 'commit')),
    content TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS threads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    quote TEXT NOT NULL,
    prefix TEXT NOT NULL,
    suffix TEXT NOT NULL,
    start_offset INTEGER NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    created_by TEXT NOT NULL CHECK (created_by IN ('human', 'agent')),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id INTEGER NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    author TEXT NOT NULL CHECK (author IN ('human', 'agent')),
    body TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('draft', 'sent')),
    created_at TEXT NOT NULL,
    sent_at TEXT
);
""" + EVENTS_TABLE + TASKS_TABLE


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def validate_message(body):
    """Return the message text, or raise if it is blank or too long."""
    if not isinstance(body, str) or not body.strip():
        raise ReviewError("bad_message", "Message must not be blank")
    if len(body) > MAX_MESSAGE_CHARS:
        raise ReviewError("bad_message", "Message is longer than %d characters" % MAX_MESSAGE_CHARS)
    return body


def normalize_name(name):
    """Return the manual session name trimmed, None when blank, or raise if it is too long."""
    if not isinstance(name, str):
        raise ReviewError("bad_name", "Name must be text")
    name = name.strip()
    if len(name) > MAX_NAME_CHARS:
        raise ReviewError("bad_name", "Name is longer than %d characters" % MAX_NAME_CHARS)
    return name or None


def validate_task_text(text):
    """Return the task text trimmed, or raise if it is blank or too long."""
    if not isinstance(text, str) or not text.strip():
        raise ReviewError("bad_task", "Task text must not be blank")
    text = text.strip()
    if len(text) > MAX_TASK_CHARS:
        raise ReviewError("bad_task", "Task text is longer than %d characters" % MAX_TASK_CHARS)
    return text


def validate_task_state(state):
    """Return the task state, or raise if it is not one of TASK_STATES."""
    if state not in TASK_STATES:
        raise ReviewError("bad_state", "Task state must be one of: " + ", ".join(TASK_STATES))
    return state


def database_path(root, file):
    """Path of the database holding the review of file, a path relative to root.

    The file's folders are kept, so equal basenames in different folders get different databases.
    """
    relative = os.path.normpath(file)
    if os.path.isabs(relative) or relative == os.pardir or relative.startswith(os.pardir + os.sep):
        raise ReviewError("outside_root", "File is outside the review root: " + file)
    if relative == LEGACY_DATABASE_NAME[: -len(DATABASE_SUFFIX)]:
        raise ReviewError("bad_file", "This file name would collide with the legacy review database: " + file)
    return os.path.join(real_root(root), STATE_DIRECTORY, relative + DATABASE_SUFFIX)


def reviewed_files(root):
    """Sorted paths, relative to root, of every file that has a review database."""
    state_directory = os.path.join(real_root(root), STATE_DIRECTORY)
    files = []
    for directory, _, names in os.walk(state_directory):
        for name in names:
            relative = os.path.relpath(os.path.join(directory, name), state_directory)
            if relative.endswith(DATABASE_SUFFIX) and relative != LEGACY_DATABASE_NAME:
                files.append(relative[: -len(DATABASE_SUFFIX)])
    return sorted(files)


def _legacy_database_path(root):
    return os.path.join(real_root(root), STATE_DIRECTORY, LEGACY_DATABASE_NAME)


def _legacy_in_use_error():
    return ReviewError("legacy_in_use", "Legacy review data is in use; stop the old review server and retry", 409)


def _warn_left_in_place(legacy_path, file):
    print("warning: %s also holds a review of %s and was left in place" % (legacy_path, file), file=sys.stderr)


def _move_legacy_database(legacy_path, file, target_path):
    """Move the root-wide database to target_path if it belongs to file; never overwrites.

    The legacy database is locked exclusively for the whole move. Its write-ahead log is
    checkpointed and removed first, and any remaining sidecar file stops the move. The target
    is created with a hard link and the legacy name is unlinked afterwards, so an existing
    target is never replaced and only one of several concurrent movers can succeed.
    """
    try:
        connection = sqlite3.connect(legacy_path, timeout=LEGACY_LOCK_TIMEOUT_SECONDS, isolation_level=None)
    except sqlite3.Error:
        return
    try:
        try:
            try:
                row = connection.execute("SELECT file FROM session WHERE id = 1").fetchone()
            except sqlite3.OperationalError as error:
                if "no such table" in str(error):
                    return
                raise
            except sqlite3.DatabaseError:
                return
            if row is None or row[0] != file:
                return
            if os.path.exists(target_path):
                _warn_left_in_place(legacy_path, file)
                return
            if connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
                if connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] != 0:
                    raise _legacy_in_use_error()
                if connection.execute("PRAGMA journal_mode = DELETE").fetchone()[0] == "wal":
                    raise _legacy_in_use_error()
            connection.execute("BEGIN EXCLUSIVE")
            row = connection.execute("SELECT file FROM session WHERE id = 1").fetchone()
            if row is None or row[0] != file:
                return
            if any(os.path.exists(legacy_path + suffix) for suffix in LEGACY_SIDECAR_SUFFIXES):
                raise _legacy_in_use_error()
            os.makedirs(os.path.dirname(target_path), exist_ok=True)
            try:
                os.link(legacy_path, target_path)
            except FileExistsError:
                _warn_left_in_place(legacy_path, file)
                return
            os.unlink(legacy_path)
        except sqlite3.OperationalError:
            raise _legacy_in_use_error()
        finally:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
    finally:
        connection.close()


def _event_row(row):
    return {"id": row["id"], "type": row["type"], "created_at": row["created_at"], "payload": json.loads(row["payload"])}


class ReviewStore:
    """The database of one reviewed file."""

    def __init__(self, root, file):
        self.file = file
        self.path = database_path(root, file)
        self._adopt_legacy_database(_legacy_database_path(root))

    def _adopt_legacy_database(self, legacy_path):
        """Take over the root-wide database when it holds this file's review and this file has none."""
        if os.path.exists(legacy_path):
            _move_legacy_database(legacy_path, self.file, self.path)

    @contextlib.contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
        finally:
            connection.close()

    @contextlib.contextmanager
    def _read(self):
        if not os.path.exists(self.path):
            raise ReviewError(
                "no_session",
                "No review session for %s; start one with: idea-review serve %s" % (self.file, self.file),
            )
        with self._connect() as connection:
            yield connection

    @contextlib.contextmanager
    def _write(self, require_active=True):
        with self._read() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                if require_active and self._session_row(connection)["state"] != "active":
                    raise ReviewError("session_stopped", "The review session is stopped", 409)
                yield connection
                connection.execute("UPDATE session SET revision = revision + 1")
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise

    @staticmethod
    def _add_missing_columns(connection):
        """Upgrade a database created before the session had a manual name or the recycle event type."""
        columns = [row["name"] for row in connection.execute("PRAGMA table_info(session)")]
        if "name" not in columns:
            connection.execute("ALTER TABLE session ADD COLUMN name TEXT")
        events_sql = connection.execute("SELECT sql FROM sqlite_master WHERE name = 'events'").fetchone()["sql"]
        if "'recycle'" not in events_sql:
            connection.execute("ALTER TABLE events RENAME TO events_before_recycle")
            connection.execute(EVENTS_TABLE)
            connection.execute("INSERT INTO events SELECT id, type, payload, created_at FROM events_before_recycle")
            connection.execute("DROP TABLE events_before_recycle")

    @staticmethod
    def _task_view(row):
        return {key: row[key] for key in ("id", "text", "state", "position", "created_at", "updated_at")}

    @staticmethod
    def _require_task(connection, task_id):
        row = connection.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise ReviewError("not_found", "No such task: %s" % task_id, 404)
        return row

    @staticmethod
    def _manual_name(row):
        return row["name"] if "name" in row.keys() else None

    @staticmethod
    def _session_row(connection):
        row = connection.execute("SELECT * FROM session WHERE id = 1").fetchone()
        if row is None:
            raise ReviewError("no_session", "No review session in this database")
        return row

    def open_session(self, baseline_content, baseline_sha, resume):
        """Create the session on first use, or reopen it; returns (session, created).

        A stopped session stays stopped unless resume is set.
        """
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(SCHEMA)
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._add_missing_columns(connection)
                row = connection.execute("SELECT * FROM session WHERE id = 1").fetchone()
                created = row is None
                if created:
                    connection.execute(
                        "INSERT INTO session (id, file, state, created_at) VALUES (1, ?, 'active', ?)", (self.file, _now())
                    )
                    connection.execute(
                        "INSERT INTO versions (kind, content, sha256, created_at) VALUES ('baseline', ?, ?, ?)",
                        (baseline_content, baseline_sha, _now()),
                    )
                elif resume and row["state"] == "stopped":
                    connection.execute("UPDATE session SET state = 'active', revision = revision + 1")
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            session = dict(self._session_row(connection))
        return session, created

    def session(self):
        with self._read() as connection:
            row = self._session_row(connection)
            return {
                "file": row["file"],
                "state": row["state"],
                "revision": row["revision"],
                "created_at": row["created_at"],
                "name": self._manual_name(row),
            }

    def set_name(self, name):
        """Store the manual session name; a blank name clears it."""
        name = normalize_name(name)
        with self._write(require_active=False) as connection:
            self._add_missing_columns(connection)
            connection.execute("UPDATE session SET name = ?", (name,))

    def tasks(self):
        """Every task in display order; a database from before tasks existed has none."""
        with self._read() as connection:
            try:
                rows = connection.execute("SELECT * FROM tasks ORDER BY position, id").fetchall()
            except sqlite3.OperationalError as error:
                if "no such table" not in str(error):
                    raise
                return []
            return [self._task_view(row) for row in rows]

    def add_task(self, text):
        """Append an open task; returns it."""
        text = validate_task_text(text)
        with self._write() as connection:
            connection.execute(TASKS_TABLE)
            now = _now()
            cursor = connection.execute(
                "INSERT INTO tasks (text, state, position, created_at, updated_at)"
                " VALUES (?, 'open', (SELECT COALESCE(MAX(position), 0) + 1 FROM tasks), ?, ?)",
                (text, now, now),
            )
            return self._task_view(self._require_task(connection, cursor.lastrowid))

    def set_task_state(self, task_id, state):
        """Set a task's state; returns the task."""
        validate_task_state(state)
        with self._write() as connection:
            connection.execute(TASKS_TABLE)
            self._require_task(connection, task_id)
            connection.execute("UPDATE tasks SET state = ?, updated_at = ? WHERE id = ?", (state, _now(), task_id))
            return self._task_view(self._require_task(connection, task_id))

    def edit_task(self, task_id, text):
        """Replace a task's text; returns the task."""
        text = validate_task_text(text)
        with self._write() as connection:
            connection.execute(TASKS_TABLE)
            self._require_task(connection, task_id)
            connection.execute("UPDATE tasks SET text = ?, updated_at = ? WHERE id = ?", (text, _now(), task_id))
            return self._task_view(self._require_task(connection, task_id))

    def clear_task(self, task_id):
        """Remove one task, whatever its state."""
        with self._write(require_active=False) as connection:
            connection.execute(TASKS_TABLE)
            self._require_task(connection, task_id)
            connection.execute("DELETE FROM tasks WHERE id = ?", (task_id,))

    def clear_done_tasks(self):
        """Remove every done task; returns how many were removed."""
        with self._write(require_active=False) as connection:
            connection.execute(TASKS_TABLE)
            return connection.execute("DELETE FROM tasks WHERE state = 'done'").rowcount

    def latest_version(self):
        with self._read() as connection:
            row = connection.execute("SELECT * FROM versions ORDER BY id DESC LIMIT 1").fetchone()
            return dict(row)

    def version_summaries(self):
        with self._read() as connection:
            rows = connection.execute("SELECT id, kind, sha256, created_at FROM versions ORDER BY id").fetchall()
            return [dict(row) for row in rows]

    def create_thread(self, anchor, start_line, end_line, author, body):
        """Create a thread whose first message is a draft (human) or sent (agent)."""
        validate_message(body)
        with self._write() as connection:
            cursor = connection.execute(
                "INSERT INTO threads (quote, prefix, suffix, start_offset, start_line, end_line, created_by, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (anchor.quote, anchor.prefix, anchor.suffix, anchor.start, start_line, end_line, author, _now()),
            )
            thread_id = cursor.lastrowid
            self._insert_message(connection, thread_id, author, body)
            return thread_id

    def create_general_thread(self, author, body):
        """Create a thread not tied to any passage; its first message is a draft (human) or sent (agent)."""
        validate_message(body)
        with self._write() as connection:
            cursor = connection.execute(
                "INSERT INTO threads (quote, prefix, suffix, start_offset, start_line, end_line, created_by, created_at)"
                " VALUES (?, '', '', 0, ?, ?, ?, ?)",
                (GENERAL_QUOTE, GENERAL_LINE, GENERAL_LINE, author, _now()),
            )
            thread_id = cursor.lastrowid
            self._insert_message(connection, thread_id, author, body)
            return thread_id

    @staticmethod
    def _insert_message(connection, thread_id, author, body):
        state = "draft" if author == "human" else "sent"
        now = _now()
        cursor = connection.execute(
            "INSERT INTO messages (thread_id, author, body, state, created_at, sent_at) VALUES (?, ?, ?, ?, ?, ?)",
            (thread_id, author, body, state, now, now if state == "sent" else None),
        )
        return cursor.lastrowid

    def add_message(self, thread_id, author, body):
        """Add a reply. Agents can only reply to threads that have a sent message."""
        validate_message(body)
        with self._write() as connection:
            self._require_thread(connection, thread_id, visible_to_agent=author == "agent")
            return self._insert_message(connection, thread_id, author, body)

    def add_agent_reply(self, thread_id, body):
        """Add the agent's reply, resolving a thread that only reports a dismissal; returns (message id, whether it resolved)."""
        validate_message(body)
        with self._write() as connection:
            self._require_thread(connection, thread_id, visible_to_agent=True)
            message_id = self._insert_message(connection, thread_id, "agent", body)
            resolved = self._is_open_dismissal(connection, thread_id)
            if resolved:
                connection.execute("UPDATE threads SET status = 'resolved' WHERE id = ?", (thread_id,))
            return message_id, resolved

    @staticmethod
    def _is_open_dismissal(connection, thread_id):
        """Whether the thread is open, general, started by the human, and a dismissal is all the human wrote, drafts included."""
        thread = connection.execute("SELECT quote, created_by, status FROM threads WHERE id = ?", (thread_id,)).fetchone()
        if (thread["quote"], thread["created_by"], thread["status"]) != (GENERAL_QUOTE, "human", "open"):
            return False
        written = connection.execute(
            "SELECT body FROM messages WHERE thread_id = ? AND author = 'human'", (thread_id,)
        ).fetchall()
        return len(written) == 1 and written[0]["body"].startswith(DISMISSAL_PREFIX)

    @staticmethod
    def _require_thread(connection, thread_id, visible_to_agent):
        row = connection.execute("SELECT id FROM threads WHERE id = ?", (thread_id,)).fetchone()
        if row is not None and visible_to_agent:
            row = connection.execute(
                "SELECT 1 FROM messages WHERE thread_id = ? AND state = 'sent' LIMIT 1", (thread_id,)
            ).fetchone()
        if row is None:
            raise ReviewError("not_found", "No such thread: %s" % thread_id, 404)

    def delete_draft(self, message_id):
        """Delete an unsent human message; a thread left without messages is removed too."""
        with self._write() as connection:
            row = connection.execute("SELECT thread_id, state FROM messages WHERE id = ?", (message_id,)).fetchone()
            if row is None or row["state"] != "draft":
                raise ReviewError("not_found", "No such draft message: %s" % message_id, 404)
            connection.execute("DELETE FROM messages WHERE id = ?", (message_id,))
            remaining = connection.execute("SELECT 1 FROM messages WHERE thread_id = ? LIMIT 1", (row["thread_id"],)).fetchone()
            if remaining is None:
                connection.execute("DELETE FROM threads WHERE id = ?", (row["thread_id"],))

    def set_thread_status(self, thread_id, status):
        with self._write() as connection:
            self._require_thread(connection, thread_id, visible_to_agent=False)
            connection.execute("UPDATE threads SET status = ? WHERE id = ?", (status, thread_id))

    def send_drafts(self):
        """Mark every draft as sent and record a send event listing them; returns the event."""
        with self._write() as connection:
            drafts = connection.execute(
                "SELECT m.id, m.thread_id, m.body, t.quote, t.created_by,"
                " (SELECT COUNT(*) FROM messages s WHERE s.thread_id = m.thread_id AND s.state = 'sent') AS sent_before"
                " FROM messages m JOIN threads t ON t.id = m.thread_id WHERE m.state = 'draft' ORDER BY m.id"
            ).fetchall()
            if not drafts:
                raise ReviewError("no_drafts", "There are no draft messages to send", 409)
            now = _now()
            connection.execute("UPDATE messages SET state = 'sent', sent_at = ? WHERE state = 'draft'", (now,))
            payload = {
                "messages": [
                    {
                        "thread_id": row["thread_id"],
                        "message_id": row["id"],
                        "author": "human",
                        "body": row["body"],
                        "quote": None if row["quote"] == GENERAL_QUOTE else row["quote"],
                        "general": row["quote"] == GENERAL_QUOTE,
                        "new_thread": row["sent_before"] == 0,
                    }
                    for row in drafts
                ]
            }
            return self._insert_event(connection, "send", payload)

    def commit_version(self, content, sha256, stats):
        """Save content as an accepted version and record a commit event; returns the event."""
        with self._write() as connection:
            now = _now()
            cursor = connection.execute(
                "INSERT INTO versions (kind, content, sha256, created_at) VALUES ('commit', ?, ?, ?)", (content, sha256, now)
            )
            payload = {"version_id": cursor.lastrowid, "sha256": sha256, **stats}
            return self._insert_event(connection, "commit", payload)

    def record_recycle_request(self, session_id):
        """Record that the human asked for the Claude Code session to be handed over; returns the event."""
        with self._write() as connection:
            return self._insert_event(connection, "recycle", {"session_id": session_id})

    def stop_session(self):
        """End the review and record the terminal stop event; returns the event."""
        with self._write() as connection:
            connection.execute("UPDATE session SET state = 'stopped'")
            return self._insert_event(connection, "stop", {})

    @staticmethod
    def _insert_event(connection, event_type, payload):
        now = _now()
        cursor = connection.execute(
            "INSERT INTO events (type, payload, created_at) VALUES (?, ?, ?)", (event_type, json.dumps(payload), now)
        )
        return {"id": cursor.lastrowid, "type": event_type, "created_at": now, "payload": payload}

    def events_after(self, after_id):
        with self._read() as connection:
            rows = connection.execute("SELECT * FROM events WHERE id > ? ORDER BY id", (after_id,)).fetchall()
            return [_event_row(row) for row in rows]

    def latest_event_id(self):
        with self._read() as connection:
            row = connection.execute("SELECT COALESCE(MAX(id), 0) AS id FROM events").fetchone()
            return row["id"]

    def latest_stop_event(self):
        with self._read() as connection:
            row = connection.execute("SELECT * FROM events WHERE type = 'stop' ORDER BY id DESC LIMIT 1").fetchone()
            return None if row is None else _event_row(row)

    def snapshot(self, include_drafts):
        """Return (session, threads) from one consistent read.

        Without drafts, only threads with a sent message are included and only their sent messages.
        """
        with self._read() as connection:
            connection.execute("BEGIN")
            try:
                session = self._session_row(connection)
                thread_rows = connection.execute("SELECT * FROM threads ORDER BY id").fetchall()
                message_rows = connection.execute("SELECT * FROM messages ORDER BY id").fetchall()
            finally:
                connection.execute("COMMIT")
        messages_by_thread = {}
        for row in message_rows:
            if include_drafts or row["state"] == "sent":
                messages_by_thread.setdefault(row["thread_id"], []).append(
                    {
                        "id": row["id"],
                        "author": row["author"],
                        "body": row["body"],
                        "state": row["state"],
                        "created_at": row["created_at"],
                    }
                )
        threads = []
        for row in thread_rows:
            messages = messages_by_thread.get(row["id"], [])
            if not messages:
                continue
            thread = dict(row)
            thread["general"] = row["quote"] == GENERAL_QUOTE
            thread["messages"] = messages
            threads.append(thread)
        session_info = {
            "file": session["file"],
            "state": session["state"],
            "revision": session["revision"],
            "name": self._manual_name(session),
        }
        return session_info, threads
