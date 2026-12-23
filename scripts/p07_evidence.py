"""Assemble only this Foundation run's synthetic evidence. Never copy logs or dumps."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import xml.etree.ElementTree as ET

from PIL import Image
import pymupdf

ZOOMS = (100, 125, 150)
SIZES = ((1920, 1080), (1536, 864), (1366, 768), (1280, 720), (1024, 600))
CELLS = {(w, h, z) for w, h in SIZES for z in ZOOMS}
CAPTURES = {(1366, 768, 100), (1024, 600, 150)}
MATRICES = {
    "q39": ("matrix.jsonl", 39),
    "workspaces": ("populated.jsonl", 15),
    "history": ("q39.json", 22),
    "final": ("states-*.jsonl", 64),
    "p08": ("matrix*.jsonl", 21),
    "print": ("notices-*.json", 6),
}
SUITES = ("year", "commands", "history", "audit", "workspaces", "print",
          "interactions", "q39", "browser", "final", "p08", "evidence")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def rows(path):
    if path.suffix == ".jsonl":
        return [json.loads(line) for line in path.read_text().splitlines()]
    return json.loads(path.read_text())


def check_matrix(directory, group):
    pattern, expected = MATRICES[group]
    seen, index = defaultdict(set), []
    for path in sorted(directory.glob(pattern)):
        for n, row in enumerate(rows(path), 1):
            screen = row["screen"]
            if group == "history":
                screen = row["role"] + "-" + screen
            cell = row["width"], row["height"], row["zoom"]
            label = f"{group}/{screen} {cell}"
            require(cell in CELLS and cell not in seen[screen], f"unexpected or duplicate {label}")
            seen[screen].add(cell)
            w, h, zoom = cell
            require(abs(row["dpr"] - zoom / 100) < .01 and abs(row["vw"] * zoom / 100 - w) <= 1
                    and abs(row["vh"] * zoom / 100 - h) <= 1, f"viewport {label}")
            require(not row["overflow"] and not row["overlap"], f"layout {label}")
            if group == "print":
                require(row["fits"], label)
            else:
                require(not row["clip"] and not row["issues"], label)
            png = row.get("png")
            if group == "print" or cell in CAPTURES:
                if group in ("history", "q39", "workspaces"):
                    png = f"{screen}-{zoom}.png"
                require(png and (directory / png).is_file(), f"missing screenshot {label}")
                with Image.open(directory / png) as image:
                    require(image.width == w and image.height >= h, f"PNG size {label}")
            actions = row.get("actions_png")
            if actions:
                require((directory / actions).is_file(), f"missing dialog controls {label}")
            index.append(dict(group=group, screen=screen, width=w, height=h, zoom=zoom,
                              actions_png=f"{group}/{actions}" if actions else None,
                              measurements=f"{group}/{path.name}", record=n,
                              png=f"{group}/{png}" if png else None))
    require(len(seen) == expected, f"{group}: expected {expected} states, found {len(seen)}")
    for key, cells in seen.items():
        require(cells == CELLS, f"{group}/{key}: missing {CELLS-cells}")
    return index


def check_print(directory):
    metrics = rows(directory / "metrics.json")
    screens = {r["key"]: r for r in metrics["screens"]}
    require(len(metrics["screens"]) == len(screens) == 30, "duplicate or missing previews")
    index = []
    for form in ("label", "register"):
        for w, h, z in sorted(CELLS):
            key = f"{form}-{w}x{h}-{z}"
            row = screens[key]
            require(row["fits"] and not row["overflow"] and not row["overlap"]
                    and abs(row["dpr"] - z / 100) < .01, key)
            with Image.open(directory / f"{key}.png") as image:
                require(image.size == (w, h), f"preview {key}")
            index.append(dict(group="print", screen=form, width=w, height=h, zoom=z,
                              measurements="print/metrics.json", record=key, actions_png=None, png=f"print/{key}.png"))
    documents = metrics["documents"] | rows(directory / "roles.json")
    require(len(documents) == 29 and set(documents) == {p.stem for p in directory.glob("*.pdf")},
            "missing or unexpected control PDFs")
    for key, reports in documents.items():
        with pymupdf.open(directory / f"{key}.pdf") as pdf:
            require(len(pdf) == len(reports) > 0, f"pagination {key}")
            for page, report in enumerate(reports, 1):
                if key in metrics["documents"] and key.count("-") == 1:
                    require((directory / f"{key}-preview-{page}.png").is_file(), f"missing preview {key} {page}")
                require(page == report["page"] and (directory / f"{key}-p{page}.png").is_file(),
                        f"missing render {key} page {page}")
    return index


def check_runtime(report):
    routes = report["routes"]
    require(report["revision"] == "0077_manifest_checks" and report["restored_relations"] == 33
            and report["catalog_acl_equal"] and report["restored_replay"], "restore")
    require(report["history_grants"] == report["grant_audit"] == 1, "permission race")
    for scenario, refusal in (("C01-01", "membership"), ("C01-02", "reserved")):
        attempts = report.get("races", {}).get(scenario, [])
        require(len(attempts) == 2 and {a["code"] for a in attempts} == {"success", refusal}
                and all(a["login"] == "medarchive_runtime" and a["pid"] and a["xid"] for a in attempts)
                and len({a["pid"] for a in attempts}) == len({a["xid"] for a in attempts}) == 2,
                f"incomplete runtime race {scenario}")
        winner, = (a for a in attempts if a["code"] == "success")
        loser, = (a for a in attempts if a["code"] == refusal)
        require(loser.get("blocked_by") == winner["pid"], f"missing contention {scenario}")
    require(set(routes) == {"branch_archive", "archive_branch", "branch_co", "co_to_archive", "archive_co"},
            "five routes")
    for route, data in routes.items():
        require(data["totals"] == [int(not route.startswith("archive_")), 2, 2] and data["mismatches"] == 1
                and data["corrections"] == int(route == "archive_branch"), route)


def test_results(source):
    results = {}
    for suite in SUITES:
        cases = ET.parse(source / f"p07-{suite}.xml").findall(".//testcase")
        require(cases and all(case.find(k) is None for case in cases for k in ("skipped", "failure", "error")),
                f"incomplete suite {suite}")
        # Limit the published data to test identities. Never publish captured output.
        results[suite] = [case.attrib["classname"] + "::" + case.attrib["name"] for case in cases]
    return results


def manifest(root, metadata):
    records = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        record = dict(path=path.relative_to(root).as_posix(), bytes=path.stat().st_size, sha256=digest(path))
        require(record["bytes"], f"empty file {path}")
        if path.suffix == ".png":
            with Image.open(path) as png:
                record.update(width=png.width, height=png.height)
                png.verify()
        if path.suffix == ".pdf":
            with pymupdf.open(path) as pdf:
                record.update(pages=len(pdf))
        records.append(record)
    counts = Counter(Path(item["path"]).suffix for item in records)
    for suffix in (".pdf", ".png"):
        counts["unique" + suffix] = len({r["sha256"] for r in records if r["path"].endswith(suffix)})
    counts["pages"] = sum(r.get("pages", 0) for r in records)
    write(root / "manifest.json", dict(**metadata, counts=counts, files=records))
    with (root / "SHA256SUMS").open("w") as sums:
        for record in records:
            print(record["sha256"], record["path"], sep="  ", file=sums)
        print(digest(root / "manifest.json"), "manifest.json", sep="  ", file=sums)
    print(metadata, counts)


def assemble(source, root, metadata):
    root.mkdir()
    for group in (*MATRICES, "interactions", "ui-artifacts"):
        target = root / group
        target.mkdir()
        for path in (source / f"medarchive-{group}").iterdir():
            if path.suffix not in (".json", ".jsonl", ".png", ".pdf"):
                continue
            if group == "ui-artifacts" and not (
                path.name.endswith("-application.png") or path.name.startswith(("q15-", "p07-"))
                or path.name in ("p05-archive-issue.png", "p05-central-receipt.png")
            ):
                continue
            require(not path.is_symlink() and path.is_file(), path)
            shutil.copyfile(path, target / path.name)
    trace = [row for group in MATRICES for row in check_matrix(root / group, group)]
    trace.extend(check_print(root / "print"))
    issue = root / "p08"
    pages = rows(issue / "pages.json")
    with pymupdf.open(issue / "archive-issue.pdf") as document:
        require(len(document) == len(pages) > 1 and sum(p["rows"] for p in pages) == 200, "P08 pagination")
        for index in range(1, len(document) + 1):
            require((issue / f"archive-issue-p{index}.png").is_file(), "P08 page raster")
    for name in ("writeoff", "restore"):
        result = rows(root / "interactions" / f"{name}.json")
        require(result["ui_posts"] == result["commands"] == 1 and result["replay_http"] == 303, name)
    for name in ("p07-f14-preserved-search", "p07-f26-courier-changed", "branch-packed-application",
                 "p05-archive-issue", "p05-central-receipt", "archive-storage-application"):
        require((root / "ui-artifacts" / f"{name}.png").is_file(), name)
    for item in rows(root / "history/manifest.json"):
        require(digest(root / "history" / item["path"]) == item["sha256"], item["path"])
    write(root / "trace.json", trace)
    write(root / "tests.json", test_results(source))
    runtime = rows(source / "p07-runtime.json")
    check_runtime(runtime)
    write(root / "runtime.json", runtime)
    shutil.copyfile("docs/uat/LOCAL-UAT-GUIDE.md", root / "LOCAL-UAT-GUIDE.md")
    codes = Path("p07/final")
    (root / codes).mkdir(parents=True)
    for name in ("qr-uat-1.png", "qr-hid-06.png", "qr-invalid.png"):
        shutil.copyfile("docs/uat" / codes / name, root / codes / name)
    shutil.copyfile("docs/uat/P07-08-REGRESSION.md", root / "README.md")
    manifest(root, dict(**metadata, measurements=len(trace), method="automated", data="synthetic"))


if __name__ == "__main__":
    temp = Path(os.environ["RUNNER_TEMP"])
    tested = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    require(tested == os.environ["GITHUB_SHA"], "unexpected checkout")
    assemble(temp, temp / "p07-08", dict(head=os.environ["P07_HEAD"], checkout=tested,
                                         event=os.environ["GITHUB_EVENT_NAME"], run=os.environ["GITHUB_RUN_ID"],
                                         attempt=os.environ["GITHUB_RUN_ATTEMPT"]))
