#!/usr/bin/env python3
"""I11-F-01: актуальные скриншоты основных экранов 4 ролей с тестового стенда moodle.

Запуск из корня проекта:  .venv/bin/python docs/uat/i11-f/scripts/capture_stand.py
Учётные данные читаются из i11/etc (не коммитятся). Только синтетические данные стенда.
"""
import hashlib, json, math, os, sys
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path('/home/manager/projects/medarchive-i11')
BASE = os.getenv('I11F_BASE', 'http://192.168.2.92:8085')
OUT = Path(__file__).resolve().parent.parent / 'evidence' / 'screens'
VIEWPORT = {'width': 1440, 'height': 900}
CHROME = os.getenv('I11F_CHROME', '/home/manager/.cache/ms-playwright/chromium-1234/chrome-linux64/chrome')

users = dict(l.split() for l in (ROOT / 'i11/etc/site-users.txt').read_text().splitlines() if l.strip())
CREDS = {
    'admin': ('admin', (ROOT / 'i11/etc/admin.pass').read_text().strip()),
    'branch': ('uat-branch', users['uat-branch']),
    'co': ('uat-co', users['uat-co']),
    'archive': ('uat-archive', users['uat-archive']),
}
BOX = os.getenv('I11F_BOX', '67c1b126-4499-46fb-afbf-304e8e21f469')  # BX-3, 4 карты

# (роль, имя файла, маршрут, состояние, ожидаемый статус)
SCREENS = [
    ('all', 'login-form', '/login', 'форма входа', 200),
    ('admin', 'admin-home', '/admin', 'панель управления', 200),
    ('admin', 'admin-users', '/admin/users', 'таблица пользователей', 200),
    ('admin', 'admin-branches', '/admin/branches', 'подразделения', 200),
    ('admin', 'admin-couriers', '/admin/couriers', 'курьеры', 200),
    ('admin', 'admin-sections', '/admin/sections', 'структура архива', 200),
    ('admin', 'admin-audit', '/admin/audit', 'журнал аудита', 200),
    ('admin', 'admin-incidents-empty', '/admin/incidents', 'пустое состояние', 200),
    ('admin', 'analytics', '/analytics', 'аналитика движения', 200),
    ('admin', 'search-global', '/search', 'глобальный поиск объектов', 200),
    ('branch', 'branch-packing', '/packing', 'коробки филиала', 200),
    ('branch', 'branch-packing-box', '/packing?box_id=' + BOX, 'коробка с картами', 200),
    ('branch', 'branch-receive-empty', '/branch/receive', 'приёмка: пустое состояние', 200),
    ('branch', 'branch-transfer', '/transfer', 'отправления филиала', 200),
    ('branch', 'branch-requests', '/requests/grouped', 'заявки в архив', 200),
    ('branch', 'branch-search', '/search', 'поиск карт', 200),
    ('branch', 'branch-history-denied', '/history', 'отказ доступа роли (403)', 403),
    ('co', 'co-dashboard', '/dashboard', 'главная', 200),
    ('co', 'co-requests', '/requests/grouped?work=1', 'список заявок', 200),
    ('co', 'co-receive', '/central/receive', 'получение карт', 200),
    ('co', 'co-packing', '/central/packing', 'отправка коробок в архив', 200),
    ('co', 'co-transfer', '/central/transfer', 'отправка из ЦО', 200),
    ('co', 'co-custody', '/central/custody', 'реестр карт ЦО', 200),
    ('co', 'co-shipments', '/shipments', 'отправления', 200),
    ('archive', 'archive-dashboard', '/dashboard', 'сегодня в архиве', 200),
    ('archive', 'archive-receive', '/receive', 'приёмка отправлений', 200),
    ('archive', 'archive-requests-grouped', '/requests/archive/grouped', 'заявки (группы)', 200),
    ('archive', 'archive-storage', '/storage', 'хранение', 200),
    ('archive', 'archive-storage-occupancy', '/storage/occupancy', 'загрузка архива', 200),
    ('archive', 'archive-shipments', '/shipments', 'исходящие отправления', 200),
]
ADAPT = [  # (роль, путь, состояния) — проверка адаптивности основных экранов
    ('admin', '/admin'), ('branch', '/packing'), ('co', '/dashboard'), ('archive', '/dashboard'),
]
ADAPT_SIZES = [(1920, 1080), (1536, 864), (1366, 768), (1280, 720), (1024, 600)]

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    entries, adapt, access = [], [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, args=['--no-sandbox'])
        contexts = {}
        try:
            for role, (user, pw) in CREDS.items():
                ctx = browser.new_context(viewport=VIEWPORT)
                page = ctx.new_page()
                if role == 'admin':
                    # форма входа снимается до логина
                    page.goto(BASE + '/login'); page.wait_for_load_state('networkidle')
                    r = page.goto(BASE + '/login')
                    page.wait_for_load_state('networkidle')
                    name = 'all-login-form.png'
                    page.screenshot(path=str(OUT / name), full_page=True)
                    entries.append(record(page, r, 'all', name, '/login', 'форма входа', 200, VIEWPORT))
                    # состояние ошибки входа
                    page.fill('input[name=username]', 'admin')
                    page.fill('input[name=password]', 'wrong-synthetic-password')
                    page.click('button[type=submit]')
                    page.wait_for_load_state('networkidle')
                    name = 'all-login-error.png'
                    page.screenshot(path=str(OUT / name), full_page=True)
                    entries.append(record(page, None, 'all', name, '/login', 'ошибка входа', 200, VIEWPORT))
                page.goto(BASE + '/login')
                page.fill('input[name=username]', user); page.fill('input[name=password]', pw)
                page.click('button[type=submit]'); page.wait_for_load_state('networkidle')
                contexts[role] = (ctx, page)
                access.append({'role': role, 'after_login': page.url.replace(BASE, '')})
            for role, name, path, state, expect in SCREENS:
                if role == 'all': continue
                ctx, page = contexts[role]
                r = page.goto(BASE + path); page.wait_for_load_state('networkidle')
                status = r.status if r else 0
                assert status == expect, (role, path, status, expect)
                file = f'{role}-{name.split("-", 1)[-1] if name.startswith(role) else name}.png'
                page.screenshot(path=str(OUT / file), full_page=True)
                entries.append(record(page, r, role, file, path, state, expect, VIEWPORT))
            # адаптивность основных экранов
            for role, path in ADAPT:
                ctx, page = contexts[role]
                for w, h in ADAPT_SIZES:
                    page.set_viewport_size({'width': w, 'height': h})
                    page.goto(BASE + path); page.wait_for_load_state('networkidle')
                    m = page.evaluate('() => ({vw: innerWidth, sw: document.documentElement.scrollWidth, sh: document.documentElement.scrollHeight})')
                    adapt.append({'role': role, 'path': path, 'viewport': f'{w}x{h}', **m,
                                  'overflow': m['sw'] > m['vw']})
                page.set_viewport_size(VIEWPORT)
            # отказы по полномочиям: чужая роль
            for role, path, expect in [('branch', '/admin', 403), ('co', '/admin', 403), ('archive', '/admin', 403)]:
                ctx, page = contexts[role]
                r = page.goto(BASE + path); page.wait_for_load_state('networkidle')
                access.append({'role': role, 'path': path, 'status': r.status if r else 0, 'expected': expect})
        finally:
            browser.close()
    (OUT.parent / 'screens-index.json').write_text(json.dumps({
        'base': BASE, 'viewport': VIEWPORT, 'screens': entries, 'adaptivity': adapt, 'access': access
    }, ensure_ascii=False, indent=1))
    print('screens', len(entries), 'adaptivity', len(adapt))
    print('overflow:', [a for a in adapt if a['overflow']])
    print('access:', access)

def record(page, resp, role, name, path, state, expect, viewport):
    f = OUT / name
    data = f.read_bytes()
    h1 = page.inner_text('h1').replace('\n', ' ').strip() if page.query_selector('h1') else ''
    m = page.evaluate('() => ({vw: innerWidth, sw: document.documentElement.scrollWidth})')
    return {'role': role, 'route': path, 'state': state, 'file': f'screens/{name}', 'bytes': len(data),
            'sha256': hashlib.sha256(data).hexdigest(), 'png': png_size(data), 'viewport': f"{viewport['width']}x{viewport['height']}",
            'http': resp.status if resp else 200, 'expected': expect, 'h1': h1,
            'scrollWidth_le_viewport': m['sw'] <= m['vw'], 'doc_scrollWidth': m['sw'], 'viewport_width': m['vw']}

def png_size(data):
    import struct
    w, h = struct.unpack('>II', data[16:24])
    return {'width': w, 'height': h}

if __name__ == '__main__':
    main()
