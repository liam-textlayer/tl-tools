#!/bin/bash
# PostToolUse hook (any tool): in a session with a status-page marker, marks Claude
# as working in the state file beside the status file. Does nothing otherwise.
set -uo pipefail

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
session=$(jq -r '.session_id // empty' <<< "$input" 2>/dev/null) || exit 0

if [ -z "$session" ] || [ ! -f "$MARKER_DIR/$session" ]; then
    exit 0
fi

write_claude_state working "$(jq -r '.status_file // empty' "$MARKER_DIR/$session" 2>/dev/null)"
exit 0
