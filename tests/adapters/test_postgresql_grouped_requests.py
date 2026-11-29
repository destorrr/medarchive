"""Target grouped draft commands, exercised on the existing cutover rehearsal."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text

from medarchive.adapters.postgresql.models import Card
from medarchive.adapters.postgresql.target_grouped_cutover import rehearse_grouped_request_constraints
from medarchive.services.postgresql_grouped_requests import GroupedRequestError, PostgreSQLGroupedRequests
from tests.adapters.test_postgresql_shipment_workflow import pg_session, seed_locations


@pytest.mark.asyncio
async def test_grouped_draft_edit_and_submit(pg_session):
    connection = await pg_session.connection()
    await rehearse_grouped_request_constraints(connection)
    branch, _, archive, _, _, archivist, requester, _ = await seed_locations(pg_session)
    cards = [Card(card_number=uuid4().hex, full_name="Synthetic patient",
                  date_of_birth=date(1980, 1, 1), origin_branch_id=branch.id,
                  current_location_id=archive.id, status="active") for _ in range(2)]
    pg_session.add_all(cards)
    await pg_session.flush()
    ids = [card.id for card in cards]
    workflow = PostgreSQLGroupedRequests(pg_session)
    with pytest.raises(GroupedRequestError):
        await workflow.create_draft(actor_id=archivist.id, card_ids=ids)
    parent = await workflow.create_draft(actor_id=requester.id, card_ids=ids)
    with pytest.raises(GroupedRequestError):
        await workflow.create_draft(actor_id=requester.id, card_ids=ids)
    await workflow.edit_draft(request_id=parent, actor_id=requester.id, card_ids=ids[:1])
    await workflow.edit_draft(request_id=parent, actor_id=requester.id, card_ids=ids)
    await workflow.submit(request_id=parent, actor_id=requester.id)
    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert await pg_session.scalar(text("SELECT status FROM archive_requests WHERE id=:id"),
                                   {"id": parent}) == "submitted"
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM archive_request_items WHERE request_id=:id AND reservation_active
    """), {"id": parent}) == 2
    assert await pg_session.scalar(text("""
        SELECT count(*) FROM archive_request_items WHERE request_id=:id AND status='removed_by_central_office'
    """), {"id": parent}) == 1
    with pytest.raises(GroupedRequestError):
        await workflow.edit_draft(request_id=parent, actor_id=requester.id, card_ids=ids[:1])
