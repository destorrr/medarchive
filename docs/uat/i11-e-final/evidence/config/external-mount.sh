#!/usr/bin/env bash
# МедАрхив I11 — тестовое внешнее хранилище: sshfs на OnlyOffice 192.168.2.37.
set -Eeuo pipefail
ROOT=/home/manager/projects/medarchive-i11
MNT="$ROOT/i11/backup/external"
SSHFS="$ROOT/i11/opt/usr/bin/sshfs"
KEY="$ROOT/i11/etc/onlyoffice_ed25519"
case "${1:-}" in
  start)
    mkdir -p "$MNT"
    if mountpoint -q "$MNT"; then exit 0; fi
    "$SSHFS" manager@192.168.2.37:/home/manager/medarchive-external "$MNT" \
      -o IdentityFile="$KEY" -o StrictHostKeyChecking=accept-new -o idmap=user \
      -o reconnect,ServerAliveInterval=15,ServerAliveCountMax=3
    ;;
  stop)
    if mountpoint -q "$MNT"; then fusermount3 -u "$MNT"; fi
    ;;
  status)
    mountpoint -q "$MNT"
    ;;
  *) echo "usage: $0 start|stop|status" >&2; exit 2;;
esac
