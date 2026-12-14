"""End-to-end branch -> archive -> Central Office -> archive HTTP workflow."""

import json
import os
import uuid
from datetime import date
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import (
    ArchiveRequest,
    ArchiveShelf,
    Box,
    BoxPlacement,
    BoxCardMembership,
    BoxCycle,
    Branch,
    Card,
    Courier,
    Location,
    Shipment,
    ShipmentBox,
    ShipmentCard,
    User,
)
from medarchive.config import Config
from medarchive.dependencies import get_auth, get_pg_database, get_pg_session
from medarchive.main import create_app


DATABASE_URL = os.getenv("MEDARCHIVE_DATABASE_URL")


@pytest.mark.asyncio
async def test_card_moves_branch_archive_central_archive_through_http_routes():
    if not DATABASE_URL:
        pytest.skip("MEDARCHIVE_DATABASE_URL is not configured")

    app = create_app(
        Config(
            database_url=DATABASE_URL,
            postgres_enabled=True,
            auth_backend="postgresql",
            secret_key="postgres-full-logistics-cycle-secret",
        )
    )
    database = await get_pg_database()
    connection = await database.engine.connect()
    outer_transaction = await connection.begin()
    session = AsyncSession(
        bind=connection,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    async def session_override():
        yield session

    app.dependency_overrides[get_pg_session] = session_override

    branch = Branch(
        id=uuid.uuid4(),
        code=f"FL-{uuid.uuid4().hex[:10]}",
        name="Full Flow Origin Branch",
        is_active=True,
    )
    branch_location = Location(
        id=uuid.uuid4(), kind="branch", branch_id=branch.id,
        name="Full Flow Branch", is_active=True,
    )
    archive_location = Location(
        id=uuid.uuid4(), kind="archive", branch_id=None,
        name="Full Flow Archive", is_active=True,
    )
    archive_shelf = ArchiveShelf(
        id=uuid.uuid4(), section_name="A", shelf_name=f"FLOW-{uuid.uuid4().hex[:6]}",
        qr_code=f"SHELF-{uuid.uuid4().hex[:10]}", is_active=True,
    )
    central_location = Location(
        id=uuid.uuid4(), kind="central_office", branch_id=None,
        name="Full Flow Central Office", is_active=True,
    )
    branch_actor = User(
        id=uuid.uuid4(), username=f"branch-flow-{uuid.uuid4().hex[:10]}",
        password_hash="test-only-hash", full_name="Branch Flow Operator",
        role="branch", branch_id=branch.id, is_active=True,
    )
    archive_actor = User(
        id=uuid.uuid4(), username=f"archive-flow-{uuid.uuid4().hex[:10]}",
        password_hash="test-only-hash", full_name="Archive Flow Operator",
        role="archive", branch_id=None, is_active=True,
    )
    central_actor = User(
        id=uuid.uuid4(), username=f"central-flow-{uuid.uuid4().hex[:10]}",
        password_hash="test-only-hash", full_name="Central Flow Operator",
        role="central_office", branch_id=None, is_active=True,
    )
    courier = Courier(
        id=uuid.uuid4(), full_name="Full Flow Courier", is_active=True
    )
    card_number = f"FLOW-{uuid.uuid4().hex[:10]}"
    qr_payload = json.dumps({
        "version": 1,
        "card_number": card_number,
        "full_name": "Full Flow Test Patient",
        "birth_date": "1981-06-07",
        "phone": "+70000000000",
    }, ensure_ascii=False)
    second_card_number = f"FLOW-SECOND-{uuid.uuid4().hex[:10]}"
    second_qr_payload = json.dumps({
        "version": 1,
        "card_number": second_card_number,
        "full_name": "Second Full Flow Test Patient",
        "birth_date": "1982-08-09",
        "phone": "+70000000001",
    }, ensure_ascii=False)

    try:
        async with session.begin():
            session.add_all([
                branch, branch_location, archive_location, central_location,
                archive_shelf, branch_actor, archive_actor, central_actor, courier,
            ])

        branch_token = get_auth().create_session_token(branch_actor)
        archive_token = get_auth().create_session_token(archive_actor)
        central_token = get_auth().create_session_token(central_actor)
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Verify the branch operator's complete working surface before mutations.
            client.cookies.set("session", branch_token)
            for path in ("/dashboard", "/packing", "/transfer", "/search", "/history"):
                page = await client.get(path)
                assert page.status_code == 200, (path, page.text[:500])

            # The branch creates a transport box and registers the card from its QR.
            client.cookies.set("session", branch_token)
            created_box = await client.post("/packing/new-box")
            assert created_box.status_code == 303
            branch_box_id = uuid.UUID(
                parse_qs(urlparse(created_box.headers["location"]).query)["box_id"][0]
            )
            client.cookies.set("session", branch_token)
            label = await client.get(f"/boxes/{branch_box_id}/label")
            assert label.status_code == 200
            assert "Маркировка" in label.text
            assert 'class="mark"' in label.text
            assert "MEDARCHIVE:BOX:" not in label.text and "<img" not in label.text
            assert "Full Flow Test Patient" not in label.text
            client.cookies.set("session", branch_token)
            scanned = await client.post(
                "/packing/scan-card",
                data={"box_id": str(branch_box_id), "qr_payload": qr_payload},
            )
            assert scanned.status_code == 303
            assert parse_qs(urlparse(scanned.headers["location"]).query)["box_id"] == [str(branch_box_id)]
            card = await session.scalar(
                select(Card).where(Card.card_number == card_number)
            )
            assert card is not None
            card_id = card.id

            client.cookies.set("session", branch_token)
            second_scanned = await client.post(
                "/packing/scan-card",
                data={"box_id": str(branch_box_id), "qr_payload": second_qr_payload},
            )
            assert second_scanned.status_code == 303
            assert parse_qs(urlparse(second_scanned.headers["location"]).query)["box_id"] == [str(branch_box_id)]
            second_card = await session.scalar(
                select(Card).where(Card.card_number == second_card_number)
            )
            assert second_card is not None
            second_card_id = second_card.id

            extra_box = await client.post("/packing/new-box")
            assert extra_box.status_code == 303
            extra_box_id = uuid.UUID(parse_qs(urlparse(extra_box.headers["location"]).query)["box_id"][0])
            extra_payload = json.dumps({"version": 1, "card_number": f"EXTRA-{uuid.uuid4().hex[:10]}",
                                        "full_name": "Extra Test Patient", "birth_date": "1980-01-01"})
            assert (await client.post("/packing/scan-card", data={
                "box_id": str(extra_box_id), "qr_payload": extra_payload,
            })).status_code == 303

            client.cookies.set("session", branch_token)
            observed_response = await client.post("/packing/new-box")
            assert observed_response.status_code == 303
            observed_id = uuid.UUID(parse_qs(urlparse(observed_response.headers["location"]).query)["box_id"][0])
            observed_number = await session.scalar(select(Box.box_number).where(Box.id == observed_id))
            assert observed_number
            invalid_dispatch = await client.post(
                "/transfer/confirm",
                data={
                    "box_id": str(branch_box_id),
                    "to_location_id": str(central_location.id),
                    "courier_id": str(courier.id),
                },
            )
            assert invalid_dispatch.status_code == 422
            for obj in (branch_location, central_location, archive_location, courier, archive_actor, central_actor, archive_shelf):
                await session.refresh(obj)
            assert await session.scalar(select(Shipment.id).where(
                Shipment.from_location_id == branch_location.id,
                Shipment.to_location_id == central_location.id,
            )) is None
            client.cookies.set("session", branch_token)
            branch_dispatch = await client.post(
                "/transfer/draft",
                data={
                    "box_id": [str(branch_box_id), str(extra_box_id)],
                    "to_location_id": str(archive_location.id),
                    "courier_id": str(courier.id),
                },
            )
            assert branch_dispatch.status_code == 303
            branch_shipment = await session.scalar(
                select(Shipment).where(
                    Shipment.from_location_id == branch_location.id,
                    Shipment.to_location_id == archive_location.id,
                )
            )
            assert branch_shipment is not None
            assert branch_shipment.status == "draft"
            assert (await client.get("/transfer")).status_code == 200
            edited = await client.post(
                f"/transfer/draft/{branch_shipment.id}/edit",
                data={"box_id": [str(branch_box_id), str(extra_box_id)], "courier_id": str(courier.id)},
            )
            assert edited.status_code == 303
            handover = await client.post(f"/transfer/draft/{branch_shipment.id}/handover")
            assert handover.status_code == 303
            await session.refresh(branch_shipment)
            assert branch_shipment.status == "in_transit"

            client.cookies.set("session", archive_token)
            for path in ("/dashboard", "/receive", "/placement", "/requests", "/history"):
                page = await client.get(path)
                assert page.status_code == 200, (path, page.text[:500])
            client.cookies.set("session", archive_token)
            archive_incoming = await client.get("/receive")
            assert archive_incoming.status_code == 200
            assert f'href="/receive?selected_shipment={branch_shipment.id}"' in archive_incoming.text
            detail = await client.get("/receive", params={"selected_shipment": str(branch_shipment.id)})
            assert detail.status_code == 200
            assert "Коробки в отправлении" in detail.text
            assert f'name="box_id" value="{branch_box_id}"' in detail.text
            assert "Открыть состав отправления" not in detail.text
            assert card_number not in detail.text
            client.cookies.set("session", archive_token)
            archive_receipt = await client.post(
                "/receive/box",
                data={"shipment_id": str(branch_shipment.id), "box_id": str(branch_box_id)},
            )
            assert archive_receipt.status_code == 303
            await session.refresh(branch_shipment)
            assert branch_shipment.status == "in_transit"
            pending_box = await session.get(Box, extra_box_id)
            assert pending_box.current_shipment_id == branch_shipment.id
            missing = await client.post("/receive/discrepancy", data={
                "shipment_id": str(branch_shipment.id), "box_id": str(extra_box_id),
                "kind": "missing_box",
            })
            assert missing.status_code == 303
            unknown_extra = await client.post("/receive/discrepancy", data={
                "shipment_id": str(branch_shipment.id), "kind": "extra_box", "box_number": "",
            })
            assert unknown_extra.status_code == 200
            assert "Укажите номер коробки вне состава отправления" in unknown_extra.text
            assert (await session.execute(text(
                "SELECT count(*) FROM shipment_discrepancies WHERE shipment_id = :sid AND kind = 'extra_box'"
            ), {"sid": branch_shipment.id})).scalar_one() == 0
            recorded_extra = await client.post("/receive/discrepancy", data={
                "shipment_id": str(branch_shipment.id), "kind": "extra_box", "box_number": observed_number,
            })
            assert recorded_extra.status_code == 303
            assert (await session.execute(text(
                "SELECT count(*) FROM shipment_discrepancies WHERE shipment_id = :sid AND kind = 'extra_box' AND observed_box_id = :observed"
            ), {"sid": branch_shipment.id, "observed": observed_id})).scalar_one() == 1
            assert (await session.execute(text(
                "SELECT count(*) FROM shipment_discrepancies WHERE shipment_id = :sid AND kind = 'missing_box'"
            ), {"sid": branch_shipment.id})).scalar_one() == 1
            assert (await client.get("/receive")).status_code == 200
            blocked = await client.post("/receive/box", data={"shipment_id": str(branch_shipment.id), "box_id": str(extra_box_id)})
            assert blocked.status_code == 200
            assert "Сначала снимите отметку" in blocked.text
            await session.refresh(archive_shelf)
            await session.refresh(archive_actor)
            discrepancies = (await session.execute(text("""
                SELECT id FROM shipment_discrepancies WHERE shipment_id = :sid ORDER BY kind
            """), {"sid": branch_shipment.id})).scalars().all()
            assert len(discrepancies) == 2
            for discrepancy_id in discrepancies:
                resolved = await client.post("/receive/discrepancy/resolve", data={
                    "shipment_id": str(branch_shipment.id), "discrepancy_id": str(discrepancy_id),
                })
                assert resolved.status_code == 303
                await session.refresh(branch_shipment)
                assert branch_shipment.status == "in_transit"
            assert (await client.post("/receive/box", data={"shipment_id": str(branch_shipment.id), "box_id": str(extra_box_id)})).status_code == 303
            await session.refresh(branch_shipment)
            assert branch_shipment.status == "received"
            await session.refresh(card)
            branch_box = await session.get(Box, branch_box_id)
            await session.refresh(second_card)
            assert card.current_location_id == archive_location.id
            assert card.current_shipment_id is None
            assert second_card.current_location_id == archive_location.id
            assert second_card.current_shipment_id is None
            assert branch_box is not None
            assert branch_box.current_location_id == archive_location.id
            branch_box_members = list((await session.scalars(
                select(BoxCardMembership).where(
                    BoxCardMembership.box_cycle_id.in_(
                        select(BoxCycle.id).where(BoxCycle.box_id == branch_box_id)
                    ),
                    BoxCardMembership.removed_at.is_(None),
                )
            )).all())
            assert {membership.card_id for membership in branch_box_members} == {
                card_id, second_card_id,
            }

            # The archive extracts both requested cards before unboxed fulfillment.
            client.cookies.set("session", archive_token)
            extracted = await client.post(
                "/placement/remove-card-from-box",
                data={"box_id": str(branch_box_id), "card_id": str(card_id)},
            )
            assert extracted.status_code == 303
            client.cookies.set("session", archive_token)
            second_extracted = await client.post(
                "/placement/remove-card-from-box",
                data={"box_id": str(branch_box_id), "card_id": str(second_card_id)},
            )
            assert second_extracted.status_code == 303
            for extracted_card_id in (card_id, second_card_id):
                active_membership = await session.scalar(
                    select(BoxCardMembership).where(
                        BoxCardMembership.card_id == extracted_card_id,
                        BoxCardMembership.removed_at.is_(None),
                    )
                )
                assert active_membership is None

            client.cookies.set("session", central_token)
            for path in (
                "/dashboard", "/requests/new", "/central/receive",
                "/central/packing", "/central/transfer", "/central/custody", "/history",
            ):
                page = await client.get(path)
                assert page.status_code == 200, (path, page.text[:500])
            client.cookies.set("session", central_token)
            search = await client.get(
                "/requests/new",
                params={"query": card_number},
            )
            assert search.status_code == 200
            client.cookies.set("session", central_token)
            request_created = await client.post(
                "/requests/create",
                data={"card_ids": [str(card_id), str(second_card_id)]},
            )
            assert request_created.status_code == 303

            client.cookies.set("session", archive_token)
            fulfilled = await client.post(
                "/requests/fulfill",
                data={
                    "card_ids": [str(card_id), str(second_card_id)],
                    "courier_id": str(courier.id),
                },
            )
            assert fulfilled.status_code == 303
            archive_requests = list((await session.scalars(
                select(ArchiveRequest).where(
                    ArchiveRequest.card_id.in_([card_id, second_card_id])
                )
            )).all())
            assert len(archive_requests) == 2
            assert all(request.status == "in_progress" for request in archive_requests)
            assert all(request.fulfilled_by == archive_actor.id for request in archive_requests)
            archive_request = next(request for request in archive_requests if request.card_id == card_id)
            second_archive_request = next(
                request for request in archive_requests if request.card_id == second_card_id
            )
            assert archive_request.fulfillment_shipment_id == second_archive_request.fulfillment_shipment_id
            archive_to_central = await session.get(
                Shipment, archive_request.fulfillment_shipment_id
            )
            assert archive_to_central is not None
            assert archive_to_central.status == "in_transit"
            assert archive_to_central.from_location_id == archive_location.id
            assert archive_to_central.to_location_id == central_location.id
            assert await session.scalar(
                select(ShipmentBox.box_id).where(
                    ShipmentBox.shipment_id == archive_to_central.id
                )
            ) is None
            unboxed_manifest = list((await session.scalars(
                select(ShipmentCard).where(
                    ShipmentCard.shipment_id == archive_to_central.id,
                )
            )).all())
            assert {item.card_id for item in unboxed_manifest} == {card_id, second_card_id}
            assert all(item.box_id is None for item in unboxed_manifest)

            client.cookies.set("session", central_token)
            central_receipt = await client.post(
                "/central/receive/confirm",
                data={
                    "shipment_id": str(archive_to_central.id),
                    "confirmed": "true",
                },
            )
            assert central_receipt.status_code == 303
            await session.refresh(card)
            await session.refresh(second_card)
            for request in archive_requests:
                await session.refresh(request)
            assert card.current_location_id == central_location.id
            assert card.current_shipment_id is None
            assert second_card.current_location_id == central_location.id
            assert second_card.current_shipment_id is None
            assert all(request.status == "completed" for request in archive_requests)

            # Central Office packs both cards into its own box and returns that box to the archive.
            client.cookies.set("session", central_token)
            central_box_response = await client.post(
                "/central/packing/new-box",
                data={"card_ids": [str(card_id), str(second_card_id)]},
            )
            assert central_box_response.status_code == 303
            central_box = await session.scalar(
                select(Box).where(
                    Box.current_location_id == central_location.id,
                    Box.created_by == central_actor.id,
                )
            )
            assert central_box is not None
            central_box_id = central_box.id
            central_box_memberships = list((await session.scalars(
                select(BoxCardMembership).where(
                    BoxCardMembership.card_id.in_([card_id, second_card_id]),
                    BoxCardMembership.removed_at.is_(None),
                )
            )).all())
            assert {membership.card_id for membership in central_box_memberships} == {
                card_id, second_card_id,
            }
            cycle_ids = {membership.box_cycle_id for membership in central_box_memberships}
            assert len(cycle_ids) == 1
            cycle = await session.get(BoxCycle, next(iter(cycle_ids)))
            assert cycle is not None and cycle.box_id == central_box_id and cycle.ended_at is None

            client.cookies.set("session", central_token)
            central_dispatch = await client.post(
                "/central/transfer/draft",
                data={
                    "box_id": str(central_box_id),
                    "to_location_id": str(archive_location.id),
                    "courier_id": str(courier.id),
                    "card_ids": [],
                },
            )
            assert central_dispatch.status_code == 303
            central_to_archive = await session.scalar(
                select(Shipment).where(
                    Shipment.from_location_id == central_location.id,
                    Shipment.to_location_id == archive_location.id,
                    Shipment.status == "draft",
                )
            )
            assert central_to_archive is not None
            assert (await client.post(f"/central/transfer/draft/{central_to_archive.id}/edit", data={"box_id": str(central_box_id), "courier_id": str(courier.id)})).status_code == 303
            assert (await client.post(f"/central/transfer/draft/{central_to_archive.id}/handover")).status_code == 303
            assert await session.scalar(
                select(ShipmentBox.box_id).where(
                    ShipmentBox.shipment_id == central_to_archive.id
                )
            ) == central_box_id

            client.cookies.set("session", archive_token)
            archive_final_receipt = await client.post(
                "/receive/box",
                data={
                    "shipment_id": str(central_to_archive.id),
                    "box_id": str(central_box_id),
                },
            )
            assert archive_final_receipt.status_code == 303
            original_id = (await session.execute(text("""
                SELECT id FROM domain_events WHERE aggregate_id = :sid
                AND event_type = 'shipment.box_received'
            """), {"sid": central_to_archive.id})).scalar_one()
            corrected = await client.post(f"/shipments/{central_to_archive.id}/correct-receipt", data={
                "box_id": str(central_box_id), "original_event_id": str(original_id),
                "reason_code": "erroneous_confirmation",
            })
            assert corrected.status_code == 303
            assert "message=" in corrected.headers["location"]
            assert (await session.execute(text("""
                SELECT count(*) FROM domain_events WHERE correction_of_event_id = :original
                AND event_type = 'shipment.box_receipt_corrected'
            """), {"original": original_id})).scalar_one() == 1


            reconfirmed = await client.post(f"/shipments/{central_to_archive.id}/reconfirm-receipt", data={
                "box_id": str(central_box_id),
            })
            assert reconfirmed.status_code == 303
            assert "message=" in reconfirmed.headers["location"]
            assert (await session.execute(text("""
                SELECT count(*) FROM domain_events WHERE aggregate_id = :sid
                AND event_type = 'shipment.box_received'
            """), {"sid": central_to_archive.id})).scalar_one() == 2

            # Archive stores the received Central Office box on its own shelf.
            # The transport box was created and dispatched by Central Office;
            # archive only performs receipt and placement.
            client.cookies.set("session", archive_token)
            placed = await client.post(
                "/placement/box",
                data={
                    "box_id": str(central_box_id),
                    "shelf_id": str(archive_shelf.id),
                },
            )
            assert placed.status_code == 303
            active_placement = await session.scalar(
                select(BoxPlacement).where(
                    BoxPlacement.box_id == central_box_id,
                    BoxPlacement.removed_at.is_(None),
                )
            )
            assert active_placement is not None
            assert active_placement.shelf_id == archive_shelf.id
            assert active_placement.placed_by == archive_actor.id
            other_shelf = ArchiveShelf(section_name="I06 test", shelf_name=uuid.uuid4().hex[:10], is_active=True)
            session.add(other_shelf)
            await session.flush()
            moved = await client.post("/placement/move-box", data={
                "box_id": str(central_box_id), "shelf_id": str(other_shelf.id),
            })
            assert moved.status_code == 303
            await session.refresh(active_placement)
            assert active_placement.removed_at is not None
            assert await session.scalar(select(BoxPlacement.shelf_id).where(
                BoxPlacement.box_id == central_box_id, BoxPlacement.removed_at.is_(None)
            )) == other_shelf.id

            # A mixed valid/invalid batch must leave the empty branch box unplaced.
            invalid_batch = await client.post("/placement/batch-boxes", data={
                "box_ids": [str(branch_box_id), str(central_box_id)],
                "shelf_id": str(archive_shelf.id), "operation": "place",
            })
            assert invalid_batch.status_code == 200
            await session.refresh(archive_shelf)
            await session.refresh(other_shelf)
            assert await session.scalar(select(BoxPlacement.id).where(
                BoxPlacement.box_id == branch_box_id, BoxPlacement.removed_at.is_(None)
            )) is None
            assert (await client.post("/placement/batch-boxes", data={
                "box_ids": [str(branch_box_id)], "shelf_id": str(other_shelf.id),
                "operation": "place",
            })).status_code == 303
            assert (await client.post("/placement/batch-boxes", data={
                "box_ids": [str(branch_box_id), str(central_box_id)],
                "shelf_id": str(archive_shelf.id), "operation": "move",
            })).status_code == 303
            for selected_id in (branch_box_id, central_box_id):
                assert await session.scalar(select(BoxPlacement.shelf_id).where(
                    BoxPlacement.box_id == selected_id, BoxPlacement.removed_at.is_(None)
                )) == archive_shelf.id


        await session.refresh(card)
        await session.refresh(second_card)
        await session.refresh(central_box)
        await session.refresh(cycle)
        await session.refresh(central_to_archive)
        await session.refresh(branch_box)
        await session.refresh(branch_shipment)
        await session.refresh(archive_to_central)
        await session.refresh(archive_location)
        await session.refresh(central_actor)
        assert card.current_location_id == archive_location.id
        assert card.current_shipment_id is None
        assert second_card.current_location_id == archive_location.id
        assert second_card.current_shipment_id is None
        assert central_box.current_location_id == archive_location.id
        assert central_box.current_shipment_id is None
        final_memberships = list((await session.scalars(
            select(BoxCardMembership).where(
                BoxCardMembership.card_id.in_([card_id, second_card_id]),
                BoxCardMembership.removed_at.is_(None),
            )
        )).all())
        assert {membership.card_id for membership in final_memberships} == {
            card_id, second_card_id,
        }
        assert {membership.box_cycle_id for membership in final_memberships} == {cycle.id}
        final_manifest_cards = list((await session.scalars(
            select(ShipmentCard).where(ShipmentCard.shipment_id == central_to_archive.id)
        )).all())
        assert {item.card_id for item in final_manifest_cards} == {card_id, second_card_id}
        assert all(item.box_id == central_box_id for item in final_manifest_cards)
        assert branch_box.current_location_id == archive_location.id
        assert branch_box.current_shipment_id is None
        assert not (await session.scalars(
            select(BoxCardMembership).where(
                BoxCardMembership.box_cycle_id.in_(
                    select(BoxCycle.id).where(BoxCycle.box_id == branch_box_id)
                ),
                BoxCardMembership.removed_at.is_(None),
            )
        )).all()
        assert central_box.created_by == central_actor.id
        assert (await session.get(Shipment, branch_shipment.id)).status == "received"
        assert (await session.get(Shipment, archive_to_central.id)).status == "received"
        assert (await session.get(Shipment, central_to_archive.id)).status == "received"

        # Repack into the empty, already placed branch box without changing placements.
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            client.cookies.set("session", archive_token)
            placement_ids = set((await session.scalars(select(BoxPlacement.id).where(
                BoxPlacement.box_id.in_([branch_box_id, central_box_id]),
                BoxPlacement.removed_at.is_(None),
            ))).all())
            response = await client.post("/placement/repack", data={
                "source_box_id": str(central_box_id), "target_box_id": str(branch_box_id),
                "card_ids": [str(card_id), str(second_card_id)],
            })
            assert response.status_code == 303, response.text
            await session.refresh(cycle)
            assert cycle.ended_at is not None
            target_cycle = await session.scalar(select(BoxCycle).where(
                BoxCycle.box_id == branch_box_id, BoxCycle.ended_at.is_(None)
            ))
            assert target_cycle is not None and target_cycle.cycle_number == 2
            assert set((await session.scalars(select(BoxCardMembership.card_id).where(
                BoxCardMembership.box_cycle_id == target_cycle.id,
                BoxCardMembership.removed_at.is_(None),
            ))).all()) == {card_id, second_card_id}
            assert set((await session.scalars(select(BoxPlacement.id).where(
                BoxPlacement.box_id.in_([branch_box_id, central_box_id]),
                BoxPlacement.removed_at.is_(None),
            ))).all()) == placement_ids
            # The source is empty after repacking; unplace, then write off.
            assert (await client.post("/placement/remove-box", data={
                "box_id": str(central_box_id),
            })).status_code == 303
            assert await session.scalar(select(BoxPlacement.id).where(
                BoxPlacement.box_id == central_box_id, BoxPlacement.removed_at.is_(None)
            )) is None
            assert (await client.post("/placement/write-off-box", data={
                "box_id": str(central_box_id),
            })).status_code == 303
            await session.refresh(central_box)
            assert central_box.status == "written_off"
    finally:
        app.dependency_overrides.clear()
        await session.rollback()
        await outer_transaction.rollback()
        await session.close()
        await connection.close()
        await database.close()
