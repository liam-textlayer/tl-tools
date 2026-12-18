---
name: quality-review
description: Review the changes on the current branch against our code quality rules (abstractions, naming, comments). Invoke as `/quality-review [base branch or PR]`. Also use when asked to "review code quality" or "check this branch against our quality rules".
---

# Quality review

Review the changes on the current branch against the rules in `rules.md`, beside this file. This is a read-only review: report findings, never edit anything.

1. Find the changes: diff the current branch against `$1` (a base branch or PR number). If `$1` is missing, use the repo's main branch.
2. Read each changed file around the diff, so every judgement is made in context.
3. Surface any changed code that breaks a rule in `rules.md`.

## Output format

For each contentious piece of code that you find, give the file name and line number, the id of the rule it breaks, and one sentence on why, like this:

path/to/file.py:42 [A4] `data2` does not say what it holds.
path/to/file.py:88-120 [A3] Three levels of nested loops with early exits make the control flow hard to trace.

If a piece of code breaks more than one rule, list each rule on its own line.
If nothing breaks a rule, say so in one line.
