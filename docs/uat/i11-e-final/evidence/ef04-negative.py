#!/usr/bin/env python3
"""EF-04: безопасные отказы backup.py в изолированном контуре (без рабочей БД/дисков)."""
import importlib.util, os, pathlib, shutil, subprocess, sys, tempfile, resource, signal
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path('/home/manager/projects/medarchive-i11')
spec = importlib.util.spec_from_file_location('medarchive_backup', ROOT / 'scripts' / 'backup.py')
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)

def newdir(tag):
    d = Path(tempfile.mkdtemp(prefix='ef04-' + tag + '-')); os.chmod(d, 0o700); return d

def private_file(p, data=b'DATA'):
    p.write_bytes(data); os.chmod(p, 0o600); return p

# A. обрыв копирования (ошибка записи посреди файла)
d = newdir('interrupt'); src = private_file(d / 'src.dump', b'A' * 100000)
dst = newdir('interrupt-dst')
orig = mod.shutil.copyfileobj
def broken(srcf, dstf, *a, **k):
    dstf.write(srcf.read(1024))
    raise OSError('simulated write error')
mod.shutil.copyfileobj = broken
try:
    mod.transfer(src, dst, encrypted=False)
    print('A FAIL: no error'); sys.exit(1)
except OSError as e:
    leftovers = list(dst.iterdir())
    assert not leftovers, leftovers
    print('A interrupted copy: OSError ->', e, '| partial cleaned, published=0')
finally:
    mod.shutil.copyfileobj = orig

# B. несовпадение контрольной суммы при переносе
d = newdir('csum'); src = private_file(d / 'src.dump', b'B' * 50000); dst = newdir('csum-dst')
real_digest = mod.digest
calls = {'n': 0}
def bad_digest(p):
    calls['n'] += 1
    if calls['n'] == 2:   # второе сравнение — уже опубликованный файл
        return b'\x00' * 32
    return real_digest(p)
mod.digest = bad_digest
try:
    mod.transfer(src, dst, encrypted=False)
    print('B FAIL'); sys.exit(1)
except RuntimeError as e:
    assert 'checksum mismatch' in str(e), e
    # перенесённый файл убран обратно в .partial и удалён контекстом
    leftovers = list(dst.iterdir())
    assert not leftovers, leftovers
    print('B checksum mismatch: RuntimeError ->', e, '| published=0, partial cleaned')
finally:
    mod.digest = real_digest

# C. повторный запуск в ту же секунду -> timestamp collision
d = newdir('collision'); now = datetime(2026, 12, 23, 13, 0, 0, tzinfo=UTC)
os.environ['MEDARCHIVE_BACKUP_MODE'] = 'plaintext'
os.environ['MEDARCHIVE_BACKUP_DATABASE_URL'] = 'x'   # create() проверит url до pg_dump? обходим: создаём файл напрямую
# вместо pg_dump - проверяем publish() на существующее имя
name = 'medarchive-' + now.strftime('%Y%m%dT%H%M%SZ') + '.dump'
existing = private_file(d / name)
tmp = private_file(d / '.partial-x')
try:
    mod.publish(tmp, d / name)
    print('C FAIL'); sys.exit(1)
except RuntimeError as e:
    assert 'collision' in str(e), e
    assert existing.exists() and tmp.exists(), 'existing kept'
    print('C repeated publish: RuntimeError ->', e, '| existing archive kept')

# D. нехватка места в изолированном контуре (имитация через RLIMIT_FSIZE)
d = newdir('enospc'); src = private_file(d / 'src.dump', b'D' * 50000); dst = newdir('enospc-dst')
code = f'''
import importlib.util, os, signal, resource, sys
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE, (4096, 4096))
spec = importlib.util.spec_from_file_location("mb", {str(ROOT / 'scripts' / 'backup.py')!r})
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
try:
    mod.transfer(__import__('pathlib').Path({str(src)!r}), __import__('pathlib').Path({str(dst)!r}), encrypted=False)
    print('NO FAIL'); sys.exit(1)
except OSError as e:
    print('D rlimit write failure:', type(e).__name__, e.errno, e.strerror)
'''
r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
print(r.stdout.strip() or r.stderr.strip())
assert r.returncode == 0, r.stderr[-300:]
leftovers = list(dst.iterdir())
assert not leftovers, leftovers
print('D low-space emulation (RLIMIT_FSIZE 4 KiB): failure handled, published=0, partial cleaned')
