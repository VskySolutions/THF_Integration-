"""Manual SAP Concur vendor invoice sync using the v2 Maconomy flow."""

import uuid
from collections import Counter
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.features.auth.dependencies import require_api_key
from app.features.integration_services import (
    IntegrationServiceIdentifier,
    require_active_integration_service,
)
from app.features.sap_concur_invoice_integration_v2.constants import (
    IntegrationAction,
    IntegrationStatus,
    InvoiceActionStatus,
    ProcessingStage,
)
from app.features.sap_concur_invoice_integration_v2.schemas.sap_concur_invoices import (
    RetryInvoiceSyncCounts,
    RetryInvoiceSyncRequest,
    RetryInvoiceSyncResponse,
)
from app.features.sap_concur_invoice_integration_v2.services import (
    integration_log_service,
    invoice_mapping_service,
)
from app.features.sap_concur_invoice_integration_v2.services.maconomy_invoice_service import (
    MaconomyInvoiceService,
    MaconomyInvoiceServiceError,
)
from app.features.sap_concur_invoice_integration_v2.services.sap_concur_invoice_service import (
    SAPConcurInvoiceService,
    SAPConcurInvoiceServiceError,
)

router = APIRouter(
    prefix="/sap-concur-invoices-v2",
    tags=["sap-concur-invoice-integration-v2"],
    dependencies=[Depends(require_api_key)],
)
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
_RETRY_DUPLICATE_CHECK_BATCH_SIZE = 100
require_active_invoice_sync = Depends(
    require_active_integration_service(
        IntegrationServiceIdentifier.MACONOMY_SAP_CONCUR_INVOICE_V2_SYNC
    )
)


def _new_execution_id(request: Request) -> uuid.UUID:
    request_id = uuid.uuid4()
    request.state.request_id = request_id
    return request_id


InvoiceExecutionId = Annotated[uuid.UUID | None, Depends(_new_execution_id)]


def _invoice_id(entry: dict[str, Any]) -> str:
    invoice = entry["invoice"]
    return str(invoice.get("PaymentRequestId") or invoice.get("ID") or "").strip()


def _sap_line_id(line: Any, index: int) -> str:
    if isinstance(line, dict):
        for key in ("LineItemId", "ID", "LineNumber"):
            value = line.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()
    return str(index)


async def _save_log(
    session: AsyncSession,
    *,
    request_id: uuid.UUID,
    invoice_id: str = "N/A",
    mapping_id: uuid.UUID | None = None,
    status: IntegrationStatus,
    stage: ProcessingStage,
    message: str,
    details: dict[str, Any],
    action: IntegrationAction = IntegrationAction.CREATE,
) -> None:
    try:
        await integration_log_service.create_log(
            session,
            request_id=request_id,
            mapping_id=mapping_id,
            invoice_id=invoice_id,
            status=status,
            message=message[:1000],
            processing_stage=stage,
            details=details,
            action=action,
        )
    except Exception:
        await session.rollback()


async def _log_invoice(
    session: AsyncSession,
    entry: dict[str, Any],
    invoice: dict[str, Any],
    lines: list[dict[str, Any]],
    *,
    request_id: uuid.UUID,
    action: IntegrationAction = IntegrationAction.CREATE,
) -> tuple[IntegrationStatus, ProcessingStage, str]:
    invoice_id = invoice["invoice_id"]
    mapping_id = None
    failed_lines = [line for line in lines if line["status"] == "FAILED"]
    submission = invoice["submission"]
    approval = invoice["approval"]
    posting = invoice["posting"]

    if invoice["status"] == "FAILED":
        invoice_status = IntegrationStatus.FAILED
        stage = ProcessingStage.INVOICE_CREATION
        message = f"Invoice creation failed: {invoice['message']}"
    else:
        allocation_status = {}
        for line in lines:
            index = line["line_index"]
            line_id = _sap_line_id(entry["lineItems"][index], index)
            allocation_status[line_id] = (
                line["maconomy_line_number"]
                if line["status"] == "SUCCESS"
                else line["message"]
            )
        try:
            mapping_id = await invoice_mapping_service.create_mapping(
                session,
                journalnumber=invoice["journalnumber"],
                sap_concur_invoice_id=invoice_id,
                maconomy_invoice_number=invoice["maconomy_invoice_number"],
                allocation_lines_status=allocation_status,
                is_submitted=InvoiceActionStatus(submission["status"]),
                is_approved=InvoiceActionStatus(approval["status"]),
                is_posted=InvoiceActionStatus(posting["status"]),
            )
        except Exception:
            await session.rollback()

        created_lines = len(lines) - len(failed_lines)
        message = f"Invoice created with {created_lines}/{len(lines)} allocation rows"
        if warning := invoice.get("warning"):
            message = f"{message}. {warning}"
        if failed_lines:
            invoice_status = IntegrationStatus.PARTIALLY_SUCCESS
            stage = ProcessingStage.LINE_CREATION
        elif submission["status"] == InvoiceActionStatus.FAILED:
            invoice_status = IntegrationStatus.PARTIALLY_SUCCESS
            stage = ProcessingStage.SUBMISSION
            message = f"{message}. Submission failed: {submission['message']}"
        elif approval["status"] == InvoiceActionStatus.FAILED:
            invoice_status = IntegrationStatus.PARTIALLY_SUCCESS
            stage = ProcessingStage.APPROVAL
            message = f"{message}. Invoice submitted. Approval failed: {approval['message']}"
        elif posting["status"] == InvoiceActionStatus.FAILED:
            invoice_status = IntegrationStatus.PARTIALLY_SUCCESS
            stage = ProcessingStage.POSTING
            message = (
                f"{message}. Invoice approved. Journal {invoice['journalnumber']} "
                f"posting failed: {posting['message']}"
            )
        else:
            invoice_status = IntegrationStatus.SUCCESS
            stage = ProcessingStage.COMPLETED
            message = f"{message}. Invoice submitted and approved. {posting['message']}"

    await _save_log(
        session,
        request_id=request_id,
        mapping_id=mapping_id,
        invoice_id=invoice_id or "N/A",
        status=invoice_status,
        stage=stage,
        message=message,
        details={
            "invoice": invoice,
            "lines": lines,
            "submission": submission,
            "approval": approval,
            "posting": posting,
            "validation_failures": [
                {
                    "line_index": line["line_index"],
                    "reason": line["reason"],
                    "message": line["message"],
                }
                for line in failed_lines
                if "reason" in line
            ],
        },
        action=action,
    )
    return invoice_status, stage, message


async def _fetch_entries() -> list[dict[str, Any]]:
    concur_service = SAPConcurInvoiceService()
    digests = await concur_service.get_all_invoice_digests()
    entries = []
    seen_ids: set[str] = set()
    for digest in digests:
        invoice_id = str(digest.get("PaymentRequestId") or digest.get("Id") or "").strip()
        if not invoice_id or invoice_id in seen_ids:
            continue
        seen_ids.add(invoice_id)
        entry = await concur_service.get_invoice_details(invoice_id=invoice_id)
        entries.append({
            "invoice": entry.get("invoice") or {},
            "lineItems": entry.get("lineItems") or [],
        })
    return entries


async def _filter_synced(
    session: AsyncSession,
    maconomy_service: MaconomyInvoiceService,
    entries: list[dict[str, Any]],
    *,
    request_id: uuid.UUID,
) -> list[dict[str, Any]]:
    invoice_ids = [_invoice_id(entry) for entry in entries]
    lookup_ids = [invoice_id for invoice_id in invoice_ids if invoice_id]
    matches = await maconomy_service.get_existing_invoice_ids(lookup_ids) if lookup_ids else []
    existing_by_id = {
        str(match["sap_invoice_id"]).strip(): match
        for match in matches
        if match.get("sap_invoice_id")
    }
    pending = []
    for invoice_id, entry in zip(invoice_ids, entries, strict=True):
        match = existing_by_id.get(invoice_id) if invoice_id else None
        if match is None:
            pending.append(entry)
            continue
        await _save_log(
            session,
            request_id=request_id,
            invoice_id=invoice_id,
            status=IntegrationStatus.SKIPPED,
            stage=ProcessingStage.INVOICE_CREATION,
            message=f"Invoice {invoice_id} already exists in Maconomy (remark5 match)",
            details={"precheck": {"sap_invoice_id": invoice_id, "maconomy": match}},
        )
    return pending


@router.post(
    "/sync-sap-concur-invoices",
    response_model=dict[str, Any],
    dependencies=[require_active_invoice_sync],
)
async def sync_sap_concur_invoices(
    session: DatabaseSession,
    request_id: InvoiceExecutionId = None,
) -> dict[str, Any]:
    request_id = request_id or uuid.uuid4()
    maconomy_service = MaconomyInvoiceService()
    stage = ProcessingStage.INVOICE_FETCH
    operation = "fetch SAP Concur invoices"
    try:
        entries = await _fetch_entries()
        operation = "pre-check existing Maconomy invoices"
        pending = await _filter_synced(session, maconomy_service, entries, request_id=request_id)
        stage = ProcessingStage.INVOICE_CREATION
        operation = "prepare Maconomy invoice creation"
        results = await maconomy_service.create_invoices(pending) if pending else []
    except (SAPConcurInvoiceServiceError, MaconomyInvoiceServiceError, httpx.HTTPError) as exc:
        await _save_log(
            session,
            request_id=request_id,
            status=IntegrationStatus.FAILED,
            stage=stage,
            message=f"Failed to {operation}: {exc}",
            details={"stage": stage.value, "error": str(exc)[:1000]},
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
        ) from exc

    invoices: list[dict[str, Any]] = []
    lines: list[dict[str, Any]] = []
    invoice_stages: set[ProcessingStage] = set()
    for entry, (invoice, invoice_lines) in zip(pending, results, strict=True):
        _, invoice_stage, _ = await _log_invoice(
            session, entry, invoice, invoice_lines, request_id=request_id
        )
        invoice_stages.add(invoice_stage)
        invoices.append(invoice)
        lines.extend(invoice_lines)

    created_invoices = sum(invoice["status"] == "SUCCESS" for invoice in invoices)
    created_lines = sum(line["status"] == "SUCCESS" for line in lines)
    submitted_invoices = sum(
        invoice["submission"]["status"] == InvoiceActionStatus.SUCCESS
        for invoice in invoices
    )
    approved_invoices = sum(
        invoice["approval"]["status"] == InvoiceActionStatus.SUCCESS
        for invoice in invoices
    )
    invoice_create = bool(invoices) and created_invoices == len(invoices)
    lines_created = invoice_create and created_lines == len(lines)
    response = {
        "invoice_create": invoice_create,
        "lines_created": lines_created,
        "invoices": invoices,
        "lines": lines,
    }

    if not pending:
        run_status = IntegrationStatus.SKIPPED
        stage = ProcessingStage.INVOICE_FETCH
        message = (
            f"All {len(entries)} retrieved invoices already exist in Maconomy"
            if entries
            else "No SAP Concur invoices found in the current sync window"
        )
    else:
        stage = next(
            (stage for stage in ProcessingStage if stage in invoice_stages),
            ProcessingStage.COMPLETED,
        )
        if stage == ProcessingStage.COMPLETED:
            run_status = IntegrationStatus.SUCCESS
        elif created_invoices:
            run_status = IntegrationStatus.PARTIALLY_SUCCESS
        else:
            run_status = IntegrationStatus.FAILED
        message = (
            f"Created {created_invoices}/{len(invoices)} invoices and "
            f"{created_lines}/{len(lines)} allocation rows. "
            f"Submitted {submitted_invoices}/{len(invoices)} and "
            f"approved {approved_invoices}/{len(invoices)} invoices."
        )

    await _save_log(
        session,
        request_id=request_id,
        status=run_status,
        stage=stage,
        message=message,
        details={
            **response,
            "submitted_invoices": submitted_invoices,
            "approved_invoices": approved_invoices,
        },
    )
    return response


async def _filter_retry_synced(
    session: AsyncSession,
    maconomy_service: MaconomyInvoiceService,
    entries: list[dict[str, Any]],
    *,
    request_id: uuid.UUID,
) -> list[dict[str, Any]]:
    pending = []
    for offset in range(0, len(entries), _RETRY_DUPLICATE_CHECK_BATCH_SIZE):
        batch = entries[offset : offset + _RETRY_DUPLICATE_CHECK_BATCH_SIZE]
        invoice_ids = [_invoice_id(entry) for entry in batch]
        matches = await maconomy_service.get_existing_invoice_ids(invoice_ids)
        existing_by_id = {
            str(match["sap_invoice_id"]).strip(): match
            for match in matches
            if match.get("sap_invoice_id")
        }
        for invoice_id, entry in zip(invoice_ids, batch, strict=True):
            match = existing_by_id.get(invoice_id)
            if match is None:
                pending.append(entry)
                continue
            await _save_log(
                session,
                request_id=request_id,
                invoice_id=invoice_id,
                action=IntegrationAction.RETRY_CREATE,
                status=IntegrationStatus.SKIPPED,
                stage=ProcessingStage.INVOICE_CREATION,
                message=f"Invoice {invoice_id} already exists in Maconomy (remark5 match)",
                details={"precheck": {"sap_invoice_id": invoice_id, "maconomy": match}},
            )
    return pending


@router.post(
    "/retry-invoice-sync",
    response_model=RetryInvoiceSyncResponse,
    dependencies=[require_active_invoice_sync],
)
async def retry_invoice_sync(
    session: DatabaseSession,
    request: RetryInvoiceSyncRequest,
    request_id: InvoiceExecutionId = None,
) -> RetryInvoiceSyncResponse:
    """Retry creating approved invoices in the selected modification window."""
    request_id = request_id or uuid.uuid4()
    action = IntegrationAction.RETRY_CREATE
    date_details = request.model_dump(mode="json")
    stage = ProcessingStage.INVOICE_FETCH
    operation = "fetch approved invoices from SAP Concur"
    maconomy_service = MaconomyInvoiceService()
    try:
        concur_service = SAPConcurInvoiceService()
        invoice_ids = await concur_service.get_retry_invoice_ids(
            start_date=request.start_date, end_date=request.end_date
        )
        entries = [
            await concur_service.get_invoice_details(invoice_id=invoice_id)
            for invoice_id in invoice_ids
        ]
        if entries:
            stage = ProcessingStage.INVOICE_CREATION
        operation = "check for existing invoices in Maconomy"
        pending = await _filter_retry_synced(
            session, maconomy_service, entries, request_id=request_id
        )

        operation = "prepare invoice creation in Maconomy"
        results = await maconomy_service.create_invoices(pending) if pending else []
    except (SAPConcurInvoiceServiceError, MaconomyInvoiceServiceError, httpx.HTTPError) as exc:
        message = f"Unable to {operation}."
        await _save_log(
            session,
            request_id=request_id,
            action=action,
            status=IntegrationStatus.FAILED,
            stage=stage,
            message=message,
            details={**date_details, "stage": stage.value, "error": str(exc)[:1000]},
        )
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, message) from exc

    outcomes: Counter[IntegrationStatus] = Counter()
    invoice_stages: set[ProcessingStage] = set()
    for entry, (invoice, lines) in zip(pending, results, strict=True):
        outcome, invoice_stage, _ = await _log_invoice(
            session, entry, invoice, lines, request_id=request_id, action=action
        )
        outcomes[outcome] += 1
        invoice_stages.add(invoice_stage)

    counts = RetryInvoiceSyncCounts(
        matched=len(entries),
        successful=outcomes[IntegrationStatus.SUCCESS],
        skipped=len(entries) - len(pending),
        partially_successful=outcomes[IntegrationStatus.PARTIALLY_SUCCESS],
        failed=outcomes[IntegrationStatus.FAILED],
    )
    if counts.partially_successful or (counts.successful and counts.failed):
        run_status = IntegrationStatus.PARTIALLY_SUCCESS
    elif counts.failed:
        run_status = IntegrationStatus.FAILED
    elif counts.successful:
        run_status = IntegrationStatus.SUCCESS
    else:
        run_status = IntegrationStatus.SKIPPED

    stage = next(
        (candidate for candidate in ProcessingStage if candidate in invoice_stages),
        stage,
    )
    message = counts.summary()
    await _save_log(
        session,
        request_id=request_id,
        action=action,
        status=run_status,
        stage=stage,
        message=message,
        details={**date_details, "counts": counts.model_dump()},
    )
    return RetryInvoiceSyncResponse(
        status=run_status,
        message=message,
        start_date=request.start_date,
        end_date=request.end_date,
        counts=counts,
    )
