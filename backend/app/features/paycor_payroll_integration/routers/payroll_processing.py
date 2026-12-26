"""Routes for Paycor Payroll Processing and Maconomy General Journal synchronization."""

from decimal import Decimal
import json
import logging
from pathlib import Path
from typing import Annotated, Any
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.features.auth.dependencies import require_api_key
from app.features.integration_services.constants import IntegrationServiceIdentifier
from app.features.integration_services.dependencies import (
    require_active_integration_service,
)
from app.features.paycor_payroll_integration.constants import (
    DEFAULT_COMPANY_NUMBER,
    DEFAULT_LEGAL_ENTITY_ID,
    IntegrationAction,
    IntegrationStatus,
    PAYCOR_PAYROLL_ROUTER_PREFIX,
    PAYCOR_PAYROLL_TAG,
)
from app.features.paycor_payroll_integration.mappers.payroll_journal_mapper import (
    group_transformed_gl_records,
    map_paycor_gl_to_maconomy_card,
    summarize_account_gl_records,
    transform_gl_record,
)
from app.features.paycor_payroll_integration.services.integration_log_service import (
    create_integration_log,
)
from app.features.paycor_payroll_integration.services.maconomy_general_journal_service import (
    MaconomyGeneralJournalService,
    MaconomyGeneralJournalServiceError,
)
from app.features.paycor_payroll_integration.services.paycor_payroll_service import (
    PaycorPayrollService,
)
from app.features.paycor_payroll_integration.services.payroll_mapping_service import (
    complete_mapping,
    create_pending_mapping,
)
from app.features.paycor_payroll_integration.validators.journal_validator import (
    validate_journal_payload,
)

LOGGER = logging.getLogger(__name__)
_DEBUG_JSON_DIR = Path(__file__).resolve().parents[4] / "debug_payroll_responses"


def _write_debug_json(filename: str, payload: Any) -> None:
    """Write pipeline stage data to a JSON file for easy inspection."""
    try:
        _DEBUG_JSON_DIR.mkdir(parents=True, exist_ok=True)
        (_DEBUG_JSON_DIR / filename).write_text(
            json.dumps(payload, indent=2, default=str),
            encoding="utf-8",
        )
    except Exception as exc:
        LOGGER.warning("Could not write debug JSON %s: %s", filename, exc)

router = APIRouter(
    prefix=PAYCOR_PAYROLL_ROUTER_PREFIX,
    tags=[PAYCOR_PAYROLL_TAG],
    dependencies=[Depends(require_api_key)],
)


def get_paycor_payroll_service(
    settings: Annotated[Settings, Depends(get_settings)],
) -> PaycorPayrollService:
    """Dependency provider for PaycorPayrollService."""
    return PaycorPayrollService(settings=settings)


def get_maconomy_journal_service(
    settings: Annotated[Settings, Depends(get_settings)],
) -> MaconomyGeneralJournalService:
    """Dependency provider for MaconomyGeneralJournalService."""
    return MaconomyGeneralJournalService(settings=settings)


@router.post(
    "/sync-payroll-to-maconomy",
    dependencies=[
        Depends(
            require_active_integration_service(
                IntegrationServiceIdentifier.PAYCOR_PAYROLL_JOURNAL_SYNC
            )
        )
    ],
    response_model=dict[str, Any],
    summary="Sync all Paycor payroll payruns into an account-number-summarized Maconomy General Journal",
)
async def sync_payroll_to_maconomy(
    company_number: str = Query(default=DEFAULT_COMPANY_NUMBER, alias="companyNumber"),
    from_check_date: str | None = Query(
        default=None,
        alias="fromCheckDate",
        description="Filter from check date in format: YYYY-MM-DDTHH:MM:SS. Defaults to current UTC date.",
    ),
    to_check_date: str | None = Query(
        default=None,
        alias="toCheckDate",
        description="Optional filter to check date in format: YYYY-MM-DDTHH:MM:SS.",
    ),
    include_other_payruns: str = Query(
        default="All",
        alias="includeOtherPayruns",
    ),
    payroll_service: PaycorPayrollService = Depends(get_paycor_payroll_service),
    maconomy_service: MaconomyGeneralJournalService = Depends(get_maconomy_journal_service),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Execute end-to-end sync of all Paycor payruns consolidated and grouped by account number into Maconomy."""
    legal_entity_id = int(settings.paycor_legal_entity_id_live or DEFAULT_LEGAL_ENTITY_ID)
    pending_skipped_logs: list[tuple[str, str]] = []
    try:
        payroll_processing_result = await payroll_service.get_payroll_processing(
            legal_entity_id=legal_entity_id,
            from_check_date=from_check_date,
            to_check_date=to_check_date,
            include_other_payruns=include_other_payruns,
        )

        records = (
            payroll_processing_result.get("records", [])
            if isinstance(payroll_processing_result, dict)
            else []
        )

        seen_planners: set[str] = set()
        all_gl_records: list[dict[str, Any]] = []

        paycor_client = await payroll_service._get_client()
        should_close_paycor = payroll_service._external_client is None
        try:
            paycor_access_token = await payroll_service.get_access_token(paycor_client)
            for record in records:
                raw_planner_id = (
                    record.get("plannerId")
                    or record.get("plannerID")
                    or record.get("id")
                )
                if not raw_planner_id:
                    continue

                planner_id = str(raw_planner_id).strip()
                if planner_id in seen_planners:
                    continue
                seen_planners.add(planner_id)

                try:
                    gl_data = await payroll_service.get_general_ledger_with_employee(
                        legal_entity_id=legal_entity_id,
                        planner_id=planner_id,
                        client=paycor_client,
                        access_token=paycor_access_token,
                    )
                    gl_records = (
                        gl_data.get("records", [])
                        if isinstance(gl_data, dict) and "records" in gl_data
                        else gl_data
                        if isinstance(gl_data, list)
                        else []
                    )

                    if gl_records:
                        all_gl_records.extend(gl_records)
                    else:
                        await create_integration_log(
                            session=db,
                            settings=settings,
                            status=IntegrationStatus.SKIPPED,
                            action=IntegrationAction.CREATE,
                            message="No GL records found for planner",
                            paycor_planner_id=planner_id,
                        )
                except Exception as exc:
                    LOGGER.exception("Error fetching GL records for planner %s: %s", planner_id, exc)
                    await create_integration_log(
                        session=db,
                        settings=settings,
                        status=IntegrationStatus.FAILED,
                        action=IntegrationAction.CREATE,
                        message=f"Failed to fetch GL records for planner {planner_id}: {exc}",
                        paycor_planner_id=planner_id,
                    )
        finally:
            if should_close_paycor:
                await paycor_client.aclose()

        if not all_gl_records:
            return {
                "status": "SKIPPED",
                "message": "No GL records found across any Paycor payrun planners.",
                "plannersChecked": list(seen_planners),
            }

        _write_debug_json("responsestep1.json", all_gl_records)

        lines: list[dict[str, Any]] = []
        valid_account_lines: list[tuple[str, str, str, str, str, int]] = []
        skipped_zero_accounts: list[str] = []

        async def _flush_skipped_logs(journal_num: str | None) -> None:
            grouped_skips: dict[tuple[str, str], int] = {}
            for s_acc, s_msg in pending_skipped_logs:
                grouped_skips[(s_acc, s_msg)] = grouped_skips.get((s_acc, s_msg), 0) + 1

            for (s_acc, s_msg), skip_count in grouped_skips.items():
                final_msg = f"{s_msg} ({skip_count} records)" if skip_count > 1 else s_msg
                await create_pending_mapping(
                    session=db,
                    legal_entity_id=legal_entity_id,
                    planner_id=primary_planner,
                    account_number=s_acc,
                    entity_code="-",
                    work_location="-",
                    stakeholder_code="",
                    lines_count=skip_count,
                    maconomy_journal_number=journal_num,
                    status=IntegrationStatus.SKIPPED.value,
                    message=final_msg,
                )
            pending_skipped_logs.clear()

        primary_planner = next(iter(sorted(seen_planners)), "ALL")

        transformed_records: list[dict[str, Any]] = []
        for rec in all_gl_records:
            transformed, skip_reason = transform_gl_record(rec)
            if transformed is None:
                raw_acc = str(
                    rec.get("accountNumber")
                    or rec.get("account_number")
                    or rec.get("account")
                    or "UNKNOWN"
                ).strip()
                skipped_zero_accounts.append(f"{raw_acc} [{skip_reason or 'Excluded'}]")
                pending_skipped_logs.append(
                    (raw_acc, f"GL record skipped ({raw_acc}): {skip_reason or 'Excluded'}")
                )
                continue
            transformed_records.append(transformed)

        _write_debug_json("response2.json", transformed_records)

        grouped = group_transformed_gl_records(records=transformed_records)
        _write_debug_json(
            "response3.json",
            {
                f"{dept}|{acc_num}|{work_loc}|{stkh or ''}": {
                    "record_count": len(acc_records),
                    "total_debit": str(sum((Decimal(str(r.get("debitAmount") or 0)) for r in acc_records), Decimal("0"))),
                    "total_credit": str(sum((Decimal(str(r.get("creditAmount") or 0)) for r in acc_records), Decimal("0"))),
                    "net": str(
                        sum(
                            (
                                Decimal(str(r.get("debitAmount") or 0)) - Decimal(str(r.get("creditAmount") or 0))
                                for r in acc_records
                            ),
                            Decimal("0"),
                        )
                    ),
                    "records": acc_records,
                }
                for (dept, acc_num, work_loc, stkh), acc_records in grouped.items()
            },
        )

        for (dept, acc_num, work_loc, stkh), acc_records in grouped.items():
            # Skip unassigned or non-numeric account codes to prevent Maconomy line rejection
            if not acc_num or not acc_num.isdigit():
                skipped_zero_accounts.append(f"{acc_num} (dept={dept}) [Invalid Account]")
                pending_skipped_logs.append(
                    (
                        acc_num or "UNKNOWN",
                        f"Account '{acc_num}' (dept={dept}) skipped: Missing or non-numeric account code in Paycor GL.",
                    )
                )
                continue

            summarized_line = summarize_account_gl_records(
                account_number=acc_num,
                records=acc_records,
                default_entry_date=from_check_date,
                entity_name=dept,
                work_location=work_loc,
                stkh=stkh,
            )

            if summarized_line is None:
                skipped_zero_accounts.append(f"{acc_num} (dept={dept}, wl={work_loc})")
                pending_skipped_logs.append(
                    (
                        acc_num,
                        f"Account {acc_num} (dept={dept}, wl={work_loc}) skipped: Net zero balance ($0.00)",
                    )
                )
                continue

            spec4 = str(summarized_line.get("specification4name") or "-")
            entry_text = str(summarized_line.get("entrytext") or "")
            stkh_val = stkh or ""
            lines.append(summarized_line)
            valid_account_lines.append((acc_num, dept, spec4, entry_text, stkh_val, len(acc_records)))

        _write_debug_json("response4.json", lines)

        # ---- Pre-flight: Validate accounts exist in Maconomy Chart of Accounts ----
        shared_reconnect_token: str | None = None
        if lines:
            our_account_numbers: set[str] = {acc for acc, _, _, _, _, _ in valid_account_lines}

            try:
                # Use a single shared client and reconnect token for pre-flight and journal creation
                shared_client = await maconomy_service._get_client()
                try:
                    shared_reconnect_token = await maconomy_service.get_reconnect_token(shared_client)
                    maconomy_valid_accounts = await maconomy_service.get_valid_maconomy_accounts(
                        client=shared_client,
                        reconnect_token=shared_reconnect_token,
                    )
                finally:
                    if maconomy_service._external_client is None:
                        await shared_client.aclose()
            except Exception as exc:
                LOGGER.warning(
                    "Could not fetch Maconomy Chart of Accounts for validation: %s — proceeding without pre-flight check",
                    exc,
                )
                maconomy_valid_accounts = None

            if maconomy_valid_accounts is not None:
                missing_accounts = our_account_numbers - maconomy_valid_accounts

                if missing_accounts:
                    LOGGER.info(
                        "Pre-flight: %d account(s) not found in Maconomy Chart of Accounts: %s — marking as SKIPPED",
                        len(missing_accounts),
                        missing_accounts,
                    )
                    # Remove all lines belonging to missing accounts and log them to DB
                    still_valid: list[tuple[str, str, str, str, str, int]] = []
                    for acc_num, dept, spec4, entry_text, stkh_val, raw_count in valid_account_lines:
                        if acc_num in missing_accounts:
                            skipped_zero_accounts.append(f"{acc_num} (dept={dept}, wl={spec4}) [Not in Maconomy]")
                            pending_skipped_logs.append(
                                (
                                    acc_num,
                                    (
                                        f"Account {acc_num} (dept={dept}, wl={spec4}) skipped: "
                                        "Account does not exist in Maconomy Chart of Accounts."
                                    ),
                                )
                            )
                        else:
                            still_valid.append((acc_num, dept, spec4, entry_text, stkh_val, raw_count))

                    valid_account_lines = still_valid
                    # If an account number doesn't exist in Maconomy, remove all its lines
                    lines = [l for l in lines if l.get("accountnumber") not in missing_accounts]

        if not lines:
            await _flush_skipped_logs(None)
            await create_integration_log(
                session=db,
                settings=settings,
                status=IntegrationStatus.SKIPPED,
                action=IntegrationAction.CREATE,
                message="No valid or non-zero account lines to sync. No journal created.",
                paycor_planner_id=primary_planner,
            )
            return {
                "status": "SKIPPED",
                "message": "No valid or non-zero account lines to sync.",
                "skippedAccounts": skipped_zero_accounts,
            }

        card_data = map_paycor_gl_to_maconomy_card(
            planner_id=primary_planner,
            company_number=company_number,
            transaction_date=from_check_date,
            description=f"Paycor Payroll Summary ({len(lines)} lines)",
        )

        validation = validate_journal_payload(card_data, lines)
        if not validation["should_create"]:
            await _flush_skipped_logs(None)
            await create_integration_log(
                session=db,
                settings=settings,
                status=IntegrationStatus.SKIPPED,
                action=IntegrationAction.CREATE,
                message=validation["skip_reason"],
                paycor_planner_id=primary_planner,
            )
            return {
                "status": "SKIPPED",
                "message": validation["skip_reason"],
                "linesCount": 0,
            }

        creation_result_batch = await maconomy_service.create_journal_with_lines(
            card_data=validation["card_data"],
            lines=validation["lines"],
            reconnect_token=shared_reconnect_token,
        )

        mac_journal_number = str(creation_result_batch.get("journalNumber") or "")
        mac_instance_id = str(creation_result_batch.get("instanceId") or "")
        failed_lines = creation_result_batch.get("failedLines", [])

        await _flush_skipped_logs(mac_journal_number or None)

        for acc_num, dept, spec4, entry_text, stkh_val, raw_count in valid_account_lines:
            # Check if this exact account + dimension + entrytext line failed
            failed_entry = next(
                (
                    f for f in failed_lines
                    if f.get("accountnumber") == acc_num
                    and f.get("line", {}).get("entityname") == dept
                    and f.get("line", {}).get("specification4name") == spec4
                    and f.get("line", {}).get("entrytext") == entry_text
                ),
                None,
            )

            if failed_entry:
                # Record the failed line in mapping log
                await create_pending_mapping(
                    session=db,
                    legal_entity_id=legal_entity_id,
                    planner_id=primary_planner,
                    account_number=acc_num,
                    entity_code=dept,
                    work_location=spec4,
                    stakeholder_code=stkh_val,
                    lines_count=raw_count,
                    maconomy_journal_number=mac_journal_number or None,
                    status=IntegrationStatus.FAILED.value,
                    message=f"Journal line failed for account {acc_num} (dept={dept}, wl={spec4}): {failed_entry.get('error', 'Unknown error')}",
                )
            else:
                mapping_record, _ = await create_pending_mapping(
                    session=db,
                    legal_entity_id=legal_entity_id,
                    planner_id=primary_planner,
                    account_number=acc_num,
                    entity_code=dept,
                    work_location=spec4,
                    stakeholder_code=stkh_val,
                    lines_count=raw_count,
                    maconomy_journal_number=mac_journal_number or None,
                )
                await complete_mapping(
                    session=db,
                    mapping=mapping_record,
                    maconomy_journal_number=mac_journal_number,
                    maconomy_instance_id=mac_instance_id,
                    entity_code=dept,
                    work_location=spec4,
                    stakeholder_code=stkh_val,
                    lines_count=raw_count,
                    status=IntegrationStatus.SUCCESS.value,
                    message=f"Created Maconomy journal {mac_journal_number} line for account {acc_num} (dept={dept}, wl={spec4})",
                )

        overall_status = (
            "PARTIAL_SUCCESS" if failed_lines and creation_result_batch.get("linesCount", 0) > 0
            else "SUCCESS" if not failed_lines
            else "FAILED"
        )

        # Single journal-level summary row in paycor_payroll_integration_logs
        await create_integration_log(
            session=db,
            settings=settings,
            status=(
                IntegrationStatus.PARTIAL_SUCCESS if overall_status == "PARTIAL_SUCCESS"
                else IntegrationStatus.SUCCESS if overall_status == "SUCCESS"
                else IntegrationStatus.FAILED
            ),
            action=IntegrationAction.CREATE,
            message=(
                f"Maconomy journal {mac_journal_number} processed: "
                f"{creation_result_batch.get('linesCount', 0)} succeeded, "
                f"{len(failed_lines)} failed, {len(skipped_zero_accounts)} skipped."
            ),
            paycor_planner_id=primary_planner,
            maconomy_journal_number=mac_journal_number or None,
        )

        return {
            "status": overall_status,
            "maconomyJournalNumber": mac_journal_number,
            "maconomyInstanceId": mac_instance_id,
            "plannersCount": len(seen_planners),
            "totalRawRecords": len(all_gl_records),
            "linesSummarized": len(lines),
            "linesSubmitted": creation_result_batch.get("linesCount", 0),
            "linesFailed": len(failed_lines),
            "failedAccounts": [
                f"{f.get('accountnumber')} ({f.get('line', {}).get('entrytext', '')})"
                for f in failed_lines
            ],
            "zeroBalanceAccountsSkipped": len(skipped_zero_accounts),
        }

    except MaconomyGeneralJournalServiceError as exc:
        LOGGER.exception("Maconomy error during payroll sync: %s", exc)
        if pending_skipped_logs:
            await _flush_skipped_logs(None)
        await create_integration_log(
            session=db,
            settings=settings,
            status=IntegrationStatus.FAILED,
            action=IntegrationAction.CREATE,
            message=f"Maconomy API error: {exc.message}",
            paycor_planner_id="ALL",
        )
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    except Exception as exc:
        LOGGER.exception("Unexpected error during payroll sync: %s", exc)
        if pending_skipped_logs:
            await _flush_skipped_logs(None)
        await create_integration_log(
            session=db,
            settings=settings,
            status=IntegrationStatus.FAILED,
            action=IntegrationAction.CREATE,
            message=f"Internal error: {exc}",
            paycor_planner_id="ALL",
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Internal error: {exc}",
        )
