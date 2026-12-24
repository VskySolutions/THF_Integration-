from datetime import UTC

from sqlalchemy import BigInteger, Date, cast, func, literal, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.sap_concur_integration.constants import (
    EXPENSE_RETRY_ACTIONS,
    IntegrationStatus,
)
from app.features.sap_concur_integration.models import SAPConcurIntegrationLog
from app.features.sap_concur_integration.schemas.sap_concur import (
    ExpenseReportExecutionPage,
    ExpenseReportExecutionPageMeta,
    ExpenseReportExecutionSummary,
    ExpenseReportListQuery,
)
from app.features.sap_concur_integration.services.integration_log_service import (
    is_expense_execution_log,
)


async def list_expense_report_executions(
    session: AsyncSession, query: ExpenseReportListQuery
) -> ExpenseReportExecutionPage:
    log = SAPConcurIntegrationLog
    latest = func.max(log.created_on_utc)

    # Count report outcomes across the whole execution, excluding batch logs.
    is_report = ~is_expense_execution_log()
    matching = (
        select(
            log.request_id.label("execution_id"),
            latest.label("created_on_utc"),
            func.count().filter(is_report).label("total_reports_processed"),
            func.count()
            .filter(is_report, log.status == IntegrationStatus.SUCCESS)
            .label("total_successful"),
            func.count()
            .filter(is_report, log.status == IntegrationStatus.FAILED)
            .label("total_failed"),
            func.count()
            .filter(is_report, log.status == IntegrationStatus.SKIPPED)
            .label("total_skipped"),
            func.count()
            .filter(is_report, log.status == IntegrationStatus.PARTIALLY_SUCCESS)
            .label("total_partially_successful"),
        )
        .where(log.request_id.is_not(None))
        .group_by(log.request_id)
    )

    if query.created_on_utc is not None:
        matching = matching.having(
            cast(func.timezone("UTC", latest), Date) == query.created_on_utc
        )

    matched = matching.cte("matching_expense_executions")
    page = (
        select(matched)
        .order_by(matched.c.created_on_utc.desc(), matched.c.execution_id.desc())
        .limit(query.page_count)
        .offset(literal((query.page_no - 1) * query.page_count, type_=BigInteger()))
        .subquery()
    )
    count = select(func.count().label("out_of_records")).select_from(matched).subquery()

    # Use the same newest log as detail to identify the execution trigger.
    latest_action = (
        select(log.action)
        .where(log.request_id == page.c.execution_id)
        .order_by(log.created_on_utc.desc(), log.id.desc())
        .limit(1)
        .scalar_subquery()
    )

    # Start from the count so empty pages retain the number of matching executions.
    rows = (
        await session.execute(
            select(page, latest_action.label("latest_action"), count.c.out_of_records)
            .select_from(count.outerjoin(page, true()))
            .order_by(page.c.created_on_utc.desc(), page.c.execution_id.desc())
        )
    ).all()

    records = [
        ExpenseReportExecutionSummary(
            execution_id=row.execution_id,
            created_on_utc=row.created_on_utc.astimezone(UTC),
            trigger=(
                "manual_retry"
                if row.latest_action in EXPENSE_RETRY_ACTIONS
                else "scheduled_sync"
            ),
            total_reports_processed=row.total_reports_processed,
            total_successful=row.total_successful,
            total_failed=row.total_failed,
            total_skipped=row.total_skipped,
            total_partially_successful=row.total_partially_successful,
        )
        for row in rows
        if row.execution_id is not None
    ]
    return ExpenseReportExecutionPage(
        meta=ExpenseReportExecutionPageMeta(
            page_no=query.page_no,
            page_count=query.page_count,
            total_rows=len(records),
            out_of_records=rows[0].out_of_records,
        ),
        records=records,
    )
