---
name: phase-decide
description: Resolve the phases of a phased implementation plan that are marked DECIDE, and rewrite them in place as ordinary executable phases. Invoke as `/phase-decide <path-to-plan> [phase]`. Also use when asked to "settle the decisions in the plan", "unblock the DECIDE phases", or when a `/phase-run` halted on one. Companion to `/phase-plan` (writes plans) and `/phase-implement` (executes one phase); edits the plan, never the code.
---

# Resolve a DECIDE phase

A `DECIDE` phase is one the planner deliberately refused to guess at: two designs, an API
to keep or drop, a trade-off with no default. It blocks `/phase-implement` and halts
`/phase-run`. Your job is to settle it and leave the plan able to run cold.

**The output is an edit to the plan file, not an answer in the conversation.** This is the
whole point. Every agent that will execute this phase arrives with no context and reads the
plan and only the plan — a decision settled in chat is invisible to all of them. If you
finish without having written to the plan, you have not done the job.

**You are editing the plan, not doing the work.** Do not implement the phase. The only code
you run is what's needed to answer the question in front of you.

`$1` is the path to the plan file. If no path was given, ask for one — do not guess. `$2`,
if present, names a single phase; resolve exactly that one and leave the others alone.

## 1. Find the decisions

Read the **whole** plan — the preamble carries the ground rules and the baseline gate, and
the count up front usually says how many phases need a decision.

With no phase argument, resolve **all** outstanding `DECIDE` phases in one invocation.
Unlike `/phase-implement`, there is no one-per-invocation rule here: that rule protects
independent verifiability, which decisions don't touch, and the usual trigger for this
skill is a run that halted with two or three of them pending.

Before working a phase, check its premise still matches the code — the file exists, the
function hasn't been rewritten. A decision about code that moved is a decision about
nothing. Report the drift and leave the phase marked; don't quietly reinterpret it.

## 2. Resolve what investigation can settle

Most `DECIDE` markers are not preference calls. They are places the planner declined to
spend the tokens: which callers actually use this API, whether the second design is even
viable against the current schema, what the real cost difference is. **Go and find out.**
Read the callers, run the cheap benchmark, check whether the alternative compiles.

A decision you can settle with evidence, settle — and record the evidence, not just the
verdict. Paste the real numbers or the actual caller list. Label anything you didn't run as
an estimate, same as the plan does; never present a predicted figure in the voice of a
measured one.

## 3. Ask only for genuine preference calls

What survives investigation is the real thing: a trade-off where both answers are
defensible and the choice belongs to whoever owns the code. Use `AskUserQuestion`, with the
plan's own recommendation first and marked `(Recommended)`. Give the trade-off in the option
descriptions — the user should not have to reopen the plan to answer.

Ask once, batching the questions across phases. Don't ask about something you could have
checked yourself, and don't re-litigate a decision the user already made earlier in the
conversation or in the plan.

## 4. Rewrite the phase in place

A resolved phase must end up **indistinguishable from any other phase**, so the next cold
agent has no idea a decision was ever pending. That means all of:

- **Drop the `DECIDE` marker** from the heading and from any progress table or count in the
  preamble.
- **Promote the chosen option to the real change.** The plan wrote a code sketch for the
  recommendation only and described the alternative in prose. If the choice went the other
  way, the prose is now the phase — write it out as real code in a fenced block, including
  the comment explaining *why*, to the same standard `/phase-plan` demands.
- **Cut the losing option** from the phase body. Leaving both in is how a cold agent ends up
  implementing the wrong one.
- **Update the Verify block.** The plan says what changes in the verification depending on
  which way it goes; that conditional now has an answer. The red-before check, the permanent
  test, and the expected gate counts must all describe the chosen path only.
- **Record the decision** under the heading, matching the plan's existing `> **Status:**`
  convention:

  ```
  > **Decision:** <what was chosen> — <YYYY-MM-DD>. <One line: why, and by whom if the user chose.>
  ```

Keep the rationale to a line. The phase body carries the change; this line exists so a
reader six weeks out knows the fork existed and isn't tempted to re-open it.

## 5. Stay in your lane

Two things are not yours:

- **Implementing.** Even a one-liner, even in a file you already opened to investigate.
- **Restructuring.** If the decision changes phase *ordering*, merges two phases, splits
  one, or makes a later phase redundant, stop. That's `/phase-plan`'s job — say exactly
  what the knock-on is and hand it back rather than rewriting the sequence yourself.

If the decision turns out to be unanswerable as posed — the question is malformed, or both
options are now wrong — say so and leave the phase marked. A `DECIDE` you cleared without
actually deciding is worse than one that's still blocking, because the halt was doing its
job.

## Running in parallel

This skill is safe to run as several concurrent agents over one plan, one phase each, and
`/phase-run` may dispatch it that way. Parallel safety is not automatic — it holds only
because each agent stays inside its own phase block:

- **Touch only your phase's section.** With `$2` set, every edit you make lands between that
  phase's heading and the next one.
- **Leave shared regions alone.** The preamble, the count of pending decisions, the progress
  table — in dispatched mode the orchestrator owns those and reconciles them once, after all
  the agents return. Report what needs changing there; don't change it. (Standalone, with no
  phase argument, you own them and should update them yourself.)
- **Edit, never rewrite.** Use targeted string replacement on the plan file. Never `Write`
  the whole file — that clobbers a sibling agent's edit even when your own change was tiny.
  Re-read the file immediately before each edit so you're not matching against a stale copy.
- **Never ask the user.** A dispatched agent has no reliable channel to a human. A phase
  that comes down to a genuine preference call **stays marked** — report it up, with the
  options and your recommendation, and let the orchestrator surface it. Guessing here
  defeats the entire purpose of the marker.

When dispatched, end your report with a single status line: `STATUS: ok` if the phase is
resolved and rewritten, or `STATUS: problem — <one-sentence reason>` for anything a human
should weigh in on: a preference call you couldn't ask about, a drifted premise, a decision
with structural knock-on, a question that turned out to be malformed.

## Report

For each phase you touched:

- What was decided, and **how** — evidence you gathered, or the user's answer.
- What changed in the phase body and in its Verify block, especially any gate counts.
- Anything still blocking, and what it needs.
- Any structural knock-on that belongs back in `/phase-plan`.

Then say how many `DECIDE` phases remain and whether the plan is now clear to run. Offer to
re-run it; don't start.
