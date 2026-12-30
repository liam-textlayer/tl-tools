"""The on-disk state shared by every process that reviews with one state folder, and how the server is found.

It covers the state folder and port settings, page ids and addresses, the registrations and the
locks that show which are live, and querying, starting and replacing the background server.
"""

import contextlib
import fcntl
import glob
import hashlib
import http.client
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import quote

from .errors import ReviewError

APP_ROUTE_PREFIX = "/_idea-review"
HEALTH_ROUTE = APP_ROUTE_PREFIX + "/api/health"
LOOPBACK_ADDRESS = "127.0.0.1"
MAX_BODY_BYTES = 256 * 1024
SERVER_NAME = "idea-review"

HOME_VARIABLE = "IDEA_REVIEW_HOME"
PORT_VARIABLE = "IDEA_REVIEW_PORT"
DEFAULT_HOME = "~/.idea-review"
DEFAULT_PORT = 8737
REGISTRATION_DIRECTORY = "registrations"
SERVER_LOG_FILE = "server.log"
SERVER_LOCK_FILE = "server.lock"
HEALTH_TIMEOUT_SECONDS = 2
START_TIMEOUT_SECONDS = 10
START_POLL_SECONDS = 0.05

PACKAGE_DIRECTORY = os.path.dirname(os.path.abspath(__file__))
LAUNCHER = os.path.join(os.path.dirname(PACKAGE_DIRECTORY), "idea-review")


# ---- the state folder and registrations ------------------------------------------


def state_home():
    """The folder holding registrations and the server's log and lock, created private to the user."""
    home = os.path.realpath(os.path.expanduser(os.environ.get(HOME_VARIABLE) or DEFAULT_HOME))
    os.makedirs(home, mode=0o700, exist_ok=True)
    os.makedirs(os.path.join(home, REGISTRATION_DIRECTORY), mode=0o700, exist_ok=True)
    return home


def server_port():
    text = os.environ.get(PORT_VARIABLE)
    if not text:
        return DEFAULT_PORT
    if not text.isdigit() or not 0 < int(text) <= 65535:
        raise ReviewError("bad_port", "%s must be a number between 1 and 65535" % PORT_VARIABLE)
    return int(text)


def _digest(text):
    return hashlib.sha256(os.fsencode(text)).hexdigest()[:12]


def page_address(page_id, file):
    """The URL path of the review page of file, a path relative to the registered folder."""
    return "/s/%s/%s" % (page_id, quote(file))


def register_page(home, root, file, transcript):
    """Register the review of file under root; returns (page id, lock handle).

    The registration counts as live until the handle is closed or this process dies.
    """
    page_id = _digest(os.path.realpath(root))
    directory = os.path.join(home, REGISTRATION_DIRECTORY)
    path = os.path.join(directory, "%s-%s" % (page_id, _digest(file)))
    lock = open(path + ".lock", "a")
    fcntl.flock(lock, fcntl.LOCK_SH)
    record = {"id": page_id, "root": root, "file": file, "transcript": transcript, "joined": time.time()}
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=directory, suffix=".tmp", delete=False) as handle:
        json.dump(record, handle)
    os.replace(handle.name, path + ".json")
    return page_id, lock


def read_registrations(home, page_id="*"):
    """The readable registrations, oldest join first; each also carries the path of its lock file."""
    records = []
    pattern = os.path.join(glob.escape(os.path.join(home, REGISTRATION_DIRECTORY)), page_id + "-*.json")
    for path in glob.glob(pattern):
        try:
            with open(path, encoding="utf-8") as handle:
                record = json.load(handle)
            valid = all(isinstance(record[key], str) for key in ("id", "root", "file"))
            if valid and isinstance(record["joined"], (int, float)) and isinstance(record["transcript"], (str, type(None))):
                records.append(dict(record, lock=os.path.splitext(path)[0] + ".lock"))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(records, key=lambda record: record["joined"])


# Probing takes the lock exclusively, so two probes at once would each mistake the other for a holder.
_probe_lock = threading.Lock()


def is_live(registration):
    """Whether some process still holds the registration's lock."""
    with _probe_lock:
        try:
            with open(registration["lock"], "rb") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return False
    return False


# ---- finding, starting and replacing the shared server ---------------------------


def source_fingerprint():
    """A digest of the package's Python source files."""
    digest = hashlib.sha256()
    for path in sorted(glob.glob(os.path.join(glob.escape(PACKAGE_DIRECTORY), "*.py"))):
        with open(path, "rb") as handle:
            content = handle.read()
        digest.update(("%s:%d:" % (os.path.basename(path), len(content))).encode("utf-8"))
        digest.update(content)
    return digest.hexdigest()


def server_health(home, port):
    """The health report of the server for this state folder on port, or None when nothing listens there.

    Raises port_in_use when the port answers as anything else, or does not answer in time.
    """
    connection = http.client.HTTPConnection(LOOPBACK_ADDRESS, port, timeout=HEALTH_TIMEOUT_SECONDS)
    try:
        connection.request("GET", HEALTH_ROUTE)
        report = json.loads(connection.getresponse().read(MAX_BODY_BYTES))
        if report["server"] == SERVER_NAME and report["home"] == home:
            return report
    except ConnectionRefusedError:
        return None
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        pass
    finally:
        connection.close()
    raise ReviewError(
        "port_in_use",
        "Port %d is held by something other than the idea-review server for %s; free it or set %s"
        % (port, home, PORT_VARIABLE),
    )


@contextlib.contextmanager
def _start_lock(home):
    with open(os.path.join(home, SERVER_LOCK_FILE), "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _spawn_server(home, port):
    environment = dict(os.environ, **{HOME_VARIABLE: home, PORT_VARIABLE: str(port)})
    with open(os.path.join(home, SERVER_LOG_FILE), "ab") as log:
        # The launched process forks the server and exits at once, so the server is nobody's child.
        subprocess.run(
            [sys.executable, "-I", LAUNCHER, "run-server"],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, cwd=home, env=environment, check=False,
        )


def ensure_server(home, port, replace_outdated):
    """Make sure the shared server answers on port, starting it if needed; returns its health report.

    With replace_outdated, a server started from different source is stopped and started again.
    Only one caller at a time, across processes, does any of this.
    """
    fingerprint = source_fingerprint()
    with _start_lock(home):
        deadline = time.monotonic() + START_TIMEOUT_SECONDS
        spawned = False
        stopped_pid = None
        while True:
            failure = ReviewError(
                "server_start_failed",
                "The review server did not start; see %s" % os.path.join(home, SERVER_LOG_FILE),
            )
            try:
                report = server_health(home, port)
            except ReviewError as error:
                failure = error
            else:
                if report is None:
                    if not spawned:
                        _spawn_server(home, port)
                        spawned = True
                elif not replace_outdated or report["fingerprint"] == fingerprint:
                    return report
                elif report["pid"] != stopped_pid:
                    stopped_pid = report["pid"]
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(stopped_pid, signal.SIGTERM)
                    spawned = False
            if time.monotonic() >= deadline:
                raise failure
            time.sleep(START_POLL_SECONDS)
