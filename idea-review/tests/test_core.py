"""Store, service, anchors, diff and path behaviour without HTTP."""

import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest

from idea_review import anchors
from idea_review.diffing import word_diff
from idea_review.errors import ReviewError
from idea_review.files import resolve_review_path
from idea_review.files import read_review_file
from idea_review.service import ReviewService
from idea_review.store import ReviewStore

from .support import INITIAL_TEXT, ReviewTestCase


class AnchorTests(unittest.TestCase):
    def test_quote_follows_move(self):
        content = "alpha\nTarget sentence.\nomega\n"
        anchor = anchors.build_anchor(content, 6, 22)
        moved = "intro\nmore\n" + content
        location = anchors.locate(moved, anchor)
        self.assertEqual(moved[location.start:location.end], "Target sentence.")

    def test_missing_quote_is_outdated(self):
        anchor = anchors.build_anchor("one two three", 4, 7)
        self.assertEqual(anchors.locate("one three", anchor).reason, "missing")

    def test_duplicates_use_context_or_are_ambiguous(self):
        content = "aaa the same bbb\n" + "x" * 80 + "\nccc the same ddd\n"
        second = content.index("the same", 20)
        anchor = anchors.build_anchor(content, second, second + 8)
        shifted = "new line\n" + content
        location = anchors.locate(shifted, anchor)
        self.assertEqual(location.start, shifted.index("the same", 40))
        bare = anchors.Anchor("the same", "", "", 0)
        self.assertEqual(anchors.locate(content, bare).reason, "ambiguous")

    def test_utf16_offsets(self):
        text = "a😀b"
        self.assertEqual(anchors.index_to_utf16(text, 2), 3)
        self.assertEqual(anchors.utf16_to_index(text, 3), 2)
        self.assertIsNone(anchors.utf16_to_index(text, 2))


class DiffTests(unittest.TestCase):
    def test_word_diff_reconstructs_both_sides(self):
        old, new = "one two three\nfour", "one 2 three\nfour five"
        diff = word_diff(old, new)
        self.assertEqual("".join(s["text"] for s in diff["segments"] if s["type"] != "add"), old)
        self.assertEqual("".join(s["text"] for s in diff["segments"] if s["type"] != "del"), new)
        self.assertEqual((diff["added_words"], diff["removed_words"]), (2, 1))


class PathTests(ReviewTestCase):
    def test_paths_outside_root_and_state_dir_rejected(self):
        with self.assertRaises(ReviewError):
            resolve_review_path(self.root, "../elsewhere.md")
        with self.assertRaises(ReviewError):
            resolve_review_path(self.root, os.path.join(self.root, ".idea-review", "threads.db"))
        outside = os.path.realpath(self.root) + "-outside"
        os.makedirs(outside)
        self.addCleanup(os.rmdir, outside)
        os.symlink(outside, os.path.join(self.root, "link"))
        with self.assertRaises(ReviewError):
            resolve_review_path(self.root, "link/x.md")
        self.assertEqual(resolve_review_path(self.root, "doc.md"), "doc.md")

    def test_database_location_and_file_never_written(self):
        before = self.read_file_text()
        self.service.human_new_thread(0, 7, "# Title", "hi")
        self.service.send()
        self.service.commit(self.service.read_file()[1])
        self.service.stop()
        self.assertTrue(os.path.exists(os.path.join(self.root, ".idea-review", "doc.md.db")))
        self.assertEqual(self.read_file_text(), before)


class ThreadFlowTests(ReviewTestCase):
    def test_draft_privacy_until_send(self):
        self.service.human_new_thread(0, 7, "# Title", "private note")
        self.assertEqual(self.service.list_threads("all")["threads"], [])
        with self.assertRaises(ReviewError):
            self.service.show_thread(1)
        with self.assertRaises(ReviewError):
            self.service.agent_reply(1, "peeking")
        self.assertEqual(self.service.wait(None, 0)["status"], "timeout")
        event = self.service.send()["event"]
        self.assertEqual(event["payload"]["messages"][0]["body"], "private note")
        listed = self.service.list_threads("pending")["threads"]
        self.assertEqual([t["id"] for t in listed], [1])
        self.service.agent_reply(1, "done")
        self.assertEqual(self.service.list_threads("pending")["threads"], [])
        self.service.human_reply(1, "draft reply")
        shown = self.service.show_thread(1)["thread"]
        self.assertEqual([m["body"] for m in shown["messages"]], ["private note", "done"])
        with self.assertRaises(ReviewError):
            self.service.delete_draft(1)

    def test_agent_new_thread_validation_and_position_tracking(self):
        result = self.service.agent_new_thread(3, 3, "Check this")
        self.assertEqual((result["start_line"], result["end_line"]), (3, 3))
        for first, last in ((0, 1), (3, 2), (1, 99)):
            with self.assertRaises(ReviewError):
                self.service.agent_new_thread(first, last, "x")
        with self.assertRaises(ReviewError):
            self.service.agent_new_thread(2, 2, "blank line")
        self.write_file("New first line\n\n" + INITIAL_TEXT)
        position = self.service.show_thread(1)["thread"]["position"]
        self.assertEqual((position["state"], position["start_line"], position["moved"]), ("current", 5, True))
        self.write_file("# Title\n\nGone.\n")
        position = self.service.show_thread(1)["thread"]["position"]
        self.assertEqual((position["state"], position["reason"]), ("outdated", "missing"))

    def test_duplicate_quote_becomes_ambiguous(self):
        self.write_file("alpha same omega\n\nbeta same gamma\n")
        second = self.read_file_text().decode().index("same", 10)
        self.service.human_new_thread(second, second + 4, "same", "which one?")
        self.service.send()
        self.assertEqual(self.service.show_thread(1)["thread"]["position"]["state"], "current")
        self.write_file("alpha same\n\nzeta same\n")
        self.assertEqual(self.service.show_thread(1)["thread"]["position"]["reason"], "ambiguous")

    def test_stale_selection_rejected(self):
        with self.assertRaises(ReviewError):
            self.service.human_new_thread(0, 7, "# Wrong", "x")

    def test_resolve_and_reopen(self):
        self.service.human_new_thread(0, 7, "# Title", "x")
        self.service.send()
        self.service.set_thread_status(1, "resolved")
        self.assertEqual(self.service.list_threads("resolved")["threads"][0]["status"], "resolved")
        self.assertEqual(self.service.list_threads("pending")["threads"], [])
        self.service.set_thread_status(1, "open")
        self.assertEqual(len(self.service.list_threads("open")["threads"]), 1)


class TaskTests(ReviewTestCase):
    def test_tasks_keep_order_and_state_changes(self):
        first = self.service.agent_add_task("  write code  ")["task"]
        second = self.service.agent_add_task("test it")["task"]
        self.assertEqual((first["text"], first["state"], second["position"]), ("write code", "open", 2))
        self.service.agent_set_task_state(first["id"], "needs_input")
        self.service.agent_edit_task(second["id"], "test it well")
        tasks = self.service.list_tasks()["tasks"]
        self.assertEqual([(t["id"], t["text"], t["state"]) for t in tasks],
                         [(1, "write code", "needs_input"), (2, "test it well", "open")])

    def test_invalid_input_is_a_clean_error(self):
        task_id = self.service.agent_add_task("x")["task_id"]
        for call, code in (
            (lambda: self.service.agent_set_task_state(task_id, "finished"), "bad_state"),
            (lambda: self.service.agent_set_task_state(99, "done"), "not_found"),
            (lambda: self.service.agent_edit_task(99, "y"), "not_found"),
            (lambda: self.service.agent_edit_task(task_id, "  "), "bad_task"),
            (lambda: self.service.agent_add_task("x" * 501), "bad_task"),
            (lambda: self.service.clear_task(99), "not_found"),
        ):
            with self.assertRaises(ReviewError) as caught:
                call()
            self.assertEqual(caught.exception.code, code)

    def test_clearing_removes_exactly_the_chosen_tasks(self):
        ids = [self.service.agent_add_task(text)["task_id"] for text in "abcd"]
        self.service.agent_set_task_state(ids[0], "done")
        self.service.agent_set_task_state(ids[1], "done")
        self.service.agent_set_task_state(ids[2], "needs_input")
        self.service.clear_task(ids[1])
        self.assertEqual([t["id"] for t in self.service.list_tasks()["tasks"]], [ids[0], ids[2], ids[3]])
        self.assertEqual(self.service.clear_done_tasks(), {"cleared": 1})
        self.assertEqual([t["id"] for t in self.service.list_tasks()["tasks"]], [ids[2], ids[3]])

    def test_database_from_before_tasks_gains_the_table_and_keeps_threads(self):
        self.service.agent_new_thread(1, 1, "kept")
        path = ReviewStore(self.root, self.file_name).path
        connection = sqlite3.connect(path)
        connection.execute("DROP TABLE tasks")
        connection.commit()
        connection.close()
        self.assertEqual(ReviewStore(self.root, self.file_name).tasks(), [])
        self.assertEqual(self.service.browser_state(None)["tasks"], [])
        self.open_session()
        self.service.agent_add_task("after upgrade")
        self.assertEqual(len(self.service.list_tasks()["tasks"]), 1)
        self.assertEqual(len(self.service.store.snapshot(include_drafts=False)[1]), 1)

    def test_adding_a_task_upgrades_an_old_database_without_reopening(self):
        path = ReviewStore(self.root, self.file_name).path
        connection = sqlite3.connect(path)
        connection.execute("DROP TABLE tasks")
        connection.commit()
        connection.close()
        self.service.agent_add_task("first")
        self.assertEqual(self.service.list_tasks()["tasks"][0]["text"], "first")


class SchemaMigrationTests(ReviewTestCase):
    def downgrade_to_schema_without_name(self):
        path = ReviewStore(self.root, self.file_name).path
        connection = sqlite3.connect(path)
        connection.execute("ALTER TABLE session DROP COLUMN name")
        connection.commit()
        connection.close()
        return path

    def test_database_without_name_column_opens_and_gains_it(self):
        self.service.agent_new_thread(1, 1, "kept")
        path = self.downgrade_to_schema_without_name()
        self.assertIsNone(ReviewStore(self.root, self.file_name).session()["name"])
        self.open_session()
        connection = sqlite3.connect(path)
        columns = [row[1] for row in connection.execute("PRAGMA table_info(session)")]
        connection.close()
        self.assertIn("name", columns)
        self.service.set_name("Renamed")
        self.assertEqual(self.service.store.session()["name"], "Renamed")
        self.assertEqual(len(self.service.store.snapshot(include_drafts=False)[1]), 1)

    def test_setting_the_name_upgrades_an_old_database_without_reopening(self):
        self.downgrade_to_schema_without_name()
        self.service.set_name("Renamed")
        self.assertEqual(self.service.store.session()["name"], "Renamed")


class EventTests(ReviewTestCase):
    def test_wait_replay_timeout_commit_stop(self):
        start = time.monotonic()
        self.assertEqual(self.service.wait(None, 0.3)["status"], "timeout")
        self.assertGreaterEqual(time.monotonic() - start, 0.25)
        self.service.human_new_thread(0, 7, "# Title", "x")
        self.service.send()
        replay = self.service.wait(0, 0)
        self.assertEqual([e["type"] for e in replay["events"]], ["send"])
        self.assertEqual(self.service.wait(replay["cursor"], 0)["status"], "timeout")

        self.write_file(INITIAL_TEXT + "Added words appear.\n")
        diff = self.service.browser_state(None)["diff"]
        self.assertEqual((diff["added_words"], diff["removed_words"]), (3, 0))
        with self.assertRaises(ReviewError):
            self.service.commit("0" * 64)
        commit = self.service.commit(self.service.read_file()[1])["event"]
        self.assertEqual(commit["payload"]["added_words"], 3)
        state = self.service.browser_state(None)
        self.assertEqual(state["diff"]["added_words"], 0)
        self.assertEqual([v["kind"] for v in state["versions"]], ["baseline", "commit"])

    def test_stop_releases_blocked_waiter_and_replays(self):
        results = []
        cursor = self.service.store.latest_event_id()
        waiter = threading.Thread(target=lambda: results.append(self.service.wait(cursor, 20)))
        waiter.start()
        time.sleep(0.4)
        self.service.stop()
        waiter.join(5)
        self.assertFalse(waiter.is_alive())
        self.assertEqual(results[0]["events"][0]["type"], "stop")
        late = self.service.wait(results[0]["cursor"], 0)
        self.assertEqual((late["status"], late["events"][0]["type"], late["events"][0]["replayed"]), ("events", "stop", True))

    def test_stopped_session_refuses_writes(self):
        self.service.human_new_thread(0, 7, "# Title", "x")
        self.service.stop()
        calls = [
            lambda: self.service.human_new_thread(0, 7, "# Title", "y"),
            lambda: self.service.human_reply(1, "y"),
            lambda: self.service.agent_reply(1, "y"),
            lambda: self.service.agent_new_thread(1, 1, "y"),
            lambda: self.service.send(),
            lambda: self.service.commit(self.service.read_file()[1]),
            lambda: self.service.set_thread_status(1, "resolved"),
            lambda: self.service.delete_draft(1),
        ]
        for call in calls:
            with self.assertRaises(ReviewError) as caught:
                call()
            self.assertEqual(caught.exception.code, "session_stopped")

    def test_restart_keeps_state_and_resume(self):
        self.service.human_new_thread(0, 7, "# Title", "x")
        self.service.send()
        self.service.stop()
        self.open_session()
        self.assertEqual(self.service.store.session()["state"], "stopped")
        self.assertEqual(len(self.service.list_threads("all")["threads"]), 1)
        self.open_session(resume=True)
        self.assertEqual(self.service.store.session()["state"], "active")

    def test_file_errors_do_not_break_state(self):
        os.remove(os.path.join(self.root, "doc.md"))
        state = self.service.browser_state(None)
        self.assertFalse(state["file"]["ok"])
        self.assertEqual(self.service.list_threads("all")["threads"], [])


class MultiFileTests(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="review-multi-"))
        self.addCleanup(shutil.rmtree, self.root, True)

    def write(self, name, text):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def open_service(self, name):
        content, sha = read_review_file(self.root, name)
        ReviewStore(self.root, name).open_session(content, sha, False)
        return ReviewService(self.root, name)

    def make_legacy_database(self, name, comment):
        """Create <root>/.idea-review/threads.db in the old single-session layout for name."""
        service = self.open_service(name)
        service.human_new_thread(0, 7, "# Title", comment)
        service.send()
        state_directory = os.path.join(self.root, ".idea-review")
        os.rename(service.store.path, os.path.join(state_directory, "threads.db"))
        return os.path.join(state_directory, "threads.db")

    def test_files_in_one_root_are_fully_separate(self):
        self.write("a.md", "# Title\n\nAlpha.\n")
        self.write("b.md", "# Title\n\nBeta.\n")
        first, second = self.open_service("a.md"), self.open_service("b.md")
        first.human_new_thread(0, 7, "# Title", "about a")
        second.human_new_thread(0, 7, "# Title", "about b")
        second.human_new_thread(9, 13, "Beta", "second on b")
        first.send()
        second.send()
        first.set_thread_status(1, "resolved")
        self.assertEqual([t["id"] for t in first.list_threads("all")["threads"]], [1])
        self.assertEqual([t["id"] for t in second.list_threads("all")["threads"]], [1, 2])
        self.assertEqual(first.list_threads("resolved")["file"], "a.md")
        self.assertEqual(second.list_threads("resolved")["threads"], [])
        for service, expected in ((first, "about a"), (second, "about b")):
            events = service.wait(0, 0)["events"]
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["payload"]["messages"][0]["body"], expected)
        self.assertEqual(first.wait(0, 0)["file"], "a.md")
        self.assertTrue(os.path.exists(os.path.join(self.root, ".idea-review", "a.md.db")))
        self.assertTrue(os.path.exists(os.path.join(self.root, ".idea-review", "b.md.db")))

    def test_same_basename_in_different_folders_gets_different_databases(self):
        self.write("docs/a.md", "# Title\n\nDocs.\n")
        self.write("notes/a.md", "# Title\n\nNotes.\n")
        docs, notes = self.open_service("docs/a.md"), self.open_service("./notes/../notes/a.md")
        self.assertNotEqual(docs.store.path, notes.store.path)
        self.assertTrue(docs.store.path.endswith(os.path.join(".idea-review", "docs", "a.md.db")))
        docs.human_new_thread(0, 7, "# Title", "docs comment")
        self.assertEqual(notes.browser_state(None)["threads"], [])
        with self.assertRaises(ReviewError) as caught:
            ReviewStore(self.root, "../outside.md")
        self.assertEqual(caught.exception.code, "outside_root")

    def test_legacy_database_moves_to_its_own_file_with_comments(self):
        self.write("spec.md", "# Title\n\nBody.\n")
        self.write("other.md", "# Title\n\nOther.\n")
        legacy = self.make_legacy_database("spec.md", "legacy comment text")
        other = self.open_service("other.md")
        self.assertTrue(os.path.exists(legacy))
        self.assertEqual(other.list_threads("all")["threads"], [])
        spec = ReviewService(self.root, "spec.md")
        threads = spec.list_threads("all")["threads"]
        self.assertEqual(threads[0]["last_message_preview"], "legacy comment text")
        self.assertFalse(os.path.exists(legacy))
        self.assertFalse(os.path.exists(legacy + "-wal"))
        self.assertEqual(ReviewService(self.root, "other.md").list_threads("all")["threads"], [])
        connection = sqlite3.connect(other.store.path)
        self.addCleanup(connection.close)
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)

    def test_legacy_database_is_kept_when_target_exists_or_in_use(self):
        self.write("spec.md", "# Title\n\nBody.\n")
        legacy = self.make_legacy_database("spec.md", "legacy comment")
        target = os.path.join(self.root, ".idea-review", "spec.md.db")
        shutil.copy(legacy, target)
        ReviewStore(self.root, "spec.md")
        self.assertTrue(os.path.exists(legacy))
        os.remove(target)
        holder = sqlite3.connect(legacy, isolation_level=None)
        self.addCleanup(holder.close)
        holder.execute("BEGIN EXCLUSIVE")
        with self.assertRaises(ReviewError) as caught:
            ReviewStore(self.root, "spec.md")
        self.assertEqual(caught.exception.code, "legacy_in_use")
        self.assertTrue(os.path.exists(legacy))
        self.assertFalse(os.path.exists(os.path.join(self.root, ".idea-review", "spec.md.db")))


class DismissalTests(ReviewTestCase):
    def send_general(self, body="Dismissed: News"):
        thread_id = self.service.human_new_general_thread(body)["thread_id"]
        self.service.send()
        return thread_id

    def status_of(self, thread_id):
        return self.service.show_thread(thread_id)["thread"]["status"]

    def listed(self, status):
        return [thread["id"] for thread in self.service.list_threads(status)["threads"]]

    def test_replying_to_a_dismissal_resolves_it(self):
        thread_id = self.send_general()
        revision = self.service.store.session()["revision"]
        latest_event = self.service.store.latest_event_id()
        code, result = self.cli("reply", str(thread_id), "Removed")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(result), ["message_id", "ok", "resolved", "thread_id"])
        self.assertIs(result["resolved"], True)
        self.assertEqual(self.status_of(thread_id), "resolved")
        self.assertEqual((self.listed("pending"), self.listed("open"), self.listed("resolved")), ([], [], [thread_id]))
        self.assertEqual(self.service.store.session()["revision"], revision + 1)
        self.assertEqual(self.service.store.latest_event_id(), latest_event)
        self.assertNotIn("resolved", self.service.agent_reply(thread_id, "again"))

    def test_anything_else_the_human_wrote_keeps_it_open(self):
        sent = self.send_general()
        self.service.human_reply(sent, "but keep the numbers")
        self.service.send()
        unsent = self.send_general()
        self.service.human_reply(unsent, "still typing")
        for thread_id in (sent, unsent):
            self.assertNotIn("resolved", self.service.agent_reply(thread_id, "Removed"))
            self.assertEqual(self.status_of(thread_id), "open")

    def test_other_threads_stay_open(self):
        general = self.send_general("Looks good")
        quoted = self.service.human_new_thread(0, 7, "# Title", "Dismissed: News")["thread_id"]
        self.service.send()
        by_agent = self.service.agent_new_thread(3, 3, "Dismissed: News")["thread_id"]
        for thread_id in (general, quoted, by_agent):
            self.assertNotIn("resolved", self.service.agent_reply(thread_id, "Noted"))
            self.assertEqual(self.status_of(thread_id), "open")

    def test_a_reopened_dismissal_the_human_wrote_in_stays_open(self):
        thread_id = self.send_general()
        self.service.agent_reply(thread_id, "Removed")
        self.service.set_thread_status(thread_id, "open")
        self.service.human_reply(thread_id, "bring it back")
        self.service.send()
        self.assertNotIn("resolved", self.service.agent_reply(thread_id, "Restored"))
        self.assertEqual(self.status_of(thread_id), "open")


if __name__ == "__main__":
    unittest.main()
