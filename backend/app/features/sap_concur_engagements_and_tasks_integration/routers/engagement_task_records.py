from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.features.sap_concur_engagements_and_tasks_integration.schemas.engagement_task_records import (
    EngagementTaskDetailQuery,
    EngagementTaskExecutionPage,
    EngagementTaskExecutionRecord,
    EngagementTaskListQuery,
)
from app.features.sap_concur_engagements_and_tasks_integration.services.engagement_task_records import (
    get_engagement_task_execution,
    list_engagement_task_executions,
)

router = APIRouter()
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]


@router.get("/records", response_model=EngagementTaskExecutionPage)
async def list_engagement_task_records(
    session: DatabaseSession,
    query: Annotated[EngagementTaskListQuery, Query()],
) -> EngagementTaskExecutionPage:
    """List recorded engagement and task sync executions."""
    return await list_engagement_task_executions(session, query)


@router.get("/records/{execution_id}", response_model=EngagementTaskExecutionRecord)
async def get_engagement_task_records(
    execution_id: UUID,
    session: DatabaseSession,
    query: Annotated[EngagementTaskDetailQuery, Query()],
) -> EngagementTaskExecutionRecord:
    """Show engagement and task outcomes for one sync execution."""
    execution = await get_engagement_task_execution(session, execution_id, query)
    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Engagement and task execution not found",
        )
    return execution
