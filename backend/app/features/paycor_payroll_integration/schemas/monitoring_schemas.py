"""Pydantic schemas for Paycor Payroll COP monitoring List and Detail APIs."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class PaginationMeta(BaseModel):
    page_no: int = Field(ge=1)
    page_count: int = Field(ge=1, le=2000)
    total_count: int = Field(ge=0)
    has_more: bool


class PayrollJournalListItem(BaseModel):
    journal_number: str | None = None
    planner_id: str | None = None
    status: str
    total_successful: int = 0
    total_failed: int = 0
    total_skipped: int = 0
    message: str | None = None
    created_on_utc: datetime


class PayrollJournalListResponse(BaseModel):
    message: str | None = None
    meta: PaginationMeta
    records: list[PayrollJournalListItem]


class PayrollDetailLineItem(BaseModel):
    account_number: str
    entity_code: str | None = None
    work_location: str | None = None
    stakeholder_code: str | None = None
    lines_count: int | None = None
    status: str | None = None
    message: str | None = None
    created_on_utc: datetime


class PayrollDetailResponse(BaseModel):
    journal_number: str
    status_filter: Literal["success", "skipped", "failed"] | None = None
    message: str | None = None
    meta: PaginationMeta
    records: list[PayrollDetailLineItem]
