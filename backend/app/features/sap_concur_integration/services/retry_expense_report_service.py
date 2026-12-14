"""Retry eligible Concur reports and resume each from its Maconomy sheet state."""

import uuid
from collections import Counter
from datetime import date
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.features.sap_concur_integration.constants import (
    IntegrationAction,
    IntegrationStatus,
    ProcessingStage,
)
from app.features.sap_concur_integration.mappers import (
    map_owner_to_maconomy_employee,
)
from app.features.sap_concur_integration.services import (
    expensesheet_expensereport_mapping_service,
    integration_log_service,
)
from app.features.sap_concur_integration.services.integration_status_service import (
    build_line_stage_details,
    build_sheet_not_created_details,
    determine_final_stage,
    determine_final_workflow_status,
    truncate_error,
)
from app.features.sap_concur_integration.services.maconomy_services import (
    MaconomyService,
    MaconomyServiceError,
)
from app.features.sap_concur_integration.services.sap_concur_service import (
    SAPConcurService,
)


async def _save_retry_log(
    session: AsyncSession,
    report_id: str,
    integration_status: IntegrationStatus,
    message: str,
    processing_stage: ProcessingStage,
    employeeemail: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Write the single consolidated RETRY log row (FR-18/FR-19/FR-20)."""
    mapping = await expensesheet_expensereport_mapping_service.get_mapping_by_report_id(
        session, report_id
    )
    await integration_log_service.create_log(
        session,
        mapping_id=mapping.id if mapping else None,
        report_id=report_id,
        status=integration_status,
        action=IntegrationAction.RETRY_CREATE,
        message=message,
        employeeemail=employeeemail,
        processing_stage=processing_stage,
        details=details,
    )


async def _safe_retry_log(
    session: AsyncSession, **log_kwargs: Any
) -> None:
    """Non-fatal wrapper: a logging failure must never mask the outcome (FR-20)."""
    try:
        await _save_retry_log(session, **log_kwargs)
    except Exception:
        await integration_log_service.rollback_failed_write(session)


def _classify_sheet_state(
    sheet: dict[str, Any] | None,
) -> tuple[ProcessingStage | None, str | None, bool, bool, str | None]:
    """Derive the resume point from the live Maconomy sheet state (FR-7).

    Returns (resume_point, expensesheetnumber, submitted, approved,
    employeenumber). resume_point is None when no sheet exists (full path).
    """
    if not sheet:
        return None, None, False, False, None
    sheet_no = sheet.get("expensesheetnumber")
    submitted = bool(sheet.get("submitted"))
    approved = bool(sheet.get("approved"))
    employee_number = str(sheet.get("employeenumber") or "") or None
    if submitted and approved:
        return ProcessingStage.COMPLETED, sheet_no, submitted, approved, employee_number
    if submitted:
        # FR-7.2: submitted but not approved -> resume at approval only.
        return ProcessingStage.APPROVAL, sheet_no, submitted, approved, employee_number
    # FR-7.3: sheet exists, not submitted -> resume at line reconciliation.
    return ProcessingStage.EXPENSE_LINE_CREATION, sheet_no, submitted, approved, employee_number


async def retry_expense_report_sync(
    session: AsyncSession,
    *,
    start_date: date,
    end_date: date,
    request_id: uuid.UUID | None = None,
) -> tuple[dict[str, Any], bool]:
    request_id = request_id or uuid.uuid4()
    reports: list[dict[str, Any]] = []
    discovery_error = None
    async with integration_log_service.capture_execution_warnings(
        session, request_id=request_id
    ):
        try:
            candidates = await SAPConcurService().get_retry_candidate_expense_reports_from_sap_concur(
                start_date=start_date, end_date=end_date
            )
        except Exception as exc:
            discovery_error = truncate_error(exc) or type(exc).__name__
        else:
            maconomy_service = MaconomyService()
            for candidate in candidates:
                report_id = str(candidate["ID"]).strip()
                owner_login_id = str(candidate.get("OwnerLoginID") or "").strip()
                with integration_log_service.capture_report_warnings():
                    try:
                        outcome = await _run_retry_expense_report_sync(
                            session,
                            report_id_norm=report_id,
                            owner_login_id=owner_login_id,
                            maconomy_service=maconomy_service,
                        )
                    except Exception as exc:
                        await integration_log_service.rollback_failed_write(session)
                        outcome = await _fail_report(
                            session, report_id, owner_login_id, f"Retry processing failed: {exc}"
                        )
                reports.append(outcome)

        outcomes = Counter(report["status"] for report in reports)
        counts = {
            "matched": len(reports),
            "successful": outcomes[IntegrationStatus.SUCCESS.value],
            "partially_successful": outcomes[IntegrationStatus.PARTIALLY_SUCCESS.value],
            "failed": outcomes[IntegrationStatus.FAILED.value],
            "skipped": outcomes[IntegrationStatus.SKIPPED.value],
        }
        stage = ProcessingStage.COMPLETED if reports else ProcessingStage.REPORT_FETCH
        if discovery_error is not None:
            outcome_status = IntegrationStatus.FAILED
            message = "Unable to fetch eligible expense reports from SAP Concur."
        elif not reports:
            outcome_status = IntegrationStatus.SKIPPED
            message = "No approved and paid expense reports found for the selected dates."
        else:
            if counts["partially_successful"] or (counts["successful"] and counts["failed"]):
                outcome_status = IntegrationStatus.PARTIALLY_SUCCESS
            elif counts["failed"]:
                outcome_status = IntegrationStatus.FAILED
            elif counts["successful"]:
                outcome_status = IntegrationStatus.SUCCESS
            else:
                outcome_status = IntegrationStatus.SKIPPED
            message = (
                f'{counts["matched"]} reports: {counts["successful"]} successful, '
                f'{counts["partially_successful"]} partially successful, '
                f'{counts["failed"]} failed, {counts["skipped"]} skipped.'
            )

        execution = {
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "counts": counts,
        }
        details: dict[str, Any] = {"retry_execution": execution}
        if discovery_error is not None:
            details["error"] = discovery_error
        await integration_log_service.create_log(
            session,
            mapping_id=None,
            report_id="N/A",
            action=IntegrationAction.RETRY_CREATE,
            status=outcome_status,
            processing_stage=stage,
            message=message,
            details=details,
        )

    return {
        **execution,
        "request_id": str(request_id),
        "status": outcome_status.value,
        "message": message,
        "reports": reports,
    }, discovery_error is not None


async def _fail_report(
    session: AsyncSession,
    report_id: str,
    owner_login_id: str,
    message: str,
    stage: ProcessingStage = ProcessingStage.EXPENSE_SHEET_CREATION,
) -> dict[str, Any]:
    await _safe_retry_log(
        session,
        report_id=report_id,
        integration_status=IntegrationStatus.FAILED,
        message=message,
        processing_stage=stage,
        employeeemail=owner_login_id,
        details=build_sheet_not_created_details(message),
    )
    return {
        "report_id": report_id,
        "status": IntegrationStatus.FAILED.value,
        "resume_stage": stage.value,
        "message": message,
        "result": None,
    }


async def _run_retry_expense_report_sync(
    session: AsyncSession,
    *,
    report_id_norm: str,
    owner_login_id: str,
    maconomy_service: MaconomyService,
) -> dict[str, Any]:
    # --- Shared workflow locals (WO[#16.2] 4.4) ---
    abort_reason: str | None = None
    user_id: str | None = None
    employee_email = owner_login_id
    employee_number: str | None = None
    mapping = None
    existing_lines_count: int | None = None
    missing_lines_created = 0
    total = 0
    failure_count = 0
    line_results: dict[str, Any] = {
        "succeeded": [],
        "failed": [],
        "total": 0,
        "success_count": 0,
        "failure_count": 0,
    }

    # ============ Stage 2 — Maconomy sheet state (FR-6/FR-7) ============
    try:
        sheets = await maconomy_service.get_expense_sheets_by_report_ids(
            [report_id_norm]
        )
    except Exception as exc:
        return await _fail_report(
            session,
            report_id_norm,
            owner_login_id,
            f"Failed to fetch Maconomy expense sheets: {exc}",
            ProcessingStage.REPORT_FETCH,
        )

    sheet = next(
        (
            s
            for s in sheets
            if str(s.get("sap_report_id") or "").strip() == report_id_norm
        ),
        None,
    )
    resume_point, sheet_no, sheet_submitted, sheet_approved, employee_number = (
        _classify_sheet_state(sheet)
    )

    if resume_point == ProcessingStage.COMPLETED:
        # FR-7.1: already synchronized — stop; no duplicates created.
        message = (
            f"Expense report {report_id_norm} is already synchronized to "
            f"Maconomy (sheet {sheet_no} submitted and approved)"
        )
        await _safe_retry_log(
            session,
            report_id=report_id_norm,
            integration_status=IntegrationStatus.SKIPPED,
            message=message,
            processing_stage=ProcessingStage.COMPLETED,
            employeeemail=owner_login_id,
            details={
                "expense_sheet": {
                    "status": "CREATED",
                    "expensesheetnumber": sheet_no,
                    "error": None,
                },
                "expense_lines": build_line_stage_details(
                    line_results,
                    aborted_reason="Not evaluated — report already synchronized",
                ),
                "submission": {
                    "status": "ALREADY_SUBMITTED",
                    "submitted": True,
                    "error": None,
                },
                "approval": {
                    "status": "ALREADY_APPROVED",
                    "approved": True,
                    "error": None,
                },
                "retry": {
                    "resume_stage": ProcessingStage.COMPLETED.value,
                    "existing_lines": None,
                    "missing_lines_created": 0,
                },
            },
        )
        return {
            "report_id": report_id_norm,
            "status": IntegrationStatus.SKIPPED.value,
            "resume_stage": ProcessingStage.COMPLETED.value,
            "message": message,
            "result": {
                "expense_sheet_number": sheet_no,
                "submitted": True,
                "approved": True,
                "existing_lines": None,
                "missing_lines_created": 0,
            },
        }

    # ============ Stage 3 — full path only: no sheet exists (FR-8..FR-10) ============
    if resume_point is None:
        try:
            user_id = await SAPConcurService().get_user_id_by_login_id(
                owner_login_id=owner_login_id
            )
            report_detail = await SAPConcurService().get_report_by_id(
                report_id_norm, user_id, context_type="TRAVELER"
            )
        except Exception as exc:
            return await _fail_report(
                session,
                report_id_norm,
                owner_login_id,
                f"Failed to fetch SAP Concur report details: {exc}",
            )

        if report_detail is None:
            return await _fail_report(
                session, report_id_norm, owner_login_id, "SAP Concur report not found"
            )

        try:
            employees = await maconomy_service.get_employees_by_emails_from_maconomy(
                [owner_login_id]
            )
        except Exception as exc:
            return await _fail_report(
                session,
                report_id_norm,
                owner_login_id,
                f"Failed to fetch Maconomy employees: {exc}",
            )

        matched = map_owner_to_maconomy_employee(owner_login_id, employees)
        if matched is None:
            message = (
                f"No matching Maconomy employee found for OwnerLoginID: "
                f"{owner_login_id}"
            )
            await _safe_retry_log(
                session,
                report_id=report_id_norm,
                integration_status=IntegrationStatus.SKIPPED,
                message=message,
                processing_stage=ProcessingStage.EXPENSE_SHEET_CREATION,
                employeeemail=owner_login_id,
                details={
                    "expense_sheet": {
                        "status": "SKIPPED",
                        "expensesheetnumber": None,
                        "error": truncate_error(message),
                    },
                    "expense_lines": {
                        "status": "SKIPPED",
                        "error": "Not processed: no matching employee",
                    },
                    "submission": {
                        "status": "SKIPPED",
                        "error": "Not processed: no matching employee",
                    },
                    "approval": {
                        "status": "SKIPPED",
                        "error": "Not processed: no matching employee",
                    },
                },
            )
            return {
                "report_id": report_id_norm,
                "status": IntegrationStatus.SKIPPED.value,
                "resume_stage": ProcessingStage.EXPENSE_SHEET_CREATION.value,
                "message": message,
                "result": None,
            }
        employee_email = matched["email"]
        employee_number = matched["employeenumber"]

        # NFR-4 pre-create re-check: never race past a concurrently created sheet.
        try:
            recheck_sheets = await maconomy_service.get_expense_sheets_by_report_ids(
                [report_id_norm]
            )
        except Exception as exc:
            return await _fail_report(
                session,
                report_id_norm,
                owner_login_id,
                f"Failed to re-check Maconomy expense sheets before creation: {exc}",
            )

        recheck_sheet = next(
            (
                s
                for s in recheck_sheets
                if str(s.get("sap_report_id") or "").strip() == report_id_norm
            ),
            None,
        )
        if recheck_sheet is not None:
            # Adopt the concurrently created sheet; never create a duplicate.
            resume_point, sheet_no, sheet_submitted, sheet_approved, employee_number = (
                _classify_sheet_state(recheck_sheet)
            )
            if resume_point == ProcessingStage.COMPLETED:
                message = (
                    f"Expense report {report_id_norm} is already synchronized "
                    f"to Maconomy (sheet {sheet_no} submitted and approved)"
                )
                await _safe_retry_log(
                    session,
                    report_id=report_id_norm,
                    integration_status=IntegrationStatus.SKIPPED,
                    message=message,
                    processing_stage=ProcessingStage.COMPLETED,
                    employeeemail=owner_login_id,
                    details={
                        "expense_sheet": {
                            "status": "CREATED",
                            "expensesheetnumber": sheet_no,
                            "error": None,
                        },
                        "expense_lines": build_line_stage_details(
                            line_results,
                            aborted_reason="Not evaluated — report already synchronized",
                        ),
                        "submission": {
                            "status": "ALREADY_SUBMITTED",
                            "submitted": True,
                            "error": None,
                        },
                        "approval": {
                            "status": "ALREADY_APPROVED",
                            "approved": True,
                            "error": None,
                        },
                        "retry": {
                            "resume_stage": ProcessingStage.COMPLETED.value,
                            "existing_lines": None,
                            "missing_lines_created": 0,
                        },
                    },
                )
                return {
                    "report_id": report_id_norm,
                    "status": IntegrationStatus.SKIPPED.value,
                    "resume_stage": ProcessingStage.COMPLETED.value,
                    "message": message,
                    "result": {
                        "expense_sheet_number": sheet_no,
                        "submitted": True,
                        "approved": True,
                        "existing_lines": None,
                        "missing_lines_created": 0,
                    },
                }
        else:
            # Create the Maconomy expense sheet (FR-9; single create call — FR-10).
            try:
                maconomy_result = await maconomy_service.create_expense_sheet(
                    report_detail, employee_number=employee_number
                )
            except MaconomyServiceError as exc:
                return await _fail_report(
                    session,
                    report_id_norm,
                    owner_login_id,
                    f"Failed to create Maconomy expense sheet: {exc}",
                )

            try:
                records = maconomy_result["panes"]["card"]["records"]
                sheet_no = records[0]["data"]["expensesheetnumber"]
            except (KeyError, TypeError, IndexError) as exc:
                raise MaconomyServiceError(
                    "Invalid Maconomy expense sheet response"
                ) from exc

            if not isinstance(sheet_no, str) or not sheet_no.strip():
                raise MaconomyServiceError("Invalid Maconomy expense sheet response")

            sheet_submitted = False
            sheet_approved = False
            resume_point = ProcessingStage.EXPENSE_LINE_CREATION

    # --- Ensure mapping row exists (full + resume paths; sheet is known) ---
    mapping = await expensesheet_expensereport_mapping_service.get_mapping_by_report_id(
        session, report_id_norm
    )
    if mapping is None:
        mapping = await expensesheet_expensereport_mapping_service.create_mapping(
            session,
            sap_concur_expensereport_id=report_id_norm,
            maconomy_expensesheet_no=sheet_no,
            maconomy_employee_number=employee_number,
        )

    mapping_id = mapping.id if mapping is not None else None

    # ============ Stage 4 — line reconcile (FR-11..FR-15) ============
    # Skipped entirely on the approval-only resume path (FR-7.2).
    if resume_point != ProcessingStage.APPROVAL:
        if user_id is None:
            try:
                user_id = await SAPConcurService().get_user_id_by_login_id(
                    owner_login_id=owner_login_id
                )
            except Exception as exc:
                abort_reason = f"Failed to retrieve SAP Concur user ID: {exc}"

        concur_expenses: list[dict[str, Any]] = []
        if abort_reason is None:
            try:
                concur_expenses = await SAPConcurService().get_expenses_by_report_id(
                    report_id=report_id_norm,
                    user_id=user_id,
                    context_type="TRAVELER",
                )
            except Exception as exc:
                abort_reason = f"Failed to retrieve SAP Concur expenses: {exc}"

        existing_line_rows: list[dict[str, Any]] = []
        if abort_reason is None:
            try:
                existing_line_rows = (
                    await maconomy_service.get_expense_sheet_lines_by_expensesheetnumber(
                        sheet_no
                    )
                )
            except MaconomyServiceError as exc:
                abort_reason = (
                    f"Failed to retrieve Maconomy expense sheet lines: {exc}"
                )

        if abort_reason is None:
            existing_ids = {
                str(r.get("expensesheetlinetext10") or "").strip()
                for r in existing_line_rows
                if str(r.get("expensesheetlinetext10") or "").strip()
            }
            existing_lines_count = len(existing_ids)
            missing_expenses = [
                e
                for e in concur_expenses
                if str(e.get("expenseId") or "").strip() not in existing_ids
            ]

            if not missing_expenses:
                # FR-14: all lines already synchronized - proceed per submission state.
                line_results = {
                    "succeeded": [
                        {
                            "expense_id": r.get("expensesheetlinetext10"),
                            "line_number": r.get("linenumber"),
                        }
                        for r in existing_line_rows
                        if str(r.get("expensesheetlinetext10") or "").strip()
                        in existing_ids
                    ],
                    "failed": [],
                    "total": len(concur_expenses),
                    "success_count": len(concur_expenses),
                    "failure_count": 0,
                }
                missing_lines_created = 0
            else:
                # FR-15: create ONLY the missing lines (duplicate prevention).
                try:
                    line_results = await maconomy_service.create_expense_line_items(
                        expense_sheet_number=sheet_no,
                        expense_data=missing_expenses,
                        employee_number=employee_number,
                        report_id=report_id_norm,
                        user_id=user_id,
                        context_type="TRAVELER",
                    )
                except MaconomyServiceError as exc:
                    abort_reason = (
                        f"Failed to create Maconomy expense line items: {exc}"
                    )
                else:
                    missing_lines_created = int(line_results.get("success_count", 0))

            # Metadata merge (never clobber lines recorded by earlier attempts).
            if abort_reason is None and mapping_id is not None:
                new_meta = {
                    str(entry.get("expense_id")): str(entry.get("line_number"))
                    for entry in line_results.get("succeeded", [])
                    if entry.get("expense_id") and entry.get("line_number")
                }
                if new_meta:
                    try:
                        merged_meta = {
                            **(mapping.expense_line_metadata or {}),
                            **new_meta,
                        }
                        await expensesheet_expensereport_mapping_service.update_mapping_metadata(
                            session,
                            mapping_id=mapping_id,
                            expense_line_metadata=merged_meta,
                        )
                    except Exception:
                        await integration_log_service.rollback_failed_write(session)
                        integration_log_service.record_warning(
                            "LINE_MAPPING_UPDATE_FAILED",
                            ProcessingStage.EXPENSE_LINE_CREATION,
                            "Could not save expense line mapping metadata.",
                        )

        total = int(line_results.get("total", 0))
        failure_count = int(line_results.get("failure_count", 0))

    # ============ Stage 5 — submit (FR-16/FR-17; idempotent) ============
    submission: dict[str, Any] = {
        "expense_sheet_number": sheet_no,
        "submitted": False,
        "status": "SKIPPED",
        "message": "",
    }

    if sheet_submitted:
        # FR-7.2 state-based skip — no submit call.
        submission = {
            "expense_sheet_number": sheet_no,
            "submitted": True,
            "status": "ALREADY_SUBMITTED",
            "message": "Expense sheet already submitted",
        }
    elif abort_reason is not None:
        submission["message"] = f"Submission skipped: {abort_reason}"
    elif not sheet_no:
        submission["message"] = "Submission skipped: no expense sheet number"
    elif failure_count > 0:
        submission["message"] = (
            f"Submission skipped: {failure_count}/{total} expense line(s) failed"
        )
    else:
        try:
            submission = await maconomy_service.submit_expense_sheet(sheet_no)
        except MaconomyServiceError as exc:
            submission.update(
                {"submitted": False, "status": "FAILED", "message": str(exc)}
            )
        except Exception as exc:  # never reach the outer catch-all
            submission.update(
                {"submitted": False, "status": "FAILED", "message": str(exc)}
            )

    submit_log_status = {
        "SUBMITTED": IntegrationStatus.SUCCESS,
        "ALREADY_SUBMITTED": IntegrationStatus.SKIPPED,
        "FAILED": IntegrationStatus.FAILED,
        "SKIPPED": IntegrationStatus.SKIPPED,
    }.get(str(submission.get("status", "")), IntegrationStatus.FAILED)

    # ============ Stage 6 — approve (FR-16/FR-17; idempotent) ============
    approval: dict[str, Any] = {
        "expense_sheet_number": sheet_no,
        "approved": False,
        "status": "SKIPPED",
        "message": "",
    }

    if sheet_approved:
        approval = {
            "expense_sheet_number": sheet_no,
            "approved": True,
            "status": "ALREADY_APPROVED",
            "message": "Expense sheet already approved",
        }
    elif abort_reason is not None:
        approval["message"] = f"Approval skipped: {abort_reason}"
    elif not sheet_no:
        approval["message"] = "Approval skipped: no expense sheet number"
    elif failure_count > 0:
        approval["message"] = (
            f"Approval skipped: {failure_count}/{total} expense line(s) failed"
        )
    elif str(submission.get("status", "")) not in {"SUBMITTED", "ALREADY_SUBMITTED"}:
        approval["message"] = (
            "Approval skipped: submission status "
            f"{submission.get('status', '')}"
        )
    else:
        try:
            approval = await maconomy_service.approve_expense_sheet(sheet_no)
        except MaconomyServiceError as exc:
            approval.update(
                {"approved": False, "status": "FAILED", "message": str(exc)}
            )
        except Exception as exc:  # never reach the outer catch-all
            approval.update(
                {"approved": False, "status": "FAILED", "message": str(exc)}
            )

    approve_log_status = {
        "APPROVED": IntegrationStatus.SUCCESS,
        "ALREADY_APPROVED": IntegrationStatus.SKIPPED,
        "FAILED": IntegrationStatus.FAILED,
        "SKIPPED": IntegrationStatus.SKIPPED,
    }.get(str(approval.get("status", "")), IntegrationStatus.FAILED)

    # ============ Stage 7 — persist mapping stage columns (FR-18) ============
    if mapping_id is not None:
        try:
            await expensesheet_expensereport_mapping_service.update_mapping_submission_status(
                session,
                mapping_id=mapping_id,
                status=submit_log_status,
            )
        except Exception:
            await integration_log_service.rollback_failed_write(session)
            integration_log_service.record_warning(
                "SUBMISSION_MAPPING_UPDATE_FAILED",
                ProcessingStage.SUBMISSION,
                "Could not save the submission outcome to the mapping.",
            )
        try:
            await expensesheet_expensereport_mapping_service.update_mapping_approval_status(
                session,
                mapping_id=mapping_id,
                status=approve_log_status,
            )
        except Exception:
            await integration_log_service.rollback_failed_write(session)
            integration_log_service.record_warning(
                "APPROVAL_MAPPING_UPDATE_FAILED",
                ProcessingStage.APPROVAL,
                "Could not save the approval outcome to the mapping.",
            )

    # ============ Stage 8 — final status + ONE consolidated log (FR-19/FR-27) ============
    submission_status = str(submission.get("status", ""))
    approval_status = str(approval.get("status", ""))

    if abort_reason is not None:
        final_status = IntegrationStatus.PARTIALLY_SUCCESS
        final_stage = ProcessingStage.EXPENSE_LINE_CREATION
        final_message = (
            f"Expense sheet {sheet_no} exists but the retry workflow aborted "
            f"before completion.\n{abort_reason}"
        )
    else:
        final_status, final_reason = determine_final_workflow_status(
            sheet_created=True,
            total_lines=total,
            failure_count=failure_count,
            submission_status=submission_status,
            approval_status=approval_status,
        )
        final_stage = determine_final_stage(
            failure_count=failure_count,
            submission_status=submission_status,
            approval_status=approval_status,
        )
        base_message = (
            f"Retry resumed report {report_id_norm} successfully "
            f"(sheet {sheet_no}: {existing_lines_count} existing line(s), "
            f"{missing_lines_created} created"
        )
        stage_parts: list[str] = []
        if str(submission.get("status", "")) in {"SUBMITTED", "ALREADY_SUBMITTED"}:
            stage_parts.append("submitted")
        if str(approval.get("status", "")) in {"APPROVED", "ALREADY_APPROVED"}:
            stage_parts.append("approved")
        if final_status is IntegrationStatus.SUCCESS:
            final_message = f"{base_message}, {', '.join(stage_parts)})"
        else:
            final_message = f"{base_message})\n{final_reason}"

    log_details: dict[str, Any] = {
        "expense_sheet": {
            "status": "CREATED",
            "expensesheetnumber": sheet_no,
            "error": None,
        },
        "expense_lines": build_line_stage_details(
            line_results,
            aborted_reason=abort_reason
            if abort_reason is not None
            else (
                "Line stage skipped: resume path is approval-only"
                if resume_point == ProcessingStage.APPROVAL
                else None
            ),
        ),
        "submission": {
            "status": submission_status or "SKIPPED",
            "submitted": bool(submission.get("submitted")),
            "error": truncate_error(submission.get("message"))
            if submission_status in {"FAILED", "SKIPPED"}
            else None,
        },
        "approval": {
            "status": approval_status or "SKIPPED",
            "approved": bool(approval.get("approved")),
            "error": truncate_error(approval.get("message"))
            if approval_status in {"FAILED", "SKIPPED"}
            else None,
        },
        "retry": {
            "resume_stage": final_stage.value,
            "existing_lines": existing_lines_count,
            "missing_lines_created": missing_lines_created,
        },
    }

    await _safe_retry_log(
        session,
        report_id=report_id_norm,
        integration_status=final_status,
        message=final_message,
        processing_stage=final_stage,
        employeeemail=employee_email,
        details=log_details,
    )

    return {
        "report_id": report_id_norm,
        "status": final_status.value,
        "resume_stage": final_stage.value,
        "message": final_message,
        "result": {
            "expense_sheet_number": sheet_no,
            "submitted": bool(submission.get("submitted")),
            "approved": bool(approval.get("approved")),
            "existing_lines": existing_lines_count,
            "missing_lines_created": missing_lines_created,
        },
    }
