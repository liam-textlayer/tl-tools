const test = require("node:test");
const assert = require("node:assert");
const path = require("node:path");
const web = path.join(__dirname, "..", "..", "idea_review", "web");
const Segments = require(path.join(web, "segments.js"));
require("./load-markdown-lib.js");
const Markdown = require(path.join(web, "markdown.js"));

test("splitLines keeps offsets and drops the trailing empty line", () => {
  assert.deepStrictEqual(Segments.splitLines("ab\n\ncd\n").map((l) => [l.start, l.end]), [[0, 2], [3, 3], [4, 6]]);
});

test("changesFromSegments maps added ranges and removals into new-text offsets", () => {
  const result = Segments.changesFromSegments([
    { type: "eq", text: "one " },
    { type: "del", text: "two" },
    { type: "add", text: "2" },
    { type: "eq", text: " three" },
  ]);
  assert.deepStrictEqual(result.added, [{ start: 4, end: 5 }]);
  assert.deepStrictEqual(result.removed, [{ at: 4, text: "two" }]);
});

test("buildPieces covers each line exactly and places removed text", () => {
  const line = { start: 0, end: 10 };
  const marks = [{ start: 2, end: 5, cls: "a" }, { start: 4, end: 20, cls: "b" }];
  const pieces = Segments.buildPieces(line, marks, [{ at: 3, text: "gone" }]);
  const text = pieces.filter((p) => p.type === "text");
  assert.deepStrictEqual(text.map((p) => [p.start, p.end]), [[0, 2], [2, 3], [3, 4], [4, 5], [5, 10]]);
  assert.strictEqual(pieces.filter((p) => p.type === "removed").length, 1);
  assert.deepStrictEqual(text[3].marks.map((m) => m.cls), ["a", "b"]);
});

test("lineKinds classifies without altering text", () => {
  const kinds = Markdown.lineKinds(["# H", "", "> q", "- i", "```", "# not heading", "```", "---", "| a |", "plain"]);
  assert.deepStrictEqual(kinds, ["h1", "blank", "quote", "list", "fence", "code", "fence", "rule", "table", "text"]);
});

function runsOf(nodes) {
  return nodes.flatMap((node) => (node.type === "text" ? [node] : runsOf(node.children || [])));
}

function allRuns(blocks) {
  return blocks.flatMap((block) => {
    if (block.children) {
      return runsOf(block.children);
    }
    if (block.blocks) {
      return allRuns(block.blocks);
    }
    if (block.items) {
      return block.items.flatMap((item) => allRuns(item.blocks));
    }
    return (block.lines || []).map((line) => ({ start: line.start, text: line.text }));
  });
}

test("parse builds blocks and every text run is a verbatim slice at its offset", () => {
  const content =
    "# Hi *there* 😀 **x**\n\nPara \\*lit\\* `co*de` [a *b*](http://x) <b>raw</b>\nnext\n\n> quote\n> more\n\n- one\n  - nested\n- two\n\n```js\nlet a = 1;\n```\n\n1. first\n\n---\n";
  const blocks = Markdown.parse(content);
  assert.deepStrictEqual(blocks.map((b) => b.type), ["heading", "paragraph", "quote", "list", "code", "list", "rule"]);
  assert.strictEqual(blocks[0].level, 1);
  assert.strictEqual(blocks[5].ordered, true);
  const runs = allRuns(blocks);
  assert.ok(runs.length > 10);
  runs.forEach((run) => assert.strictEqual(content.substr(run.start, run.text.length), run.text));
});

test("parse hides syntax, keeps raw HTML as text and gives exact offsets after astral characters", () => {
  const content = "😀 **bold** <script>x</script>\n";
  const runs = allRuns(Markdown.parse(content));
  const bold = runs.find((run) => run.text === "bold");
  assert.strictEqual(bold.start, content.indexOf("bold"));
  assert.ok(runs.some((run) => run.text.includes("<script>x</script>")));
  assert.ok(!runs.some((run) => run.text.includes("**")));
});

test("link targets are not text runs", () => {
  const link = Markdown.parse("see [label](http://example.com/x)")[0].children.find((node) => node.type === "link");
  assert.strictEqual(link.href, "http://example.com/x");
  assert.deepStrictEqual(runsOf(link.children).map((run) => run.text), ["label"]);
});

function makeThread(id, status, start) {
  return { id: id, status: status, position: start === null ? { state: "lost" } : { state: "current", start: start, end: start + 1 } };
}

test("splitThreads keeps resolved threads out of open and open threads out of resolved", () => {
  const result = Segments.splitThreads([makeThread(1, "open", 5), makeThread(2, "resolved", 1), makeThread(3, "open", 2)]);
  assert.deepStrictEqual(result.open.map((t) => t.id), [3, 1]);
  assert.deepStrictEqual(result.resolved.map((t) => t.id), [2]);
});

test("splitThreads orders by position, unplaced last, ties by id", () => {
  const result = Segments.splitThreads([
    makeThread(4, "resolved", null),
    makeThread(3, "resolved", 7),
    makeThread(2, "resolved", 7),
    makeThread(1, "resolved", 9),
  ]);
  assert.deepStrictEqual(result.resolved.map((t) => t.id), [2, 3, 1, 4]);
});

test("splitThreads moves a thread to the other list when its status flips", () => {
  const thread = makeThread(1, "open", 0);
  assert.deepStrictEqual(Segments.splitThreads([thread]).open.map((t) => t.id), [1]);
  thread.status = "resolved";
  const resolved = Segments.splitThreads([thread]);
  assert.deepStrictEqual(resolved.open, []);
  assert.deepStrictEqual(resolved.resolved.map((t) => t.id), [1]);
  thread.status = "open";
  assert.deepStrictEqual(Segments.splitThreads([thread]).resolved, []);
});

test("markUnitsChanged marks a touched unit whole and leaves other changes alone", () => {
  const unit = { start: 10, end: 20 };
  const result = Segments.markUnitsChanged(
    { added: [{ start: 14, end: 16 }, { start: 30, end: 33 }], removed: [{ at: 12, text: "old" }, { at: 40, text: "gone" }] },
    [unit]
  );
  assert.deepStrictEqual(result.added, [{ start: 14, end: 16 }, { start: 30, end: 33 }, { start: 10, end: 20 }]);
  assert.deepStrictEqual(result.removed, [{ at: 10, text: "old" }, { at: 40, text: "gone" }]);
});

test("markUnitsChanged marks a unit changed by a removal alone and ignores neighbours", () => {
  const unit = { start: 10, end: 20 };
  const removalOnly = Segments.markUnitsChanged({ added: [], removed: [{ at: 15, text: "x" }] }, [unit]);
  assert.deepStrictEqual(removalOnly.added, [{ start: 10, end: 20 }]);
  const neighbours = Segments.markUnitsChanged({ added: [{ start: 5, end: 10 }, { start: 20, end: 25 }], removed: [{ at: 10, text: "a" }, { at: 20, text: "b" }] }, [unit]);
  assert.deepStrictEqual(neighbours.added, [{ start: 5, end: 10 }, { start: 20, end: 25 }]);
  assert.deepStrictEqual(neighbours.removed, [{ at: 10, text: "a" }, { at: 20, text: "b" }]);
});

test("parseLineFragment reads one line or an inclusive range and rejects everything else", () => {
  assert.deepStrictEqual(Segments.parseLineFragment("#L5"), { start: 5, end: 5 });
  assert.deepStrictEqual(Segments.parseLineFragment("#L3-L7"), { start: 3, end: 7 });
  assert.deepStrictEqual(Segments.parseLineFragment("#L7-L3"), { start: 3, end: 7 });
  assert.strictEqual(Segments.parseLineFragment("#Lx"), null);
  assert.strictEqual(Segments.parseLineFragment("#foo"), null);
  assert.strictEqual(Segments.parseLineFragment("#L0"), null);
  assert.strictEqual(Segments.parseLineFragment(""), null);
});

test("splitThreads lists unresolved threads whose quote is missing apart from the others", () => {
  const current = { id: 1, status: "open", position: { state: "current", start: 5 } };
  const general = { id: 2, status: "open", position: { state: "general" } };
  const gone = { id: 3, status: "open", position: { state: "outdated", reason: "missing" } };
  const ambiguous = { id: 4, status: "open", position: { state: "outdated", reason: "ambiguous" } };
  const goneResolved = { id: 5, status: "resolved", position: { state: "outdated", reason: "missing" } };
  const split = Segments.splitThreads([gone, general, goneResolved, ambiguous, current]);
  assert.deepStrictEqual(split.open.map((t) => t.id), [1, 2, 4]);
  assert.deepStrictEqual(split.gone.map((t) => t.id), [3]);
  assert.deepStrictEqual(split.resolved.map((t) => t.id), [5]);
});

test("clampSize keeps a size inside the range and lets the minimum win when the range is inverted", () => {
  assert.strictEqual(Segments.clampSize(300.4, 40, 600), 300);
  assert.strictEqual(Segments.clampSize(10, 40, 600), 40);
  assert.strictEqual(Segments.clampSize(900, 40, 600), 600);
  assert.strictEqual(Segments.clampSize(100, 40, 20), 40);
});

test("claudeStatusLabel maps the recorded state and its age to the header label", () => {
  const now = 1_000_000;
  assert.deepStrictEqual(Segments.claudeStatusLabel({ state: "working", at: now - 10 }, now), { kind: "working", text: "Claude is working" });
  assert.deepStrictEqual(Segments.claudeStatusLabel({ state: "working", at: now - 15 * 60 }, now), { kind: "working", text: "Claude is working" });
  assert.deepStrictEqual(Segments.claudeStatusLabel({ state: "working", at: now - 15 * 60 - 1 }, now), { kind: "stale", text: "Claude may have stopped" });
  assert.deepStrictEqual(Segments.claudeStatusLabel({ state: "idle", at: now - 99999 }, now), { kind: "idle", text: "Claude is idle" });
  assert.strictEqual(Segments.claudeStatusLabel(null, now), null);
});

test("enterKeyAction maps Ctrl+Shift+Enter to send-all and Ctrl+Enter to save-draft", () => {
  assert.strictEqual(Segments.enterKeyAction({ key: "Enter", ctrlKey: true, shiftKey: true }), "send-all");
  assert.strictEqual(Segments.enterKeyAction({ key: "Enter", ctrlKey: true, shiftKey: false }), "save-draft");
  assert.strictEqual(Segments.enterKeyAction({ key: "Enter", ctrlKey: false, shiftKey: true }), null);
  assert.strictEqual(Segments.enterKeyAction({ key: "a", ctrlKey: true, shiftKey: true }), null);
});

test("leadingTitle returns the first line's level-1 heading text or null", () => {
  assert.strictEqual(Segments.leadingTitle("# My session\n\n## Working on"), "My session");
  assert.strictEqual(Segments.leadingTitle("\n\n# Spaced  \ntext"), "Spaced");
  assert.strictEqual(Segments.leadingTitle("## Working on"), null);
  assert.strictEqual(Segments.leadingTitle("text\n# Later"), null);
  assert.strictEqual(Segments.leadingTitle("#NoSpace"), null);
});

test("displayName prefers the manual name, then the heading, then the file name", () => {
  assert.strictEqual(Segments.displayName("A", "B", "f.md"), "A");
  assert.strictEqual(Segments.displayName(null, "B", "f.md"), "B");
  assert.strictEqual(Segments.displayName(null, null, "f.md"), "f.md");
  assert.strictEqual(Segments.displayName("", "B", "f.md"), "B");
});
