"""Combine individual passes. Run on a copy of the main evidence folder."""

import csv
import json
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

base = Path(__file__).resolve().parent.parent
dest = Path(sys.argv[1]).resolve()


def lines(path):
    return [json.loads(l) for l in path.read_text().splitlines()]


def write(path, data):
    with path.open("w") as f:
        for record in data:
            print(json.dumps(record, ensure_ascii=False), file=f)


states = {r["id"]: r for r in lines(dest / "states2.jsonl")}
assert len(states) == 74
matrix = lines(dest / "matrix2.jsonl")
for z, folder in zip([100, 125, 150], sys.argv[2:], strict=True):
    src = Path(folder)
    ext = lines(src / "matrix2.jsonl")
    assert all(r["z"] == z for r in ext)
    matrix += ext
    for v in src.glob("*-z*.png"):
        shutil.copy(v, dest)
    for name in [
        "states2",
        "race",
        "double",
        "sql",
        "permissions",
        "critical",
        "http2",
        "history",
        "preserved",
    ]:
        shutil.copy(src / (name + ".jsonl"), dest / (name + "-" + str(z) + ".jsonl"))
keyed = {(r["id"], r["z"], r["w"]): r for r in matrix}
assert len(keyed) == len(matrix) == len(states) * 15
write(dest / "all.jsonl", [keyed[k] for k in sorted(keyed)])
requests = lines(dest / "http2.jsonl")
requests += [
    dict(path=r["path"], method="POST", status=x[0])
    for r in lines(dest / "race.jsonl")
    for x in r["results"]
]
routes = list(csv.DictReader((base / "http.csv").open()))
with (dest / "routes.csv").open("w") as out:
    table = csv.writer(out, lineterminator="\n")
    table.writerow(["method", "pattern", "01_2xx_3xx", "02_statuses", "combined_0069"])
    for row in routes:
        path = row["path"]
        if path.startswith("/api/"):
            continue
        matched = [
            r["status"]
            for r in requests
            if r["method"] == row["method"]
            and re.fullmatch(re.sub(r"{[^}]+}", r"[^/]+", path), urlsplit(r["path"]).path)
            and not path.startswith("/admin/incidents")
        ]
        prev = int(row["2xx"]) + int(row["3xx"])
        table.writerow(
            [
                row["method"],
                path,
                prev,
                " ".join(str(x) for x in sorted(set(matched))),
                "2xx/3xx" if prev or any(200 <= s < 400 for s in matched) else "see status",
            ]
        )
roles = {"other": "АД2", "admin": "АД", "peer": "ФА2", "a": "ФА", "b": "ФБ", "co": "ЦО", "archive": "АР"}
with (dest / "matrix.md").open("w") as f:
    print(
        """# Дополнительная матрица P07

[Обзор](README.md) · [Все замеры](all.jsonl) · [Состояния](states2.jsonl) · [Сводка маршрутов](routes.csv)

В каждой группе порядок размеров — 1920×1080, 1536×864, 1366×768, 1280×720, 1024×600. Точка означает отсутствие автоматического сигнала, ? — выход за видимую область, пересечение или clipping, ! — переполнение документа. Это наблюдения геометрии, а не оценка прохождения. Пара «роль / ID» относится к новому проходу. H01–03 сняты на 0024i, остальные на 0069. Ссылка ID открывает базовый снимок. Узкие кадры сняты при заданной области 1024×600. Для повторяемых GET приложен крайний масштаб, для переходных состояний — три.

| ID | Роль | Состояние | 100 / 125 / 150% | Узкие кадры |
|---|---|---|---|---|""",
        file=f,
    )
    for k in sorted(states):
        s = states[k]

        def signal(r):
            return "!" if r["overflow"] > 0 else "?" if r["out"] or r["clip"] or r["overlap"] else "."

        groups = [
            "".join(signal(keyed[k, z, w]) for w in [1920, 1536, 1366, 1280, 1024]) for z in [100, 125, 150]
        ]
        links = f"[150]({k}-small.png)"
        if (dest / (k + "-z125.png")).exists():
            links = f"[100]({k}-small.png) · [125]({k}-z125.png) · [150]({k}-z150.png)"
        print(
            f"| [{k}]({k}.png) | {roles[s['role']]} | {s['title']} | `{' / '.join(groups)}` | {links} |",
            file=f,
        )
