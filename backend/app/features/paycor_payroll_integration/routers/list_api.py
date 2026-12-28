"""COP monitoring List API for Paycor Payroll journals."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.features.auth.dependencies import require_api_key
from app.features.paycor_payroll_integration.constants import (
    PAYCOR_PAYROLL_ROUTER_PREFIX,
    PAYCOR_PAYROLL_TAG,
)
from app.features.paycor_payroll_integration.schemas.monitoring_schemas import (
    PayrollJournalListResponse,
)
from app.features.paycor_payroll_integration.services.list_api_service import (
    get_payroll_journals_list,
)

router = APIRouter(
    prefix=PAYCOR_PAYROLL_ROUTER_PREFIX,
    tags=[PAYCOR_PAYROLL_TAG],
    dependencies=[Depends(require_api_key)],
)


@router.get(
    "/monitoring/journals",
    response_model=PayrollJournalListResponse,
    summary="List paginated Paycor payroll journal summaries",
)
async def list_payroll_journals(
    page_no: int = Query(default=1, ge=1),
    page_count: int = Query(default=25, ge=1, le=2000),
    db: AsyncSession = Depends(get_db),
) -> PayrollJournalListResponse:
    """Return paginated journal-level summary rows."""
    return await get_payroll_journals_list(
        db,
        page_no=page_no,
        page_count=page_count,
    )
