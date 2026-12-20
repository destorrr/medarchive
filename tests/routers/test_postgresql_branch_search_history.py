"""Location-scoped PostgreSQL search and history access for branch users."""

import os
import uuid
from datetime import date

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import Branch, Card, DomainEvent, Location, User
from medarchive.config import Config
from medarchive.dependencies import get_auth, get_pg_database, get_pg_session
from medarchive.main import create_app


DATABASE_URL = os.getenv("MEDARCHIVE_DATABASE_URL")


@pytest.mark.asyncio
async def test_postgresql_branch_search_and_history_are_limited_to_own_location():
    if not DATABASE_URL:
        pytest.skip("MEDARCHIVE_DATABASE_URL is not configured")

    app = create_app(Config(
        database_url=DATABASE_URL,
        postgres_enabled=True,
        auth_backend="postgresql",
        secret_key="postgres-branch-search-history-secret",
    ))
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

    branch_id, other_branch_id = uuid.uuid4(), uuid.uuid4()
    actor = User(
        id=uuid.uuid4(),
        username=f"branch-search-{uuid.uuid4().hex[:12]}",
        password_hash="test-only-hash",
        full_name="Branch Search Actor",
        role="branch",
        branch_id=branch_id,
        is_active=True,
    )
    branch = Branch(id=branch_id, code=f"BS-{uuid.uuid4().hex[:8]}", name="Scoped Branch")
    other_branch = Branch(
        id=other_branch_id, code=f"BO-{uuid.uuid4().hex[:8]}", name="Other Branch"
    )
    branch_location = Location(
        id=uuid.uuid4(), kind="branch", branch_id=branch_id,
        name="Scoped Branch", is_active=True,
    )
    other_location = Location(
        id=uuid.uuid4(), kind="branch", branch_id=other_branch_id,
        name="Other Branch", is_active=True,
    )
    archive_location = Location(
        id=uuid.uuid4(), kind="archive", branch_id=None,
        name="Central Archive", is_active=True,
    )
    own_card = Card(
        id=uuid.uuid4(), card_number=f"BS-CARD-{uuid.uuid4().hex[:8]}",
        full_name="Семёнов Иван", date_of_birth=date(1980, 1, 2), phone="+70000000001",
        origin_branch_id=branch_id, current_location_id=branch_location.id,
    )
    other_card = Card(
        id=uuid.uuid4(), card_number=f"BO-CARD-{uuid.uuid4().hex[:8]}",
        full_name="Семёнов Скрытый", date_of_birth=date(1981, 2, 3),
        origin_branch_id=other_branch_id, current_location_id=other_location.id,
    )
    archived_own_card = Card(
        id=uuid.uuid4(), card_number=f"BS-ARCH-{uuid.uuid4().hex[:8]}",
        full_name="Archived Scoped Patient", date_of_birth=date(1983, 4, 5),
        origin_branch_id=branch_id, current_location_id=archive_location.id,
    )
    # More than 50 matching cards at another branch must not crowd out
    # an authorized result before the location predicate is applied.
    other_matching_cards = [
        Card(
            id=uuid.uuid4(),
            card_number=f"AA-{index:03d}-{uuid.uuid4().hex[:6]}",
            full_name=f"Семёнов Другой {index}",
            date_of_birth=date(1982, 3, 4),
            origin_branch_id=other_branch_id,
            current_location_id=other_location.id,
        )
        for index in range(55)
    ]

    try:
        async with session.begin():
            # Flush referenced rows first: these models intentionally use
            # explicit foreign-key IDs without ORM relationships.
            session.add_all([branch, other_branch])
            await session.flush()
            session.add_all([branch_location, other_location, archive_location, actor])
            await session.flush()
            session.add_all([own_card, other_card, archived_own_card, *other_matching_cards])
            await session.flush()
            session.add_all([
                DomainEvent(
                    event_type="card.placed_in_archive",
                    aggregate_type="card", aggregate_id=own_card.id,
                    actor_user_id=actor.id,
                    payload={"from_location_id": str(branch_location.id)},
                ),
                DomainEvent(
                    event_type="card.placed_in_archive",
                    aggregate_type="card", aggregate_id=other_card.id,
                    actor_user_id=actor.id,
                    payload={"from_location_id": str(other_location.id)},
                ),
                DomainEvent(
                    event_type="card.placed_in_archive",
                    aggregate_type="card", aggregate_id=archived_own_card.id,
                    actor_user_id=actor.id,
                    payload={
                        "from_location_id": str(branch_location.id),
                        "to_location_id": str(archive_location.id),
                    },
                ),
            ])

        token = get_auth().create_session_token(actor)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            client.cookies.set("session", token)
            search_page = await client.get("/search")
            client.cookies.set("session", token)
            search_results = await client.get("/search/results", params={"query": "  СЕМЕНОВ   Ив "})
            # Q75 supersedes the former first-word-only expectation for "Иван".
            for valid in ("Иван", "ив", "ИВ СЕМЕНОВ", "семёнов"):
                response = await client.get("/search/results", params={"query": valid})
                assert response.status_code == 200
                assert own_card.card_number in response.text
                assert other_card.card_number not in response.text
            for invalid in ("менов", "ван", own_card.card_number, "+70000000001"):
                response = await client.get("/search/results", params={"query": invalid})
                assert own_card.card_number not in response.text or invalid == own_card.card_number
                assert 'id="card-sec"' not in response.text
            client.cookies.set("session", token)
            history = await client.get("/history")
            client.cookies.set("session", token)
            dashboard = await client.get("/dashboard")

        assert search_page.status_code == 200
        assert "Поиск" in search_page.text
        assert search_results.status_code == 200
        assert own_card.card_number in search_results.text
        assert "02.01.1980" in search_results.text and "1980-01-02" not in search_results.text
        assert "+70000000001" in search_results.text
        assert other_card.card_number not in search_results.text
        assert history.status_code == 200
        assert own_card.card_number in history.text
        assert other_card.card_number not in history.text
        assert "Всего событий: 2" in history.text
        assert dashboard.status_code == 200
        assert "/search" in dashboard.text
        assert "/history" in dashboard.text
    finally:
        app.dependency_overrides.clear()
        await session.rollback()
        await outer_transaction.rollback()
        await session.close()
        await connection.close()
        await database.close()



@pytest.mark.asyncio
async def test_postgresql_archive_and_central_history_are_scoped_to_current_location():
    if not DATABASE_URL:
        pytest.skip("MEDARCHIVE_DATABASE_URL is not configured")

    app = create_app(Config(
        database_url=DATABASE_URL,
        postgres_enabled=True,
        auth_backend="postgresql",
        secret_key="postgres-location-history-scope-secret",
    ))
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

    branch_id = uuid.uuid4()
    archive_actor = User(
        id=uuid.uuid4(),
        username=f"archive-history-{uuid.uuid4().hex[:12]}",
        password_hash="test-only-hash",
        full_name="Archive History Actor",
        role="archive",
        is_active=True,
    )
    central_actor = User(
        id=uuid.uuid4(),
        username=f"central-history-{uuid.uuid4().hex[:12]}",
        password_hash="test-only-hash",
        full_name="Central History Actor",
        role="central_office",
        is_active=True,
    )
    branch = Branch(
        id=branch_id, code=f"HS-{uuid.uuid4().hex[:8]}", name="History Scope Branch"
    )
    branch_location = Location(
        id=uuid.uuid4(), kind="branch", branch_id=branch_id,
        name="History Scope Branch", is_active=True,
    )
    archive_location = Location(
        id=uuid.uuid4(), kind="archive", branch_id=None,
        name="History Scope Archive", is_active=True,
    )
    central_location = Location(
        id=uuid.uuid4(), kind="central_office", branch_id=None,
        name="History Scope Central", is_active=True,
    )
    archive_card = Card(
        id=uuid.uuid4(), card_number=f"ARCH-HIST-{uuid.uuid4().hex[:8]}",
        full_name="Archive Scoped Patient", date_of_birth=date(1980, 1, 1),
        origin_branch_id=branch_id, current_location_id=archive_location.id,
    )
    central_card = Card(
        id=uuid.uuid4(), card_number=f"CO-HIST-{uuid.uuid4().hex[:8]}",
        full_name="Central Scoped Patient", date_of_birth=date(1981, 2, 2),
        origin_branch_id=branch_id, current_location_id=central_location.id,
    )
    branch_card = Card(
        id=uuid.uuid4(), card_number=f"BR-HIST-{uuid.uuid4().hex[:8]}",
        full_name="Branch Only Patient", date_of_birth=date(1982, 3, 3),
        origin_branch_id=branch_id, current_location_id=branch_location.id,
    )

    try:
        async with session.begin():
            session.add(branch)
            await session.flush()
            session.add_all([
                branch_location, archive_location, central_location,
                archive_actor, central_actor,
            ])
            await session.flush()
            session.add_all([archive_card, central_card, branch_card])
            await session.flush()
            session.add_all([
                DomainEvent(
                    event_type="card.placed_in_archive",
                    aggregate_type="card", aggregate_id=archive_card.id,
                    actor_user_id=archive_actor.id,
                    payload={"to_location_id": str(archive_location.id)},
                ),
                DomainEvent(
                    event_type="card.received_at_central_office",
                    aggregate_type="card", aggregate_id=central_card.id,
                    actor_user_id=central_actor.id,
                    payload={"to_location_id": str(central_location.id)},
                ),
                DomainEvent(
                    event_type="card.registered",
                    aggregate_type="card", aggregate_id=branch_card.id,
                    actor_user_id=central_actor.id,
                    payload={"to_location_id": str(branch_location.id)},
                ),
            ])

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            client.cookies.set(
                "session", get_auth().create_session_token(archive_actor)
            )
            archive_history = await client.get("/history")
            client.cookies.set(
                "session", get_auth().create_session_token(central_actor)
            )
            central_history = await client.get("/history")

        assert archive_history.status_code == 200
        assert archive_card.card_number in archive_history.text
        assert central_card.card_number not in archive_history.text
        assert branch_card.card_number not in archive_history.text
        assert "Всего событий: 1" in archive_history.text

        assert central_history.status_code == 200
        assert central_card.card_number in central_history.text
        assert archive_card.card_number not in central_history.text
        assert branch_card.card_number not in central_history.text
        assert "Всего событий: 1" in central_history.text
    finally:
        app.dependency_overrides.clear()
        await session.rollback()
        await outer_transaction.rollback()
        await session.close()
        await connection.close()
        await database.close()
