"""Service for fetching paginated Paycor payroll journal summaries."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.paycor_payroll_integration.models.integration_log import (
    PaycorPayrollIntegrationLog,
)
from app.features.paycor_payroll_integration.models.payroll_journal_mapping_log import (
    PaycorPayrollJournalMappingLog,
)
from app.features.paycor_payroll_integration.schemas.monitoring_schemas import (
    PaginationMeta,
    PayrollJournalListItem,
    PayrollJournalListResponse,
)


async def get_payroll_journals_list(
    session: AsyncSession,
    *,
    page_no: int = 1,
    page_count: int = 25,
) -> PayrollJournalListResponse:
    """Return paginated journal-level summary rows from paycor_payroll_integration_logs."""
    safe_page = max(1, page_no)
    safe_count = min(max(1, page_count), 2000)
    offset = (safe_page - 1) * safe_count

    total_result = await session.execute(
        select(func.count(PaycorPayrollIntegrationLog.id))
    )
    total_count = int(total_result.scalar_one() or 0)

    rows_result = await session.execute(
        select(PaycorPayrollIntegrationLog)
        .order_by(PaycorPayrollIntegrationLog.created_on_utc.desc())
        .offset(offset)
        .limit(safe_count)
    )
    rows = list(rows_result.scalars().all())

    journal_numbers = [
        row.maconomy_journal_number
        for row in rows
        if row.maconomy_journal_number
    ]
    counts_by_journal: dict[str, dict[str, int]] = {}
    if journal_numbers:
        counts_result = await session.execute(
            select(
                PaycorPayrollJournalMappingLog.maconomy_journal_number,
                PaycorPayrollJournalMappingLog.status,
                func.count(PaycorPayrollJournalMappingLog.id),
            )
            .where(PaycorPayrollJournalMappingLog.maconomy_journal_number.in_(journal_numbers))
            .group_by(
                PaycorPayrollJournalMappingLog.maconomy_journal_number,
                PaycorPayrollJournalMappingLog.status,
            )
        )
        for jrn_num, line_status, cnt in counts_result.all():
            bucket = counts_by_journal.setdefault(
                jrn_num, {"SUCCESS": 0, "FAILED": 0, "SKIPPED": 0}
            )
            normalized = (line_status or "SUCCESS").upper()
            if normalized in bucket:
                bucket[normalized] += int(cnt)

    records = [
        PayrollJournalListItem(
            journal_number=row.maconomy_journal_number,
            planner_id=row.paycor_planner_id,
            status=row.status.value,
            total_successful=counts_by_journal.get(row.maconomy_journal_number or "", {}).get("SUCCESS", 0),
            total_failed=counts_by_journal.get(row.maconomy_journal_number or "", {}).get("FAILED", 0),
            total_skipped=counts_by_journal.get(row.maconomy_journal_number or "", {}).get("SKIPPED", 0),
            message=row.message,
            created_on_utc=row.created_on_utc,
        )
        for row in rows
    ]

    return PayrollJournalListResponse(
        message="No records found" if not records else None,
        meta=PaginationMeta(
            page_no=safe_page,
            page_count=safe_count,
            total_count=total_count,
            has_more=(offset + len(records)) < total_count,
        ),
        records=records,
    )
