"""Command line entry point: idea-review serve | list | show | reply | new | wait | task | recycle-ready | run-server.

Every command prints one JSON document. Successes go to stdout; failures go to stderr as
{"ok": false, "error": {...}}. Exit codes: 0 success, 1 failure, 2 usage error, 3 wait timeout.
"""

import argparse
import json
import os
import signal
import sqlite3
import sys
import time
import webbrowser

from .errors import ReviewError
from .files import read_review_file, real_root, resolve_review_path
from .server import claudec_present, read_recycle, run_server, write_recycle
from .service import ReviewService, list_threads_in_all_files, wait_in_all_files
from .shared_server import ensure_server, page_address, register_page, server_health, server_port, state_home
from .store import TASK_STATES, ReviewStore

EXIT_FAILURE = 1
EXIT_USAGE = 2
EXIT_TIMEOUT = 3
DEFAULT_WAIT_SECONDS = 60
SERVER_CHECK_SECONDS = 2

USAGE_HINT = """\
Agent commands (run from the review root, or pass --root; FILE is relative to the root):
  idea-review list [--file FILE] [--status pending|open|resolved|all] threads awaiting the agent (default: pending); every file when --file is omitted
  idea-review show --file FILE THREAD_ID                              quote, position and full discussion
  idea-review reply --file FILE THREAD_ID MESSAGE                     answer a thread as the agent
  idea-review new FILE L1 L2 MESSAGE                                  start a thread on lines L1-L2 (inclusive, 1-based)
  idea-review task add --file FILE TEXT                               add an open task to the page's task list
  idea-review task set --file FILE ID open|done|needs_input           change a task's state
  idea-review task edit --file FILE ID TEXT                           change a task's text
  idea-review task list --file FILE                                   every task, in order
  idea-review recycle-ready --file FILE                               tell the page the handover is written and the session may end
  idea-review wait [--file FILE] [--after CURSOR] [--timeout SECONDS|none] block until the human sends, commits or stops; every file when --file is omitted
Every file under the root is reachable in the browser at its own path after the page id (for example /s/<id>/sources/s1.md).
Press Ctrl-C to end this command; the shared server keeps running and the review session only ends when the human presses Stop.
"""


class JsonArgumentParser(argparse.ArgumentParser):
    """An argument parser whose usage errors are reported as JSON."""

    def error(self, message):
        print(json.dumps({"ok": False, "error": {"code": "usage", "message": message}}), file=sys.stderr)
        sys.exit(EXIT_USAGE)


def _emit(payload, stream=None):
    print(json.dumps(payload), file=stream or sys.stdout, flush=True)


def _parse_wait_timeout(text):
    """Seconds as a float, or None for the word "none" (wait without a time limit)."""
    if text.strip().lower() == "none":
        return None
    try:
        return float(text)
    except ValueError:
        raise ReviewError("bad_timeout", "Timeout must be a number of seconds or 'none'")


def _build_parser():
    parser = JsonArgumentParser(prog="idea-review", description="Review Markdown files in a local browser, one shared server for every folder, one database per file.")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=JsonArgumentParser)

    def add_command(name, help_text):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("--root", default=os.getcwd(), help="review root (default: current directory)")
        return sub

    serve = add_command("serve", "serve the review browser for FILE")
    serve.add_argument("file")
    serve.add_argument("--resume", action="store_true", help="reactivate a stopped session")
    serve.add_argument("--transcript", default=None, help="Claude Code session log (JSONL) to show beside the page")
    serve.add_argument("--open", action="store_true", dest="open_browser", help="open the URL in a browser when no review tab is open")

    commands.add_parser("run-server", help="run the shared server (serve starts it by itself)")

    def add_file_option(sub, required=True):
        sub.add_argument("--file", required=required, help="reviewed file, relative to --root")

    listing = add_command("list", "list threads awaiting the agent")
    add_file_option(listing, required=False)
    listing.description = "Without --file, lists the threads of every reviewed file under --root."
    listing.add_argument("--status", choices=["pending", "open", "resolved", "all"], default="pending")

    show = add_command("show", "show one thread")
    add_file_option(show)
    show.add_argument("thread_id", type=int)

    reply = add_command("reply", "reply to a thread as the agent")
    add_file_option(reply)
    reply.add_argument("thread_id", type=int)
    reply.add_argument("message")

    new = add_command("new", "start a thread on a line range")
    new.add_argument("file")
    new.add_argument("first_line", type=int, metavar="L1")
    new.add_argument("last_line", type=int, metavar="L2")
    new.add_argument("message")

    task = add_command("task", "keep the task list shown beside the page")
    task_actions = task.add_subparsers(dest="task_command", required=True, parser_class=JsonArgumentParser)

    def add_task_action(name, help_text):
        sub = task_actions.add_parser(name, help=help_text)
        sub.add_argument("--root", default=argparse.SUPPRESS, help="review root (default: current directory)")
        add_file_option(sub)
        return sub

    task_add = add_task_action("add", "add an open task")
    task_add.add_argument("text")
    task_set = add_task_action("set", "set a task's state")
    task_set.add_argument("task_id", type=int, metavar="ID")
    task_set.add_argument("state", choices=TASK_STATES)
    task_edit = add_task_action("edit", "change a task's text")
    task_edit.add_argument("task_id", type=int, metavar="ID")
    task_edit.add_argument("text")
    add_task_action("list", "list every task")

    recycle_ready = add_command("recycle-ready", "mark the requested session handover as done")
    add_file_option(recycle_ready)

    wait = add_command("wait", "wait for send, commit or stop events")
    add_file_option(wait, required=False)
    wait.add_argument("--after", default=None,
                      help="cursor returned by an earlier wait; replays every event after it "
                           "(an event id with --file, the returned cursor text without)")
    wait.add_argument("--timeout", default=str(DEFAULT_WAIT_SECONDS),
                      help="seconds to wait (0-3600), or 'none' to wait with no time limit")
    return parser


def _raise_interrupt(signal_number, frame):
    raise KeyboardInterrupt()


def _keep_server_running(home, port):
    """Until interrupted, start the shared server again whenever nothing answers on its port."""
    last_warning = None
    while True:
        time.sleep(SERVER_CHECK_SECONDS)
        try:
            if server_health(home, port) is None:
                ensure_server(home, port, replace_outdated=False)
            last_warning = None
        except (ReviewError, OSError) as error:
            if str(error) != last_warning:
                last_warning = str(error)
                print("warning: %s" % error, file=sys.stderr, flush=True)


def _run_serve(args):
    root = real_root(args.root)
    port = server_port()
    relative = resolve_review_path(root, args.file)
    store = ReviewStore(root, relative)
    if os.path.exists(store.path):
        content, sha = None, None
        try:
            content, sha = read_review_file(root, relative)
        except ReviewError as error:
            print("warning: %s" % error.message, file=sys.stderr)
    else:
        content, sha = read_review_file(root, relative)
    session, created = store.open_session(content, sha, args.resume)
    home = state_home()
    transcript = os.path.abspath(args.transcript) if args.transcript else None
    page_id, registration_lock = register_page(home, root, relative, transcript)
    with registration_lock:
        report = ensure_server(home, port, replace_outdated=True)
        url = "http://127.0.0.1:%d%s" % (port, page_address(page_id, relative))
        signal.signal(signal.SIGTERM, _raise_interrupt)
        try:
            _emit(
                {
                    "ok": True,
                    "type": "serving",
                    "url": url,
                    "file": relative,
                    "root": root,
                    "session": session["state"],
                    "created": created,
                }
            )
            print("Reviewing %s at %s" % (relative, url), file=sys.stderr)
            if session["state"] == "stopped":
                print("This session was stopped; add --resume to accept changes again.", file=sys.stderr)
            print(USAGE_HINT, file=sys.stderr, flush=True)
            if args.open_browser and not report["tab_open"]:
                webbrowser.open(url)
            _keep_server_running(home, port)
        except KeyboardInterrupt:
            print("Ended; the shared server and the review session are unchanged.", file=sys.stderr)
    return 0


def _parse_file_cursor(text):
    """The event id given to --after for a single file, or None."""
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        raise ReviewError("bad_cursor", "With --file, --after must be an event id")


def _run_all_files(args):
    if args.command == "list":
        _emit({"ok": True, **list_threads_in_all_files(args.root, args.status)})
        return 0
    result = wait_in_all_files(args.root, args.after, _parse_wait_timeout(args.timeout))
    _emit({"ok": True, **result})
    return EXIT_TIMEOUT if result["status"] == "timeout" else 0


def _run_task(service, args):
    if args.task_command == "add":
        return service.agent_add_task(args.text)
    if args.task_command == "set":
        return service.agent_set_task_state(args.task_id, args.state)
    if args.task_command == "edit":
        return service.agent_edit_task(args.task_id, args.text)
    return service.list_tasks()


def _run_recycle_ready(service, args):
    root = real_root(args.root)
    service.store.session()
    recorded = read_recycle(root)
    if recorded is None:
        raise ReviewError("no_recycle_request", "No handover has been requested")
    write_recycle(root, "ready", recorded["session_id"], recorded["at"])
    return {"session_id": recorded["session_id"], "claudec": claudec_present(root)}


def _run(args):
    if args.command == "serve":
        return _run_serve(args)
    if args.command == "run-server":
        run_server(state_home(), server_port())
        return 0
    if args.command in ("list", "wait") and args.file is None:
        return _run_all_files(args)
    service = ReviewService(args.root, resolve_review_path(args.root, args.file))
    if args.command == "list":
        result = service.list_threads(args.status)
    elif args.command == "show":
        result = service.show_thread(args.thread_id)
    elif args.command == "reply":
        result = service.agent_reply(args.thread_id, args.message)
    elif args.command == "new":
        result = service.agent_new_thread(args.first_line, args.last_line, args.message)
    elif args.command == "task":
        result = _run_task(service, args)
    elif args.command == "recycle-ready":
        result = _run_recycle_ready(service, args)
    else:
        result = service.wait(_parse_file_cursor(args.after), _parse_wait_timeout(args.timeout))
        _emit({"ok": True, **result})
        return EXIT_TIMEOUT if result["status"] == "timeout" else 0
    _emit({"ok": True, **result})
    return 0


def main(argv=None):
    args = _build_parser().parse_args(argv)
    try:
        return _run(args)
    except ReviewError as error:
        _emit({"ok": False, "error": error.as_dict()}, sys.stderr)
        return EXIT_FAILURE
    except sqlite3.Error as error:
        _emit({"ok": False, "error": {"code": "database_error", "message": str(error)}}, sys.stderr)
        return EXIT_FAILURE
    except OSError as error:
        _emit({"ok": False, "error": {"code": "os_error", "message": str(error)}}, sys.stderr)
        return EXIT_FAILURE
