#!/bin/bash
# UserPromptSubmit hook: records when the user's latest prompt arrived, which is
# when the current turn starts, for sessions with a status-page marker, and marks
# Claude as working in the state file beside the status file. A prompt
# that starts with /status-page also creates the session's marker, because a
# skill the user types is loaded without a Skill tool call.
set -euo pipefail

MARKER_DIR="$HOME/.claude/hooks/.status-page-sessions"

# Records whether Claude is working or idle next to the status file, as {"state", "at"}.
# Any failure is ignored so the hook never fails because of it.
write_claude_state() {
    local state="$1" dir tmp
    if [ -z "$2" ]; then
        return 0
    fi
    dir=$(dirname "$2")
    {
        mkdir -p "$dir" &&
            tmp=$(mktemp "$dir/.claude-state.XXXXXX") &&
            printf '{"state":"%s","at":%s}\n' "$state" "$(date +%s)" > "$tmp" &&
            mv "$tmp" "$dir/claude-state.json"
    } 2>/dev/null || true
}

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
        write_claude_state working "$(jq -r '.status_file // empty' "$MARKER_DIR/$session")"
        exit 0
        ;;
esac

if [ ! -f "$MARKER_DIR/$session" ]; then
    exit 0
fi

updated=$(jq --argjson now "$now" '.last_prompt_epoch = $now' "$MARKER_DIR/$session")
printf '%s\n' "$updated" > "$MARKER_DIR/$session"
write_claude_state working "$(jq -r '.status_file // empty' <<< "$updated")"
