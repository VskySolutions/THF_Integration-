import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.config import get_settings
from app.features.sap_concur_integration.constants import (
    EXPENSE_RETRY_ACTIONS,
    MISSING_EXPENSE_REPORT_ID_MESSAGE,
    NO_EXPENSE_REPORT_ID,
    IntegrationAction,
    IntegrationStatus,
    ProcessingStage,
)

from app.features.sap_concur_integration.models.integration_log import (
    SAPConcurIntegrationLog,
)


def is_expense_execution_log() -> ColumnElement[bool]:
    log = SAPConcurIntegrationLog
    # Scheduled fetch outcomes and manual retry summaries describe the execution.
    return and_(
        log.report_id == NO_EXPENSE_REPORT_ID,
        func.coalesce(
            or_(
                and_(
                    log.action == IntegrationAction.CREATE,
                    log.processing_stage == ProcessingStage.REPORT_FETCH,
                    log.message.is_distinct_from(MISSING_EXPENSE_REPORT_ID_MESSAGE),
                ),
                and_(
                    log.action.in_(EXPENSE_RETRY_ACTIONS),
                    func.jsonb_typeof(log.details["retry_execution"]) == "object",
                ),
            ),
            False,
        ),
    )


@dataclass
class _ExecutionWarnings:
    request_id: uuid.UUID
    pending: list[dict[str, str]] = field(default_factory=list)
    first_log_id: uuid.UUID | None = None
    first_log_details: dict | None = None


_execution_warnings: ContextVar[_ExecutionWarnings | None] = ContextVar(
    "expense_execution_warnings", default=None
)
_report_warnings: ContextVar[list[dict[str, str]] | None] = ContextVar(
    "expense_report_warnings", default=None
)


@asynccontextmanager
async def capture_execution_warnings(
    session: AsyncSession, *, request_id: uuid.UUID | None = None
) -> AsyncIterator[None]:
    execution = _ExecutionWarnings(request_id=request_id or uuid.uuid4())
    token = _execution_warnings.set(execution)
    try:
        yield
    finally:
        try:
            if execution.first_log_id is not None and execution.pending:
                # Warnings from later requests belong to the first persisted outcome.
                await session.execute(
                    update(SAPConcurIntegrationLog)
                    .where(SAPConcurIntegrationLog.id == execution.first_log_id)
                    .values(
                        details=_with_warnings(
                            execution.first_log_details, execution.pending
                        )
                    )
                )
                await session.commit()
        except Exception:
            await rollback_failed_write(session)
        finally:
            _execution_warnings.reset(token)


@contextmanager
def capture_report_warnings() -> Iterator[None]:
    token = _report_warnings.set([])
    try:
        yield
    finally:
        _report_warnings.reset(token)


def record_warning(
    code: str,
    stage: str,
    message: str,
    *,
    execution_wide: bool = False,
) -> None:
    execution = _execution_warnings.get()
    report = _report_warnings.get()
    if execution is not None and (execution_wide or report is None):
        pending = execution.pending
    else:
        pending = report
    if pending is not None:
        pending.append({"code": code, "stage": stage, "message": message})


async def rollback_failed_write(session: AsyncSession) -> None:
    # Recovery of the logging transaction must not replace the workflow outcome.
    with suppress(Exception):
        await session.rollback()


def _with_warnings(details: dict | None, warnings: list[dict[str, str]]) -> dict | None:
    if not warnings:
        return details
    details = details or {}
    return {**details, "warnings": [*details.get("warnings", []), *warnings]}


async def create_log(
    session: AsyncSession,
    *,
    mapping_id: uuid.UUID | None,
    # job_number: str,
    report_id: str,
    status: IntegrationStatus,
    action: IntegrationAction,
    message: str,
    employeeemail: str | None = None,
    processing_stage: ProcessingStage | None = None,
    details: dict | None = None,
) -> SAPConcurIntegrationLog:
    execution = _execution_warnings.get()
    report = _report_warnings.get()
    first_execution_log = (
        execution if execution is not None and execution.first_log_id is None else None
    )
    batch_warnings = (
        first_execution_log.pending if first_execution_log is not None else []
    )
    warnings = [*batch_warnings, *(report or [])]
    details = _with_warnings(details, warnings)

    settings = get_settings()
    integration_log = SAPConcurIntegrationLog(
        request_id=execution.request_id if execution is not None else None,
        sap_concur_expensesheet_expensereport_mapping_id=mapping_id,
        instance=settings.maconomy_shortname,
        base_url=settings.maconomy_url,
        username=settings.maconomy_username,
        employeeemail=employeeemail,
        status=status,
        message=message,
        processing_stage=processing_stage.value if processing_stage else None,
        details=details,
        action=action,
        # jobnumber=job_number,
        report_id=report_id,
    )
    session.add(integration_log)
    await session.commit()
    if first_execution_log is not None:
        first_execution_log.first_log_id = integration_log.id
        first_execution_log.first_log_details = details
        first_execution_log.pending.clear()
    if report is not None:
        report.clear()
    await session.refresh(integration_log)
    return integration_log


async def list_logs(
    session: AsyncSession, *, offset: int, limit: int
) -> list[SAPConcurIntegrationLog]:
    statement = (
        select(SAPConcurIntegrationLog)
        .order_by(SAPConcurIntegrationLog.created_on_utc.desc())
        .offset(offset)
        .limit(limit)
    )
    result = await session.scalars(statement)
    return list(result)


async def get_log(
    session: AsyncSession, log_id: uuid.UUID
) -> SAPConcurIntegrationLog | None:
    return await session.get(SAPConcurIntegrationLog, log_id)
