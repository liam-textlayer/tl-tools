#!/bin/bash
# PostToolUse hook (Edit|Write): blocks a comment/docstring citing a plan or
# design doc section (e.g. "(§3)"). Those citations rot once the doc is
# gitignored, rewritten, or simply belongs to a different repo than the code
# ends up in; the reason belongs inline in the comment itself.
#
# Only active once /phase-implement has run this session (marker set by
# mark-phase-implement-active.sh) — that's where these citations actually
# come from, copied verbatim out of a plan's code sketches.
#
# Skips *.md entirely: those are prose documents (plans, designs, notes)
# where citing a section is the normal, legitimate thing to do. Only source
# comments and docstrings are the target.
set -euo pipefail

MARKER_DIR="$HOME/.claude/hooks/.active-sessions"

input=$(cat)
session=$(jq -r '.session_id // empty' <<< "$input")

if [ -z "$session" ] || [ ! -f "$MARKER_DIR/$session" ]; then
    exit 0
fi

file=$(jq -r '.tool_input.file_path // empty' <<< "$input")

if [ -z "$file" ] || [ ! -f "$file" ]; then
    exit 0
fi

case "$file" in
    *.md)
        exit 0
        ;;
esac

if grep -qF '§' "$file" 2>/dev/null; then
    jq -n --arg f "$file" '{
        decision: "block",
        reason: ($f + " contains \"§\" in a comment or docstring — a plan/design-doc section citation. Remove it and rewrite the comment to state the reason in plain terms that stand on their own, without citing a doc section.")
    }'
fi
