import asyncio
from collections import defaultdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.features.auth.dependencies import require_api_key
from app.features.sap_concur_vendor_payment_integration.constants import (
    IntegrationAction,
    IntegrationStatus,
)
from app.features.sap_concur_vendor_payment_integration.mappers.maconomy_journal_mapper import (
    map_bank_journal_line,
    map_journal_card,
    map_vendor_journal_line,
)
from app.features.sap_concur_vendor_payment_integration.models import (
    SAPConcurVendorPaymentIntegrationLog,
)
from app.features.sap_concur_vendor_payment_integration.services.maconomy_service import (
    MaconomyDraftJournalError,
    MaconomyVendorPaymentService,
    MaconomyVendorPaymentServiceError,
)
from app.features.sap_concur_vendor_payment_integration.services.sap_concur_service import (
    SAPConcurVendorPaymentService,
    SAPConcurVendorPaymentServiceError,
)


router = APIRouter(
    prefix="/sap-concur-vendor-payments",
    tags=["sap-concur-vendor-payment-integration"],
    dependencies=[Depends(require_api_key)],
)
_payment_sync_lock = asyncio.Lock()
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]


def _payment_field(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


@router.post(
    "/sync-sap-concur-vendor-payments",
    response_model=dict[str, list[dict[str, Any]]],
)
async def sync_sap_concur_vendor_payments(
    session: DatabaseSession,
) -> dict[str, list[dict[str, Any]]]:
    sap_concur_service = SAPConcurVendorPaymentService()
    try:
        payments = await sap_concur_service.get_vendor_payments()
    except SAPConcurVendorPaymentServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to retrieve SAP Concur vendor payments: {exc}",
        ) from exc

    if payments:
        logs: list[SAPConcurVendorPaymentIntegrationLog] = []
        async with _payment_sync_lock:
            try:
                await _process_payments(payments, logs)
            finally:
                if logs:
                    try:
                        session.add_all(logs)
                        await session.commit()
                    except SQLAlchemyError as exc:
                        await session.rollback()
                        raise HTTPException(
                            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Failed to save vendor payment integration logs",
                        ) from exc

    return {"payments": payments}


async def _process_payments(
    payments: list[dict[str, Any]],
    logs: list[SAPConcurVendorPaymentIntegrationLog],
) -> None:
    maconomy_service = MaconomyVendorPaymentService()
    settings = maconomy_service.settings
    pending: dict[str, tuple[str, dict[str, Any]]] = {}

    def record(
        payment_id: str | None,
        invoice_number: str,
        outcome: IntegrationStatus,
        stage: str,
        message: str,
        *,
        journalnumber: str | None = None,
        **details: Any,
    ) -> None:
        if invoice_number:
            details["invoice_number"] = invoice_number
        logs.append(
            SAPConcurVendorPaymentIntegrationLog(
                sap_payment_id=payment_id or "N/A",
                action=IntegrationAction.CREATE,
                processing_stage=stage,
                journalnumber=journalnumber,
                instance=settings.maconomy_shortname,
                base_url=settings.maconomy_url,
                status=outcome,
                details=details or None,
                message=message,
            )
        )
        if payment_id is not None:
            pending.pop(payment_id, None)

    missing_invoices: dict[str, int] = {}
    for position, payment in enumerate(payments, start=1):
        payment_id = _payment_field(payment.get("requestId"))
        invoice_number = _payment_field(payment.get("invoiceNumber"))
        if not payment_id:
            record(
                None, invoice_number, IntegrationStatus.FAILED, "PAYMENT_VALIDATION",
                "requestId is required.", source_position=position,
            )
        elif not invoice_number:
            missing_invoices.setdefault(payment_id, position)
        else:
            pending.setdefault(payment_id, (invoice_number, payment))

    for payment_id, position in missing_invoices.items():
        if payment_id not in pending:
            record(
                payment_id, "", IntegrationStatus.FAILED, "PAYMENT_VALIDATION",
                "invoiceNumber is required.", source_position=position,
            )

    if not pending:
        return

    stage = "PAYMENT_LOOKUP"
    failure_details: dict[str, Any] = {}
    attempted_lines = 0
    confirmed_lines = 0
    journalnumber = None
    batch_error: HTTPException | None = None
    try:
        existing_lines = await maconomy_service.get_vendor_payments_from_maconomy(
            list(pending)
        )
        existing_payments: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for line in existing_lines:
            data = line["data"]
            payment_id = _payment_field(data.get("remark5"))
            if payment_id in pending:
                existing_payments[payment_id].append(data)

        for payment_id, lines in existing_payments.items():
            message, journal, details = _existing_payment_outcome(lines)
            record(
                payment_id, pending[payment_id][0], IntegrationStatus.SKIPPED, stage,
                message, journalnumber=journal, **details,
            )
        if not pending:
            return

        stage = "INVOICE_LOOKUP"
        existing_invoices = await maconomy_service.get_existing_vendor_invoices(
            {invoice_number for invoice_number, _ in pending.values()}
        )
        for payment_id, (invoice_number, _) in list(pending.items()):
            if invoice_number not in existing_invoices:
                record(
                    payment_id, invoice_number, IntegrationStatus.SKIPPED, stage,
                    f"No approved and posted Maconomy invoice found for {invoice_number}.",
                )
        if not pending:
            return

        stage = "CONFIGURATION"
        account_no = settings.maconomy_vendor_payment_account_no.strip()
        company_no = settings.maconomy_vendor_payment_company_no.strip()
        missing_settings = [
            name
            for name, value in (
                ("MACONOMY_VENDOR_PAYMENT_ACCOUNT_NO", account_no),
                ("MACONOMY_VENDOR_PAYMENT_COMPANY_NO", company_no),
            )
            if not value
        ]
        if missing_settings:
            failure_details["missing_settings"] = missing_settings
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Missing configuration: {', '.join(missing_settings)}",
            )

        stage = "PAYMENT_VALIDATION"
        line_payloads: list[dict[str, str | int]] = []
        first_validation_error = None
        for payment_id, (invoice_number, payment) in list(pending.items()):
            try:
                line_payloads.extend(
                    (
                        map_bank_journal_line(payment, account_number=account_no),
                        map_vendor_journal_line(payment),
                    )
                )
            except ValueError as exc:
                record(payment_id, invoice_number, IntegrationStatus.FAILED, stage, str(exc))
                if first_validation_error is None:
                    first_validation_error = f"Invalid SAP Concur payment {payment_id}: {exc}"
        if first_validation_error is not None:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY, detail=first_validation_error
            )

        stage = "JOURNAL_CREATION"
        card = await maconomy_service.create_journal(
            map_journal_card(company_no), line_payloads=line_payloads
        )
        journalnumber = str(card.get("journalnumber") or "").strip() or None
        confirmed_lines = len(line_payloads)
    except MaconomyDraftJournalError as exc:
        journalnumber = exc.journalnumber
        attempted_lines = exc.attempted_lines
        confirmed_lines = exc.confirmed_lines
        batch_error = HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
        )
    except MaconomyVendorPaymentServiceError as exc:
        batch_error = HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))
    except HTTPException as exc:
        batch_error = exc

    if stage == "JOURNAL_CREATION":
        for index, (payment_id, (invoice_number, _)) in enumerate(list(pending.items())):
            first_line = index * 2
            payment_lines = max(0, min(2, confirmed_lines - first_line))
            if payment_lines == 2:
                outcome = IntegrationStatus.SUCCESS
                message = "Bank and vendor lines created in the Maconomy draft journal."
            else:
                outcome = IntegrationStatus.FAILED
                message = str(batch_error.detail) if batch_error else "Payment lines were not confirmed."
                if attempted_lines and first_line >= attempted_lines:
                    message = (
                        "Payment lines were not attempted because the shared journal write stopped. "
                        f"{message}"
                    )
            record(
                payment_id, invoice_number, outcome, stage, message,
                journalnumber=journalnumber, confirmed_lines=payment_lines,
            )
    elif batch_error is not None:
        for payment_id, (invoice_number, _) in list(pending.items()):
            message = str(batch_error.detail)
            if stage == "PAYMENT_VALIDATION":
                message = (
                    "Payment was not attempted because another payment failed validation. "
                    f"{message}"
                )
            record(payment_id, invoice_number, IntegrationStatus.FAILED, stage, message, **failure_details)

    if batch_error is not None:
        raise batch_error


def _existing_payment_outcome(
    lines: list[dict[str, Any]],
) -> tuple[str, str | None, dict[str, Any]]:
    line_types = {"g": "bank", "p": "vendor"}
    types_by_journal: dict[str, set[str]] = defaultdict(set)
    for line in lines:
        journal = str(line.get("journalnumber") or "").strip()
        line_type = _payment_field(line.get("typeofentry")).lower()
        types = types_by_journal[journal]
        if line_type in line_types:
            types.add(line_types[line_type])

    for journal, types in types_by_journal.items():
        if journal and types == {"bank", "vendor"}:
            return "Payment already synced in Maconomy.", journal, {}

    journals = sorted(journal for journal in types_by_journal if journal)
    journalnumber = journals[0] if len(journals) == 1 else None
    known_types = set().union(*types_by_journal.values())
    if not known_types:
        return "Payment already synced in Maconomy.", journalnumber, {}
    return (
        "Existing Maconomy payment lines are incomplete. Review the journal before retrying.",
        journalnumber,
        {
            "existing_line_types": sorted(known_types),
            "existing_journal_numbers": journals,
        },
    )
