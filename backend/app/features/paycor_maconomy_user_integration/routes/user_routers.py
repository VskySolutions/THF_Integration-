"""Read-only Paycor-to-Maconomy User routes."""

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
from app.features.paycor_maconomy_user_integration.constants import (
    PAYCOR_MACONOMY_USER_ROUTER_PREFIX,
    PAYCOR_MACONOMY_USER_TAG,
)
from app.features.paycor_maconomy_user_integration.services.paycor_user_service import (
    PaycorUserService,
    PaycorUserServiceError,
)


LOGGER = logging.getLogger(__name__)


router = APIRouter(
    prefix=PAYCOR_MACONOMY_USER_ROUTER_PREFIX,
    tags=[PAYCOR_MACONOMY_USER_TAG],
    dependencies=[Depends(require_api_key)],
)


DatabaseSession = Annotated[
    AsyncSession,
    Depends(get_db),
]


@router.get(
    "/employees/{paycor_employee_number}/payload", include_in_schema=False,
    response_model=dict[str, Any],
)
async def get_user_payload(
    paycor_employee_number: str,
    session: DatabaseSession,
) -> dict[str, Any]:
    """Return the User card payload without creating a User."""

    try:
        return await (
            PaycorUserService()
            .get_user_payload_by_employee_number(
                session,
                paycor_employee_number=(
                    paycor_employee_number
                ),
            )
        )

    except PaycorUserServiceError as exc:
        LOGGER.exception(
            "Maconomy User payload preview failed: %s",
            exc,
        )

        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
