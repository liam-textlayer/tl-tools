# tl-tools

Personal tooling for Claude Code and pi: skills, agents, hooks, launcher scripts and prompts.

## Layout

- `agents/` - Claude Code subagent definitions, and the templates and shared guidelines they are rendered from.
- `bin/` - launcher scripts for `claude` and `pi`, and the Astra review helper.
- `hooks/` - Claude Code hooks used by the skills.
- `idea-review/` - local browser tool for reviewing Markdown files, with its own README and the `review-file` skill.
- `pi-commands/` - slash commands for the `pi-write` wrapper.
- `pi-extensions/` - pi extensions.
- `skills/` - Claude Code skills.
- `system-prompts/` - system prompts that the launcher scripts load.
- `tests/` - `install/` builds a clean container and checks that `./install` links everything into place.
- `install` - links everything into place.

## Install

```sh
./install
```

Links skills, hooks and agents into `~/.claude`, skills and extensions into `~/.pi/agent`, and launcher scripts into `~/bin`.

`./install --with-sidecar` also links `sidecar` into `~/bin`.
