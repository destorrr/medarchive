#!/usr/bin/env bash
# Keep the timer and operator entry point stable.
set -Eeuo pipefail
umask 077
exec python3 "$(dirname "$0")/backup.py" "$@"
