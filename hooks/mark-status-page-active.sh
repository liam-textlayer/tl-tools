#!/bin/bash
# PostToolUse hook (Skill): when /status-page runs, drop a per-session marker
# holding the session, transcript, working directory and status file, so the
# other status-page hooks only act on sessions that opted in.
set -euo pipefail

MARKER_DIR="$HOME/.claude/hooks/.status-page-sessions"

input=$(cat)
skill=$(jq -r '.tool_input.skill // empty' <<< "$input")
session=$(jq -r '.session_id // empty' <<< "$input")

if [ "$skill" != "status-page" ] || [ -z "$session" ]; then
    exit 0
fi

mkdir -p "$MARKER_DIR"

# The first turn starts now, so the status file must be written after this moment.
jq --argjson now "$(date +%s)" '{
    session_id: .session_id,
    transcript_path: .transcript_path,
    cwd: .cwd,
    status_file: (.cwd + "/.status-page/STATUS.md"),
    last_prompt_epoch: $now
}' <<< "$input" > "$MARKER_DIR/$session"

# Prune old markers so this directory doesn't grow forever.
find "$MARKER_DIR" -type f -mtime +1 -delete 2>/dev/null || true
