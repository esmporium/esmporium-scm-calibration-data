#!/usr/bin/env bash
#
# The daily search, for cron: search ESGF, resolve, record, and email the report.
#
#   0 18 * * * /data/esmporium/esmporium-scm-calibration-data/scripts/run-search.sh --all
#
# Extra arguments are passed to `scm-data search`. By default the email goes to the
# first EMAIL_RECIPIENTS address only; add `--all` once it is ready for everyone.
#
# Held under a lock: if yesterday's search is somehow still running, today's is
# skipped (and says so in the log) rather than running two at once.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# Files written here (database, logs, locks) stay writable by the group, so everyone
# in it can run the live clone and pick up where the last run left off.
umask 002

# cron starts with a near-empty PATH; uv is usually installed per user.
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/usr/local/bin:$PATH"
# The uv cache and the repository are usually on different filesystems on a server.
export UV_LINK_MODE=copy

if ! command -v uv > /dev/null; then
    echo "uv is not on PATH. Install it, or add its directory to the PATH line in $0" >&2
    exit 1
fi

mkdir -p logs
LOG_FILE="logs/search-$(date +%Y-%m).log"
SUMMARY_FILE="logs/search-summary-$(date +%Y-%m).log"
LOCK_FILE="logs/search.lock"

# A line for both logs: the full one (stdout, below) and the milestones-only one.
note() { echo "=== $(date --iso-8601=seconds 2> /dev/null || date) $* ===" | tee -a "$SUMMARY_FILE"; }

{
    note "search starting"
    if ! flock -n 9; then
        note "another search is still running (lock $LOCK_FILE held): skipping"
        exit 0
    fi
    SCM_STAGE="daily" uv run scm-data search --send "$@"
    note "search finished ok"
} 9> "$LOCK_FILE" >> "$LOG_FILE" 2>&1 || {
    status=$?
    echo "Daily search FAILED (exit $status). Last 40 lines of $LOG_FILE:" >&2
    tail -40 "$LOG_FILE" >&2
    exit "$status"
}
