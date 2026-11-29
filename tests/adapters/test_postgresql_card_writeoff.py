"""I08 writeoff request state transitions and unchanged card accounting."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text

from medarchive.adapters.postgresql.models import Card
from medarchive.services.postgresql_card_writeoff import (
    CardWriteoffError, PostgreSQLCardWriteoffRequests,
)
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_writeoff_request_review_and_cancel(pg_session):
    branch, _, _, central, branch_user, archivist, requester, _ = await seed_locations(pg_session)
    card = Card(card_number=uuid4().hex, full_name="Synthetic patient",
                date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                current_location_id=central.id, status="active", custody_status="available")
    pg_session.add(card)
    await pg_session.flush()
    card_id, co_id, archive_id, branch_id = card.id, requester.id, archivist.id, branch_user.id
    workflow = PostgreSQLCardWriteoffRequests(pg_session)
    for actor, reason in [(branch_id, "lost"), (co_id, "invalid")]:
        with pytest.raises(CardWriteoffError):
            await workflow.submit(actor_id=actor, card_id=card_id, reason_code=reason)
    first = await workflow.submit(actor_id=co_id, card_id=card_id, reason_code="other")
    with pytest.raises(CardWriteoffError):
        await workflow.submit(actor_id=co_id, card_id=card_id, reason_code="lost")
    with pytest.raises(CardWriteoffError):
        await workflow.cancel(request_id=first, actor_id=archive_id, role="archive", reason="Ошибка")
    await workflow.cancel(request_id=first, actor_id=co_id, role="central_office", reason="Ошибка")
    second = await workflow.submit(actor_id=co_id, card_id=card_id, reason_code="lost")
    assert first != second
    with pytest.raises(CardWriteoffError):
        await workflow.start_processing(request_id=second, actor_id=co_id)
    await workflow.start_processing(request_id=second, actor_id=archive_id)
    with pytest.raises(CardWriteoffError):
        await workflow.cancel(request_id=second, actor_id=co_id, role="central_office", reason="Ошибка")
    with pytest.raises(CardWriteoffError):
        await workflow.cancel(request_id=second, actor_id=archive_id, role="archive", reason=" ")
    await workflow.cancel(request_id=second, actor_id=archive_id, role="archive", reason="Ошибка")
    row = (await pg_session.execute(text("""
        SELECT status, processing_by, resolved_by, resolution_comment
        FROM card_writeoff_requests WHERE id=:id
    """), {"id": second})).one()
    assert tuple(row) == ("cancelled", archive_id, archive_id, "Ошибка")
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM domain_events
        WHERE aggregate_type='card_writeoff_request' AND aggregate_id=:id
    """), {"id": second}) == 3
    await pg_session.refresh(card)
    assert card.status == "active" and card.custody_status == "available"
    assert card.current_location_id == central.id and card.current_shipment_id is None
