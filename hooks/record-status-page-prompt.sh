#!/bin/bash
# UserPromptSubmit hook: for sessions with a status-page marker, record when
# the user's latest prompt arrived, which is when the current turn starts.
set -euo pipefail

MARKER_DIR="$HOME/.claude/hooks/.status-page-sessions"

input=$(cat)
session=$(jq -r '.session_id // empty' <<< "$input")

if [ -z "$session" ] || [ ! -f "$MARKER_DIR/$session" ]; then
    exit 0
fi

updated=$(jq --argjson now "$(date +%s)" '.last_prompt_epoch = $now' "$MARKER_DIR/$session")
printf '%s\n' "$updated" > "$MARKER_DIR/$session"
