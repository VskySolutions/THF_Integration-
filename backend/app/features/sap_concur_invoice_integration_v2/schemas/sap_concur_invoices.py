from datetime import date
from typing import Self

from pydantic import BaseModel, field_validator, model_validator

from app.features.sap_concur_invoice_integration_v2.constants import IntegrationStatus


class RetryInvoiceSyncRequest(BaseModel):
    start_date: date
    end_date: date

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def parse_calendar_date(cls, value: object) -> date:
        if not isinstance(value, str):
            raise ValueError("Enter dates in YYYY-MM-DD format.")
        try:
            parsed = date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("Enter dates in YYYY-MM-DD format.") from exc
        if parsed.isoformat() != value:
            raise ValueError("Enter dates in YYYY-MM-DD format.")
        return parsed

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if self.start_date > self.end_date:
            raise ValueError("From date must be on or before To date.")
        if self.start_date == date.min or self.end_date == date.max:
            raise ValueError("The selected dates are outside the supported range.")
        return self


class RetryInvoiceSyncCounts(BaseModel):
    matched: int
    successful: int
    skipped: int
    partially_successful: int
    failed: int

    def summary(self) -> str:
        if self.matched == 0:
            return "No approved invoices were found in the selected date range."
        return (
            f"Matched {self.matched} invoice(s): {self.successful} successful, "
            f"{self.skipped} skipped, {self.partially_successful} partially successful, "
            f"{self.failed} failed."
        )


class RetryInvoiceSyncResponse(BaseModel):
    status: IntegrationStatus
    message: str
    start_date: date
    end_date: date
    counts: RetryInvoiceSyncCounts
