"""Administrative directories through restricted runtime."""
from uuid import uuid4
import pytest
from sqlalchemy import text
from medarchive.adapters.postgresql.models import User
from medarchive.services.postgresql_admin_service import PostgreSQLAdminService
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_protected_directory(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_directory(uuid,text,text,uuid,text,text,boolean)') IS NOT NULL")):
        pytest.skip("Target schema required")
    _, _, _, _, _, _, requester, _ = await seed_locations(pg_session)
    admin=User(username=uuid4().hex,password_hash="x",full_name="Admin",role="admin",is_active=True)
    pg_session.add(admin)
    await pg_session.flush()
    aid,uid=admin.id,requester.id
    service=PostgreSQLAdminService(pg_session)
    tables="public.branches,public.locations,public.couriers,public.archive_shelves,public.admin_security_audit"
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON "+tables+" TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON "+tables+" FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        code=uuid4().hex[:12]
        with pytest.raises(ValueError):
            await service.create_branch(code=code,name="Test",actor_id=uid)
        branch=await service.create_branch(code=code,name="Test",actor_id=aid)
        bid=branch.id
        await service.update_branch(bid,code=code,name="New name",actor_id=aid)
        assert await pg_session.scalar(text("SELECT name FROM public.locations WHERE branch_id=:id"),{"id":bid})=="New name"
        assert not (await service.set_branch_active(bid,False,actor_id=aid)).is_active
        courier=await service.create_courier(full_name="Test "+uuid4().hex,actor_id=aid)
        cid=courier.id
        with pytest.raises(ValueError):
            await service.create_courier(full_name=courier.full_name.upper(),actor_id=aid)
        await service.rename_courier(cid,full_name="New "+uuid4().hex,actor_id=aid)
        assert not (await service.set_courier_active(cid,False,actor_id=aid)).is_active
        section_name, new_section_name = "Test "+uuid4().hex, "New "+uuid4().hex
        if await pg_session.scalar(text("SELECT to_regclass('public.archive_sections') IS NOT NULL")):
            await service.change_section(actor_id=aid, action="create", name=section_name)
            await service.change_section(actor_id=aid, action="create", name=new_section_name)
        shelf=await service.create_shelf(section_name=section_name,shelf_name=uuid4().hex,actor_id=aid)
        sid=shelf.id
        await service.update_shelf(sid,section_name=new_section_name,shelf_name=uuid4().hex,actor_id=aid)
        assert not (await service.set_shelf_active(sid,False,actor_id=aid)).is_active
        await pg_session.execute(text("RESET ROLE"))
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


@pytest.mark.asyncio
async def test_protected_user_admin(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_user_admin(uuid,text,uuid,text,text,text,uuid,text,boolean,boolean)') IS NOT NULL")):
        pytest.skip("Target schema required")
    branch, _, _, _, _, _, requester, _ = await seed_locations(pg_session)
    admin=User(username=uuid4().hex,password_hash="x",full_name="Admin",role="admin",is_active=True)
    pg_session.add(admin)
    await pg_session.flush()
    aid,rid,bid=admin.id,requester.id,branch.id
    service=PostgreSQLAdminService(pg_session)
    tables="public.users,public.admin_security_audit"
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON "+tables+" TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON "+tables+" FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        args=dict(username=uuid4().hex,full_name="Test",password_hash="x",role="branch",branch_id=bid)
        with pytest.raises(ValueError):
            await service.create_user(**args,actor_id=rid)
        user=await service.create_user(**args,actor_id=aid)
        uid,version=user.id,user.session_version
        updated=await service.update_user(uid,full_name="Renamed",role="archive",branch_id=None,actor_id=aid)
        assert updated.role=="archive" and updated.session_version==version+1
        with pytest.raises(ValueError):
            await service.update_user(uid,full_name="Renamed",role="admin",branch_id=None,actor_id=aid)
        with pytest.raises(ValueError):
            await service.update_user(aid,full_name="Admin",role="archive",branch_id=None,actor_id=aid)
        disabled=await service.update_user(uid,full_name="Renamed",role="archive",branch_id=None,is_active=False,actor_id=aid)
        assert not disabled.is_active
        await pg_session.execute(text("RESET ROLE"))
    await pg_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


@pytest.mark.asyncio
async def test_protected_auth_writes(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_credential(uuid,uuid,text,text,integer)') IS NOT NULL")):
        pytest.skip("Target schema required")
    from medarchive.services.postgresql_login_throttle import PostgreSQLLoginThrottle
    _, _, _, _, _, _, requester, _ = await seed_locations(pg_session)
    admin=User(username=uuid4().hex,password_hash="x",full_name="Admin",role="admin",is_active=True)
    pg_session.add(admin)
    await pg_session.flush()
    aid,uid,av,uv=admin.id,requester.id,admin.session_version,requester.session_version
    tables="public.users,public.admin_security_audit,public.auth_login_throttles"
    await pg_session.execute(text("GRANT USAGE ON SCHEMA public TO medarchive_runtime"))
    await pg_session.execute(text("GRANT SELECT ON "+tables+" TO medarchive_runtime"))
    await pg_session.execute(text("REVOKE INSERT,UPDATE,DELETE ON "+tables+" FROM medarchive_runtime"))
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        ledger=await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_credential_command(uuid,uuid,text,text,integer,uuid,uuid)') IS NOT NULL"))
        if ledger:
            assert not await pg_session.scalar(text("SELECT has_function_privilege(current_user,'public.medarchive_credential(uuid,uuid,text,text,integer)','EXECUTE')"))
            command=text("SELECT public.medarchive_credential_command(:actor,:target,:action,:hash,:version,:key,:key)->>'result_code'")
        else:
            command=text("SELECT public.medarchive_credential(:actor,:target,:action,:hash,:version)")
        async def invoke(key=None,**params):
            if ledger:
                params["key"]=key or uuid4()
            return await pg_session.scalar(command,params)
        success="success" if ledger else "ok"
        assert await invoke(actor=uid,target=aid,action="reset",hash="new",version=uv)=="scope"
        reset_key=uuid4()
        assert await invoke(reset_key,actor=aid,target=uid,action="reset",hash="temporary",version=av)==success
        if ledger:
            assert await invoke(reset_key,actor=aid,target=uid,action="reset",hash="temporary",version=av)==success
            assert await invoke(reset_key,actor=aid,target=uid,action="reset",hash="different",version=av)=="idempotency_key_reused"
            assert await pg_session.scalar(text("SELECT session_version FROM public.users WHERE id=:id"),{"id":uid})==uv+1
        assert await pg_session.scalar(text("SELECT password_change_required FROM public.users WHERE id=:id"),{"id":uid})
        assert await invoke(actor=uid,target=uid,action="change",hash="changed",version=uv+1)==success
        assert not await pg_session.scalar(text("SELECT password_change_required FROM public.users WHERE id=:id"),{"id":uid})
        assert await pg_session.scalar(text("SELECT public.medarchive_auth_audit(:id,'login')"),{"id":uid})=="ok"
        assert await pg_session.scalar(text("SELECT public.medarchive_auth_audit(:id,'logout')"),{"id":uid})=="ok"
        throttle=PostgreSQLLoginThrottle(pg_session,"test-secret")
        for _ in range(5):
            await throttle.record_failure("test","127.0.0.1")
        assert await throttle.retry_after("test","127.0.0.1") is not None
        await throttle.clear_identity_failures("test","127.0.0.1")
        assert await throttle.retry_after("test","127.0.0.1") is None
        await pg_session.execute(text("RESET ROLE"))


@pytest.mark.asyncio
async def test_protected_archive_sections(pg_session):
    if not await pg_session.scalar(text("SELECT to_regclass('public.archive_sections') IS NOT NULL")):
        pytest.skip("Archive section schema required")
    _, _, _, _, _, _, requester, _ = await seed_locations(pg_session)
    admin = User(username=uuid4().hex, password_hash="x", full_name="Admin", role="admin", is_active=True)
    pg_session.add(admin)
    await pg_session.flush()
    aid, rid = admin.id, requester.id
    service = PostgreSQLAdminService(pg_session)
    name = "Section " + uuid4().hex
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        assert not await pg_session.scalar(text("SELECT has_table_privilege(current_user,'public.archive_sections','INSERT')"))
        with pytest.raises(ValueError):
            await service.change_section(actor_id=rid, action="create", name=name)
        with pytest.raises(ValueError):
            await service.create_shelf(section_name=name, shelf_name="01", actor_id=aid)
        key = uuid4()
        section = await service.change_section(actor_id=aid, action="create", name=name, command_id=key)
        sid = section.id
        assert (await service.change_section(actor_id=aid, action="create", name=name, command_id=key)).id == sid
        with pytest.raises(ValueError):
            await service.change_section(actor_id=aid, action="create", name=name.upper())
        shelf = await service.create_shelf(section_name=name, shelf_name="01", actor_id=aid)
        shelf_id = shelf.id
        with pytest.raises(ValueError):
            await service.update_shelf(shelf_id, section_name=name+" missing", shelf_name="01", actor_id=aid)
        with pytest.raises(ValueError):
            await service.change_section(actor_id=aid, action="active", section_id=sid, active=False)
        renamed = name + " renamed"
        await service.change_section(actor_id=aid, action="update", section_id=sid, name=renamed)
        assert await pg_session.scalar(text("SELECT section_name FROM public.archive_shelves WHERE id=:id"), {"id": shelf_id}) == renamed
        await service.set_shelf_active(shelf_id, False, actor_id=aid)
        assert not (await service.change_section(actor_id=aid, action="active", section_id=sid, active=False)).is_active
        with pytest.raises(ValueError):
            await service.set_shelf_active(shelf_id, True, actor_id=aid)
        await service.change_section(actor_id=aid, action="active", section_id=sid, active=True)
        assert (await service.set_shelf_active(shelf_id, True, actor_id=aid)).is_active
        await pg_session.execute(text("RESET ROLE"))


@pytest.mark.asyncio
async def test_protected_system_units(pg_session):
    if not await pg_session.scalar(text("SELECT to_regprocedure('public.medarchive_active_system_unit_user_guard()') IS NOT NULL")):
        pytest.skip("System unit schema required")
    _, _, archive, central, _, archive_user, requester, _ = await seed_locations(pg_session)
    admin = User(username=uuid4().hex, password_hash="x", full_name="Admin", role="admin", is_active=True)
    pg_session.add(admin)
    await pg_session.flush()
    aid, rid, lid, archive_uid = admin.id, requester.id, archive.id, archive_user.id
    service = PostgreSQLAdminService(pg_session)
    async with pg_session.begin_nested():
        await pg_session.execute(text("SET LOCAL ROLE medarchive_runtime"))
        with pytest.raises(ValueError):
            await service.change_system_unit(lid, actor_id=rid, action="update", name="Denied")
        name = "Archive " + uuid4().hex
        key = uuid4()
        changed = await service.change_system_unit(lid, actor_id=aid, action="update", name=name, command_id=key)
        assert changed.id == lid and changed.kind == "archive" and changed.name == name
        assert (await service.change_system_unit(lid, actor_id=aid, action="update", name=name, command_id=key)).id == lid
        with pytest.raises(ValueError):
            await service.change_system_unit(lid, actor_id=aid, action="active", active=False)
        await service.update_user(archive_uid, full_name="Archive user", role="archive", branch_id=None, is_active=False, actor_id=aid)
        assert not (await service.change_system_unit(lid, actor_id=aid, action="active", active=False)).is_active
        from sqlalchemy.exc import IntegrityError
        with pytest.raises(IntegrityError, match="Выберите действующее подразделение"):
            async with pg_session.begin_nested():
                await service.update_user(archive_uid, full_name="Archive user", role="archive", branch_id=None, is_active=True, actor_id=aid)
        assert not await pg_session.scalar(text("SELECT is_active FROM public.users WHERE id=:id"), {"id": archive_uid})
        assert (await service.change_system_unit(lid, actor_id=aid, action="active", active=True)).is_active
        assert (await service.update_user(archive_uid, full_name="Archive user", role="archive", branch_id=None, is_active=True, actor_id=aid)).is_active
        await pg_session.execute(text("RESET ROLE"))
