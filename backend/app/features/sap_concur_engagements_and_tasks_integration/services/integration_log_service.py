import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.features.sap_concur_engagements_and_tasks_integration.constants import (
    EngagementTaskOutcomeStatus,
)
from app.features.sap_concur_engagements_and_tasks_integration.models.integration_log import (
    EngagementTaskIntegrationAction,
    EngagementTaskIntegrationStatus,
    SAPConcurEngagementTaskIntegrationLog,
)

RUN_LEVEL_CODE = "N/A"
RUN_FETCH_FAILURE_MESSAGE = "Unable to retrieve engagements and tasks from Maconomy"
RUN_EMPTY_MESSAGE = "No eligible engagements or tasks were found to sync"


def engagement_task_status(
    *, succeeded: bool, failed: bool
) -> EngagementTaskOutcomeStatus:
    if failed:
        return "PARTIAL_SUCCESS" if succeeded else "FAILED"
    return "SUCCESS" if succeeded else "SKIPPED"


def run_level_result(status: EngagementTaskIntegrationStatus) -> str:
    return (
        RUN_EMPTY_MESSAGE
        if status == EngagementTaskIntegrationStatus.SKIPPED
        else RUN_FETCH_FAILURE_MESSAGE
    )


def engagement_task_result(log: SAPConcurEngagementTaskIntegrationLog) -> str:
    if log.status == EngagementTaskIntegrationStatus.SUCCESS:
        return "Created in SAP Concur."
    if log.status == EngagementTaskIntegrationStatus.SKIPPED:
        return "Already synced."

    message = log.message or ""
    if message.startswith("Failed to authenticate with Maconomy:"):
        return "Unable to authenticate with Maconomy."
    if message.startswith("Failed to fetch engagement from Maconomy:"):
        return "Unable to retrieve the engagement from Maconomy."
    if message.startswith("Failed to fetch tasks from Maconomy:"):
        return "Unable to retrieve tasks from Maconomy."
    if message.endswith(" not found in Maconomy"):
        return "Engagement not found in Maconomy."
    if message.startswith("No approved tasks found for engagement "):
        return "No approved tasks found."
    if message.startswith("Retry processing failed:"):
        return "Retry processing failed."
    return "Creation in SAP Concur failed."


async def create_log(
    session: AsyncSession,
    *,
    request_id: uuid.UUID,
    mapping_id: uuid.UUID | None,
    maconomy_jobnumber: str,
    maconomy_tasknumber: str,
    status: EngagementTaskIntegrationStatus,
    action: EngagementTaskIntegrationAction,
    message: str,
) -> SAPConcurEngagementTaskIntegrationLog:
    settings = get_settings()
    integration_log = SAPConcurEngagementTaskIntegrationLog(
        request_id=request_id,
        sap_concur_engagement_task_mapping_id=mapping_id,
        maconomy_jobnumber=maconomy_jobnumber,
        maconomy_tasknumber=maconomy_tasknumber,
        instance=settings.maconomy_shortname,
        base_url=settings.maconomy_url,
        username=settings.maconomy_username,
        status=status,
        action=action,
        message=message[:1000],
    )
    session.add(integration_log)
    await session.commit()
    await session.refresh(integration_log)
    return integration_log
