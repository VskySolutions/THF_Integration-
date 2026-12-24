from datetime import UTC

from sqlalchemy import BigInteger, Date, cast, func, literal, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.sap_concur_vendor_integration.models.integration_log import (
    SAPConcurVendorIntegrationLog,
    VendorIntegrationAction,
    VendorIntegrationStatus,
)
from app.features.sap_concur_vendor_integration.schemas.sap_concur_vendors import (
    VendorExecutionPage,
    VendorExecutionPageMeta,
    VendorExecutionSummary,
    VendorListQuery,
)
from app.features.sap_concur_vendor_integration.services.integration_log_service import (
    is_vendor_execution_log,
)


async def list_vendor_executions(
    session: AsyncSession, query: VendorListQuery
) -> VendorExecutionPage:
    log = SAPConcurVendorIntegrationLog
    latest = func.max(log.created_on_utc)

    # Count vendor outcomes while retaining executions with only a batch log.
    is_vendor_record = ~is_vendor_execution_log()
    matching = (
        select(
            log.request_id.label("execution_id"),
            latest.label("created_on_utc"),
            func.count().filter(is_vendor_record).label("total_vendors_processed"),
            func.count()
            .filter(is_vendor_record, log.status == VendorIntegrationStatus.SUCCESS)
            .label("total_successful"),
            func.count()
            .filter(is_vendor_record, log.status == VendorIntegrationStatus.FAILED)
            .label("total_failed"),
            func.count()
            .filter(is_vendor_record, log.status == VendorIntegrationStatus.SKIPPED)
            .label("total_skipped"),
        )
        .where(log.request_id.is_not(None))
        .group_by(log.request_id)
    )

    if query.created_on_utc is not None:
        matching = matching.having(
            cast(func.timezone("UTC", latest), Date) == query.created_on_utc
        )

    matched = matching.cte("matching_vendor_executions")
    page = (
        select(matched)
        .order_by(matched.c.created_on_utc.desc(), matched.c.execution_id.desc())
        .limit(query.page_count)
        .offset(literal((query.page_no - 1) * query.page_count, type_=BigInteger()))
        .subquery()
    )
    count = select(func.count().label("out_of_records")).select_from(matched).subquery()

    # The newest log identifies the trigger, with the log ID breaking ties.
    latest_action = (
        select(log.action)
        .where(log.request_id == page.c.execution_id)
        .order_by(log.created_on_utc.desc(), log.id.desc())
        .limit(1)
        .scalar_subquery()
    )

    # Start from the count so out-of-range pages still return the total.
    rows = (
        await session.execute(
            select(page, latest_action.label("latest_action"), count.c.out_of_records)
            .select_from(count.outerjoin(page, true()))
            .order_by(page.c.created_on_utc.desc(), page.c.execution_id.desc())
        )
    ).all()

    records = [
        VendorExecutionSummary(
            execution_id=row.execution_id,
            created_on_utc=row.created_on_utc.astimezone(UTC),
            trigger=(
                "manual_retry"
                if row.latest_action == VendorIntegrationAction.RETRY_CREATE
                else "scheduled_sync"
            ),
            total_vendors_processed=row.total_vendors_processed,
            total_successful=row.total_successful,
            total_failed=row.total_failed,
            total_skipped=row.total_skipped,
        )
        for row in rows
        if row.execution_id is not None
    ]
    return VendorExecutionPage(
        meta=VendorExecutionPageMeta(
            page_no=query.page_no,
            page_count=query.page_count,
            total_rows=len(records),
            out_of_records=rows[0].out_of_records,
        ),
        records=records,
    )
