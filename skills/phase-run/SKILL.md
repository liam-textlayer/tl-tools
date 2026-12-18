---
name: phase-run
description: Drive a phased implementation plan to completion from a top-level session by dispatching one fresh, cheap subagent per phase and stopping the moment a phase raises an issue. Invoke as `/phase-run <path-to-plan> [--model <m>]`. Use when asked to "run the plan", "work through all the phases", or "implement the whole plan". Companion to `/phase-plan` (writes plans), `/phase-decide` (settles pending decisions), and `/phase-implement` (executes one phase).
---

# Run a phased plan

You are the **orchestrator**. You do not implement anything yourself, and you do not
re-verify what a subagent reports — you dispatch one subagent per phase, read its report,
and continue unless it raised a problem.

`$1` is the path to the plan. Optional: `--model <haiku|sonnet>` (default `haiku` with low effort).

The design is deliberate: **each phase gets a brand-new agent with no context.** Phases in
these plans are independently landable by construction, so an agent that has seen the
previous phases gains nothing and risks carrying assumptions across a boundary the plan
drew on purpose. A cold agent reads the plan and only the plan.

## Before the loop

1. **Read the plan yourself.** You need the phase list, the baseline gate, and which
   phases are marked **DECIDE** or carry a required live check. Don't dispatch blind —
   you can't evaluate a result you don't understand.
2. **Run the baseline gate once.** If it's already red, stop and report. Burning agent
   calls against an inherited failure wastes money and produces unattributable results.
3. **List the pending decisions.** Note every phase marked `DECIDE` whose decision hasn't
   been made in the plan. Each one will halt the loop, so they get cleared first — see
   below. If there are none, skip straight to confirming the run.

## Clear the decisions first

A `DECIDE` phase halts the loop by design, and clearing them mid-run is expensive: the loop
is a cheap cold executor and a decision is the highest-judgement work in the plan. So settle
them **before** the first phase is dispatched.

Most of them aren't preference calls at all — they're questions the planner declined to
spend the tokens investigating, and an agent can answer them from the code. Fan those out.

### Dispatch, in parallel

One `Agent` call **per pending decision**, all issued in a single message so they run
concurrently. Unlike the implementation loop these are independent of each other and of
phase order, so there's nothing to serialise. Use `subagent_type: "general-purpose"`, and
**a stronger model than the loop's** — `sonnet` at minimum, whatever `--model` says. A
decision is exactly the work haiku is the wrong tool for.

```
Invoke the phase-decide skill with arguments <path-to-plan> <phase>.

Follow that skill exactly. Resolve only that phase. You are one of several agents editing
this plan concurrently: edit only your phase's own section, never rewrite the whole file,
and do not touch the preamble, the decision count, or any progress table.

End your report with a single status line, per the skill.
```

Parallel agents writing one file is safe here only because `phase-decide` confines each
edit to its own phase block. Don't widen that — never dispatch two agents onto the same
phase, and don't do plan edits of your own while they're in flight.

### Reconcile

When they've all returned, you own the shared regions they were told to leave alone. Re-read
the plan and update the preamble's decision count and any progress table so they agree with
the phase bodies. If two agents' edits collided, the plan is the truth — read it, don't
reason from the reports.

Then handle what came back unresolved. A genuine preference call **should** come back
unresolved: a dispatched agent has no channel to a human, so the skill reports it up rather
than guessing. Put those to the user yourself with `AskUserQuestion`, batched, then write
the answers into the plan — a decision that lives only in this conversation is invisible to
every cold agent the loop is about to dispatch.

If a decision came back with structural knock-on — phases needing to merge, split, or
reorder — **stop and hand back to `/phase-plan`**. Don't restructure the plan yourself and
don't start the loop against a plan you know is now mis-sequenced.

### Confirm the run

State how many phases are outstanding, what got decided and how, the model, and that this
will write code and (per most plans) commit per phase. This is a long unattended sequence of
writes — get a go-ahead unless the user already gave one.

## The loop

For each phase, one iteration:

### Dispatch

One `Agent` call, **synchronous** (`run_in_background: false`) — you need the result before
deciding whether to continue. `subagent_type: "phase-worker"` — this agent carries the
standing implementation instructions (scope discipline, ambiguity handling, report format),
so the dispatch prompt below doesn't have to restate them. `model` per the flag.

The prompt is deliberately bare. The skill is the instructions; anything you add is context
the next agent won't have and is a chance to contradict the plan:

```
Invoke the phase-implement skill with argument <path-to-plan>.

Follow that skill exactly. Implement only the next unimplemented phase.

End your report with a single status line: either "STATUS: ok" or
"STATUS: problem — <one-sentence reason>". Use "problem" for anything you'd want a human
to weigh in on: blocked, red gate, reverted work, a DECIDE phase, ambiguity, a drifted
premise, or a deviation from the plan you judged significant. An outstanding live check
you couldn't run is not a problem — note it in the report body, but still report ok.
```

Do not paste phase content, prior results, or your own commentary into the prompt. If you
find yourself wanting to, the plan is underspecified — fix the plan, not the prompt.

### Continue or stop

Trust the subagent's report — you're not re-running its checks or re-reading the plan
yourself. Read the status line:

**Stop the run** on:
- `STATUS: problem`, whatever the reason given.
- No status line at all, or a report too garbled to tell — treat missing signal as a
  problem, not as success.
- No phases remain.

**Continue** on `STATUS: ok`, including a phase that reports an outstanding live check —
phases are independent, so an unrun live check doesn't invalidate the next one. Just carry
it forward into the final report.

When you stop early, **stop cleanly**: don't try to fix the failing phase yourself, and
don't skip past it to a later one. The user decides what happens next. Leave the tree and
the plan exactly as the agent left them so they can see the real state.

A `DECIDE` phase reaching the loop means one was added late, or the pre-loop pass left it
unresolved. Stop as normal and say it needs `/phase-decide` — don't settle it inline. The
pre-loop pass exists so decisions are made against a clean tree, before any phase has
landed; deciding halfway through means deciding against a tree the plan doesn't describe.

## Report

A table: phase, status, notes. Then:

- What was decided in the pre-loop pass, one line each — what was chosen and whether an
  agent settled it from evidence or the user chose. Skip this if there were no decisions.
- Where the run stopped and **why**, in one sentence.
- Every outstanding live check the subagents flagged, with its command.
- Anything a subagent deviated on.
- What's left, and what the next invocation would pick up.

Be accurate about partial completion. "Landed 4 of 8, stopped at phase 5 pending your
decision" is the useful report. Never round a stopped run up to a finished one.

## Notes on cost and model choice

`haiku` is the default because these phases are pre-specified: the plan states the file,
the change, and the checks, so the agent is executing rather than designing. That's the
regime where a cheap model is genuinely sufficient, and the orchestrator trusting the
subagent's own status line — rather than re-doing its work — is what keeps this loop cheap.

The pre-loop decision pass is the deliberate exception. Nothing is pre-specified there —
that's the point of the marker — so it gets a stronger model regardless of `--model`.
Cheapness in the loop is bought by the decisions already being made.

Raise the model for a specific phase (rerun that one phase with `--model sonnet`) when it
turns out to need judgement: a code sketch that doesn't apply cleanly, a subtle refactor, a
phase whose premise has drifted. Repeated failures on one phase are a signal the plan is
underspecified there — the fix belongs in the plan, so the next cold agent doesn't hit the
same wall.
