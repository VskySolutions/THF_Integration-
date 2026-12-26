"""Read existing Paycor monitoring records without changing sync workflows."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.features.paycor_integration.models.employee_sync_execution import (
    EmployeeSyncExecution,
)
from app.features.paycor_integration.models.integration_log import PaycorIntegrationLog
from app.features.paycor_integration.models.timesheet_integration_log import (
    PaycorTimesheetIntegrationLog,
)
from app.features.paycor_integration.schemas.monitoring import (
    EmployeeExecutionDetail,
    EmployeeExecutionPage,
    EmployeeExecutionRow,
    PageMeta,
    TimesheetSubmissionDetail,
    TimesheetSubmissionPage,
    TimesheetSubmissionRow,
)

PAGE_SIZE = 25


def _meta(page_no: int, total_rows: int) -> PageMeta:
    return PageMeta(
        page_no=page_no,
        page_size=PAGE_SIZE,
        page_count=(total_rows + PAGE_SIZE - 1) // PAGE_SIZE,
        total_rows=total_rows,
    )


def _employee_row(run: EmployeeSyncExecution) -> EmployeeExecutionRow:
    return EmployeeExecutionRow(
        execution_id=run.id,
        created_on_utc=run.started_at,
        legal_entities=run.legal_entities or [],
        action=run.action,
        status=run.status,
        succeeded=run.succeeded,
        failed=run.failed,
        skipped=run.skipped,
        result=run.message or "In progress",
    )


async def list_employee_executions(
    session: AsyncSession, page_no: int
) -> EmployeeExecutionPage:
    where = EmployeeSyncExecution.source == "PAYCOR_MACONOMY"
    total = await session.scalar(
        select(func.count()).select_from(EmployeeSyncExecution).where(where)
    ) or 0
    runs = (await session.scalars(
        select(EmployeeSyncExecution)
        .where(where)
        .order_by(EmployeeSyncExecution.started_at.desc(), EmployeeSyncExecution.id.desc())
        .offset((page_no - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
    )).all()
    return EmployeeExecutionPage(meta=_meta(page_no, total), records=[
        _employee_row(run) for run in runs
    ])


async def get_employee_execution(
    session: AsyncSession, execution_id: UUID
) -> EmployeeExecutionDetail | None:
    run = await session.get(EmployeeSyncExecution, execution_id)
    if run is None or run.source != "PAYCOR_MACONOMY":
        return None

    logs = (await session.scalars(
        select(PaycorIntegrationLog)
        .options(selectinload(PaycorIntegrationLog.employee_mapping_log))
        .where(PaycorIntegrationLog.run_id == run.id)
        .order_by(PaycorIntegrationLog.created_on_utc, PaycorIntegrationLog.id)
    )).all()
    results = []
    for item in run.employee_results or []:
        row = dict(item)
        number = row.get("paycorEmployeeNumber") or row.get("employee_number")
        row["steps"] = [
            {
                "step": log.step or "employee",
                "status": log.status.value,
                "message": log.message or "",
                "time": log.created_on_utc,
                "employeeId": str(log.paycor_employee_id),
                "mappingId": str(log.paycor_employee_mapping_log_id or ""),
                "maconomyNumber": (
                    log.employee_mapping_log.maconomy_employee_number
                    if log.employee_mapping_log else ""
                ),
                "legalEntity": log.instance,
                "baseUrl": log.base_url,
            }
            for log in logs
            if number is not None
            and str(log.paycor_employee_number) == str(number)
            and (log.destination or "PAYCOR_MACONOMY") == run.source
        ]
        results.append(row)
    return EmployeeExecutionDetail(
        **_employee_row(run).model_dump(),
        source=run.source,
        started_at=run.started_at,
        finished_at=run.finished_at,
        total_checked=run.total_checked,
        message=run.message,
        employee_results=results,
    )


def _timesheet_row(log: PaycorTimesheetIntegrationLog) -> TimesheetSubmissionRow:
    batch = log.timesheet_batch
    status = log.status.value
    if status == "ACCEPTED":
        result = "Timesheet batch was submitted successfully to Paycor."
    elif status == "FAILED":
        result = log.message or "Paycor timesheet submission failed."
    elif status == "UNKNOWN":
        result = log.message or "Submission status is unknown and requires reconciliation."
    else:
        result = "Timesheet batch submission is in progress."
    return TimesheetSubmissionRow(
        submission_id=log.id,
        created_on_utc=log.created_on_utc,
        source_start_date=batch.source_start_date,
        source_end_date=batch.source_end_date,
        pay_group_id=batch.pay_group_id,
        pay_period_start=batch.pay_period_start,
        pay_period_end=batch.pay_period_end,
        process_id=log.process_id,
        mode=log.submission_mode.value,
        status=status,
        http_status=log.http_status,
        result=result,
    )


async def list_timesheet_submissions(
    session: AsyncSession, page_no: int
) -> TimesheetSubmissionPage:
    total = await session.scalar(
        select(func.count()).select_from(PaycorTimesheetIntegrationLog)
    ) or 0
    logs = (await session.scalars(
        select(PaycorTimesheetIntegrationLog)
        .options(selectinload(PaycorTimesheetIntegrationLog.timesheet_batch))
        .order_by(
            PaycorTimesheetIntegrationLog.created_on_utc.desc(),
            PaycorTimesheetIntegrationLog.id.desc(),
        )
        .offset((page_no - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
    )).all()
    return TimesheetSubmissionPage(meta=_meta(page_no, total), records=[
        _timesheet_row(log) for log in logs
    ])


async def get_timesheet_submission(
    session: AsyncSession, submission_id: UUID
) -> TimesheetSubmissionDetail | None:
    log = await session.get(
        PaycorTimesheetIntegrationLog,
        submission_id,
        options=(selectinload(PaycorTimesheetIntegrationLog.timesheet_batch),),
    )
    if log is None:
        return None
    return TimesheetSubmissionDetail(
        **_timesheet_row(log).model_dump(),
        timesheet_batch_id=log.timesheet_batch_id,
        completed_on_utc=log.completed_on_utc,
        response=log.response,
    )
