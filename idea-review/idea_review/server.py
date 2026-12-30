"""The loopback-only HTTP server that answers the review browser for every registered page.

It serves every Markdown document under a registered folder as a review page at
/s/<page id>/<document path>, with its JSON API and sibling files under the same page id. Static
files and the server-wide API are under APP_ROUTE_PREFIX, which no document path can use. Every
request must carry a loopback Host header; every write must come from the page's own origin and be
a strictly validated JSON body. No CORS headers are ever sent.
"""

import json
import mimetypes
import os
import re
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote

from .errors import ReviewError
from .files import STATE_DIRECTORY, read_review_file, real_root, resolve_review_path
from .service import ReviewService, summarise_page
from .session_cost import SessionCostReader
from .session_log import SessionLogReader
from .shared_server import (
    APP_ROUTE_PREFIX, HEALTH_ROUTE, LOOPBACK_ADDRESS, MAX_BODY_BYTES, PACKAGE_DIRECTORY, SERVER_NAME,
    is_live, page_address, read_registrations, source_fingerprint,
)
from .store import ReviewStore

DOCUMENT_SUFFIX = ".md"
CLAUDE_STATE_FILE = "claude-state.json"
RECYCLE_FILE = "recycle.json"
CLAUDEC_FILE = "claudec.json"

PAGE_PATTERN = re.compile(r"^/s/([0-9a-f]+)(/.*)$")
# Browsers can slow the timers of a background tab to about once a minute.
TAB_OPEN_SECONDS = 90

WEB_DIRECTORY = os.path.join(PACKAGE_DIRECTORY, "web")

DOCUMENT_PAGE = ("index.html", "text/html; charset=utf-8")

STATIC_FILES = {
    APP_ROUTE_PREFIX + "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    APP_ROUTE_PREFIX + "/vendor/markdown-lib.js": ("vendor/markdown-lib.js", "text/javascript; charset=utf-8"),
    APP_ROUTE_PREFIX + "/markdown.js": ("markdown.js", "text/javascript; charset=utf-8"),
    APP_ROUTE_PREFIX + "/segments.js": ("segments.js", "text/javascript; charset=utf-8"),
    APP_ROUTE_PREFIX + "/style.css": ("style.css", "text/css; charset=utf-8"),
}

KATEX_ROUTE_PREFIX = APP_ROUTE_PREFIX + "/vendor/katex/"
KATEX_DIRECTORY = os.path.join(WEB_DIRECTORY, "vendor", "katex")
KATEX_CONTENT_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".woff2": "font/woff2",
}

FONTS_ROUTE_PREFIX = APP_ROUTE_PREFIX + "/vendor/fonts/"
FONTS_DIRECTORY = os.path.join(WEB_DIRECTORY, "vendor", "fonts")
FONT_CONTENT_TYPES = {
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; connect-src 'self'; "
        "frame-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
}

FILES_ROUTE_PREFIX = APP_ROUTE_PREFIX + "/files/"
# Files beside a reviewed document are framed by the review page and run their own inline scripts and styles.
FRAMED_FILE_CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
)

THREAD_ACTION_PATTERN = re.compile(r"^/api/threads/(\d+)/(messages|resolve|reopen)$")
TASK_CLEAR_PATTERN = re.compile(r"^/api/tasks/(\d+)/clear$")
DRAFT_DELETE_PATTERN = re.compile(r"^/api/messages/(\d+)/delete$")


def read_recycle(root):
    """The {"state", "session_id", "at"} object in the root's recycle.json, or None when it is missing or unreadable."""
    try:
        with open(os.path.join(real_root(root), RECYCLE_FILE), encoding="utf-8") as handle:
            recorded = json.load(handle)
        if recorded["state"] in ("requested", "ready") and isinstance(recorded["session_id"], str):
            return recorded
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def write_recycle(root, state, session_id, at=None):
    """Replace the root's recycle.json in one step, so a reader never sees a partial file."""
    path = os.path.join(real_root(root), RECYCLE_FILE)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump({"state": state, "session_id": session_id, "at": time.time() if at is None else at}, handle)
    os.replace(temporary, path)


def delete_recycle(root):
    try:
        os.remove(os.path.join(real_root(root), RECYCLE_FILE))
    except FileNotFoundError:
        pass


def claudec_present(root):
    """Whether the root's claudec.json names a process that is still running."""
    try:
        with open(os.path.join(real_root(root), CLAUDEC_FILE), encoding="utf-8") as handle:
            pid = json.load(handle)["pid"]
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            return False
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return True


def run_server(home, port):
    """Detach from the calling process and serve until killed."""
    if os.fork():
        os._exit(0)
    os.setsid()
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    server = ReviewServer(port, home)
    print("Server started on port %d as process %d" % (port, os.getpid()), file=sys.stderr, flush=True)
    server.serve_forever()


def _require_fields(body, spec):
    """Check body is a JSON object with exactly the fields in spec ({name: type})."""
    if not isinstance(body, dict):
        raise ReviewError("bad_request", "Request body must be a JSON object")
    if set(body) != set(spec):
        raise ReviewError("bad_request", "Expected exactly these fields: " + ", ".join(sorted(spec)))
    for name, expected in spec.items():
        value = body[name]
        if isinstance(value, bool) or not isinstance(value, expected):
            raise ReviewError("bad_request", "Field %s has the wrong type" % name)
    return body


class ReviewHandler(BaseHTTPRequestHandler):
    server_version = "idea-review"
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    # ---- request gatekeeping -----------------------------------------------------

    def _allowed_hosts(self):
        port = self.server.server_address[1]
        return {"127.0.0.1:%d" % port, "localhost:%d" % port, "[::1]:%d" % port}

    def _check_origin(self, is_write):
        host = self.headers.get("Host", "")
        if host not in self._allowed_hosts():
            raise ReviewError("bad_host", "Host header is not an allowed loopback address", 403)
        origin = self.headers.get("Origin")
        if origin is None and is_write:
            raise ReviewError("bad_origin", "Writes require an Origin header", 403)
        if origin is not None and origin != "http://" + host:
            raise ReviewError("bad_origin", "Origin is not this server", 403)
        fetch_site = self.headers.get("Sec-Fetch-Site")
        if fetch_site is not None and fetch_site not in ("same-origin", "none"):
            raise ReviewError("bad_origin", "Cross-site request refused", 403)

    def _read_json_body(self):
        content_type = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise ReviewError("bad_content_type", "Content-Type must be application/json", 415)
        length_header = self.headers.get("Content-Length")
        if length_header is None or not length_header.isdigit():
            raise ReviewError("length_required", "Content-Length is required", 411)
        length = int(length_header)
        if length > MAX_BODY_BYTES:
            raise ReviewError("too_large", "Request body is too large", 413)
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ReviewError("bad_json", "Request body is not valid JSON")

    # ---- responses ---------------------------------------------------------------

    def _send(self, status, body, content_type, security_headers=SECURITY_HEADERS):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in security_headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status, payload):
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

    def _send_error(self, error):
        self.close_connection = True
        self._send_json(error.http_status, {"ok": False, "error": error.as_dict()})

    # ---- routing -----------------------------------------------------------------

    def _send_vendor_file(self, directory, content_types, relative_path):
        content_type = content_types.get(os.path.splitext(relative_path)[1])
        full_path = os.path.realpath(os.path.join(directory, relative_path))
        inside = full_path.startswith(os.path.realpath(directory) + os.sep)
        if content_type is None or not inside or not os.path.isfile(full_path):
            raise ReviewError("not_found", "No such route", 404)
        with open(full_path, "rb") as handle:
            self._send(200, handle.read(), content_type)

    def _document_path(self, root, requested):
        """Return the root-relative path of the Markdown document named by a URL path or doc parameter.

        Raises 404 for names that are not Markdown documents or do not exist, and 403 for paths
        that leave the review root or point into its state directory.
        """
        if "\0" in requested or requested.startswith("/") or not requested.lower().endswith(DOCUMENT_SUFFIX):
            raise ReviewError("not_found", "No such document", 404)
        try:
            relative = resolve_review_path(root, requested)
        except ReviewError as error:
            raise ReviewError(error.code, error.message, 403)
        if not os.path.isfile(os.path.join(real_root(root), relative)):
            raise ReviewError("not_found", "No such document: " + requested, 404)
        return relative

    def _requested_document(self, page_id, query):
        """The (registration, document path) a request's doc parameter names under a page id."""
        document = parse_qs(query).get("doc", [None])[0]
        if document is None:
            raise ReviewError("bad_request", "The doc parameter is required")
        root = self.server.registration_for(page_id)["root"]
        relative = self._document_path(root, document)
        return self.server.registration_for(page_id, relative), relative

    def _send_document_page(self, page_id, url_path):
        """Serve the review page for a document, starting its review session on first use."""
        root = self.server.registration_for(page_id)["root"]
        relative = self._document_path(root, unquote(url_path[1:]))
        store = ReviewStore(root, relative)
        if os.path.exists(store.path):
            store.session()
        else:
            content, sha = read_review_file(root, relative)
            store.open_session(content, sha, False)
        name, content_type = DOCUMENT_PAGE
        with open(os.path.join(WEB_DIRECTORY, name), "rb") as handle:
            self._send(200, handle.read(), content_type)

    def _send_error_page(self, error):
        self.close_connection = True
        self._send(error.http_status, ("%d: %s\n" % (error.http_status, error.message)).encode("utf-8"), "text/plain; charset=utf-8")

    def _send_document_sibling_file(self, page_id, relative_path, query):
        """Serve a file under the folder holding the document named by the doc parameter, for framing in the review page."""
        root = real_root(self.server.registration_for(page_id)["root"])
        document = self._document_path(root, parse_qs(query).get("doc", [""])[0])
        directory = os.path.realpath(os.path.dirname(os.path.join(root, document)))
        requested = unquote(relative_path)
        if "\0" in requested:
            raise ReviewError("not_found", "No such route", 404)
        full_path = os.path.realpath(os.path.join(directory, requested))
        inside = full_path.startswith(directory + os.sep)
        in_state_directory = full_path.startswith(os.path.join(root, STATE_DIRECTORY) + os.sep)
        if not inside or in_state_directory or not os.path.isfile(full_path):
            raise ReviewError("not_found", "No such route", 404)
        content_type = mimetypes.guess_type(full_path)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"
        headers = dict(SECURITY_HEADERS, **{"Content-Security-Policy": FRAMED_FILE_CONTENT_SECURITY_POLICY})
        del headers["X-Frame-Options"]
        with open(full_path, "rb") as handle:
            self._send(200, handle.read(), content_type, headers)

    def _redirect_to_default_page(self):
        address = self.server.default_address()
        if address is None:
            self._send(200, b"There are no review pages.\n", "text/plain; charset=utf-8")
            return
        self.send_response(302)
        self.send_header("Location", address)
        self.send_header("Content-Length", "0")
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.end_headers()

    def _send_shared_route(self, path):
        """Answer the routes that belong to the server rather than to one page."""
        if path in STATIC_FILES:
            name, content_type = STATIC_FILES[path]
            with open(os.path.join(WEB_DIRECTORY, name), "rb") as handle:
                self._send(200, handle.read(), content_type)
        elif path.startswith(KATEX_ROUTE_PREFIX):
            self._send_vendor_file(KATEX_DIRECTORY, KATEX_CONTENT_TYPES, path[len(KATEX_ROUTE_PREFIX):])
        elif path.startswith(FONTS_ROUTE_PREFIX):
            self._send_vendor_file(FONTS_DIRECTORY, FONT_CONTENT_TYPES, path[len(FONTS_ROUTE_PREFIX):])
        elif path == HEALTH_ROUTE:
            self._send_json(200, self.server.health())
        elif path == APP_ROUTE_PREFIX + "/api/pages":
            user_home = os.path.realpath(os.path.expanduser("~"))
            self._send_json(200, {"ok": True, "user_home": user_home, "pages": self.server.pages()})
        else:
            raise ReviewError("not_found", "No such route", 404)

    def _send_page_route(self, page_id, path, query):
        """Answer the API and sibling file routes of one page."""
        if path.startswith(FILES_ROUTE_PREFIX):
            self._send_document_sibling_file(page_id, path[len(FILES_ROUTE_PREFIX):], query)
        elif path == APP_ROUTE_PREFIX + "/api/session":
            registration = self.server.registration_for(page_id, parse_qs(query).get("doc", [None])[0])
            payload = self.server.claude_session(registration).session_payload()
            self._send_json(200, {**payload, "live": self.server.is_page_live(page_id)})
        elif path == APP_ROUTE_PREFIX + "/api/state":
            parameters = parse_qs(query)
            tab = parameters.get("tab", [None])[0]
            if tab is not None:
                self.server.note_tab(tab)
            registration, document = self._requested_document(page_id, query)
            service = self.server.service_for(registration["root"], document)
            self._send_json(200, {"ok": True, **service.browser_state(parameters.get("since", [None])[0])})
        else:
            raise ReviewError("not_found", "No such route", 404)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        try:
            self._check_origin(is_write=False)
            page = PAGE_PATTERN.match(path)
            if path == "/":
                self._redirect_to_default_page()
            elif page and page.group(2).startswith(APP_ROUTE_PREFIX + "/"):
                self._send_page_route(page.group(1), page.group(2), query)
            elif page:
                try:
                    self._send_document_page(page.group(1), page.group(2))
                except ReviewError as error:
                    self._send_error_page(error)
            elif path.startswith(APP_ROUTE_PREFIX + "/"):
                self._send_shared_route(path)
            else:
                self._send_error_page(ReviewError("not_found", "No such page", 404))
        except ReviewError as error:
            self._send_error(error)

    def do_POST(self):
        try:
            self._check_origin(is_write=True)
            path, _, query = self.path.partition("?")
            page = PAGE_PATTERN.match(path)
            if not page or not page.group(2).startswith(APP_ROUTE_PREFIX + "/"):
                raise ReviewError("not_found", "No such route", 404)
            page_id, route = page.group(1), page.group(2)[len(APP_ROUTE_PREFIX):]
            body = self._read_json_body()
            if route == "/api/tab-closed":
                self.server.registration_for(page_id)
                self.server.forget_tab(_require_fields(body, {"tab": str})["tab"])
                result = {}
            else:
                registration, document = self._requested_document(page_id, query)
                service = self.server.service_for(registration["root"], document)
                result = self._route_write(registration, service, route, body)
            self._send_json(200, {"ok": True, **result})
        except ReviewError as error:
            self._send_error(error)

    def _method_not_allowed(self):
        self._send_json(405, {"ok": False, "error": {"code": "method_not_allowed", "message": "Method not allowed"}})

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_HEAD = _method_not_allowed

    def _route_write(self, registration, service, path, body):
        if path == "/api/threads":
            fields = _require_fields(body, {"start": int, "end": int, "quote": str, "body": str})
            return service.human_new_thread(fields["start"], fields["end"], fields["quote"], fields["body"])
        if path == "/api/general-threads":
            fields = _require_fields(body, {"body": str})
            return service.human_new_general_thread(fields["body"])
        if path == "/api/send":
            _require_fields(body, {})
            return service.send()
        if path == "/api/commit":
            fields = _require_fields(body, {"sha": str})
            return service.commit(fields["sha"])
        if path == "/api/name":
            fields = _require_fields(body, {"name": str})
            return service.set_name(fields["name"])
        if path == "/api/stop":
            _require_fields(body, {})
            return service.stop()
        if path == "/api/recycle":
            _require_fields(body, {})
            return self.server.claude_session(registration).request_recycle(service)
        if path == "/api/recycle/cancel":
            _require_fields(body, {})
            delete_recycle(registration["root"])
            return {}
        if path == "/api/tasks/clear-done":
            _require_fields(body, {})
            return service.clear_done_tasks()
        task_match = TASK_CLEAR_PATTERN.match(path)
        if task_match:
            _require_fields(body, {})
            return service.clear_task(int(task_match.group(1)))
        thread_match = THREAD_ACTION_PATTERN.match(path)
        if thread_match:
            thread_id, action = int(thread_match.group(1)), thread_match.group(2)
            if action == "messages":
                fields = _require_fields(body, {"body": str})
                return service.human_reply(thread_id, fields["body"])
            _require_fields(body, {})
            return service.set_thread_status(thread_id, "resolved" if action == "resolve" else "open")
        delete_match = DRAFT_DELETE_PATTERN.match(path)
        if delete_match:
            _require_fields(body, {})
            return service.delete_draft(int(delete_match.group(1)))
        raise ReviewError("not_found", "No such route", 404)


class ClaudeSession:
    """What a review page shows about the Claude Code session that registered it: its state, log, cost and handover."""

    def __init__(self, root, transcript_path):
        self.root = root
        self._session_log = SessionLogReader(transcript_path) if transcript_path else None
        self._session_cost = SessionCostReader(transcript_path) if transcript_path else None
        self._session_id = os.path.splitext(os.path.basename(transcript_path))[0] if transcript_path else None

    def claude_state(self):
        """The {"state", "at"} object in the root's claude-state.json, or None when it is missing or unreadable."""
        try:
            with open(os.path.join(real_root(self.root), CLAUDE_STATE_FILE), encoding="utf-8") as handle:
                recorded = json.load(handle)
            if recorded["state"] in ("working", "idle") and isinstance(recorded["at"], (int, float)):
                return {"state": recorded["state"], "at": recorded["at"]}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    def request_recycle(self, service):
        """Ask the agent to hand over this Claude Code session: write recycle.json and record a recycle event."""
        if self._session_id is None:
            raise ReviewError("no_transcript", "Recycling needs serve to be run with --transcript", 409)
        current = read_recycle(self.root)
        if current is not None and current["state"] == "ready":
            raise ReviewError("already_ready", "The handover is already done", 409)
        write_recycle(self.root, "requested", self._session_id)
        try:
            return service.request_recycle(self._session_id)
        except ReviewError:
            delete_recycle(self.root)
            raise

    def recycle_state(self):
        """"requested" or "ready" for a recycle of this session, else None."""
        recorded = read_recycle(self.root)
        if recorded is None or recorded["session_id"] != self._session_id:
            return None
        return recorded["state"]

    def session_payload(self):
        """Whether Claude is working or idle, the recycle state, plus the Claude Code session shown beside the page when one was given to serve."""
        claude_state = self.claude_state()
        recycle = {"recycle": self.recycle_state(), "claudec": claudec_present(self.root)}
        if self._session_log is None:
            return {"ok": True, "enabled": False, "claudeState": claude_state, **recycle}
        return {"ok": True, "enabled": True, "sessionId": self._session_id, "claudeState": claude_state, **recycle, "cost": self._session_cost.read(), "contextTokens": self._session_cost.read_context_tokens(), **self._session_log.read()}


class ReviewServer(ThreadingHTTPServer):
    """The HTTP server for every page registered in one state folder."""

    daemon_threads = True

    def __init__(self, port, home):
        super().__init__((LOOPBACK_ADDRESS, port), ReviewHandler)
        self.home = home
        self._fingerprint = source_fingerprint()
        self._cache_lock = threading.Lock()
        self._services = {}
        self._claude_sessions = {}
        self._tabs = {}

    def registration_for(self, page_id, file=None):
        """The registration that speaks for a page: file's own if live, else the latest live one under the page id,
        else file's own, else the latest."""
        registrations = read_registrations(self.home, page_id)
        if not registrations:
            raise ReviewError("not_found", "No such review page", 404)
        if not os.path.isdir(registrations[-1]["root"]):
            raise ReviewError("not_found", "The folder of this review page no longer exists", 404)
        own = next((registration for registration in registrations if registration["file"] == file), None)
        if own is not None and is_live(own):
            return own
        live = [registration for registration in registrations if is_live(registration)]
        if live:
            return live[-1]
        return own or registrations[-1]

    def is_page_live(self, page_id):
        """Whether any registration under the page id is live: one process handles every document in its folder."""
        return any(is_live(registration) for registration in read_registrations(self.home, page_id))

    def service_for(self, root, file):
        """The review service of file, a path relative to root."""
        with self._cache_lock:
            if (root, file) not in self._services:
                self._services[root, file] = ReviewService(root, file)
            return self._services[root, file]

    def claude_session(self, registration):
        """The ClaudeSession of a registration, kept so that its log is not re-read from the start."""
        key = (registration["root"], registration["transcript"])
        with self._cache_lock:
            if key not in self._claude_sessions:
                self._claude_sessions[key] = ClaudeSession(*key)
            return self._claude_sessions[key]

    def default_address(self):
        """The address of the latest joined live page, else of the latest joined page, else None."""
        registrations = [r for r in read_registrations(self.home) if os.path.isdir(r["root"])]
        live = [registration for registration in registrations if is_live(registration)]
        if not registrations:
            return None
        latest = (live or registrations)[-1]
        return page_address(latest["id"], latest["file"])

    def pages(self):
        """Every registered page, latest join first."""
        pages = []
        for registration in reversed(read_registrations(self.home)):
            name, needs_input = summarise_page(registration["root"], registration["file"])
            pages.append(
                {
                    "id": registration["id"],
                    "file": registration["file"],
                    "address": page_address(registration["id"], registration["file"]),
                    "name": name,
                    "folder": registration["root"],
                    "live": self.is_page_live(registration["id"]),
                    "needs_input": needs_input,
                    "joined": registration["joined"],
                }
            )
        return pages

    def note_tab(self, tab):
        with self._cache_lock:
            self._tabs[tab] = time.monotonic()

    def forget_tab(self, tab):
        with self._cache_lock:
            self._tabs.pop(tab, None)

    def has_open_tab(self):
        oldest = time.monotonic() - TAB_OPEN_SECONDS
        with self._cache_lock:
            self._tabs = {tab: seen for tab, seen in self._tabs.items() if seen > oldest}
            return bool(self._tabs)

    def health(self):
        return {
            "ok": True,
            "server": SERVER_NAME,
            "pid": os.getpid(),
            "fingerprint": self._fingerprint,
            "home": self.home,
            "tab_open": self.has_open_tab(),
        }
