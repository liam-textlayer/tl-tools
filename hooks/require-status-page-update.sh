#!/bin/bash
# Stop hook: in a session running /status-page, keeps Claude from ending a turn
# until the status page has been rewritten and every pending comment on it has
# been answered. Any failure to find out allows stopping, so Claude is never
# trapped. Every allowed stop marks Claude as idle in the state file beside the
# status file.
#
# IDEA_REVIEW_BIN overrides the idea-review launcher.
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

status_file=$(jq -r '.status_file // empty' "$MARKER_DIR/$session" 2>/dev/null) || status_file=""

# Allows the stop after recording that Claude is idle.
allow_stop() {
    write_claude_state idle "$status_file"
    exit 0
}

if [ "$(jq -r '.stop_hook_active // false' <<< "$input" 2>/dev/null)" = "true" ]; then
    allow_stop
fi

last_prompt=$(jq -r '.last_prompt_epoch // 0' "$MARKER_DIR/$session") || allow_stop

if [ -z "$status_file" ]; then
    allow_stop
fi

if [ -z "${IDEA_REVIEW_BIN:-}" ]; then
    hook_dir=$(dirname "$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$0")")
    IDEA_REVIEW_BIN="$hook_dir/../idea-review/idea-review"
fi

root=$(dirname "$status_file")
name=$(basename "$status_file")

events=$("$IDEA_REVIEW_BIN" wait --root "$root" --file "$name" --after 0 --timeout 0 2>/dev/null)
events_status=$?
# Exit code 3 means no events yet, which is fine.
if [ "$events_status" -ne 0 ] && [ "$events_status" -ne 3 ]; then
    allow_stop
fi

pending=$("$IDEA_REVIEW_BIN" list --root "$root" --file "$name" --status pending 2>/dev/null) || allow_stop
pending_count=$(jq -r '.threads | length' <<< "$pending" 2>/dev/null) || allow_stop

last_send=$(jq -r '
    [.events[]? | select(.type == "send") | .created_at | sub("\\+00:00$"; "Z") | fromdateiso8601]
    | max // 0' <<< "$events" 2>/dev/null) || allow_stop

turn_start=$last_prompt
if [ "$last_send" -gt "$turn_start" ]; then
    turn_start=$last_send
fi

# GNU stat first: BSD stat rejects -c, and GNU stat treats BSD's -f as a different option.
modified=$(stat -c %Y "$status_file" 2>/dev/null || stat -f %m "$status_file" 2>/dev/null || echo 0)

if [ "$pending_count" -gt 0 ]; then
    jq -n --arg reason "The status page has $pending_count pending comment(s). Answer the pending comments in their threads, then rewrite the status page." \
        '{decision: "block", reason: $reason}'
    exit 0
fi

if [ "$modified" -lt "$turn_start" ]; then
    jq -n --arg reason "The status page at $status_file was not updated this turn. Rewrite the status page to match where the work stands now." \
        '{decision: "block", reason: $reason}'
    exit 0
fi
allow_stop
