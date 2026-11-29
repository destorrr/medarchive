"""Shared reservation checks for ordinary movement and grouped P09 commands."""
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def has_grouped_reservation(session: AsyncSession, card_id: UUID,
                                  request_id: UUID | None = None) -> bool:
    return bool(await session.scalar(text("""
        SELECT EXISTS (
            SELECT 1 FROM archive_request_items
            WHERE card_id=:card AND reservation_active
            AND request_id IS DISTINCT FROM CAST(:request AS uuid)
        )
    """), {"card": card_id, "request": request_id}))


async def box_has_grouped_reservation(session: AsyncSession, box_id: UUID) -> bool:
    # Lock current member cards before checking, using the same card lock
    # as grouped reservation creation.
    await session.execute(text("""
        SELECT c.id FROM cards c JOIN box_card_memberships m ON m.card_id=c.id
        JOIN box_cycles bc ON bc.id=m.box_cycle_id
        WHERE bc.box_id=:box AND bc.ended_at IS NULL AND m.removed_at IS NULL
        ORDER BY c.id FOR UPDATE OF c
    """), {"box": box_id})
    return bool(await session.scalar(text("""
        SELECT EXISTS (
            SELECT 1 FROM archive_request_items i
            JOIN box_card_memberships m ON m.card_id=i.card_id
            JOIN box_cycles bc ON bc.id=m.box_cycle_id
            WHERE bc.box_id=:box AND bc.ended_at IS NULL
            AND m.removed_at IS NULL AND i.reservation_active
        )
    """), {"box": box_id}))


async def has_writeoff_request(session: AsyncSession, card_id: UUID) -> bool:
    """Caller holds the card lock, shared with writeoff submission."""
    return bool(await session.scalar(text("""
        SELECT EXISTS (SELECT 1 FROM card_writeoff_requests
            WHERE card_id=:card AND status IN ('submitted','processing'))
    """), {"card": card_id}))
