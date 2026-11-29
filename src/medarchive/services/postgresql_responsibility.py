"""Current accounting responsibility derived from authoritative transport pointers.

Draft assignment does not change responsibility. Handover puts the object
under the shipment courier; confirmed receipt replaces the transit pointer
with the receiving location. External custody keeps the CO accounting location.
The caller must establish read scope before requesting these objects.
"""
from dataclasses import dataclass
from uuid import UUID
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import Box, Card, Courier, DomainEvent, Location, Shipment


@dataclass(frozen=True, slots=True)
class CurrentResponsibility:
    subject_kind: Literal["location", "courier"]
    subject_id: UUID
    subject_name: str


async def current_responsibilities(
    session: AsyncSession, model: type[Card] | type[Box], object_ids: list[UUID],
) -> dict[UUID, CurrentResponsibility]:
    if model not in (Card, Box):
        raise ValueError("Unsupported responsibility object")
    if not object_ids:
        return {}
    rows = (await session.execute(
        select(model.id, model.current_location_id, model.current_shipment_id,
               Location.name, Shipment.courier_id, Courier.full_name)
        .select_from(model)
        .outerjoin(Location, Location.id == model.current_location_id)
        .outerjoin(Shipment, Shipment.id == model.current_shipment_id)
        .outerjoin(Courier, Courier.id == Shipment.courier_id)
        .where(model.id.in_(object_ids))
    )).all()
    shipment_ids = {row[2] for row in rows if row[2] is not None}
    snapshots = {}
    if shipment_ids:
        events = (await session.execute(
            select(DomainEvent.aggregate_id, DomainEvent.payload)
            .where(DomainEvent.aggregate_type == "shipment",
                   DomainEvent.event_type == "shipment.handed_over",
                   DomainEvent.aggregate_id.in_(shipment_ids))
            .order_by(DomainEvent.occurred_at, DomainEvent.id)
        )).all()
        for shipment_id, payload in events:
            name = (payload or {}).get("courier_full_name") or (payload or {}).get("courier_name")
            if name:
                snapshots[shipment_id] = name
    result = {}
    for oid, location_id, shipment_id, location_name, courier_id, courier_name in rows:
        if shipment_id is not None and courier_id is not None and location_id is None:
            result[oid] = CurrentResponsibility("courier", courier_id,
                                               snapshots.get(shipment_id, courier_name))
        elif location_id is not None and shipment_id is None:
            result[oid] = CurrentResponsibility("location", location_id, location_name)
        else:
            raise ValueError("Inconsistent current transport responsibility")
    return result
