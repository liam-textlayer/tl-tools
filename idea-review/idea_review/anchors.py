"""Quote anchors for review threads.

An anchor pins the quoted text together with the text around it. After the file is edited, the
anchor is located again: an exact quote that moved is followed, a quote that is gone or that
cannot be told apart from a repeat is reported as outdated.
"""

from dataclasses import dataclass

CONTEXT_CHARS = 64
MIN_CONTEXT_SCORE = 8
MAX_CANDIDATES = 200


@dataclass(frozen=True)
class Anchor:
    quote: str
    prefix: str
    suffix: str
    start: int


@dataclass(frozen=True)
class Location:
    state: str
    start: int = None
    end: int = None
    reason: str = None


def build_anchor(content, start, end):
    """Capture the quote at content[start:end] with the text surrounding it."""
    return Anchor(
        quote=content[start:end],
        prefix=content[max(0, start - CONTEXT_CHARS):start],
        suffix=content[end:end + CONTEXT_CHARS],
        start=start,
    )


def _common_suffix_length(left, right):
    count = 0
    while count < min(len(left), len(right)) and left[-1 - count] == right[-1 - count]:
        count += 1
    return count


def _common_prefix_length(left, right):
    count = 0
    while count < min(len(left), len(right)) and left[count] == right[count]:
        count += 1
    return count


def _find_candidates(content, quote):
    candidates = []
    position = content.find(quote)
    while position != -1 and len(candidates) <= MAX_CANDIDATES:
        candidates.append(position)
        position = content.find(quote, position + 1)
    return candidates


def _context_score(content, anchor, position):
    end = position + len(anchor.quote)
    before = content[max(0, position - len(anchor.prefix)):position]
    after = content[end:end + len(anchor.suffix)]
    return _common_suffix_length(before, anchor.prefix) + _common_prefix_length(after, anchor.suffix)


def locate(content, anchor):
    """Find where the anchor's quote currently sits in content.

    A single occurrence is followed wherever it moved. Several occurrences are told apart by how
    much of the stored surrounding text matches; if no occurrence wins clearly the anchor is
    reported as ambiguous rather than attached to a guess.
    """
    quote = anchor.quote
    candidates = _find_candidates(content, quote)
    if not candidates:
        return Location("outdated", reason="missing")
    if len(candidates) == 1:
        return Location("current", candidates[0], candidates[0] + len(quote))
    if len(candidates) > MAX_CANDIDATES:
        return Location("outdated", reason="ambiguous")

    scored = sorted(((_context_score(content, anchor, c), c) for c in candidates), reverse=True)
    best_score, best_position = scored[0]
    runner_up_score = scored[1][0]
    needed = min(MIN_CONTEXT_SCORE, len(anchor.prefix) + len(anchor.suffix))
    if best_score >= needed and best_score > runner_up_score:
        return Location("current", best_position, best_position + len(quote))

    full_context = len(anchor.prefix) + len(anchor.suffix)
    tied = [c for score, c in scored if score == best_score]
    if best_score == full_context and anchor.start in tied:
        return Location("current", anchor.start, anchor.start + len(quote))
    return Location("outdated", reason="ambiguous")


def utf16_to_index(text, utf16_offset):
    """Convert a UTF-16 code unit offset (as used by browsers) to a string index, or None if invalid."""
    data = text.encode("utf-16-le")
    if utf16_offset < 0 or 2 * utf16_offset > len(data):
        return None
    try:
        return len(data[:2 * utf16_offset].decode("utf-16-le"))
    except UnicodeDecodeError:
        return None


def index_to_utf16(text, index):
    """Convert a string index to a UTF-16 code unit offset."""
    return len(text[:index].encode("utf-16-le")) // 2


def line_span(content, start, end):
    """Return the 1-based inclusive first and last line numbers covered by content[start:end]."""
    first = content.count("\n", 0, start) + 1
    last_char = max(start, end - 1)
    last = content.count("\n", 0, last_char) + 1
    return first, last
