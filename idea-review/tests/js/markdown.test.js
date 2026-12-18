const test = require("node:test");
const assert = require("node:assert");
const path = require("node:path");
require("./load-markdown-lib.js");
const Markdown = require(path.join(__dirname, "..", "..", "idea_review", "web", "markdown.js"));

const SAMPLE = [
  "# Title *em* **strong** ~~gone~~ `code`",
  "",
  "Text with [a link](http://x.example/a) and <http://auto.example> and www.lit.example and ![the alt](pic.png).",
  "Escaped \\*star\\* and an entity &amp; &#169; and an emoji \u{1F600} end.  ",
  "Hard break above, raw <b>html</b> inline.[^n]",
  "",
  "- one",
  "  - nested",
  "- [ ] open task",
  "- [x] done task",
  "",
  "> quote",
  "> - inside quote",
  "",
  "```js",
  "let a = 1;",
  "",
  "let b = 2;",
  "```",
  "",
  "---",
  "",
  "| Left | *Mid* | Right |",
  "|:-----|:-----:|------:|",
  "| **a** | `b` | c \\| d |",
  "| x | y | z |",
  "",
  "<div>",
  "raw block",
  "</div>",
  "",
  "[^n]: The note.",
  "",
].join("\n");

function inlineNodes(nodes) {
  return nodes.flatMap((node) => [node].concat(node.children ? inlineNodes(node.children) : []));
}

function blockInlines(blocks) {
  return blocks.flatMap((block) => {
    if (block.type === "table") {
      return inlineNodes([].concat(block.head, ...block.rows).flatMap((cell) => cell.children));
    }
    if (block.children) {
      return inlineNodes(block.children);
    }
    if (block.blocks) {
      return blockInlines(block.blocks);
    }
    if (block.items) {
      return block.items.flatMap((item) => blockInlines(item.blocks));
    }
    return (block.lines || []).map((line) => ({ type: "text", start: line.start, text: line.text }));
  });
}

test("a document using every feature yields the expected blocks", () => {
  const blocks = Markdown.parse(SAMPLE);
  assert.deepStrictEqual(
    blocks.map((block) => block.type),
    ["heading", "paragraph", "list", "quote", "code", "rule", "table", "paragraph", "footnoteDefinition"]
  );
  const list = blocks[2];
  assert.deepStrictEqual(list.items.map((item) => item.checked), [undefined, false, true]);
  assert.strictEqual(list.items[0].blocks[1].type, "list");
  assert.strictEqual(blocks[3].blocks[1].type, "list");
  assert.deepStrictEqual(blocks[4].lines.map((line) => line.text), ["let a = 1;", "", "let b = 2;"]);
  const table = blocks[6];
  assert.deepStrictEqual(table.align, ["left", "center", "right"]);
  assert.strictEqual(table.head.length, 3);
  assert.strictEqual(table.rows.length, 2);
  const types = new Set(blockInlines(blocks).map((node) => node.type));
  ["em", "strong", "del", "code", "link", "break", "footnoteRef", "decoded"].forEach((type) => assert.ok(types.has(type), type));
  const links = blockInlines(blocks).filter((node) => node.type === "link");
  assert.deepStrictEqual(links.map((link) => [link.image, link.href]), [
    [false, "http://x.example/a"],
    [false, "http://auto.example"],
    [false, "http://www.lit.example"],
    [true, "pic.png"],
  ]);
});

test("every ordinary run is a verbatim slice and syntax never appears in runs", () => {
  const runs = blockInlines(Markdown.parse(SAMPLE)).filter((node) => node.type === "text");
  assert.ok(runs.length > 20);
  runs.forEach((run) => assert.strictEqual(SAMPLE.substr(run.start, run.text.length), run.text));
  const shown = runs.map((run) => run.text).join("|");
  ["**", "~~", "](", "[^", "\\*", "\\|", "[ ]", "[x]", "```", "|:--"].forEach((marker) => assert.ok(!shown.includes(marker), marker));
  assert.ok(shown.includes("<b>html</b>"));
  assert.ok(shown.includes("<div>"));
  assert.ok(runs.some((run) => run.text.includes("\u{1F600}")));
  assert.ok(runs.some((run) => run.text === "*star*" || run.text.startsWith("*star")));
  assert.ok(runs.some((run) => run.text === "c | d" || run.text.includes("|")));
});

test("decoded nodes cover exactly the character reference and show the decoded character", () => {
  const decoded = blockInlines(Markdown.parse(SAMPLE)).filter((node) => node.type === "decoded");
  assert.deepStrictEqual(
    decoded.map((node) => [SAMPLE.slice(node.start, node.end), node.text]),
    [["&amp;", "&"], ["&#169;", "©"]]
  );
});

test("ordinary and decoded nodes tile each paragraph in order without overlap", () => {
  const content = "a &amp; b \\# c &#x1F600; d &bogus; e\nnext &lt;line\n";
  const nodes = blockInlines(Markdown.parse(content));
  let cursor = 0;
  nodes.forEach((node) => {
    const end = node.type === "decoded" ? node.end : node.start + node.text.length;
    assert.ok(node.start >= cursor, "overlap at " + node.start);
    cursor = end;
  });
  const shown = nodes.map((node) => node.text).join("");
  assert.strictEqual(shown, "a & b # c \u{1F600} d &bogus; e\nnext <line");
});

test("backslash escapes drop the backslash and start the run after it", () => {
  const runs = blockInlines(Markdown.parse("x \\*y\\* z")).filter((node) => node.type === "text");
  assert.deepStrictEqual(runs.map((run) => [run.start, run.text]), [[0, "x "], [3, "*y"], [6, "* z"]]);
});

test("code spans, quoted paragraphs and indented code keep exact offsets", () => {
  const content = "> a `b\n> c` d\n> e\n\n    indented *x*\n";
  const blocks = Markdown.parse(content);
  blockInlines(blocks).forEach((node) => {
    if (node.type === "text") {
      assert.strictEqual(content.substr(node.start, node.text.length), node.text);
    }
  });
  assert.deepStrictEqual(blocks[1].lines.map((line) => line.text), ["indented *x*"]);
  const quoteText = blockInlines(blocks[0].blocks).map((node) => node.text).join("");
  assert.ok(!quoteText.includes(">"));
});

test("parse reports a missing library", () => {
  const saved = globalThis.MD;
  globalThis.MD = undefined;
  try {
    assert.throws(() => Markdown.parse("x"), /Markdown library failed to load/);
  } finally {
    globalThis.MD = saved;
  }
});

test("an ordered list carries its start number and a list from 1 or a bullet list has no other start", () => {
  const [three, one, bullet] = Markdown.parse("3. a\n4. b\n\ntext\n\n1. x\n2. y\n\n- z\n").filter((block) => block.type === "list");
  assert.strictEqual(three.ordered, true);
  assert.strictEqual(three.start, 3);
  assert.strictEqual(three.items.length, 2);
  assert.strictEqual(one.start, 1);
  assert.strictEqual(bullet.ordered, false);
  assert.strictEqual(bullet.start, undefined);
});

function codeBlocks(blocks) {
  return blocks.flatMap((block) => {
    if (block.type === "code") {
      return [block];
    }
    const nested = (block.blocks || []).concat(...(block.items || []).map((item) => item.blocks));
    return codeBlocks(nested);
  });
}

function referenceCode(source) {
  const tree = globalThis.MD.fromMarkdown(source, { extensions: [globalThis.MD.gfm()], mdastExtensions: [globalThis.MD.gfmFromMarkdown()] });
  const values = [];
  (function collect(node) {
    if (node.type === "code") {
      values.push(node.value);
    }
    (node.children || []).forEach(collect);
  })(tree);
  return values;
}

const TAB_CASES = [
  ["indented with a leading tab", "para\n\n\tcode a\n\t\tdeeper\n\n\tcode b\n", ["code a", "\tdeeper", "", "code b"], true],
  ["fenced with leading tabs", "```\n\ttab line\n\t\ttwo\nplain\n```\n", ["\ttab line", "\t\ttwo", "plain"], true],
  ["fenced in a list item with tab lines", "- item\n\n  ```\n  \tin list\n  \t\tmore\n  ```\n", ["\tin list", "\t\tmore"], true],
  ["tab-indented fence in a list item", "-\titem\n\n\t```\n\t\ttabbed\n\t```\n", ["\ttabbed"], true],
  ["fenced in a quote with a tab after >", ">\t```\n>\t\ttabbed\n>\t```\n", ["\ttabbed"], true],
  ["fenced in a quote with tab lines", "> ```\n> \ttab\n> ```\n", ["\ttab"], true],
  ["indented code in a quote, partly used tab", ">\t\tcode in quote\n>\t\t\tdeeper\n", ["code in quote", "\tdeeper"], false],
  ["indented code in a list item, partly used tab", "- item\n\n\t\tcode in list\n", ["code in list"], false],
];

TAB_CASES.forEach(([name, source, expected, matchesReference]) => {
  test("tabs in code: " + name, () => {
    const codes = codeBlocks(Markdown.parse(source));
    assert.strictEqual(codes.length, 1);
    const shown = codes[0].lines.map((line) => line.text);
    assert.deepStrictEqual(shown, expected);
    codes[0].lines.forEach((line) => assert.strictEqual(source.substr(line.start, line.text.length), line.text));
    const reference = referenceCode(source)[0].split("\n");
    if (matchesReference) {
      assert.deepStrictEqual(shown, reference);
    } else {
      // A partly used tab expands to spaces with no verbatim source slice, so only the verbatim remainder is shown.
      shown.forEach((text, index) => assert.ok(reference[index].endsWith(text)));
    }
  });
});

const MATH_SOURCE = "Cost \\$5 then $x^2$ and\n\n$$\n\\frac{a}{b}\n$$\n\nBad $\\foo{$ end.\n";

function mathNodes(blocks) {
  return blocks.flatMap((block) => (block.type === "math" ? [block] : blockInlines([block]).filter((node) => node.type === "math")));
}

test("inline and block equations render as KaTeX with their exact source range", () => {
  const [inline, block] = mathNodes(Markdown.parse(MATH_SOURCE));
  assert.strictEqual(MATH_SOURCE.slice(inline.start, inline.end), "$x^2$");
  assert.strictEqual(inline.display, false);
  assert.ok(inline.html.includes('class="katex"'));
  assert.ok(!inline.html.includes("katex-display"));
  assert.strictEqual(MATH_SOURCE.slice(block.start, block.end), "$$\n\\frac{a}{b}\n$$");
  assert.strictEqual(block.display, true);
  assert.ok(block.html.includes("katex-display"));
});

test("invalid LaTeX renders an error element without throwing", () => {
  const nodes = mathNodes(Markdown.parse(MATH_SOURCE));
  assert.strictEqual(nodes.length, 3);
  assert.ok(nodes[2].html.includes("katex-error"));
  assert.strictEqual(MATH_SOURCE.slice(nodes[2].start, nodes[2].end), "$\\foo{$");
});

test("text around an equation keeps anchoring exactly and an escaped dollar stays text", () => {
  const paragraph = Markdown.parse(MATH_SOURCE)[0];
  const runs = paragraph.children.filter((node) => node.type === "text");
  runs.forEach((run) => assert.strictEqual(MATH_SOURCE.substr(run.start, run.text.length), run.text));
  const shown = runs.map((run) => run.text).join("|");
  assert.ok(shown.includes("$5 then "));
  assert.ok(!shown.includes("\\$"));
  assert.strictEqual(paragraph.children.filter((node) => node.type === "math").length, 1);
  const after = runs[runs.length - 1];
  assert.strictEqual(after.text, " and");
  assert.strictEqual(after.start, MATH_SOURCE.indexOf(" and"));
});

test("equationRanges lists every equation with its delimiters", () => {
  const ranges = Markdown.equationRanges(MATH_SOURCE);
  assert.deepStrictEqual(
    ranges.map((range) => MATH_SOURCE.slice(range.start, range.end)),
    ["$x^2$", "$$\n\\frac{a}{b}\n$$", "$\\foo{$"]
  );
});

test("a lone escaped dollar sign produces no equation", () => {
  const source = "Price \\$5 and \\$6.\n";
  assert.deepStrictEqual(Markdown.equationRanges(source), []);
  assert.deepStrictEqual(mathNodes(Markdown.parse(source)), []);
});

test("headings lists every heading with level, plain text and source line", () => {
  const source = [
    "# Title",
    "",
    "Intro paragraph.",
    "",
    "## A **bold** and `code` section",
    "",
    "```md",
    "# not a heading",
    "```",
    "",
    "### Deep [link](http://x.example) *em*",
    "",
    "Setext heading",
    "--------------",
    "",
    "Setext top",
    "==========",
    "",
    "> ## Quoted heading",
    "",
    "###### Last",
    "",
  ].join("\n");
  assert.deepStrictEqual(Markdown.headings(source), [
    { level: 1, text: "Title", line: 1 },
    { level: 2, text: "A bold and code section", line: 5 },
    { level: 3, text: "Deep link em", line: 11 },
    { level: 2, text: "Setext heading", line: 13 },
    { level: 1, text: "Setext top", line: 16 },
    { level: 2, text: "Quoted heading", line: 19 },
    { level: 6, text: "Last", line: 21 },
  ]);
});

test("headings is empty for a document without headings", () => {
  assert.deepStrictEqual(Markdown.headings("Just text.\n\n```\n# fenced\n```\n\n- list\n"), []);
  assert.deepStrictEqual(Markdown.headings(""), []);
});

test("a lone iframe with a relative src becomes an iframe block and other raw html stays text", () => {
  const source = '<iframe src="viz/a.html" height="400" onload="x()"></iframe>\n\n<div>x</div>\n';
  const blocks = Markdown.parse(source);
  assert.deepStrictEqual(blocks.map((block) => block.type), ["iframe", "paragraph"]);
  assert.deepStrictEqual(blocks[0], { type: "iframe", src: "viz/a.html", height: 400 });
  assert.strictEqual(blockInlines([blocks[1]])[0].text, "<div>x</div>");
  assert.strictEqual(Markdown.parse('<iframe src="a.html"></iframe>')[0].height, 600);
});

test("an iframe with an absolute, rooted or missing src stays plain text", () => {
  ["https://x.example/a.html", "//x.example/a.html", "/etc/a.html", "javascript:alert(1)", ""].forEach((src) => {
    const block = Markdown.parse('<iframe src="' + src + '"></iframe>')[0];
    assert.strictEqual(block.type, "paragraph", src);
  });
  assert.strictEqual(Markdown.parse("<iframe></iframe>")[0].type, "paragraph");
  assert.strictEqual(Markdown.parse('<iframe src="a.html">text</iframe>')[0].type, "paragraph");
});

test("blocksOnLines returns exactly the leaf blocks overlapping the lines", () => {
  const source = ["# Title", "", "First paragraph", "continues here.", "", "Second paragraph", "", "- item one", "- item two", "- item three"].join("\n");
  const summary = (first, last) => Markdown.blocksOnLines(source, first, last).map((b) => [b.type, b.startLine, b.endLine]);
  assert.deepStrictEqual(summary(4, 6), [["paragraph", 3, 4], ["paragraph", 6, 6]]);
  assert.deepStrictEqual(summary(9, 9), [["paragraph", 9, 9]]);
  assert.deepStrictEqual(summary(1, 1), [["heading", 1, 1]]);
  assert.deepStrictEqual(summary(5, 5), []);
  const [only] = Markdown.blocksOnLines(source, 9, 9);
  assert.strictEqual(source.slice(only.start, only.end), "item two");
});

test("linkAttributes opens http(s) and relative links in a new tab and refuses other schemes", () => {
  const base = "http://127.0.0.1:8000/docs/plan.md";
  assert.deepStrictEqual(Markdown.linkAttributes("sources/s1.md#L2", base), {
    href: "http://127.0.0.1:8000/docs/sources/s1.md#L2",
    target: "_blank",
    rel: "noopener",
  });
  assert.strictEqual(Markdown.linkAttributes("https://x.y", base).target, "_blank");
  assert.strictEqual(Markdown.linkAttributes("https://x.y", base).href, "https://x.y/");
  assert.strictEqual(Markdown.linkAttributes("javascript:alert(1)", base), null);
  assert.strictEqual(Markdown.linkAttributes("data:text/html,x", base), null);
  assert.strictEqual(Markdown.linkAttributes("mailto:a@b.c", base), null);
  assert.strictEqual(Markdown.linkAttributes("", base), null);
});

test("a diff-python fence carries Prism-coloured HTML and keeps the plain lines at their exact offsets", () => {
  const content = "intro\n\n```diff-python\n@@ -1 +1 @@\n-def a():\n+def b(x):\n     return 1\n```\n";
  const [block] = codeBlocks(Markdown.parse(content));
  assert.strictEqual(block.language, "diff-python");
  assert.match(block.highlightedHtml, /<span class="token keyword">def<\/span>/);
  assert.match(block.highlightedHtml, /class="token deleted-sign deleted language-python"/);
  assert.match(block.highlightedHtml, /class="token inserted-sign inserted language-python"/);
  assert.match(block.highlightedHtml, /class="token coord"/);
  assert.deepStrictEqual(block.lines.map((line) => line.text), ["@@ -1 +1 @@", "-def a():", "+def b(x):", "     return 1"]);
  block.lines.forEach((line) => assert.strictEqual(content.substr(line.start, line.text.length), line.text));
});

test("plain and aliased languages are coloured, unknown or missing languages are not", () => {
  const html = (fence) => codeBlocks(Markdown.parse("```" + fence + "\nx = 1\n```\n"))[0].highlightedHtml;
  assert.match(html("python"), /token number/);
  assert.match(html("py extra words"), /token number/);
  assert.match(codeBlocks(Markdown.parse("```diff\n+x\n```\n"))[0].highlightedHtml, /token inserted-sign/);
  assert.strictEqual(html("nosuchlang"), null);
  assert.strictEqual(html("diff-nosuchlang"), null);
  assert.strictEqual(html("extend"), null);
  assert.strictEqual(html(""), null);
});

test("a chat message renders bold and list items, and an unclosed fence stays inside its own message", () => {
  const first = Markdown.parse("Some **bold** text\n\n- one\n- two");
  assert.deepStrictEqual(first.map((block) => block.type), ["paragraph", "list"]);
  assert.ok(blockInlines(first).some((node) => node.type === "strong"));
  assert.strictEqual(first[1].items.length, 2);

  const truncated = Markdown.parse("Look:\n\n```js\nconst a = 1;");
  assert.deepStrictEqual(truncated.map((block) => block.type), ["paragraph", "code"]);

  const next = Markdown.parse("# After\n\n- item");
  assert.deepStrictEqual(next.map((block) => block.type), ["heading", "list"]);
});
