"""Tests for diff_to_md.py against a throwaway git repository."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parent.parent / "diff_to_md.py"

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}

NUMBERED_LINES = "".join(f"line {number}\n" for number in range(1, 21))
RENAMED_BODY = "".join(f"row {number}\n" for number in range(1, 11))
BINARY_BEFORE = b"\x00\x01\x02binary-before"
BINARY_AFTER = b"\x00\x01\x02binary-after!"
BACKTICK_TEXT = "before\n```\nfence of three\n````\nfence of four\nafter\n"


class GitRepoTestCase(unittest.TestCase):
    def setUp(self):
        self._temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp_dir.cleanup)
        self.repo = Path(self._temp_dir.name) / "sample-repo"
        self.repo.mkdir()
        self.out_dir = Path(self._temp_dir.name) / "out"
        self.out_dir.mkdir()
        self.output = self.out_dir / "diff.md"
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=GIT_ENV, check=True,
            capture_output=True, text=True,
        ).stdout.strip()

    def write(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content)

    def commit_all(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def run_script(self, base="main", head="feature", *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), base, head, *args, "-o", str(self.output)],
            cwd=self.repo, env=GIT_ENV, capture_output=True, text=True,
        )


class FeatureBranchTest(GitRepoTestCase):
    def setUp(self):
        super().setUp()
        self.write("modified.txt", NUMBERED_LINES)
        self.write("deleted.txt", "gone 1\ngone 2\n")
        self.write("old_name.txt", RENAMED_BODY)
        self.write("data.bin", BINARY_BEFORE)
        self.commit_all("base")
        self.git("checkout", "-q", "-b", "feature")

        self.write("added.txt", "new 1\nnew 2\n")
        modified = NUMBERED_LINES.replace("line 2\n", "line two\n").replace(
            "line 19\n", "line nineteen\n"
        )
        self.write("modified.txt", modified)
        self.git("rm", "-q", "deleted.txt")
        self.git("mv", "old_name.txt", "new_name.txt")
        self.write("new_name.txt", RENAMED_BODY.replace("row 5\n", "row five\n"))
        self.write("data.bin", BINARY_AFTER)
        self.write("ticks.txt", BACKTICK_TEXT)
        self.commit_all("feature work")

    def test_full_markdown_output(self):
        result = self.run_script()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(self.output))
        expected = """\
# sample-repo: main...feature

## added.txt

Status: added, +2 -0

```diff
@@ -0,0 +1,2 @@
+new 1
+new 2
```

## data.bin

Binary file changed

## deleted.txt

Status: deleted, +0 -2

```diff
@@ -1,2 +0,0 @@
-gone 1
-gone 2
```

## modified.txt

Status: modified, +2 -2

```diff
@@ -1,5 +1,5 @@
 line 1
-line 2
+line two
 line 3
 line 4
 line 5
```

```diff
@@ -16,5 +16,5 @@ line 15
 line 16
 line 17
 line 18
-line 19
+line nineteen
 line 20
```

## old_name.txt → new_name.txt

Status: renamed, +1 -1

```diff
@@ -2,7 +2,7 @@ row 1
 row 2
 row 3
 row 4
-row 5
+row five
 row 6
 row 7
 row 8
```

## ticks.txt

Status: added, +6 -0

`````diff
@@ -0,0 +1,6 @@
+before
+```
+fence of three
+````
+fence of four
+after
`````
"""
        self.assertEqual(self.output.read_text(), expected)

    def test_title_and_url_appear_in_the_header(self):
        result = self.run_script("main", "feature", "--title", "Add things", "--url", "https://example.com/pr/7")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.output.read_text().startswith(
            "# sample-repo: main...feature\n\n**Add things**\n\nhttps://example.com/pr/7\n\n## added.txt"
        ))

    def test_working_tree_changes_are_ignored(self):
        self.write("modified.txt", NUMBERED_LINES + "unstaged\n")

        self.assertEqual(self.run_script().returncode, 0)

        self.assertNotIn("unstaged", self.output.read_text())

    def test_changes_made_on_base_after_branching_are_ignored(self):
        self.git("checkout", "-q", "main")
        self.write("on_main.txt", "main only\n")
        self.commit_all("main moves on")

        self.assertEqual(self.run_script().returncode, 0)

        self.assertNotIn("on_main.txt", self.output.read_text())

    def test_commit_refs_work_as_base_and_head(self):
        self.write("later.txt", "later\n")
        self.commit_all("later work")

        result = self.run_script("HEAD~1", "HEAD")

        self.assertEqual(result.returncode, 0, result.stderr)
        text = self.output.read_text()
        self.assertIn("## later.txt", text)
        self.assertNotIn("## added.txt", text)

    def test_mode_only_change_gets_a_note(self):
        self.git("update-index", "--chmod=+x", "modified.txt")
        self.git("commit", "-q", "-m", "make executable")

        self.assertEqual(self.run_script("HEAD~1", "HEAD").returncode, 0)

        self.assertIn(
            "## modified.txt\n\nMode changed from 100644 to 100755\n",
            self.output.read_text(),
        )


class FenceLanguageTest(GitRepoTestCase):
    def test_fence_label_follows_the_file_language(self):
        self.write("base.txt", "base\n")
        self.commit_all("base")
        self.git("checkout", "-q", "-b", "feature")
        for name in ("tool.py", "Dockerfile", "app.Dockerfile", "Dockerfile.dev", "UPPER.JS", "data.xyz", "Makefile"):
            self.write(name, "content\n")
        self.commit_all("add files")

        self.assertEqual(self.run_script().returncode, 0)

        sections = {
            section.split("\n", 1)[0]: section
            for section in self.output.read_text().split("## ")[1:]
        }
        self.assertIn("```diff-python\n", sections["tool.py"])
        self.assertIn("```diff-docker\n", sections["Dockerfile"])
        self.assertIn("```diff-docker\n", sections["app.Dockerfile"])
        self.assertIn("```diff-docker\n", sections["Dockerfile.dev"])
        self.assertIn("```diff-javascript\n", sections["UPPER.JS"])
        self.assertIn("```diff\n", sections["data.xyz"])
        self.assertIn("```diff\n", sections["Makefile"])

    def test_deleted_file_uses_its_old_path_language(self):
        self.write("gone.py", "x = 1\n")
        self.commit_all("base")
        self.git("checkout", "-q", "-b", "feature")
        self.git("rm", "-q", "gone.py")
        self.git("commit", "-q", "-m", "remove")

        self.assertEqual(self.run_script().returncode, 0)

        self.assertIn("```diff-python\n", self.output.read_text())


class FailureTest(GitRepoTestCase):
    def setUp(self):
        super().setUp()
        self.write("file.txt", "content\n")
        self.commit_all("base")

    def test_empty_diff_exits_2_and_writes_nothing(self):
        result = self.run_script("main", "main")

        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout.strip(), "No changes.")
        self.assertFalse(self.output.exists())

    def test_bad_base_ref_fails_and_writes_nothing(self):
        result = self.run_script("no-such-branch", "main")

        self.assertNotEqual(result.returncode, 0)
        self.assertNotEqual(result.returncode, 2)
        self.assertTrue(result.stderr.strip())
        self.assertFalse(self.output.exists())

    def test_bad_head_ref_fails_and_writes_nothing(self):
        result = self.run_script("main", "no-such-branch")

        self.assertNotEqual(result.returncode, 0)
        self.assertNotEqual(result.returncode, 2)
        self.assertFalse(self.output.exists())


class WorktreeModeTest(GitRepoTestCase):
    def setUp(self):
        super().setUp()
        self.write("kept.txt", NUMBERED_LINES)
        self.commit_all("base")
        self.git("branch", "feature")
        self.worktree = Path(self._temp_dir.name) / "feature-worktree"
        self.git("worktree", "add", "-q", str(self.worktree), "feature")

    def worktree_git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.worktree, env=GIT_ENV, check=True,
            capture_output=True, text=True,
        ).stdout.strip()

    def run_worktree_script(self, worktree=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "main", "--worktree", str(worktree or self.worktree),
             "-o", str(self.output)],
            cwd=self.repo, env=GIT_ENV, capture_output=True, text=True,
        )

    def test_uncommitted_modification_and_staged_new_file_appear(self):
        (self.worktree / "kept.txt").write_text(NUMBERED_LINES.replace("line 5\n", "line five\n"))
        (self.worktree / "fresh.txt").write_text("brand new\n")
        self.worktree_git("add", "-A")

        result = self.run_worktree_script()

        self.assertEqual(result.returncode, 0, result.stderr)
        text = self.output.read_text()
        self.assertIn("## kept.txt", text)
        self.assertIn("+line five", text)
        self.assertIn("## fresh.txt", text)
        self.assertIn("+brand new", text)

    def test_header_names_the_working_copy(self):
        (self.worktree / "fresh.txt").write_text("brand new\n")
        self.worktree_git("add", "-A")

        self.run_worktree_script()

        self.assertTrue(self.output.read_text().startswith(
            "# sample-repo: main...feature (working copy)\n\n## fresh.txt"
        ))

    def test_changes_made_on_base_after_branching_are_ignored(self):
        self.write("on_main.txt", "main only\n")
        self.commit_all("main moves on")
        (self.worktree / "fresh.txt").write_text("brand new\n")
        self.worktree_git("add", "-A")

        self.run_worktree_script()

        text = self.output.read_text()
        self.assertNotIn("on_main.txt", text)
        self.assertIn("fresh.txt", text)

    def test_committed_and_uncommitted_changes_are_both_included(self):
        (self.worktree / "committed.txt").write_text("committed\n")
        self.worktree_git("add", "-A")
        self.worktree_git("commit", "-q", "-m", "work")
        (self.worktree / "pending.txt").write_text("pending\n")
        self.worktree_git("add", "-A")

        self.run_worktree_script()

        text = self.output.read_text()
        self.assertIn("committed.txt", text)
        self.assertIn("pending.txt", text)

    def test_untouched_worktree_exits_2(self):
        result = self.run_worktree_script()

        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.output.exists())

    def test_bad_worktree_path_fails_and_writes_nothing(self):
        result = self.run_worktree_script(Path(self._temp_dir.name) / "missing")

        self.assertNotEqual(result.returncode, 0)
        self.assertNotEqual(result.returncode, 2)
        self.assertTrue(result.stderr.strip())
        self.assertFalse(self.output.exists())

    def test_head_and_worktree_together_are_rejected(self):
        result = self.run_script("main", "feature", "--worktree", str(self.worktree))

        self.assertEqual(result.returncode, 1)
        self.assertFalse(self.output.exists())

    def test_neither_head_nor_worktree_is_rejected(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "main", "-o", str(self.output)],
            cwd=self.repo, env=GIT_ENV, capture_output=True, text=True,
        )

        self.assertEqual(result.returncode, 1)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
