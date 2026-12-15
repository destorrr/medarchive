"""Authenticated UI and HTTP probes. Run on a fresh stand once."""

import concurrent.futures
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import httpx
from playwright.sync_api import sync_playwright

from capture import Browser

out = Path(sys.argv[1]).resolve()
creds = json.loads((out.parent / "session.json").read_text())
assert re.fullmatch("[a-f0-9]{64}", creds["container"])
url = "http://127.0.0.1:8088" if os.getenv("P07_ZOOM") == "100" else "http://127.0.0.1:8086"


def sql(q):
    assert q.lower().startswith("select ")
    return subprocess.check_output(
        [
            "docker",
            "exec",
            "-i",
            creds["container"],
            "psql",
            "-XAtq",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "postgres",
            "-d",
            "medarchive_uat",
        ],
        input="BEGIN READ ONLY; " + q + "; COMMIT;",
        text=True,
    ).strip()


def rows(q):
    return [r.split("|") for r in sql(q).splitlines()]


def keyed(q):
    return dict(rows(q))


def one(q):
    v = sql(q)
    assert v and "\n" not in v, q
    return v


def uid():
    return str(uuid.uuid4())


def use(role, path=None):
    global p
    p = b.use(role)
    if path:
        go(path)


def login(role):
    global p
    p = b.login(role)


def go(path):
    assert path.startswith("/") and not path.startswith("//")
    return p.goto(url + path).status


def snap(key, title, full=True, repeat=None):
    print(key, title, flush=True)
    b.snap(key, title, full, repeat)


def check(label, q):
    data = sql(q)
    b.log("sql", label=label, query=q, data=data)
    print(label, data[:180])
    return data


def post(path, expected=(303,), **kw):
    assert path.startswith("/") and not path.startswith("//")
    kw.setdefault("command_id", uid())
    r = p.request.post(
        url + path,
        data=urlencode(kw, doseq=True),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        max_redirects=0,
    )
    b.log(
        "http2",
        role=b.role,
        method="POST",
        path=path,
        status=r.status,
        via="APIRequestContext",
        redirect=r.headers.get("location", "").split("?")[0],
    )
    if expected:
        assert r.status in expected, (path, r.status, r.text()[:140])
    return r


def field(k):
    return p.locator('[name="' + k + '"]:visible').first


def click(sel):
    p.locator(sel).first.click()


def send(sel):
    with p.expect_navigation() as ev:
        click(sel + " button:not([type=button]):visible")
    return ev.value.status


def edit(path, **values):
    go(path)
    for k, v in values.items():
        field(k).fill(v)
    return send("form.admin-v6-form")


def rolepath(r):
    return "/admin/users/" + users[r]


def admin_permission(r, k, enabled=True, status=(303,)):
    use("admin")
    return post(rolepath(r) + "/permissions/" + k, status, enabled=str(enabled).lower())


def init():
    global users, boxes, cards, shelves, loc, cur, branches, cycle, geo
    users = {k[4:]: v for k, v in rows("select username,id from users")}
    boxes = keyed("select box_number,id from boxes")
    cards = keyed("select card_number,id from cards")
    shelves = keyed("select shelf_name,id from archive_shelves")
    loc = keyed("select kind,id from locations where branch_id is null")
    cur = [c[0] for c in rows("select id from couriers order by full_name")]
    branches = keyed("select code,id from branches")
    cycle = one("select id from box_cycles where ended_at is not null")
    for role in ["a", "b", "co", "archive", "admin"]:
        login(role)
    check("Начало", "select box_number,packing_mode,service_year from boxes order by box_number")
    check(
        "Закрытые циклы",
        "select box_id,cycle_number,ended_at is not null from box_cycles order by cycle_number",
    )


pw = sync_playwright().start()
b = Browser(pw, out, url, creds["passwords"])

try:
    init()

    # admin
    use("admin")
    cyclepath = "/admin/objects/boxes/" + boxes["BX-1"] + "/cycles/" + cycle
    assert go(cyclepath) == 200
    snap("H04", "Завершённый цикл 1 после 0068 и 0069")
    bp = "/admin/branches?selected=" + branches["UAT-B"]
    edit(bp, name="Синтетический филиал Б", code="UAT-A")
    snap("D01", "Повтор кода филиала · что осталось от двух полей", False)
    edit(bp, name="Синтетический филиал Б", code="UAT-B")
    snap("D02", "Справочник после изменения филиала", False)
    unit = "/admin/branches?unit=archive"
    edit(unit, name="Архив UAT")
    go(unit)
    snap("D03", "Системное подразделение после переименования")
    cp = "/admin/couriers?selected=" + cur[0]
    edit(cp, full_name="Курьер синтетический")
    go(cp)
    snap("D04", "Курьер после переименования")
    click("button[form=courier-status]")
    go(cp)
    snap("D05", "Неактивный курьер", False)
    click("button[form=courier-status]")
    sp = "/admin/sections?tab=shelves&selected=" + shelves["02"]
    edit(sp, shelf_name="01")
    snap("D06", "Дубль полки в одной секции", False)
    edit(sp, shelf_name="03")
    go(sp)
    click("button[form=shelf-status]")
    go(sp)
    snap("D07", "Деактивированная полка", False)
    click("button[form=shelf-status]")
    edit(rolepath("b"), full_name="Сотрудник тестового филиала Б")
    go(rolepath("b"))
    snap("D08", "Отредактированный профиль сотрудника")
    check(
        "Справочники",
        "select code,name from branches union all select full_name,is_active::text from couriers union all select shelf_name,is_active::text from archive_shelves union all select username,full_name from users union all select kind,name from locations where kind='archive'",
    )

    # rights
    import secrets

    use("admin")
    own = rolepath("admin")
    post(own + "/edit", (403, 409, 422), full_name="Тест", role="archive", is_active="true")
    post(own + "/status", (403, 409, 422), is_active="false", admin_password=creds["passwords"]["admin"])
    admin_permission("admin", "card_correct", True, (409,))
    check(
        "Единственный администратор после трёх отказов",
        "select username,role,is_active from users where role='admin'",
    )
    for role in ["other", "peer"]:
        creds["passwords"][role] = "Uat!" + secrets.token_hex(14)
        post(
            "/admin/users",
            username="uat-" + role,
            password=creds["passwords"][role],
            full_name="Второй " + role,
            role=("admin" if role == "other" else "branch"),
            branch_id=("" if role == "other" else branches["UAT-A"]),
            admin_password=creds["passwords"]["admin"],
        )
        users[role] = one("select id from users where username='uat-" + role + "'")
    post(rolepath("other") + "/status", is_active="true", admin_password=creds["passwords"]["admin"])
    rights = ["card_correct", "dashboard_view", "placement_correct", "card_writeoff_execute"]
    for role, num in [("a", 1), ("other", 1), ("co", 2), ("archive", 4)]:
        for k in rights[num:]:
            admin_permission(role, k, True, (409,))
        before = 0
        for i in range(2**num):
            mask = i ^ (i >> 1)
            if i:
                j = (before ^ mask).bit_length() - 1
                admin_permission(role, rights[j], bool(mask & 1 << j))
            before = mask
            login(role)
            enabled = [k for j, k in enumerate(rights) if mask & 1 << j]
            granted = sql(
                "select permission_code from user_permissions where user_id='" + users[role] + "'"
            ).splitlines()
            assert sorted(enabled) == sorted(granted)

            def probe(path):
                r = p.request.get(url + path, max_redirects=0)
                return r.status

            grants = {
                k: probe("/cards/" + cards[k] + "/correct")
                for k in ["HIST-1", "P07-A-2024-1", "P07-B-2024-1"]
            }
            dashboard = probe("/analytics")
            restricted = probe(cyclepath)
            assert dashboard == (200 if role == "other" or "dashboard_view" in enabled else 403)
            assert restricted == (200 if role == "other" else 403)
            correct = False
            if role == "archive":
                go("/placement")
                correct = bool(p.locator('form[action="/placement/correct-box"]').count())
                assert correct == ("placement_correct" in enabled)
            b.log(
                "permissions",
                role=role,
                enabled=enabled,
                analytics=dashboard,
                cycle=restricted,
                correction=grants,
                placement_form=correct,
            )
        for k in enabled:
            admin_permission(role, k, False)
        login(role)
    for k in rights:
        admin_permission("archive", k)
    go(rolepath("archive") + "?tab=permissions")
    click("details summary")
    snap(
        "D09",
        "Архив · все дополнительные права",
        True,
        lambda t: t.locator("details summary").first.click(),
    )
    for role in ["archive", "peer", "b"]:
        login(role)
    use("b")
    assert go(cyclepath) == 403
    snap("D10", "Филиал Б · запрет истории закрытого цикла", False)
    use("a")
    post("/search?query=Пациент")
    use("admin")
    go("/admin/users")
    p.fill("#admin-user-query", "БезСовпадения")
    snap("D11", "Поиск сотрудников · пустая выдача", False)

    # races
    def race(label, path, data, query, other=None):
        cookies = {c["name"]: c["value"] for c in p.context.cookies()}
        barrier = threading.Barrier(2)

        def task(body):
            with httpx.Client(base_url=url, cookies=cookies, timeout=12, trust_env=False) as client:
                barrier.wait(timeout=8)
                start = time.monotonic_ns()
                res = client.post(path, data=body)
                return [
                    res.status_code,
                    start,
                    time.monotonic_ns(),
                    urlsplit(res.headers.get("location", "")).path,
                ]

        before = sql(query)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            result = list(pool.map(task, [data, other or data]))
        after = sql(query)
        b.log(
            "race",
            label=label,
            role=b.role,
            path=path,
            same_key=not other,
            before=before,
            after=after,
            sql=query,
            results=result,
            overlap_ns=min(r[2] for r in result) - max(r[1] for r in result),
        )
        print(label, before, after, [r[0] for r in result])

    use("a", "/packing")
    field("service_year").fill("2011")
    requests = []

    def observe(r):
        if r.method == "POST":
            requests.append((urlsplit(r.url).path, time.monotonic_ns()))

    p.on("request", observe)
    p.locator('form[action="/packing/new-box"] button').dblclick(delay=12)
    p.wait_for_timeout(600)
    p.remove_listener("request", observe)
    b.log("double", attempts=requests, created=sql("select count(*) from boxes where service_year=2011"))
    snap("X01", "Двойной клик по созданию коробки", False)
    key = uid()
    race(
        "Одинаковая команда создания",
        "/packing/new-box",
        dict(command_id=key, service_year="2012"),
        "select count(*) from boxes where service_year=2012",
    )
    post("/packing/new-box", (200, 409, 422), command_id=key, service_year="2013")
    check("Изменённый параметр того же ключа", "select count(*) from boxes where service_year=2013")
    race(
        "Две независимые команды создания",
        "/packing/new-box",
        dict(command_id=uid(), service_year="2014"),
        "select count(*) from boxes where service_year=2014",
        dict(command_id=uid(), service_year="2014"),
    )
    race(
        "Двойное открытие пустой заявки",
        "/requests/grouped/create",
        dict(command_id=uid()),
        "select count(*) from archive_requests where status='draft'",
        dict(command_id=uid()),
    )
    rid = one("select id from archive_requests where status='draft'")
    go("/requests/grouped?selected_request=" + rid)
    snap("X02", "Один черновик после параллельных команд", False)
    post("/requests/grouped/cancel", request_id=rid)

    # placement
    hist = boxes["BX-1"]
    hc = cards["HIST-1"]
    correct = "/placement/correct-box"
    params = dict(box_id=hist, shelf_id=shelves["02"], reason_code="wrong_shelf")

    def corrstate(title):
        return check(
            title,
            "select s.shelf_name,(select count(*) from archive_request_items where reservation_active),(select count(*) from domain_events where event_type='box.placement_corrected'),(select count(*) from box_card_memberships where removed_at is null and box_id='"
            + hist
            + "') from box_placements p join archive_shelves s on s.id=p.shelf_id where p.removed_at is null and p.box_id='"
            + hist
            + "'",
        )

    def correction(t):
        t.get_by_text("Исправить фактическое размещение", exact=True).first.click()
        f = t.locator('form[action="/placement/correct-box"]').first
        f.locator("select[name=shelf_id]").select_option(index=1)
        f.locator("select[name=reason_code]").select_option(index=1)

    use("archive", "/placement")
    correction(p)
    send('form[action="/placement/correct-box"]')
    snap("R01", "Без резерва · ошибка и состояние введённых полей", False)
    corrstate("Нет резерва")
    use("co")
    post("/requests/grouped/create", card_ids=[hc])
    rid = one("select id from archive_requests where status='draft'")
    post("/requests/grouped/submit", request_id=rid)
    rp = "/requests/archive/grouped?selected_request=" + rid

    def ar(action, **fields):
        r = post("/requests/archive/grouped/" + action, request_id=rid, **fields)
        path = r.headers["location"]
        go(path)
        if "error=" in path:
            print(p.inner_text("body")[:480])
        return "error=" not in path

    use("archive", rp)
    snap("R02", "Новая заявка на карту из исторической коробки")
    admin_permission("archive", "placement_correct", False)
    login("archive")
    go("/placement")
    assert not p.locator('form[action="/placement/correct-box"]').count()
    post(correct, (200,), **params)
    corrstate("Нет права при резерве")
    admin_permission("archive", "placement_correct")
    login("archive")
    post(correct, (200,), **dict(params, reason_code="invalid"))
    post(correct, (200,), **dict(params, shelf_id=shelves["01"]))
    post("/placement/move-box", (200,), box_id=hist, shelf_id=shelves["02"])
    assert corrstate("Недопустимая причина, та же полка, обычный перенос") == "01|1|0|1"
    go("/placement")
    correction(p)
    snap("R03", "Размещение при действующем резерве · до исправления", True, correction)
    send('form[action="/placement/correct-box"]')
    snap("R04", "Исправлено · полка 03", False)
    assert corrstate("Коррекция с правом и резервом") == "03|1|1|1"
    post("/placement/card", (410,), card_id=hc, shelf_id=shelves["01"])
    post("/placement/remove-card", (410,), card_id=hc)
    assert ar("start")
    snap("R05", "Заявка после извлечения карты из исправленной коробки", False)
    item = one("select id from archive_request_items where request_id='" + rid + "'")

    # requests_flow
    def change(action, target=None, note=None):
        p.locator('select[aria-label^="Изменить результат"]').first.select_option(value=action + "-" + item)
        d = p.locator("dialog[open]")
        if target:
            d.locator("select").select_option(value=target)
        if note:
            d.locator("input[name=comment]").fill(note)

    def confirm():
        with p.expect_navigation():
            p.locator("dialog[open] button:not([type=button])").last.click()

    change("remove", hist)
    snap("R06", "Первое исключение без причины", False)
    confirm()
    snap("R07", "Отклонение пустой причины", False)
    change("remove", hist, "Тестовое исключение")
    confirm()
    snap("R08", "Позиция возвращена в коробку", True)
    change("restore", hist)
    snap("R09", "Повторное извлечение из исходной коробки", False)
    confirm()
    snap("R10", "Восстановленная позиция", False)
    check(
        "Резерв после возврата и извлечения",
        "select status,reservation_active from archive_request_items where id='" + item + "'",
    )
    assert ar("new-box")
    issue = one(
        "select id from boxes where packing_mode='mixed' and current_location_id='" + loc["archive"] + "'"
    )
    assert ar("draft", courier_id=cur[0], **{"issue_" + item: issue})
    sid = one("select id from shipments where request_id='" + rid + "'")
    snap("R11", "Черновик выдачи · действия автора заявки и курьер")
    go("/shipments/" + sid)
    snap("R12", "Детали отправления по заявке")
    changed = ar("courier", shipment_id=sid, courier_id=cur[1])
    snap("R13", "Результат прямого запроса смены курьера", False)
    check(
        "Курьер черновика",
        "select full_name,status from shipments s join couriers c on c.id=s.courier_id where s.id='"
        + sid
        + "'",
    )
    click('button[onclick*="cancel-dialog"]')
    field("reason").fill("Синтетика. Причина отмены")
    snap("R14", "Отмена всей заявки до передачи", False)
    confirm()
    snap("R15", "Результат отмены и хронология", False)
    check(
        "Отмена до передачи",
        "select r.status,s.status,i.reservation_active from archive_requests r join shipments s on s.request_id=r.id join archive_request_items i on i.request_id=r.id where r.id='"
        + rid
        + "'",
    )

    # delivery
    box = boxes["BX-2"]
    use("a")

    def draft_args(box, kind="archive"):
        return dict(box_id=box, to_location_id=loc[kind], courier_id=cur[0])

    def shipment(box):
        return one(
            "select s.id from shipments s join shipment_boxes sb on sb.shipment_id=s.id where sb.box_id='"
            + box
            + "' and s.status='draft'"
        )

    post("/transfer/draft", **draft_args(box))
    sid = shipment(box)
    use("peer", "/transfer")
    snap("T01", "Тот же филиал · черновик другого автора")
    editpath = "/transfer/draft/" + sid + "/edit"
    post(editpath, (422, 403), box_id=box, courier_id=cur[1])
    post("/transfer/draft/" + sid + "/handover", (422, 403))
    use("a", "/transfer")

    def openedit(t):
        t.locator("[data-edit-draft]").first.click()
        t.locator("form.branch-edit-draft select").first.select_option(value=cur[1])

    openedit(p)
    snap("T02", "Изменение курьера черновика филиала", True, openedit)
    send("form.branch-edit-draft")
    snap("T03", "Черновик филиала после изменения", False)
    assert sql("select courier_id from shipments where id='" + sid + "'") == cur[1]
    race(
        "Передача с единым ключом",
        "/transfer/draft/" + sid + "/handover",
        dict(command_id=uid()),
        "select status,(select count(*) from domain_events where aggregate_id='"
        + sid
        + "' and event_type='shipment.handed_over') from shipments where id='"
        + sid
        + "'",
    )
    use("archive")
    receive = "/receive?selected_shipment=" + sid
    go(receive)
    snap("T04", "Входящая коробка · до лишней коробки", False)

    def extra(num, expected):
        return post("/receive/discrepancy", expected, shipment_id=sid, kind="extra_box", box_number=num)

    extra("BX-999999", (200, 422))
    extra("BX-2", (200, 422))
    extra("BX-3", (303,))
    go(receive)
    snap("T05", "Лишняя коробка BX-3 при ожидании BX-2")
    did = one("select id from shipment_discrepancies where shipment_id='" + sid + "'")
    post(
        "/receive/box",
        (
            200,
            303,
        ),
        shipment_id=sid,
        box_id=box,
        actual_count=3,
    )
    go(receive)
    snap("T06", "Штатная принята при открытом расхождении", False)
    check(
        "Лишняя до снятия",
        "select status,kind,(select count(*) from domain_events e where e.aggregate_id=d.shipment_id and e.event_type='shipment.discrepancy_resolved') from shipments join shipment_discrepancies d on d.shipment_id=shipments.id where shipments.id='"
        + sid
        + "'",
    )
    post("/receive/discrepancy/resolve", shipment_id=sid, discrepancy_id=did)
    go(receive)
    snap("T07", "Закрытие расхождения по лишней коробке", False)
    check(
        "После снятия",
        "select s.status,d.kind,(select count(*) from domain_events e where e.aggregate_id=d.shipment_id and e.event_type='shipment.discrepancy_resolved') from shipments s join shipment_discrepancies d on d.shipment_id=s.id where s.id='"
        + sid
        + "'",
    )

    # office
    use("archive")
    ac = cards["P07-A-2024-2"]
    post("/placement/remove-card-from-box", box_id=box, card_id=ac)
    go("/placement")
    snap("A01", "Извлечённая карта · доступные действия и группировка")
    post("/placement/new-internal-box", card_ids=[ac])
    ibox = one("select box_id from box_card_memberships where removed_at is null and card_id='" + ac + "'")
    post("/placement/remove-card-from-box", box_id=ibox, card_id=ac)
    post("/placement/add-card", box_id=box, card_id=ac)
    check(
        "Повторное вложение",
        "select box_number,count(*) from box_card_memberships m join boxes b on b.id=m.box_id where box_id='"
        + box
        + "' and removed_at is null group by box_number",
    )
    go("/placement")
    snap("A02", "После перегруппировки · сравнение действий на пустой и заполненной коробках", False)
    use("a")
    post("/packing/new-box", packing_mode="mixed")
    mix = one(
        "select id from boxes where packing_mode='mixed' and origin_branch_id='" + branches["UAT-A"] + "'"
    )
    cc = cards["P07-A-2025-1"]
    dd = cards["P07-A-2025-2"]
    for cid in [cc, dd]:
        post("/packing/remove-card", box_id=boxes["BX-3"], card_id=cid)
        post("/packing/add-existing", box_id=mix, card_id=cid)
    post("/transfer/confirm", **draft_args(mix, "central_office"))
    s2 = one("select shipment_id from shipment_boxes where box_id='" + mix + "'")
    use("co")
    race(
        "Два пересчёта с разными ключами",
        "/receive/box",
        dict(command_id=uid(), shipment_id=s2, box_id=mix, actual_count="2"),
        "select status,(select count(*) from domain_events where aggregate_id='"
        + s2
        + "' and event_type='shipment.box_received') from shipments where id='"
        + s2
        + "'",
        dict(command_id=uid(), shipment_id=s2, box_id=mix, actual_count="2"),
    )
    go("/receive?selected_shipment=" + s2)
    snap("C01", "ЦО · результат конкурентной приёмки", False)
    post("/central/packing/remove-card", box_id=mix, card_id=cc)
    post("/central/packing/new-box")
    empty = one(
        "select id from boxes where current_location_id='"
        + loc["central_office"]
        + "' and id<>'"
        + mix
        + "' and status='active'"
    )
    post("/central/packing/write-off-box", box_id=empty)
    go("/central/packing")
    snap("C02", "После списания пустой коробки ЦО")
    post("/central/transfer/draft", **draft_args(mix))
    sid = shipment(mix)
    go("/shipments/" + sid)
    snap("C03", "Черновик ЦО до редактирования")
    post("/central/transfer/draft/" + sid + "/edit", box_id=mix, courier_id=cur[1], return_to_detail="true")
    go("/shipments/" + sid)
    snap("C04", "Новый курьер в карточке отправления ЦО", False)
    assert sql("select courier_id from shipments where id='" + sid + "'") == cur[1]
    post("/central/transfer/draft/" + sid + "/cancel")
    post("/central/transfer/confirm", **draft_args(mix))
    check(
        "Передача ЦО после отмены и нового оформления",
        "select shipment_number,status from shipments order by shipment_number",
    )

    # critical
    def w(action, **fields):
        r = post("/writeoff/" + action, **fields)
        go(r.headers["location"])
        return "error=" not in p.url

    def submit_write():
        use("co")
        assert w("submit", card_id=cc, reason_code="damaged", comment="Тест карандашом")
        return one("select id from card_writeoff_requests where status='submitted'")

    def cardcheck(label):
        return check(
            label,
            "select status,(select count(*) from domain_events where aggregate_id='"
            + cc
            + "') from cards where id='"
            + cc
            + "'",
        )

    wid = submit_write()
    snap("W01", "ЦО · запрос до отмены", False)
    assert w("cancel", request_id=wid, reason="Передан по ошибке")
    snap("W02", "ЦО · отменено автором", False)
    wid = submit_write()
    use("archive")
    assert w("start", request_id=wid)
    assert w("cancel", request_id=wid, reason="Повторная сверка")
    snap("W03", "Архив · отменено после начала", False)
    wid = submit_write()
    use("archive")
    assert w("start", request_id=wid)
    admin_permission("archive", "card_writeoff_execute", False)
    login("archive")
    go("/writeoff")
    snap("W04", "Архив без права выполнения · есть только отказ и отмена")
    assert not p.locator('form[action="/writeoff/execute"]').count()
    assert not w("execute", request_id=wid)
    cardcheck("Отказ без права")
    admin_permission("archive", "card_writeoff_execute")
    login("archive")
    go("/writeoff")
    snap("W05", "Архив с правом выполнения · до нажатия")

    def critical(path, label):
        sel = 'form[method="post"][action="' + path + '"] button'
        before = p.locator("dialog[open]").count()
        with p.expect_response(lambda r: r.request.method == "POST" and r.url == url + path) as result:
            click(sel)
        p.wait_for_load_state()
        b.log("critical", action=path, clicks=1, open_dialogs=before, response=result.value.status)
        cardcheck(label)

    critical("/writeoff/execute", "Одно нажатие списания")
    snap("W06", "Состояние сразу после нажатия", False)
    use("admin", "/admin/card-restore?query=Пациент")
    field("reason").fill("Контроль восстановления")
    snap("W07", "Восстановление · указано основание", False)
    critical("/admin/card-restore", "Одно нажатие восстановления")
    snap("W08", "После восстановления", False)
    assert sql("select status from cards where id='" + cc + "'") == "active"

    # forms
    use("co")
    admin_permission("co", "card_correct")
    login("co")
    assert go("/cards/" + cc + "/correct") == 200
    snap("C05", "ЦО · коррекция карты на своём балансе")
    assert go("/cards/" + hc + "/correct") == 403
    go("/central/transfer")
    snap("C06", "Пустое отправление ЦО · переход к упаковке", False)
    post("/central/packing/new-box", card_ids=[cc])
    go("/central/transfer")
    field("to_location_id").select_option(value=loc["archive"])
    field("courier_id").select_option(value=cur[1])
    snap("C07", "ЦО · получатель и курьер выбраны, коробка не отмечена", False)
    send('form[action="/central/transfer/draft"]')
    snap("C08", "ЦО · сохранение значений при ошибке выбора состава", False)
    go("/central/transfer")
    field("to_location_id").select_option(value=loc["archive"])
    field("courier_id").select_option(value=cur[1])
    field("box_id").check()
    send('form[action="/central/transfer/draft"]')
    go("/central/transfer")

    def open_co(t):
        t.get_by_text("Редактировать черновик", exact=True).first.click()

    open_co(p)
    snap("C09", "ЦО · редактирование в отдельном разделе отправки", True, open_co)
    p.locator('form[action$="/edit"] select').first.select_option(value=cur[0])
    send('form[action$="/edit"]')
    snap("C10", "ЦО · результат сохранения изменения через форму", False)
    use("admin")
    go("/admin/users?create=true")
    if not p.locator("#new-username").count():
        go("/admin/users?new=true")
    p.fill("#new-username", "uat-peer")
    p.fill("#new-full-name", "Ещё один тестовый сотрудник")
    p.select_option("#new-role", "branch")
    field("branch_id").select_option(value=branches["UAT-A"])
    p.fill("#new-password", secrets.token_hex(14))
    send('form[action="/admin/users"]')
    snap("D12", "Повтор логина при создании сотрудника", False)
    use("a", "/requests/grouped")
    post("/requests/grouped/create", card_ids=[hc])
    rid = one("select id from archive_requests where status='draft'")
    use("peer", "/requests/grouped?selected_request=" + rid)
    snap("T08", "Заявка коллеги · видимость и редактирование", False)
    r = post("/requests/grouped/cancel", (303, 403), request_id=rid)
    check("Попытка отмены заявки коллегой", "select status from archive_requests where id='" + rid + "'")
    use("a")
    post("/requests/grouped/cancel", request_id=rid)

    if not b.extra:
        # paper
        use("b")
        longid = post("/packing/new-box", service_year=2022).headers["location"].split("=")[1].split("&")[0]
        for i in range(18):
            payload = json.dumps(
                dict(
                    version=1,
                    card_number=f"P07-{501 + i}-" + "X" * 24,
                    full_name="Синтетический Пациент " + "А" * 115,
                    birth_date="1980-01-01",
                )
            )
            post("/packing/scan-card", box_id=longid, qr_payload=payload)
        go("/boxes/" + longid + "/register")
        assert p.locator("tbody tr").count() == 18
        snap("P01", "Реестр с длинными значениями · экран")
        for z in [100, 125, 150]:
            t = p if z == 100 else b.ctx[z].pages[0]
            for width, height in [(1366, 768), (1024, 600)]:
                t.set_viewport_size(dict(width=width, height=height))
                data = t.evaluate(
                    """()=>{const r=s=>document.querySelector(s).getBoundingClientRect(),m=r('main'),x=r('table'),y=r('th:last-child'),css=getComputedStyle(document.querySelector('main'));return {viewport:innerWidth,dpr:devicePixelRatio,paper:m.width,left:m.left,padding:parseFloat(css.paddingLeft),table:x.width,right:x.right,last:y.right,gap:m.right-x.right,overflow:document.documentElement.scrollWidth-document.documentElement.clientWidth}}"""
                )
                b.log("paper", z=z, width=width, height=height, **data)
                t.screenshot(path=out / f"view-{width}-{z}.png")
            t.set_viewport_size(dict(width=1366, height=768))
        for name, opts in [
            ("A4", {}),
            ("A4-125", dict(scale=1.25)),
            ("Letter", dict(format="Letter", prefer_css_page_size=False)),
        ]:
            p.pdf(
                path=out / (name + ".pdf"),
                **dict({"format": "A4", "print_background": True, "prefer_css_page_size": True}, **opts),
            )
        use("archive")
        go(
            "/requests/archive/grouped?selected_request="
            + one("select id from archive_requests where status='cancelled' and request_number=3")
        )
        p.evaluate(
            "window.addEventListener('beforeprint',()=>window.__p07=document.documentElement.outerHTML,{once:true})"
        )
        click('button[onclick="archivePrintRequest()"]')
        p.wait_for_timeout(300)
        snapshot = p.evaluate("window.__p07")
        assert snapshot and 'id="archive-request-print"' in snapshot
        copy = b.engine.new_page(java_script_enabled=False)
        copy.route(
            "**/*",
            lambda r: (
                r.fulfill(content_type="text/html", body=snapshot)
                if r.request.resource_type == "document"
                else r.abort()
                if r.request.resource_type == "script"
                else r.continue_()
            ),
        )
        copy.goto(url + "/snapshot")
        copy.pdf(path=out / "picker.pdf", format="A4", print_background=True, prefer_css_page_size=True)
        copy.close()

    # stress
    use("a", "/packing?box_id=" + boxes["BX-3"])
    payload = json.dumps(
        dict(
            version=1,
            card_number="P07-FAST",
            full_name="Пациент Двойное Сканирование",
            birth_date="1980-01-01",
        )
    )
    requests = []
    p.on("request", observe)
    p.keyboard.insert_text(payload)
    p.keyboard.press("Enter")
    p.keyboard.press("Enter")
    p.wait_for_timeout(900)
    p.remove_listener("request", observe)
    b.log(
        "double", attempts=requests, created=sql("select count(*) from cards where card_number='P07-FAST'")
    )
    snap("X03", "Двойной Enter при регистрации QR", False)
    go("/packing?box_id=" + boxes["BX-3"])
    click('button[aria-controls="manual-panel"]')
    field("card_number").fill("P07-CHECK")
    field("full_name").fill("Синтетика Ручной Ввод")
    field("birth_date").fill("1981-05-04")
    field("phone").fill("1")
    snap("B01", "Филиал · введённые данные до проверки", False)
    send('form[action="/packing/manual-card"]')
    snap("B02", "Филиал · результат проверки телефона", False)
    check("Ручной ввод с коротким номером", "select count(*) from cards where card_number='P07-CHECK'")
    use("a")
    siblings = [v[0] for v in rows("select id from boxes where service_year=2014 order by box_number")]
    payload = json.dumps(
        dict(version=1, card_number="RACE", full_name="Два сканирования", birth_date="1980-01-01")
    )
    race(
        "Одна карта в две коробки",
        "/packing/scan-card",
        dict(command_id=uid(), box_id=siblings[0], qr_payload=payload),
        "select count(distinct c.id),count(*) from cards c join box_card_memberships m on m.card_id=c.id where c.card_number='RACE' and m.removed_at is null",
        dict(command_id=uid(), box_id=siblings[1], qr_payload=payload),
    )

    def reserve():
        barrier = threading.Barrier(2)
        sessions = [{c["name"]: c["value"] for c in b.pages[k].context.cookies()} for k in ["a", "co"]]

        def act(cookies):
            with httpx.Client(base_url=url, cookies=cookies, timeout=10, trust_env=False) as client:
                barrier.wait(timeout=5)
                start = time.monotonic_ns()
                res = client.post("/requests/grouped/create", data=dict(command_id=uid(), card_ids=hc))
                return [
                    res.status_code,
                    start,
                    time.monotonic_ns(),
                    "error=" in res.headers.get("location", ""),
                ]

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            result = list(pool.map(act, sessions))
        q = "select count(*) from archive_request_items where card_id='" + hc + "' and reservation_active"
        b.log(
            "race",
            label="Филиал и ЦО резервируют одну карту",
            role="a + co",
            path="/requests/grouped/create",
            same_key=False,
            after=sql(q),
            sql=q,
            results=result,
            overlap_ns=min(r[2] for r in result) - max(r[1] for r in result),
        )
        assert sql(q) == "1"

    reserve()
    use("archive", "/storage?query=НетРезультата")
    snap("A03", "Архив · реестр после перемещений", False)
    use("co", "/requests/grouped?mode=cancelled")
    snap("C11", "ЦО · отбор отменённых заявок", False)
    use("a", "/requests/grouped?mode=cancelled")
    snap("B03", "Филиал · отбор отменённых заявок", False)
    use("admin", "/admin/audit")
    snap("D13", "Журнал после серии изменений прав")
    check(
        "Миграция и конечные состояния",
        "select status,count(*) from shipments group by status order by status",
    )
    p.get_by_role("link", name="Далее").first.click()
    p.wait_for_load_state()
    snap("D14", "Вторая страница журнала после назначений", False)
    go("/admin/audit?date_from=2030-01-01")
    snap("D15", "Пустой журнал · фильтр будущей даты", False)
    use("a", "/packing?box_id=" + boxes["BX-3"])
    click('button[aria-controls="manual-panel"]')
    field("card_number").fill("P07-CHECK-2")
    field("full_name").fill("    ")
    field("birth_date").fill("1981-05-04")
    field("phone").fill("12345")
    send('form[action="/packing/manual-card"]')
    snap("B04", "Ручная форма после отказа при пробелах в ФИО", False)
    b.log(
        "preserved",
        number=p.locator("#manual-number").input_value(),
        birth_date=p.locator("#manual-birth").input_value(),
        phone=p.locator("input[name=phone]").first.input_value(),
    )
    use("archive", "/requests/archive/grouped?register=new")
    snap("A04", "Архив · новые заявки после обработки", False)
    use("co", "/writeoff?query=Нетсовпадений")
    snap("C12", "ЦО · нет совпадений, ниже остаётся журнал", False)
finally:
    b.close()
    pw.stop()
