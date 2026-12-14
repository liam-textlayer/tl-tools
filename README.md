# tl-tools

Dev tooling, primarily Claude Code skills.

## Layout

- `dev/claude/skills/` — Claude Code skills (`phase-plan`, `phase-implement`, `phase-run`) for turning agreed-upon changes into a phased implementation plan, executing it one phase at a time, and running it end to end.
- `dev/claude/hooks/` — Claude Code hooks used by those skills.
- `dev/claude/claudes` — wrapper around `claude` that applies house `CLAUDE_OPTS` and a house system prompt; passes all other arguments through.
- `install` — symlinks the skills into `~/.claude/skills`, the hooks into `~/.claude/hooks`, and `claudes` into `~/bin`.

## Install

```sh
./install
```
