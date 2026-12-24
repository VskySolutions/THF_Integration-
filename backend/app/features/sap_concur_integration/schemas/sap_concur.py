import re
from datetime import date, datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.features.sap_concur_integration.constants import (
    IntegrationAction,
    IntegrationStatus,
)


class RetryExpenseReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_date: date
    end_date: date

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def parse_calendar_date(cls, value: object) -> date:
        if isinstance(value, str):
            try:
                parsed = date.fromisoformat(value)
            except ValueError:
                pass
            else:
                if parsed.isoformat() == value:
                    return parsed
        raise ValueError("Enter dates in YYYY-MM-DD format.")

    @model_validator(mode="after")
    def validate_date_range(self) -> Self:
        if self.start_date > self.end_date:
            raise ValueError("From date must be on or before To date.")
        return self


# List API filters and paginated execution summaries.
class ExpenseReportListQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_no: int = Field(
        default=1, ge=1, le=2_147_483_647, description="One-based page number"
    )
    page_count: int = Field(default=25, ge=1, le=100, description="Executions per page")
    created_on_utc: date | None = Field(
        default=None, description="UTC calendar date of the latest log in an execution"
    )

    @field_validator("created_on_utc", mode="before")
    @classmethod
    def validate_created_on_utc(cls, value: object) -> object:
        if isinstance(value, str) and not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value
        ):
            raise ValueError("Enter dates in YYYY-MM-DD format.")
        return value


class ExpenseReportExecutionSummary(BaseModel):
    execution_id: UUID
    created_on_utc: datetime
    trigger: Literal["scheduled_sync", "manual_retry"]
    total_reports_processed: int
    total_successful: int
    total_failed: int
    total_skipped: int
    total_partially_successful: int


class ExpenseReportExecutionPageMeta(BaseModel):
    page_no: int
    page_count: int
    total_rows: int = Field(description="Executions returned on this page")
    out_of_records: int = Field(
        description="Executions matching the query across all pages"
    )


class ExpenseReportExecutionPage(BaseModel):
    meta: ExpenseReportExecutionPageMeta
    records: list[ExpenseReportExecutionSummary]


# Detail API pagination and response for report logs within one execution.
class ExpenseReportDetailQuery(BaseModel):
    page_no: int = Field(
        default=1, ge=1, le=2_147_483_647, description="One-based page number"
    )
    page_count: int = Field(
        default=50, ge=1, le=100, description="Report records per page"
    )


class ExpenseReportDetailPageMeta(BaseModel):
    page_no: int
    page_count: int
    total_rows: int = Field(description="Report records returned on this page")
    out_of_records: int = Field(description="Report records in the execution")


class ExpenseReportMappingRecord(BaseModel):
    mapping_id: UUID
    report_id: str
    maconomy_expense_sheet_no: str
    submitted: IntegrationStatus | None
    approved: IntegrationStatus | None
    created_on_utc: datetime
    updated_on_utc: datetime | None


class ExpenseReportLogRecord(BaseModel):
    log_id: UUID
    report_id: str
    action: IntegrationAction
    status: IntegrationStatus
    processing_stage: str | None
    created_on_utc: datetime
    result: str
    mapping: ExpenseReportMappingRecord | None


class ExpenseReportRetryDateRange(BaseModel):
    start_date: date
    end_date: date


class ExpenseReportExecutionRecord(BaseModel):
    execution_id: UUID
    created_on_utc: datetime
    trigger: Literal["scheduled_sync", "manual_retry"]
    result: str
    meta: ExpenseReportDetailPageMeta
    records: list[ExpenseReportLogRecord]
    retry_date_range: ExpenseReportRetryDateRange | None = None
