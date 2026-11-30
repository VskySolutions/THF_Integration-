"""Routes for Paycor Payroll Processing and Maconomy General Journal synchronization."""

import logging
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
    group_gl_records_by_account,
    group_gl_records_by_account_and_department,
    map_paycor_gl_to_maconomy_card,
    summarize_account_gl_records,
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
    PaycorPayrollServiceError,
)
from app.features.paycor_payroll_integration.services.payroll_mapping_service import (
    complete_mapping,
    create_pending_mapping,
)
from app.features.paycor_payroll_integration.validators.journal_validator import (
    validate_journal_payload,
)

LOGGER = logging.getLogger(__name__)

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


PaycorPayrollServiceDependency = Annotated[
    PaycorPayrollService,
    Depends(get_paycor_payroll_service),
]
MaconomyJournalServiceDependency = Annotated[
    MaconomyGeneralJournalService,
    Depends(get_maconomy_journal_service),
]


@router.get(
    "/payroll-processing/{legal_entity_id}",
    response_model=dict[str, Any],
    summary="Get Paycor payroll processing runs and GL records by legal entity",
    include_in_schema=False,
)
async def get_payroll_processing(
    legal_entity_id: int,
    from_check_date: str | None = Query(
        default=None,
        alias="fromCheckDate",
        description="Filter from check date in format: YYYY-MM-DDTHH:MM:SS.",
    ),
    to_check_date: str | None = Query(
        default=None,
        alias="toCheckDate",
        description="Optional filter to check date in format: YYYY-MM-DDTHH:MM:SS.",
    ),
    include_other_payruns: str = Query(
        default="All",
        alias="includeOtherPayruns",
        description="Options: 'All', 'A' (Additional), 'J' (Adjustment).",
    ),
    continuation_token: str | None = Query(default=None, alias="continuationToken"),
    payroll_service: PaycorPayrollService = Depends(get_paycor_payroll_service),
) -> dict[str, Any]:
    """Retrieve payroll processing runs and fetch employee GL records for each planner ID."""
    try:
        payroll_processing_result = await payroll_service.get_payroll_processing(
            legal_entity_id=legal_entity_id,
            from_check_date=from_check_date,
            to_check_date=to_check_date,
            include_other_payruns=include_other_payruns,
            continuation_token=continuation_token,
        )

        records = (
            payroll_processing_result.get("records", [])
            if isinstance(payroll_processing_result, dict)
            else []
        )

        payruns_summary: list[dict[str, Any]] = []
        seen_planners: set[str] = set()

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

            payruns_summary.append({
                "plannerId": planner_id,
                "groupId": record.get("groupId") or record.get("groupID"),
                "runType": record.get("runType") or record.get("runtype"),
            })

        general_ledger_by_planner_id: dict[str, Any] = {}
        for item in payruns_summary:
            current_planner_id = item["plannerId"]
            gl_data = await payroll_service.get_general_ledger_with_employee(
                legal_entity_id=legal_entity_id,
                planner_id=current_planner_id,
            )
            general_ledger_by_planner_id[current_planner_id] = {
                "plannerId": current_planner_id,
                "groupId": item.get("groupId"),
                "runType": item.get("runType"),
                "records": (
                    gl_data.get("records", [])
                    if isinstance(gl_data, dict) and "records" in gl_data
                    else gl_data
                ),
            }

        return {
            "legalEntityId": legal_entity_id,
            "payrunsSummary": payruns_summary,
            "generalLedgerByPlannerId": general_ledger_by_planner_id,
        }

    except PaycorPayrollServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    except Exception as exc:
        LOGGER.exception("Unexpected error in get_payroll_processing: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Internal server error: {exc}",
        )


@router.get(
    "/general-ledger-with-employee/{legal_entity_id}",
    response_model=dict[str, Any],
    summary="Get Paycor GL records with employee details for a specific planner",
    include_in_schema=False,
)
async def get_general_ledger_with_employee(
    legal_entity_id: int,
    planner_id: str = Query(..., alias="plannerId", description="Paycor Planner ID"),
    continuation_token: str | None = Query(default=None, alias="continuationToken"),
    payroll_service: PaycorPayrollService = Depends(get_paycor_payroll_service),
) -> dict[str, Any]:
    """Retrieve Paycor General Ledger entries with employee data for a single planner ID."""
    try:
        return await payroll_service.get_general_ledger_with_employee(
            legal_entity_id=legal_entity_id,
            planner_id=planner_id,
            continuation_token=continuation_token,
        )
    except PaycorPayrollServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    except Exception as exc:
        LOGGER.exception("Unexpected error in get_general_ledger_with_employee: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Internal server error: {exc}",
        )


@router.post(
    "/create-journal-for-planner/{legal_entity_id}/{planner_id}",
    response_model=dict[str, Any],
    summary="Create summarized Maconomy General Journal grouped by account number for a single planner",
    include_in_schema=False,
)
async def create_journal_for_planner(
    legal_entity_id: int,
    planner_id: str,
    group_id: str | None = Query(default=None, alias="groupId"),
    run_type: str | None = Query(default=None, alias="runType"),
    company_number: str = Query(default=DEFAULT_COMPANY_NUMBER, alias="companyNumber"),
    transaction_date: str | None = Query(default=None, alias="transactionDate"),
    description: str | None = Query(default=None),
    payroll_service: PaycorPayrollService = Depends(get_paycor_payroll_service),
    maconomy_service: MaconomyGeneralJournalService = Depends(get_maconomy_journal_service),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Fetch Paycor GL data, group by account number, and generate a summarized Maconomy journal."""
    try:
        gl_response = await payroll_service.get_general_ledger_with_employee(
            legal_entity_id=legal_entity_id,
            planner_id=planner_id,
        )

        records: list[dict[str, Any]] = (
            gl_response.get("records", [])
            if isinstance(gl_response, dict) and "records" in gl_response
            else gl_response
            if isinstance(gl_response, list)
            else []
        )

        if not records:
            await create_integration_log(
                session=db,
                settings=settings,
                status=IntegrationStatus.SKIPPED,
                action=IntegrationAction.CREATE,
                message=f"No GL records found for planner {planner_id}",
                paycor_planner_id=planner_id,
            )
            return {
                "plannerId": planner_id,
                "status": "SKIPPED",
                "message": f"No GL records found for planner {planner_id}",
            }

        grouped = group_gl_records_by_account(records=records)

        lines: list[dict[str, Any]] = []
        valid_accounts: list[tuple[str, int]] = []

        for acc_num, acc_records in grouped.items():
            summarized_line = summarize_account_gl_records(
                account_number=acc_num,
                records=acc_records,
                default_entry_date=transaction_date,
            )

            if summarized_line is None:
                LOGGER.info(
                    "Skipping zero-balance account %s in planner %s",
                    acc_num,
                    planner_id,
                )
                await create_integration_log(
                    session=db,
                    settings=settings,
                    status=IntegrationStatus.SKIPPED,
                    action=IntegrationAction.CREATE,
                    message=f"Account {acc_num} skipped: Net zero balance ($0.00)",
                    paycor_planner_id=planner_id,
                    account_number=acc_num,
                )
                continue

            lines.append(summarized_line)
            valid_accounts.append((acc_num, len(acc_records)))

        card_data = map_paycor_gl_to_maconomy_card(
            planner_id=planner_id,
            company_number=company_number,
            transaction_date=transaction_date,
            description=description,
        )

        validation = validate_journal_payload(card_data, lines)
        if not validation["should_create"]:
            await create_integration_log(
                session=db,
                settings=settings,
                status=IntegrationStatus.SKIPPED,
                action=IntegrationAction.CREATE,
                message=validation["skip_reason"],
                paycor_planner_id=planner_id,
            )
            return {
                "plannerId": planner_id,
                "status": "SKIPPED",
                "message": validation["skip_reason"],
                "linesCount": 0,
            }

        # Planner-specific journal creation
        creation_result_single_planner = await maconomy_service.create_journal_with_lines(
            card_data=validation["card_data"],
            lines=validation["lines"],
        )

        mac_journal_number = str(creation_result_single_planner.get("journalNumber") or "")
        mac_instance_id = str(creation_result_single_planner.get("instanceId") or "")

        for acc_num, raw_count in valid_accounts:
            mapping_record, _ = await create_pending_mapping(
                session=db,
                legal_entity_id=legal_entity_id,
                planner_id=planner_id,
                account_number=acc_num,
                lines_count=raw_count,
                run_type=run_type,
            )
            await complete_mapping(
                session=db,
                mapping=mapping_record,
                maconomy_journal_number=mac_journal_number,
                maconomy_instance_id=mac_instance_id,
                lines_count=raw_count,
            )
            await create_integration_log(
                session=db,
                settings=settings,
                status=IntegrationStatus.SUCCESS,
                action=IntegrationAction.CREATE,
                message=f"Created Maconomy journal {mac_journal_number} line for account {acc_num}",
                paycor_planner_id=planner_id,
                account_number=acc_num,
                journal_mapping_log=mapping_record,
            )

        return {
            "plannerId": planner_id,
            "status": "SUCCESS",
            "maconomyJournalNumber": mac_journal_number,
            "linesCount": len(lines),
            "accountsProcessed": len(valid_accounts),
        }

    except MaconomyGeneralJournalServiceError as exc:
        LOGGER.exception("Maconomy error creating journal for planner %s: %s", planner_id, exc)
        await create_integration_log(
            session=db,
            settings=settings,
            status=IntegrationStatus.FAILED,
            action=IntegrationAction.CREATE,
            message=f"Maconomy API error: {exc.message}",
            paycor_planner_id=planner_id,
        )
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    except Exception as exc:
        LOGGER.exception("Unexpected error creating journal for planner %s: %s", planner_id, exc)
        await create_integration_log(
            session=db,
            settings=settings,
            status=IntegrationStatus.FAILED,
            action=IntegrationAction.CREATE,
            message=f"Internal error: {exc}",
            paycor_planner_id=planner_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Internal error: {exc}",
        )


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
    legal_entity_id = DEFAULT_LEGAL_ENTITY_ID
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

        if not all_gl_records:
            return {
                "status": "SKIPPED",
                "message": "No GL records found across any Paycor payrun planners.",
                "plannersChecked": list(seen_planners),
            }

        grouped = group_gl_records_by_account_and_department(records=all_gl_records)

        lines: list[dict[str, Any]] = []
        valid_account_lines: list[tuple[str, str, str, int]] = []
        skipped_zero_accounts: list[str] = []

        primary_planner = next(iter(sorted(seen_planners)), "ALL")

        for (acc_num, dept_desc, entity_code), acc_records in grouped.items():
            # Skip unassigned or non-numeric account codes to prevent Maconomy line rejection
            if acc_num == "UNASSIGNED" or not acc_num.isdigit():
                skipped_zero_accounts.append(f"{acc_num} ({dept_desc}) [Invalid Account]")
                await create_integration_log(
                    session=db,
                    settings=settings,
                    status=IntegrationStatus.SKIPPED,
                    action=IntegrationAction.CREATE,
                    message=f"Account '{acc_num}' ({dept_desc}) skipped: Missing or non-numeric account code in Paycor GL.",
                    paycor_planner_id=primary_planner,
                    account_number=acc_num,
                )
                continue

            summarized_line = summarize_account_gl_records(
                account_number=acc_num,
                records=acc_records,
                default_entry_date=from_check_date,
                department_description=dept_desc,
                entity_name=entity_code,
            )

            if summarized_line is None:
                skipped_zero_accounts.append(f"{acc_num} ({dept_desc})")
                await create_integration_log(
                    session=db,
                    settings=settings,
                    status=IntegrationStatus.SKIPPED,
                    action=IntegrationAction.CREATE,
                    message=f"Account {acc_num} ({dept_desc}) skipped: Net zero balance ($0.00)",
                    paycor_planner_id=primary_planner,
                    account_number=acc_num,
                )
                continue

            lines.append(summarized_line)
            valid_account_lines.append((acc_num, dept_desc, entity_code, len(acc_records)))

        # ---- Pre-flight: Validate accounts exist in Maconomy Chart of Accounts ----
        shared_reconnect_token: str | None = None
        if lines:
            our_account_numbers: set[str] = {acc for acc, _, _, _ in valid_account_lines}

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
                    still_valid: list[tuple[str, str, str, int]] = []
                    for acc_num, dept_desc, entity_code, raw_count in valid_account_lines:
                        if acc_num in missing_accounts:
                            skipped_zero_accounts.append(f"{acc_num} ({dept_desc}) [Not in Maconomy]")
                            await create_integration_log(
                                session=db,
                                settings=settings,
                                status=IntegrationStatus.SKIPPED,
                                action=IntegrationAction.CREATE,
                                message=(
                                    f"Account {acc_num} ({dept_desc}) skipped: "
                                    "Account does not exist in Maconomy Chart of Accounts."
                                ),
                                paycor_planner_id=primary_planner,
                                account_number=acc_num,
                            )
                        else:
                            still_valid.append((acc_num, dept_desc, entity_code, raw_count))

                    valid_account_lines = still_valid
                    # If an account number doesn't exist in Maconomy, remove all its lines
                    lines = [l for l in lines if l.get("accountnumber") not in missing_accounts]

        if not lines:
            await create_integration_log(
                session=db,
                settings=settings,
                status=IntegrationStatus.SKIPPED,
                action=IntegrationAction.CREATE,
                message="All grouped account lines resulted in zero net balance. No journal created.",
                paycor_planner_id=primary_planner,
            )
            return {
                "status": "SKIPPED",
                "message": "All grouped account lines resulted in zero net balance.",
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

        for acc_num, dept_desc, entity_code, raw_count in valid_account_lines:
            # entrytext is capped at 100 chars in mapper — truncate dept_desc for accurate matching
            dept_key = dept_desc[:100] if dept_desc else ""
            # Check if this account + department line failed
            failed_entry = next(
                (
                    f for f in failed_lines
                    if f.get("accountnumber") == acc_num
                    and f.get("line", {}).get("entityname") == entity_code
                    and f.get("line", {}).get("entrytext") == dept_key
                ),
                None,
            )
            if not failed_entry:
                failed_entry = next(
                    (
                        f for f in failed_lines
                        if f.get("accountnumber") == acc_num
                        and f.get("line", {}).get("entityname") == entity_code
                    ),
                    None,
                )

            mapping_record, _ = await create_pending_mapping(
                session=db,
                legal_entity_id=legal_entity_id,
                planner_id=primary_planner,
                account_number=acc_num,
                entity_code=entity_code,
                lines_count=raw_count,
            )

            if failed_entry:
                # Record the failed line in DB
                await create_integration_log(
                    session=db,
                    settings=settings,
                    status=IntegrationStatus.FAILED,
                    action=IntegrationAction.CREATE,
                    message=f"Journal line failed for account {acc_num} ({dept_desc}): {failed_entry.get('error', 'Unknown error')}",
                    paycor_planner_id=primary_planner,
                    account_number=acc_num,
                    journal_mapping_log=mapping_record,
                )
            else:
                await complete_mapping(
                    session=db,
                    mapping=mapping_record,
                    maconomy_journal_number=mac_journal_number,
                    maconomy_instance_id=mac_instance_id,
                    entity_code=entity_code,
                    lines_count=raw_count,
                )
                await create_integration_log(
                    session=db,
                    settings=settings,
                    status=IntegrationStatus.SUCCESS,
                    action=IntegrationAction.CREATE,
                    message=f"Created Maconomy journal {mac_journal_number} line for account {acc_num} ({dept_desc})",
                    paycor_planner_id=primary_planner,
                    account_number=acc_num,
                    journal_mapping_log=mapping_record,
                )

        overall_status = (
            "PARTIAL_SUCCESS" if failed_lines and creation_result_batch.get("linesCount", 0) > 0
            else "SUCCESS" if not failed_lines
            else "FAILED"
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
