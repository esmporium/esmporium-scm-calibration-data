#!/usr/bin/env bash
#
# The download worker, for cron, every hour:
#
#   5 * * * * /data/esmporium/esmporium-scm-calibration-data/scripts/run-download.sh
#
# Downloads what the latest recorded search chose, under the retry policy, until
# there is nothing left it may try. If a worker is already running, this one exits at
# once (the worker holds a lock next to the database), so an hourly entry simply
# restarts the worker whenever it has finished or died.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# Files written here (database, logs, locks) stay writable by the group, so everyone
# in it can run the live clone and pick up where the last run left off.
umask 002

export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/usr/local/bin:$PATH"
export UV_LINK_MODE=copy

if ! command -v uv > /dev/null; then
    echo "uv is not on PATH. Install it, or add its directory to the PATH line in $0" >&2
    exit 1
fi

mkdir -p logs
LOG_FILE="logs/download-$(date +%Y-%m).log"

{
    echo "=== $(date --iso-8601=seconds 2> /dev/null || date) download worker starting ==="
    uv run scm-data download "$@"
    echo "=== $(date --iso-8601=seconds 2> /dev/null || date) download worker finished ==="
} >> "$LOG_FILE" 2>&1 || {
    status=$?
    echo "Download worker FAILED (exit $status). Last 40 lines of $LOG_FILE:" >&2
    tail -40 "$LOG_FILE" >&2
    exit "$status"
}
