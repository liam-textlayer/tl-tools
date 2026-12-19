"""Shared fixtures: a temporary review root with one Markdown file and an open session."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

from idea_review.files import read_review_file
from idea_review.server import ReviewServer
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

    def start_server(self, transcript_path=None):
        server = ReviewServer(0, self.service, transcript_path)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def shut_down():
            server.shutdown()
            server.server_close()

        self.addCleanup(shut_down)
        return server
