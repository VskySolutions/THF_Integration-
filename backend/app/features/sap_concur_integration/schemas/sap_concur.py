from datetime import date
from typing import Self

from pydantic import BaseModel, ConfigDict, field_validator, model_validator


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

