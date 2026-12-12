#!/usr/bin/env bash
# Query a user's queue or one job's live and accounting records.
set -u

usage() {
    printf 'Usage: %s [JOB_ID]\n' "$0" >&2
    exit 2
}

if [[ $# -gt 1 ]]; then
    usage
fi

if ! command -v squeue >/dev/null 2>&1; then
    echo "ERROR: squeue is not available in PATH" >&2
    exit 127
fi

if [[ $# -eq 0 ]]; then
    USER_NAME="$(id -un)"
    echo "=== QUEUE: $USER_NAME ==="
    squeue -u "$USER_NAME"
    exit $?
fi

JOB_ID="$1"
if [[ ! "$JOB_ID" =~ ^[0-9]+(_[0-9]+)?$ ]]; then
    echo "ERROR: invalid job ID: $JOB_ID" >&2
    usage
fi

echo "=== LIVE QUEUE RECORD ==="
squeue -j "$JOB_ID" 2>&1 || true

echo
echo "=== ACCOUNTING RECORD ==="
if command -v sacct >/dev/null 2>&1; then
    sacct -X -j "$JOB_ID" --format=JobID,JobName,Partition,State,Elapsed,AllocCPUS,MaxRSS,ExitCode 2>&1 || true
else
    echo "sacct is not available in PATH"
fi

echo
echo "=== DETAILED JOB RECORD ==="
if command -v scontrol >/dev/null 2>&1; then
    scontrol show job "$JOB_ID" 2>&1 || true
fi
