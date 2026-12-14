/* Markdown for the review page. lineKinds classifies source lines for the source view. parse
   turns the file into a block tree whose text runs are verbatim slices of the file at their exact
   UTF-16 offsets, so a selection in the rendered page maps back to the source. Syntax characters
   (markers, fences, escapes, link targets) are dropped from the runs and no HTML is interpreted. */
(function (root) {
  "use strict";

  var FENCE = /^\s{0,3}(```|~~~)/;
  var HEADING = /^\s{0,3}(#{1,6})\s/;
  var QUOTE = /^\s{0,3}>/;
  var LIST = /^\s*([-*+]|\d+[.)])\s/;
  var RULE = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
  var TABLE = /^\s*\|.*\|\s*$/;

  /** Return one kind per line: h1-h6, fence, code, quote, list, rule, table, blank or text. */
  function lineKinds(lines) {
    var kinds = [];
    var inFence = false;
    lines.forEach(function (line) {
      if (FENCE.test(line)) {
        inFence = !inFence;
        kinds.push("fence");
      } else if (inFence) {
        kinds.push("code");
      } else if (!line.trim()) {
        kinds.push("blank");
      } else if (HEADING.test(line)) {
        kinds.push("h" + HEADING.exec(line)[1].length);
      } else if (QUOTE.test(line)) {
        kinds.push("quote");
      } else if (RULE.test(line)) {
        kinds.push("rule");
      } else if (LIST.test(line)) {
        kinds.push("list");
      } else if (TABLE.test(line)) {
        kinds.push("table");
      } else {
        kinds.push("text");
      }
    });
    return kinds;
  }

  var ATX = /^\s{0,3}(#{1,6})(?:\s+|$)/;
  var LIST_MARKER = /^(\s*)([-*+]|\d+[.)])(?:\s+|$)/;
  var BULLET_OR_FIRST = /^\s*([-*+]|1[.)])(?:\s+|$)/;
  var PUNCTUATION = /[\\`*_{}\[\]()#+\-.!<>|~"'&:;,=^$%@\/?]/;

  function record(start, text) {
    return { start: start, end: start + text.length, text: text };
  }

  function indentOf(text) {
    return /^\s*/.exec(text)[0].length;
  }

  function isBlank(line) {
    return !line.text.trim();
  }

  function startsBlock(line) {
    var text = line.text;
    return FENCE.test(text) || ATX.test(text) || QUOTE.test(text) || RULE.test(text) || BULLET_OR_FIRST.test(text);
  }

  /** Virtual text of a paragraph (lines joined by newlines) with the file offset of each character. */
  function virtualText(lines) {
    var text = "";
    var offsets = [];
    lines.forEach(function (line, index) {
      if (index > 0) {
        offsets.push(lines[index - 1].end);
        text += "\n";
      }
      for (var at = 0; at < line.text.length; at++) {
        offsets.push(line.start + at);
      }
      text += line.text;
    });
    return { text: text, offsets: offsets };
  }

  /** Emit text runs for virtual range [from, to), split wherever the file offsets stop being contiguous. */
  function runs(source, from, to) {
    var out = [];
    var begin = from;
    for (var at = from; at < to; at++) {
      var last = at + 1 === to;
      if (last || source.offsets[at + 1] !== source.offsets[at] + 1) {
        out.push({ type: "text", start: source.offsets[begin], text: source.text.slice(begin, at + 1) });
        begin = at + 1;
      }
    }
    return out;
  }

  function findClosing(text, marker, from, limit) {
    var at = from;
    while (at < limit) {
      if (text[at] === "\\") {
        at += 2;
        continue;
      }
      if (text[at] === "`") {
        var width = /^`+/.exec(text.slice(at))[0].length;
        var close = text.indexOf("`".repeat(width), at + width);
        at = close === -1 ? at + width : close + width;
        continue;
      }
      if (text.startsWith(marker, at)) {
        var before = text[at - 1];
        var after = text[at + marker.length];
        var flanking = before !== undefined && /\S/.test(before) && at > from;
        var doubled = marker.length === 1 && (after === marker || before === marker);
        var wordInside = marker[0] === "_" && after !== undefined && /\w/.test(after);
        if (flanking && !doubled && !wordInside) {
          return at;
        }
      }
      at++;
    }
    return -1;
  }

  /** Parse inline Markdown inside virtual range [from, to) into text, code, em, strong and link nodes. */
  function inline(source, from, to) {
    var text = source.text;
    var nodes = [];
    var plainFrom = from;
    function flush(upTo) {
      if (upTo > plainFrom) {
        nodes.push.apply(nodes, runs(source, plainFrom, upTo));
      }
    }
    var at = from;
    while (at < to) {
      var ch = text[at];
      if (ch === "\\" && at + 1 < to && PUNCTUATION.test(text[at + 1])) {
        flush(at);
        nodes.push.apply(nodes, runs(source, at + 1, at + 2));
        at += 2;
        plainFrom = at;
        continue;
      }
      if (ch === "`") {
        var width = /^`+/.exec(text.slice(at, to))[0].length;
        var close = text.indexOf("`".repeat(width), at + width);
        if (close !== -1 && close < to) {
          flush(at);
          nodes.push({ type: "code", children: runs(source, at + width, close) });
          at = close + width;
          plainFrom = at;
          continue;
        }
        at += width;
        continue;
      }
      var emphasis = null;
      if ((ch === "*" || ch === "_") && at + 1 < to && /\S/.test(text[at + 1])) {
        var marker = text[at + 1] === ch ? ch + ch : ch;
        var prior = text[at - 1];
        var openable = ch === "*" || prior === undefined || !/\w/.test(prior);
        var end = openable ? findClosing(text, marker, at + marker.length, to) : -1;
        if (end !== -1 && end > at + marker.length) {
          emphasis = { marker: marker, end: end };
        }
      }
      if (emphasis) {
        flush(at);
        var size = emphasis.marker.length;
        nodes.push({ type: size === 2 ? "strong" : "em", children: inline(source, at + size, emphasis.end) });
        at = emphasis.end + size;
        plainFrom = at;
        continue;
      }
      var imageMark = ch === "!" && text[at + 1] === "[" ? 1 : 0;
      if (ch === "[" || imageMark) {
        var open = at + imageMark;
        var closeBracket = -1;
        var depth = 0;
        for (var scan = open; scan < to; scan++) {
          if (text[scan] === "\\") {
            scan++;
          } else if (text[scan] === "[") {
            depth++;
          } else if (text[scan] === "]" && --depth === 0) {
            closeBracket = scan;
            break;
          }
        }
        var target = closeBracket !== -1 && text[closeBracket + 1] === "(" ? text.indexOf(")", closeBracket + 2) : -1;
        if (target !== -1 && target < to) {
          flush(at);
          nodes.push({
            type: "link",
            image: imageMark === 1,
            href: text.slice(closeBracket + 2, target).trim(),
            children: inline(source, open + 1, closeBracket),
          });
          at = target + 1;
          plainFrom = at;
          continue;
        }
      }
      at++;
    }
    flush(to);
    return nodes;
  }

  function paragraphInline(lines) {
    var trimmed = lines.map(function (line) {
      var lead = indentOf(line.text);
      return record(line.start + lead, line.text.trim());
    });
    var source = virtualText(trimmed);
    return inline(source, 0, source.text.length);
  }

  function stripPrefix(line, width) {
    return record(line.start + width, line.text.slice(width));
  }

  function parseFence(lines, index) {
    var marker = FENCE.exec(lines[index].text)[1];
    var code = [];
    var next = index + 1;
    while (next < lines.length && !new RegExp("^\\s{0,3}" + marker + "\\s*$").test(lines[next].text)) {
      code.push(lines[next]);
      next++;
    }
    return { block: { type: "code", lines: code }, next: next + 1 };
  }

  function parseQuote(lines, index) {
    var inner = [];
    var next = index;
    while (next < lines.length && QUOTE.test(lines[next].text)) {
      var line = lines[next];
      var width = /^\s{0,3}>\s?/.exec(line.text)[0].length;
      inner.push(stripPrefix(line, width));
      next++;
    }
    return { block: { type: "quote", blocks: parseBlocks(inner) }, next: next };
  }

  function parseList(lines, index) {
    var first = LIST_MARKER.exec(lines[index].text);
    var ordered = /\d/.test(first[2]);
    var items = [];
    var next = index;
    while (next < lines.length) {
      var marker = LIST_MARKER.exec(lines[next].text);
      if (!marker || marker[1].length > first[1].length || RULE.test(lines[next].text)) {
        break;
      }
      var baseIndent = marker[1].length;
      var contentIndent = marker[0].length;
      var body = [stripPrefix(lines[next], contentIndent)];
      next++;
      while (next < lines.length) {
        var line = lines[next];
        if (isBlank(line)) {
          var ahead = next + 1;
          while (ahead < lines.length && isBlank(lines[ahead])) {
            ahead++;
          }
          if (ahead < lines.length && indentOf(lines[ahead].text) > baseIndent) {
            body.push(stripPrefix(line, Math.min(line.text.length, contentIndent)));
            next++;
            continue;
          }
          break;
        }
        var indent = indentOf(line.text);
        var lazy = indent <= baseIndent && !startsBlock(line) && !LIST_MARKER.test(line.text) && !isBlank(body[body.length - 1]);
        if (indent > baseIndent || lazy) {
          body.push(stripPrefix(line, Math.min(indent, contentIndent)));
          next++;
          continue;
        }
        break;
      }
      items.push({ blocks: parseBlocks(body) });
    }
    return { block: { type: "list", ordered: ordered, items: items }, next: next };
  }

  /** Parse file lines ({start, end, text}) into blocks: heading, paragraph, quote, list, code and rule. */
  function parseBlocks(lines) {
    var blocks = [];
    var index = 0;
    while (index < lines.length) {
      var line = lines[index];
      var result;
      if (isBlank(line)) {
        index++;
        continue;
      }
      if (FENCE.test(line.text)) {
        result = parseFence(lines, index);
      } else if (ATX.test(line.text)) {
        var lead = ATX.exec(line.text)[0].length;
        var level = ATX.exec(line.text)[1].length;
        var title = line.text.slice(lead).replace(/\s+#+\s*$/, "").replace(/\s+$/, "");
        var source = virtualText([record(line.start + lead, title)]);
        result = { block: { type: "heading", level: level, children: inline(source, 0, title.length) }, next: index + 1 };
      } else if (RULE.test(line.text)) {
        result = { block: { type: "rule" }, next: index + 1 };
      } else if (QUOTE.test(line.text)) {
        result = parseQuote(lines, index);
      } else if (LIST_MARKER.test(line.text)) {
        result = parseList(lines, index);
      } else {
        var end = index + 1;
        while (end < lines.length && !isBlank(lines[end]) && !startsBlock(lines[end])) {
          end++;
        }
        result = { block: { type: "paragraph", children: paragraphInline(lines.slice(index, end)) }, next: end };
      }
      blocks.push(result.block);
      index = result.next;
    }
    return blocks;
  }

  /** Parse a whole file's content into blocks whose text runs carry their exact file offsets. */
  function parse(content) {
    var lines = [];
    var start = 0;
    content.split("\n").forEach(function (text) {
      lines.push(record(start, text));
      start += text.length + 1;
    });
    return parseBlocks(lines);
  }

  var api = { lineKinds: lineKinds, parse: parse };
  if (typeof module !== "undefined") {
    module.exports = api;
  } else {
    root.Markdown = api;
  }
})(this);
