#!/usr/bin/env python3
"""EF-05: создание синтетических контрольных данных через HTTP приложения."""
import json, re, sys, uuid
from pathlib import Path
import httpx

BASE = 'http://192.168.2.92:8085'
HOST = {'Host': '192.168.2.92:8085'}
users = dict(line.split() for line in Path('i11/etc/site-users.txt').read_text().splitlines() if line.strip())
user, password = 'uat-branch', users['uat-branch']
tag = sys.argv[1] if len(sys.argv) > 1 else 'EF05'

with httpx.Client(base_url=BASE, headers={**HOST, 'Origin': BASE}, timeout=30, follow_redirects=False) as c:
    r = c.get('/login'); assert r.status_code == 200, r.status_code
    r = c.post('/login', data={'username': user, 'password': password})
    assert r.status_code == 303, (r.status_code, r.text[:200])
    r = c.get('/packing'); assert r.status_code == 200, r.status_code
    # создать первичную коробку
    r = c.post('/packing/new-box', data={'packing_mode': 'initial', 'service_year': '2026',
                                         'command_id': str(uuid.uuid4())})
    assert r.status_code == 303, (r.status_code, r.text[:300])
    box_url = r.headers.get('location', '')
    box_id = re.search(r'box_id=([0-9a-f-]+)', box_url).group(1)
    print('box_id', box_id)
    numbers = []
    for i in (1, 2):
        num = f'{tag}-{uuid.uuid4().hex[:8]}'
        payload = json.dumps({'version': 1, 'card_number': num,
                              'full_name': f'Синтетика {tag} Тест{i}',
                              'birth_date': '1990-01-01', 'phone': '+7999000000%d' % i},
                             ensure_ascii=False)
        r = c.post('/packing/scan-card', data={'box_id': box_id, 'qr_payload': payload,
                                               'command_id': str(uuid.uuid4())})
        assert r.status_code == 303, (r.status_code, r.text[:300])
        numbers.append(num); print('card', num)
    # поиск созданной карты
    r = c.post('/search/results', data={'query': numbers[0]})
    assert r.status_code == 200 and numbers[0] in r.text, r.status_code
    print('search_ok', numbers[0] in r.text)
    print(json.dumps({'box_id': box_id, 'cards': numbers}))
