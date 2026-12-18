// Entry point of the vendored Markdown bundle served to the review page as the global MD.
export { fromMarkdown } from "mdast-util-from-markdown";
export { gfm } from "micromark-extension-gfm";
export { gfmFromMarkdown } from "mdast-util-gfm";
export { math } from "micromark-extension-math";
export { mathFromMarkdown } from "mdast-util-math";
export { renderToString as renderKatex } from "katex";
// Syntax highlighting. The language files extend the global Prism and must load after the languages they build on.
export { default as Prism } from "prismjs/prism.js";
import "prismjs/components/prism-markup.js";
import "prismjs/components/prism-css.js";
import "prismjs/components/prism-clike.js";
import "prismjs/components/prism-javascript.js";
import "prismjs/components/prism-typescript.js";
import "prismjs/components/prism-jsx.js";
import "prismjs/components/prism-tsx.js";
import "prismjs/components/prism-json.js";
import "prismjs/components/prism-python.js";
import "prismjs/components/prism-bash.js";
import "prismjs/components/prism-yaml.js";
import "prismjs/components/prism-markdown.js";
import "prismjs/components/prism-go.js";
import "prismjs/components/prism-rust.js";
import "prismjs/components/prism-java.js";
import "prismjs/components/prism-sql.js";
import "prismjs/components/prism-toml.js";
import "prismjs/components/prism-docker.js";
import "prismjs/components/prism-diff.js";
import "prismjs/plugins/diff-highlight/prism-diff-highlight.js";
