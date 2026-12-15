"""Runs the browser-side pure helpers under Node when it is installed."""

import os
import shutil
import subprocess
import unittest

JS_DIRECTORY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "js")
WEB_DIRECTORY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "idea_review", "web")


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class JavascriptTests(unittest.TestCase):
    # The vendored Markdown bundle is minified third-party code and is not syntax-checked here.
    def test_syntax_of_every_script(self):
        for name in ("app.js", "markdown.js", "segments.js"):
            completed = subprocess.run(["node", "--check", os.path.join(WEB_DIRECTORY, name)], capture_output=True, text=True)
            self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_helper_unit_tests(self):
        completed = subprocess.run(
            ["node", "--test", os.path.join(JS_DIRECTORY, "segments.test.js"), os.path.join(JS_DIRECTORY, "markdown.test.js")], capture_output=True, text=True, timeout=50
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
