from contextlib import suppress
from datetime import UTC
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import BigInteger, and_, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager, load_only

from app.features.sap_concur_integration.constants import (
    EXPENSE_RETRY_ACTIONS,
    MISSING_EXPENSE_REPORT_ID_MESSAGE,
    IntegrationStatus,
    ProcessingStage,
)
from app.features.sap_concur_integration.models import (
    SAPConcurExpensesheetExpenseReportMapping,
    SAPConcurIntegrationLog,
)
from app.features.sap_concur_integration.schemas.sap_concur import (
    ExpenseReportDetailPageMeta,
    ExpenseReportDetailQuery,
    ExpenseReportExecutionRecord,
    ExpenseReportLogRecord,
    ExpenseReportMappingRecord,
    ExpenseReportRetryDateRange,
)
from app.features.sap_concur_integration.services.integration_log_service import (
    is_expense_execution_log,
)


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
        MISSING_EXPENSE_REPORT_ID_MESSAGE,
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


def _expense_report_result(log: SAPConcurIntegrationLog, *, is_batch: bool) -> str:
    if log.status == IntegrationStatus.SUCCESS:
        return "Expense report synchronized."
    if log.status == IntegrationStatus.SKIPPED:
        if is_batch:
            return "No expense reports found in the sync window."
        if log.processing_stage == ProcessingStage.COMPLETED:
            return _EXPENSE_ALREADY_EXISTS_RESULT

    message = log.message or ""
    for prefix, result in _EXPENSE_MESSAGE_PREFIXES:
        if message.startswith(prefix):
            return result
    if log.status == IntegrationStatus.SKIPPED:
        return "Expense report skipped."
    return _EXPENSE_FAILURE_RESULTS.get(
        log.processing_stage, "Expense report processing failed."
    )


def _report_record(log: SAPConcurIntegrationLog) -> ExpenseReportLogRecord:
    mapping = log.expensesheet_expensereport_mapping
    return ExpenseReportLogRecord(
        log_id=log.id,
        report_id=log.report_id,
        action=log.action,
        status=log.status,
        processing_stage=log.processing_stage,
        created_on_utc=log.created_on_utc.astimezone(UTC),
        result=_expense_report_result(log, is_batch=False),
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


async def get_expense_report_execution(
    session: AsyncSession, execution_id: UUID, query: ExpenseReportDetailQuery
) -> ExpenseReportExecutionRecord | None:
    log = SAPConcurIntegrationLog
    mapping = SAPConcurExpensesheetExpenseReportMapping

    execution_logs = (
        select(
            log.id,
            log.created_on_utc,
            is_expense_execution_log().label("is_batch"),
        )
        .where(log.request_id == execution_id)
        .subquery()
    )
    is_report = ~execution_logs.c.is_batch
    newest_first = (execution_logs.c.created_on_utc.desc(), execution_logs.c.id.desc())

    # Number report rows independently of batch logs and count the whole execution.
    ranked = select(
        execution_logs.c.id,
        execution_logs.c.is_batch,
        func.row_number().over(order_by=newest_first).label("execution_position"),
        func.count()
        .filter(is_report)
        .over(order_by=newest_first, rows=(None, 0))
        .label("report_position"),
        func.count().filter(is_report).over().label("out_of_records"),
    ).subquery()
    offset = (query.page_no - 1) * query.page_count
    on_page = and_(
        ~ranked.c.is_batch,
        ranked.c.report_position.between(
            literal(offset + 1, type_=BigInteger()),
            literal(offset + query.page_count, type_=BigInteger()),
        ),
    )

    # Keep execution context on empty pages and join mappings only for page rows.
    rows = (
        await session.execute(
            select(
                log,
                ranked.c.is_batch,
                on_page.label("on_page"),
                ranked.c.out_of_records,
            )
            .select_from(ranked)
            .join(log, log.id == ranked.c.id)
            .outerjoin(log.expensesheet_expensereport_mapping.and_(on_page))
            .where(
                or_(
                    on_page,
                    ranked.c.is_batch,
                    ranked.c.execution_position == 1,
                    # A single-report retry can use its report result on any page.
                    ranked.c.out_of_records == 1,
                )
            )
            .options(
                load_only(
                    log.id,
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
            .order_by(ranked.c.execution_position)
        )
    ).all()
    if not rows:
        return None

    latest_log, _, _, total_reports = rows[0]
    is_retry = latest_log.action in EXPENSE_RETRY_ACTIONS
    reports: list[ExpenseReportLogRecord] = []
    single_retry_result = None
    batch_status = None
    batch_result = None
    retry_date_range = None

    # Batch outcomes supply the execution result without adding report records.
    for entry, is_batch, is_on_page, _ in rows:
        if not is_batch:
            if is_on_page:
                reports.append(_report_record(entry))
            if is_retry and total_reports == 1:
                single_retry_result = _expense_report_result(entry, is_batch=False)
        elif entry.action in EXPENSE_RETRY_ACTIONS:
            batch_status = entry.status
            batch_result = entry.message
            retry_date_range = None
            with suppress(ValidationError):
                retry_date_range = ExpenseReportRetryDateRange.model_validate(
                    entry.details["retry_execution"]
                )
        elif batch_status is None or entry.status == IntegrationStatus.FAILED:
            batch_status = entry.status
            batch_result = _expense_report_result(entry, is_batch=True)

    if batch_result is None:
        if single_retry_result is not None:
            batch_result = single_retry_result
        else:
            label = "report" if total_reports == 1 else "reports"
            batch_result = f"{total_reports} expense {label} recorded."

    return ExpenseReportExecutionRecord(
        execution_id=execution_id,
        created_on_utc=latest_log.created_on_utc.astimezone(UTC),
        trigger="manual_retry" if is_retry else "scheduled_sync",
        result=batch_result,
        meta=ExpenseReportDetailPageMeta(
            page_no=query.page_no,
            page_count=query.page_count,
            total_rows=len(reports),
            out_of_records=total_reports,
        ),
        records=reports,
        retry_date_range=retry_date_range,
    )
