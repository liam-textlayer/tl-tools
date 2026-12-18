/**
 * Claude helper tools for a Pi orchestrator session.
 *
 * Registers `investigate`, `implement` and `follow_up`. Each runs a headless
 * Claude Code child session in Pi's working directory, streams the child's
 * progress into the live tool output, and returns the child's final reply
 * together with its session ID so the session can be continued later.
 *
 * Also registers `/jump`, which lets the user take over a helper session in an
 * interactive Claude Code terminal. While a session is taken over, `follow_up`
 * on it is refused. Inside tmux the terminal opens in a new pane and the
 * takeover ends when that pane closes; otherwise the user runs the printed
 * command and ends the takeover with `/jump-done`.
 *
 * Loaded only when passed explicitly with `pi -e`; it is not auto-discovered.
 */

import { execFile, spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const AGENTS_DIR = join(homedir(), ".claude", "agents");
const INVESTIGATOR_TOOLS = ["Read", "Grep", "Glob", "Bash", "WebFetch", "WebSearch"];
const HELPER_MODEL = "sonnet";
const PROGRESS_LINES_SHOWN = 12;
const PANE_POLL_INTERVAL_MS = 1000;

interface ChildOutcome {
	sessionId: string;
	result: string;
	isError: boolean;
	exitCode: number | null;
	aborted: boolean;
	stderr: string;
}

function readAgentBody(name: string): string {
	const text = readFileSync(join(AGENTS_DIR, `${name}.md`), "utf8");
	const frontmatter = text.match(/^---\n[\s\S]*?\n---\n/);
	return (frontmatter ? text.slice(frontmatter[0].length) : text).trim();
}

function describeToolUse(name: string, input: Record<string, unknown>): string {
	const detail = input.command ?? input.file_path ?? input.pattern ?? input.url ?? input.query ?? "";
	const text = String(detail).replace(/\s+/g, " ").slice(0, 100);
	return text ? `${name}: ${text}` : name;
}

function progressLinesFromEvent(event: any): string[] {
	if (event.type !== "assistant" || !Array.isArray(event.message?.content)) {
		return [];
	}
	const lines: string[] = [];
	for (const part of event.message.content) {
		if (part.type === "tool_use") {
			lines.push(describeToolUse(part.name, part.input ?? {}));
		} else if (part.type === "text" && part.text.trim()) {
			lines.push(part.text.trim().replace(/\s+/g, " ").slice(0, 160));
		}
	}
	return lines;
}

/** Terminates the headless child currently running for a session, keyed by session ID. */
const runningChildKillers = new Map<string, () => void>();

function runClaude(
	sessionArgs: string[],
	sessionId: string,
	prompt: string,
	cwd: string,
	signal: AbortSignal | undefined,
	onProgress: (lines: string[]) => void,
): Promise<ChildOutcome> {
	return new Promise((resolve) => {
		const outcome: ChildOutcome = {
			sessionId,
			result: "",
			isError: false,
			exitCode: null,
			aborted: false,
			stderr: "",
		};
		const progress: string[] = [];
		const child = spawn(
			"claude",
			[
				"-p",
				"--output-format",
				"stream-json",
				"--verbose",
				"--dangerously-skip-permissions",
				...sessionArgs,
			],
			{ cwd, stdio: ["pipe", "pipe", "pipe"] },
		);

		const kill = () => {
			outcome.aborted = true;
			child.kill("SIGTERM");
		};
		runningChildKillers.set(sessionId, kill);
		if (signal?.aborted) {
			kill();
		}
		signal?.addEventListener("abort", kill, { once: true });

		child.stdin.on("error", () => {});
		child.stdin.end(prompt);

		let buffer = "";
		const handleLine = (line: string) => {
			let event: any;
			try {
				event = JSON.parse(line);
			} catch {
				return;
			}
			if (event.session_id) {
				outcome.sessionId = event.session_id;
			}
			if (event.type === "result") {
				outcome.result = typeof event.result === "string" ? event.result : "";
				outcome.isError = Boolean(event.is_error);
				return;
			}
			const lines = progressLinesFromEvent(event);
			if (lines.length > 0) {
				progress.push(...lines);
				onProgress(progress.slice(-PROGRESS_LINES_SHOWN));
			}
		};

		child.stdout.on("data", (data) => {
			buffer += data.toString();
			const lines = buffer.split("\n");
			buffer = lines.pop() ?? "";
			for (const line of lines) {
				handleLine(line);
			}
		});
		child.stderr.on("data", (data) => {
			outcome.stderr += data.toString();
		});
		child.on("error", (error) => {
			outcome.stderr += String(error);
			runningChildKillers.delete(sessionId);
			resolve(outcome);
		});
		child.on("close", (code) => {
			runningChildKillers.delete(sessionId);
			if (buffer.trim()) {
				handleLine(buffer);
			}
			signal?.removeEventListener("abort", kill);
			outcome.exitCode = code;
			resolve(outcome);
		});
	});
}

async function runHelper(
	sessionArgs: string[],
	sessionId: string,
	prompt: string,
	cwd: string,
	signal: AbortSignal | undefined,
	onUpdate: ((partial: any) => void) | undefined,
) {
	const outcome = await runClaude(sessionArgs, sessionId, prompt, cwd, signal, (lines) => {
		onUpdate?.({
			content: [{ type: "text", text: lines.join("\n") }],
			details: { sessionId },
		});
	});

	const failed = outcome.aborted || outcome.isError || outcome.exitCode !== 0;
	if (failed) {
		const reason = outcome.aborted
			? takenOverSessionIds.has(sessionId)
				? "interrupted because the user took over this session"
				: "aborted"
			: outcome.result || outcome.stderr.trim() || `exited with code ${outcome.exitCode}`;
		throw new Error(`Claude helper failed (session ID: ${outcome.sessionId}): ${reason}`);
	}
	return {
		content: [{ type: "text" as const, text: `${outcome.result}\n\nSession ID: ${outcome.sessionId}` }],
		details: { sessionId: outcome.sessionId },
	};
}

/** Per-invocation Claude flags that are not stored with a session and must be repeated on every resume. */
function roleArgs(systemPrompt: string, extra: string[]): string[] {
	return ["--model", HELPER_MODEL, "--append-system-prompt", systemPrompt, ...extra];
}

function investigatorRoleArgs(): string[] {
	return roleArgs(readAgentBody("investigator"), ["--tools", INVESTIGATOR_TOOLS.join(",")]);
}

/** Role-specific flags of every helper session started by this extension, keyed by session ID. */
const roleArgsBySessionId = new Map<string, string[]>();

/** Sessions the user has taken over interactively; helper tools must not touch them. */
const takenOverSessionIds = new Set<string>();

/** The helper session most recently started or resumed in this process. */
let latestSessionId: string | undefined;

/** Quotes a string as a single POSIX shell word. */
function shellQuote(value: string): string {
	return `'${value.replace(/'/g, `'\\''`)}'`;
}

/** The shell command that resumes a helper session interactively with the same role flags the helper uses. */
function interactiveResumeCommand(sessionId: string, role: string[]): string {
	const words = ["claude", "--resume", sessionId, "--dangerously-skip-permissions", ...role];
	return words.map(shellQuote).join(" ");
}

function listTmuxPaneIds(): Promise<string[]> {
	return new Promise((resolve) => {
		execFile("tmux", ["list-panes", "-a", "-F", "#{pane_id}"], (error, stdout) => {
			resolve(error ? [] : stdout.split("\n").filter(Boolean));
		});
	});
}

/** Opens the command in a new pane beside Pi's own pane and returns the new pane's ID. */
function openTmuxPane(command: string, cwd: string): Promise<string> {
	return new Promise((resolve, reject) => {
		const args = ["split-window", "-h", "-P", "-F", "#{pane_id}", "-c", cwd];
		if (process.env.TMUX_PANE) {
			args.push("-t", process.env.TMUX_PANE);
		}
		execFile("tmux", [...args, command], (error, stdout, stderr) => {
			if (error) {
				reject(new Error(stderr.trim() || String(error)));
			} else {
				resolve(stdout.trim());
			}
		});
	});
}

/** Resolves once the pane no longer exists, whether its process ended or the pane was killed. */
async function waitForPaneToClose(paneId: string): Promise<void> {
	while ((await listTmuxPaneIds()).includes(paneId)) {
		await new Promise((resolve) => setTimeout(resolve, PANE_POLL_INTERVAL_MS));
	}
}

function startSession(role: string[]): { sessionId: string; args: string[] } {
	const sessionId = randomUUID();
	roleArgsBySessionId.set(sessionId, role);
	latestSessionId = sessionId;
	return { sessionId, args: ["--session-id", sessionId, ...role] };
}

export default function (pi: ExtensionAPI) {
	pi.registerTool({
		name: "investigate",
		label: "Investigate",
		description:
			"Hand a question to a read-only Claude Code helper that looks into code, history, failures or docs and reports back. It cannot change anything. Returns its report and a session ID usable with follow_up.",
		parameters: Type.Object({
			brief: Type.String({ description: "The question to investigate, with all the context the helper needs." }),
		}),
		async execute(_toolCallId, params, signal, onUpdate, ctx) {
			const { sessionId, args } = startSession(investigatorRoleArgs());
			return runHelper(args, sessionId, params.brief, ctx.cwd, signal, onUpdate);
		},
	});

	pi.registerTool({
		name: "implement",
		label: "Implement",
		description:
			"Hand a scoped code change to a Claude Code helper that edits files, runs the check you specify, and reports the result. Returns its report and a session ID usable with follow_up.",
		parameters: Type.Object({
			brief: Type.String({ description: "Exactly what to change, with all the context the helper needs." }),
			check: Type.String({ description: "The check the helper must run and report once the change is made." }),
		}),
		async execute(_toolCallId, params, signal, onUpdate, ctx) {
			const { sessionId, args } = startSession(roleArgs(readAgentBody("implementer"), []));
			const prompt = `${params.brief}\n\nCheck to run and report:\n${params.check}`;
			return runHelper(args, sessionId, prompt, ctx.cwd, signal, onUpdate);
		},
	});

	pi.registerTool({
		name: "follow_up",
		label: "Follow up",
		description:
			"Send another message to an earlier investigate or implement helper, which keeps its full context, and return its reply.",
		parameters: Type.Object({
			session_id: Type.String({ description: "The session ID returned by investigate or implement." }),
			message: Type.String({ description: "The message to send to that helper." }),
		}),
		async execute(_toolCallId, params, signal, onUpdate, ctx) {
			if (takenOverSessionIds.has(params.session_id)) {
				throw new Error(
					`The user is currently working in session ${params.session_id} interactively; it cannot be followed up until they finish. Do not retry; tell the user.`,
				);
			}
			latestSessionId = params.session_id;
			const knownRole = roleArgsBySessionId.get(params.session_id);
			const result = await runHelper(
				["--resume", params.session_id, ...(knownRole ?? investigatorRoleArgs())],
				params.session_id,
				params.message,
				ctx.cwd,
				signal,
				onUpdate,
			);
			if (knownRole) {
				return result;
			}
			const note = "Note: this helper's original role was unknown, so it was resumed read-only as an investigator.";
			return { ...result, content: [{ type: "text" as const, text: `${note}\n\n${result.content[0].text}` }] };
		},
	});

	const releaseTakeover = (sessionId: string, ctx: ExtensionContext) => {
		takenOverSessionIds.delete(sessionId);
		ctx.ui.notify(`Helper session ${sessionId} is back under Pi's control.`, "info");
	};

	pi.registerCommand("jump", {
		description: "Take over a Claude helper session interactively (default: the most recent one)",
		handler: async (args, ctx) => {
			const sessionId = args.trim() || latestSessionId;
			if (!sessionId) {
				ctx.ui.notify("No helper session has been started or resumed in this Pi process.", "warning");
				return;
			}
			const role = roleArgsBySessionId.get(sessionId);
			if (!role) {
				ctx.ui.notify(`Unknown helper session: ${sessionId}`, "error");
				return;
			}
			if (takenOverSessionIds.has(sessionId)) {
				ctx.ui.notify(`Session ${sessionId} is already taken over.`, "warning");
				return;
			}

			takenOverSessionIds.add(sessionId);
			const wasRunning = runningChildKillers.has(sessionId);
			runningChildKillers.get(sessionId)?.();
			latestSessionId = sessionId;
			const command = interactiveResumeCommand(sessionId, role);
			const interrupted = wasRunning ? " The running helper was interrupted; its progress is saved in the session." : "";

			if (!process.env.TMUX) {
				ctx.ui.notify(
					`Session ${sessionId} is taken over.${interrupted} Run this in another terminal from ${ctx.cwd}, then run /jump-done when finished:\n${command}`,
					"info",
				);
				return;
			}

			let paneId: string;
			try {
				paneId = await openTmuxPane(command, ctx.cwd);
			} catch (error) {
				takenOverSessionIds.delete(sessionId);
				ctx.ui.notify(`Could not open a tmux pane: ${error instanceof Error ? error.message : error}`, "error");
				return;
			}
			ctx.ui.notify(`Session ${sessionId} is taken over in tmux pane ${paneId}.${interrupted}`, "info");
			void waitForPaneToClose(paneId).then(() => releaseTakeover(sessionId, ctx));
		},
	});

	if (!process.env.TMUX) {
		pi.registerCommand("jump-done", {
			description: "Hand a taken-over Claude helper session back to Pi",
			handler: async (args, ctx) => {
				const requested = args.trim();
				const sessionId =
					requested ||
					(latestSessionId && takenOverSessionIds.has(latestSessionId) ? latestSessionId : [...takenOverSessionIds][0]);
				if (!sessionId || !takenOverSessionIds.has(sessionId)) {
					ctx.ui.notify("No taken-over helper session to release.", "warning");
					return;
				}
				releaseTakeover(sessionId, ctx);
			},
		});
	}
}
