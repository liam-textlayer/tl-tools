"""Review operations shared by the command line and the browser server.

A ReviewService couples one reviewed file with its own database. It composes thread views
(current or outdated positions), enforces which side may do what, and implements event waiting.
"""

import json
import os
import re
import sqlite3
import threading
import time

from . import anchors
from .diffing import word_diff
from .errors import ReviewError
from .files import read_review_file
from .store import ReviewStore, database_path, reviewed_files, validate_message

POLL_SECONDS = 0.2
MAX_WAIT_SECONDS = 3600
MAX_QUOTE_CHARS = 20000
PREVIEW_CHARS = 200
DIFF_CACHE_SIZE = 4


def _line_list(content):
    lines = content.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


class ReviewService:
    def __init__(self, root, file):
        self.root = root
        self.file = file
        self.store = ReviewStore(root, file)
        self._diff_cache = {}
        self._diff_lock = threading.Lock()

    def read_file(self):
        """Return (content, sha256) of the session's file."""
        return read_review_file(self.root, self.store.session()["file"])

    def _read_file_or_error(self, file):
        try:
            content, sha = read_review_file(self.root, file)
            return content, sha, None
        except ReviewError as error:
            return None, None, error

    @staticmethod
    def _position(content, thread, for_browser):
        if thread["general"]:
            return {"state": "general", "start_line": None, "end_line": None}
        anchor = anchors.Anchor(thread["quote"], thread["prefix"], thread["suffix"], thread["start_offset"])
        original = {"start_line": thread["start_line"], "end_line": thread["end_line"]}
        if content is None:
            return {"state": "unknown", "original": original}
        location = anchors.locate(content, anchor)
        if location.state == "outdated":
            return {"state": "outdated", "reason": location.reason, "original": original}
        first, last = anchors.line_span(content, location.start, location.end)
        position = {
            "state": "current",
            "start_line": first,
            "end_line": last,
            "moved": (first, last) != (thread["start_line"], thread["end_line"]),
            "original": original,
        }
        if for_browser:
            position["start"] = anchors.index_to_utf16(content, location.start)
            position["end"] = anchors.index_to_utf16(content, location.end)
        return position

    def _thread_view(self, content, thread, for_browser):
        sent = [m for m in thread["messages"] if m["state"] == "sent"]
        view = {
            "id": thread["id"],
            "status": thread["status"],
            "created_by": thread["created_by"],
            "created_at": thread["created_at"],
            "general": thread["general"],
            "quote": None if thread["general"] else thread["quote"],
            "position": self._position(content, thread, for_browser),
            "pending": thread["status"] == "open" and bool(sent) and sent[-1]["author"] == "human",
            "messages": thread["messages"],
        }
        return view

    # ---- command line operations -------------------------------------------------

    def list_threads(self, status):
        """List threads visible to the agent. status is pending, open, resolved or all."""
        session, threads = self.store.snapshot(include_drafts=False)
        content, _, _ = self._read_file_or_error(session["file"])
        result = []
        for thread in threads:
            view = self._thread_view(content, thread, for_browser=False)
            if status == "pending" and not view["pending"]:
                continue
            if status in ("open", "resolved") and view["status"] != status:
                continue
            last = view["messages"][-1]
            result.append(
                {
                    "file": session["file"],
                    "id": view["id"],
                    "status": view["status"],
                    "pending": view["pending"],
                    "created_by": view["created_by"],
                    "general": view["general"],
                    "position": view["position"],
                    "quote_preview": None if view["general"] else view["quote"][:PREVIEW_CHARS],
                    "message_count": len(view["messages"]),
                    "last_author": last["author"],
                    "last_message_preview": last["body"][:PREVIEW_CHARS],
                }
            )
        return {"session": session["state"], "file": session["file"], "name": session["name"], "threads": result}

    def show_thread(self, thread_id):
        session, threads = self.store.snapshot(include_drafts=False)
        content, _, _ = self._read_file_or_error(session["file"])
        for thread in threads:
            if thread["id"] == thread_id:
                return {
                    "session": session["state"],
                    "file": session["file"],
                    "name": session["name"],
                    "thread": self._thread_view(content, thread, for_browser=False),
                }
        raise ReviewError("not_found", "No such thread: %s" % thread_id, 404)

    def agent_reply(self, thread_id, message):
        validate_message(message)
        self._require_active()
        message_id, resolved = self.store.add_agent_reply(thread_id, message)
        result = {"thread_id": thread_id, "message_id": message_id}
        if resolved:
            result["resolved"] = True
        return result

    def agent_new_thread(self, first_line, last_line, message):
        """Start a thread on an inclusive 1-based line range of the session's file."""
        validate_message(message)
        self._require_active()
        content, _ = read_review_file(self.root, self.file)
        lines = _line_list(content)
        if first_line < 1 or last_line < first_line or last_line > len(lines):
            raise ReviewError(
                "bad_lines", "Lines must satisfy 1 <= L1 <= L2 <= %d (inclusive, 1-based)" % len(lines)
            )
        start = sum(len(line) + 1 for line in lines[: first_line - 1])
        quote = "\n".join(lines[first_line - 1 : last_line])
        if not quote.strip():
            raise ReviewError("blank_selection", "The selected lines are blank")
        anchor = anchors.build_anchor(content, start, start + len(quote))
        thread_id = self.store.create_thread(anchor, first_line, last_line, "agent", message)
        return {"thread_id": thread_id, "start_line": first_line, "end_line": last_line}

    def agent_add_task(self, text):
        task = self.store.add_task(text)
        return {"task_id": task["id"], "task": task}

    def agent_set_task_state(self, task_id, state):
        return {"task": self.store.set_task_state(task_id, state)}

    def agent_edit_task(self, task_id, text):
        return {"task": self.store.edit_task(task_id, text)}

    def list_tasks(self):
        session = self.store.session()
        return {"session": session["state"], "file": session["file"], "tasks": self.store.tasks()}

    def _require_active(self):
        session = self.store.session()
        if session["state"] != "active":
            raise ReviewError("session_stopped", "The review session is stopped", 409)
        return session

    def wait(self, after, timeout):
        """Block until events newer than the cursor exist, or the timeout passes.

        A timeout of None waits without a time limit.

        With after=None the cursor is the latest event at call time. A stopped session always
        yields its latest stop event, replayed when the cursor is already past it.
        """
        if timeout is not None and not 0 <= timeout <= MAX_WAIT_SECONDS:
            raise ReviewError("bad_timeout", "Timeout must be between 0 and %d seconds" % MAX_WAIT_SECONDS)
        if after is not None and after < 0:
            raise ReviewError("bad_cursor", "The --after cursor must not be negative")
        cursor = self.store.latest_event_id() if after is None else after
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            events = self.store.events_after(cursor)
            session_state = self.store.session()["state"]
            if session_state == "stopped" and not any(e["type"] == "stop" for e in events):
                stop = self.store.latest_stop_event()
                if stop is not None:
                    events.append(dict(stop, replayed=True))
            if events:
                new_cursor = max([cursor] + [e["id"] for e in events])
                tagged = [dict(e, file=self.file) for e in events]
                return {"status": "events", "file": self.file, "session": session_state, "events": tagged, "cursor": new_cursor}
            if deadline is None:
                time.sleep(POLL_SECONDS)
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {"status": "timeout", "file": self.file, "session": session_state, "events": [], "cursor": cursor}
            time.sleep(min(POLL_SECONDS, remaining))

    # ---- browser operations ------------------------------------------------------

    def _diff_against_accepted(self, version, content, sha):
        key = (version["id"], sha)
        with self._diff_lock:
            cached = self._diff_cache.get(key)
        if cached is None:
            cached = word_diff(version["content"], content)
            with self._diff_lock:
                if len(self._diff_cache) >= DIFF_CACHE_SIZE:
                    self._diff_cache.pop(next(iter(self._diff_cache)))
                self._diff_cache[key] = cached
        return cached

    def browser_state(self, since):
        """Full state for the browser, or {"unchanged": True} when the token still matches."""
        file = self.store.session()["file"]
        content, sha, error = self._read_file_or_error(file)
        session, threads = self.store.snapshot(include_drafts=True)
        token = "%d:%s" % (session["revision"], sha if error is None else "error-" + error.code)
        if since == token:
            return {"unchanged": True, "token": token}
        version = self.store.latest_version()
        state = {
            "unchanged": False,
            "token": token,
            "session": {"file": session["file"], "state": session["state"], "name": session["name"]},
            "versions": self.store.version_summaries(),
            "base": {"version_id": version["id"], "kind": version["kind"], "created_at": version["created_at"]},
            "threads": [self._thread_view(content, t, for_browser=True) for t in threads],
            "tasks": self.store.tasks(),
            "draft_count": sum(1 for t in threads for m in t["messages"] if m["state"] == "draft"),
            "latest_event_id": self.store.latest_event_id(),
        }
        if error is None:
            state["file"] = {"ok": True, "content": content, "sha": sha}
            state["diff"] = self._diff_against_accepted(version, content, sha)
        else:
            state["file"] = {"ok": False, "error": error.as_dict()}
            state["diff"] = None
        return state

    def human_new_thread(self, start, end, quote, body):
        """Create a draft thread from a browser selection given in UTF-16 offsets."""
        validate_message(body)
        self._require_active()
        content, _ = self.read_file()
        if not quote.strip():
            raise ReviewError("blank_selection", "The selected text is blank")
        if len(quote) > MAX_QUOTE_CHARS:
            raise ReviewError("bad_selection", "The selection is longer than %d characters" % MAX_QUOTE_CHARS)
        first = anchors.utf16_to_index(content, start)
        last = anchors.utf16_to_index(content, end)
        if first is None or last is None or first >= last:
            raise ReviewError("bad_selection", "Selection offsets are invalid for the current file", 409)
        if content[first:last] != quote:
            location = anchors.locate(content, anchors.Anchor(quote, "", "", first))
            if location.state != "current":
                raise ReviewError("stale_selection", "The selected text changed in the file; select it again", 409)
            first, last = location.start, location.end
        anchor = anchors.build_anchor(content, first, last)
        first_line, last_line = anchors.line_span(content, first, last)
        thread_id = self.store.create_thread(anchor, first_line, last_line, "human", body)
        return {"thread_id": thread_id}

    def human_new_general_thread(self, body):
        """Create a draft thread that is not tied to any passage."""
        validate_message(body)
        self._require_active()
        return {"thread_id": self.store.create_general_thread("human", body)}

    def human_reply(self, thread_id, body):
        validate_message(body)
        return {"message_id": self.store.add_message(thread_id, "human", body)}

    def delete_draft(self, message_id):
        self.store.delete_draft(message_id)
        return {}

    def set_thread_status(self, thread_id, status):
        self.store.set_thread_status(thread_id, status)
        return {}

    def send(self):
        return {"event": self.store.send_drafts()}

    def commit(self, expected_sha):
        """Save the current file as the accepted version, if it is still what the human viewed."""
        self._require_active()
        content, sha = self.read_file()
        if sha != expected_sha:
            raise ReviewError("file_changed", "The file changed since it was shown; review the new differences first", 409)
        version = self.store.latest_version()
        diff = self._diff_against_accepted(version, content, sha)
        stats = {"added_words": diff["added_words"], "removed_words": diff["removed_words"]}
        return {"event": self.store.commit_version(content, sha, stats)}

    def set_name(self, name):
        """Set the session's manual name, or clear it with a blank name."""
        self.store.set_name(name)
        return {"name": self.store.session()["name"]}

    def clear_task(self, task_id):
        self.store.clear_task(task_id)
        return {}

    def clear_done_tasks(self):
        return {"cleared": self.store.clear_done_tasks()}

    def request_recycle(self, session_id):
        return {"event": self.store.record_recycle_request(session_id)}

    def stop(self):
        return {"event": self.store.stop_session()}


def _leading_title(content):
    """The text of the level-1 heading on the first non-blank line, or None."""
    first = next((line for line in content.split("\n") if line.strip()), "")
    match = re.match(r"# +(\S.*)$", first)
    return match.group(1).strip() if match else None


def summarise_page(root, file):
    """Return (session name, whether any task needs input) for a reviewed file, without creating anything.

    The name is the manual one, else the file's leading heading, else the file path. A database
    that cannot be read gives the file path and False.
    """
    try:
        name, needs_input = None, False
        if os.path.exists(database_path(root, file)):
            store = ReviewStore(root, file)
            name = store.session()["name"]
            needs_input = any(task["state"] == "needs_input" for task in store.tasks())
    except (ReviewError, sqlite3.Error, OSError):
        return file, False
    if name is None:
        try:
            name = _leading_title(read_review_file(root, file)[0])
        except (ReviewError, OSError):
            pass
    return name or file, needs_input


def list_threads_in_all_files(root, status):
    """List threads awaiting the agent across every reviewed file under root; each thread names its file."""
    threads = []
    sessions = {}
    names = {}
    for file in reviewed_files(root):
        try:
            result = ReviewService(root, file).list_threads(status)
        except (ReviewError, sqlite3.OperationalError):
            continue
        sessions[file] = result["session"]
        names[file] = result["name"]
        threads.extend(result["threads"])
    return {"sessions": sessions, "names": names, "threads": threads}


def _parse_all_files_cursor(text):
    """Decode a cursor from wait_in_all_files into {file: last seen event id}."""
    try:
        cursor = json.loads(text)
    except ValueError:
        cursor = None
    valid = isinstance(cursor, dict) and all(
        isinstance(file, str) and isinstance(seen, int) and not isinstance(seen, bool) and seen >= 0
        for file, seen in cursor.items()
    )
    if not valid:
        raise ReviewError("bad_cursor", "The --after cursor must be the cursor text returned by an earlier wait over all files")
    return cursor


def wait_in_all_files(root, after, timeout):
    """Block until any reviewed file under root has events newer than the cursor, or the timeout passes.

    The cursor is JSON text mapping each file to the id of the last event seen in it; files missing
    from it are read from their first event. With after=None the cursor is the latest event of
    every file at call time. Events are listed oldest first and each names its file. Stop events
    are reported when they happen and are not replayed.
    """
    if timeout is not None and not 0 <= timeout <= MAX_WAIT_SECONDS:
        raise ReviewError("bad_timeout", "Timeout must be between 0 and %d seconds" % MAX_WAIT_SECONDS)
    stores = {}

    def refresh_stores():
        for file in reviewed_files(root):
            if file not in stores:
                stores[file] = ReviewStore(root, file)

    refresh_stores()
    if after is None:
        cursor = {}
        for file, store in stores.items():
            try:
                cursor[file] = store.latest_event_id()
            except (ReviewError, sqlite3.OperationalError):
                continue
    else:
        cursor = _parse_all_files_cursor(after)
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        refresh_stores()
        events = []
        new_cursor = dict(cursor)
        for file, store in stores.items():
            try:
                file_events = store.events_after(cursor.get(file, 0))
            except (ReviewError, sqlite3.OperationalError):
                continue
            for event in file_events:
                events.append(dict(event, file=file))
                new_cursor[file] = max(new_cursor.get(file, 0), event["id"])
        encoded = json.dumps(new_cursor, sort_keys=True, separators=(",", ":"))
        if events:
            events.sort(key=lambda event: (event["created_at"], event["file"], event["id"]))
            return {"status": "events", "events": events, "cursor": encoded}
        if deadline is not None and deadline - time.monotonic() <= 0:
            return {"status": "timeout", "events": [], "cursor": encoded}
        time.sleep(POLL_SECONDS if deadline is None else max(0, min(POLL_SECONDS, deadline - time.monotonic())))
