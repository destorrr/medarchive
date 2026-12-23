#!/usr/bin/env python3
"""EF-05: запуск приложения на восстановленной БД (отдельный порт) и smoke через HTTP."""
import json, os, subprocess, sys, time
from pathlib import Path
import httpx

ROOT = Path('/home/manager/projects/medarchive-i11')
db = sys.argv[1] if len(sys.argv) > 1 else 'medarchive_restore_ef05'
port = int(sys.argv[2]) if len(sys.argv) > 2 else 8102
search_card = sys.argv[3] if len(sys.argv) > 3 else None

roles = json.loads(Path('i11/dr/roles.json').read_text())
secret = Path('i11/etc/secret.key').read_text().strip()
env = {k: v for k, v in os.environ.items() if not k.startswith(('MEDARCHIVE_', 'PG'))}
env.update({
    'MEDARCHIVE_ENVIRONMENT': 'production',
    'MEDARCHIVE_SECRET_KEY': secret,
    'MEDARCHIVE_DATABASE_URL': f"postgresql+asyncpg://medarchive_runtime:{roles['medarchive_runtime']}@127.0.0.1:55432/{db}",
    'MEDARCHIVE_TRANSPORT': 'http',
    'MEDARCHIVE_COOKIE_SECURE': 'false',
    'MEDARCHIVE_POSTGRES_ENABLED': 'true',
    'MEDARCHIVE_AUTH_BACKEND': 'postgresql',
})
proc = subprocess.Popen([str(ROOT / '.venv/bin/uvicorn'), 'medarchive.main:create_app', '--factory',
                         '--host', '127.0.0.1', '--port', str(port), '--no-access-log'],
                        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
base = f'http://127.0.0.1:{port}'
t0 = time.monotonic()
try:
    for _ in range(120):
        try:
            with httpx.Client(base_url=base, timeout=2) as c:
                if c.get('/login').status_code == 200:
                    break
        except Exception:
            time.sleep(0.25)
    print(f'app_ready_after_s={time.monotonic()-t0:.2f}')

    def login(user, password, expect):
        c = httpx.Client(base_url=base, headers={'Origin': base}, timeout=10, follow_redirects=False)
        r = c.post('/login', data={'username': user, 'password': password})
        print(f'login[{user}] code={r.status_code} location={r.headers.get("location")} cookies={list(c.cookies)}')
        assert r.status_code in (302, 303), (r.status_code, r.text[:200])
        assert (r.headers.get('location') or '').startswith(expect), r.headers.get('location')
        return c

    admin_pw = Path('i11/etc/admin.pass').read_text().strip()
    ca = login('admin', admin_pw, '/admin')
    r = ca.get('/admin'); print('admin page', r.status_code, len(r.text)); assert r.status_code == 200
    users = dict(line.split() for line in Path('i11/etc/site-users.txt').read_text().splitlines() if line.strip())
    cb = login('uat-branch', users['uat-branch'], '/dashboard')
    r = cb.get('/packing'); print('packing page', r.status_code, len(r.text)); assert r.status_code == 200
    if search_card:
        r = cb.post('/search/results', data={'query': search_card})
        print('search page', r.status_code, len(r.text)); assert r.status_code == 200
        assert search_card in r.text, 'restored card not found in search'
        print('restored card present in search:', search_card)
    print('smoke OK total_s=%.2f' % (time.monotonic() - t0))
finally:
    proc.terminate()
    try: proc.wait(timeout=10)
    except Exception: proc.kill()
