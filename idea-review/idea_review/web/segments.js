/* Pure helpers of the review page: cutting the document into lines and styled pieces, naming and
   matching keys, and filtering lists. All offsets are UTF-16 code units of the file content, which is
   what the browser and the server both use. */
(function (root) {
  "use strict";

  /** Split content into lines with their start and end offsets (end excludes the newline). */
  function splitLines(content) {
    var lines = [];
    var start = 0;
    while (start <= content.length) {
      var newline = content.indexOf("\n", start);
      var end = newline === -1 ? content.length : newline;
      lines.push({ start: start, end: end, text: content.slice(start, end) });
      if (newline === -1) {
        break;
      }
      start = newline + 1;
    }
    if (lines.length > 1 && lines[lines.length - 1].text === "") {
      lines.pop();
    }
    return lines;
  }

  /** Turn diff segments into added ranges and removed-text insertions, in current-text offsets. */
  function changesFromSegments(segments) {
    var added = [];
    var removed = [];
    var position = 0;
    segments.forEach(function (segment) {
      if (segment.type === "del") {
        removed.push({ at: position, text: segment.text });
        return;
      }
      if (segment.type === "add") {
        added.push({ start: position, end: position + segment.text.length });
      }
      position += segment.text.length;
    });
    return { added: added, removed: removed };
  }

  /** Make each unit (a source range) that a change touches changed as a whole: it becomes one added
      range, and removed text inside it moves to the unit's start. */
  function markUnitsChanged(changes, units) {
    var added = changes.added.slice();
    var removed = changes.removed.map(function (item) { return { at: item.at, text: item.text }; });
    units.forEach(function (unit) {
      var addedInside = changes.added.some(function (range) { return range.start < unit.end && range.end > unit.start; });
      var removedInside = removed.filter(function (item) { return item.at > unit.start && item.at < unit.end; });
      if (addedInside || removedInside.length) {
        added.push({ start: unit.start, end: unit.end });
        removedInside.forEach(function (item) { item.at = unit.start; });
      }
    });
    return { added: added, removed: removed };
  }

  /** Cut one line into pieces at every mark boundary; removed text is inserted at its offset. */
  function buildPieces(line, marks, removed) {
    var cuts = [line.start, line.end];
    marks.forEach(function (mark) {
      [mark.start, mark.end].forEach(function (cut) {
        if (cut > line.start && cut < line.end) {
          cuts.push(cut);
        }
      });
    });
    var insertions = removed.filter(function (item) {
      return item.at >= line.start && item.at <= line.end;
    });
    insertions.forEach(function (item) {
      cuts.push(item.at);
    });
    cuts = cuts.sort(function (a, b) { return a - b; }).filter(function (cut, index, all) {
      return index === 0 || cut !== all[index - 1];
    });

    var pieces = [];
    function addInsertions(offset) {
      insertions.forEach(function (item) {
        if (item.at === offset) {
          pieces.push({ type: "removed", at: offset, text: item.text });
        }
      });
    }
    for (var index = 0; index < cuts.length; index++) {
      addInsertions(cuts[index]);
      if (index + 1 < cuts.length) {
        var start = cuts[index];
        var end = cuts[index + 1];
        pieces.push({
          type: "text",
          start: start,
          end: end,
          marks: marks.filter(function (mark) { return mark.start < end && mark.end > start; }),
        });
      }
    }
    return pieces;
  }

  /* Splits threads into open, gone and resolved lists, each ordered by document position (unplaced last), then id.
     Gone threads are unresolved threads whose quote is no longer in the file. */
  function splitThreads(threads) {
    var rank = function (thread) { return thread.position.state === "current" ? thread.position.start : Infinity; };
    var sorted = threads.slice().sort(function (a, b) { return rank(a) - rank(b) || a.id - b.id; });
    var unresolved = sorted.filter(function (thread) { return thread.status !== "resolved"; });
    var isGone = function (thread) { return thread.position.state === "outdated" && thread.position.reason === "missing"; };
    return {
      open: unresolved.filter(function (thread) { return !isGone(thread); }),
      gone: unresolved.filter(isGone),
      resolved: sorted.filter(function (thread) { return thread.status === "resolved"; }),
    };
  }

  var LINE_FRAGMENT = /^#L(\d+)(?:-L(\d+))?$/;

  /** The 1-based inclusive source line range named by a URL fragment such as "#L5" or "#L3-L7", or null.
      A reversed range is put in order; line 0 is not a line. */
  function parseLineFragment(fragment) {
    var match = LINE_FRAGMENT.exec(fragment || "");
    if (!match) {
      return null;
    }
    var first = Number(match[1]);
    var last = match[2] === undefined ? first : Number(match[2]);
    if (first < 1 || last < 1) {
      return null;
    }
    return { start: Math.min(first, last), end: Math.max(first, last) };
  }

  /** Limit a size to the range min..max; when the range is inverted the minimum wins. */
  function clampSize(size, min, max) {
    return Math.round(Math.max(min, Math.min(max, size)));
  }

  var STALE_WORKING_SECONDS = 15 * 60;

  /** The header indicator for Claude's recorded state, or null for none; at and now are epoch seconds. */
  function claudeStatusLabel(claudeState, now) {
    if (!claudeState) {
      return null;
    }
    if (claudeState.state === "idle") {
      return { kind: "idle", text: "Claude is idle" };
    }
    if (claudeState.state === "working") {
      if (now - claudeState.at > STALE_WORKING_SECONDS) {
        return { kind: "stale", text: "Claude may have stopped" };
      }
      return { kind: "working", text: "Claude is working" };
    }
    return null;
  }

  var MODIFIER_KEYS = ["Control", "Shift", "Alt", "Meta", "CapsLock", "AltGraph"];

  /** The name of a key press in Emacs style ("n", "N", "C-x", "M-x", "C-S-Enter", "Escape"), or null
      for a press that is left to the browser: a lone modifier, a Cmd combination or text composition. */
  function keyStroke(event) {
    if (event.metaKey || event.isComposing || MODIFIER_KEYS.indexOf(event.key) !== -1) {
      return null;
    }
    var physical = /^Key([A-Z])$/.exec(event.code || "");
    var key = event.key;
    // Option changes the reported character, so the physical key names the letter.
    if (event.altKey && physical) {
      key = physical[1].toLowerCase();
    } else if (event.ctrlKey && key.length === 1) {
      key = key.toLowerCase();
    }
    var shift = event.shiftKey && (key.length > 1 || event.ctrlKey || event.altKey);
    return (event.ctrlKey ? "C-" : "") + (event.altKey ? "M-" : "") + (shift ? "S-" : "") + key;
  }

  var TYPING_SEQUENCES = ["C-c C-c", "C-x C-b", "C-g", "M-x", "Escape", "C-Enter", "C-S-Enter"];

  /** What a key press asks for. bindings lists {id, keys}, where a key is one stroke or two separated by
      a space; prefix is the first stroke already pressed or null; typing is true in a text field, where
      only the sequences in TYPING_SEQUENCES act. Returns {id} for a complete sequence, {prefix} when a
      second stroke is awaited, or null when nothing is bound. */
  function matchKey(bindings, prefix, stroke, typing) {
    var sequence = prefix ? prefix + " " + stroke : stroke;
    var usable = function (key) { return !typing || TYPING_SEQUENCES.indexOf(key) !== -1; };
    for (var index = 0; index < bindings.length; index++) {
      var keys = bindings[index].keys;
      if (keys.indexOf(sequence) !== -1 && usable(sequence)) {
        return { id: bindings[index].id };
      }
    }
    var awaited = !prefix && bindings.some(function (binding) {
      return binding.keys.some(function (key) { return key.indexOf(sequence + " ") === 0 && usable(key); });
    });
    return awaited ? { prefix: sequence } : null;
  }

  /** The items whose text holds every space-separated word of the query, ignoring case. */
  function filterByQuery(items, query, textOf) {
    var words = query.toLowerCase().split(/\s+/).filter(Boolean);
    return items.filter(function (item) {
      var text = textOf(item).toLowerCase();
      return words.every(function (word) { return text.indexOf(word) !== -1; });
    });
  }

  /** The index one step from current in a list of the given length, stopping at both ends; with no
      current item (-1) a step starts at the first one. */
  function stepIndex(current, step, length) {
    if (current < 0) {
      return length ? 0 : -1;
    }
    return Math.max(0, Math.min(length - 1, current + step));
  }

  /** Where a remembered {signature, index} is now among the signatures of a redrawn list: the equal
      signature nearest the old index, else the old index limited to the list; -1 for an empty list. */
  function findRemembered(signatures, remembered) {
    var best = -1;
    signatures.forEach(function (signature, index) {
      if (signature === remembered.signature && (best < 0 || Math.abs(index - remembered.index) < Math.abs(best - remembered.index))) {
        best = index;
      }
    });
    return best >= 0 ? best : Math.min(remembered.index, signatures.length - 1);
  }

  /** The text of the document's leading level-1 heading (first non-blank line), or null when the document does not start with one. */
  function leadingTitle(content) {
    var lines = content.split("\n");
    for (var index = 0; index < lines.length; index++) {
      if (lines[index].trim() === "") {
        continue;
      }
      var match = /^# +(\S.*)$/.exec(lines[index].replace(/\r$/, ""));
      return match ? match[1].trim() : null;
    }
    return null;
  }

  /** The name shown for a session: the manual name, else the leading heading, else the file name. */
  function displayName(manualName, heading, fileName) {
    return manualName || heading || fileName;
  }

  /** The pages in picker order: live ones first, then ended ones, the latest joined first within each. */
  function orderPages(pages) {
    return pages.slice().sort(function (first, second) {
      return Number(second.live) - Number(first.live) || second.joined - first.joined;
    });
  }

  /** The folder with a leading home directory written as "~". */
  function shortenHome(folder, home) {
    if (home && (folder === home || folder.indexOf(home + "/") === 0)) {
      return "~" + folder.slice(home.length);
    }
    return folder;
  }

  var STOPPED_MESSAGE = "This review is stopped. Run serve again with --resume to accept changes again.";
  var ENDED_MESSAGE = "This Claude session has ended. You can still write comments, but Claude will only see them if a session picks this page up again.";

  /** What the banner shows as {lines, error}. An unreachable server hides everything else; otherwise a
      failed action is listed above the one status that applies, stopped before ended. */
  function bannerContent(conditions) {
    if (conditions.unreachable) {
      return { lines: [conditions.unreachable], error: true };
    }
    var lines = conditions.actionError ? [conditions.actionError] : [];
    if (conditions.stopped) {
      lines.push(STOPPED_MESSAGE);
    } else if (conditions.ended) {
      lines.push(ENDED_MESSAGE);
    }
    return { lines: lines, error: Boolean(conditions.actionError) };
  }

  /** Whether any typed text would be lost by leaving. texts maps "new", "general" and "reply:<thread id>"
      to what is typed there; text for a thread that no longer exists does not count. */
  function hasUnsavedText(texts, threadIds) {
    return Object.keys(texts).some(function (key) {
      var reply = /^reply:(\d+)$/.exec(key);
      return texts[key].trim() !== "" && (!reply || threadIds.indexOf(Number(reply[1])) !== -1);
    });
  }

  var api = { orderPages: orderPages, shortenHome: shortenHome, bannerContent: bannerContent, hasUnsavedText: hasUnsavedText, displayName: displayName, leadingTitle: leadingTitle, keyStroke: keyStroke, matchKey: matchKey, filterByQuery: filterByQuery, stepIndex: stepIndex, findRemembered: findRemembered, claudeStatusLabel: claudeStatusLabel, clampSize: clampSize, parseLineFragment: parseLineFragment, splitLines: splitLines, changesFromSegments: changesFromSegments, markUnitsChanged: markUnitsChanged, buildPieces: buildPieces, splitThreads: splitThreads };
  if (typeof module !== "undefined") {
    module.exports = api;
  } else {
    root.Segments = api;
  }
})(this);
