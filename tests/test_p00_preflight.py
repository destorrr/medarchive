"""Offline negative controls for the P00 CI runner."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from tests.migrations import check_p00
from tests.migrations.p00_catalog import compare_catalog, fingerprints


@pytest.mark.parametrize("variable,value", [
    ("ADMIN_URL", "postgresql://postgres@localhost:5432/medarchive_i01?host=remote"),
    ("ADMIN_URL", "postgresql://postgres@localhost:5432/other"),
    ("ADMIN_URL", "postgresql://postgres@remote:5432/medarchive_i01"),
    ("GITHUB_ACTIONS", "false"),
    ("EXPECTED_ALEMBIC_HEAD", "different"),
])
def test_refuse_non_i01_before_connection(monkeypatch, variable, value):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("EXPECTED_ALEMBIC_HEAD", check_p00.HEAD)
    monkeypatch.setenv("ADMIN_URL", "postgresql://postgres@localhost:5432/medarchive_i01")
    monkeypatch.setenv(variable, value)
    connection = AsyncMock()
    monkeypatch.setattr(check_p00.asyncpg, "connect", connection)

    async def attempt():
        async with check_p00.connect("seed"):
            pytest.fail("unexpected connection")

    with pytest.raises(RuntimeError, match="disposable"):
        asyncio.run(attempt())
    connection.assert_not_awaited()


def test_only_legacy_invoker_public_acl_can_be_narrowed():
    before = {"functions": [dict(is_trigger=True, definer=False, acl=["=X/medarchive_owner"])]}
    after = deepcopy(before)
    after["functions"][0]["acl"] = ["medarchive_runtime=X/medarchive_owner"]
    compare_catalog(before, after)
    for key, value in (("definer", True), ("is_trigger", False)):
        left, right = deepcopy(before), deepcopy(after)
        left["functions"][0][key] = right["functions"][0][key] = value
        with pytest.raises(RuntimeError, match="acl"):
            compare_catalog(left, right)


@pytest.mark.parametrize("field", ["owner", "definition_sha256", "runtime", "acl"])
def test_restore_catalog_rejects_drift(field):
    source = {"functions": [dict(is_trigger=False, definer=True, owner="owner",
                                 definition_sha256="hash", runtime=False, acl=[])]}
    restored = deepcopy(source)
    restored["functions"][0][field] = None
    with pytest.raises(RuntimeError, match=field):
        compare_catalog(source, restored)


def test_same_count_different_link_changes_fingerprint():
    class Rows:
        async def cursor(self, sql):
            assert 'public."shipment_cards"' in sql
            yield {"line": self.line}

    db = Rows()
    cat = {"relations": [dict(name="shipment_cards", kind="r")]}
    db.line = '{"card_id":"a","request_item_id":"b"}'
    before = asyncio.run(fingerprints(db, cat))
    db.line = '{"card_id":"a","request_item_id":"c"}'
    after = asyncio.run(fingerprints(db, cat))
    assert before["shipment_cards"][0] == after["shipment_cards"][0] == 1
    assert before != after
