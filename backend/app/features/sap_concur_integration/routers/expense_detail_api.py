from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.features.sap_concur_integration.schemas.sap_concur import (
    ExpenseReportDetailQuery,
    ExpenseReportExecutionRecord,
)
from app.features.sap_concur_integration.services.expense_detail_api import (
    get_expense_report_execution,
)


router = APIRouter()


@router.get(
    "/expense-reports/records/{execution_id}",
    response_model=ExpenseReportExecutionRecord,
)
async def get_expense_report_records(
    execution_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db)],
    query: Annotated[ExpenseReportDetailQuery, Query()],
) -> ExpenseReportExecutionRecord:
    execution = await get_expense_report_execution(session, execution_id, query)
    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Expense report execution not found",
        )
    return execution
