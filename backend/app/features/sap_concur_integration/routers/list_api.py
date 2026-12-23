from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.features.sap_concur_integration.schemas.sap_concur import (
    ExpenseReportExecutionPage,
    ExpenseReportListQuery,
)
from app.features.sap_concur_integration.services.list_api_services import (
    list_expense_report_executions,
)

router = APIRouter()


@router.get("/expense-reports/records", response_model=ExpenseReportExecutionPage)
async def list_expense_report_records(
    session: Annotated[AsyncSession, Depends(get_db)],
    query: Annotated[ExpenseReportListQuery, Query()],
) -> ExpenseReportExecutionPage:
    """List expense report executions with their logs and linked mappings."""
    return await list_expense_report_executions(session, query)
