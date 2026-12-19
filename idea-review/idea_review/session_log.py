"""Reads a Claude Code session log (JSONL) into a short conversation and a list of recent steps.

Only the tail of the log is read,
lines that do not parse or have an unknown shape are skipped, and an unreadable log yields empty
lists with an error note instead of an exception.
"""

import json
import os
import re
import threading
import time

TAIL_BYTES = 4 * 1024 * 1024
MAX_CONVERSATION_MESSAGES = 40
MAX_ACTIVITY_STEPS = 15
MAX_MESSAGE_CHARS = 2000
MAX_TOOL_SUMMARY_CHARS = 160
MAX_REASONING_CHARS = 400
SUBAGENT_TAIL_BYTES = 256 * 1024
SUBAGENT_QUIET_SECONDS = 10 * 60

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


def _read_tail(path, limit):
    """The last limit bytes of the file at path as text, starting at a line boundary when the file was cut."""
    with open(path, "rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        handle.seek(max(0, size - limit))
        data = handle.read()
        if size > limit:
            data = data.partition(b"\n")[2]
    return data.decode("utf-8", errors="replace")


def read_session_log(path):
    """The conversation and recent activity in the log at path, with an error note when it cannot be read."""
    try:
        text = _read_tail(path, TAIL_BYTES)
    except OSError as error:
        return {"conversation": [], "activity": [], "error": "Cannot read the session log: %s" % error.strerror}
    conversation, activity = parse_session_log_lines(text.splitlines())
    return {"conversation": conversation, "activity": activity, "error": None}


COMPLETED_NOTIFICATION = re.compile(r"<task-id>([^<]+)</task-id>(?:(?!</task-notification>).)*?<status>completed</status>")


def read_agent_launches(path):
    """What the session log at path records about its sub-agents.

    Returns (launches by tool use id, tool use id by agent id, tool use ids whose result arrived, ids of agents reported completed).
    """
    launches = {}
    tool_use_by_agent = {}
    answered = set()
    try:
        text = _read_tail(path, TAIL_BYTES)
    except OSError:
        return launches, tool_use_by_agent, answered, set()
    completed = set(COMPLETED_NOTIFICATION.findall(text))
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("isSidechain") is True:
            continue
        for block in _blocks_of(entry):
            if not isinstance(block, dict):
                continue
            if entry.get("type") == "assistant" and block.get("type") == "tool_use" and block.get("name") == "Agent" and isinstance(block.get("input"), dict):
                launches[block.get("id")] = {"time": entry.get("timestamp"), "input": block["input"]}
            elif entry.get("type") == "user" and block.get("type") == "tool_result":
                launched = entry.get("toolUseResult")
                if isinstance(launched, dict) and launched.get("status") == "async_launched":
                    tool_use_by_agent[launched.get("agentId")] = block.get("tool_use_id")
                else:
                    answered.add(block.get("tool_use_id"))
    return launches, tool_use_by_agent, answered, completed


def _latest_step(path):
    """The newest tool call in a sub-agent transcript as {"text", "time"}, or None when its tail holds none."""
    try:
        lines = _read_tail(path, SUBAGENT_TAIL_BYTES).splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") != "assistant":
            continue
        for block in reversed(_blocks_of(entry)):
            if isinstance(block, dict) and block.get("type") == "tool_use" and isinstance(block.get("name"), str):
                return {"text": tool_summary(block["name"], block.get("input")), "time": entry.get("timestamp")}
    return None


def _read_meta(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            meta = json.load(handle)
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


class SessionLogReader:
    """Reads one session log and its sub-agents, re-parsing a file only when it has changed."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._stamp = None
        self._result = None
        self._launch_info = None
        self._latest_steps = {}

    def read(self):
        stamp = _file_stamp(self.path)
        with self._lock:
            if stamp is None or stamp != self._stamp or self._result is None:
                self._result = read_session_log(self.path)
                self._launch_info = read_agent_launches(self.path)
                self._stamp = stamp
            return {**self._result, "subagents": self._read_subagents()}

    def _latest_step_of(self, path, stamp):
        cached = self._latest_steps.get(path)
        if cached is None or cached[0] != stamp:
            cached = (stamp, _latest_step(path))
            self._latest_steps[path] = cached
        return cached[1]

    def _read_subagents(self):
        """One entry per agent-*.jsonl transcript beside the log, newest launch first."""
        folder = os.path.join(os.path.dirname(self.path), os.path.splitext(os.path.basename(self.path))[0], "subagents")
        try:
            names = [name for name in os.listdir(folder) if name.startswith("agent-") and name.endswith(".jsonl")]
        except OSError:
            return []
        launches, tool_use_by_agent, answered, completed = self._launch_info
        subagents = []
        for name in names:
            transcript_path = os.path.join(folder, name)
            stamp = _file_stamp(transcript_path)
            if stamp is None:
                continue
            agent_id = name[len("agent-"):-len(".jsonl")]
            meta = _read_meta(os.path.join(folder, "agent-%s.meta.json" % agent_id))
            tool_use_id = meta.get("toolUseId") or tool_use_by_agent.get(agent_id)
            launch = launches.get(tool_use_id) or {"time": None, "input": {}}
            finished = agent_id in completed or tool_use_id in answered or meta.get("finished") is True
            idle_seconds = time.time() - stamp[0] / 1e9
            step = self._latest_step_of(transcript_path, stamp)
            subagents.append({
                "agentId": agent_id,
                "description": meta.get("description") or launch["input"].get("description") or "Sub-agent",
                "type": meta.get("agentType") or launch["input"].get("subagent_type"),
                "model": meta.get("model") or launch["input"].get("model"),
                "state": "done" if finished else "quiet" if idle_seconds > SUBAGENT_QUIET_SECONDS else "running",
                "started": launch["time"],
                "latestStep": step["text"] if step else None,
            })
        return sorted(subagents, key=lambda item: item["started"] or "", reverse=True)


def _file_stamp(path):
    """(modification time in nanoseconds, size) of the file at path, or None when it cannot be read."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_mtime_ns, info.st_size)
