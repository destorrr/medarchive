"""I08 correction permission, scope and immutable history."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from medarchive.adapters.postgresql.models import Card, DomainEvent, User
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from medarchive.services.postgresql_card_correction import CardCorrectionError, PostgreSQLCardCorrection
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_card_correction_requires_grant_and_scope(pg_session):
    branch, _, _, central, branch_user, _, requester, _ = await seed_locations(pg_session)
    admin = User(username=uuid4().hex, password_hash="x", full_name="Admin",
                 role="admin", is_active=True)
    card = Card(service_year=2024, card_number=uuid4().hex, full_name="Original patient",
                date_of_birth=date(1980, 1, 1), phone="123",
                origin_branch_id=branch.id, current_location_id=central.id, status="active")
    pg_session.add_all([admin, card])
    await pg_session.flush()
    card_id, co_id, branch_id, admin_id = card.id, requester.id, branch_user.id, admin.id
    number = card.card_number
    service = PostgreSQLCardCorrection(pg_session)
    args = dict(card_id=card_id, full_name="Corrected patient",
                birth_date="1981-02-03", reason="Исправление ошибки")
    with pytest.raises(CardCorrectionError):
        await service.correct(actor_id=co_id, **args)
    permissions = PostgreSQLAdminService(pg_session)
    await permissions.set_permission(branch_id, code="card_correct", enabled=True, actor_id=admin_id)
    await permissions.set_permission(co_id, code="card_correct", enabled=True, actor_id=admin_id)
    with pytest.raises(CardCorrectionError):
        await service.correct(actor_id=branch_id, **args)
    with pytest.raises(CardCorrectionError):
        await service.correct(actor_id=admin_id, **args)
    await service.correct(actor_id=co_id, **args)
    await pg_session.refresh(card)
    assert card.full_name == "Corrected patient"
    assert card.date_of_birth == date(1981, 2, 3)
    assert card.card_number == number and card.phone == "123"
    assert card.current_location_id == central.id and card.status == "active"
    event = await pg_session.scalar(select(DomainEvent).where(
        DomainEvent.aggregate_id == card_id, DomainEvent.event_type == "card.corrected"))
    assert event.actor_user_id == co_id
    assert event.payload["before"]["full_name"] == "Original patient"
    assert event.payload["after"]["date_of_birth"] == "1981-02-03"
    assert event.payload["reason"] == args["reason"]
    await permissions.set_permission(co_id, code="card_correct", enabled=False, actor_id=admin_id)
    with pytest.raises(CardCorrectionError):
        await service.correct(actor_id=co_id, **args)


@pytest.mark.asyncio
async def test_protected_correction_without_direct_dml(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_correct_card(uuid,uuid,text,date,text)') IS NOT NULL")):
        pytest.skip("Protected correction runs on target schema")
    branch, _, _, central, branch_user, _, requester, _ = await seed_locations(pg_session)
    admin = User(username=uuid4().hex,password_hash="x",full_name="Synthetic admin",
                 role="admin",is_active=True)
    card = Card(service_year=2024, card_number=uuid4().hex,full_name="Before",date_of_birth=date(1980,1,1),
                origin_branch_id=branch.id,current_location_id=central.id,status="active")
    pg_session.add_all([admin,card])
    await pg_session.flush()
    aid,cid,uid,bid = admin.id,card.id,requester.id,branch_user.id
    await PostgreSQLAdminService(pg_session).set_permission(uid,code="card_correct",enabled=True,actor_id=aid)
    await PostgreSQLAdminService(pg_session).set_permission(bid,code="card_correct",enabled=True,actor_id=aid)
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON public.cards,public.domain_events TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON public.cards,public.domain_events FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        assert not await pg_session.scalar(text("SELECT has_table_privilege(current_user,'public.cards','UPDATE')"))
        assert (await PostgreSQLCardCorrection(pg_session).inspect(actor_id=uid, card_id=cid)).id == cid
        with pytest.raises(CardCorrectionError):
            await PostgreSQLCardCorrection(pg_session).inspect(actor_id=bid, card_id=cid)
        sql = text("SELECT public.medarchive_correct_card(:actor,:card,'After',CAST('1981-02-03' AS date),'Synthetic reason')")
        ledger = await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_correct_card_command(uuid,uuid,text,date,text,uuid,uuid)') IS NOT NULL"))
        key = uuid4()
        if ledger:
            assert not await pg_session.scalar(text("SELECT has_function_privilege(current_user,'public.medarchive_correct_card(uuid,uuid,text,date,text)','EXECUTE')"))
            sql = text("SELECT public.medarchive_correct_card_command(:actor,:card,'After',CAST('1981-02-03' AS date),'Synthetic reason',:key,:key)")
        async def invoke(actor, command=None):
            if ledger:
                return await pg_session.scalar(sql,{"actor":actor,"card":cid,"key":command or uuid4()})
            return await pg_session.scalar(sql,{"actor":actor,"card":cid})
        if ledger:
            assert (await invoke(aid))["result_code"] == "no_grant"
            assert (await invoke(bid))["result_code"] == "unavailable"
            first = await invoke(uid,key)
            assert first["result_code"] == "success"
            assert await invoke(uid,key) == first
            assert (await invoke(uid))["result_code"] == "unchanged"
        else:
            assert await invoke(aid) == "no_grant"
            assert await invoke(bid) == "unavailable"
            assert await invoke(uid) == "ok"
            assert await invoke(uid) == "unchanged"
        assert await pg_session.scalar(text("SELECT full_name FROM public.cards WHERE id=:id"),{"id":cid}) == "After"
        assert await pg_session.scalar(text("SELECT count(*) FROM public.domain_events WHERE aggregate_id=:id AND event_type='card.corrected'"),{"id":cid}) == 1
        await pg_session.execute(text("RESET ROLE"))
