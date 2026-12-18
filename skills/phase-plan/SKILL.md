---
name: phase-plan
description: Turn an already-agreed set of changes into a phased implementation plan where every phase is independently landable and independently verifiable. Invoke as `/phase-plan [target file]` after a review, audit, debugging session, or design discussion has already identified what needs doing. Also use when asked for "a phased plan", "an implementation plan with phases", "break this into verifiable steps", or "a plan I can land incrementally". Writes the plan; does not implement it.
---

# Phased implementation plan

The actionable set already exists — it came out of a review, an audit, a debugging
session, or a design discussion earlier in this conversation. Your job is to turn it
into a sequence someone can execute and check, one phase at a time.

**You are writing the plan, not doing the work.** Do not start implementing. The only
code you run is what's needed to make the plan's numbers real (see *Verify the
verification* below).

## Before writing

1. **Anchor to what was decided, don't re-derive it.** The findings are settled. Don't
   re-investigate the codebase to reconfirm them, and don't quietly add new items you
   noticed along the way — if something genuinely new surfaces, name it separately and
   ask, rather than smuggling it into a phase.
2. **Confirm the target file.** If the user named one, use it. Otherwise put it next to
   whatever document holds the findings. **Read it first** — if it already has content,
   you're merging or replacing, and that's the user's call, not yours. An empty file that
   already exists is a file the user cleared for you; say so in your summary so nobody
   wonders whether you clobbered something.
3. **Sanity-check the scope.** If the discussion produced items that shouldn't be
   phases — a decision with no code attached, something already done, something too
   vague to verify — say so before writing rather than inventing a phase for it.

## Phase design

**Independently verifiable** is the whole point, and it means something specific: each
phase has an automated assertion that **fails before it and passes after**, without
depending on any other phase having landed.

- **No forward dependencies.** Phase N must be landable and checkable with phases N+1…
  absent. If two items genuinely can't be separated, they're one phase — say why.
- **Order by collision, not just by severity.** Blockers first, but when two phases touch
  the same file, put the one that *simplifies* it first so the second isn't rebased onto
  churn. Call this out explicitly when it inverts the findings' original numbering, so
  the reader isn't confused by the renumbering.
- **One commit per phase**, so any phase reverts alone.
- **Group only trivia.** Two one-line fixes can share a phase if they don't interact.
  Never group things that need separate verification.
- **Mark what's out of scope inside a phase.** Where an adjacent refactor is tempting
  (deleting now-dead code the fix makes redundant), say explicitly that it's excluded and
  why — a correctness fix shouldn't carry a behaviour-preserving refactor.

## Required structure

**Preamble:**
- The **baseline gate** — the project's actual test/type/lint commands with their
  *current expected output*, captured before any work starts, so a later failure is
  attributable. Get these from the project's own conventions, not from memory.
- Ground rules: commit granularity, the red-before discipline, what "independently
  verifiable" means here.
- A count up front: how many phases, which are blockers, which need a decision.

**Each phase:**
- Which finding it addresses, and the exact `file:line`.
- **The concrete change** — real code in a fenced block, not a description of a change.
  Include the comment you'd want left behind explaining *why*, especially where the
  broken version looked reasonable.
- **A Verify block** with three parts:
  - **Red before** — the check that demonstrates the bug is still there. This is the part
    people skip and it's the most important one: *a test that passes before the fix isn't
    testing the fix.* Give the exact command and the exact failing output.
  - **Green after** — the permanent test to add (real code), plus any existing tests that
    must keep passing and what they pin.
  - **Gate** — the full suite, with the expected new pass count.
- **Independence note** — what this phase touches and why it can't collide with the others.

**Final section:** the whole gate, then an end-to-end pass with numbered manual steps, each
tagged with the phase it exercises.

## Specific writing instructions

- Define interfaces and classes with stubs, not entire implementations. Only write explicit code when it illustrates a key point or algorithm.
- Comments and docstrings must be either extremely succinct or non-existant. Bloviating comments will get you fired.

## Verify the verification

A plan gets checked against reality, so its numbers must be real.

- **Where a check is cheap to run, run it** and paste the actual output — the failing
  assertion and real before/after figures.
- **Label anything you didn't run** as an estimate. Never present a predicted number in
  the same voice as a measured one.
- **Name what the test suite structurally cannot see.** Fakes, mocks, LLM output quality,
  real timeouts, anything network-dependent. Mark such checks as **required**, and give the concrete command.

## Decisions

If there are decisions that need to be made and can be made before writing the plan, clarify them with the user.

For decisions that can't be made until part of the plan has been run:

- Put **DECIDE** on the phase and state the options with the decision criteria that go into picking one

## Finishing

Report back with the phase table, the ordering choices that aren't obvious (especially any
renumbering vs. the findings), which phases have a pending decision, and which need a
live check.
