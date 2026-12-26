"""Read-only monitoring responses for Paycor employees and timesheets."""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class PageMeta(BaseModel):
    page_no: int
    page_size: int = 25
    page_count: int = Field(description="Total number of pages.")
    total_rows: int = Field(description="Total matching records across all pages.")


class EmployeeExecutionRow(BaseModel):
    execution_id: UUID
    created_on_utc: datetime
    legal_entities: list[str]
    action: str
    status: str
    succeeded: int
    failed: int
    skipped: int
    result: str


class EmployeeExecutionPage(BaseModel):
    meta: PageMeta
    records: list[EmployeeExecutionRow]


class EmployeeExecutionDetail(EmployeeExecutionRow):
    source: str
    started_at: datetime
    finished_at: datetime | None
    total_checked: int
    message: str | None
    employee_results: list[dict[str, Any]]


class TimesheetSubmissionRow(BaseModel):
    submission_id: UUID
    created_on_utc: datetime
    source_start_date: date
    source_end_date: date
    pay_group_id: str
    pay_period_start: date
    pay_period_end: date
    process_id: UUID
    mode: str
    status: str
    http_status: int | None
    result: str | None


class TimesheetSubmissionPage(BaseModel):
    meta: PageMeta
    records: list[TimesheetSubmissionRow]


class TimesheetSubmissionDetail(TimesheetSubmissionRow):
    timesheet_batch_id: UUID
    completed_on_utc: datetime | None
    response: Any | None
