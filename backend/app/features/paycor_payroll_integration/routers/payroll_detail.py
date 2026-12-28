"""COP monitoring Detail API for Paycor Payroll journal lines."""

from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.features.auth.dependencies import require_api_key
from app.features.paycor_payroll_integration.constants import (
    PAYCOR_PAYROLL_ROUTER_PREFIX,
    PAYCOR_PAYROLL_TAG,
)
from app.features.paycor_payroll_integration.schemas.monitoring_schemas import (
    PayrollDetailResponse,
)
from app.features.paycor_payroll_integration.services.payroll_details_service import (
    get_payroll_journal_details,
)

router = APIRouter(
    prefix=PAYCOR_PAYROLL_ROUTER_PREFIX,
    tags=[PAYCOR_PAYROLL_TAG],
    dependencies=[Depends(require_api_key)],
)


@router.get(
    "/monitoring/journals/{journal_number}/details",
    response_model=PayrollDetailResponse,
    summary="List paginated line-level details for a Maconomy journal",
)
async def get_payroll_journal_detail(
    journal_number: str,
    status: Literal["success", "skipped", "failed"] | None = Query(default=None),
    page_no: int = Query(default=1, ge=1),
    page_count: int = Query(default=25, ge=1, le=2000),
    db: AsyncSession = Depends(get_db),
) -> PayrollDetailResponse:
    """Return paginated line-level records for a journal, optionally filtered by status."""
    return await get_payroll_journal_details(
        db,
        journal_number=journal_number,
        status_filter=status,
        page_no=page_no,
        page_count=page_count,
    )
