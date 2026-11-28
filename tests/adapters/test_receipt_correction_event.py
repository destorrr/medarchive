from datetime import datetime, timezone
from uuid import UUID

import pytest
from sqlalchemy import inspect

from medarchive.adapters.postgresql.models import DomainEvent
from medarchive.adapters.postgresql.receipt_correction import build_receipt_correction_event
from medarchive.domain.receipt_correction import ReceiptCorrectionPayload


SHIPMENT = UUID(int=1)
BOX = UUID(int=2)
ACTOR = UUID(int=3)
CORRECTOR = UUID(int=4)


def original_receipt():
    return DomainEvent(
        id=42,
        event_type="test.box_received",
        aggregate_type="shipment",
        aggregate_id=SHIPMENT,
        actor_user_id=ACTOR,
        occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        payload={"version": 1, "shipment_id": str(SHIPMENT), "box_id": str(BOX)},
    )


def build(original, **overrides):
    options = {
        "actor_id": CORRECTOR,
        "receipt_event_type": "test.box_received",
        "correction_event_type": "test.box_receipt_corrected",
        "receipt_payload_version": 1,
        "allowed_reason_codes": frozenset({"test_reason"}),
    }
    options.update(overrides)
    return build_receipt_correction_event(
        ReceiptCorrectionPayload(SHIPMENT, BOX, 42, "test_reason"),
        original,
        **options,
    )


def test_event_mapping_preserves_original_and_creates_transient_event():
    original = original_receipt()
    before = original.payload.copy()
    result = build(original)
    assert inspect(result).transient
    assert result.id is None
    assert result.correction_of_event_id == 42
    assert result.aggregate_type == "shipment"
    assert result.aggregate_id == SHIPMENT
    assert result.actor_user_id == CORRECTOR
    assert result.event_type == "test.box_receipt_corrected"
    assert result.payload == {
        "version": 1, "shipment_id": str(SHIPMENT), "box_id": str(BOX),
        "original_event_id": 42, "reason_code": "test_reason",
    }
    assert original.payload == before
    assert original.actor_user_id == ACTOR
    assert original.correction_of_event_id is None


@pytest.mark.parametrize("field,value", [
    ("correction_of_event_id", 41),
    ("actor_user_id", None),
    ("occurred_at", None),
    ("event_type", "shipment.received"),
    ("aggregate_id", BOX),
    ("id", 43),
])
def test_event_mapping_rejects_invalid_original(field, value):
    original = original_receipt()
    setattr(original, field, value)
    with pytest.raises(ValueError):
        build(original)


@pytest.mark.parametrize("options", [
    {"correction_event_type": ""},
    {"correction_event_type": "test.box_received"},
    {"allowed_reason_codes": frozenset()},
])
def test_event_mapping_rejects_invalid_contract(options):
    with pytest.raises(ValueError):
        build(original_receipt(), **options)


def test_event_mapping_requires_uuid_actor():
    with pytest.raises(TypeError):
        build(original_receipt(), actor_id=None)


@pytest.mark.asyncio
async def test_ordinary_resolver_uses_server_owned_event_vocabulary(monkeypatch):
    from unittest.mock import AsyncMock
    from medarchive.adapters.postgresql import receipt_correction as adapter

    resolver = AsyncMock(return_value=original_receipt())
    monkeypatch.setattr(adapter, "resolve_receipt_correction_event", resolver)
    session = object()
    fact = ReceiptCorrectionPayload(SHIPMENT, BOX, 42, "test_reason")
    catalog = frozenset({"test_reason"})
    await adapter.resolve_ordinary_box_receipt_correction(
        session, fact, actor_id=CORRECTOR, allowed_reason_codes=catalog,
    )
    resolver.assert_awaited_once_with(
        session, fact,
        actor_id=CORRECTOR,
        receipt_event_type="shipment.box_received",
        correction_event_type="shipment.box_receipt_corrected",
        receipt_payload_version=1,
        allowed_reason_codes=catalog,
    )


@pytest.mark.parametrize("scenario", ["valid", "missing_time", "missing_actor", "wrong_actor"])
def test_box_receipt_metadata_contract(scenario):
    from medarchive.adapters.postgresql.receipt_correction import validate_box_receipt_metadata

    original = original_receipt()
    received_at = None if scenario == "missing_time" else original.occurred_at
    received_by = None if scenario == "missing_actor" else ACTOR
    if scenario == "wrong_actor":
        received_by = CORRECTOR
    if scenario == "valid":
        validate_box_receipt_metadata(received_at, received_by, original)
    else:
        expected = "does not match" if scenario == "wrong_actor" else "metadata is absent"
        with pytest.raises(ValueError, match=expected):
            validate_box_receipt_metadata(received_at, received_by, original)
    assert original.actor_user_id == ACTOR
    assert original.correction_of_event_id is None


def stored_correction_pair():
    original = original_receipt()
    original.event_type = "shipment.box_received"
    correction = build(
        original, receipt_event_type="shipment.box_received",
        correction_event_type="shipment.box_receipt_corrected",
    )
    correction.id = 43
    correction.occurred_at = datetime(2026, 1, 2, tzinfo=timezone.utc)
    return correction, original


def test_read_stored_correction_preserves_historical_fact():
    from medarchive.adapters.postgresql.receipt_correction import read_ordinary_box_receipt_correction

    correction, original = stored_correction_pair()
    before = correction.payload.copy(), original.payload.copy()
    assert read_ordinary_box_receipt_correction(correction, original) == ReceiptCorrectionPayload(
        SHIPMENT, BOX, 42, "test_reason",
    )
    assert (correction.payload, original.payload) == before


@pytest.mark.parametrize("field,value", [
    ("id", None), ("id", 42), ("event_type", "shipment.received"),
    ("correction_of_event_id", 41), ("actor_user_id", None),
    ("occurred_at", None), ("aggregate_type", "card"), ("aggregate_id", BOX),
    ("payload", []),
])
def test_read_stored_correction_rejects_invalid_envelope(field, value):
    from medarchive.adapters.postgresql.receipt_correction import read_ordinary_box_receipt_correction

    correction, original = stored_correction_pair()
    setattr(correction, field, value)
    with pytest.raises(ValueError):
        read_ordinary_box_receipt_correction(correction, original)


@pytest.mark.parametrize("key,value", [
    ("version", True), ("version", 2), ("original_event_id", 41),
    ("original_event_id", "42"), ("box_id", str(SHIPMENT)),
    ("shipment_id", str(BOX)), ("box_id", None), ("reason_code", ""),
    ("unexpected", "value"),
])
def test_read_stored_correction_rejects_invalid_payload(key, value):
    from medarchive.adapters.postgresql.receipt_correction import read_ordinary_box_receipt_correction

    correction, original = stored_correction_pair()
    correction.payload[key] = value
    with pytest.raises(ValueError):
        read_ordinary_box_receipt_correction(correction, original)


@pytest.mark.parametrize("field,value", [
    ("event_type", "shipment.received"), ("correction_of_event_id", 41),
    ("actor_user_id", None), ("occurred_at", None), ("aggregate_id", BOX),
])
def test_read_stored_correction_rejects_invalid_original(field, value):
    from medarchive.adapters.postgresql.receipt_correction import read_ordinary_box_receipt_correction

    correction, original = stored_correction_pair()
    setattr(original, field, value)
    with pytest.raises(ValueError):
        read_ordinary_box_receipt_correction(correction, original)


@pytest.mark.parametrize("invalidated,expected", [(frozenset(), 42), (frozenset({42}), None)])
def test_effective_receipt_requires_explicit_invalidation(invalidated, expected):
    from medarchive.adapters.postgresql.receipt_correction import project_effective_box_receipt
    correction, original = stored_correction_pair()
    result = project_effective_box_receipt(
        SHIPMENT, BOX, [original], [correction],
        explicitly_invalidated_receipt_ids=invalidated,
    )
    assert (result.receipt_event_id if result else None) == expected
    assert original.id == 42 and correction.correction_of_event_id == 42


def test_effective_receipt_rejects_unbacked_invalidation():
    from medarchive.adapters.postgresql.receipt_correction import project_effective_box_receipt
    _, original = stored_correction_pair()
    with pytest.raises(ValueError, match="matching correction"):
        project_effective_box_receipt(
            SHIPMENT, BOX, [original], [],
            explicitly_invalidated_receipt_ids=frozenset({42}),
        )


@pytest.mark.parametrize("invalidated,expected", [(frozenset(), None), (frozenset({42}), 44)])
def test_effective_repeat_receipt(invalidated, expected):
    from medarchive.adapters.postgresql.receipt_correction import project_effective_box_receipt
    correction, original = stored_correction_pair()
    repeat = original_receipt()
    repeat.id = 44
    repeat.event_type = "shipment.box_received"
    repeat.occurred_at = datetime(2026, 1, 3, tzinfo=timezone.utc)
    repeat.actor_user_id = CORRECTOR
    kwargs = dict(explicitly_invalidated_receipt_ids=invalidated)
    if expected is None:
        with pytest.raises(ValueError, match="explicit prior invalidation"):
            project_effective_box_receipt(SHIPMENT, BOX, [original, repeat], [correction], **kwargs)
    else:
        result = project_effective_box_receipt(SHIPMENT, BOX, [repeat, original], [correction], **kwargs)
        assert result.receipt_event_id == expected
        assert result.received_by == CORRECTOR
        assert result.received_at == repeat.occurred_at
