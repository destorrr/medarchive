"""Assignment contracts on 0072. Object access is checked separately by the HTTP suites."""
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations
from tests.history_contract import account

ROLES = ("branch", "central_office", "archive", "admin")
GRANTS = {
    "history_view": (ROLES[:3], "invalid_code"),
    "dashboard_view": (("central_office", "archive"), "dashboard_role"),
    "placement_correct": (("archive",), "writeoff_role"),
    "card_writeoff_execute": (("archive",), "writeoff_role"),
    "card_correct": (ROLES, None),
}


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("code", GRANTS)
async def test_assignment(pg_session, role, code):
    db = pg_session
    _, _, _, _, branch, archive, office, _ = await seed_locations(db)
    admin, other = account(), account()
    db.add_all([admin, other])
    await db.flush()
    user = {u.role: u for u in (branch, archive, office, other)}[role]
    version, key = user.session_version, uuid4()
    await db.execute(text("SET LOCAL ROLE medarchive_runtime"))

    async def command(actor, enabled=True, token=key):
        return await db.scalar(text("""
            SELECT medarchive_set_permission_command(:a,:u,:code,:enabled,:k,:k)->>'result_code'
        """), dict(a=actor.id, u=user.id, code=code, enabled=enabled, k=token))

    async def state():
        await db.refresh(user)
        grants = set(await db.scalars(text("SELECT permission_code FROM user_permissions WHERE user_id=:u"),
                                      dict(u=user.id)))
        events = list(await db.scalars(text("""
            SELECT event_type FROM admin_security_audit
            WHERE target_user_id=:u AND payload->>'permission_code'=:code ORDER BY id
        """), dict(u=user.id, code=code)))
        return user.session_version, grants, events

    assert await command(branch) == "scope"
    assert await state() == (version, set(), [])
    allowed, denial = GRANTS[code]
    if role not in allowed:
        assert await command(admin) == denial
        assert await state() == (version, set(), [])
        return
    assert await command(admin) == await command(admin) == "success"
    assert await command(admin, False) == "idempotency_key_reused"
    delta = int(code != "history_view")
    assert await state() == (version + delta, {code}, ["admin.permission_granted"])
    assert await command(admin, False, uuid4()) == "success"
    assert await state() == (version + 2 * delta, set(), ["admin.permission_granted", "admin.permission_revoked"])
