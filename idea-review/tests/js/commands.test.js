const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const web = path.join(__dirname, "..", "..", "idea_review", "web");
const script = fs.readFileSync(path.join(web, "app.js"), "utf8");
const page = fs.readFileSync(path.join(web, "index.html"), "utf8");
const listed = [...script.matchAll(/\{ id: "([\w-]+)", name: /g)].map((match) => match[1]);

/* The text of each call that builds a button, from its opening to the parenthesis that closes it. */
function buttonCalls(source) {
  return [...source.matchAll(/el\("button"/g)].map((match) => {
    let depth = 0;
    for (let index = match.index; index < source.length; index++) {
      depth += source[index] === "(" ? 1 : source[index] === ")" ? -1 : 0;
      if (source[index] === ")" && depth === 0) {
        return source.slice(match.index, index + 1);
      }
    }
    return source.slice(match.index);
  });
}

test("every button in the markup and the script runs a listed command", () => {
  const buttons = [...(page.match(/<button\b[^>]*>/g) || []), ...buttonCalls(script)];
  assert.ok(buttons.length > 20);
  for (const button of buttons) {
    const command = /data-command"?\s*[=:]\s*"([\w-]+)"/.exec(button);
    assert.ok(command, "button without a command: " + button);
    assert.ok(listed.includes(command[1]), "unlisted command " + command[1]);
  }
});

test("no button is built without going through el or the markup", () => {
  assert.doesNotMatch(script, /createElement\(\s*["']button|<button/);
});

test("command ids and keys are each defined once", () => {
  const keys = [...script.matchAll(/\{ id: "[\w-]+", name: "[^"]*", keys: \[([^\]]*)\]/g)]
    .flatMap((match) => [...match[1].matchAll(/"([^"]*)"/g)].map((key) => key[1]));
  assert.strictEqual(new Set(listed).size, listed.length);
  assert.strictEqual(new Set(keys).size, keys.length);
  assert.ok(!keys.includes("C-s"));
});
