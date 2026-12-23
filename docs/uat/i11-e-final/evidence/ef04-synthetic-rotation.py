#!/usr/bin/env python3
"""EF-04: ротация на синтетическом наборе (изолированный каталог, без БД)."""
import importlib.util, os, shutil, tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path('/home/manager/projects/medarchive-i11')
spec = importlib.util.spec_from_file_location('medarchive_backup', ROOT / 'scripts' / 'backup.py')
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)

def make(folder, stamp):
    p = folder / ('medarchive-' + stamp.strftime('%Y%m%dT%H%M%SZ') + '.dump')
    p.write_bytes(b'x'); os.chmod(p, 0o600); return p.name

def parse(name):
    return datetime.strptime(name[len('medarchive-'):len('medarchive-')+16], '%Y%m%dT%H%M%SZ').replace(tzinfo=UTC)

def hour_bucket(t): return t.strftime('%Y%m%d%H')
def day_bucket(t): return t.strftime('%Y%m%d')
def week_bucket(t): return (t - timedelta(days=t.weekday())).strftime('%Y%m%d')
def month_bucket(t): return t.strftime('%Y%m')
LEVELS = [('hour', hour_bucket, 48), ('day', day_bucket, 30), ('week', week_bucket, 12), ('month', month_bucket, 12)]

now = datetime(2026, 12, 23, 20, 0, 0, tzinfo=UTC)
folder = Path(tempfile.mkdtemp(prefix='ef04-rot-')); os.chmod(folder, 0o700)
names = []
for h in range(72):                       # hourly, 3 days; two gaps
    if h in (5, 20): continue
    names.append(make(folder, now - timedelta(hours=h)))
for d in range(4, 100):                   # daily, 100 days back
    names.append(make(folder, (now - timedelta(days=d)).replace(hour=12)))
for w in range(13, 20):                   # weekly Monday 03:00
    t = now - timedelta(weeks=w); t = t - timedelta(days=t.weekday())
    names.append(make(folder, t.replace(hour=3)))
for m in range(13, 18):                   # monthly 1st 04:00
    y, mo = now.year, now.month - m
    while mo <= 0: mo += 12; y -= 1
    names.append(make(folder, datetime(y, mo, 1, 4, 0, 0, tzinfo=UTC)))
pin = make(folder, now - timedelta(days=400))
prev = make(folder, now - timedelta(days=200))
newest = max(names, key=parse)
stamps = {n: parse(n) for n in names + [pin, prev]}
total_before = len(list(folder.iterdir()))

# независимый пересчёт по согласованной политике
expected = set()
for lvl_name, keyfn, limit in LEVELS:
    buckets = {}
    for n, t in stamps.items():
        if t <= now:
            buckets.setdefault(keyfn(t), []).append((t, n))
    # текущие интервалы уровня: ключ интервала, в который попадает now - (limit-1) .. now
    if lvl_name == 'hour':
        cur = {hour_bucket(now - timedelta(hours=i)) for i in range(limit)}
    elif lvl_name == 'day':
        cur = {day_bucket(now - timedelta(days=i)) for i in range(limit)}
    elif lvl_name == 'week':
        cur = {week_bucket(now - timedelta(weeks=i)) for i in range(limit)}
    else:
        cur = set()
        for i in range(limit):
            y, mo = now.year, now.month - i
            while mo <= 0: mo += 12; y -= 1
            cur.add('%04d%02d' % (y, mo))
    for b in cur & set(buckets):
        expected.add(max(buckets[b])[1])
expected |= {newest, prev, pin}

mod.rotate(folder, now, encrypted=False, protected={newest, prev, pin})
kept = {p.name for p in folder.iterdir()}
print('total_before', total_before, 'kept', len(kept), 'removed', total_before - len(kept))
print('kept by level (hour buckets/48h, days/30d, weeks/12w, months/12m):',
      len({hour_bucket(stamps[n]) for n in kept if stamps[n] > now - timedelta(hours=48)}),
      len({day_bucket(stamps[n]) for n in kept if stamps[n] > now - timedelta(days=30)}),
      len({week_bucket(stamps[n]) for n in kept if stamps[n] > now - timedelta(weeks=12)}),
      len({month_bucket(stamps[n]) for n in kept if stamps[n] > now - timedelta(days=366)}))
assert kept == expected, ('mismatch', sorted(kept - expected)[:5], sorted(expected - kept)[:5])
assert pin in kept and prev in kept and newest in kept
# ключевые свойства
assert len([n for n in kept if stamps[n] > now - timedelta(hours=48)]) == 46, 'hourly 48h (2 gaps)'
assert len({day_bucket(stamps[n]) for n in kept if now - timedelta(days=30) < stamps[n]}) == 30, 'daily 30d'
# недельные и месячные интервалы сохраняются только там, где были файлы (компенсации пропусков нет)
assert len({week_bucket(stamps[n]) for n in kept if stamps[n] > now - timedelta(weeks=12)}) == 12, 'weekly 12w'
assert len({month_bucket(stamps[n]) for n in kept if stamps[n] > now - timedelta(days=366)}) == 6, 'monthly window (файлы есть в 6 месяцах)'
# файлы вне 12-месячного окна, кроме защищённых, удалены
assert not [n for n in kept if stamps[n] < now - timedelta(days=366) and n not in (pin, prev)], 'old kept'
print('rotation invariants: OK')
shutil.rmtree(folder)
