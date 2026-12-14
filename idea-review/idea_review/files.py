"""Read-only access to the single reviewed file, confined to the review root.

Nothing in this module writes to the reviewed file.
"""

import hashlib
import os
import time

from .errors import ReviewError

MAX_FILE_BYTES = 5 * 1024 * 1024
STATE_DIRECTORY = ".idea-review"
READ_ATTEMPTS = 4
READ_RETRY_SECONDS = 0.04


def real_root(root):
    """Resolve the review root to an existing directory."""
    resolved = os.path.realpath(root)
    if not os.path.isdir(resolved):
        raise ReviewError("bad_root", "Root is not a directory: " + root)
    return resolved


def _is_within(path, directory):
    return os.path.commonpath([path, directory]) == directory


def resolve_review_path(root, file_argument):
    """Return the path of file_argument relative to the resolved root.

    Relative arguments are taken relative to the root. Symbolic links are resolved first, so a
    link pointing outside the root, or into the review state directory, is rejected.
    """
    root_path = real_root(root)
    candidate = file_argument if os.path.isabs(file_argument) else os.path.join(root_path, file_argument)
    resolved = os.path.realpath(candidate)
    if not _is_within(resolved, root_path) or resolved == root_path:
        raise ReviewError("outside_root", "File is outside the review root: " + file_argument)
    if _is_within(resolved, os.path.join(root_path, STATE_DIRECTORY)):
        raise ReviewError("outside_root", "The review state directory cannot be reviewed")
    return os.path.relpath(resolved, root_path)


def _read_stable_bytes(path):
    for attempt in range(READ_ATTEMPTS):
        before = os.stat(path)
        with open(path, "rb") as handle:
            data = handle.read(MAX_FILE_BYTES + 1)
        after = os.stat(path)
        stable = (before.st_mtime_ns, before.st_size) == (after.st_mtime_ns, after.st_size)
        if stable and len(data) == after.st_size:
            return data
        time.sleep(READ_RETRY_SECONDS)
    raise ReviewError("file_changing", "The file is being modified; try again in a moment")


def read_review_file(root, relative_path):
    """Read the reviewed file and return (content, sha256).

    Line endings are normalized to newlines. Raises ReviewError with codes outside_root,
    file_missing, unreadable, not_a_file, too_large, file_changing, not_utf8 or empty_file.
    """
    root_path = real_root(root)
    path = os.path.realpath(os.path.join(root_path, relative_path))
    if not _is_within(path, root_path) or _is_within(path, os.path.join(root_path, STATE_DIRECTORY)):
        raise ReviewError("outside_root", "File is outside the review root: " + relative_path)
    try:
        info = os.stat(path)
        if not os.path.isfile(path):
            raise ReviewError("not_a_file", "Not a regular file: " + relative_path)
        if info.st_size > MAX_FILE_BYTES:
            raise ReviewError("too_large", "File is larger than %d bytes" % MAX_FILE_BYTES)
        data = _read_stable_bytes(path)
    except FileNotFoundError:
        raise ReviewError("file_missing", "File does not exist: " + relative_path)
    except PermissionError:
        raise ReviewError("unreadable", "File cannot be read (permission denied): " + relative_path)
    except OSError as error:
        raise ReviewError("unreadable", "File cannot be read: %s" % error.strerror)
    if len(data) > MAX_FILE_BYTES:
        raise ReviewError("too_large", "File is larger than %d bytes" % MAX_FILE_BYTES)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ReviewError("not_utf8", "File is not valid UTF-8 (invalid byte at offset %d)" % error.start)
    content = text.replace("\r\n", "\n").replace("\r", "\n")
    if not content:
        raise ReviewError("empty_file", "File is empty (it may be in the middle of being written)")
    return content, content_hash(content)


def content_hash(content):
    return hashlib.sha256(content.encode("utf-8")).hexdigest()
