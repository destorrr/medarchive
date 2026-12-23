#!/usr/bin/env bash
# МедАрхив I11 — точка входа таймера: PATH с pg-обёртками стенда, затем scripts/backup.sh.
set -Eeuo pipefail
ROOT=/home/manager/projects/medarchive-i11
export PATH="$ROOT/i11/bin:$PATH"
exec "$ROOT/scripts/backup.sh" "$@"
