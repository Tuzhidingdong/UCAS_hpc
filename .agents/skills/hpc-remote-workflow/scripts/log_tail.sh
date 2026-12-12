#!/usr/bin/env bash
# Read a bounded tail from one existing file; never recursively scans a directory.
set -euo pipefail

usage() {
    echo "Usage: $0 LOG_FILE [LINES (1-500, default 80)]" >&2
    exit 2
}

[[ $# -ge 1 && $# -le 2 ]] || usage
LOG_FILE="$1"
LINES="${2:-80}"

if [[ ! "$LINES" =~ ^[0-9]+$ ]] || (( LINES < 1 || LINES > 500 )); then
    echo "ERROR: LINES must be an integer between 1 and 500" >&2
    exit 2
fi

if [[ ! -f "$LOG_FILE" || ! -r "$LOG_FILE" ]]; then
    echo "ERROR: file is missing or unreadable: $LOG_FILE" >&2
    exit 1
fi

printf '=== %s (last %s lines) ===\n' "$LOG_FILE" "$LINES"
tail -n "$LINES" -- "$LOG_FILE"
