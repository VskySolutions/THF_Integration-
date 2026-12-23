import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import BigInteger, and_, asc, desc, func, literal, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager, load_only

from app.features.sap_concur_integration.constants import (
    IntegrationAction,
    IntegrationStatus,
    ProcessingStage,
)
from app.features.sap_concur_integration.models import (
    SAPConcurExpensesheetExpenseReportMapping,
    SAPConcurIntegrationLog,
)
from app.features.sap_concur_integration.schemas.sap_concur import (
    ExpenseReportExecutionPage,
    ExpenseReportExecutionRecord,
    ExpenseReportListQuery,
    ExpenseReportLogRecord,
    ExpenseReportMappingRecord,
    ExpenseReportRetryDateRange,
)


_NO_REPORT_ID = "N/A"


@dataclass(frozen=True)
class _ExpenseReportOutcome:
    log: SAPConcurIntegrationLog
    report_id: str
    recorded_at: datetime
    status: IntegrationStatus
    result: str


@dataclass
class _ExpenseReportExecution:
    recorded_at: datetime
    is_retry: bool
    reports: list[_ExpenseReportOutcome] = field(default_factory=list)
    batch_status: IntegrationStatus | None = None
    batch_result: str | None = None
    retry_summary: dict[str, Any] | None = None
    request_id: uuid.UUID | None = None

    @property
    def result(self) -> str:
        if self.batch_result is not None:
            return self.batch_result
        if self.is_retry and len(self.reports) == 1:
            return self.reports[0].result
        count = len(self.reports)
        label = "report" if count == 1 else "reports"
        return f"{count} expense {label} recorded."


_EXPENSE_FAILURE_RESULTS = {
    ProcessingStage.REPORT_FETCH: "Expense report retrieval failed.",
    ProcessingStage.EXPENSE_SHEET_CREATION: "Expense sheet creation failed.",
    ProcessingStage.EXPENSE_LINE_CREATION: "Expense line processing failed.",
    ProcessingStage.SUBMISSION: "Expense sheet submission failed.",
    ProcessingStage.APPROVAL: "Expense sheet approval failed.",
}
_EXPENSE_ALREADY_EXISTS_RESULT = (
    "Skipped because the expense report already exists in Maconomy."
)
_EXPENSE_MESSAGE_PREFIXES = (
    ("Failed to fetch Maconomy employees:", "Maconomy employee lookup failed."),
    (
        "Failed to fetch Maconomy expense sheets:",
        "Maconomy expense sheet lookup failed.",
    ),
    (
        "SAP Concur report in sync window is missing a report ID",
        "A Concur report was missing its report ID.",
    ),
    (
        "No matching Maconomy employee found",
        "No matching employee was found in Maconomy.",
    ),
    (
        "No SAP Concur expense report found",
        "The report was not found among eligible SAP Concur reports.",
    ),
    ("SAP Concur report not found", "The report was not found in SAP Concur."),
    (
        "Expense sheet already exists in Maconomy",
        _EXPENSE_ALREADY_EXISTS_RESULT,
    ),
)


def _expense_report_known_result(
    status: str, message: str, processing_stage: str | None
) -> str | None:
    if (
        status == IntegrationStatus.SKIPPED
        and processing_stage == ProcessingStage.COMPLETED
    ):
        return _EXPENSE_ALREADY_EXISTS_RESULT
    for prefix, result in _EXPENSE_MESSAGE_PREFIXES:
        if message.startswith(prefix):
            return result
    return None


def _expense_report_result(log: SAPConcurIntegrationLog, *, is_batch: bool) -> str:
    if log.status == IntegrationStatus.SUCCESS:
        return "Expense report synchronized."
    if is_batch and log.status == IntegrationStatus.SKIPPED:
        return "No expense reports found in the sync window."

    known_result = _expense_report_known_result(
        log.status, log.message or "", log.processing_stage
    )
    if known_result is not None:
        return known_result
    if log.status == IntegrationStatus.SKIPPED:
        return "Expense report skipped."
    return _EXPENSE_FAILURE_RESULTS.get(
        log.processing_stage, "Expense report processing failed."
    )


def group_expense_report_executions(
    logs: Iterable[SAPConcurIntegrationLog],
) -> list[_ExpenseReportExecution]:
    executions: dict[uuid.UUID, _ExpenseReportExecution] = {}
    for log in logs:
        if log.request_id is None:
            continue
        recorded_at = log.created_on_utc.astimezone(UTC)
        execution = executions.get(log.request_id)
        if execution is None:
            execution = _ExpenseReportExecution(
                recorded_at=recorded_at,
                is_retry=log.action
                in (
                    IntegrationAction.RETRY_CREATE,
                    IntegrationAction.RETRY,
                ),
                request_id=log.request_id,
            )
            executions[log.request_id] = execution

        details = log.details if isinstance(log.details, dict) else {}
        retry_summary = details.get("retry_execution")
        if (
            execution.is_retry
            and log.report_id == _NO_REPORT_ID
            and isinstance(retry_summary, dict)
        ):
            execution.retry_summary = retry_summary
            execution.batch_status = log.status
            execution.batch_result = log.message
            continue

        is_batch = (
            log.action == IntegrationAction.CREATE
            and log.report_id == _NO_REPORT_ID
            and log.processing_stage == ProcessingStage.REPORT_FETCH
        )
        result = _expense_report_result(log, is_batch=is_batch)
        if is_batch:
            if execution.batch_status is None or log.status == IntegrationStatus.FAILED:
                execution.batch_status = log.status
                execution.batch_result = result
        else:
            execution.reports.append(
                _ExpenseReportOutcome(
                    log=log,
                    report_id=log.report_id,
                    recorded_at=recorded_at,
                    status=log.status,
                    result=result,
                )
            )
    return list(executions.values())


def _report_record(report: _ExpenseReportOutcome) -> ExpenseReportLogRecord:
    log = report.log
    mapping = log.expensesheet_expensereport_mapping
    return ExpenseReportLogRecord(
        log_id=log.id,
        report_id=report.report_id,
        action=log.action,
        status=report.status,
        processing_stage=log.processing_stage,
        created_on_utc=report.recorded_at,
        result=report.result,
        mapping=ExpenseReportMappingRecord(
            mapping_id=mapping.id,
            report_id=mapping.sap_concur_expensereport_id,
            maconomy_expense_sheet_no=mapping.maconomy_expensesheet_no,
            submitted=mapping.submitted,
            approved=mapping.approved,
            created_on_utc=mapping.created_on_utc.astimezone(UTC),
            updated_on_utc=(
                mapping.updated_on_utc.astimezone(UTC)
                if mapping.updated_on_utc
                else None
            ),
        )
        if mapping is not None
        else None,
    )


async def list_expense_report_executions(
    session: AsyncSession, query: ExpenseReportListQuery
) -> ExpenseReportExecutionPage:
    log = SAPConcurIntegrationLog
    mapping = SAPConcurExpensesheetExpenseReportMapping
    latest = func.max(log.created_on_utc)
    matching = (
        select(log.request_id.label("execution_id"), latest.label("created_on_utc"))
        .where(log.request_id.is_not(None))
        .group_by(log.request_id)
    )
    if query.execution_id is not None:
        matching = matching.where(log.request_id == query.execution_id)
    if query.created_from_utc is not None:
        matching = matching.having(latest >= query.created_from_utc)
    if query.created_to_utc is not None:
        matching = matching.having(latest < query.created_to_utc)

    log_filters = []
    if query.report_id is not None:
        log_filters.append(log.report_id == query.report_id)
    if query.log_status is not None:
        log_filters.extend(
            (log.report_id != _NO_REPORT_ID, log.status == query.log_status)
        )
    if log_filters:
        matching = matching.having(func.bool_or(and_(*log_filters)))

    matched = matching.cte("matching_expense_executions")
    direction = asc if query.sort_order == "asc" else desc
    sort_columns = [query.sort_by]
    if query.sort_by != "execution_id":
        sort_columns.append("execution_id")
    page = (
        select(matched)
        .order_by(*(direction(matched.c[name]) for name in sort_columns))
        .limit(query.page_count)
        .offset(literal((query.page_no - 1) * query.page_count, type_=BigInteger()))
        .subquery()
    )
    count = select(func.count().label("total_records")).select_from(matched).subquery()
    page_rows = (
        await session.execute(
            select(page.c.execution_id, count.c.total_records)
            .select_from(count.outerjoin(page, true()))
            .order_by(*(direction(page.c[name]) for name in sort_columns))
        )
    ).all()
    total_records = page_rows[0].total_records
    execution_ids = [
        row.execution_id for row in page_rows if row.execution_id is not None
    ]

    items = []
    if execution_ids:
        logs = await session.scalars(
            select(log)
            .outerjoin(log.expensesheet_expensereport_mapping)
            .where(log.request_id.in_(execution_ids))
            .options(
                load_only(
                    log.id,
                    log.request_id,
                    log.report_id,
                    log.action,
                    log.status,
                    log.processing_stage,
                    log.created_on_utc,
                    log.message,
                    log.details,
                ),
                contains_eager(log.expensesheet_expensereport_mapping).load_only(
                    mapping.id,
                    mapping.sap_concur_expensereport_id,
                    mapping.maconomy_expensesheet_no,
                    mapping.submitted,
                    mapping.approved,
                    mapping.created_on_utc,
                    mapping.updated_on_utc,
                ),
            )
            .order_by(log.created_on_utc.desc(), log.id.desc())
        )
        executions = {
            execution.request_id: execution
            for execution in group_expense_report_executions(logs)
        }
        for execution_id in execution_ids:
            execution = executions.get(execution_id)
            if execution is None:
                continue
            reports = execution.reports
            if query.log_status is not None:
                reports = [
                    report
                    for report in reports
                    if report.report_id != _NO_REPORT_ID
                    and report.status == query.log_status
                    and (query.report_id is None or report.report_id == query.report_id)
                ]
                if not reports:
                    continue
            retry_date_range = None
            if execution.retry_summary is not None:
                try:
                    retry_date_range = ExpenseReportRetryDateRange.model_validate(
                        execution.retry_summary
                    )
                except ValidationError:
                    pass
            items.append(
                ExpenseReportExecutionRecord(
                    execution_id=execution_id,
                    created_on_utc=execution.recorded_at,
                    trigger="manual_retry" if execution.is_retry else "scheduled_sync",
                    result=execution.result,
                    records=[_report_record(report) for report in reports],
                    retry_date_range=retry_date_range,
                )
            )

    return ExpenseReportExecutionPage(
        items=items,
        page_no=query.page_no,
        page_count=query.page_count,
        total_records=total_records,
        total_pages=(total_records + query.page_count - 1) // query.page_count,
    )
