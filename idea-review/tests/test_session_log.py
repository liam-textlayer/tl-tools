"""Tests for reading a Claude Code session log and serving it beside the review page."""

import http.client
import json
import os
import tempfile
import threading
import unittest

from idea_review.server import ReviewServer
from idea_review.session_log import read_session_log, tool_summary
from .support import ReviewTestCase


def _entry(kind, content, time, **extra):
    return {"type": kind, "timestamp": time, "message": {"role": kind, "content": content}, **extra}


SYNTHETIC_LOG_LINES = [
    json.dumps(_entry("user", "Please tidy the widgets", "2030-01-01T10:00:00.000Z")),
    json.dumps(_entry("assistant", [{"type": "thinking", "thinking": "The widgets\nlive in widgets.py", "signature": "x"}], "2030-01-01T10:00:01.000Z")),
    json.dumps(_entry("assistant", [{"type": "text", "text": "I will look at the widgets."}], "2030-01-01T10:00:02.000Z")),
    json.dumps(_entry("assistant", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls   -la\nwidgets"}}], "2030-01-01T10:00:03.000Z")),
    json.dumps(_entry("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "total 0"}], "2030-01-01T10:00:04.000Z")),
    "this line is not json",
    json.dumps(_entry("user", "Base directory for this skill: /somewhere", "2030-01-01T10:00:05.000Z", isMeta=True)),
    json.dumps({"type": "system", "timestamp": "2030-01-01T10:00:06.000Z", "content": "hook ran"}),
    json.dumps(_entry("assistant", [{"type": "tool_use", "id": "t2", "name": "Edit", "input": {"file_path": "/src/widgets.py", "old_string": "a", "new_string": "b"}}], "2030-01-01T10:00:07.000Z")),
    json.dumps(_entry("assistant", [{"type": "tool_use", "id": "t3", "name": "Skill", "input": {"skill": "status-page"}}], "2030-01-01T10:00:08.000Z")),
    json.dumps(_entry("assistant", [{"type": "thinking", "thinking": "", "signature": "x"}], "2030-01-01T10:00:09.000Z")),
    json.dumps(_entry("assistant", [{"type": "text", "text": "Done tidying."}], "2030-01-01T10:00:10.000Z")),
    json.dumps(_entry("user", [{"type": "text", "text": "<system-reminder>injected</system-reminder>"}], "2030-01-01T10:00:11.000Z")),
    json.dumps(_entry("assistant", [{"type": "text", "text": "side thread"}], "2030-01-01T10:00:12.000Z", isSidechain=True)),
    json.dumps(["not", "an", "entry"]),
]


class SessionLogTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, "session.jsonl")
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(SYNTHETIC_LOG_LINES) + "\n")

    def test_conversation_and_activity_from_a_synthetic_log(self):
        result = read_session_log(self.path)
        self.assertIsNone(result["error"])
        self.assertEqual(result["conversation"], [
            {"role": "user", "text": "Please tidy the widgets", "time": "2030-01-01T10:00:00.000Z"},
            {"role": "assistant", "text": "I will look at the widgets.", "time": "2030-01-01T10:00:02.000Z"},
            {"role": "assistant", "text": "Done tidying.", "time": "2030-01-01T10:00:10.000Z"},
        ])
        self.assertEqual(result["activity"], [
            {"kind": "tool", "text": "Skill status-page", "time": "2030-01-01T10:00:08.000Z"},
            {"kind": "tool", "text": "Edit /src/widgets.py", "time": "2030-01-01T10:00:07.000Z"},
            {"kind": "tool", "text": "Bash ls -la widgets", "time": "2030-01-01T10:00:03.000Z"},
            {"kind": "reasoning", "text": "The widgets live in widgets.py", "time": "2030-01-01T10:00:01.000Z"},
        ])

    def test_missing_file_gives_empty_lists_and_an_error_note(self):
        result = read_session_log(os.path.join(self.directory.name, "absent.jsonl"))
        self.assertEqual(result["conversation"], [])
        self.assertEqual(result["activity"], [])
        self.assertIn("Cannot read the session log", result["error"])

    def test_activity_keeps_only_the_newest_steps_and_truncates(self):
        lines = [json.dumps(_entry("assistant", [{"type": "tool_use", "name": "Bash", "input": {"command": "echo %d " % number + "x" * 500}}], "2030-01-01T10:%02d:00.000Z" % number)) for number in range(20)]
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines))
        activity = read_session_log(self.path)["activity"]
        self.assertEqual(len(activity), 15)
        self.assertTrue(activity[0]["text"].startswith("Bash echo 19"))
        self.assertTrue(activity[-1]["text"].startswith("Bash echo 5 "))
        self.assertEqual(len(activity[0]["text"]), 160)

    def test_tool_summary_falls_back_to_the_first_text_field(self):
        self.assertEqual(tool_summary("Custom", {"count": 3, "note": "hello"}), "Custom hello")
        self.assertEqual(tool_summary("Custom", {}), "Custom")


class SessionRouteTests(ReviewTestCase):
    def fetch_session(self, server):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        connection.request("GET", "/_idea-review/api/session", headers={"Host": "127.0.0.1:%d" % server.server_address[1]})
        response = connection.getresponse()
        payload = json.loads(response.read())
        connection.close()
        return response.status, payload

    def test_route_returns_the_session_when_a_transcript_is_given(self):
        log_path = os.path.join(self.root, "session.jsonl")
        with open(log_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(SYNTHETIC_LOG_LINES))
        server = ReviewServer(0, self.service, log_path)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        status, payload = self.fetch_session(server)
        self.assertEqual(status, 200)
        self.assertTrue(payload["enabled"])
        self.assertEqual(len(payload["conversation"]), 3)
        self.assertEqual(len(payload["activity"]), 4)
        self.assertEqual(payload["sessionId"], "session")

    def test_session_id_is_the_transcript_file_name_without_extension(self):
        server = ReviewServer(0, self.service, "/x/abc-123.jsonl")
        self.addCleanup(server.server_close)
        self.assertEqual(server.session_payload()["sessionId"], "abc-123")

    def test_no_session_id_without_a_transcript(self):
        server = self.start_server()
        self.assertNotIn("sessionId", server.session_payload())

    def test_route_reports_disabled_without_a_transcript(self):
        server = self.start_server()
        status, payload = self.fetch_session(server)
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"ok": True, "enabled": False, "claudeState": None, "recycle": None, "claudec": False})

    def write_claude_state(self, text):
        with open(os.path.join(self.root, "claude-state.json"), "w", encoding="utf-8") as handle:
            handle.write(text)

    def test_route_returns_the_claude_state_without_a_transcript(self):
        self.write_claude_state('{"state": "working", "at": 1700000000}')
        status, payload = self.fetch_session(self.start_server())
        self.assertEqual(status, 200)
        self.assertEqual(payload["claudeState"], {"state": "working", "at": 1700000000})

    def test_route_returns_the_claude_state_with_a_transcript(self):
        self.write_claude_state('{"state": "idle", "at": 1700000001}')
        log_path = os.path.join(self.root, "session.jsonl")
        with open(log_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(SYNTHETIC_LOG_LINES))
        server = ReviewServer(0, self.service, log_path)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        status, payload = self.fetch_session(server)
        self.assertEqual(status, 200)
        self.assertTrue(payload["enabled"])
        self.assertEqual(payload["claudeState"], {"state": "idle", "at": 1700000001})

    def test_route_returns_null_claude_state_when_unreadable(self):
        for text in ("not json", '{"state": "bogus", "at": 1}', '{"state": "idle"}', "[]"):
            self.write_claude_state(text)
            _, payload = self.fetch_session(self.start_server())
            self.assertIsNone(payload["claudeState"], text)
