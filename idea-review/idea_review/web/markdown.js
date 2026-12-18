/* Markdown for the review page. lineKinds classifies source lines for the source view. parse
   turns the file into a block tree using the CommonMark and GitHub-flavoured parser in the global
   MD. Every text run is a verbatim slice of the file at its exact UTF-16 offset, so a selection in
   the rendered page maps back to the source. Syntax characters (markers, fences, escapes, link
   targets) are dropped from the runs. Raw HTML is shown as source text, except a block holding one
   <iframe src="relative/path"></iframe> element, which becomes an "iframe" block carrying only its
   relative src and pixel height. A character reference such as
   &amp; becomes a "decoded" node holding the shown character and the source range it replaces. A
   $...$ or $$...$$ equation becomes one atomic "math" node holding the whole source range
   (delimiters included) and its KaTeX HTML. A fenced "code" block carries its fence language and,
   when Prism knows that language, its highlighted HTML. */
(function (root) {
  "use strict";

  var IFRAME_ELEMENT = /^<iframe((?:\s[^<>]*)?)>\s*<\/iframe>$/i;
  var ABSOLUTE_OR_ROOTED = /^(?:[a-z][a-z0-9+.-]*:|[\\/])/i;
  var DEFAULT_IFRAME_HEIGHT = 600;

  /** Return Prism's HTML for a code block whose language Prism knows (a language, "diff", or
      "diff-<language>"), or null when the language is unknown, empty, or highlighting fails. */
  function highlightedCodeHtml(language, value) {
    var prism = MD.Prism;
    if (!language || !prism) {
      return null;
    }
    function grammarOf(name) {
      var grammar = Object.prototype.hasOwnProperty.call(prism.languages, name) ? prism.languages[name] : null;
      return grammar && typeof grammar === "object" ? grammar : null;
    }
    var name = language.toLowerCase();
    var diffOf = /^diff-(.+)$/.exec(name);
    var grammar = diffOf ? grammarOf("diff") : grammarOf(name);
    if (!grammar || (diffOf && !grammarOf(diffOf[1]))) {
      return null;
    }
    try {
      return prism.highlight(value, grammar, name);
    } catch (error) {
      return null;
    }
  }

  /** Return the value of a quoted attribute in an element's attribute text, or null when it is absent. */
  function attributeValue(attributes, name) {
    var found = new RegExp("(?:^|\\s)" + name + "\\s*=\\s*(?:\"([^\"]*)\"|'([^']*)')", "i").exec(attributes);
    if (!found) {
      return null;
    }
    return found[1] !== undefined ? found[1] : found[2];
  }

  /** Return an iframe block for a raw HTML block that is one iframe with a relative src, else null. */
  function iframeBlock(html) {
    var element = IFRAME_ELEMENT.exec(html.trim());
    if (!element) {
      return null;
    }
    var src = attributeValue(element[1], "src");
    if (src === null || src === "" || ABSOLUTE_OR_ROOTED.test(src)) {
      return null;
    }
    var height = attributeValue(element[1], "height");
    return { type: "iframe", src: src, height: height !== null && /^\d+$/.test(height) && Number(height) > 0 ? Number(height) : DEFAULT_IFRAME_HEIGHT };
  }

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

  var PUNCTUATION = /[!-\/:-@\[-`{-~]/;
  var CHARACTER_REFERENCE = /&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});/y;
  var OPENING_FENCE = /^ {0,3}(?:`{3,}|~{3,})/;
  var ERROR_MESSAGE = "Markdown library failed to load";

  function textRun(start, text) {
    return { type: "text", start: start, text: text };
  }

  /** KaTeX markup for one equation; invalid LaTeX renders as error-styled source. Null if KaTeX itself fails. */
  function renderEquation(source, display) {
    try {
      return MD.renderKatex(source, { displayMode: display, throwOnError: false });
    } catch (error) {
      return null;
    }
  }

  function mathNode(node, display) {
    return {
      type: "math",
      start: node.position.start.offset,
      end: node.position.end.offset,
      display: display,
      source: node.value,
      html: renderEquation(node.value, display),
    };
  }

  /** Join text runs that are adjacent in the file so raw HTML and the text around it stay in one run. */
  function mergeAdjacentRuns(nodes) {
    var merged = [];
    nodes.forEach(function (node) {
      var last = merged[merged.length - 1];
      if (last && last.type === "text" && node.type === "text" && last.start + last.text.length === node.start) {
        merged[merged.length - 1] = textRun(last.start, last.text + node.text);
      } else {
        merged.push(node);
      }
    });
    return merged;
  }

  /** Convert a parsed mdast tree into the block tree; content is the file text the tree was parsed from. */
  function convert(content, tree) {
    var quoteDepth = 0;
    var definitions = {};
    var decodedCache = {};

    function collectDefinitions(node) {
      if (node.type === "definition") {
        definitions[node.identifier] = node.url;
      }
      (node.children || []).forEach(collectDefinitions);
    }
    collectDefinitions(tree);

    function decodeReference(source) {
      if (!(source in decodedCache)) {
        var parsed = MD.fromMarkdown(source);
        var paragraph = parsed.children[0];
        var only = paragraph && paragraph.type === "paragraph" && paragraph.children.length === 1 ? paragraph.children[0] : null;
        decodedCache[source] = only && only.type === "text" ? only.value : source;
      }
      return decodedCache[source];
    }

    /** Nodes for the file range [from, to): runs of source text, with escapes dropped and, when
        decoding, character references replaced by decoded nodes. Container prefixes at the start of
        continuation lines are skipped. */
    function sourceNodes(from, to, decoding) {
      var nodes = [];
      var runStart = from;
      var at = from;
      function flush(upTo) {
        if (upTo > runStart) {
          nodes.push(textRun(runStart, content.slice(runStart, upTo)));
        }
      }
      while (at < to) {
        var ch = content[at];
        if (decoding && ch === "\\" && at + 1 < to && PUNCTUATION.test(content[at + 1])) {
          flush(at);
          runStart = at + 1;
          at += 2;
          continue;
        }
        if (decoding && ch === "&") {
          CHARACTER_REFERENCE.lastIndex = at;
          var match = CHARACTER_REFERENCE.exec(content);
          if (match && at + match[0].length <= to) {
            var shown = decodeReference(match[0]);
            if (shown !== match[0]) {
              flush(at);
              nodes.push({ type: "decoded", start: at, end: at + match[0].length, text: shown });
              at += match[0].length;
              runStart = at;
              continue;
            }
          }
        }
        if (ch === "\n") {
          at++;
          flush(at);
          while (at < to && (content[at] === " " || content[at] === "\t" || (quoteDepth > 0 && content[at] === ">"))) {
            at++;
          }
          runStart = at;
          continue;
        }
        at++;
      }
      flush(to);
      return mergeAdjacentRuns(nodes);
    }

    function inlineChildren(parent) {
      var out = [];
      parent.children.forEach(function (node) {
        out.push.apply(out, inlineNode(node));
      });
      return mergeAdjacentRuns(out);
    }

    function imageAltEnd(node) {
      var at = node.position.start.offset + 2;
      var end = node.position.end.offset;
      var depth = 0;
      while (at < end) {
        var ch = content[at];
        if (ch === "\\") {
          at += 2;
          continue;
        }
        if (ch === "[") {
          depth++;
        } else if (ch === "]") {
          if (depth === 0) {
            break;
          }
          depth--;
        }
        at++;
      }
      return Math.min(at, end);
    }

    function inlineNode(node) {
      var start = node.position.start.offset;
      var end = node.position.end.offset;
      switch (node.type) {
        case "text":
          return sourceNodes(start, end, true);
        case "html":
          return sourceNodes(start, end, false);
        case "emphasis":
          return [{ type: "em", children: inlineChildren(node) }];
        case "strong":
          return [{ type: "strong", children: inlineChildren(node) }];
        case "delete":
          return [{ type: "del", children: inlineChildren(node) }];
        case "break":
          return [{ type: "break" }];
        case "inlineCode":
          var ticks = /^`+/.exec(content.slice(start, end))[0].length;
          return [{ type: "code", children: sourceNodes(start + ticks, end - ticks, false) }];
        case "link":
          return [{ type: "link", image: false, href: node.url, children: inlineChildren(node) }];
        case "linkReference":
          return [{ type: "link", image: false, href: definitions[node.identifier] || "", children: inlineChildren(node) }];
        case "image":
          return [{ type: "link", image: true, href: node.url, children: sourceNodes(start + 2, imageAltEnd(node), true) }];
        case "imageReference":
          return [{ type: "link", image: true, href: definitions[node.identifier] || "", children: sourceNodes(start + 2, imageAltEnd(node), true) }];
        case "inlineMath":
          return [mathNode(node, false)];
        case "footnoteReference":
          return [{ type: "footnoteRef", children: sourceNodes(start + 2, end - 1, false) }];
        default:
          return [];
      }
    }

    function codeLines(node) {
      if (node.value === "") {
        return [];
      }
      var start = node.position.start.offset;
      var end = node.position.end.offset;
      var sourceLines = [];
      var lineStart = start;
      while (lineStart <= end) {
        var newline = content.indexOf("\n", lineStart);
        var lineEnd = newline === -1 || newline > end ? end : newline;
        sourceLines.push({ start: lineStart, text: content.slice(lineStart, lineEnd) });
        lineStart = lineEnd + 1;
      }
      var fenced = OPENING_FENCE.test(content.slice(start, end));
      var first = fenced ? 1 : 0;
      return node.value.split("\n").map(function (valueLine, index) {
        var source = sourceLines[first + index] || { start: end, text: "" };
        var shared = 0;
        while (
          shared < valueLine.length &&
          shared < source.text.length &&
          valueLine[valueLine.length - 1 - shared] === source.text[source.text.length - 1 - shared]
        ) {
          shared++;
        }
        return { start: source.start + source.text.length - shared, text: source.text.slice(source.text.length - shared) };
      });
    }

    function cell(node) {
      return { children: inlineChildren(node) };
    }

    function blockChildren(parent) {
      var out = [];
      parent.children.forEach(function (node) {
        var block = blockNode(node);
        if (block) {
          out.push(block);
        }
      });
      return out;
    }

    function blockNode(node) {
      switch (node.type) {
        case "heading":
          return { type: "heading", level: node.depth, children: inlineChildren(node) };
        case "paragraph":
          return { type: "paragraph", children: inlineChildren(node) };
        case "html":
          return iframeBlock(node.value) || { type: "paragraph", children: sourceNodes(node.position.start.offset, node.position.end.offset, false) };
        case "math":
          return mathNode(node, true);
        case "thematicBreak":
          return { type: "rule" };
        case "code":
          return { type: "code", lines: codeLines(node), language: node.lang || "", highlightedHtml: highlightedCodeHtml(node.lang, node.value) };
        case "blockquote":
          quoteDepth++;
          var quote = { type: "quote", blocks: blockChildren(node) };
          quoteDepth--;
          return quote;
        case "list":
          return {
            type: "list",
            ordered: node.ordered === true,
            start: node.ordered === true ? node.start : undefined,
            items: node.children.map(function (item) {
              var entry = { blocks: blockChildren(item) };
              if (typeof item.checked === "boolean") {
                entry.checked = item.checked;
              }
              return entry;
            }),
          };
        case "table":
          return {
            type: "table",
            align: node.align || [],
            head: node.children[0].children.map(cell),
            rows: node.children.slice(1).map(function (row) {
              return row.children.map(cell);
            }),
          };
        case "footnoteDefinition":
          return { type: "footnoteDefinition", label: node.label || node.identifier, blocks: blockChildren(node) };
        default:
          return null;
      }
    }

    return blockChildren(tree);
  }

  function parseTree(content) {
    if (typeof MD === "undefined") {
      throw new Error(ERROR_MESSAGE);
    }
    return MD.fromMarkdown(content, {
      extensions: [MD.gfm(), MD.math()],
      mdastExtensions: [MD.gfmFromMarkdown(), MD.mathFromMarkdown()],
    });
  }

  /** Parse a whole file's content into blocks whose text runs carry their exact file offsets. */
  function parse(content) {
    return convert(content, parseTree(content));
  }

  /** The source range of every equation in the file, delimiters included, in document order. */
  function equationRanges(content) {
    var ranges = [];
    function walk(node) {
      if (node.type === "inlineMath" || node.type === "math") {
        ranges.push({ start: node.position.start.offset, end: node.position.end.offset });
      }
      (node.children || []).forEach(walk);
    }
    walk(parseTree(content));
    return ranges;
  }

  /** The plain text an inline node shows, with formatting markers dropped. */
  function plainText(node) {
    if (node.type === "text" || node.type === "inlineCode" || node.type === "inlineMath") {
      return node.value;
    }
    if (node.type === "image" || node.type === "imageReference") {
      return node.alt || "";
    }
    return (node.children || []).map(plainText).join("");
  }

  /** Every heading in document order as {level, text, line} with a 1-based source line and plain text.
      Headings inside footnote definitions are left out because they render apart from the body. */
  function headings(content) {
    var found = [];
    function walk(node) {
      if (node.type === "footnoteDefinition") {
        return;
      }
      if (node.type === "heading") {
        found.push({ level: node.depth, text: plainText(node).trim(), line: node.position.start.line });
        return;
      }
      (node.children || []).forEach(walk);
    }
    walk(parseTree(content));
    return found;
  }

  var LINK_PROTOCOLS = ["http:", "https:"];
  var BLOCK_CONTAINERS = ["root", "blockquote", "list", "listItem", "footnoteDefinition", "table"];

  /** The leaf blocks (paragraphs, headings, code, table rows, ...) that overlap source lines first..last
      (1-based, inclusive), in document order, as {type, startLine, endLine, start, end} with file offsets. */
  function blocksOnLines(content, first, last) {
    var found = [];
    function walk(node) {
      var position = node.position;
      if (!position || position.start.line > last || position.end.line < first) {
        return;
      }
      if (BLOCK_CONTAINERS.indexOf(node.type) !== -1) {
        (node.children || []).forEach(walk);
        return;
      }
      found.push({
        type: node.type,
        startLine: position.start.line,
        endLine: position.end.line,
        start: position.start.offset,
        end: position.end.offset,
      });
    }
    walk(parseTree(content));
    return found;
  }

  /** The anchor attributes for a Markdown link target resolved against the page URL, or null when the
      target is empty or is not an http(s) or relative URL. */
  function linkAttributes(href, base) {
    if (!href) {
      return null;
    }
    var resolved;
    try {
      resolved = new URL(href, base);
    } catch (error) {
      return null;
    }
    if (LINK_PROTOCOLS.indexOf(resolved.protocol) === -1) {
      return null;
    }
    return { href: resolved.href, target: "_blank", rel: "noopener" };
  }

  var api = { lineKinds: lineKinds, parse: parse, equationRanges: equationRanges, headings: headings, blocksOnLines: blocksOnLines, linkAttributes: linkAttributes };
  if (typeof module !== "undefined") {
    module.exports = api;
  } else {
    root.Markdown = api;
  }
})(this);
