"""Word-level difference between the last accepted text and the current text."""

import difflib
import re

TOKEN_PATTERN = re.compile(r"\s+|\w+|[^\w\s]")
WORD_PATTERN = re.compile(r"\w+")
MAX_MATCHING_CELLS = 9_000_000


def _tokens(text):
    return TOKEN_PATTERN.findall(text)


def _count_words(text):
    return len(WORD_PATTERN.findall(text))


def _raw_segments(old_tokens, new_tokens):
    prefix = 0
    while prefix < min(len(old_tokens), len(new_tokens)) and old_tokens[prefix] == new_tokens[prefix]:
        prefix += 1
    suffix = 0
    while (
        suffix < min(len(old_tokens), len(new_tokens)) - prefix
        and old_tokens[-1 - suffix] == new_tokens[-1 - suffix]
    ):
        suffix += 1
    old_mid = old_tokens[prefix:len(old_tokens) - suffix]
    new_mid = new_tokens[prefix:len(new_tokens) - suffix]

    segments = []
    if prefix:
        segments.append(("eq", "".join(old_tokens[:prefix])))
    if len(old_mid) * len(new_mid) > MAX_MATCHING_CELLS:
        segments.append(("del", "".join(old_mid)))
        segments.append(("add", "".join(new_mid)))
    else:
        matcher = difflib.SequenceMatcher(None, old_mid, new_mid, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                segments.append(("eq", "".join(old_mid[i1:i2])))
                continue
            if i2 > i1:
                segments.append(("del", "".join(old_mid[i1:i2])))
            if j2 > j1:
                segments.append(("add", "".join(new_mid[j1:j2])))
    if suffix:
        segments.append(("eq", "".join(old_tokens[len(old_tokens) - suffix:])))
    return [(kind, text) for kind, text in segments if text]


def _absorb_whitespace_between_changes(segments):
    """Turn whitespace-only matches sitting between two changes into part of the change."""
    result = []
    for index, (kind, text) in enumerate(segments):
        between_changes = 0 < index < len(segments) - 1 and segments[index - 1][0] != "eq" and segments[index + 1][0] != "eq"
        if kind == "eq" and text.isspace() and between_changes:
            result.append(("del", text))
            result.append(("add", text))
        else:
            result.append((kind, text))
    return result


def _group_changes(segments):
    """Merge each run of changes into one removal followed by one addition."""
    grouped = []
    removed = []
    added = []

    def flush():
        if removed:
            grouped.append(("del", "".join(removed)))
        if added:
            grouped.append(("add", "".join(added)))
        removed.clear()
        added.clear()

    for kind, text in segments:
        if kind == "del":
            removed.append(text)
        elif kind == "add":
            added.append(text)
        else:
            flush()
            if grouped and grouped[-1][0] == "eq":
                grouped[-1] = ("eq", grouped[-1][1] + text)
            else:
                grouped.append(("eq", text))
    flush()
    return grouped


def word_diff(old, new):
    """Diff old against new.

    Segments are in reading order with types "eq", "add" and "del"; the "eq" and "add" texts
    concatenate to exactly the new text and the "eq" and "del" texts to exactly the old text.
    """
    segments = _group_changes(_absorb_whitespace_between_changes(_raw_segments(_tokens(old), _tokens(new))))
    return {
        "segments": [{"type": kind, "text": text} for kind, text in segments],
        "added_words": sum(_count_words(text) for kind, text in segments if kind == "add"),
        "removed_words": sum(_count_words(text) for kind, text in segments if kind == "del"),
    }
