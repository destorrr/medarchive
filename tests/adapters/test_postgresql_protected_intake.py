"""Protected card intake against committed target schema."""
import json
from uuid import uuid4

import pytest
from sqlalchemy import text
from medarchive.services.postgresql_card_intake import PostgreSQLCardIntakeService, CardIntakeError
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations

@pytest.mark.asyncio
async def test_protected_intake(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_register_card(uuid,text,text,date,text,text,boolean)') IS NOT NULL")):
        pytest.skip("Target schema required")
    _, loc, _, _, branch, _, co, _ = await seed_locations(pg_session)
    bid,cid,location = branch.id,co.id,loc.id
    number=uuid4().hex
    payload=json.dumps({"version":1,"card_number":number,"full_name":"Synthetic patient","birth_date":"1980-01-01"})
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON public.cards, public.domain_events TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON public.cards,public.domain_events FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        service=PostgreSQLCardIntakeService(pg_session)
        with pytest.raises(CardIntakeError):
            await service.register_from_qr(payload=payload,actor_id=cid)
        card,created=await service.register_from_qr(payload=payload,actor_id=bid)
        assert created and card.current_location_id==location
        same,created=await service.register_from_qr(payload=payload,actor_id=bid)
        assert not created and same.id==card.id
        assert await pg_session.scalar(text("SELECT count(*) FROM public.domain_events WHERE aggregate_id=:id AND event_type='card.registered_from_medical_system_qr'"),{"id":card.id})==1
        sql=text("SELECT result_code FROM public.medarchive_register_card(:actor,:number,'Synthetic patient',DATE '1980-01-01',NULL,'manual',:confirmed)")
        params={"actor":bid,"number":uuid4().hex,"confirmed":False}
        ledger = await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_register_card_command(uuid,text,text,date,text,text,boolean,uuid,uuid)') IS NOT NULL"))
        if ledger:
            assert not await pg_session.scalar(text("SELECT has_function_privilege(current_user,'public.medarchive_register_card(uuid,text,text,date,text,text,boolean)','EXECUTE')"))
            sql=text("SELECT public.medarchive_register_card_command(:actor,:number,'Synthetic patient',DATE '1980-01-01',NULL,'manual',:confirmed,:key,:key)")
            key=uuid4()
            assert (await pg_session.scalar(sql,{**params,"key":key}))["result_code"]=="confirm"
            params["confirmed"]=True
            first=await pg_session.scalar(sql,{**params,"key":key})
            assert first["result_code"]=="success"
            assert first["result_payload"]["registration_code"]=="created"
            assert await pg_session.scalar(sql,{**params,"key":key})==first
            assert (await pg_session.scalar(sql,{**params,"key":uuid4()}))["result_code"]=="duplicate"
        else:
            assert await pg_session.scalar(sql,params)=="confirm"
            params["confirmed"]=True
            assert await pg_session.scalar(sql,params)=="created"
            assert await pg_session.scalar(sql,params)=="duplicate"
        await pg_session.execute(text("RESET ROLE"))
