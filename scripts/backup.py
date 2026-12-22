"""One private PostgreSQL archive per run. Linux, local disk + mounted storage."""
import argparse
import contextlib
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from urllib.parse import parse_qsl, unquote, urlsplit

STAMP = "%Y%m%dT%H%M%SZ"
NAME = re.compile(r"medarchive-([0-9]{8}T[0-9]{6}Z)\.dump(\.age)?")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def private(folder):
    info = folder.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700, "expected private 0700 backup directory")


def archives(folder, encrypted):
    for path in folder.iterdir():
        match = NAME.fullmatch(path.name)
        if not match or bool(match[2]) != encrypted:
            continue
        try:
            stamp = datetime.strptime(match[1], STAMP).replace(tzinfo=UTC)
        except ValueError:
            continue
        info = path.lstat()
        if (stat.S_ISREG(info.st_mode) and info.st_size and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o600):
            yield stamp, path


def buckets(stamp):
    day = stamp.toordinal()
    return (day * 24 + stamp.hour, day, (day - 1) // 7, stamp.year * 12 + stamp.month)


def rotate(folder, now, encrypted, protected=()):
    # Expiration alone must never empty a repository, even after years offline.
    newest = True
    seen = set()
    current = buckets(now)
    for stamp, path in sorted(archives(folder, encrypted), reverse=True):
        if stamp > now:
            continue
        slots = {(i, slot) for i, (slot, limit) in enumerate(zip(buckets(stamp), (48, 30, 12, 12)))
                 if current[i] - slot < limit}
        if newest or slots - seen or path.name in protected:
            newest = False
            seen.update(slots)
        else:
            path.unlink()


@contextlib.contextmanager
def temporary(folder):
    fd, name = tempfile.mkstemp(prefix=".partial-", dir=folder)
    os.close(fd)
    path = Path(name)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def pg_environment(raw, passfile, folder):
    url = urlsplit(raw)
    query = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True)
    require(url.scheme == "postgresql+asyncpg" and url.hostname and url.port != 0
            and unquote(url.username or "") == "medarchive_backup" and url.password
            and not url.fragment and len(query) <= 1, "invalid MEDARCHIVE_BACKUP_DATABASE_URL")
    host, db, password = url.hostname, unquote(url.path[1:]), unquote(url.password)
    require(re.fullmatch(r"[a-zA-Z0-9_.:-]+", host) and re.fullmatch(r"[a-zA-Z0-9_-]+", db)
            and not any(c in password for c in "\r\n\0"), "invalid backup connection")
    # Do not forward application secrets or libpq overrides (service, options, hostaddr...).
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MEDARCHIVE_", "PG"))}
    env.update(PGHOST=host, PGPORT=str(url.port or 5432), PGDATABASE=db,
               PGUSER="medarchive_backup", PGPASSFILE=str(passfile), MEDARCHIVE_BACKUP_DIR=str(folder))
    if query:
        key, value = query[0]
        require(key == "sslmode" and value in {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"},
                "invalid backup URL option")
        env["PGSSLMODE"] = value
    fields = (host, env["PGPORT"], db, env["PGUSER"], password)
    passfile.write_text(":".join(s.replace("\\", "\\\\").replace(":", "\\:") for s in fields) + "\n")
    return env


def guard_plaintext(folder, encrypted):
    if encrypted:
        require(not any(folder.glob("medarchive-*.dump")), "legacy plaintext: migrate separately before age")


def publish(temp, final):
    info = temp.stat()
    require(info.st_size and stat.S_IMODE(info.st_mode) == 0o600, "invalid archive size or permissions")
    with temp.open("rb") as stream:
        os.fsync(stream.fileno())
    require(not os.path.lexists(final), "archive timestamp collision")
    temp.rename(final)
    fd = os.open(final.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def create(folder, now, encrypted):
    raw = os.getenv("MEDARCHIVE_BACKUP_DATABASE_URL", "")
    require(raw and raw != os.getenv("MEDARCHIVE_DATABASE_URL"), "dedicated backup URL required")
    recipient = os.getenv("MEDARCHIVE_BACKUP_AGE_RECIPIENT", "").strip()
    require(bool(recipient) == encrypted, "check backup mode and age recipient")
    guard_plaintext(folder, encrypted)
    final = folder / ("medarchive-" + now.strftime(STAMP) + ".dump" + (".age" if encrypted else ""))
    with temporary(folder) as pgpass, temporary(folder) as dump:
        env = pg_environment(raw, pgpass, folder)
        # Preserve grants, default privileges and ownership for full-fidelity restore.
        subprocess.run(["pg_dump", "--no-password", "--format=custom", "--file", dump], check=True, env=env)
        subprocess.run(["pg_restore", "--list", dump], check=True, stdout=subprocess.DEVNULL, env=env)
        if encrypted:
            with temporary(folder) as cipher:
                with cipher.open("wb") as stream:
                    subprocess.run(["age", "--encrypt", "--recipient", recipient, dump],
                                   stdout=stream, check=True, env=env)
                publish(cipher, final)
        else:
            publish(dump, final)
    return final


@contextlib.contextmanager
def external(path, local):
    # Pin the opened filesystem. A lazy unmount cannot redirect subsequent writes
    # to the bare local directory. Reject same-device systemd bind mounts too.
    require(path.is_absolute() and path.resolve(strict=True) == path and path.parent != Path("/"),
            "configure an absolute directory directly under a mount")
    mount = path.parent
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        pinned = Path(f"/proc/self/fd/{fd}")
        device = os.fstat(fd).st_dev
        require(os.path.ismount(mount) and device == mount.stat().st_dev
                and device not in (mount.parent.stat().st_dev, local.stat().st_dev)
                and pinned.samefile(path), "external filesystem is not mounted")
        private(path)
        yield pinned
        require(pinned.samefile(path) and os.path.ismount(mount), "external mount changed")
    finally:
        os.close(fd)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def transfer(source, folder, encrypted):
    guard_plaintext(folder, encrypted)
    with temporary(folder) as staging:
        with source.open("rb") as src, staging.open("wb") as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
            dst.flush()
            os.fsync(dst.fileno())
        expected = digest(source)
        require(expected == digest(staging), "external checksum mismatch")
        final = folder / source.name
        publish(staging, final)
        # Re-open the published name after both fsyncs. A failed check must
        # never make a corrupt file look like the latest completed backup.
        try:
            require(digest(final) == expected, "published checksum mismatch")
        except (OSError, RuntimeError):
            final.rename(staging)
            raise


def age_seconds(folder, encrypted):
    latest = max((stamp for stamp, _ in archives(folder, encrypted)), default=None)
    return int(time.time() - latest.timestamp()) if latest else "unknown"


def backup(folder, target, now, encrypted):
    restored = os.getenv("MEDARCHIVE_BACKUP_RESTORED", "")
    if restored:
        match = NAME.fullmatch(restored)
        require(match and bool(match[2]) == encrypted, "invalid restored archive name")
        datetime.strptime(match[1], STAMP)

    prior = max((path.name for stamp, path in archives(folder, encrypted) if stamp <= now), default=None)
    source = create(folder, now, encrypted)
    print(f"local={source.name} bytes={source.stat().st_size}", flush=True)
    with external(target, folder) as remote:
        previous = max((path.name for stamp, path in archives(remote, encrypted) if stamp <= now), default=None)
        print("previous_external_age_seconds=", age_seconds(remote, encrypted), flush=True)
        transfer(source, remote, encrypted)
        require(remote.samefile(target) and os.path.ismount(target.parent), "external mount changed")
        print("external_age_seconds=", age_seconds(remote, encrypted), flush=True)
        if restored:
            require(any(path.name == restored for repo in (folder, remote)
                        for _, path in archives(repo, encrypted)), "restore-tested snapshot not found")
        # Preserve the last external success on both sides. A newer local
        # archive may only be the result of a failed transfer.
        protected = {source.name, previous, prior, restored}
        rotate(remote, now, encrypted, protected)
    # This is deliberately outside the context: even a failed final mount
    # check, close or remote rotation must leave local history intact.
    rotate(folder, now, encrypted, protected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", action="store_true", help="read external archive age only")
    args = parser.parse_args()
    mode = os.getenv("MEDARCHIVE_BACKUP_MODE", "age")
    require(mode in ("age", "plaintext"), "invalid MEDARCHIVE_BACKUP_MODE")
    encrypted = mode == "age"
    folder = Path(os.getenv("MEDARCHIVE_BACKUP_DIR", "/var/lib/medarchive-backup/backups"))
    target = Path(os.getenv("MEDARCHIVE_BACKUP_EXTERNAL_DIR", ""))
    require(folder.is_absolute() and folder.resolve() == folder, "invalid local directory")
    if not args.status:
        folder.mkdir(mode=0o700, exist_ok=True)
    private(folder)
    if args.status:
        with external(target, folder) as remote:
            age = age_seconds(remote, encrypted)
            print("external_age_seconds=", age)
            require(isinstance(age, int) and age >= 0, "missing or future external archive")
        return
    with (folder / ".backup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        now = datetime.now(UTC).replace(microsecond=0)
        backup(folder, target, now, encrypted)


if __name__ == "__main__":
    os.umask(0o077)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    start = time.monotonic()
    try:
        main()
    except RuntimeError as error:
        sys.exit(f"backup failed: {error}")
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"backup failed: {type(error).__name__}")
    finally:
        print(f"duration_seconds={time.monotonic()-start:.3f}")
