"""Render isolated comparison sheets. No application server or application CSS."""

import base64
import shutil
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

base = Path(__file__).resolve().parent.parent
out = Path(sys.argv[1]).resolve()
out.mkdir(parents=True, exist_ok=True)
style = """
*{box-sizing:border-box}body{margin:0;background:#f3f6f9;color:#16344a;font:20px/1.4 "Liberation Sans",sans-serif}main{padding:55px 64px 42px}header,.row,.line,nav,.bar{display:flex;align-items:center;gap:16px}header,.row,.bar{justify-content:space-between}
header{margin-bottom:38px}h1,h2,h3,p{margin:0}h1{font-size:48px;line-height:1.2;letter-spacing:-1.3px}h2{font-size:29px;letter-spacing:-.6px}h3{font-size:20px}small,.muted{color:#516a7c}small{font-size:16px}.sup{color:#08717b;font-weight:bold;font-size:19px;letter-spacing:2px;margin-bottom:12px}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:38px}
.label{font-size:25px;font-weight:bold;margin-bottom:14px}.after{color:#066d75}
.frame{position:relative;background:#edf2f7;box-shadow:0 2px 6px #19344a22;outline:1px solid #c7d4df;border-radius:9px;overflow:hidden;height:790px;width:1366px;font-size:17px}
.frame img{width:100%;height:100%;object-fit:contain;display:block;object-position:center top}
.bar{background:#153d4e;color:white;padding:18px 34px;font-size:18px;height:63px}
.bar span{font-size:16px}nav{justify-content:flex-end}
.grid{display:grid;grid-template-columns:227px 1fr;gap:22px;padding:24px 44px;align-items:start}
aside,article,.card{background:white;border:1px solid #d5e0e9;border-radius:12px;padding:23px}
aside{padding:16px}aside div,button,.btn,.input{border-radius:7px;border:1px solid #c0d0dc;padding:11px 15px;font-weight:600;background:white;color:#1b3d55;font-size:16px}
aside div{margin-bottom:9px}aside div:last-child{margin:0}.active{color:#075b62;background:#e1f3f5;border-color:#65bdc3}
button,.btn{font-family:inherit;white-space:nowrap}button,.primary{color:white;background:#096f79;border-color:#096f79}
.input{font-weight:400;min-width:215px}.fill{flex:1}
article>*,.card>*{margin-bottom:20px}article>*:last-child,.card>*:last-child{margin-bottom:0}
.tag{background:#e2f5ee;color:#17694f;font-size:15px;padding:5px 11px;font-weight:bold;border-radius:6px}
.item{border-bottom:1px solid #dae4ec;padding:16px 3px}.item:last-child{border:0}.pale{background:#f5f9fb;border:1px solid #d7e3ed;border-radius:8px;padding:20px}.pale strong{display:block;margin-bottom:5px}
.caption{margin-top:22px;color:#304e63;font-size:23px;max-width:1340px;line-height:1.45}
.metric{padding:17px 26px;background:#dceff0;color:#095d62;border-radius:10px;font-weight:bold;font-size:28px}
footer{padding-top:26px;margin-top:30px;border-top:1px solid #cbd9e2;color:#536d7e;font-size:19px}
.scrim{position:absolute;inset:0;background:#142f4377;display:grid;place-items:center}
.dialog{width:650px;box-shadow:0 12px 60px #1235;padding:30px}
.dialog button{background:#a13535;border-color:#a13535}.warn{color:#912c2c;background:#fff0ee;border-left:4px solid #bc463d;padding:15px}
.paper{margin:24px auto;width:794px;padding:57px;background:white;min-height:1122px}table{border-collapse:collapse;width:100%;margin:24px 0}td,th{border:1px solid #183046;text-align:left;padding:9px}
"""
branch = "Коробки|Отправления|Заявки в архив|Приёмка"
archive = "Главная|Приёмка|Хранение|Заявки|Отправления|Загрузка архива"


def space(role, menu, active, body):
    links = "".join(
        '<div class="' + ("active" if k == active else "") + '">' + k + "</div>" for k in menu.split("|")
    )
    return f'<div class="bar"><b>МедАрхив · {role}</b><span>Тестовый сотрудник　　Выйти из системы</span></div><div class="grid"><aside>{links}</aside><article>{body}</article></div>'


def row(left, right):
    return '<div class="item row"><div>' + left + "</div>" + right + "</div>"


def link(text):
    return '<span class="btn">' + text + "</span>"


boards = [
    (
        "B01",
        "Общий поиск в филиале",
        "Вход в поиск",
        "URL → 1 пункт меню",
        "На экране коробок нет ссылки на общий поиск. Известный адрес можно ввести вручную.",
        "Один переход из меню. Поиск по ФИО сохраняет область видимости филиала. Добавление карты в коробку остаётся отдельной операцией.",
        space(
            "Филиал",
            branch + "|Поиск карт",
            "Поиск карт",
            """<h2>Поиск карт</h2><p class="muted">Карты, доступные вашему филиалу. Состав коробок здесь не меняется.</p>
<div><b>ФИО пациента</b><div class="line" style="margin-top:8px"><div class="input fill">Пациент Тестовый 1</div><span class="btn">Очистить</span></div></div>
<div class="row"><h3>Найдено 2 карты</h3><span class="muted">Филиал А</span></div>"""
            + "".join(
                row(
                    f"<b>UAT-1 · {year} год</b><br>Пациент Тестовый 1 · 01.01.1980<br><small>Филиал А · {box}</small>",
                    link("Открыть карту"),
                )
                for year, box in [(2024, "BX-1"), (2025, "BX-2")]
            ),
        ),
    ),
    (
        "Q1-one",
        "Две карты по одному ФИО",
        "Добавление двух позиций",
        "6 → 4 действия",
        "После добавления позиции поиск закрывается. Для второй карты сотрудник заново открывает панель и вводит то же ФИО.",
        "Открыть поиск, ввести ФИО и дважды выбрать «Добавить». После первой команды остаются запрос, состав и доступные результаты.",
        space(
            "Филиал",
            branch,
            "Заявки в архив",
            """<div class="row"><h2>Заявка P09-1</h2><span class="tag">Черновик</span></div>
<div class="pale"><b>Поиск по ФИО в архиве</b><div class="input" style="margin-top:9px">Пациент Тестовый 1</div>"""
            + row(
                "<b>UAT-1 · 2024</b>　Пациент Тестовый 1<br><small>01.01.1980 · Филиал А</small>",
                '<span class="tag">В заявке</span>',
            )
            + row(
                "<b>UAT-1 · 2025</b>　Пациент Тестовый 1<br><small>01.01.1980 · Филиал А</small>",
                "<button>Добавить</button>",
            )
            + """</div><h3>Состав заявки · 1 карта</h3>"""
            + row("UAT-1 · 2024 · Пациент Тестовый 1 · Филиал А", link("Убрать"))
            + """<div class="row"><span class="muted">После отправки состав изменить нельзя.</span><span class="btn">Отправить в архив</span></div>""",
        ),
    ),
    (
        "C31",
        "Отправления центрального офиса",
        "От выбора коробки до черновика",
        "4 → 3 действия",
        "В отдельной форме нужно отметить коробку, выбрать единственного получателя, выбрать курьера и сохранить черновик.",
        "Получатель виден сразу. В обоих разделах сотрудник отмечает коробку, выбирает курьера и создаёт черновик. Передача остаётся отдельной.",
        space(
            "Центральный офис",
            "Главная|Карты ЦО|Заявки в архив|Получение карт|Отправка коробок|Отправления",
            "Отправка коробок",
            """<div class="line"><span class="btn">Комплектование</span><span class="btn active">Подготовка отправления</span></div>
<h2>Отправка в архив</h2><div class="row pale"><div><strong>Центральный офис　 →　 Архив</strong>Единственный доступный маршрут</div><span class="tag">Выбрана 1 коробка</span></div>
<div>"""
            + row("<b>☑　BX-9</b>　·　1 карта", link("Состав"))
            + """</div><div><b>Курьер</b><div class="input row" style="margin-top:8px">Курьер UAT<span>⌄</span></div></div>
<div class="row"><small>Передача курьеру — после сверки черновика.</small><button>Создать черновик</button></div>""",
        ),
    ),
    (
        "R27",
        "Хранение и перегруппировка",
        "Перенос одной карты в новую коробку",
        "4 → 3 действия",
        "В карточке нужно открыть окно переноса, отметить карту, выбрать новую коробку и подтвердить.",
        "Выбор в открытом составе, назначение и подтверждение. Размещение и перенос коробки целиком отделены от перемещения карт. Резерв блокирует выбор.",
        space(
            "Архив",
            archive,
            "Хранение",
            """<div class="line"><span class="btn active">Хранение</span><span class="btn">Пакетное размещение</span></div>
<div class="row"><h2>Коробка BX-7</h2><span class="tag">Секция UAT · полка 01</span></div>
<div class="line"><span class="btn">Переместить коробку</span><span class="btn">Печать реестра</span><span class="btn">Другие действия　⌄</span></div>
<div><h3>Состав · 2 карты</h3>"""
            + row("☑　<b>UAT-1 · 2024</b>　Пациент Тестовый 1", "Филиал А")
            + row("☐　<b>UAT-1 · 2025</b>　Пациент Тестовый 1", "Филиал А")
            + """</div>
<div class="pale"><strong>Перегруппировка · выбрана 1 карта</strong><div class="line" style="margin:12px 0"><div class="input fill row">Новая коробка<span>⌄</span></div><button>Подтвердить перенос</button></div><small>Полка BX-7 не изменится. Новую коробку нужно разместить отдельно.</small></div>""",
        ),
    ),
    (
        "W05",
        "Подтверждение списания",
        "После начала обработки",
        "1 → 2 действия",
        "Одно нажатие сразу меняет статус карты. Сотрудник не видит отдельной сверки объекта и последствий.",
        "Явная сверка перед списанием. Для восстановления — тот же диалог с причиной и обратным последствием. После команды — одно сообщение об итоге.",
        space(
            "Архив",
            archive,
            "Заявки",
            """<h2>Запросы на списание</h2><div class="pale">Пациент Тестовый 1 · UAT-1 · 2025 · Филиал А</div><button>Выполнить списание</button>""",
        )
        + """<div class="scrim"><div class="card dialog"><h2>Списать карту UAT-1 за 2025 год?</h2>
<div class="pale"><strong>Пациент Тестовый 1</strong>Дата рождения 01.01.1980 · Филиал А<br>Основание — порча карты</div><p class="warn">Карта получит статус «Списана». Восстановить её сможет администратор с указанием причины.</p>
<nav><span class="btn" style="outline:3px solid #dc8c26">Отмена</span><button>Списать карту</button></nav></div></div>""",
    ),
    (
        "P1-register",
        "Предпросмотр реестра A4",
        "Печать и возврат",
        "1 → 1 на печать",
        "Системные кнопки отличаются от рабочих. Явного возврата к коробке нет. Видимое окончание листа не соответствует высоте A4.",
        "Один переход к коробке. Полный лист масштабируется пропорционально, без изменения печатных данных. При печати панель скрыта.",
        """<div class="bar"><b>МедАрхив · Филиал</b><span>Предпросмотр печати</span></div><div class="row" style="background:white;padding:14px 32px"><span class="btn">← К коробке BX-1</span><b>Реестр · A4　/　Лист 1</b><div class="line"><span class="btn">Обновить</span><button>Печать реестра</button></div></div><div class="paper" style="transform-origin:top center;transform:scale(.54);box-shadow:0 1px 9px #112c"><p>Реестр медицинских карт</p><h2 style="margin:16px 0">BX-1</h2><p>2024</p><p>Филиал А</p><table><tr><th>№</th><th>Номер карты</th><th>ФИО</th></tr><tr><td>1</td><td>UAT-1</td><td>Пациент Тестовый 1</td></tr><tr><td>2</td><td>UAT-2</td><td>Пациент Тестовый 2</td></tr></table><b>Всего карт — 2</b></div>""",
    ),
]
boards.append(
    (
        "round2/R07",
        "Сообщение при ошибке формы",
        "Повтор после пропуска причины",
        "5 → 2 действия",
        "После отказа видны два сообщения. Нужно снова открыть список, выбрать исключение, выбрать коробку, ввести причину и подтвердить.",
        "Диалог остаётся открытым, коробка сохранена. Фокус в поле причины. После исправления — одно подтверждение и одно сообщение о результате.",
        space(
            "Архив",
            archive,
            "Заявки",
            """<h2>Заявка P09-3</h2><div class="pale">HIST-1 · История Тестовая · 2023 · Филиал А</div>""",
        )
        + """<div class="scrim"><div class="card dialog"><h2>Исключить карту HIST-1?</h2>
<p>История Тестовая · 2023 · Филиал А</p><div><b>Коробка для возврата</b><div class="input row" style="margin-top:7px">BX-1　·　UAT / 03<span>⌄</span></div></div>
<div><b>Причина исключения *</b><div class="input" style="border:2px solid #aa3030;margin:7px 0;color:#7a2c2c">│</div><span style="color:#912c2c">Укажите причину первого исключения карты.</span></div><nav><span class="btn">Отмена</span><button>Подтвердить</button></nav></div></div>""",
    )
)
with sync_playwright() as pw:
    chrome = pw.chromium.launch(executable_path=shutil.which("chromium"))
    p = chrome.new_page(viewport={"width": 2898, "height": 1200}, locale="ru-RU")
    for i, (before, title, task, metric, old, new, body) in enumerate(boards, 1):
        p.set_content(f"""<!doctype html><meta charset="utf-8"><style>{style}</style><main><header><div><div class="sup">МЕДАРХИВ　 /　 P07　 /　 ВАРИАНТ {i:02}　 ·　 НА СОГЛАСОВАНИЕ</div><h1>{title}</h1></div><div class="line"><h2>{task}</h2><div class="metric">{metric}</div></div></header>
        <div class="pair"><section><div class="label">До　·　снимок {before}</div><div class="frame"><img src="data:image/png;base64,{base64.b64encode((base / (before + ".png")).read_bytes()).decode()}"></div><div class="caption">{old}</div></section>
        <section><div class="label after">После　·　предлагаемый макет</div><div class="frame">{body}</div><div class="caption">{new}</div></section></div>
        <footer>Проектное сравнение　 /　 Синтетические данные　 /　 Число действий после изменения — оценка по макету　 /　 Приложение не изменено</footer></main>""")
        assert p.locator("img").evaluate("e=>e.naturalWidth") > 0
        p.locator("main").screenshot(path=out / f"M{i}.png")
    chrome.close()
