/* Pure helpers that cut the document into lines and styled pieces. All offsets are UTF-16 code
   units of the file content, which is what the browser and the server both use. */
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

  /* Splits threads into open and resolved lists, each ordered by document position (unplaced last), then id. */
  function splitThreads(threads) {
    var rank = function (thread) { return thread.position.state === "current" ? thread.position.start : Infinity; };
    var sorted = threads.slice().sort(function (a, b) { return rank(a) - rank(b) || a.id - b.id; });
    return {
      open: sorted.filter(function (thread) { return thread.status !== "resolved"; }),
      resolved: sorted.filter(function (thread) { return thread.status === "resolved"; }),
    };
  }

  var api = { splitLines: splitLines, changesFromSegments: changesFromSegments, buildPieces: buildPieces, splitThreads: splitThreads };
  if (typeof module !== "undefined") {
    module.exports = api;
  } else {
    root.Segments = api;
  }
})(this);
