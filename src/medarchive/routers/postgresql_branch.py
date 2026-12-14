"""Branch entry point for the shared box register."""
import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from medarchive.adapters.postgresql.models import User
from medarchive.dependencies import get_pg_session, require_pg_role
from medarchive.routers.postgresql_archive import receive_page

router = APIRouter()


@router.get("/branch/receive")
async def branch_receive_page(
    request: Request, selected_shipment: uuid.UUID | None = None,
    user: User = Depends(require_pg_role("branch")),
    session: AsyncSession = Depends(get_pg_session),
):
    return await receive_page(request, selected_shipment=selected_shipment, user=user, session=session)
