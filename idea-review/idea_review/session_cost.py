"""Estimates the cost of a Claude Code session from the token usage recorded in its log.

The session log and the logs of the subagents it started are summed per model. Each API response is
counted once, however many log entries repeat it. Models without a price count tokens but no cost,
and the result then says it is partial. An unreadable log or line contributes nothing.
"""

import glob
import json
import os
import threading

# $ per million tokens: (input, output, cache write 5m, cache write 1h, cache read), keyed by model id prefix.
# Rates checked 2026-12-18 against https://platform.claude.com/docs/en/about-claude/pricing; claude-sonnet-5 is an introductory rate.
MODEL_PRICES = {
    "claude-fable-5": (10.00, 50.00, 12.50, 20.00, 1.00),
    "claude-mythos-5": (10.00, 50.00, 12.50, 20.00, 1.00),
    "claude-opus-5-5": (4.00, 20.00, 5.00, 8.00, 0.20),
    "claude-opus-5": (5.00, 25.00, 6.25, 10.00, 0.50),
    "claude-opus-4-8": (5.00, 25.00, 6.25, 10.00, 0.50),
    "claude-opus-4-7": (5.00, 25.00, 6.25, 10.00, 0.50),
    "claude-opus-4-6": (5.00, 25.00, 6.25, 10.00, 0.50),
    "claude-opus-4-5": (5.00, 25.00, 6.25, 10.00, 0.50),
    "claude-opus-4-1": (15.00, 75.00, 18.75, 30.00, 1.50),
    "claude-opus-4-0": (15.00, 75.00, 18.75, 30.00, 1.50),
    "claude-sonnet-5-5": (2.00, 10.00, 2.50, 4.00, 0.10),
    "claude-sonnet-5": (2.00, 10.00, 2.50, 4.00, 0.20),
    "claude-sonnet-4-6": (3.00, 15.00, 3.75, 6.00, 0.30),
    "claude-sonnet-4-5": (3.00, 15.00, 3.75, 6.00, 0.30),
    "claude-sonnet-4-0": (3.00, 15.00, 3.75, 6.00, 0.30),
    "claude-haiku-4-5": (1.00, 5.00, 1.25, 2.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.20, 0.01),
}

# Models whose every token in a response is billed at these rates once the response's prompt (all input tokens, cached or not) exceeds the threshold.
LONG_PROMPT_THRESHOLD = 100_000
LONG_PROMPT_PRICES = {
    "claude-haiku-5-5": (0.50, 2.50, 0.625, 1.00, 0.05),
}

TOKEN_KINDS = ("input", "output", "cache_write_5m", "cache_write_1h", "cache_read")


def price_for(model, prompt_tokens=0):
    """The price tuple of the longest price-table prefix of the model id, or None for an unknown model.

    A response with more than LONG_PROMPT_THRESHOLD prompt tokens uses the long-prompt rates when the model has them.
    """
    matches = [prefix for prefix in MODEL_PRICES if model.startswith(prefix)]
    if not matches:
        return None
    prefix = max(matches, key=len)
    if prompt_tokens > LONG_PROMPT_THRESHOLD and prefix in LONG_PROMPT_PRICES:
        return LONG_PROMPT_PRICES[prefix]
    return MODEL_PRICES[prefix]


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _tokens_of(usage):
    """The token counts of one usage record, one per kind in TOKEN_KINDS."""
    creation = usage.get("cache_creation")
    if isinstance(creation, dict):
        write_5m = _count(creation.get("ephemeral_5m_input_tokens"))
        write_1h = _count(creation.get("ephemeral_1h_input_tokens"))
    else:
        write_5m = _count(usage.get("cache_creation_input_tokens"))
        write_1h = 0
    return {
        "input": _count(usage.get("input_tokens")),
        "output": _count(usage.get("output_tokens")),
        "cache_write_5m": write_5m,
        "cache_write_1h": write_1h,
        "cache_read": _count(usage.get("cache_read_input_tokens")),
    }


def read_responses(path):
    """The API responses recorded in one log as {response key: (model, tokens)}; a response repeated across entries appears once."""
    responses = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for number, line in enumerate(handle):
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict):
                    continue
                message = entry.get("message")
                usage = message.get("usage") if isinstance(message, dict) else None
                model = message.get("model") if isinstance(message, dict) else None
                if entry.get("type") != "assistant" or not isinstance(usage, dict) or not isinstance(model, str):
                    continue
                tokens = _tokens_of(usage)
                if not any(tokens.values()):
                    continue
                # An entry without a message id cannot be matched to another, so its position keeps it distinct.
                key = message.get("id") if isinstance(message.get("id"), str) else "%s:%d" % (path, number)
                responses[key] = (model, tokens)
    except OSError:
        return {}
    return responses


def read_context_tokens(path):
    """The prompt size of the last main-conversation API response in one log (input plus cache writes plus cache reads), or None when it has none."""
    context_tokens = None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or entry.get("type") != "assistant" or entry.get("isSidechain"):
                    continue
                message = entry.get("message")
                usage = message.get("usage") if isinstance(message, dict) else None
                if not isinstance(usage, dict):
                    continue
                context_tokens = _count(usage.get("input_tokens")) + _count(usage.get("cache_creation_input_tokens")) + _count(usage.get("cache_read_input_tokens"))
    except OSError:
        return None
    return context_tokens


def summarise_responses(responses):
    """The cost summary of a collection of (model, tokens) responses."""
    models = {}
    for model, tokens in responses:
        entry = models.setdefault(model, {"tokens": dict.fromkeys(TOKEN_KINDS, 0), "usd": 0.0, "priced": True})
        for kind in TOKEN_KINDS:
            entry["tokens"][kind] += tokens[kind]
        prompt_tokens = tokens["input"] + tokens["cache_write_5m"] + tokens["cache_write_1h"] + tokens["cache_read"]
        price = price_for(model, prompt_tokens)
        if price is None:
            entry["priced"] = False
        else:
            entry["usd"] += sum(tokens[kind] * rate for kind, rate in zip(TOKEN_KINDS, price)) / 1_000_000
    total_tokens = 0
    total_usd = 0.0
    partial = False
    by_model = {}
    for model, entry in sorted(models.items()):
        tokens = entry["tokens"]
        model_tokens = sum(tokens.values())
        total_tokens += model_tokens
        usd = entry["usd"] if entry["priced"] else None
        if usd is None:
            partial = True
        else:
            total_usd += usd
        by_model[model] = {**tokens, "tokens": model_tokens, "usd": usd}
    return {"usd": total_usd, "tokens": total_tokens, "partial": partial, "models": by_model}


def subagent_log_paths(session_log_path):
    """The logs of the subagents a session started, kept in a folder named after the session log without its extension."""
    folder = os.path.splitext(session_log_path)[0]
    return sorted(glob.glob(os.path.join(glob.escape(folder), "subagents", "agent-*.jsonl")))


class SessionCostReader:
    """Reads the cost of one session and its subagents, re-reading only the logs that have changed."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._per_file = {}
        self._context_cache = None

    def _responses_of(self, path):
        try:
            info = os.stat(path)
            stamp = (info.st_mtime_ns, info.st_size)
        except OSError:
            return {}
        cached = self._per_file.get(path)
        if cached is None or cached[0] != stamp:
            cached = (stamp, read_responses(path))
            self._per_file[path] = cached
        return cached[1]

    def read(self):
        with self._lock:
            paths = [self.path] + subagent_log_paths(self.path)
            self._per_file = {path: cached for path, cached in self._per_file.items() if path in paths}
            responses = {}
            for path in paths:
                responses.update(self._responses_of(path))
            return summarise_responses(responses.values())

    def read_context_tokens(self):
        """The size of the session's current context window, re-read only when the session log has changed."""
        with self._lock:
            try:
                info = os.stat(self.path)
                stamp = (info.st_mtime_ns, info.st_size)
            except OSError:
                return None
            if self._context_cache is None or self._context_cache[0] != stamp:
                self._context_cache = (stamp, read_context_tokens(self.path))
            return self._context_cache[1]
