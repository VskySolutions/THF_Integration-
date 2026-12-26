import re
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.features.sap_concur_invoice_integration_v2.constants import (
    IntegrationAction,
    IntegrationStatus,
    InvoiceActionStatus,
)


# List API filters and paginated execution summaries.
class InvoiceListQuery(BaseModel):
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


class InvoiceExecutionSummary(BaseModel):
    execution_id: UUID
    created_on_utc: datetime
    trigger: Literal["scheduled_sync", "manual_retry"]
    total_records_processed: int
    total_successful: int
    total_failed: int
    total_skipped: int
    total_partially_successful: int


class InvoiceExecutionPageMeta(BaseModel):
    page_no: int
    page_count: int
    total_rows: int = Field(description="Executions returned on this page")
    out_of_records: int = Field(
        description="Executions matching the query across all pages"
    )


class InvoiceExecutionPage(BaseModel):
    meta: InvoiceExecutionPageMeta
    records: list[InvoiceExecutionSummary]


# Detail API pagination and invoice outcomes within one execution.
class InvoiceDetailQuery(BaseModel):
    page_no: int = Field(
        default=1, ge=1, le=2_147_483_647, description="One-based page number"
    )
    page_count: int = Field(
        default=50, ge=1, le=100, description="Invoice records per page"
    )


class InvoiceDetailPageMeta(BaseModel):
    page_no: int
    page_count: int
    total_rows: int = Field(description="Invoice records returned on this page")
    out_of_records: int = Field(description="Invoice records in the execution")


class InvoiceRetryDateRange(BaseModel):
    start_date: date
    end_date: date


class InvoiceMappingRecord(BaseModel):
    mapping_id: UUID
    sap_concur_invoice_id: str
    journal_number: str
    maconomy_invoice_number: int | None
    created_on_utc: datetime
    updated_on_utc: datetime | None


class InvoiceWorkflowOutcome(BaseModel):
    status: InvoiceActionStatus
    result: str


class InvoiceAllocationLineOutcome(BaseModel):
    line_number: int = Field(ge=1, description="One-based allocation line number")
    maconomy_line_number: str | int | None = None
    status: InvoiceActionStatus
    result: str


class InvoiceLogRecord(BaseModel):
    log_id: UUID
    invoice_id: str
    action: IntegrationAction
    status: IntegrationStatus
    processing_stage: str | None
    created_on_utc: datetime
    result: str
    journal_number: str | int | None = None
    maconomy_invoice_number: str | int | None = None
    submission: InvoiceWorkflowOutcome | None = None
    approval: InvoiceWorkflowOutcome | None = None
    posting: InvoiceWorkflowOutcome | None = None
    allocation_lines: list[InvoiceAllocationLineOutcome] = Field(default_factory=list)
    mapping: InvoiceMappingRecord | None = None


class InvoiceExecutionRecord(BaseModel):
    execution_id: UUID
    created_on_utc: datetime
    trigger: Literal["scheduled_sync", "manual_retry"]
    result: str
    meta: InvoiceDetailPageMeta
    records: list[InvoiceLogRecord]
    retry_date_range: InvoiceRetryDateRange | None = None
