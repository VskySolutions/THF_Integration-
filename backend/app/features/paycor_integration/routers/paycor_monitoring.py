"""Read-only Paycor employee execution and timesheet submission history."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.features.auth.dependencies import require_api_key
from app.features.paycor_integration.schemas.monitoring import (
    EmployeeExecutionDetail,
    EmployeeExecutionPage,
    TimesheetSubmissionDetail,
    TimesheetSubmissionPage,
)
from app.features.paycor_integration.services import monitoring_query_service

router = APIRouter(
    prefix="/paycor",
    dependencies=[Depends(require_api_key)],
)
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
PageNumber = Annotated[int, Query(ge=1, description="One-based page number; 25 records per page.")]


@router.get(
    "/employee-executions", response_model=EmployeeExecutionPage,
    tags=["paycor-employee-integration", "paycor-employee-integration-update"],
)
async def list_employee_executions(
    session: DatabaseSession, page_no: PageNumber = 1
) -> EmployeeExecutionPage:
    return await monitoring_query_service.list_employee_executions(session, page_no)


@router.get(
    "/employee-executions/{execution_id}", response_model=EmployeeExecutionDetail,
    tags=["paycor-employee-integration", "paycor-employee-integration-update"],
)
async def get_employee_execution(
    execution_id: UUID, session: DatabaseSession
) -> EmployeeExecutionDetail:
    detail = await monitoring_query_service.get_employee_execution(session, execution_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Employee execution not found")
    return detail


@router.get(
    "/timesheets/submissions", response_model=TimesheetSubmissionPage,
    tags=["paycor-timesheet-integration"],
)
async def list_timesheet_submissions(
    session: DatabaseSession, page_no: PageNumber = 1
) -> TimesheetSubmissionPage:
    return await monitoring_query_service.list_timesheet_submissions(session, page_no)


@router.get(
    "/timesheets/submissions/{submission_id}", response_model=TimesheetSubmissionDetail,
    tags=["paycor-timesheet-integration"],
)
async def get_timesheet_submission(
    submission_id: UUID, session: DatabaseSession
) -> TimesheetSubmissionDetail:
    detail = await monitoring_query_service.get_timesheet_submission(session, submission_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Timesheet submission not found")
    return detail
