"""Database operations for Paycor integration logs."""

import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from collections.abc import Iterator

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.features.paycor_integration.constants import (
    IntegrationAction,
    IntegrationStatus,
)
from app.features.paycor_integration.models.integration_log import (
    PaycorIntegrationLog,
)

_current_attempt_id: ContextVar[uuid.UUID | None] = ContextVar(
    "paycor_employee_attempt_id", default=None
)
_current_run_id: ContextVar[uuid.UUID | None] = ContextVar(
    "employee_sync_run_id", default=None
)
_current_entities: ContextVar[set[str] | None] = ContextVar(
    "employee_sync_entities", default=None
)


def current_run_id() -> uuid.UUID | None:
    return _current_run_id.get()


def record_legal_entity(value: object) -> None:
    entities = _current_entities.get()
    if entities is not None and value is not None:
        entities.add(str(value))


@contextmanager
def execution_context(run_id: uuid.UUID) -> Iterator[set[str]]:
    entities: set[str] = set()
    run_token = _current_run_id.set(run_id)
    entities_token = _current_entities.set(entities)
    try:
        yield entities
    finally:
        _current_entities.reset(entities_token)
        _current_run_id.reset(run_token)


def current_attempt_id() -> uuid.UUID:
    return _current_attempt_id.get() or uuid.uuid4()


@contextmanager
def employee_attempt() -> Iterator[uuid.UUID]:
    """Share an attempt ID across one employee's independent step logs."""
    token = _current_attempt_id.set(uuid.uuid4())
    try:
        yield current_attempt_id()
    finally:
        _current_attempt_id.reset(token)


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
    step: str = "employee",
) -> PaycorIntegrationLog:
    settings = get_settings()

    integration_log = PaycorIntegrationLog(
        attempt_id=current_attempt_id(),
        run_id=current_run_id(),
        destination="PAYCOR_MACONOMY",
        step=step,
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
