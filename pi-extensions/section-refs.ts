/**
 * Section-reference guard — pi port of the claude hooks
 * mark-phase-implement-active.sh and check-section-refs.sh.
 *
 * Flags a comment/docstring citing a plan or design doc section (e.g. "(§3)").
 * Those citations rot once the doc is gitignored, rewritten, or simply belongs
 * to a different repo than the code ends up in; the reason belongs inline in
 * the comment itself.
 *
 * Only active once phase-implement has been invoked this session — that's
 * where these citations actually come from, copied verbatim out of a plan's
 * code sketches. Claude Code gets that signal from a Skill tool call; pi has
 * no skill event, so both routes into the skill are watched: the
 * /skill:phase-implement command, and the agent reading SKILL.md itself.
 *
 * Skips *.md entirely: those are prose documents (plans, designs, notes)
 * where citing a section is the normal, legitimate thing to do. Only source
 * comments and docstrings are the target.
 */

import { readFileSync } from "node:fs";
import { isAbsolute, resolve } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const SKILL_COMMAND = /^\s*\/skill:phase-implement\b/;
const SKILL_FILE = /(^|\/)phase-implement\/SKILL\.md$/;

export default function (pi: ExtensionAPI) {
	// Per-process, so it needs no session-keyed marker files the way the
	// claude hooks do — a pi session is one process.
	let phaseImplementActive = false;

	pi.on("session_start", (event) => {
		// A fresh or switched-into session hasn't invoked the skill yet.
		if (event.reason !== "startup") phaseImplementActive = false;
	});

	pi.on("input", (event) => {
		if (SKILL_COMMAND.test(event.text)) phaseImplementActive = true;
	});

	pi.on("tool_result", (event, ctx) => {
		if (event.isError) return;

		const path = typeof event.input.path === "string" ? event.input.path : "";
		if (!path) return;

		if (event.toolName === "read") {
			if (SKILL_FILE.test(path)) phaseImplementActive = true;
			return;
		}

		if (event.toolName !== "edit" && event.toolName !== "write") return;
		if (!phaseImplementActive || path.endsWith(".md")) return;

		const full = isAbsolute(path) ? path : resolve(ctx.cwd, path);

		let contents: string;
		try {
			contents = readFileSync(full, "utf-8");
		} catch {
			return;
		}

		if (!contents.includes("§")) return;

		return {
			content: [
				...event.content,
				{
					type: "text" as const,
					text:
						`${path} contains "§" in a comment or docstring — a plan/design-doc ` +
						"section citation. The change was written; go back and remove the citation, " +
						"rewriting the comment to state the reason in plain terms that stand on " +
						"their own, without citing a doc section.",
				},
			],
			isError: true,
		};
	});
}
