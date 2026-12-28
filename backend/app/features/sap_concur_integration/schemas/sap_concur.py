from datetime import date, datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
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


class ExpenseReportListQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_no: int = Field(
        default=1, ge=1, le=2_147_483_647, description="One-based page number"
    )
    page_count: int = Field(default=25, ge=1, le=100, description="Executions per page")
    sort_by: Literal["created_on_utc", "execution_id"] = "created_on_utc"
    sort_order: Literal["asc", "desc"] = "desc"
    execution_id: UUID | None = None
    report_id: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None
    ) = None
    log_status: IntegrationStatus | None = Field(
        default=None, description="Return only report records with this status"
    )
    created_from_utc: AwareDatetime | None = Field(
        default=None, description="Inclusive lower bound"
    )
    created_to_utc: AwareDatetime | None = Field(
        default=None, description="Exclusive upper bound"
    )

    @model_validator(mode="after")
    def validate_created_range(self) -> Self:
        if (
            self.created_from_utc is not None
            and self.created_to_utc is not None
            and self.created_from_utc >= self.created_to_utc
        ):
            raise ValueError("created_from_utc must be before created_to_utc.")
        return self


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
    records: list[ExpenseReportLogRecord]
    retry_date_range: ExpenseReportRetryDateRange | None = None


class ExpenseReportExecutionPage(BaseModel):
    items: list[ExpenseReportExecutionRecord]
    page_no: int
    page_count: int
    total_records: int
    total_pages: int
