"""Reads a Claude Code session log (JSONL) into a short conversation and a list of recent steps.

Only the tail of the log is read,
lines that do not parse or have an unknown shape are skipped, and an unreadable log yields empty
lists with an error note instead of an exception.
"""

import json
import os
import re
import threading

TAIL_BYTES = 4 * 1024 * 1024
MAX_CONVERSATION_MESSAGES = 40
MAX_ACTIVITY_STEPS = 15
MAX_MESSAGE_CHARS = 2000
MAX_TOOL_SUMMARY_CHARS = 160
MAX_REASONING_CHARS = 400

# Start of the user entries that Claude Code injects into the log.
INJECTED_USER_PREFIXES = (
    "<command-",
    "<local-command-",
    "<system-reminder",
    "<task-notification",
    "<user-prompt-submit-hook",
    "Base directory for this skill",
    "[Request interrupted",
    "Caveat:",
)

# The input field that best summarises each tool call; other tools use their first text field.
TOOL_MAIN_ARGUMENT = {
    "Bash": "command",
    "Read": "file_path",
    "Edit": "file_path",
    "Write": "file_path",
    "NotebookEdit": "notebook_path",
    "Glob": "pattern",
    "Grep": "pattern",
    "Skill": "skill",
    "Agent": "description",
    "Task": "description",
    "WebFetch": "url",
    "WebSearch": "query",
}


def _truncate(text, limit):
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def tool_summary(name, tool_input):
    """One line naming a tool call and its main argument."""
    if not isinstance(tool_input, dict):
        return name
    key = TOOL_MAIN_ARGUMENT.get(name)
    value = tool_input.get(key) if key else None
    if not isinstance(value, str):
        value = next((item for item in tool_input.values() if isinstance(item, str)), "")
    return _truncate("%s %s" % (name, value), MAX_TOOL_SUMMARY_CHARS) if value else name


def _text_of(content):
    """The text of a message content that is a string or a list of text blocks, else ''."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [block.get("text") for block in content if isinstance(block, dict) and block.get("type") == "text"]
        return "\n".join(part for part in parts if isinstance(part, str))
    return ""


def _blocks_of(entry):
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return content if isinstance(content, list) else []


def parse_session_log_lines(lines):
    """Turn log lines into (conversation oldest first, activity newest first), each capped."""
    conversation = []
    activity = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("isSidechain") is True:
            continue
        time = entry.get("timestamp") if isinstance(entry.get("timestamp"), str) else None
        kind = entry.get("type")
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        if kind == "user" and not entry.get("isMeta"):
            text = _text_of(message.get("content")).strip()
            if text and not text.startswith(INJECTED_USER_PREFIXES):
                conversation.append({"role": "user", "text": _truncate_message(text), "time": time})
        elif kind == "assistant":
            text = _text_of(message.get("content")).strip()
            if text:
                conversation.append({"role": "assistant", "text": _truncate_message(text), "time": time})
            for block in _blocks_of(entry):
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use" and isinstance(block.get("name"), str):
                    activity.append({"kind": "tool", "text": tool_summary(block["name"], block.get("input")), "time": time})
                elif block.get("type") == "thinking" and isinstance(block.get("thinking"), str) and block["thinking"].strip():
                    activity.append({"kind": "reasoning", "text": _truncate(block["thinking"], MAX_REASONING_CHARS), "time": time})
    return conversation[-MAX_CONVERSATION_MESSAGES:], activity[-MAX_ACTIVITY_STEPS:][::-1]


def _truncate_message(text):
    return text if len(text) <= MAX_MESSAGE_CHARS else text[: MAX_MESSAGE_CHARS - 1].rstrip() + "…"


def read_session_log(path):
    """The conversation and recent activity in the log at path, with an error note when it cannot be read."""
    try:
        with open(path, "rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            handle.seek(max(0, size - TAIL_BYTES))
            data = handle.read()
            if size > TAIL_BYTES:
                data = data.partition(b"\n")[2]
    except OSError as error:
        return {"conversation": [], "activity": [], "error": "Cannot read the session log: %s" % error.strerror}
    conversation, activity = parse_session_log_lines(data.decode("utf-8", errors="replace").splitlines())
    return {"conversation": conversation, "activity": activity, "error": None}


class SessionLogReader:
    """Reads one session log and re-parses it only when the file has changed."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._stamp = None
        self._result = None

    def read(self):
        try:
            info = os.stat(self.path)
            stamp = (info.st_mtime_ns, info.st_size)
        except OSError:
            stamp = None
        with self._lock:
            if stamp is None or stamp != self._stamp or self._result is None:
                self._result = read_session_log(self.path)
                self._stamp = stamp
            return self._result
