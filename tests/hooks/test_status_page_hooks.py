"""Tests for the status-page hooks: the Stop hook run as a script against a temporary HOME and a real
idea-review store in a temporary status directory, and the marker and prompt hooks that feed it."""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOOKS = os.path.join(REPO, "hooks")
IDEA_REVIEW_DIR = os.path.join(REPO, "idea-review")
LAUNCHER = os.path.join(IDEA_REVIEW_DIR, "idea-review")
SESSION = "session-1"
PROMPT_TIME = 1_000_000_000

sys.path.insert(0, IDEA_REVIEW_DIR)
from idea_review.files import read_review_file  # noqa: E402
from idea_review.service import ReviewService  # noqa: E402
from idea_review.store import ReviewStore  # noqa: E402


class StatusPageHookTestCase(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="status-hooks-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.cwd = os.path.join(self.home, "project")
        self.status_dir = os.path.join(self.cwd, ".status-page")
        os.makedirs(self.status_dir)
        self.status_file = os.path.join(self.status_dir, "STATUS.md")
        with open(self.status_file, "w", encoding="utf-8") as handle:
            handle.write("## Working on\n\nhello\n")
        self.marker_dir = os.path.join(self.home, ".claude", "hooks", ".status-page-sessions")
        self.marker = os.path.join(self.marker_dir, SESSION)

    def write_marker(self, last_prompt=PROMPT_TIME):
        os.makedirs(self.marker_dir, exist_ok=True)
        with open(self.marker, "w", encoding="utf-8") as handle:
            json.dump({
                "session_id": SESSION, "transcript_path": "/x", "cwd": self.cwd,
                "status_file": self.status_file, "last_prompt_epoch": last_prompt,
            }, handle)

    def open_review_session(self):
        content, sha = read_review_file(self.status_dir, "STATUS.md")
        ReviewStore(self.status_dir, "STATUS.md").open_session(content, sha, False)
        return ReviewService(self.status_dir, "STATUS.md")

    def set_status_mtime(self, epoch):
        os.utime(self.status_file, (epoch, epoch))

    def run_hook(self, script, payload, **extra_env):
        env = {**os.environ, "HOME": self.home, **extra_env}
        return subprocess.run(
            [os.path.join(HOOKS, script)], input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=30,
        )

    def run_stop(self, stop_hook_active=False, **extra_env):
        extra_env.setdefault("IDEA_REVIEW_BIN", LAUNCHER)
        return self.run_hook(
            "require-status-page-update.sh",
            {"session_id": SESSION, "hook_event_name": "Stop", "stop_hook_active": stop_hook_active},
            **extra_env,
        )

    def assertAllows(self, completed):
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "")

    def assertBlocks(self, completed, reason_part):
        self.assertEqual(completed.returncode, 0, completed.stderr)
        output = json.loads(completed.stdout)
        self.assertEqual(output["decision"], "block")
        self.assertIn(reason_part, output["reason"])


class StopHookTests(StatusPageHookTestCase):
    def test_no_marker_allows_silently(self):
        self.open_review_session()
        completed = self.run_stop()
        self.assertAllows(completed)
        self.assertEqual(completed.stderr, "")

    def test_untouched_status_file_blocks_with_rewrite_reason(self):
        self.open_review_session()
        self.write_marker()
        self.set_status_mtime(PROMPT_TIME - 10)
        self.assertBlocks(self.run_stop(), "Rewrite the status page")

    def test_touched_status_file_allows(self):
        self.open_review_session()
        self.write_marker()
        self.set_status_mtime(PROMPT_TIME + 10)
        self.assertAllows(self.run_stop())

    def test_stop_hook_active_allows(self):
        self.open_review_session()
        self.write_marker()
        self.set_status_mtime(PROMPT_TIME - 10)
        self.assertAllows(self.run_stop(stop_hook_active=True))

    def test_send_event_after_last_prompt_restarts_the_turn(self):
        service = self.open_review_session()
        self.write_marker(last_prompt=PROMPT_TIME)
        service.human_new_thread(3, 8, "hello", "change this")
        service.send()
        answered = service.list_threads("pending")["threads"][0]["id"]
        service.agent_reply(answered, "done")
        self.set_status_mtime(PROMPT_TIME + 10)
        self.assertBlocks(self.run_stop(), "Rewrite the status page")

    def test_pending_thread_blocks_with_comments_reason(self):
        service = self.open_review_session()
        self.write_marker()
        service.human_new_thread(3, 8, "hello", "change this")
        service.send()
        self.set_status_mtime(4_000_000_000)
        self.assertBlocks(self.run_stop(), "pending comment")

    def test_idea_review_failing_allows(self):
        self.open_review_session()
        self.write_marker()
        self.set_status_mtime(PROMPT_TIME - 10)
        failing = os.path.join(self.home, "failing-idea-review")
        with open(failing, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\necho boom >&2\nexit 1\n")
        os.chmod(failing, os.stat(failing).st_mode | stat.S_IXUSR)
        self.assertAllows(self.run_stop(IDEA_REVIEW_BIN=failing))

    def test_review_session_missing_allows(self):
        self.write_marker()
        self.set_status_mtime(PROMPT_TIME - 10)
        self.assertAllows(self.run_stop())


class ClaudeStateTests(StatusPageHookTestCase):
    def read_state(self):
        path = os.path.join(self.status_dir, "claude-state.json")
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)

    def write_state(self, state):
        with open(os.path.join(self.status_dir, "claude-state.json"), "w", encoding="utf-8") as handle:
            json.dump({"state": state, "at": 1}, handle)

    def run_post_tool_use(self):
        return self.run_hook("mark-status-page-working.sh", {
            "session_id": SESSION, "cwd": self.cwd, "hook_event_name": "PostToolUse", "tool_name": "Bash",
        })

    def run_prompt(self, prompt="hi"):
        return self.run_hook("record-status-page-prompt.sh", {"session_id": SESSION, "cwd": self.cwd, "prompt": prompt})

    def test_prompt_writes_working(self):
        self.write_marker()
        self.write_state("idle")
        self.assertEqual(self.run_prompt().returncode, 0)
        state = self.read_state()
        self.assertEqual(state["state"], "working")
        self.assertGreater(state["at"], PROMPT_TIME)

    def test_status_page_prompt_that_creates_the_marker_writes_working(self):
        self.run_prompt("/status-page")
        self.assertEqual(self.read_state()["state"], "working")

    def test_post_tool_use_writes_working(self):
        self.write_marker()
        self.write_state("idle")
        completed = self.run_post_tool_use()
        self.assertAllows(completed)
        self.assertEqual(self.read_state()["state"], "working")

    def test_allowed_stop_writes_idle(self):
        self.open_review_session()
        self.write_marker()
        self.write_state("working")
        self.set_status_mtime(PROMPT_TIME + 10)
        self.assertAllows(self.run_stop())
        self.assertEqual(self.read_state()["state"], "idle")

    def test_stop_hook_active_writes_idle(self):
        self.write_marker()
        self.write_state("working")
        self.assertAllows(self.run_stop(stop_hook_active=True))
        self.assertEqual(self.read_state()["state"], "idle")

    def test_failing_idea_review_stop_writes_idle(self):
        self.write_marker()
        self.write_state("working")
        failing = os.path.join(self.home, "failing-idea-review")
        with open(failing, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\nexit 1\n")
        os.chmod(failing, os.stat(failing).st_mode | stat.S_IXUSR)
        self.assertAllows(self.run_stop(IDEA_REVIEW_BIN=failing))
        self.assertEqual(self.read_state()["state"], "idle")

    def test_blocked_stop_leaves_the_state_unchanged(self):
        self.open_review_session()
        self.write_marker()
        self.write_state("working")
        self.set_status_mtime(PROMPT_TIME - 10)
        self.assertBlocks(self.run_stop(), "Rewrite the status page")
        self.assertEqual(self.read_state(), {"state": "working", "at": 1})

    def test_no_marker_creates_no_state_file(self):
        self.open_review_session()
        self.run_prompt()
        self.run_post_tool_use()
        self.run_stop()
        self.assertIsNone(self.read_state())
        self.assertNotIn("claude-state.json", os.listdir(self.status_dir))

    def test_write_is_atomic_and_leaves_no_temporary_file(self):
        self.write_marker()
        self.run_post_tool_use()
        self.assertEqual(sorted(os.listdir(self.status_dir)), ["STATUS.md", "claude-state.json"])


class MarkerHookTests(StatusPageHookTestCase):
    def test_status_page_skill_writes_marker(self):
        completed = self.run_hook("mark-status-page-active.sh", {
            "session_id": SESSION, "transcript_path": "/t.jsonl", "cwd": self.cwd,
            "tool_name": "Skill", "tool_input": {"skill": "status-page"},
        })
        self.assertEqual(completed.returncode, 0, completed.stderr)
        with open(self.marker, encoding="utf-8") as handle:
            marker = json.load(handle)
        self.assertEqual(marker["session_id"], SESSION)
        self.assertEqual(marker["transcript_path"], "/t.jsonl")
        self.assertEqual(marker["cwd"], self.cwd)
        self.assertEqual(marker["status_file"], self.status_file)
        self.assertGreater(marker["last_prompt_epoch"], 0)

    def test_other_skill_writes_no_marker(self):
        self.run_hook("mark-status-page-active.sh", {
            "session_id": SESSION, "cwd": self.cwd, "tool_input": {"skill": "review-file"},
        })
        self.assertFalse(os.path.exists(self.marker))

    def test_status_page_prompt_creates_marker(self):
        completed = self.run_hook("record-status-page-prompt.sh", {
            "session_id": SESSION, "transcript_path": "/t.jsonl", "cwd": self.cwd,
            "hook_event_name": "UserPromptSubmit", "prompt": "/status-page",
        })
        self.assertEqual(completed.returncode, 0, completed.stderr)
        with open(self.marker, encoding="utf-8") as handle:
            marker = json.load(handle)
        self.assertEqual(marker["session_id"], SESSION)
        self.assertEqual(marker["transcript_path"], "/t.jsonl")
        self.assertEqual(marker["cwd"], self.cwd)
        self.assertEqual(marker["status_file"], self.status_file)
        self.assertGreater(marker["last_prompt_epoch"], 0)

    def test_status_page_prompt_with_arguments_creates_marker(self):
        self.run_hook("record-status-page-prompt.sh", {
            "session_id": SESSION, "cwd": self.cwd, "prompt": "/status-page now",
        })
        self.assertTrue(os.path.exists(self.marker))

    def test_similar_prompt_in_unmarked_session_creates_no_marker(self):
        for prompt in ("hi", "/status-pages", "please run /status-page"):
            self.run_hook("record-status-page-prompt.sh", {"session_id": SESSION, "cwd": self.cwd, "prompt": prompt})
            self.assertFalse(os.path.exists(self.marker), prompt)

    def test_later_prompt_in_marked_session_updates_last_prompt(self):
        self.write_marker()
        self.run_hook("record-status-page-prompt.sh", {"session_id": SESSION, "cwd": self.cwd, "prompt": "hi"})
        with open(self.marker, encoding="utf-8") as handle:
            marker = json.load(handle)
        self.assertGreater(marker["last_prompt_epoch"], PROMPT_TIME)
        self.assertEqual(marker["status_file"], self.status_file)


if __name__ == "__main__":
    unittest.main()
