"""Database operations for Paycor integration logs."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.features.paycor_integration.constants import (
    IntegrationAction,
    IntegrationStatus,
)
from app.features.paycor_integration.models.integration_log import (
    PaycorIntegrationLog,
)


async def create_log(
    session: AsyncSession,
    *,
    mapping_id: uuid.UUID | None,
    paycor_employee_id: uuid.UUID,
    paycor_employee_number: str | None,
    legal_entity_id: int,
    status: IntegrationStatus,
    action: IntegrationAction,
    message: str | None,
) -> PaycorIntegrationLog:
    settings = get_settings()

    integration_log = PaycorIntegrationLog(
        paycor_employee_mapping_log_id=mapping_id,
        paycor_employee_id=paycor_employee_id,
        paycor_employee_number=paycor_employee_number,
        instance=str(legal_entity_id),
        base_url=settings.paycor_url,
        status=status,
        message=message,
        action=action,
    )

    session.add(integration_log)

    await session.commit()
    await session.refresh(integration_log)

    return integration_log
