#!/bin/bash
# PostToolUse hook (Skill): when /phase-implement runs, drop a per-session
# marker so check-section-refs.sh only checks edits made during (or after) a
# phase-implement run this session, not every Edit/Write anywhere.
set -euo pipefail

MARKER_DIR="$HOME/.claude/hooks/.active-sessions"

input=$(cat)
skill=$(jq -r '.tool_input.skill // empty' <<< "$input")
session=$(jq -r '.session_id // empty' <<< "$input")

if [ "$skill" != "phase-implement" ] || [ -z "$session" ]; then
    exit 0
fi

mkdir -p "$MARKER_DIR"
touch "$MARKER_DIR/$session"

# Prune old markers so this directory doesn't grow forever.
find "$MARKER_DIR" -type f -mtime +1 -delete 2>/dev/null || true
