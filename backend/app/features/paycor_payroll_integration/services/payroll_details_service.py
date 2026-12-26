"""Service for fetching paginated line-level details for a Maconomy journal."""

from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.paycor_payroll_integration.models.payroll_journal_mapping_log import (
    PaycorPayrollJournalMappingLog,
)
from app.features.paycor_payroll_integration.schemas.monitoring_schemas import (
    PaginationMeta,
    PayrollDetailLineItem,
    PayrollDetailResponse,
)


async def get_payroll_journal_details(
    session: AsyncSession,
    *,
    journal_number: str,
    status_filter: Literal["success", "skipped", "failed"] | None = None,
    page_no: int = 1,
    page_count: int = 25,
) -> PayrollDetailResponse:
    """Return paginated line-level records for a journal, optionally filtered by status."""
    safe_page = max(1, page_no)
    safe_count = min(max(1, page_count), 2000)
    offset = (safe_page - 1) * safe_count

    conditions = [PaycorPayrollJournalMappingLog.maconomy_journal_number == journal_number]
    if status_filter is not None:
        conditions.append(PaycorPayrollJournalMappingLog.status == status_filter.upper())

    total_result = await session.execute(
        select(func.count(PaycorPayrollJournalMappingLog.id)).where(*conditions)
    )
    total_count = int(total_result.scalar_one() or 0)

    rows_result = await session.execute(
        select(PaycorPayrollJournalMappingLog)
        .where(*conditions)
        .order_by(PaycorPayrollJournalMappingLog.created_on_utc.desc())
        .offset(offset)
        .limit(safe_count)
    )
    rows = list(rows_result.scalars().all())

    items = [
        PayrollDetailLineItem(
            account_number=row.account_number,
            entity_code=row.entity_code,
            work_location=row.work_location,
            stakeholder_code=row.stakeholder_code,
            lines_count=row.lines_count,
            status=row.status,
            message=row.message,
            created_on_utc=row.created_on_utc,
        )
        for row in rows
    ]

    return PayrollDetailResponse(
        journal_number=journal_number,
        status_filter=status_filter,
        message="No records found" if not items else None,
        meta=PaginationMeta(
            page_no=safe_page,
            page_count=safe_count,
            total_count=total_count,
            has_more=(offset + len(items)) < total_count,
        ),
        records=items,
    )
