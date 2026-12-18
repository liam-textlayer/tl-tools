#!/bin/bash
# UserPromptSubmit hook: records when the user's latest prompt arrived, which is
# when the current turn starts, for sessions with a status-page marker. A prompt
# that starts with /status-page also creates the session's marker, because a
# skill the user types is loaded without a Skill tool call.
set -euo pipefail

MARKER_DIR="$HOME/.claude/hooks/.status-page-sessions"

input=$(cat)
session=$(jq -r '.session_id // empty' <<< "$input")
prompt=$(jq -r '.prompt // empty' <<< "$input")

if [ -z "$session" ]; then
    exit 0
fi

now=$(date +%s)

case "$prompt" in
    "/status-page" | "/status-page "* | "/status-page"$'\n'*)
        mkdir -p "$MARKER_DIR"
        jq --argjson now "$now" '{
            session_id: .session_id,
            transcript_path: .transcript_path,
            cwd: .cwd,
            status_file: (.cwd + "/.status-page/STATUS.md"),
            last_prompt_epoch: $now
        }' <<< "$input" > "$MARKER_DIR/$session"
        find "$MARKER_DIR" -type f -mtime +1 -delete 2>/dev/null || true
        exit 0
        ;;
esac

if [ ! -f "$MARKER_DIR/$session" ]; then
    exit 0
fi

updated=$(jq --argjson now "$now" '.last_prompt_epoch = $now' "$MARKER_DIR/$session")
printf '%s\n' "$updated" > "$MARKER_DIR/$session"
