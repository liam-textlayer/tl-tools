"""Handing a Claude Code session over from the browser: the recycle request, its ready state, the
session route's report of it, the remembered server port and the upgrade of older databases."""

import http.client
import json
import os
import socket
import sqlite3
import subprocess
import sys

from idea_review.store import ReviewStore

from .support import LAUNCHER, ReviewTestCase

SESSION_ID = "aaaaaaaa-0000-0000-0000-bbbbbbbbbbbb"


class RecycleTests(ReviewTestCase):
    def setUp(self):
        super().setUp()
        self.transcript = os.path.join(self.root, SESSION_ID + ".jsonl")
        open(self.transcript, "w").close()
        self.server = self.start_server(self.transcript)
        self.port = self.server.server_address[1]
        self.recycle_path = os.path.join(self.root, "recycle.json")

    def request(self, method, path, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Host": "127.0.0.1:%d" % self.port, "Origin": "http://127.0.0.1:%d" % self.port}
        raw = None
        if body is not None:
            raw = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=raw, headers=headers)
        response = connection.getresponse()
        data = json.loads(response.read())
        connection.close()
        return response.status, data

    def post(self, action):
        return self.request("POST", "/_idea-review/api/%s?doc=%s" % (action, self.file_name), {})

    def session(self):
        return self.request("GET", "/_idea-review/api/session")[1]

    def recycle_ready(self):
        completed = subprocess.run(
            [sys.executable, "-I", LAUNCHER, "recycle-ready", "--file", self.file_name, "--root", self.root],
            capture_output=True, text=True, timeout=30,
        )
        stream = completed.stdout if completed.returncode == 0 else completed.stderr
        return completed.returncode, json.loads(stream.strip().splitlines()[-1])

    def write_claudec_pid(self, pid):
        with open(os.path.join(self.root, "claudec.json"), "w") as handle:
            json.dump({"pid": pid}, handle)

    def test_request_writes_the_file_and_an_event_that_wait_returns(self):
        cursor = self.service.store.latest_event_id()
        status, payload = self.post("recycle")
        self.assertEqual(status, 200)
        with open(self.recycle_path) as handle:
            recorded = json.load(handle)
        self.assertEqual((recorded["state"], recorded["session_id"]), ("requested", SESSION_ID))
        waited = self.service.wait(cursor, 0)
        self.assertEqual([(e["type"], e["payload"]) for e in waited["events"]], [("recycle", {"session_id": SESSION_ID})])
        self.assertEqual(payload["event"]["id"], waited["events"][0]["id"])

    def test_request_needs_a_transcript(self):
        server = self.start_server()
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        host = "127.0.0.1:%d" % server.server_address[1]
        connection.request("POST", "/_idea-review/api/recycle?doc=" + self.file_name, body=b"{}",
                           headers={"Host": host, "Origin": "http://" + host, "Content-Type": "application/json"})
        response = connection.getresponse()
        self.assertEqual(response.status, 409)
        response.read()
        connection.close()
        self.assertFalse(os.path.exists(self.recycle_path))

    def test_recycle_ready_flips_the_state_and_the_session_route_reports_it(self):
        self.assertIsNone(self.session()["recycle"])
        self.assertEqual(self.recycle_ready()[0], 1)
        self.post("recycle")
        self.assertEqual(self.session()["recycle"], "requested")
        code, result = self.recycle_ready()
        self.assertEqual((code, result["session_id"]), (0, SESSION_ID))
        self.assertEqual(self.session()["recycle"], "ready")
        self.assertEqual(self.post("recycle")[0], 409)

    def test_cancel_removes_the_request(self):
        self.post("recycle")
        self.assertEqual(self.post("recycle/cancel")[0], 200)
        self.assertFalse(os.path.exists(self.recycle_path))
        self.assertIsNone(self.session()["recycle"])
        self.assertEqual(self.post("recycle/cancel")[0], 200)

    def test_a_request_for_another_session_is_not_reported(self):
        with open(self.recycle_path, "w") as handle:
            json.dump({"state": "ready", "session_id": "someone-else", "at": 1}, handle)
        self.assertIsNone(self.session()["recycle"])

    def test_session_route_reports_whether_claudec_is_alive(self):
        self.assertFalse(self.session()["claudec"])
        self.write_claudec_pid(os.getpid())
        self.assertTrue(self.session()["claudec"])
        finished = subprocess.Popen([sys.executable, "-c", "pass"])
        finished.wait()
        self.write_claudec_pid(finished.pid)
        self.assertFalse(self.session()["claudec"])

    def test_a_database_made_before_recycle_events_keeps_its_events_and_accepts_them(self):
        store = ReviewStore(self.root, self.file_name)
        store.commit_version("text", "sha", {})
        with sqlite3.connect(store.path) as connection:
            rows = connection.execute("SELECT id, type, payload, created_at FROM events").fetchall()
            connection.execute("DROP TABLE events")
            connection.execute(
                "CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "type TEXT NOT NULL CHECK (type IN ('send', 'commit', 'stop')), payload TEXT NOT NULL, created_at TEXT NOT NULL)"
            )
            connection.executemany("INSERT INTO events VALUES (?, ?, ?, ?)", rows)
        self.assertEqual(rows[0][1], "commit")
        self.open_session()
        event = ReviewStore(self.root, self.file_name).record_recycle_request(SESSION_ID)
        self.assertGreater(event["id"], rows[0][0])
        kinds = [e["type"] for e in ReviewStore(self.root, self.file_name).events_after(0)]
        self.assertEqual(kinds, ["commit", "recycle"])


class RememberedPortTests(ReviewTestCase):
    def serve(self):
        process = subprocess.Popen(
            [sys.executable, "-I", LAUNCHER, "serve", self.file_name, "--root", self.root],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.addCleanup(process.stdout.close)
        return int(json.loads(process.stdout.readline())["url"].rstrip("/").rsplit(":", 1)[1])

    @staticmethod
    def free_port():
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            return probe.getsockname()[1]

    def remember(self, port):
        os.makedirs(os.path.join(self.root, ".idea-review"), exist_ok=True)
        with open(os.path.join(self.root, ".idea-review", "port"), "w") as handle:
            handle.write(str(port))

    def test_serve_reuses_the_remembered_port_when_it_is_free(self):
        port = self.free_port()
        self.remember(port)
        self.assertEqual(self.serve(), port)

    def test_serve_records_the_port_it_used(self):
        port = self.serve()
        with open(os.path.join(self.root, ".idea-review", "port")) as handle:
            self.assertEqual(int(handle.read()), port)

    def test_serve_takes_another_port_when_the_remembered_one_is_busy(self):
        with socket.socket() as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen()
            busy = holder.getsockname()[1]
            self.remember(busy)
            self.assertNotEqual(self.serve(), busy)
