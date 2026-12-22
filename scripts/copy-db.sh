#!/usr/bin/env bash
#
# Copy the SQLite database safely, even while a search or download is writing to it.
#
#   scripts/copy-db.sh SOURCE.sqlite DESTINATION.sqlite
#
# Uses SQLite's online backup, which copies a consistent snapshot. A plain `cp` of a
# database in WAL mode can copy a half-written state, or miss what is still in the
# -wal file. The explanations folder beside the database is copied too, if there is
# one. Refuses to overwrite an existing destination.

set -euo pipefail

if [[ $# -ne 2 ]]; then
    echo "usage: $0 SOURCE.sqlite DESTINATION.sqlite" >&2
    exit 2
fi
SOURCE="$1"
DESTINATION="$2"

if [[ ! -f "$SOURCE" ]]; then
    echo "no database at $SOURCE" >&2
    exit 1
fi
if [[ -e "$DESTINATION" ]]; then
    echo "$DESTINATION already exists: not overwriting it" >&2
    exit 1
fi

mkdir -p "$(dirname "$DESTINATION")"
python3 - "$SOURCE" "$DESTINATION" << 'EOF'
import sqlite3
import sys

# Not mode=ro: a WAL database read-only cannot be opened when its -shm file is
# missing. The backup only reads the source.
source = sqlite3.connect(sys.argv[1])
destination = sqlite3.connect(sys.argv[2])
with destination:
    source.backup(destination)
destination.close()
source.close()
EOF
echo "copied $SOURCE -> $DESTINATION ($(du -h "$DESTINATION" | cut -f1))"

EXPLANATIONS="$(dirname "$SOURCE")/explanations"
if [[ -d "$EXPLANATIONS" && "$(cd "$(dirname "$SOURCE")" && pwd)" != "$(cd "$(dirname "$DESTINATION")" && pwd)" ]]; then
    cp -r "$EXPLANATIONS" "$(dirname "$DESTINATION")/"
    echo "copied $EXPLANATIONS"
fi
