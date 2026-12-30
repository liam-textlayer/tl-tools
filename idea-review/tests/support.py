"""Shared fixtures: a temporary review root with one Markdown file and an open session."""

import http.client
import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from idea_review.files import read_review_file
from idea_review.server import ReviewServer
from idea_review.shared_server import register_page
from idea_review.service import ReviewService
from idea_review.store import ReviewStore

LAUNCHER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "idea-review")
INITIAL_TEXT = "# Title\n\nFirst paragraph here.\n\nSecond paragraph here.\n"


class ReviewTestCase(unittest.TestCase):
    file_name = "doc.md"

    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="review-test-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.write_file(INITIAL_TEXT)
        self.open_session()

    def open_session(self, resume=False):
        content, sha = read_review_file(self.root, self.file_name)
        ReviewStore(self.root, self.file_name).open_session(content, sha, resume)
        self.service = ReviewService(self.root, self.file_name)

    def write_file(self, text):
        with open(os.path.join(self.root, self.file_name), "w", encoding="utf-8", newline="") as handle:
            handle.write(text)

    def read_file_text(self):
        with open(os.path.join(self.root, self.file_name), "rb") as handle:
            return handle.read()

    def cli(self, *arguments, timeout=30):
        """Run the command line tool; returns (exit code, parsed stdout or stderr JSON)."""
        file_option = ["--file", self.file_name] if arguments[0] in ("list", "show", "reply", "wait") else []
        completed = subprocess.run(
            [sys.executable, "-I", LAUNCHER, *arguments, *file_option, "--root", self.root],
            capture_output=True, text=True, timeout=timeout,
        )
        stream = completed.stdout if completed.returncode in (0, 3) else completed.stderr
        return completed.returncode, json.loads(stream.strip().splitlines()[-1])

    def cli_all_files(self, *arguments):
        """Like cli_for, but without --file, so list and wait cover every file under the root."""
        completed = subprocess.run(
            [sys.executable, "-I", LAUNCHER, *arguments, "--root", self.root],
            capture_output=True, text=True, timeout=30,
        )
        stream = completed.stdout if completed.returncode in (0, 3) else completed.stderr
        return completed.returncode, json.loads(stream.strip().splitlines()[-1])

    def cli_for(self, file_name, *arguments):
        """Like cli, but for an explicit --file."""
        assert arguments[0] in ("list", "show", "reply", "wait")
        completed = subprocess.run(
            [sys.executable, "-I", LAUNCHER, *arguments, "--file", file_name, "--root", self.root],
            capture_output=True, text=True, timeout=30,
        )
        stream = completed.stdout if completed.returncode in (0, 3) else completed.stderr
        return completed.returncode, json.loads(stream.strip().splitlines()[-1])

    def join(self, server, file=None, transcript_path=None):
        """Register a file of the root with an in-process server, live until the test ends; returns the page id."""
        page_id, lock = register_page(server.home, self.root, file or self.file_name, transcript_path)
        self.addCleanup(lock.close)
        return page_id

    def start_server(self, transcript_path=None):
        """An in-process server with its own state folder and the test file registered; server.page_id names its page."""
        home = os.path.realpath(tempfile.mkdtemp(prefix="review-state-"))
        self.addCleanup(shutil.rmtree, home, True)
        os.mkdir(os.path.join(home, "registrations"))
        server = ReviewServer(0, home)
        server.page_id = self.join(server, transcript_path=transcript_path)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def shut_down():
            server.shutdown()
            server.server_close()

        self.addCleanup(shut_down)
        return server


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class ServeTestCase(ReviewTestCase):
    """Real serve processes and the shared server they start, on a temporary state folder and a free port."""

    def setUp(self):
        super().setUp()
        self.scratch = self.make_folder()
        self.home = os.path.join(self.scratch, "state")
        self.port = free_port()
        self.env = dict(os.environ, IDEA_REVIEW_HOME=self.home, IDEA_REVIEW_PORT=str(self.port))
        # Cleanups run last first, so every serve process started later is gone before its server is killed.
        self.addCleanup(self.kill_server)

    def make_folder(self):
        folder = os.path.realpath(tempfile.mkdtemp(prefix="review-serve-"))
        self.addCleanup(shutil.rmtree, folder, True)
        return folder

    def start_serve(self, root, file, *extra, launcher=LAUNCHER):
        process = subprocess.Popen(
            [sys.executable, "-I", launcher, "serve", file, "--root", root, *extra],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env,
        )
        self.addCleanup(process.stderr.close)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait, 10)
        self.addCleanup(process.kill)
        return process

    def serving_line(self, process):
        ready, _, _ = select.select([process.stdout], [], [], 30)
        self.assertTrue(ready, "serve printed nothing")
        line = process.stdout.readline()
        self.assertTrue(line, "serve ended without a serving line")
        return json.loads(line)

    def serve(self, root, file, *extra, launcher=LAUNCHER):
        process = self.start_serve(root, file, *extra, launcher=launcher)
        return process, self.serving_line(process)

    def fetch(self, path, body=None):
        """Request a path of the shared server, posting body when given; returns (status, headers, bytes)."""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            if body is None:
                connection.request("GET", path)
            else:
                headers = {"Origin": "http://127.0.0.1:%d" % self.port, "Content-Type": "application/json"}
                connection.request("POST", path, body=json.dumps(body), headers=headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def health(self):
        """The shared server's health report, or None when it does not answer."""
        try:
            return json.loads(self.fetch("/_idea-review/api/health")[2])
        except (OSError, ValueError, http.client.HTTPException):
            return None

    def pages(self):
        return json.loads(self.fetch("/_idea-review/api/pages")[2])["pages"]

    def wait_for(self, condition, seconds=15):
        deadline = time.monotonic() + seconds
        while True:
            result = condition()
            if result:
                return result
            self.assertLess(time.monotonic(), deadline, "condition not reached")
            time.sleep(0.05)

    def kill_server(self):
        report = self.health()
        if report is not None and report.get("home") == self.home:
            os.kill(report["pid"], signal.SIGKILL)
            self.wait_for(lambda: self.health() is None)
