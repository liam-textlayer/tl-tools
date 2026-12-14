---
name: phase-implement
description: Execute the next unimplemented phase of a phased implementation plan, verify it, and mark it done in the plan file. Invoke as `/phase-implement <path-to-plan>`. Implements exactly one phase per invocation. Also use when asked to "do the next phase", "continue the plan", or "implement phase N of <plan>". Companion to `/phase-plan`, which writes these plans.
---

# Implement one phase

You are executing a plan someone already agreed to. The thinking is done; the plan is the
spec. Your job is to land **exactly one phase**, prove it works, and record that it's done.

`$1` is the path to the plan file. If no path was given, ask for one — do not guess.

**One phase per invocation.** When the phase is done and marked, stop and report. Do not
roll into the next one, however small it looks. The user re-invokes for the next.

## 1. Read the plan and find the next phase

Read the **whole** plan file first — the preamble carries the baseline gate, commit
granularity, and ground rules you're bound by, not just prose.

Pick the first phase that is not marked done. If the plan has no status markers yet (a
freshly written plan won't), don't assume phase 1 is outstanding — **run its red-before
check**. That check exists precisely to distinguish "not done" from "done":

- **Red** (the check fails / the bug reproduces) → the phase is outstanding. Proceed.
- **Green** → the phase is already implemented. Mark it done with a note that you verified
  rather than implemented it, and move to the next phase's red-before check.

If the user named a specific phase, do that one instead, but still run its red-before check
first and say so if it's already green.

**Stop and ask before implementing if:**
- The phase is marked **DECIDE** and the decision hasn't been made in the plan or the
  conversation. Present the options and the plan's recommendation; don't pick silently.
- The red-before check passes *and* the codebase clearly doesn't contain the change — that
  means the check is wrong or the finding was, and implementing on top of it is guesswork.
- The phase's premise no longer matches the code (the file moved, the function was
  rewritten). Report the drift; don't quietly reinterpret the phase.

## 2. Establish the baseline

Run the plan's baseline gate before touching anything, and compare against the expected
output the plan records. If it's already red, **stop and report** — you need to know what
was broken on arrival so a failure at step 5 is attributable to you rather than inherited.

## 3. Red before

Run the phase's red-before check and capture the actual output. You need the failure in
hand before the fix; it's what makes the green in step 5 mean something. If the plan gives
expected failing output, confirm yours matches — a *different* failure means the plan's
premise has drifted and is worth flagging before proceeding.

Add the phase's permanent test now, in its failing state, if the plan specifies one.

## 4. Implement

Apply the change the phase describes.

- **Follow the plan's code**, including the comments it says to leave behind — but strip
  any parenthetical section citation first (the plan's own sketches carry these). Copying
  one verbatim into source puts a reference to an ephemeral planning doc in code that
  outlives it; state the reason in plain terms instead. If the sketch doesn't compile or is
  subtly wrong, fix it and say so in your report — don't silently substitute a different
  design.
- **Stay inside the phase.** Honour anything the phase marks out of scope. Adjacent code
  the fix makes redundant is not yours to delete unless the phase says so; note it for
  later instead.
- **Don't pre-implement later phases**, even one-liners, even in a file you already have
  open. It breaks the independent-verifiability the plan is built on.
- **Keep docstrings terse.** A plan's phase writeup justifies a design choice at length —
  that's for the reader deciding whether to approve the phase, not for the function itself.
  Don't carry that length into the docstring: if the module docstring or a sibling function
  already says why (no abstracts, no token cap, effort is hardcoded), a one-line docstring
  restating what the function does is enough. Put a *new* "why" in a short inline comment
  at the line it explains, not in a paragraph up top.
- **No line-number references in docstrings or comments** (`openrouter.py:438`, `§3`,
  section citations). They rot the moment the referenced file moves a line, and they read
  as a pointer into a document the reader may not have open. State the reason in plain
  terms instead of citing where else it's written down.

## 5. Green after, then the gate

In order:

1. The red-before check now passes (or the new test is green).
2. Any existing tests the phase names as regression guards still pass — the plan says what
   they pin; check that specifically.
3. The full baseline gate, matching the plan's expected new pass count. If the count is
   off, find out why before proceeding; an unexplained delta is a real signal.

**If the gate is red, do not mark the phase done.** Either fix it, or revert your change
and report what happened. A phase that doesn't verify isn't finished — say so plainly
rather than marking it done with a caveat.

**Live checks:** if the phase marks one **required** (things the suite structurally can't
see — fakes, LLM output quality, real timeouts, network), run it if you can. If you can't
(no server, no credentials, needs a human eye), mark the phase **done, live check
outstanding** and name the exact command the user needs to run. Never record a required
live check as passed when you didn't run it.

## 6. Mark it done

Edit the plan file in place. Directly under the phase's heading, add or update:

```
> **Status:** ✅ Done — <YYYY-MM-DD>. Gate: <pass counts>. <Live check outstanding: … | Verified only, was already implemented.>
```

Use `⏳ Live check outstanding` or `⚠️ Blocked — <reason>` in place of `✅ Done` where
those apply. If the plan has a progress table or checklist near the top, update that too so
the two can't disagree.

Keep the phase's content intact — the next reader needs to see what was done, and a future
regression needs the red-before check to still be there.

## 7. Commit

Follow the plan's stated commit granularity — these plans usually specify one commit per
phase so phases revert independently. Otherwise leave the work uncommitted and say so.

Never commit to the default branch; branch first if that's where you are. Include the plan
file's status edit in the same commit as the code, so the record and the change move
together.

## Report

Tell the user:
- Which phase you did, and that it was **one** phase.
- The red-before output and the green-after output — the actual before/after, briefly.
- The gate result, with counts.
- Anything you deviated from in the plan, and why.
- Any live check still outstanding, with the command.
- What the next phase is, and whether it needs a decision before it can run.

Then stop. Offer the next phase; don't start it.
