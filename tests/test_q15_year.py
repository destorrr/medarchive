"""Q15 form grammar and 0068 evidence do not coerce lexical input."""
import pytest
from starlette.datastructures import FormData

from medarchive.services.service_year import parse_year
from scripts.q15_preflight import evidence_issues

BAD = ["", "0", "2", "1899", "9999", "10000", "01900", "2000.0", "2020.5",
       "2e3", "202a", " 1900", "1900 ", "1900\n", "+1900", "１９００", "١٩٠٠"]


@pytest.mark.parametrize("create", [False, True])
def test_raw_year(create):
    for value in BAD + ["2031"]:
        with pytest.raises(ValueError, match="1900.*2030"):
            parse_year(FormData({"service_year": value}), 2030, create=create)
    for year in (1900, 2030):
        assert parse_year(FormData({"service_year": str(year)}), 2030, create=create) == year
    assert parse_year(FormData({"service_year": "2031"}), 2031, create=create) == 2031
    for fields in ([], [("service_year", "1900")] * 2, [("packing_mode", "mixed"), ("service_year", "")],
                   [("packing_mode", "initial"), ("packing_mode", "mixed"), ("service_year", "1900")]):
        with pytest.raises(ValueError):
            parse_year(FormData(fields), 2030, create=create)


def test_modes_and_import():
    form = FormData({"packing_mode": "mixed"})
    assert parse_year(form, 2030, create=True) is None
    with pytest.raises(ValueError):
        parse_year(form, 2030, create=False)
    evidence = {"years": [{"service_year": y} for y in (1900, 2030, 2031, 2, None, "1900", 1900.0)],
                "origins": [{"mode": mode, "service_year": y} for mode, y in (
                    ("mixed", None), ("initial", 2030), ("mixed", 1900), ("initial", None), ("initial", 1899))]}
    assert evidence_issues(evidence, 2030) == {"card_year": 5, "box_year": 3}
