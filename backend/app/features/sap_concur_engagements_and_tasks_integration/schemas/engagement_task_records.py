import re
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.features.sap_concur_engagements_and_tasks_integration.constants import (
    EngagementTaskOutcomeStatus,
)
from app.features.sap_concur_engagements_and_tasks_integration.models.integration_log import (
    EngagementTaskIntegrationAction,
    EngagementTaskIntegrationStatus,
)


class EngagementTaskDetailQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_no: int = Field(default=1, ge=1, le=2_147_483_647)
    page_count: int = Field(
        default=50, ge=1, le=100, description="Engagements per page"
    )


class EngagementTaskListQuery(EngagementTaskDetailQuery):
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


class EngagementTaskPageMeta(BaseModel):
    page_no: int
    page_count: int
    total_rows: int = Field(description="Records returned on this page")
    out_of_records: int = Field(description="Matching records across all pages")


class EngagementTaskExecution(BaseModel):
    execution_id: UUID
    created_on_utc: datetime
    trigger: Literal["scheduled_sync", "manual_retry"]
    status: EngagementTaskOutcomeStatus


class EngagementTaskExecutionSummary(EngagementTaskExecution):
    total_engagements_processed: int
    total_successful: int
    total_failed: int
    total_skipped: int
    total_partially_successful: int


class EngagementTaskExecutionPage(BaseModel):
    meta: EngagementTaskPageMeta
    records: list[EngagementTaskExecutionSummary]


class EngagementTaskMappingRecord(BaseModel):
    mapping_id: UUID
    sap_concur_engagement_id: str | None
    sap_concur_task_id: str | None


class EngagementTaskLogRecord(BaseModel):
    log_id: UUID
    action: EngagementTaskIntegrationAction
    status: EngagementTaskIntegrationStatus
    created_on_utc: datetime
    result: str
    mapping: EngagementTaskMappingRecord | None


class TaskLogRecord(EngagementTaskLogRecord):
    maconomy_tasknumber: str


class EngagementRecord(BaseModel):
    maconomy_jobnumber: str
    status: EngagementTaskOutcomeStatus
    result: str
    parent_outcome: EngagementTaskLogRecord | None
    tasks: list[TaskLogRecord]


class EngagementTaskExecutionRecord(EngagementTaskExecution):
    result: str
    meta: EngagementTaskPageMeta
    records: list[EngagementRecord]
