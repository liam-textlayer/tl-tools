---
name: delegate
description: Launch an implementation task on a sub-agent, running a specific model, using the task already established in this conversation. Invoke as `/delegate <model> [extra task detail]`. Also use when asked to "delegate this to a sub-agent", "have an agent do X on model Y", or "hand this off to <model>".
---

# Delegate an implementation task

Run the implementation task this conversation has already been discussing on a fresh
sub-agent, forced onto `<model>` rather than whatever this conversation is running on.

`$1` is the model to use — required; if missing or unresolvable, ask (see step 1). `$2`
onward, if present, is extra detail to fold into the task, not a replacement for it — the
task itself comes from conversation context (see step 2).

## 1. Resolve the model

`$1` must map to one of the model aliases the `Agent` tool accepts (`sonnet`, `opus`,
`haiku`, `fable`). Map it to the closest alias yourself rather than passing it through unchanged

## 2. Resolve the task from context — do not proceed on a guess

Look back through the conversation for what "this" refers to: a plan just discussed, a bug
just diagnosed, a change just described. That is the task. Do not invent one, and do not
silently narrow or reinterpret it.

**Stop and ask, rather than proceed, if:**

- No task is actually identifiable in context — the invocation is the first substantive
  message, or the preceding discussion doesn't settle what should be implemented.
- More than one candidate task is live (e.g. two different fixes were just discussed) and
  it's not clear which one `/delegate` refers to.
- The task as discussed leaves a real decision open — an unresolved choice of approach, an
  unspecified scope boundary, a "we could do A or B" that was never settled, anything where
  the sub-agent would have to pick rather than execute.

In every one of these cases, use `AskUserQuestion` (or a plain question if the ambiguity
doesn't fit that tool) to settle it before doing anything else. **Do not delegate a decision
by dressing it up as a task** — a sub-agent launched cold, without this conversation's
context, is in a worse position to make that call than you are right now, not a better one.
Resolving it here is the entire value of asking before you hand off.

Only once the task is single, concrete, and free of open decisions should you move on.

## 3. Write the task to a file

Write the resolved task out as a file rather than inlining it in the sub-agent's prompt
string. This keeps a large or detailed task from ballooning into an unwieldy `prompt`
argument, leaves a durable artifact on disk that you or the user can review or diff after
the sub-agent has started, and gives the sub-agent a document it can re-read mid-task
instead of relying on memory of a one-shot instruction.

- **Location**: `/tmp/delegate/<task-id>.md`, creating the `/tmp/delegate/` directory first
  if it doesn't exist yet. This is a fixed, well-known location rather than the session
  scratchpad specifically so the file outlives this session and is findable without it —
  by the user, by you if you resume this conversation later, or by another session checking
  on a background delegation.
- **`<task-id>`**: a short, descriptive slug unique to this invocation — enough that a
  second `/delegate` call, in this session or another, doesn't overwrite the first. Include
  enough of the task in the slug that the filename alone identifies it later (e.g.
  `fix-auth-retry-loop`, not `task-1`).
- **Contents**: the same fully self-contained task text described below — write it as the
  complete specification, since no other copy of it will exist. Include:
  - the task itself, stated as concretely as step 2 settled it;
  - the concrete resolution of anything that was ambiguous — state the decision reached, not
    the fact that a decision was needed;
  - whatever file paths or background the sub-agent needs to start cold, with none of this
    conversation's context;
  - any extra detail from `$2` onward.

  Add nothing beyond what was actually discussed or asked about.

## 4. Launch the sub-agent

Call `Agent` with:

- `subagent_type`: `implementer` — the house agent for any change to files, carrying no
  tool restrictions but baking in guidance for working from a handed-off task with no
  back-channel to ask questions. Use a different, more specific agent instead only if the
  task is an obvious fit for one already listed (e.g. a Claude Code question).
- `model`: the resolved alias from step 1.
- `prompt`: a short pointer, **not** the task text itself. Name the file from step 3 and
  say plainly that it is the complete, authoritative specification of the task — the
  sub-agent must read it before doing anything else, and nothing in this pointer adds to or
  overrides it. For example: "Your task is fully specified in `<path>`. Read it in full
  before doing anything else, then carry it out."
- `description`: a short (3-5 word) label for the task.

Do not implement the task yourself, before or after delegating — the point is that the
sub-agent, running the requested model, does the work.

## 5. Report

Relay the sub-agent's final report to the user. If the harness runs it in the background,
say that you've dispatched it and on what model, and that the result will land as a task
notification — don't block narrating progress.
