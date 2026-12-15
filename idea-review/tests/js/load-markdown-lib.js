// Runs the vendored Markdown bundle and publishes its global MD, as the browser does with a script tag.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const bundle = path.join(__dirname, "..", "..", "idea_review", "web", "vendor", "markdown-lib.js");
globalThis.MD = vm.runInThisContext(fs.readFileSync(bundle, "utf8") + "\n;MD;", { filename: bundle });
