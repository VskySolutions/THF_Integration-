"""Read stored Employee mappings needed for Maconomy Users."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.paycor_integration.models.employee_mapping_log import (
    PaycorEmployeeMappingLog,
)


class UserMappingServiceError(Exception):
    """Raised when a stored Employee mapping is ambiguous."""


async def get_mapping_by_employee_number(
    session: AsyncSession,
    *,
    legal_entity_id: int,
    paycor_employee_number: str,
) -> PaycorEmployeeMappingLog | None:
    """Return one Employee mapping by legal entity and number."""

    statement = (
        select(PaycorEmployeeMappingLog)
        .where(
            PaycorEmployeeMappingLog
            .paycor_legal_entity_id
            == legal_entity_id,
            PaycorEmployeeMappingLog
            .paycor_employee_number
            == paycor_employee_number,
        )
        .limit(2)
    )
    result = await session.scalars(statement)
    mappings = list(result.all())

    if len(mappings) > 1:
        raise UserMappingServiceError(
            "Multiple Employee mappings have Paycor employee "
            f"number {paycor_employee_number}"
        )

    return mappings[0] if mappings else None
