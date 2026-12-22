#!/usr/bin/env bash
# Ubuntu Server 24.04. Stage units only. Never enable, migrate or seed here.
set -Eeuo pipefail
umask 077
cd /opt/medarchive
[[ $EUID -eq 0 ]] || { echo "Run as root" >&2; exit 1; }
. /etc/os-release
[[ $ID == ubuntu && $VERSION_ID == 24.04 ]]
.venv/bin/python -c 'import sys; assert sys.version_info[:2] == (3,12)'
for tool in pg_dump pg_restore; do
    [[ $("$tool" --version) == *" 16."* ]]
done
for account in medarchive medarchive-backup; do
    if ! id -u "$account" >/dev/null 2>&1; then
        useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$account"
    fi
done
install -d -o root -g root -m 0700 /etc/medarchive
install -d -o medarchive-backup -g medarchive-backup -m 0700 /var/lib/medarchive-backup
install -d -o medarchive-backup -g medarchive-backup -m 0700 /var/lib/medarchive-backup/backups

runtime=/etc/medarchive/medarchive.env
backup=/etc/medarchive/backup.env
if [[ -f $runtime ]] && grep -Eq '^MEDARCHIVE_(BACKUP_|MIGRATION_)' "$runtime"; then
    echo "Separate legacy credentials and reconcile old archives before upgrade" >&2
    exit 1
fi
if [[ ! -e $runtime ]]; then
    cat > "$runtime" <<'ENV'
MEDARCHIVE_ENVIRONMENT=production
MEDARCHIVE_SECRET_KEY=
MEDARCHIVE_DATABASE_URL=
MEDARCHIVE_TRANSPORT=https
MEDARCHIVE_COOKIE_SECURE=true
ENV
fi
if [[ ! -e $backup ]]; then
    cat > "$backup" <<'ENV'
MEDARCHIVE_BACKUP_DATABASE_URL=
MEDARCHIVE_BACKUP_MODE=age
MEDARCHIVE_BACKUP_AGE_RECIPIENT=
MEDARCHIVE_BACKUP_DIR=/var/lib/medarchive-backup/backups
MEDARCHIVE_BACKUP_EXTERNAL_DIR=/mnt/medarchive/archives
# Exact filename retained after the last successful D19 restore drill.
MEDARCHIVE_BACKUP_RESTORED=
ENV
fi
chown root:root "$runtime" "$backup"
chmod 0600 "$runtime" "$backup"
for unit in medarchive.service medarchive-backup.service medarchive-backup.timer; do
    install -o root -g root -m 0644 "scripts/$unit" /etc/systemd/system/
done
systemctl daemon-reload
echo 'Units staged only. Configure both files, mount and proxy. Follow I11-FIRST-DEPLOYMENT.md.'
