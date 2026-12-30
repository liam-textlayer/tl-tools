"""The HTTP server and the command line, exercised for real."""

import http.client
import http.server
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from unittest import mock

from idea_review import server as review_server
from idea_review import shared_server
from idea_review.files import read_review_file
from idea_review.store import ReviewStore

from .support import INITIAL_TEXT, LAUNCHER, ReviewTestCase, ServeTestCase


class HttpTests(ReviewTestCase):
    def setUp(self):
        super().setUp()
        self.server = self.start_server()
        self.port = self.server.server_address[1]

    def request(self, method, path, body=None, headers=None, host=None):
        if method == "POST" and "?" not in path:
            path += "?doc=" + self.file_name
        path = self.scoped(path)
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        merged = {"Host": host or "127.0.0.1:%d" % self.port}
        merged.update(headers or {})
        raw = None
        if body is not None:
            raw = body if isinstance(body, bytes) else json.dumps(body).encode()
            merged.setdefault("Content-Type", "application/json")
        connection.request(method, path, body=raw, headers=merged)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, response.getheaders(), data

    def scoped(self, path):
        """The address of a document, page API or sibling file path under the page id; server-wide paths are unchanged."""
        server_wide = ("/_idea-review/app.js", "/_idea-review/markdown.js", "/_idea-review/segments.js",
                       "/_idea-review/style.css", "/_idea-review/vendor/")
        if path == "/" or path.startswith(server_wide):
            return path
        return "/s/%s%s" % (self.server.page_id, path)

    def post(self, path, body):
        origin = {"Origin": "http://127.0.0.1:%d" % self.port}
        status, _, data = self.request("POST", path, body, origin)
        return status, json.loads(data)

    def test_static_pages_and_headers(self):
        for path in ("/doc.md", "/_idea-review/app.js", "/_idea-review/vendor/markdown-lib.js", "/_idea-review/markdown.js", "/_idea-review/segments.js", "/_idea-review/style.css"):
            status, headers, data = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertTrue(data)
        names = {name.lower() for name, _ in headers}
        self.assertIn("content-security-policy", names)
        self.assertNotIn("access-control-allow-origin", names)
        self.assertEqual(self.request("GET", "/../store.py")[0], 404)
        self.assertEqual(self.request("GET", "/_idea-review/api/nothing")[0], 404)

    def test_katex_files_are_served_with_their_content_types(self):
        status, headers, data = self.request("GET", "/_idea-review/vendor/katex/katex.min.css")
        self.assertEqual(status, 200)
        self.assertEqual(dict(headers)["Content-Type"], "text/css; charset=utf-8")
        self.assertIn(b".katex", data)
        status, headers, data = self.request("GET", "/_idea-review/vendor/katex/fonts/KaTeX_Main-Regular.woff2")
        self.assertEqual(status, 200)
        self.assertEqual(dict(headers)["Content-Type"], "font/woff2")
        self.assertTrue(data)

    def test_katex_route_rejects_traversal_and_unknown_files(self):
        for path in (
            "/_idea-review/vendor/katex/../markdown-lib.js",
            "/_idea-review/vendor/katex/../../server.py",
            "/_idea-review/vendor/katex/fonts/../../../../server.css",
            "/_idea-review/vendor/katex/%2e%2e/%2e%2e/server.py",
            "/_idea-review/vendor/katex/..%2f..%2fstyle.css",
            "/_idea-review/vendor/katex//etc/hosts.css",
            "/_idea-review/vendor/katex/LICENSE",
            "/_idea-review/vendor/katex/missing.css",
            "/_idea-review/vendor/katex/fonts",
        ):
            self.assertEqual(self.request("GET", path)[0], 404, path)

    def test_bundled_fonts_are_served_with_their_content_types(self):
        status, headers, data = self.request("GET", "/_idea-review/vendor/fonts/inter-latin-wght-normal.woff2")
        self.assertEqual(status, 200)
        self.assertEqual(dict(headers)["Content-Type"], "font/woff2")
        self.assertTrue(data)
        status, headers, data = self.request("GET", "/_idea-review/vendor/fonts/Inter-OFL.txt")
        self.assertEqual(status, 200)
        self.assertEqual(dict(headers)["Content-Type"], "text/plain; charset=utf-8")
        self.assertIn(b"SIL Open Font License", data)

    def test_font_route_rejects_traversal_and_unknown_files(self):
        for path in (
            "/_idea-review/vendor/fonts/../markdown-lib.js",
            "/_idea-review/vendor/fonts/../../server.py",
            "/_idea-review/vendor/fonts/%2e%2e/%2e%2e/server.py",
            "/_idea-review/vendor/fonts/..%2f..%2fstyle.css",
            "/_idea-review/vendor/fonts//etc/hosts.txt",
            "/_idea-review/vendor/fonts/missing.woff2",
            "/_idea-review/vendor/fonts/",
        ):
            self.assertEqual(self.request("GET", path)[0], 404, path)

    def test_content_security_policy_allows_own_fonts_and_inline_styles(self):
        _, headers, _ = self.request("GET", "/doc.md")
        policy = dict(headers)["Content-Security-Policy"]
        self.assertIn("font-src 'self'", policy)
        self.assertIn("style-src 'self' 'unsafe-inline'", policy)
        self.assertIn("default-src 'none'", policy)

    def write_sibling(self, relative_path, text):
        full_path = os.path.join(self.root, relative_path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def test_sibling_html_is_served_with_framing_headers(self):
        self.write_sibling("viz/a.html", "<script>document.title = 'x'</script>")
        status, headers, data = self.request("GET", "/_idea-review/files/viz/a.html?doc=doc.md")
        self.assertEqual(status, 200)
        self.assertIn(b"<script>", data)
        header_map = dict(headers)
        self.assertEqual(header_map["Content-Type"], "text/html; charset=utf-8")
        policy = header_map["Content-Security-Policy"]
        for directive in ("script-src 'unsafe-inline'", "style-src 'unsafe-inline'", "img-src data:", "frame-ancestors 'self'"):
            self.assertIn(directive, policy)
        self.assertNotIn("X-Frame-Options", header_map)
        self.assertIn("frame-src 'self'", dict(self.request("GET", "/doc.md")[1])["Content-Security-Policy"])

    def test_files_route_refuses_paths_outside_the_document_folder(self):
        self.write_sibling("sub/doc.md", "# Nested\n")
        outside = os.path.join(os.path.dirname(self.root), "outside-" + os.path.basename(self.root) + ".txt")
        with open(outside, "w") as handle:
            handle.write("secret")
        self.addCleanup(os.remove, outside)
        os.symlink(outside, os.path.join(self.root, "escape.txt"))
        for path in (
            "/_idea-review/files/../outside.txt?doc=doc.md",
            "/_idea-review/files/%2e%2e/%2e%2e/etc/hosts?doc=doc.md",
            "/_idea-review/files/..%2fstore.py?doc=doc.md",
            "/_idea-review/files//etc/hosts?doc=doc.md",
            "/_idea-review/files/escape.txt?doc=doc.md",
            "/_idea-review/files/missing.html?doc=doc.md",
            "/_idea-review/files/?doc=doc.md",
            "/_idea-review/files/%00?doc=doc.md",
            "/_idea-review/files/.idea-review/threads.db?doc=doc.md",
        ):
            self.assertEqual(self.request("GET", path)[0], 404, path)

    def test_files_route_follows_the_reviewed_document_folder(self):
        self.write_sibling("sub/doc.md", "# Nested\n")
        self.write_sibling("sub/page.html", "<p>in</p>")
        self.write_sibling("top.html", "<p>top</p>")
        self.assertEqual(self.request("GET", "/_idea-review/files/page.html?doc=sub/doc.md")[0], 200)
        self.assertEqual(self.request("GET", "/_idea-review/files/../top.html?doc=sub/doc.md")[0], 404)

    def test_one_server_reviews_every_document_under_the_root(self):
        self.write_sibling("a.md", "# A\n\nText of a.\n")
        self.write_sibling("sources/b.md", "# B\n\nText of b.\n")
        self.file_name = "a.md"
        self.open_session()
        page_id = self.join(self.server)
        self.assertEqual(self.request("GET", "/sources/b.md")[0], 200)
        self.assertIn(b'id="show-changes"', self.request("GET", "/sources/b.md")[2])
        status, headers, _ = self.request("GET", "/")
        self.assertEqual((status, dict(headers)["Location"]), (302, "/s/%s/a.md" % page_id))
        a_threads_before = self.cli_for("a.md", "list", "--status", "all")[1]["threads"]
        cursor = self.cli_all_files("wait", "--timeout", "0")[1]["cursor"]
        self.assertEqual(self.post("/_idea-review/api/threads?doc=sources/b.md",
                                   {"start": 3, "end": 4, "quote": "B", "body": "on b"})[0], 200)
        self.assertEqual(self.post("/_idea-review/api/send?doc=sources/b.md", {})[0], 200)
        code, listing = self.cli_all_files("list")
        self.assertEqual(code, 0)
        self.assertEqual([(t["file"], t["id"]) for t in listing["threads"]], [("sources/b.md", 1)])
        self.assertEqual(listing["sessions"], {"a.md": "active", "doc.md": "active", "sources/b.md": "active"})
        code, waited = self.cli_all_files("wait", "--after", cursor, "--timeout", "5")
        self.assertEqual(code, 0)
        self.assertEqual([(e["file"], e["type"]) for e in waited["events"]], [("sources/b.md", "send")])
        self.assertEqual(self.cli_all_files("wait", "--after", waited["cursor"], "--timeout", "0")[0], 3)
        self.assertEqual(self.cli_for("sources/b.md", "list")[1]["threads"][0]["file"], "sources/b.md")
        self.assertEqual(self.cli_for("sources/b.md", "show", "1")[1]["file"], "sources/b.md")
        self.assertEqual(self.cli_for("sources/b.md", "reply", "1", "answer b")[0], 0)
        self.assertEqual(self.cli_for("sources/b.md", "show", "1")[1]["thread"]["messages"][-1]["body"], "answer b")
        self.assertEqual(self.cli_for("a.md", "list", "--status", "all")[1]["threads"], a_threads_before)
        self.assertEqual(self.cli_for("a.md", "wait", "--timeout", "0")[1]["events"], [])
        self.assertEqual(self.cli_all_files("wait", "--after", "3", "--timeout", "0")[1]["error"]["code"], "bad_cursor")

    def test_document_routes_refuse_escapes_and_non_documents(self):
        self.write_sibling("notes.txt", "text")
        outside = os.path.join(os.path.dirname(self.root), "outside-" + os.path.basename(self.root) + ".md")
        with open(outside, "w") as handle:
            handle.write("# Secret\n")
        self.addCleanup(os.remove, outside)
        os.symlink(outside, os.path.join(self.root, "link.md"))
        outside_name = os.path.basename(outside)
        for path, expected in (
            ("/../" + outside_name, 403),
            ("/%2e%2e/" + outside_name, 403),
            ("/sub/../../" + outside_name, 403),
            ("/link.md", 403),
            ("/.idea-review/doc.md.db", 404),
            ("/missing.md", 404),
            ("/notes.txt", 404),
            ("//etc/hosts.md", 404),
            ("/_idea-review/doc.md", 404),
        ):
            self.assertEqual(self.request("GET", path)[0], expected, path)
        self.assertEqual(self.request("GET", "/_idea-review/api/state?doc=../" + outside_name)[0], 403)
        self.assertEqual(self.request("GET", "/_idea-review/api/state?doc=notes.txt")[0], 404)

    def test_page_offers_show_changes_and_rendered_document(self):
        _, _, page = self.request("GET", "/doc.md")
        self.assertIn(b'id="show-changes"', page)
        self.assertIn(b"/_idea-review/markdown.js", page)
        self.assertLess(page.index(b"/_idea-review/vendor/markdown-lib.js"), page.index(b"/_idea-review/markdown.js"))

    def test_browser_selection_after_astral_characters_keeps_exact_quote(self):
        self.write_file("# \U0001F600 Title\n\nWord \U0001F600 **bold** tail.\n")
        text = self.read_file_text().decode("utf-8")
        units = text.encode("utf-16-le")
        start = len(text[: text.index("bold")].encode("utf-16-le")) // 2
        self.assertEqual(units[2 * start : 2 * (start + 4)].decode("utf-16-le"), "bold")
        status, payload = self.post("/_idea-review/api/threads", {"start": start, "end": start + 4, "quote": "bold", "body": "why?"})
        self.assertEqual((status, payload["ok"]), (200, True))
        state = json.loads(self.request("GET", "/_idea-review/api/state?doc=" + self.file_name)[2])
        thread = state["threads"][0]
        self.assertEqual(thread["quote"], "bold")
        self.assertEqual((thread["position"]["start"], thread["position"]["end"]), (start, start + 4))

    def test_host_and_origin_restrictions(self):
        self.assertEqual(self.request("GET", "/_idea-review/api/state?doc=" + self.file_name, host="evil.example:%d" % self.port)[0], 403)
        self.assertEqual(self.request("POST", "/_idea-review/api/send", {}, {})[0], 403)
        self.assertEqual(self.request("POST", "/_idea-review/api/send", {}, {"Origin": "http://evil.example"})[0], 403)
        bad_site = {"Origin": "http://127.0.0.1:%d" % self.port, "Sec-Fetch-Site": "cross-site"}
        self.assertEqual(self.request("POST", "/_idea-review/api/send", {}, bad_site)[0], 403)
        self.assertEqual(self.request("PUT", "/_idea-review/api/send", {}, {})[0], 405)
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_body_validation(self):
        origin = {"Origin": "http://127.0.0.1:%d" % self.port}
        status, _, _ = self.request("POST", "/_idea-review/api/send", b"{}", dict(origin, **{"Content-Type": "text/plain"}))
        self.assertEqual(status, 415)
        self.assertEqual(self.request("POST", "/_idea-review/api/send", b"{not json", origin)[0], 400)
        self.assertEqual(self.post("/_idea-review/api/threads", {"start": 0})[0], 400)
        self.assertEqual(self.post("/_idea-review/api/threads", {"start": True, "end": 1, "quote": "x", "body": "y"})[0], 400)
        self.assertEqual(self.post("/_idea-review/api/send", {"extra": 1})[0], 400)
        big = {"Origin": origin["Origin"], "Content-Type": "application/json", "Content-Length": "999999999"}
        self.assertEqual(self.request("POST", "/_idea-review/api/send", b"", big)[0], 413)

    def test_manual_name_round_trip_through_page_data_and_cli(self):
        self.assertIsNone(self.cli("list")[1]["name"])
        status, result = self.post("/_idea-review/api/name", {"name": "  My review  "})
        self.assertEqual((status, result["name"]), (200, "My review"))
        _, _, data = self.request("GET", "/_idea-review/api/state?doc=" + self.file_name)
        self.assertEqual(json.loads(data)["session"]["name"], "My review")
        self.assertEqual(self.cli("list")[1]["name"], "My review")
        self.assertEqual(self.cli_all_files("list")[1]["names"], {self.file_name: "My review"})
        status, result = self.post("/_idea-review/api/name", {"name": ""})
        self.assertEqual((status, result["name"]), (200, None))
        _, _, data = self.request("GET", "/_idea-review/api/state?doc=" + self.file_name)
        self.assertIsNone(json.loads(data)["session"]["name"])
        self.assertEqual(self.post("/_idea-review/api/name", {"name": "x" * 201})[0], 400)
        self.assertEqual(self.post("/_idea-review/api/name", {})[0], 400)
        self.assertEqual(self.read_file_text(), b"# Title\n\nFirst paragraph here.\n\nSecond paragraph here.\n")

    def test_human_clears_tasks_through_the_api(self):
        for text in ("one", "two", "three"):
            self.service.agent_add_task(text)
        self.service.agent_set_task_state(1, "done")
        self.service.agent_set_task_state(2, "done")
        self.assertEqual(self.post("/_idea-review/api/tasks/2/clear", {})[0], 200)
        _, _, data = self.request("GET", "/_idea-review/api/state?doc=" + self.file_name)
        self.assertEqual([t["text"] for t in json.loads(data)["tasks"]], ["one", "three"])
        status, result = self.post("/_idea-review/api/tasks/clear-done", {})
        self.assertEqual((status, result["cleared"]), (200, 1))
        _, _, data = self.request("GET", "/_idea-review/api/state?doc=" + self.file_name)
        self.assertEqual([t["text"] for t in json.loads(data)["tasks"]], ["three"])
        self.assertEqual(self.post("/_idea-review/api/tasks/99/clear", {})[0], 404)
        self.assertEqual(self.post("/_idea-review/api/tasks/3/clear", {"x": 1})[0], 400)

    def test_full_review_round_trip_and_stop(self):
        status, payload = self.post("/_idea-review/api/threads", {"start": 0, "end": 7, "quote": "# Title", "body": "Rename?"})
        self.assertEqual(status, 200)
        _, _, data = self.request("GET", "/_idea-review/api/state?doc=" + self.file_name)
        state = json.loads(data)
        self.assertEqual(state["draft_count"], 1)
        self.assertEqual(state["threads"][0]["position"]["start"], 0)
        self.assertEqual(self.cli("list")[1]["threads"], [])
        self.assertEqual(self.post("/_idea-review/api/send", {})[0], 200)
        self.assertEqual(len(self.cli("list")[1]["threads"]), 1)
        self.assertEqual(self.post("/_idea-review/api/send", {})[0], 409)
        self.assertEqual(self.post("/_idea-review/api/threads/1/resolve", {})[0], 200)
        self.assertEqual(self.post("/_idea-review/api/threads/1/reopen", {})[0], 200)
        _, _, data = self.request("GET", "/_idea-review/api/state?doc=doc.md&since=" + state["token"])
        self.assertTrue(json.loads(data)["token"] != state["token"])
        self.assertEqual(self.post("/_idea-review/api/commit", {"sha": "bad"})[0], 409)
        sha = json.loads(self.request("GET", "/_idea-review/api/state?doc=" + self.file_name)[2])["file"]["sha"]
        self.assertEqual(self.post("/_idea-review/api/commit", {"sha": sha})[0], 200)
        self.assertEqual(self.post("/_idea-review/api/stop", {})[0], 200)
        status, payload = self.post("/_idea-review/api/threads/1/messages", {"body": "late"})
        self.assertEqual((status, payload["error"]["code"]), (409, "session_stopped"))
        self.assertEqual(self.post("/_idea-review/api/send", {})[1]["error"]["code"], "session_stopped")
        unchanged = json.loads(self.request("GET", "/_idea-review/api/state?doc=doc.md&since=" + json.loads(self.request("GET", "/_idea-review/api/state?doc=" + self.file_name)[2])["token"])[2])
        self.assertTrue(unchanged["unchanged"])

    def test_general_thread_round_trip(self):
        self.assertEqual(self.post("/_idea-review/api/general-threads", {"body": "  "})[0], 400)
        self.assertEqual(self.post("/_idea-review/api/general-threads", {"body": "x", "quote": "y"})[0], 400)
        status, payload = self.post("/_idea-review/api/general-threads", {"body": "Overall, looks good"})
        self.assertEqual((status, payload["thread_id"]), (200, 1))
        state = json.loads(self.request("GET", "/_idea-review/api/state?doc=" + self.file_name)[2])
        self.assertEqual(state["draft_count"], 1)
        self.assertTrue(state["threads"][0]["general"])
        self.assertIsNone(state["threads"][0]["quote"])
        self.assertEqual(self.cli("list")[1]["threads"], [])
        event = self.post("/_idea-review/api/send", {})[1]["event"]
        self.assertEqual((event["payload"]["messages"][0]["quote"], event["payload"]["messages"][0]["general"]), (None, True))
        code, result = self.cli("list", "--status", "pending")
        listed = result["threads"][0]
        self.assertEqual((listed["general"], listed["quote_preview"], listed["position"]["state"]), (True, None, "general"))
        self.assertEqual(listed["position"]["start_line"], None)
        thread = self.cli("show", "1")[1]["thread"]
        self.assertEqual((thread["general"], thread["quote"]), (True, None))
        self.assertEqual(self.cli("reply", "1", "Thanks")[0], 0)
        self.assertEqual(self.cli("list", "--status", "pending")[1]["threads"], [])
        self.assertEqual(self.post("/_idea-review/api/threads/1/messages", {"body": "more"})[0], 200)
        self.assertEqual(len(self.cli("list", "--status", "pending")[1]["threads"]), 0)
        self.assertEqual(self.post("/_idea-review/api/threads/1/resolve", {})[0], 200)
        self.assertEqual(self.cli("list", "--status", "resolved")[1]["threads"][0]["id"], 1)

    def test_anchored_threads_are_not_general(self):
        self.post("/_idea-review/api/threads", {"start": 0, "end": 7, "quote": "# Title", "body": "Rename?"})
        self.post("/_idea-review/api/send", {})
        listed = self.cli("list")[1]["threads"][0]
        self.assertEqual((listed["general"], listed["quote_preview"]), (False, "# Title"))


class CliTests(ReviewTestCase):
    def test_commands_end_to_end(self):
        code, result = self.cli("new", "doc.md", "3", "3", "Please check")
        self.assertEqual((code, result["thread_id"]), (0, 1))
        code, result = self.cli("list", "--status", "open")
        self.assertEqual(self.cli("list")[1]["threads"], [])
        self.assertEqual(result["threads"][0]["created_by"], "agent")
        code, result = self.cli("show", "1")
        self.assertEqual(result["thread"]["quote"], "First paragraph here.")
        self.assertEqual(self.cli("reply", "1", "Answer")[0], 0)
        code, result = self.cli("show", "99")
        self.assertEqual((code, result["error"]["code"]), (1, "not_found"))
        self.assertEqual(self.cli("new", "doc.md", "9", "9", "x")[1]["error"]["code"], "bad_lines")
        self.assertEqual(self.cli("new", "../x.md", "1", "1", "x")[1]["error"]["code"], "outside_root")
        code, result = self.cli("wait", "--timeout", "0.3")
        self.assertEqual((code, result["status"], result["file"]), (3, "timeout", "doc.md"))
        code, result = self.cli("list", "--status", "bogus")
        self.assertEqual(code, 2)

    def test_task_commands_round_trip(self):
        def task(*arguments):
            return self.cli("task", *arguments, "--file", self.file_name)

        code, added = task("add", "write the **code**")
        self.assertEqual((code, added["task_id"], added["task"]["state"]), (0, 1, "open"))
        task("add", "second")
        code, result = task("set", "1", "needs_input")
        self.assertEqual((code, result["task"]["state"]), (0, "needs_input"))
        code, result = task("edit", "2", "second, reworded")
        self.assertEqual((code, result["task"]["text"]), (0, "second, reworded"))
        code, listed = task("list")
        self.assertEqual(code, 0)
        self.assertEqual([(t["id"], t["text"], t["state"]) for t in listed["tasks"]],
                         [(1, "write the **code**", "needs_input"), (2, "second, reworded", "open")])
        code, error = task("set", "1", "finished")
        self.assertEqual(code, 2)
        code, error = task("set", "9", "done")
        self.assertEqual((code, error["error"]["code"]), (1, "not_found"))
        code, error = task("add", "   ")
        self.assertEqual((code, error["error"]["code"]), (1, "bad_task"))

    def test_file_option_needs_an_existing_review(self):
        self.write_file_named("fresh.md", "# Fresh\n")
        code, result = self.cli_for("fresh.md", "list")
        self.assertEqual((code, result["error"]["code"]), (1, "no_session"))
        self.assertIn("fresh.md", result["error"]["message"])
        self.assertFalse(os.path.exists(os.path.join(self.root, ".idea-review", "fresh.md.db")))

    def test_two_files_in_one_root_stay_separate_through_the_cli(self):
        self.write_file_named("other.md", "# Other\n\nText.\n")
        self.assertEqual(self.cli("new", "doc.md", "3", "3", "on doc")[0], 0)
        code, _ = self.cli_for("other.md", "list")
        self.assertEqual(code, 1)
        content, sha = read_review_file(self.root, "other.md")
        ReviewStore(self.root, "other.md").open_session(content, sha, False)
        self.assertEqual(self.cli("new", "other.md", "3", "3", "on other")[0], 0)
        self.assertEqual(self.cli_for("other.md", "reply", "1", "answer other")[0], 0)
        self.assertEqual(self.cli_for("doc.md", "show", "1")[1]["thread"]["messages"][-1]["body"], "on doc")
        other = self.cli_for("other.md", "show", "1")[1]["thread"]["messages"]
        self.assertEqual([m["body"] for m in other], ["on other", "answer other"])

    def test_wait_blocks_until_send_then_stop_releases(self):
        process = subprocess.Popen(
            [sys.executable, "-I", self.cli_launcher(), "wait", "--timeout", "30", "--file", "doc.md", "--root", self.root],
            stdout=subprocess.PIPE, text=True,
        )
        self.addCleanup(process.kill)
        time.sleep(0.6)
        self.service.human_new_thread(0, 7, "# Title", "Hello")
        self.service.send()
        output, _ = process.communicate(timeout=10)
        events = json.loads(output)["events"]
        self.assertEqual(events[0]["payload"]["messages"][0]["body"], "Hello")
        self.assertEqual(json.loads(output)["file"], "doc.md")
        cursor = str(json.loads(output)["cursor"])
        process = subprocess.Popen(
            [sys.executable, "-I", self.cli_launcher(), "wait", "--after", cursor, "--timeout", "30", "--file", "doc.md", "--root", self.root],
            stdout=subprocess.PIPE, text=True,
        )
        self.addCleanup(process.kill)
        time.sleep(0.6)
        threading.Thread(target=self.service.stop).start()
        output, _ = process.communicate(timeout=10)
        self.assertEqual(json.loads(output)["events"][0]["type"], "stop")

    def test_wait_timeout_none_blocks_until_send(self):
        code, result = self.cli("wait", "--timeout", "abc")
        self.assertEqual((code, result["error"]["code"]), (1, "bad_timeout"))
        process = subprocess.Popen(
            [sys.executable, "-I", self.cli_launcher(), "wait", "--timeout", "none", "--file", "doc.md", "--root", self.root],
            stdout=subprocess.PIPE, text=True,
        )
        self.addCleanup(process.kill)
        time.sleep(2)
        self.assertIsNone(process.poll())
        self.service.human_new_thread(0, 7, "# Title", "Hello")
        self.service.send()
        output, _ = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0)
        events = json.loads(output)["events"]
        self.assertEqual(events[0]["payload"]["messages"][0]["body"], "Hello")

    def write_file_named(self, name, text):
        with open(os.path.join(self.root, name), "w", encoding="utf-8") as handle:
            handle.write(text)

    @staticmethod
    def cli_launcher():
        from .support import LAUNCHER
        return LAUNCHER


class PageTests(ReviewTestCase):
    """Page ids, the page list and open tab tracking on an in-process server."""

    def setUp(self):
        super().setUp()
        self.server = self.start_server()
        self.port = self.server.server_address[1]

    def request(self, method, path, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Origin": "http://127.0.0.1:%d" % self.port, "Content-Type": "application/json"}
        connection.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, data

    def listed(self):
        return {(page["folder"], page["file"]): page for page in json.loads(self.request("GET", "/_idea-review/api/pages")[1])["pages"]}

    def test_unknown_ids_and_addresses_without_an_id_are_not_found(self):
        for path in ("/doc.md", "/s/0123456789ab/doc.md", "/s/0123456789ab/_idea-review/api/state?doc=doc.md",
                     "/s/0123456789ab/_idea-review/api/session", "/s/0123456789ab/_idea-review/files/a.html?doc=doc.md",
                     "/_idea-review/api/state?doc=doc.md", "/_idea-review/api/session"):
            self.assertEqual(self.request("GET", path)[0], 404, path)
        for path in ("/s/0123456789ab/_idea-review/api/send?doc=doc.md", "/_idea-review/api/send?doc=doc.md",
                     "/_idea-review/api/pages"):
            self.assertEqual(self.request("POST", path, {})[0], 404, path)

    def test_listing_names_pages_and_flags_those_needing_input(self):
        page = self.listed()[self.root, "doc.md"]
        self.assertEqual((page["name"], page["needs_input"], page["live"]), ("Title", False, True))
        self.assertEqual(page["address"], "/s/%s/doc.md" % self.server.page_id)
        self.assertEqual(page["id"], self.server.page_id)
        self.assertGreater(page["joined"], 0)
        self.service.set_name("Chosen")
        self.service.agent_add_task("decide")
        self.service.agent_set_task_state(1, "needs_input")
        page = self.listed()[self.root, "doc.md"]
        self.assertEqual((page["name"], page["needs_input"]), ("Chosen", True))

    def test_listing_survives_bad_databases_and_missing_folders_and_creates_nothing(self):
        for name in ("never.md", "broken.md"):
            with open(os.path.join(self.root, name), "w") as handle:
                handle.write("text\n")
            self.join(self.server, name)
        with open(os.path.join(self.root, ".idea-review", "broken.md.db"), "w") as handle:
            handle.write("not a database" * 100)
        gone = os.path.join(self.root, "gone")
        os.mkdir(gone)
        gone_id, lock = shared_server.register_page(self.server.home, gone, "doc.md", None)
        lock.close()
        shutil.rmtree(gone)
        pages = self.listed()
        self.assertEqual(pages[self.root, "doc.md"]["name"], "Title")
        self.assertEqual(pages[self.root, "never.md"]["name"], "never.md")
        self.assertEqual(pages[self.root, "broken.md"]["name"], "broken.md")
        self.assertEqual((pages[gone, "doc.md"]["live"], pages[gone, "doc.md"]["needs_input"]), (False, False))
        self.assertFalse(os.path.exists(os.path.join(self.root, ".idea-review", "never.md.db")))
        self.assertFalse(os.path.exists(gone))
        self.assertEqual(self.request("GET", "/s/%s/doc.md" % gone_id)[0], 404)
        self.assertEqual(self.request("GET", "/s/%s/doc.md" % self.server.page_id)[0], 200)
        self.assertEqual(self.request("GET", "/")[0], 302)

    def test_redirect_prefers_a_live_page_and_says_when_there_are_none(self):
        self.assertEqual(self.server.default_address(), "/s/%s/doc.md" % self.server.page_id)
        other = os.path.join(self.root, "other")
        os.mkdir(other)
        other_id, lock = shared_server.register_page(self.server.home, other, "a.md", None)
        self.assertEqual(self.server.default_address(), "/s/%s/a.md" % other_id)
        lock.close()
        self.assertEqual(self.server.default_address(), "/s/%s/doc.md" % self.server.page_id)
        shutil.rmtree(os.path.join(self.server.home, "registrations"))
        status, body = self.request("GET", "/")
        self.assertEqual((status, body), (200, b"There are no review pages.\n"))

    def test_a_tab_counts_as_open_until_it_closes_or_stops_polling(self):
        api = "/s/%s/_idea-review/api/" % self.server.page_id
        self.assertFalse(self.server.health()["tab_open"])
        self.request("GET", api + "state?doc=doc.md&tab=one")
        self.assertTrue(self.server.health()["tab_open"])
        self.assertEqual(self.request("POST", api + "tab-closed", {"tab": "one"})[0], 200)
        self.assertFalse(self.server.health()["tab_open"])
        self.request("GET", api + "state?doc=doc.md&tab=one")
        self.assertTrue(self.server.health()["tab_open"])
        later = time.monotonic() + review_server.TAB_OPEN_SECONDS + 1
        with mock.patch.object(review_server.time, "monotonic", return_value=later):
            self.assertFalse(self.server.health()["tab_open"])


class SharedServerTests(ServeTestCase):
    def status_root(self):
        root = self.make_folder()
        with open(os.path.join(root, "STATUS.md"), "w", encoding="utf-8") as handle:
            handle.write(INITIAL_TEXT)
        return root

    def serve_two(self):
        roots = [self.status_root(), self.status_root()]
        return roots, [self.serve(root, "STATUS.md") for root in roots]

    def wait_command(self, root, *arguments):
        completed = subprocess.run(
            [sys.executable, "-I", LAUNCHER, "wait", "--file", "STATUS.md", "--root", root, *arguments],
            capture_output=True, text=True, timeout=30,
        )
        return completed.returncode, json.loads(completed.stdout)

    def live_by_folder(self):
        return {page["folder"]: page["live"] for page in self.pages()}

    def server_starts(self):
        with open(os.path.join(self.home, "server.log"), encoding="utf-8") as handle:
            return sum(line.startswith("Server started") for line in handle)

    def test_two_sessions_share_one_address_and_stay_separate(self):
        roots, served = self.serve_two()
        first, second = (info["url"] for _, info in served)
        origin = "http://127.0.0.1:%d" % self.port
        self.assertNotEqual(first, second)
        for url in (first, second):
            self.assertTrue(url.startswith(origin + "/s/"), url)
            self.assertEqual(self.fetch(url[len(origin):])[0], 200)
        self.assertEqual(stat.S_IMODE(os.stat(self.home).st_mode), 0o700)
        cursors = [str(self.wait_command(root, "--timeout", "0")[1]["cursor"]) for root in roots]
        api = first[len(origin):].rsplit("/", 1)[0] + "/_idea-review/api/"
        self.assertEqual(self.fetch(api + "general-threads?doc=STATUS.md", {"body": "for the first"})[0], 200)
        self.assertEqual(self.fetch(api + "send?doc=STATUS.md", {})[0], 200)
        code, waited = self.wait_command(roots[0], "--after", cursors[0], "--timeout", "5")
        self.assertEqual((code, waited["events"][0]["payload"]["messages"][0]["body"]), (0, "for the first"))
        code, waited = self.wait_command(roots[1], "--after", cursors[1], "--timeout", "1")
        self.assertEqual((code, waited["events"]), (3, []))
        status, headers, _ = self.fetch("/")
        self.assertEqual((status, origin + headers["Location"]), (302, second))

    def test_a_killed_serve_ends_only_its_own_session(self):
        roots, served = self.serve_two()
        process, info = served[0]
        server_pid = self.health()["pid"]
        process.kill()
        # End of output shows the server holds none of the command's pipes.
        process.communicate(timeout=10)
        self.assertEqual(self.live_by_folder(), {roots[0]: False, roots[1]: True})
        self.assertEqual(self.fetch(info["url"].split(str(self.port), 1)[1])[0], 200)
        self.assertEqual(self.health()["pid"], server_pid)

    def test_a_terminated_serve_leaves_the_server_and_registration(self):
        root = self.status_root()
        process, info = self.serve(root, "STATUS.md")
        self.assertFalse(os.path.exists(os.path.join(root, ".idea-review", "port")))
        process.terminate()
        self.assertEqual(process.wait(10), 0)
        self.assertEqual(self.live_by_folder(), {root: False})
        again, rejoined = self.serve(root, "STATUS.md")
        self.assertEqual((rejoined["url"], rejoined["created"]), (info["url"], False))
        self.assertEqual(self.live_by_folder(), {root: True})

    def test_a_killed_server_is_started_again_with_both_sessions(self):
        roots, _ = self.serve_two()
        before = self.health()["pid"]
        os.kill(before, signal.SIGKILL)
        self.wait_for(lambda: (self.health() or {}).get("pid") not in (None, before))
        self.assertEqual(self.live_by_folder(), {roots[0]: True, roots[1]: True})

    def test_commands_started_together_start_one_server(self):
        roots = [self.status_root() for _ in range(4)]
        processes = [self.start_serve(root, "STATUS.md") for root in roots]
        for process in processes:
            self.serving_line(process)
        self.assertEqual(self.server_starts(), 1)
        self.assertEqual(len(self.pages()), 4)

    def test_a_foreign_program_on_the_port_is_an_error(self):
        class Foreign(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "5")
                self.end_headers()
                self.wfile.write(b"hello")

        foreign = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), Foreign)
        self.addCleanup(foreign.server_close)
        self.addCleanup(foreign.shutdown)
        threading.Thread(target=foreign.serve_forever, daemon=True).start()
        process = self.start_serve(self.root, self.file_name)
        output, errors = process.communicate(timeout=40)
        self.assertEqual((process.returncode, output), (1, ""))
        self.assertEqual(json.loads(errors.strip().splitlines()[-1])["error"]["code"], "port_in_use")

    def test_a_server_from_different_source_is_replaced_once(self):
        package = os.path.dirname(LAUNCHER)
        copy = os.path.join(self.scratch, "copy")
        shutil.copytree(package, copy, ignore=shutil.ignore_patterns("tests", "__pycache__", "node_modules"))
        with open(os.path.join(copy, "idea_review", "errors.py"), "a") as handle:
            handle.write("# changed\n")
        old_root, new_root = self.status_root(), self.status_root()
        self.serve(old_root, "STATUS.md", launcher=os.path.join(copy, "idea-review"))
        old = self.health()
        self.serve(new_root, "STATUS.md")
        new = self.health()
        self.assertNotEqual(new["pid"], old["pid"])
        self.assertEqual(new["fingerprint"], shared_server.source_fingerprint())
        self.assertNotEqual(old["fingerprint"], new["fingerprint"])
        time.sleep(5)
        self.assertEqual(self.health()["pid"], new["pid"])
        self.assertEqual(self.live_by_folder(), {old_root: True, new_root: True})

    def test_joining_again_uses_the_new_transcript(self):
        root = self.status_root()
        for name in ("first", "second"):
            path = os.path.join(self.scratch, name + ".jsonl")
            open(path, "w").close()
            _, info = self.serve(root, "STATUS.md", "--transcript", path)
            api = info["url"].split(str(self.port), 1)[1].rsplit("/", 1)[0]
            session = json.loads(self.fetch(api + "/_idea-review/api/session?doc=STATUS.md")[2])
            self.assertEqual(session["sessionId"], name)

    def test_the_session_payload_says_whether_the_page_is_live(self):
        roots, served = self.serve_two()

        def live(index):
            api = served[index][1]["url"].split(str(self.port), 1)[1].rsplit("/", 1)[0]
            return json.loads(self.fetch(api + "/_idea-review/api/session?doc=STATUS.md")[2])["live"]

        self.assertEqual((live(0), live(1)), (True, True))
        served[0][0].kill()
        served[0][0].wait(10)
        self.assertEqual((live(0), live(1)), (False, True))
        self.serve(roots[0], "STATUS.md")
        self.assertEqual((live(0), live(1)), (True, True))

    def test_a_page_is_live_while_any_serve_of_its_folder_runs(self):
        folder, elsewhere = self.status_root(), self.status_root()
        with open(os.path.join(folder, "b.md"), "w", encoding="utf-8") as handle:
            handle.write(INITIAL_TEXT)

        def serve_with_transcript(root, file, name):
            path = os.path.join(self.scratch, name + ".jsonl")
            open(path, "w").close()
            process, info = self.serve(root, file, "--transcript", path)
            return process, info["url"].split(str(self.port), 1)[1]

        def stop(process):
            process.kill()
            process.wait(10)

        def page(address):
            """(live in the session payload, live in the page list, transcript id) of one page."""
            api, document = address.rsplit("/", 1)
            session = json.loads(self.fetch(api + "/_idea-review/api/session?doc=" + document)[2])
            [row] = [row for row in self.pages() if row["address"] == address]
            return session["live"], row["live"], session["sessionId"]

        _, other = serve_with_transcript(elsewhere, "STATUS.md", "other")
        b_process, b = serve_with_transcript(folder, "b.md", "for-b")
        stop(b_process)
        self.assertEqual(page(b), (False, False, "for-b"))
        self.assertEqual(page(other), (True, True, "other"))
        a_process, a = serve_with_transcript(folder, "STATUS.md", "for-a")
        self.assertEqual(page(b), (True, True, "for-a"))
        self.assertEqual(page(a), (True, True, "for-a"))
        self.assertEqual(page(other), (True, True, "other"))
        stop(a_process)
        self.assertEqual(page(b), (False, False, "for-b"))
        self.assertEqual(page(a), (False, False, "for-a"))
        self.assertEqual(page(other), (True, True, "other"))

    def test_the_page_list_names_the_user_home(self):
        self.serve(self.status_root(), "STATUS.md")
        listing = json.loads(self.fetch("/_idea-review/api/pages")[2])
        self.assertEqual(listing["user_home"], os.path.realpath(os.path.expanduser("~")))

    def test_open_opens_a_tab_only_when_none_is_open(self):
        opened = os.path.join(self.scratch, "opened")
        browser = os.path.join(self.scratch, "browser")
        with open(browser, "w") as handle:
            handle.write('#!/bin/sh\necho "$1" >> "%s"\n' % opened)
        os.chmod(browser, 0o700)
        self.env["BROWSER"] = browser
        root = self.status_root()

        def opened_urls():
            if not os.path.exists(opened):
                return []
            with open(opened) as handle:
                return handle.read().split()

        _, info = self.serve(root, "STATUS.md", "--open")
        self.wait_for(lambda: opened_urls() == [info["url"]])
        api = info["url"].split(str(self.port), 1)[1].rsplit("/", 1)[0]
        self.fetch(api + "/_idea-review/api/state?doc=STATUS.md&tab=t")
        self.serve(self.status_root(), "STATUS.md", "--open")
        time.sleep(1)
        self.assertEqual(opened_urls(), [info["url"]])
