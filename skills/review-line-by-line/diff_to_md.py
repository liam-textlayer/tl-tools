#!/usr/bin/env python3
"""Converts the git diff between two refs into a Markdown document for
line-by-line review.

Each changed file becomes a `## path` section, and each hunk of that file
becomes a fenced `diff-<language>` code block (plain `diff` when the file's
language is unknown), so a Markdown reviewer can attach a
comment to any single changed line.

Usage: diff_to_md.py BASE HEAD -o OUT.md [--title TEXT] [--url URL]

The diff is `git diff -M BASE...HEAD`: the changes HEAD made since it diverged
from BASE. Only refs are read; the working tree is never consulted. `--title`
and `--url` are shown in the document header.

Exit codes: 0 on success (the output path is printed), 1 when git fails or
the arguments are invalid, 2 when there are no changes. Nothing is written
unless the run succeeds."""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


MIN_FENCE_LENGTH = 3
EXIT_FAILURE = 1
EXIT_NO_CHANGES = 2

FILE_HEADER_PREFIX = "diff --git "
HUNK_HEADER_PREFIX = "@@"
BACKTICK_RUN = re.compile(r"`+")

LANGUAGE_BY_EXTENSION = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".jsx": "jsx",
    ".tsx": "tsx",
    ".json": "json",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".md": "markdown",
    ".markdown": "markdown",
    ".css": "css",
    ".html": "markup",
    ".htm": "markup",
    ".xml": "markup",
    ".svg": "markup",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".sql": "sql",
    ".toml": "toml",
}


def language_for_path(path):
    """Return the Prism language name for a file path, or None when unknown."""
    name = Path(path).name.lower()
    if name == "dockerfile" or name.startswith("dockerfile.") or name.endswith(".dockerfile"):
        return "docker"
    return LANGUAGE_BY_EXTENSION.get(Path(name).suffix)


class GitFailed(Exception):
    """Raised when a git command exits non-zero; the message is git's stderr."""


class ArgumentParser(argparse.ArgumentParser):
    """Reports invalid arguments with the failure exit code, leaving exit code
    2 to mean "no changes"."""

    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)


@dataclass
class FileDiff:
    """One file's section of a unified diff."""

    old_path: str
    new_path: str
    is_added: bool = False
    is_deleted: bool = False
    is_binary: bool = False
    old_mode: str = ""
    new_mode: str = ""
    hunks: list = field(default_factory=list)

    @property
    def is_renamed(self):
        return self.old_path != self.new_path

    @property
    def is_mode_only(self):
        return (
            bool(self.old_mode)
            and not self.hunks
            and not self.is_binary
            and not self.is_renamed
            and not self.is_added
            and not self.is_deleted
        )

    @property
    def status(self):
        if self.is_added:
            return "added"
        if self.is_deleted:
            return "deleted"
        if self.is_renamed:
            return "renamed"
        return "modified"

    @property
    def language(self):
        """Prism language of the file, taken from its old path when deleted."""
        return language_for_path(self.old_path if self.is_deleted else self.new_path)

    @property
    def heading(self):
        if self.is_renamed:
            return f"{self.old_path} → {self.new_path}"
        return self.new_path

    def count_lines(self, marker):
        return sum(
            1
            for hunk in self.hunks
            for line in hunk[1:]
            if line.startswith(marker)
        )


def run_git(*args):
    result = subprocess.run(
        ["git", *args], capture_output=True, text=True, errors="replace"
    )
    if result.returncode != 0:
        raise GitFailed(result.stderr.strip() or "git command failed")
    return result.stdout


def read_diff(base, head):
    return run_git(
        "-c", "core.quotepath=false",
        "diff", "-M", "--no-color", "--no-ext-diff",
        "--src-prefix=a/", "--dst-prefix=b/",
        "--end-of-options", f"{base}...{head}", "--",
    )


def paths_from_file_header(header_line):
    """Split `diff --git a/P b/Q` into (P, Q). The two sides are only
    separable when they match, which holds for every file that is not renamed;
    renames carry explicit `rename from/to` lines."""
    rest = header_line[len(FILE_HEADER_PREFIX):]
    path_length = (len(rest) - len("a/ b/")) // 2
    path = rest[len("a/"):len("a/") + path_length]
    return path, path


def parse_diff(diff_text):
    """Parse unified diff text into a list of FileDiff, one per changed file.
    A hunk is a list whose first item is the `@@` header and whose remaining
    items are the hunk lines."""
    files = []
    current = None
    in_hunk = False
    for line in diff_text.splitlines():
        if line.startswith(FILE_HEADER_PREFIX):
            old_path, new_path = paths_from_file_header(line)
            current = FileDiff(old_path, new_path)
            files.append(current)
            in_hunk = False
        elif current is None:
            continue
        elif in_hunk and not line.startswith(HUNK_HEADER_PREFIX):
            current.hunks[-1].append(line)
        elif line.startswith(HUNK_HEADER_PREFIX):
            current.hunks.append([line])
            in_hunk = True
        elif line.startswith("new file mode "):
            current.is_added = True
        elif line.startswith("deleted file mode "):
            current.is_deleted = True
        elif line.startswith("old mode "):
            current.old_mode = line[len("old mode "):]
        elif line.startswith("new mode "):
            current.new_mode = line[len("new mode "):]
        elif line.startswith("rename from "):
            current.old_path = line[len("rename from "):]
        elif line.startswith("rename to "):
            current.new_path = line[len("rename to "):]
        elif line.startswith("Binary files ") or line == "GIT binary patch":
            current.is_binary = True
    return files


def fenced_diff_block(hunk, language):
    body = "\n".join(hunk)
    longest_run = max((len(run) for run in BACKTICK_RUN.findall(body)), default=0)
    fence = "`" * max(MIN_FENCE_LENGTH, longest_run + 1)
    info_string = f"diff-{language}" if language else "diff"
    return f"{fence}{info_string}\n{body}\n{fence}"


def render_file(file_diff):
    sections = [f"## {file_diff.heading}"]
    if file_diff.is_binary:
        sections.append("Binary file changed")
        return sections
    if file_diff.is_mode_only:
        sections.append(
            f"Mode changed from {file_diff.old_mode} to {file_diff.new_mode}"
        )
        return sections
    added = file_diff.count_lines("+")
    deleted = file_diff.count_lines("-")
    sections.append(f"Status: {file_diff.status}, +{added} -{deleted}")
    if file_diff.old_mode and file_diff.new_mode:
        sections.append(
            f"Mode changed from {file_diff.old_mode} to {file_diff.new_mode}"
        )
    sections.extend(fenced_diff_block(hunk, file_diff.language) for hunk in file_diff.hunks)
    return sections


def render_markdown(repo_name, base, head, title, url, files):
    header = [f"# {repo_name}: {base}...{head}"]
    if title:
        header.append(f"**{title}**")
    if url:
        header.append(url)
    sections = header
    for file_diff in files:
        sections.extend(render_file(file_diff))
    return "\n\n".join(sections) + "\n"


def write_atomically(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as temp_file:
        temp_file.write(text)
    os.replace(temp_file.name, path)


def parse_args(argv):
    parser = ArgumentParser(
        description="Convert the git diff between two refs to Markdown with one code block per hunk."
    )
    parser.add_argument("base", metavar="BASE", help="base ref (branch, tag or commit)")
    parser.add_argument("head", metavar="HEAD", help="head ref (branch, tag or commit)")
    parser.add_argument(
        "-o", "--output", metavar="OUT.md", required=True, type=Path,
        help="Markdown file to write",
    )
    parser.add_argument("--title", help="title shown in the document header")
    parser.add_argument("--url", help="URL shown in the document header")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        files = parse_diff(read_diff(args.base, args.head))
        repo_name = Path(run_git("rev-parse", "--show-toplevel").strip()).name
    except GitFailed as failure:
        print(failure, file=sys.stderr)
        return EXIT_FAILURE
    if not files:
        print("No changes.")
        return EXIT_NO_CHANGES
    markdown = render_markdown(
        repo_name, args.base, args.head, args.title, args.url, files
    )
    write_atomically(args.output, markdown)
    print(args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
