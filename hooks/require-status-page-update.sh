#!/bin/bash
# Stop hook: in a session running /status-page, keeps Claude from ending a turn
# until the status page has been rewritten and every pending comment on it has
# been answered. Any failure to find out allows stopping, so Claude is never
# trapped.
#
# IDEA_REVIEW_BIN overrides the idea-review launcher.
set -uo pipefail

MARKER_DIR="$HOME/.claude/hooks/.status-page-sessions"

input=$(cat)
session=$(jq -r '.session_id // empty' <<< "$input" 2>/dev/null) || exit 0

if [ -z "$session" ] || [ ! -f "$MARKER_DIR/$session" ]; then
    exit 0
fi

if [ "$(jq -r '.stop_hook_active // false' <<< "$input" 2>/dev/null)" = "true" ]; then
    exit 0
fi

status_file=$(jq -r '.status_file // empty' "$MARKER_DIR/$session") || exit 0
last_prompt=$(jq -r '.last_prompt_epoch // 0' "$MARKER_DIR/$session") || exit 0

if [ -z "$status_file" ]; then
    exit 0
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
    exit 0
fi

pending=$("$IDEA_REVIEW_BIN" list --root "$root" --file "$name" --status pending 2>/dev/null) || exit 0
pending_count=$(jq -r '.threads | length' <<< "$pending" 2>/dev/null) || exit 0

last_send=$(jq -r '
    [.events[]? | select(.type == "send") | .created_at | sub("\\+00:00$"; "Z") | fromdateiso8601]
    | max // 0' <<< "$events" 2>/dev/null) || exit 0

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
fi
exit 0
