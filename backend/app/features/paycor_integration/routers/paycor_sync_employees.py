"""Paycor employee synchronization routes."""

import logging
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.features.auth.dependencies import (
    require_api_key,
)
from app.features.integration_services import (
    IntegrationServiceIdentifier,
    require_active_integration_service,
)
from app.features.paycor_integration.services.paycor_employee_sync_service import (
    PaycorEmployeeSyncService,
    PaycorEmployeeSyncServiceError,
)
from app.features.paycor_integration.services.employee_execution_service import run_employee_execution


LOGGER = logging.getLogger(__name__)


router = APIRouter(
    prefix="/paycor",
    tags=["paycor-employee-integration"],
    dependencies=[Depends(require_api_key)],
)


DatabaseSession = Annotated[
    AsyncSession,
    Depends(get_db),
]


@router.post(
    "/employees/by-number/{paycor_employee_number}"
    "/sync-with-maconomy",
    response_model=dict[str, Any],
    dependencies=[
        Depends(
            require_active_integration_service(
                IntegrationServiceIdentifier
                .PAYCOR_SYNC_EMPLOYEES
            )
        )
    ],
)
async def sync_employee_with_maconomy(
    paycor_employee_number: str,
    session: DatabaseSession,
) -> dict[str, Any]:
    """Manually synchronize one Paycor employee."""

    try:
        return await run_employee_execution(
            session, source="PAYCOR_MACONOMY", action="CREATE",
            operation=lambda: PaycorEmployeeSyncService().sync_employee_by_number(
                session, paycor_employee_number=paycor_employee_number,
            ),
        )

    except PaycorEmployeeSyncServiceError as exc:
        LOGGER.exception(
            "Manual Paycor employee "
            "synchronization failed: %s",
            exc,
        )

        raise HTTPException(
            status_code=(
                status.HTTP_502_BAD_GATEWAY
            ),
            detail=str(exc),
        ) from exc


@router.post(
    "/sync-recent-hires-with-maconomy",
    response_model=list[dict[str, Any]],
    dependencies=[
        Depends(
            require_active_integration_service(
                IntegrationServiceIdentifier
                .PAYCOR_SYNC_EMPLOYEES
            )
        )
    ],
)
async def sync_recent_hires_with_maconomy(
    session: DatabaseSession,
) -> list[dict[str, Any]]:
    """Synchronize all eligible recent Paycor hires."""

    try:
        return await run_employee_execution(
            session, source="PAYCOR_MACONOMY", action="CREATE",
            operation=lambda: PaycorEmployeeSyncService().sync_recent_hires(session),
        )

    except PaycorEmployeeSyncServiceError as exc:
        LOGGER.exception(
            "Recent Paycor hire "
            "synchronization failed: %s",
            exc,
        )

        raise HTTPException(
            status_code=(
                status.HTTP_502_BAD_GATEWAY
            ),
            detail=str(exc),
        ) from exc
