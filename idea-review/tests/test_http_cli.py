"""The HTTP server and the command line, exercised for real."""

import http.client
import json
import os
import subprocess
import sys
import threading
import time

from idea_review.files import read_review_file
from idea_review.store import ReviewStore

from .support import ReviewTestCase


class HttpTests(ReviewTestCase):
    def setUp(self):
        super().setUp()
        self.server = self.start_server()
        self.port = self.server.server_address[1]

    def request(self, method, path, body=None, headers=None, host=None):
        if method == "POST" and "?" not in path:
            path += "?doc=" + self.file_name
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
        self.server.service = self.service
        self.assertEqual(self.request("GET", "/sources/b.md")[0], 200)
        self.assertIn(b'id="show-changes"', self.request("GET", "/sources/b.md")[2])
        status, headers, _ = self.request("GET", "/")
        self.assertEqual((status, dict(headers)["Location"]), (302, "/a.md"))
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

    def test_serve_reports_url_and_survives_restart(self):
        launcher = self.cli_launcher()
        process = subprocess.Popen(
            [sys.executable, "-I", launcher, "serve", "doc.md", "--root", self.root],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        self.addCleanup(process.kill)
        info = json.loads(process.stdout.readline())
        self.assertTrue(info["url"].startswith("http://127.0.0.1:"))
        self.assertFalse(info["created"])
        process.terminate()
        process.wait(10)
        process.stdout.close()

    def write_file_named(self, name, text):
        with open(os.path.join(self.root, name), "w", encoding="utf-8") as handle:
            handle.write(text)

    @staticmethod
    def cli_launcher():
        from .support import LAUNCHER
        return LAUNCHER
