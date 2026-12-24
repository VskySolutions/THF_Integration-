from datetime import UTC
from uuid import UUID

from sqlalchemy import BigInteger, and_, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager, load_only

from app.features.sap_concur_vendor_integration.models import (
    SAPConcurVendorIntegrationLog,
    SAPConcurVendorMapping,
)
from app.features.sap_concur_vendor_integration.models.integration_log import (
    VendorIntegrationAction,
    VendorIntegrationStatus,
)
from app.features.sap_concur_vendor_integration.schemas.sap_concur_vendors import (
    VendorDetailPageMeta,
    VendorDetailQuery,
    VendorExecutionRecord,
    VendorLogRecord,
    VendorMappingRecord,
)
from app.features.sap_concur_vendor_integration.services.integration_log_service import (
    BATCH_EMPTY_MESSAGE,
    BATCH_FETCH_FAILURE_PREFIX,
    is_vendor_execution_log,
)


def _vendor_result(log: SAPConcurVendorIntegrationLog) -> str:
    message = log.message or ""
    if log.status == VendorIntegrationStatus.SUCCESS:
        if log.action == VendorIntegrationAction.UPDATE:
            return "Vendor updated in Maconomy."
        return "Vendor created in Maconomy."
    if log.status == VendorIntegrationStatus.SKIPPED:
        if message.startswith("Vendor already exists in Maconomy"):
            return "Skipped because the vendor already exists in Maconomy."
        return "Vendor skipped."
    if message == "Vendor not found in SAP Concur":
        return "Vendor not found in SAP Concur."
    if message.startswith("Failed to fetch vendor from SAP Concur:"):
        return "Unable to retrieve the vendor from SAP Concur."
    if message.startswith("Failed to pre-check existing Maconomy vendor"):
        return "Unable to check existing vendors in Maconomy."
    return "Vendor processing failed."


def _batch_result(log: SAPConcurVendorIntegrationLog) -> str:
    message = log.message or ""
    if message.startswith(BATCH_FETCH_FAILURE_PREFIX):
        return "Unable to retrieve vendors from SAP Concur."
    if message == BATCH_EMPTY_MESSAGE:
        return "No vendors were returned by SAP Concur."
    return "No new vendors to sync."


def _vendor_record(log: SAPConcurVendorIntegrationLog) -> VendorLogRecord:
    mapping = log.vendor_mapping
    return VendorLogRecord(
        log_id=log.id,
        sap_concur_vendor_code=log.sap_concur_vendor_code,
        maconomy_vendor_code=log.maconomy_vendor_code,
        action=log.action,
        status=log.status,
        created_on_utc=log.created_on_utc.astimezone(UTC),
        result=_vendor_result(log),
        mapping=VendorMappingRecord(
            mapping_id=mapping.id,
            sap_concur_vendor_code=mapping.sap_concur_vendor_code,
            maconomy_vendor_code=mapping.maconomy_vendor_code,
            created_on_utc=mapping.created_on_utc.astimezone(UTC),
            updated_on_utc=(
                mapping.updated_on_utc.astimezone(UTC)
                if mapping.updated_on_utc is not None
                else None
            ),
        )
        if mapping is not None
        else None,
    )


async def get_vendor_execution(
    session: AsyncSession, execution_id: UUID, query: VendorDetailQuery
) -> VendorExecutionRecord | None:
    log = SAPConcurVendorIntegrationLog
    mapping = SAPConcurVendorMapping
    execution_logs = (
        select(
            log.id,
            log.created_on_utc,
            is_vendor_execution_log().label("is_batch"),
        )
        .where(log.request_id == execution_id)
        .subquery()
    )

    is_vendor_record = ~execution_logs.c.is_batch
    newest_first = (execution_logs.c.created_on_utc.desc(), execution_logs.c.id.desc())

    # Number vendor records separately from batch logs and count the whole execution.
    ranked = select(
        execution_logs.c.id,
        execution_logs.c.is_batch,
        func.row_number().over(order_by=newest_first).label("execution_position"),
        func.count()
        .filter(is_vendor_record)
        .over(order_by=newest_first, rows=(None, 0))
        .label("vendor_position"),
        func.count().filter(is_vendor_record).over().label("out_of_records"),
    ).subquery()
    offset = (query.page_no - 1) * query.page_count
    on_page = and_(
        ~ranked.c.is_batch,
        ranked.c.vendor_position.between(
            literal(offset + 1, type_=BigInteger()),
            literal(offset + query.page_count, type_=BigInteger()),
        ),
    )

    # Keep execution context on empty pages and load mappings only for page rows.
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
            .outerjoin(log.vendor_mapping.and_(on_page))
            .where(
                or_(
                    on_page,
                    ranked.c.is_batch,
                    ranked.c.execution_position == 1,
                    # A single-vendor retry uses its vendor result on any page.
                    ranked.c.out_of_records == 1,
                )
            )
            .options(
                load_only(
                    log.id,
                    log.sap_concur_vendor_code,
                    log.maconomy_vendor_code,
                    log.action,
                    log.status,
                    log.created_on_utc,
                    log.message,
                ),
                contains_eager(log.vendor_mapping).load_only(
                    mapping.id,
                    mapping.sap_concur_vendor_code,
                    mapping.maconomy_vendor_code,
                    mapping.created_on_utc,
                    mapping.updated_on_utc,
                ),
            )
            .order_by(ranked.c.execution_position)
        )
    ).all()
    if not rows:
        return None

    latest_log, _, _, total_vendors = rows[0]
    is_retry = latest_log.action == VendorIntegrationAction.RETRY_CREATE
    records: list[VendorLogRecord] = []
    single_vendor = None
    batch_log = None

    for entry, is_batch, is_on_page, _ in rows:
        if is_batch:
            # Prefer a fetch failure over a batch message that found no vendors.
            if batch_log is None or (
                entry.status == VendorIntegrationStatus.FAILED
                and batch_log.status != VendorIntegrationStatus.FAILED
            ):
                batch_log = entry
            continue
        if is_on_page:
            records.append(_vendor_record(entry))
        if is_retry and total_vendors == 1:
            single_vendor = entry

    if batch_log is not None:
        result = _batch_result(batch_log)
    elif single_vendor is not None:
        result = _vendor_result(single_vendor)
    else:
        label = "record" if total_vendors == 1 else "records"
        result = f"{total_vendors} vendor {label} logged."

    return VendorExecutionRecord(
        execution_id=execution_id,
        created_on_utc=latest_log.created_on_utc.astimezone(UTC),
        trigger="manual_retry" if is_retry else "scheduled_sync",
        result=result,
        meta=VendorDetailPageMeta(
            page_no=query.page_no,
            page_count=query.page_count,
            total_rows=len(records),
            out_of_records=total_vendors,
        ),
        records=records,
    )
