"""0068 protected registration, packing and identity invariants on synthetic data."""
import json
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from medarchive.adapters.postgresql.models import Branch, Card, Location, User
from medarchive.adapters.postgresql.repositories import CardRepository
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_card_correction import CardCorrectionError, PostgreSQLCardCorrection
from medarchive.services.postgresql_card_intake import CardIntakeError, PostgreSQLCardIntakeService
from medarchive.services.postgresql_dashboard_read import storage_detail
from medarchive.services.postgresql_manifest import manifest_cards
from medarchive.services.postgresql_shipment_workflow import PostgreSQLShipmentWorkflow, ShipmentWorkflowError
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


def qr(**changes):
    return json.dumps(dict(dict(version=1, card_number="P01", full_name="Synthetic A",
                                birth_date="1980-01-01"), **changes))


async def fixture(db):
    branch, loc, archive, _, actor, archivist, co, courier = await seed_locations(db)
    other = Branch(id=uuid4(), code=uuid4().hex, name="P01-B")
    remote = Location(kind="branch", branch_id=other.id, name=other.name)
    colleague = User(username=uuid4().hex, role="branch", branch_id=other.id, full_name="P01", password_hash="!")
    admin = User(username=uuid4().hex, role="admin", full_name="P01", password_hash="!")
    db.add_all([other, remote, colleague, admin])
    await db.flush()
    await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
    workflow = PostgreSQLShipmentWorkflow(db)
    box = await workflow.create_box(actor_id=actor.id, location_id=loc.id, service_year=2024)
    return actor, loc, box, colleague, remote, admin, archive, archivist, courier


@pytest.mark.asyncio
async def test_protected_intake(pg_session):
    db = pg_session
    a, loc, b, other, remote, admin, *_ = await fixture(db)
    flow = PostgreSQLShipmentWorkflow(db)
    intake = PostgreSQLCardIntakeService(db)
    assert await db.scalar(text("""
        SELECT to_regprocedure('public.medarchive_register_card(uuid,text,text,date,text,text,boolean)') IS NULL
          AND to_regprocedure('public.medarchive_register_card_command(uuid,text,text,date,text,text,boolean,uuid,uuid)') IS NULL
          AND NOT has_function_privilege(current_user,'public.medarchive_pack(uuid,uuid,uuid,uuid[],text,boolean,integer,uuid)','EXECUTE')
    """))
    for sql in ("INSERT INTO cards DEFAULT VALUES", "INSERT INTO box_cycles DEFAULT VALUES",
                "DELETE FROM box_card_memberships WHERE false", "UPDATE boxes SET service_year=2020"):
        with pytest.raises(DBAPIError) as failure:
            async with db.begin_nested():
                await db.execute(text(sql))
        assert failure.value.orig.sqlstate == "42501"
    key = uuid4()
    args = dict(actor_id=a.id, box_id=b.id)
    c, created = await intake.register_from_qr(**args, payload=qr(), command_id=key)
    assert created and c.service_year == 2024 and c.origin_branch_id == a.branch_id
    replay, _ = await intake.register_from_qr(**args, payload=qr(), command_id=key)
    assert replay.id == c.id
    with pytest.raises(CardIntakeError):
        await intake.register_from_qr(**args, payload=qr(full_name="Different"), command_id=key)
    same, created = await intake.register_from_qr(**args, payload=qr(phone="000"))
    assert not created and same.id == c.id and same.phone is None
    assert await db.scalar(text("SELECT count(*) FROM domain_events WHERE event_type LIKE 'card.registered%'")) == 1
    assert await db.scalar(text("SELECT count(*) FROM box_card_memberships")) == 1
    next_box = await flow.create_box(actor_id=a.id, location_id=loc.id, service_year=2025)
    remote_box = await flow.create_box(actor_id=other.id, location_id=remote.id, service_year=2024)
    variants = [(a, b, qr(card_number="P02")), (a, b, qr(full_name="Synthetic B")),
                (a, b, qr(birth_date="1980-01-02")), (a, next_box, qr()), (other, remote_box, qr())]
    ids = {c.id}
    for actor, box, payload in variants:
        variant, created = await intake.register_from_qr(actor_id=actor.id, box_id=box.id, payload=payload)
        assert created
        ids.add(variant.id)
    assert len(ids) == 6
    repo = CardRepository(db)
    assert len(await repo.list_by_number("P01")) == 5
    assert c.id in {row.id for row in await repo.search("Synthetic A")}
    assert c.full_name == "Synthetic A"
    assert len(await repo.search("Synthetic B")) == 1
    manual = dict(**args, card_number="P03", full_name="Synthetic A", birth_date="1980-01-01")
    candidate, matches = await intake.register_manual(**manual)
    assert candidate is None and c in matches and all(m.origin_branch_id == a.branch_id for m in matches)
    manual_card, _ = await intake.register_manual(**manual, confirmed=True)
    assert manual_card.service_year == 2024
    for actor, box in ((other, b), (a, remote_box), (admin, b)):
        with pytest.raises(CardIntakeError):
            await intake.register_from_qr(actor_id=actor.id, box_id=box.id, payload=qr(card_number="denied"))
    mixed = await flow.create_box(actor_id=a.id, location_id=loc.id)
    assert mixed.service_year is None and mixed.packing_mode == "mixed"
    with pytest.raises(CardIntakeError):
        await intake.register_from_qr(actor_id=a.id, box_id=mixed.id, payload=qr(card_number="denied"))
    assert not await repo.list_by_number("denied")
    await flow.remove_card_from_box(**args, card_id=c.id)
    with pytest.raises(ShipmentWorkflowError):
        await flow.add_card_to_box(actor_id=a.id, box_id=next_box.id, card_id=c.id)
    await flow.add_card_to_box(actor_id=a.id, box_id=mixed.id, card_id=c.id)
    await db.refresh(c)
    assert c.service_year == 2024 and c.origin_branch_id == a.branch_id
    await db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


@pytest.mark.asyncio
async def test_year_batch_and_name_conflicts_rollback_then_handover(pg_session):
    db = pg_session
    a, loc, b, other, _, admin, archive, archivist, courier = await fixture(db)
    flow = PostgreSQLShipmentWorkflow(db)
    intake = PostgreSQLCardIntakeService(db)
    args = dict(actor_id=a.id, box_id=b.id)
    await flow.change_box_year(**args, service_year=2023)
    c, _ = await intake.register_from_qr(**args, payload=qr())
    second, _ = await intake.register_from_qr(**args, payload=qr(full_name="Synthetic B"))
    conflict = await flow.create_box(actor_id=a.id, location_id=loc.id, service_year=2024)
    await intake.register_from_qr(actor_id=a.id, box_id=conflict.id, payload=qr())
    change = dict(**args, service_year=2024, reason="P01")
    with pytest.raises(ShipmentWorkflowError, match="полномочия"):
        await flow.change_box_year(**change)
    for actor in (a, other):
        await PostgreSQLAdminService(db).set_permission(actor.id, code="card_correct", enabled=True, actor_id=admin.id)
    with pytest.raises(ShipmentWorkflowError):
        await flow.change_box_year(**dict(change, actor_id=other.id))
    with pytest.raises(ShipmentWorkflowError, match="причину"):
        await flow.change_box_year(**dict(change, reason=" "))
    with pytest.raises(ShipmentWorkflowError, match="уже зарегистрирована"):
        await flow.change_box_year(**change)
    with pytest.raises(CardCorrectionError, match="уже зарегистрирована"):
        await PostgreSQLCardCorrection(db).correct(actor_id=a.id, card_id=second.id, full_name="Synthetic A",
                                                  birth_date="1980-01-01", reason="P01")
    assert await db.scalar(text("SELECT count(*) FROM domain_events WHERE event_type='card.service_year_corrected'")) == 0
    for row in (b, c, second):
        await db.refresh(row)
        assert row.service_year == 2023
    assert second.full_name == "Synthetic B"
    change.update(service_year=2025, command_id=uuid4())
    for _ in range(2):
        assert (await flow.change_box_year(**change))["cards"] == 2
    assert await db.scalar(text("""SELECT count(*) FROM domain_events WHERE event_type='card.service_year_corrected'
        AND payload->>'reason'='P01' AND payload->>'after'='2025'""")) == 2
    ship = await flow.create_draft(from_location_id=loc.id, to_location_id=archive.id, courier_id=courier.id, issued_by=a.id)
    await flow.add_box(shipment_id=ship.id, **args)
    cargo = {(b.id, c.id), (b.id, second.id)}
    assert {(bid, card.id) for bid, card in await manifest_cards(db, ship)} == cargo
    with pytest.raises(CardIntakeError):
        await intake.register_from_qr(**args, payload=qr(card_number="draft"))
    assert not await CardRepository(db).list_by_number("draft")
    await flow.hand_over(shipment_id=ship.id, actor_id=a.id)
    with pytest.raises(ShipmentWorkflowError):
        await flow.change_box_year(**args, service_year=2026, reason="P01")
    await flow.receive_box(actual_count=2, shipment_id=ship.id, box_id=b.id, actor_id=archivist.id)
    with pytest.raises(CardIntakeError, match="Archive"):
        await intake.register_from_qr(actor_id=a.id, box_id=(await flow.create_box(
            actor_id=a.id, location_id=loc.id, service_year=2025)).id, payload=qr())
    # Receipt and later repacking are separate HTTP transactions. Force all
    # deferred receipt checks against the actual manifest before changing it.
    await db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    await db.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    await flow.repack_archive_cards(source_box_id=b.id, target_box_id=None, card_ids=[c.id], actor_id=archivist.id)
    await db.refresh(c)
    assert c.service_year == 2025 and c.origin_branch_id == a.branch_id
    await db.refresh(ship)
    assert {(bid, card.id) for bid, card in await manifest_cards(db, ship)} == cargo
    original = await storage_detail(db, b.id)
    assert [row["id"] for row in original["cards"]] == [second.id]
    assert "cycles" not in original and "membership" not in original
    assert not await db.scalar(text("SELECT count(*) FROM box_cycles WHERE box_id=:id"), {"id": b.id})
    assert (await db.execute(text("""SELECT count(*), count(removed_at) FROM box_card_memberships
                                    WHERE box_id=:id"""), {"id": b.id})).one() == (2,1)
    await db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


@pytest.mark.asyncio
async def test_failed_membership_leaves_no_card_or_registration_event(pg_session):
    db = pg_session
    a, _, b, *_ = await fixture(db)
    await db.execute(text("RESET ROLE"))
    await db.execute(text("""
        CREATE FUNCTION pg_temp.reject_membership() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'synthetic membership failure' USING ERRCODE='23514'; END $$
    """))
    await db.execute(text("""CREATE TRIGGER test_membership_failure BEFORE INSERT ON box_card_memberships
        FOR EACH ROW EXECUTE FUNCTION pg_temp.reject_membership()"""))
    await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
    command = uuid4()
    with pytest.raises(DBAPIError) as failure:
        async with db.begin_nested():
            await PostgreSQLCardIntakeService(db).register_from_qr(
                actor_id=a.id, box_id=b.id, payload=qr(), command_id=command)
    assert failure.value.orig.sqlstate == "23514"
    assert not await CardRepository(db).list_by_number("P01")
    assert not await db.scalar(text("SELECT count(*) FROM domain_events WHERE event_type LIKE 'card.registered%'"))
    await db.execute(text("RESET ROLE"))
    assert not await db.scalar(text("SELECT count(*) FROM command_ledger WHERE command_id=:id"), {"id": command})


@pytest.mark.asyncio
async def test_branch_origin_and_retired_box_guards(pg_session):
    db = pg_session
    a, loc, b, other, _, _, archive, _, courier = await fixture(db)
    flow = PostgreSQLShipmentWorkflow(db)
    await db.execute(text("RESET ROLE"))
    foreign = Card(card_number="FOREIGN", full_name="Synthetic", date_of_birth=date(1980, 1, 1),
                   service_year=2024, origin_branch_id=other.branch_id, current_location_id=loc.id)
    db.add(foreign)
    await db.flush()
    await db.execute(text("SET LOCAL ROLE medarchive_runtime"))
    with pytest.raises(ShipmentWorkflowError, match="прав"):
        await flow.add_card_to_box(actor_id=a.id, box_id=b.id, card_id=foreign.id)
    await flow.write_off_box(actor_id=a.id, box_id=b.id)
    mixed = await flow.create_box(actor_id=a.id, location_id=loc.id)
    assert int(mixed.box_number[3:]) > int(b.box_number[3:])
    with pytest.raises(CardIntakeError):
        await PostgreSQLCardIntakeService(db).register_from_qr(actor_id=a.id, box_id=b.id, payload=qr())
    initial = await flow.create_box(actor_id=a.id, location_id=loc.id, service_year=2024)
    c, _ = await PostgreSQLCardIntakeService(db).register_from_qr(actor_id=a.id, box_id=initial.id, payload=qr())
    with pytest.raises(ShipmentWorkflowError):
        await flow.write_off_box(actor_id=a.id, box_id=initial.id)
    await flow.remove_card_from_box(actor_id=a.id, box_id=initial.id, card_id=c.id)
    await flow.add_card_to_box(actor_id=a.id, box_id=mixed.id, card_id=c.id)
    draft = await flow.create_draft(from_location_id=loc.id, to_location_id=archive.id, courier_id=courier.id, issued_by=a.id)
    with pytest.raises(ShipmentWorkflowError):
        await flow.add_box(shipment_id=draft.id, actor_id=a.id, box_id=mixed.id)
    await db.execute(text("RESET ROLE"))
    for query, key in (("UPDATE cards SET id=gen_random_uuid() WHERE id=:key", c.id),
                       ("UPDATE boxes SET status='active' WHERE id=:key", b.id),
                       ("INSERT INTO box_cycles(box_id,cycle_number) VALUES(:key,1)", initial.id)):
        with pytest.raises(DBAPIError) as failure:
            async with db.begin_nested():
                await db.execute(text(query), {"key": key})
        assert failure.value.orig.sqlstate == "23514"
