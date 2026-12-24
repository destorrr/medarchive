#!/usr/bin/env python3
"""I11-F-01-FIX-01 · F-EVD-01: контролируемый сценарий HTTP 409 (deadlock 40P01).

Стенд moodle: проба сканирования карты (/packing/scan-card, uat-branch) вступает
в контролируемый deadlock с postgres-сессией-блокировщиком (как tests/i11_fix.py).
Скрипт фиксирует статус, заголовки, сообщение, PNG и безопасный повтор.

Запуск: .venv/bin/python docs/uat/i11-f/scripts/evd01_http409.py
"""
import asyncio, hashlib, json, os, secrets, sys, time, uuid
from pathlib import Path
import asyncpg, httpx

ROOT = Path('/home/manager/projects/medarchive-i11')
OUT = ROOT / 'docs/uat/i11-f/evidence/fevd01'
BASE = os.getenv('I11F_BASE', 'http://192.168.2.92:8085')
BOX = '67c1b126-4499-46fb-afbf-304e8e21f469'   # BX-3, филиал UAT A
users = dict(l.split() for l in (ROOT / 'i11/etc/site-users.txt').read_text().splitlines() if l.strip())
PGPASS = (ROOT / 'i11/etc/pgpass-i11').read_text().strip().split(':')  # host:port:*:user:password
PG_PW = PGPASS[4]

async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    obs = await asyncpg.connect(host='127.0.0.1', port=5432, user='postgres', password=PG_PW, database='medarchive')
    loc_id = await obs.fetchval('SELECT current_location_id FROM boxes WHERE id=$1', uuid.UUID(BOX))
    client = httpx.AsyncClient(base_url=BASE, headers={'Origin': BASE}, timeout=60, follow_redirects=False)
    r = await client.post('/login', data={'username': 'uat-branch', 'password': users['uat-branch']})
    assert r.status_code == 303, r.status_code
    async def snap():
        return {t: await obs.fetchval(f'SELECT count(*) FROM {t}') for t in
                ('cards', 'box_card_memberships', 'command_ledger', 'domain_events')}
    before = await snap()
    card_number = 'F409-' + uuid.uuid4().hex[:8]
    form = dict(box_id=BOX, command_id=str(uuid.uuid4()), qr_payload=json.dumps(dict(
        version=1, card_number=card_number, full_name='Синтетика 409 Тест',
        birth_date='1990-01-01', phone='+79990000009'), ensure_ascii=False))
    blocker = await asyncpg.connect(host='127.0.0.1', port=5432, user='postgres', password=PG_PW, database='medarchive')
    conflict = None
    try:
        async with blocker.transaction(isolation='read_committed'):
            await blocker.execute("SET LOCAL deadlock_timeout='8s'")
            await blocker.execute('SELECT FROM locations WHERE id=$1 FOR UPDATE', loc_id)
            post = asyncio.create_task(client.post('/packing/scan-card', data=form, headers={'Accept': 'text/html'}))
            wait = None
            for _ in range(2000):
                wait = await obs.fetchrow("""
                    SELECT query, wait_event FROM pg_stat_activity
                    WHERE usename='medarchive_runtime' AND $1=ANY(pg_blocking_pids(pid))
                """, blocker.get_server_pid())
                if wait: break
                assert not post.done(), 'POST completed without contention'
                await asyncio.sleep(.01)
            assert wait, 'no waiting backend'
            await blocker.execute('SELECT FROM boxes WHERE id=$1 FOR UPDATE', uuid.UUID(BOX))
            resp = await post
            conflict = dict(status=resp.status_code,
                            headers={k.lower(): v for k, v in resp.headers.items()},
                            body=resp.text,
                            wait_event=wait['wait_event'])
    except Exception as exc:
        # blocker session may raise 40P01; the request result is captured separately
        conflict = conflict or {'exception': repr(exc)}
    after_conflict = await snap()
    result = dict(scenario='controlled deadlock 40P01 on /packing/scan-card (stand moodle)',
                  box=BOX, card_number=card_number, command_id=form['command_id'],
                  before=before, after_conflict=after_conflict,
                  status=conflict.get('status'),
                  header_x_medarchive_conflict=conflict.get('headers', {}).get('x-medarchive-conflict'),
                  header_cache_control=conflict.get('headers', {}).get('cache-control'),
                  header_vary=conflict.get('headers', {}).get('vary'),
                  message_ok='Конфликт одновременных изменений. Повторите операцию.' in conflict.get('body', ''),
                  link_ok=f'/packing?box_id={BOX}' in conflict.get('body', ''),
                  leak_check=all(t not in conflict.get('body', '').lower() for t in
                                 ('40p01', 'asyncpg', 'deadlock', 'sqlalchemy', 'select ', form['command_id'])),
                  wait_event=conflict.get('wait_event'))
    assert result['status'] == 409, result
    assert result['header_x_medarchive_conflict'] == 'retry'
    assert 'no-store' in (result['header_cache_control'] or '')
    assert result['message_ok'] and result['link_ok'] and result['leak_check']
    assert before == after_conflict, (before, after_conflict)
    # PNG: оригинальный рендер страницы 409 в Chromium
    html = conflict['body']
    (OUT / 'fevd01-409-response.html').write_text(html)
    from playwright.sync_api import sync_playwright
    pw = await asyncio.to_thread(run_png, html)
    result['png'] = pw
    # безопасный повтор той же операции (тот же command_id)
    r2 = await client.post('/packing/scan-card', data=form, headers={'Accept': 'text/html'})
    after_retry = await snap()
    r3 = await client.post('/packing/scan-card', data=form, headers={'Accept': 'text/html'})   # повторная доставка
    after_replay = await snap()
    result.update(retry_status=r2.status_code, replay_status=r3.status_code,
                  delta_retry={k: after_retry[k] - after_conflict[k] for k in before},
                  delta_replay={k: after_replay[k] - after_retry[k] for k in before})
    assert r2.status_code == 303 and r3.status_code == 303
    assert result['delta_retry'] == {'cards': 1, 'box_card_memberships': 1,
                                     'command_ledger': 1, 'domain_events': 2}, result['delta_retry']
    assert all(v == 0 for v in result['delta_replay'].values()), result['delta_replay']
    (OUT / 'fevd01-409.json').write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps({k: v for k, v in result.items() if k != 'body'}, ensure_ascii=False)[:1500])
    await client.aclose(); await blocker.close(); await obs.close()

def run_png(html):
    from playwright.sync_api import sync_playwright
    CH = '/home/manager/.cache/ms-playwright/chromium-1234/chrome-linux64/chrome'
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=CH, args=['--no-sandbox'])
        ctx = b.new_context(viewport={'width': 1366, 'height': 768})
        page = ctx.new_page()
        page.goto(BASE + '/login'); page.wait_for_load_state('networkidle')
        page.set_content(html); page.wait_for_load_state('networkidle')
        path = OUT / 'fevd01-409-page.png'
        page.screenshot(path=str(path), full_page=True)
        b.close()
        data = path.read_bytes()
        return {'file': f'fevd01/{path.name}', 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}

asyncio.run(main())
