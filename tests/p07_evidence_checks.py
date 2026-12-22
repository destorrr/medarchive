"""Negative controls for mandatory Q16 cells, reports and portable file hashes."""
import json
from hashlib import sha256

from PIL import Image
import pytest

from scripts import p07_evidence as kit


@pytest.mark.parametrize("fault", ["duplicate", "missing", "zoom", "issues", "png"])
def test_reject_incomplete_sweep(tmp_path, monkeypatch, fault):
    monkeypatch.setitem(kit.MATRICES, "probe", ("probe.json", 1))
    records = []
    for w, h, z in sorted(kit.CELLS):
        png = f"probe-{z}.png" if (w, h, z) in kit.CAPTURES else None
        if png and fault != "png":
            Image.new("RGB", (w, h)).save(tmp_path / png)
        records.append(dict(screen="probe", width=w, height=h, zoom=z, png=png,
                            dpr=z/100, vw=w*100/z, vh=h*100/z, issues=[], overflow=0, clip=[], overlap=[]))
    if fault == "duplicate":
        records[-1] = records[0]
    elif fault == "missing":
        records.pop()
    elif fault == "zoom":
        records[-1]["dpr"] = 1
    elif fault == "issues":
        records[-1]["issues"].append("clipping")
    kit.write(tmp_path / "probe.json", records)
    with pytest.raises(ValueError):
        kit.check_matrix(tmp_path, "probe")


def test_report_rejects_skipped_scenario(tmp_path, monkeypatch):
    monkeypatch.setattr(kit, "SUITES", ("final",))
    (tmp_path / "p07-final.xml").write_text("<testsuite><testcase><skipped/></testcase></testsuite>")
    with pytest.raises(ValueError, match="incomplete"):
        kit.test_results(tmp_path)


def test_manifest_covers_actual_pixels_and_metadata(tmp_path):
    Image.new("RGB", (80, 120)).save(tmp_path / "page.png")
    kit.manifest(tmp_path, {"data": "synthetic"})
    report = json.loads((tmp_path / "manifest.json").read_text())
    assert report["files"][0]["height"] == 120
    sums = (tmp_path / "SHA256SUMS").read_text().splitlines()
    assert len(sums) == 2
    for line in sums:
        checksum, name = line.split("  ")
        assert sha256((tmp_path / name).read_bytes()).hexdigest() == checksum


def test_runtime_requires_every_route_and_a_single_grant():
    routes = {route: dict(totals=[int(not route.startswith("archive_")), 2, 2], mismatches=1, corrections=int(route == "archive_branch"))
              for route in ("branch_archive", "archive_branch", "branch_co", "co_to_archive", "archive_co")}
    races = {name: [dict(login="medarchive_runtime", pid=11, xid="21", code="success"),
                    dict(login="medarchive_runtime", pid=12, xid="22", code=code, blocked_by=11)]
             for name, code in (("C01-01", "membership"), ("C01-02", "reserved"))}
    report = dict(revision="0076_local_consistency", routes=routes, races=races, restored_relations=32, catalog_acl_equal=True,
                  restored_replay=True, history_grants=1, grant_audit=1)
    kit.check_runtime(report)
    with pytest.raises(ValueError, match="permission race"):
        kit.check_runtime(dict(report, grant_audit=2))
    with pytest.raises(ValueError, match="restore"):
        kit.check_runtime(dict(report, restored_replay=False))
    for scenario, (first, second) in races.items():
        for invalid in ([], [first], [first, dict(second, blocked_by=15)],
                        [first, dict(second, pid=11)], [first, dict(second, xid="21")],
                        [first, dict(second, login="postgres")], [first, dict(second, code="success")]):
            with pytest.raises(ValueError, match=scenario):
                kit.check_runtime(dict(report, races={**races, scenario: invalid}))
    del routes["archive_branch"]
    with pytest.raises(ValueError, match="five routes"):
        kit.check_runtime(report)
