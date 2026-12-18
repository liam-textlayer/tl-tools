"""Tests for claudec, run as a script with fake `claudes` and `claudes-from` programs on PATH.
Each fake records its arguments in a log file and then sleeps, exits or fails as its mode says."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CLAUDEC = os.path.join(REPO, "bin", "claudec")
SESSION_ID = "11111111-2222-3333-4444-555555555555"
WAIT_SECONDS = 20

FAKE_PROGRAM = """#!{python}
import json, os, sys, time
with open(os.path.join(os.environ["FAKE_DIR"], "{name}.log"), "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
mode = os.environ.get("{mode_variable}", "sleep")
if mode == "sleep":
    time.sleep(8)
sys.exit(int(mode))
"""


class ClaudecTests(unittest.TestCase):
    def setUp(self):
        self.directory = os.path.realpath(tempfile.mkdtemp(prefix="claudec-test-"))
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.bin = os.path.join(self.directory, "fakes")
        self.work = os.path.join(self.directory, "work")
        os.makedirs(self.bin)
        os.makedirs(self.work)
        self.write_fake("claudes", "FAKE_CLAUDES_MODE")
        self.write_fake("claudes-from", "FAKE_FROM_MODE")
        self.status = os.path.join(self.work, ".status-page")

    def write_fake(self, name, mode_variable):
        path = os.path.join(self.bin, name)
        with open(path, "w") as handle:
            handle.write(FAKE_PROGRAM.format(python=sys.executable, name=name, mode_variable=mode_variable))
        os.chmod(path, 0o755)

    def start(self, *arguments, **environment):
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"], FAKE_DIR=self.directory, **environment)
        process = subprocess.Popen(
            [sys.executable, CLAUDEC, *arguments], cwd=self.work, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(process.stderr.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def calls(self, name):
        try:
            with open(os.path.join(self.directory, name + ".log")) as handle:
                return [json.loads(line) for line in handle]
        except FileNotFoundError:
            return []

    def wait_until(self, condition):
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.05)
        self.fail("condition not reached in time")

    def write_recycle(self, state):
        os.makedirs(self.status, exist_ok=True)
        temporary = os.path.join(self.status, "recycle.json.tmp")
        with open(temporary, "w") as handle:
            json.dump({"state": state, "session_id": SESSION_ID, "at": 1}, handle)
        os.replace(temporary, os.path.join(self.status, "recycle.json"))

    def test_ready_recycle_ends_the_session_and_continues_it(self):
        process = self.start("--resume-flag", FAKE_FROM_MODE="0")
        self.wait_until(lambda: self.calls("claudes") and os.path.exists(os.path.join(self.status, "claudec.json")))
        with open(os.path.join(self.status, "claudec.json")) as handle:
            self.assertEqual(json.load(handle), {"pid": process.pid})
        self.write_recycle("requested")
        time.sleep(1.2)
        self.assertIsNone(process.poll())
        self.assertEqual(self.calls("claudes-from"), [])
        self.write_recycle("ready")
        process.wait(WAIT_SECONDS)
        self.assertEqual(process.returncode, 0)
        self.assertEqual(self.calls("claudes"), [["--resume-flag"]])
        [(session_id, then, instruction)] = self.calls("claudes-from")
        self.assertEqual((session_id, then), (SESSION_ID, "--then"))
        self.assertIn("status-page", instruction)
        self.assertFalse(os.path.exists(os.path.join(self.status, "recycle.json")))
        self.assertFalse(os.path.exists(os.path.join(self.status, "claudec.json")))

    def test_a_recycle_left_over_from_an_earlier_run_is_ignored(self):
        self.write_recycle("ready")
        process = self.start()
        self.wait_until(lambda: self.calls("claudes"))
        time.sleep(1.2)
        self.assertIsNone(process.poll())
        self.assertEqual(self.calls("claudes-from"), [])

    def test_a_normal_exit_passes_the_exit_code_on_and_leaves_no_pid_file(self):
        process = self.start("--flag", "value", FAKE_CLAUDES_MODE="7")
        process.wait(WAIT_SECONDS)
        self.assertEqual(process.returncode, 7)
        self.assertEqual(self.calls("claudes"), [["--flag", "value"]])
        self.assertFalse(os.path.exists(os.path.join(self.status, "claudec.json")))

    def test_a_failing_continuation_prints_the_command_and_exits_non_zero(self):
        process = self.start(FAKE_FROM_MODE="3")
        self.wait_until(lambda: self.calls("claudes"))
        self.write_recycle("ready")
        _, stderr = process.communicate(timeout=WAIT_SECONDS)
        self.assertEqual(process.returncode, 3)
        self.assertIn("claudes-from " + SESSION_ID, stderr)
        self.assertFalse(os.path.exists(os.path.join(self.status, "claudec.json")))


if __name__ == "__main__":
    unittest.main()
