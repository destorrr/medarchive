from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import fcntl
import os
import subprocess

import pytest

from scripts import backup

NOW = datetime(2026, 3, 2, 0, 0, 30, tzinfo=UTC)
URL = "postgresql+asyncpg://medarchive_backup:test@localhost:5432/lab"


def archive(folder, stamp, encrypted=True):
    path = folder / ("medarchive-" + stamp.strftime(backup.STAMP) + ".dump" + (".age" if encrypted else ""))
    path.write_bytes(b"finished")
    path.chmod(0o600)
    return path


@pytest.mark.parametrize("encrypted", [True, False])
def test_calendar_union_holes_and_repeat(tmp_path, encrypted):
    # Monday, March 2. First hour of each period; leave deliberate gaps.
    def add(stamp):
        return archive(tmp_path, stamp, encrypted)
    keep = [add(NOW), add(NOW-timedelta(hours=47)), add(NOW-timedelta(days=29)),
            add(NOW-timedelta(weeks=11)), add(NOW.replace(year=2025, month=4)),
            add(NOW-timedelta(hours=25)), add(NOW-timedelta(days=28)),
            add(NOW-timedelta(weeks=10)), add(NOW.replace(month=1, day=31, hour=23))]
    # A boundary outside one window can still win another. Pin newer representatives.
    keep.extend([add(NOW-timedelta(days=27)), add(NOW.replace(month=2, day=25))])
    remove = [add(NOW-timedelta(seconds=10)), add(NOW-timedelta(hours=48)),
              add(NOW-timedelta(days=30)), add(NOW-timedelta(weeks=12)),
              add(NOW.replace(year=2025, month=3))]
    # 12 weeks ago may win December; add a more recent December representative.
    keep.append(add(NOW.replace(year=2025, month=12, day=31)))
    other = archive(tmp_path, NOW-timedelta(days=500), not encrypted)
    unknown = [tmp_path / name for name in (".partial-1", "medarchive-old.dump.age",
               "medarchive-20250230T000000Z.dump", "medarchive-20100101T000000Z.dump.age")]
    for item in unknown:
        item.touch()
    link = tmp_path / ("medarchive-20000101T000000Z.dump" + (".age" if encrypted else ""))
    link.symlink_to(other)
    for _ in range(2):
        backup.rotate(tmp_path, NOW, encrypted)
        assert all(p.exists() for p in keep + unknown + [other, link])
        assert all(not p.exists() for p in remove)


@pytest.mark.parametrize("raw", ["", URL.replace("backup", "runtime"), URL.replace("backup", "owner"),
                                  URL+"?user=postgres", URL+"?sslmode=no", URL.replace("test", "%0A"),
                                  URL.replace("test", ""), URL.replace("asyncpg", "other")])
def test_connection_fails_closed(tmp_path, raw):
    with pytest.raises((RuntimeError, ValueError)):
        backup.pg_environment(raw, tmp_path/"pgpass", tmp_path)


def test_no_fallback_or_secret_leak(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDARCHIVE_DATABASE_URL", URL)
    monkeypatch.delenv("MEDARCHIVE_BACKUP_DATABASE_URL", raising=False)
    monkeypatch.setenv("PGOPTIONS", "-c role=postgres")
    with pytest.raises(RuntimeError, match="dedicated"):
        backup.create(tmp_path, NOW, False)
    monkeypatch.setenv("MEDARCHIVE_BACKUP_DATABASE_URL", URL)
    with pytest.raises(RuntimeError, match="dedicated"):
        backup.create(tmp_path, NOW, False)
    with backup.temporary(tmp_path) as file:
        env = backup.pg_environment(URL.replace("test", "p%3Ass"), file, tmp_path)
        assert "PGOPTIONS" not in env and "MEDARCHIVE_DATABASE_URL" not in env
        assert file.stat().st_mode & 0o777 == 0o600 and file.read_text().endswith("p\\:ss\n")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("failed", ["pg_dump", "pg_restore", "age"])
def test_failed_stage_never_publishes(monkeypatch, tmp_path, failed):
    monkeypatch.setenv("MEDARCHIVE_BACKUP_DATABASE_URL", URL)
    monkeypatch.setenv("MEDARCHIVE_BACKUP_AGE_RECIPIENT", "synthetic")

    def fail(args, **kwargs):
        if args[0] == failed:
            raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(backup.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        backup.create(tmp_path, NOW, True)
    assert not list(tmp_path.iterdir())


def test_no_plaintext_migration_or_invalid_optin(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDARCHIVE_BACKUP_DATABASE_URL", URL)
    monkeypatch.delenv("MEDARCHIVE_BACKUP_AGE_RECIPIENT", raising=False)
    with pytest.raises(RuntimeError, match="recipient"):
        backup.create(tmp_path, NOW, True)
    monkeypatch.setenv("MEDARCHIVE_BACKUP_AGE_RECIPIENT", "synthetic")
    legacy = archive(tmp_path, NOW, False)
    with pytest.raises(RuntimeError, match="legacy"):
        backup.create(tmp_path, NOW, True)
    with pytest.raises(RuntimeError, match="mode"):
        backup.create(tmp_path, NOW, False)
    assert legacy.read_bytes() == b"finished"


def test_external_corruption_and_retry(tmp_path, monkeypatch):
    remote = tmp_path/"remote"
    remote.mkdir()
    source = archive(tmp_path, NOW)
    old = archive(remote, NOW-timedelta(days=400))
    with monkeypatch.context() as patch:
        patch.setattr(backup.shutil, "copyfileobj", lambda src, dst, size: dst.write(b"bad"))
        with pytest.raises(RuntimeError, match="checksum"):
            backup.transfer(source, remote, True)
    assert list(remote.iterdir()) == [old]
    backup.transfer(source, remote, True)
    with pytest.raises(RuntimeError, match="collision"):
        backup.transfer(source, remote, True)
    assert (remote/source.name).read_bytes() == source.read_bytes()
    assert old.exists()


def test_lock_bad_mode_and_unmounted_path(tmp_path):
    local = tmp_path/"local"
    local.mkdir(mode=0o700)
    remote = tmp_path/"remote"
    remote.mkdir(mode=0o700)
    bin_dir = tmp_path/"bin"
    bin_dir.mkdir()
    for name in ("pg_dump", "pg_restore"):
        tool = bin_dir/name
        tool.write_text('#!/bin/sh\n' + ('printf synthetic > "$4"\n' if name == 'pg_dump' else 'exit 0\n'))
        tool.chmod(0o700)

    def invoke(mode):
        env = dict(PATH=str(bin_dir)+":"+os.environ["PATH"], MEDARCHIVE_BACKUP_DATABASE_URL=URL,
                   MEDARCHIVE_BACKUP_MODE=mode, MEDARCHIVE_BACKUP_DIR=str(local),
                   MEDARCHIVE_BACKUP_EXTERNAL_DIR=str(remote))
        return subprocess.run(["scripts/backup.sh"], env=env, capture_output=True, text=True)

    assert invoke("off").returncode
    with (local/".backup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert invoke("plaintext").returncode
        assert not list(local.glob("*.dump"))
    failed = invoke("plaintext")
    assert failed.returncode and "not mounted" in failed.stderr
    dump, = local.glob("*.dump")
    assert dump.read_bytes() == b"synthetic"
    assert not list(remote.iterdir()) and not list(local.glob(".partial-*"))


@pytest.mark.parametrize("encrypted", [True, False])
def test_expiration_never_empties_repository(tmp_path, encrypted):
    last = archive(tmp_path, NOW-timedelta(days=500), encrypted)
    stale = archive(tmp_path, NOW-timedelta(days=600), encrypted)
    backup.rotate(tmp_path, NOW, encrypted)
    backup.rotate(tmp_path, NOW+timedelta(days=500), encrypted)
    assert last.read_bytes() == b"finished"
    assert not stale.exists()


def test_final_name_checked_after_publish(tmp_path, monkeypatch):
    remote = tmp_path/"remote"
    remote.mkdir()
    source = archive(tmp_path, NOW)
    old = archive(remote, NOW-timedelta(days=500))
    publish = backup.publish

    def corrupt(temp, final):
        publish(temp, final)
        final.write_bytes(b"damaged")

    monkeypatch.setattr(backup, "publish", corrupt)
    with pytest.raises(RuntimeError, match="published checksum"):
        backup.transfer(source, remote, True)
    assert list(remote.iterdir()) == [old]
    assert source.read_bytes() == old.read_bytes() == b"finished"


@pytest.mark.parametrize("reason", ["missing_pin", "late_unmount"])
def test_failed_final_checks_keep_local_history(tmp_path, monkeypatch, reason):
    remote = tmp_path / "remote"
    remote.mkdir()
    last = archive(tmp_path, NOW-timedelta(days=500))
    older = archive(tmp_path, NOW-timedelta(days=600))
    previous = archive(remote, NOW-timedelta(days=500))

    @contextmanager
    def destination(path, local):
        yield remote
        if reason == "late_unmount":
            raise RuntimeError("mount changed")

    monkeypatch.setattr(backup, "create", archive)
    monkeypatch.setattr(backup, "external", destination)
    monkeypatch.setattr(backup.os.path, "ismount", lambda path: True)
    if reason == "missing_pin":
        monkeypatch.setenv("MEDARCHIVE_BACKUP_RESTORED", "medarchive-20200101T000000Z.dump.age")
    with pytest.raises(RuntimeError, match="not found|mount changed"):
        backup.backup(tmp_path, remote, NOW, True)
    assert all(p.read_bytes() == b"finished" for p in (last, older, previous))
