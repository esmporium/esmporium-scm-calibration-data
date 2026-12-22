#!/usr/bin/env bash
#
# Build up a full search a few use cases at a time, emailing after each stage.
#
# For a fresh start, when waiting for the whole search before the first email (and the
# first downloads) would take too long. Each stage searches ESGF for its new use cases
# only, and solves and reports every use case so far from what the database holds.
# The download worker (hourly, from cron) follows the latest finished run, so each
# stage's downloads start within the hour of its email. The last stage covers every
# use case, so it is recorded as a full run, and tomorrow's daily search compares
# with it.
#
#   tmux new -s stages -d "scripts/run-stages.sh --all"
#
# To pick up part way through, set FROM_STAGE (1-based): every use case of the
# earlier stages is still solved and reported, but only the new ones are searched for.
#
#   tmux new -s stages -d "FROM_STAGE=2 scripts/run-stages.sh --all"
#
# Extra arguments go to every `scm-data search` (`--all`: email every recipient).
# Holds the daily search's lock throughout, so cron's search is skipped while this
# runs rather than running alongside it. A stage which fails emails its error (the
# first recipient) and the next stage goes ahead.

set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# Files written here (database, logs, locks) stay writable by the group, so everyone
# in it can run the live clone and pick up where the last run left off.
umask 002

export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/usr/local/bin:$PATH"
export UV_LINK_MODE=copy

STAGES=(
    "ecs"
    "tcr"
    "tcre-flat10 tcre-1pct"
    "zec-flat10 zec-1pct zec-bell flat10-cdr"
    "carbon-closure"
    "energy-balance-scenario-anomalies"
    "erf-transient erf-timeslice"
    "tas-scenario-anomalies"
)

mkdir -p logs
LOG_FILE="logs/search-$(date +%Y-%m).log"
SUMMARY_FILE="logs/search-summary-$(date +%Y-%m).log"
LOCK_FILE="logs/search.lock"
FROM_STAGE="${FROM_STAGE:-1}"

stamp() { date --iso-8601=seconds 2> /dev/null || date; }
# A line for both logs: the full one (stdout, below) and the milestones-only one.
note() { echo "=== $(stamp) $* ===" | tee -a "$SUMMARY_FILE"; }

{
    if ! flock -n 9; then
        note "stages: another search is running (lock $LOCK_FILE held): not starting"
        exit 1
    fi

    so_far=()
    for i in "${!STAGES[@]}"; do
        read -r -a new <<< "${STAGES[$i]}"
        so_far+=("${new[@]}")
        if (( i + 1 < FROM_STAGE )); then
            continue
        fi

        args=()
        for key in "${so_far[@]}"; do args+=(--use-case "$key"); done
        for key in "${new[@]}"; do args+=(--search-only "$key"); done

        label="$((i + 1)) of ${#STAGES[@]}: ${new[*]}"
        note "stage $label starting"
        if SCM_STAGE="$label" uv run scm-data search --send "${args[@]}" "$@"; then
            note "stage $((i + 1)) finished ok"
        else
            note "stage $((i + 1)) FAILED (exit $?): going on to the next"
        fi
    done
    note "stages: all done"
} 9> "$LOCK_FILE" >> "$LOG_FILE" 2>&1
