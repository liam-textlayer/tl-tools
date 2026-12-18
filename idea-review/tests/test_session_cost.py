"""Tests for estimating the cost of a Claude Code session from the usage in its logs."""

import json
import os
import tempfile
import unittest

from idea_review.session_cost import SessionCostReader, price_for, read_context_tokens


def _response(message_id, model, usage):
    return json.dumps({"type": "assistant", "timestamp": "2030-01-01T10:00:00.000Z", "message": {"id": message_id, "model": model, "role": "assistant", "content": [], "usage": usage}})


FIRST_RESPONSE = _response("msg_1", "claude-opus-5-5", {"input_tokens": 1000, "output_tokens": 2000, "cache_read_input_tokens": 200000, "cache_creation_input_tokens": 100000, "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 100000}})
SECOND_RESPONSE = _response("msg_2", "claude-opus-5-5", {"input_tokens": 10, "output_tokens": 500, "cache_creation_input_tokens": 4000})
SUBAGENT_RESPONSE = _response("msg_3", "claude-sonnet-4-6-20260101", {"input_tokens": 1000000, "output_tokens": 100000})
UNKNOWN_RESPONSE = _response("msg_4", "claude-mystery-9", {"input_tokens": 500, "output_tokens": 500})


class SessionCostTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, "abc.jsonl")
        os.makedirs(os.path.join(self.directory.name, "abc", "subagents"))
        self.subagent_path = os.path.join(self.directory.name, "abc", "subagents", "agent-1.jsonl")
        self._write(self.path, [FIRST_RESPONSE, FIRST_RESPONSE, "not json", SECOND_RESPONSE, UNKNOWN_RESPONSE])
        self._write(self.subagent_path, [SUBAGENT_RESPONSE])

    def _write(self, path, lines):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")

    def test_known_answer_across_session_and_subagent(self):
        cost = SessionCostReader(self.path).read()
        self.assertEqual(cost["tokens"], 303000 + 4510 + 1100000 + 1000)
        self.assertEqual(round(cost["usd"], 2), 5.41)
        self.assertTrue(cost["partial"])
        opus = cost["models"]["claude-opus-5-5"]
        self.assertEqual((opus["input"], opus["output"], opus["cache_write_5m"], opus["cache_write_1h"], opus["cache_read"]), (1010, 2500, 4000, 100000, 200000))
        self.assertAlmostEqual(opus["usd"], 0.91404)
        self.assertAlmostEqual(cost["models"]["claude-sonnet-4-6-20260101"]["usd"], 4.5)
        self.assertIsNone(cost["models"]["claude-mystery-9"]["usd"])
        self.assertEqual(cost["models"]["claude-mystery-9"]["tokens"], 1000)

    def test_fully_priced_session_is_not_partial(self):
        self._write(self.path, [FIRST_RESPONSE])
        cost = SessionCostReader(self.path).read()
        self.assertFalse(cost["partial"])
        self.assertAlmostEqual(cost["usd"], 5.384)

    def test_opus_5_5_known_answer(self):
        self._write(self.path, [_response("msg_o", "claude-opus-5-5", {"input_tokens": 1000000, "output_tokens": 100000, "cache_read_input_tokens": 1000000})])
        os.remove(self.subagent_path)
        self.assertAlmostEqual(SessionCostReader(self.path).read()["usd"], 6.20)

    def test_haiku_5_5_short_prompt_uses_base_rates(self):
        self._write(self.path, [_response("msg_h", "claude-haiku-5-5", {"input_tokens": 50000, "output_tokens": 10000})])
        os.remove(self.subagent_path)
        cost = SessionCostReader(self.path).read()
        self.assertAlmostEqual(cost["usd"], 0.01)
        self.assertFalse(cost["partial"])

    def test_haiku_5_5_long_prompt_counting_cache_reads_uses_higher_rates(self):
        self._write(self.path, [_response("msg_h", "claude-haiku-5-5", {"input_tokens": 50000, "cache_read_input_tokens": 60000, "output_tokens": 10000})])
        os.remove(self.subagent_path)
        self.assertAlmostEqual(SessionCostReader(self.path).read()["usd"], 0.053)

    def test_haiku_5_5_tier_is_chosen_per_response(self):
        short = _response("msg_a", "claude-haiku-5-5", {"input_tokens": 50000, "output_tokens": 10000})
        long = _response("msg_b", "claude-haiku-5-5", {"input_tokens": 50000, "cache_read_input_tokens": 60000, "output_tokens": 10000})
        self._write(self.path, [short, long])
        os.remove(self.subagent_path)
        self.assertAlmostEqual(SessionCostReader(self.path).read()["usd"], 0.063)

    def test_changed_log_is_read_again(self):
        reader = SessionCostReader(self.path)
        reader.read()
        self._write(self.subagent_path, [SUBAGENT_RESPONSE, _response("msg_5", "claude-sonnet-4-6", {"input_tokens": 1000000})])
        self.assertEqual(reader.read()["tokens"], 303000 + 4510 + 2100000 + 1000)

    def test_missing_log_costs_nothing(self):
        cost = SessionCostReader(os.path.join(self.directory.name, "absent.jsonl")).read()
        self.assertEqual((cost["tokens"], cost["usd"], cost["partial"]), (0, 0.0, False))

    def test_longest_matching_prefix_sets_the_price(self):
        self.assertEqual(price_for("claude-opus-4-1-20250805"), (15.00, 75.00, 18.75, 30.00, 1.50))
        self.assertIsNone(price_for("gpt-5"))


if __name__ == "__main__":
    unittest.main()


class ContextTokensTests(unittest.TestCase):
    def test_last_main_conversation_prompt_size_ignores_sidechains_and_subagents(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "abc.jsonl")
            os.makedirs(os.path.join(directory, "abc", "subagents"))
            earlier = _response("msg_1", "claude-opus-5-5", {"input_tokens": 5, "cache_read_input_tokens": 500000})
            last = _response("msg_2", "claude-opus-5-5", {"input_tokens": 10, "output_tokens": 99, "cache_creation_input_tokens": 2000, "cache_read_input_tokens": 140000})
            sidechain = json.loads(_response("msg_3", "claude-opus-5-5", {"input_tokens": 900000}))
            sidechain["isSidechain"] = True
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("\n".join([earlier, last, json.dumps(sidechain)]) + "\n")
            with open(os.path.join(directory, "abc", "subagents", "agent-1.jsonl"), "w", encoding="utf-8") as handle:
                handle.write(_response("msg_4", "claude-opus-5-5", {"input_tokens": 800000}) + "\n")
            self.assertEqual(read_context_tokens(path), 142010)
            self.assertEqual(SessionCostReader(path).read_context_tokens(), 142010)

    def test_log_without_usage_has_no_context_size(self):
        self.assertIsNone(read_context_tokens("/nonexistent/log.jsonl"))
