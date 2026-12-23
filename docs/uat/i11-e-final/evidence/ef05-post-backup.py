#!/usr/bin/env python3
"""EF-05: операция после снимка (потерянные данные) — одна карта EF05B в уже существующей коробке."""
import json, sys, uuid
from pathlib import Path
import httpx

BASE = 'http://192.168.2.92:8085'
box_id = sys.argv[1]
tag = sys.argv[2] if len(sys.argv) > 2 else 'EF05B'
users = dict(line.split() for line in Path('i11/etc/site-users.txt').read_text().splitlines() if line.strip())
with httpx.Client(base_url=BASE, headers={'Origin': BASE}, timeout=30, follow_redirects=False) as c:
    r = c.post('/login', data={'username': 'uat-branch', 'password': users['uat-branch']})
    assert r.status_code == 303, r.status_code
    num = f'{tag}-{uuid.uuid4().hex[:8]}'
    payload = json.dumps({'version': 1, 'card_number': num, 'full_name': f'Синтетика {tag} Тест',
                          'birth_date': '1990-01-02', 'phone': '+79990000003'}, ensure_ascii=False)
    r = c.post('/packing/scan-card', data={'box_id': box_id, 'qr_payload': payload, 'command_id': str(uuid.uuid4())})
    assert r.status_code == 303, (r.status_code, r.text[:300])
    print(json.dumps({'card': num, 'box_id': box_id}))
