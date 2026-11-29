"""Read ordinary box manifests without duplicating shipment card rows."""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import (
    Box, BoxCardMembership, BoxCycle, Card, DomainEvent, Shipment, ShipmentBox, ShipmentCard,
)


async def manifest_cards(session: AsyncSession, shipment: Shipment):
    """Return (box_id, Card) pairs, preserving the handed-over composition.

    The handover events record the card/box association before later repacking.
    Drafts use the current membership; historical shipments never use today's
    box contents as evidence of past cargo.
    """
    legacy = (await session.execute(
        select(ShipmentCard.box_id, Card).join(Card, Card.id == ShipmentCard.card_id)
        .where(ShipmentCard.shipment_id == shipment.id).order_by(Card.card_number)
    )).all()
    if legacy:
        return legacy
    if shipment.handed_over_at is None:
        return (await session.execute(
            select(BoxCycle.box_id, Card)
            .join(BoxCardMembership, BoxCardMembership.card_id == Card.id)
            .join(BoxCycle, BoxCycle.id == BoxCardMembership.box_cycle_id)
            .join(ShipmentBox, ShipmentBox.box_id == BoxCycle.box_id)
            .where(ShipmentBox.shipment_id == shipment.id,
                   BoxCycle.ended_at.is_(None), BoxCardMembership.removed_at.is_(None))
            .order_by(Card.card_number)
        )).all()
    events = (await session.execute(
        select(DomainEvent.aggregate_id, DomainEvent.payload)
        .where(DomainEvent.aggregate_type == "card",
               DomainEvent.event_type == "card.shipment_handed_over",
               DomainEvent.payload["shipment_id"].astext == str(shipment.id))
    )).all()
    from uuid import UUID
    pairs = {card_id: UUID(payload["box_id"]) for card_id, payload in events
             if payload and payload.get("box_id")}
    if not pairs:
        return []
    cards = (await session.scalars(select(Card).where(Card.id.in_(pairs))
                                  .order_by(Card.card_number))).all()
    return [(pairs[card.id], card) for card in cards]
