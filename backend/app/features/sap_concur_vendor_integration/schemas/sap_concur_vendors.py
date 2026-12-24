import re
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.features.sap_concur_vendor_integration.models.integration_log import (
    VendorIntegrationAction,
    VendorIntegrationStatus,
)


class RetryVendorSyncRequest(BaseModel):
    vendor_code: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="SAP Concur vendor code to retry into Maconomy",
    )


# List API filters and paginated Vendor execution summaries.
class VendorListQuery(BaseModel):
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


class VendorExecutionSummary(BaseModel):
    execution_id: UUID
    created_on_utc: datetime
    trigger: Literal["scheduled_sync", "manual_retry"]
    total_vendors_processed: int
    total_successful: int
    total_failed: int
    total_skipped: int


class VendorExecutionPageMeta(BaseModel):
    page_no: int
    page_count: int
    total_rows: int = Field(description="Executions returned on this page")
    out_of_records: int = Field(
        description="Executions matching the query across all pages"
    )


class VendorExecutionPage(BaseModel):
    meta: VendorExecutionPageMeta
    records: list[VendorExecutionSummary]


# Detail API pagination and response for vendor logs within one execution.
class VendorDetailQuery(BaseModel):
    page_no: int = Field(
        default=1, ge=1, le=2_147_483_647, description="One-based page number"
    )
    page_count: int = Field(
        default=50, ge=1, le=100, description="Vendor records per page"
    )


class VendorDetailPageMeta(BaseModel):
    page_no: int
    page_count: int
    total_rows: int = Field(description="Vendor records returned on this page")
    out_of_records: int = Field(description="Vendor records in the execution")


class VendorMappingRecord(BaseModel):
    mapping_id: UUID
    sap_concur_vendor_code: str
    maconomy_vendor_code: str | None
    created_on_utc: datetime
    updated_on_utc: datetime | None


class VendorLogRecord(BaseModel):
    log_id: UUID
    sap_concur_vendor_code: str | None
    maconomy_vendor_code: str | None
    action: VendorIntegrationAction
    status: VendorIntegrationStatus
    created_on_utc: datetime
    result: str
    mapping: VendorMappingRecord | None


class VendorExecutionRecord(BaseModel):
    execution_id: UUID
    created_on_utc: datetime
    trigger: Literal["scheduled_sync", "manual_retry"]
    result: str
    meta: VendorDetailPageMeta
    records: list[VendorLogRecord]
