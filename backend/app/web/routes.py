import uuid
from datetime import date, timedelta
from typing import Annotated
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.authentication.dependencies import AuthenticatedUser
from app.authentication.security import (
    ensure_csrf_token,
    valid_csrf_token,
)
from app.core.config import get_settings
from app.db.session import get_db
from app.features.integration_services.constants import IntegrationServiceIdentifier
from app.features.integration_services.models import IntegrationService
from app.features.hubspot_contact_consolidated_integration.models import (
    ConsolidationRunLog,
)
from app.features.maconomy_caseware_cloud_intergration.models import (
    MaconomyCasewareRequestLog,
)
from app.features.paycor_integration.models import (
    PaycorIntegrationLog,
    PaycorTimesheetIntegrationLog,
)
from app.features.paycor_payroll_integration.models import (
    PaycorPayrollIntegrationLog,
    PaycorPayrollJournalMappingLog,
)
from app.features.sap_concur_employee_integration.models.employee_sync_tracking import (
    EmployeeSyncLog,
)
from app.features.sap_concur_engagements_and_tasks_integration.models.integration_log import (
    SAPConcurEngagementTaskIntegrationLog,
)
from app.features.sap_concur_integration.models import SAPConcurIntegrationLog
from app.features.sap_concur_invoice_integration.models import (
    SAPConcurInvoiceIntegrationLog,
)
from app.features.sap_concur_invoice_integration_v2.models import (
    SAPConcurInvoiceIntegrationLogV2,
)
from app.features.sap_concur_vendor_integration.models.integration_log import (
    SAPConcurVendorIntegrationLog,
)
from app.features.user_activity.models import UserActivityLog
from app.features.user_activity.services import log_activity
from app.features.xcm_cch_axcess_integration.models import XCMCCHIntegrationRunLog
from app.features.xcm_cch_client_scoped_integration.models import (
    XCMCCHClientScopedRunLog,
)
from app.web.templating import templates

router = APIRouter(tags=["dashboard"])

_PAYCOR_INTEGRATION_IDENTIFIERS = {
    "PAYCOR_SYNC_EMPLOYEES",
    IntegrationServiceIdentifier.PAYCOR_SYNC_EMPLOYEES.value,
}


@router.get("/", include_in_schema=False)
async def index() -> RedirectResponse:
    return RedirectResponse(url="/dashboard", status_code=307)


@router.get(
    "/dashboard",
    response_class=HTMLResponse,
    name="dashboard",
    include_in_schema=False,
)
async def dashboard(
    request: Request,
    current_user: AuthenticatedUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> HTMLResponse:
    result = await session.execute(
        select(IntegrationService)
        .where(
            IntegrationService.is_deleted.is_(False),
            IntegrationService.identifier_unique_name != "MACONOMY_HUBSPOT_SYNC",
        )
        .order_by(IntegrationService.display_name)
    )
    integrations = list(result.scalars().all())
    flash_message = request.session.pop("flash_message", None)
    flash_category = request.session.pop("flash_category", "success")

    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "current_user": current_user,
            "csrf_token": ensure_csrf_token(request),
            "integrations": integrations,
            "active_count": sum(service.is_active for service in integrations),
            "flash_message": flash_message,
            "flash_category": flash_category,
        },
    )


@router.post(
    "/integrations/{integration_id}/status",
    name="update_integration_status",
    include_in_schema=False,
)
async def update_integration_status(
    integration_id: uuid.UUID,
    request: Request,
    current_user: AuthenticatedUser,
    csrf_token: Annotated[str, Form(min_length=1)],
    is_active: Annotated[bool, Form()],
    session: Annotated[AsyncSession, Depends(get_db)],
    return_to: Annotated[str | None, Form()] = None,
) -> RedirectResponse:
    if not valid_csrf_token(request, csrf_token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired form token.",
        )

    result = await session.execute(
        select(IntegrationService).where(
            IntegrationService.id == integration_id,
            IntegrationService.is_deleted.is_(False),
            IntegrationService.identifier_unique_name != "MACONOMY_HUBSPOT_SYNC",
        )
    )
    integration = result.scalar_one_or_none()
    if integration is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Integration service not found.",
        )

    integration.is_active = is_active
    integration.updated_on_utc = func.now()
    await session.commit()

    await log_activity(
        session,
        action="enabled_service" if is_active else "disabled_service",
        user=current_user.username,
        service=integration.identifier_unique_name,
        status="SUCCESS",
    )

    state = "activated" if is_active else "inactivated"
    request.session["flash_message"] = (
        f"{integration.display_name} was {state} successfully."
    )
    request.session["flash_category"] = "success"
    destination = (
        request.url_for("integration_logs", integration_id=integration.id)
        if return_to == "integration"
        else request.url_for("dashboard")
    )
    return RedirectResponse(
        destination, status_code=status.HTTP_303_SEE_OTHER
    )


@router.post(
    "/integrations/{integration_id}/sync-job",
    name="sync_caseware_job",
    include_in_schema=False,
)
async def sync_caseware_job(
    integration_id: uuid.UUID,
    request: Request,
    current_user: AuthenticatedUser,
    csrf_token: Annotated[str, Form(min_length=1)],
    job_number: Annotated[str, Form(min_length=1, max_length=100)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> RedirectResponse:
    if not valid_csrf_token(request, csrf_token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired form token.",
        )

    result = await session.execute(
        select(IntegrationService).where(
            IntegrationService.id == integration_id,
            IntegrationService.identifier_unique_name.in_(
                (
                    IntegrationServiceIdentifier.MACONOMY_CASEWARE_CLOUD_SYNC.value,
                    IntegrationServiceIdentifier.MACONOMY_CCH_XCM_TASK_MAPPING.value,
                    IntegrationServiceIdentifier.MACONOMY_CCH_XCM_CLIENT_SCOPED.value,
                )
            ),
            IntegrationService.is_deleted.is_(False),
        )
    )
    integration = result.scalar_one_or_none()
    if integration is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job synchronization integration service not found.",
        )

    redirect = RedirectResponse(
        request.url_for("integration_logs", integration_id=integration.id),
        status_code=status.HTTP_303_SEE_OTHER,
    )
    normalized_job_number = job_number.strip()
    if not normalized_job_number:
        _set_flash(request, "Enter a valid Maconomy job number.", "danger")
        return redirect

    settings = get_settings()
    is_caseware = (
        integration.identifier_unique_name
        == IntegrationServiceIdentifier.MACONOMY_CASEWARE_CLOUD_SYNC.value
    )
    is_client_scoped_cch = (
        integration.identifier_unique_name
        == IntegrationServiceIdentifier.MACONOMY_CCH_XCM_CLIENT_SCOPED.value
    )
    sync_path = (
        f"{settings.api_v1_prefix.rstrip('/')}/maconomy-caseware-cloud/sync-job"
        if is_caseware
        else (
            f"{settings.api_v1_prefix.rstrip('/')}/xcm-cch-client-scoped/sync"
            if is_client_scoped_cch
            else (
                f"{settings.api_v1_prefix.rstrip('/')}/xcm-cch-axcess/"
                "maconomy-tax-engagements/retry-cch-task-mapping"
            )
        )
    )
    request_payload: dict[str, object] = (
        {"jobnumbers": [normalized_job_number]}
        if is_client_scoped_cch
        else {"jobnumber": normalized_job_number}
    )
    try:
        async with httpx.AsyncClient(
            base_url=settings.scheduler_api_url,
            headers={
                "X-API-KEY": settings.scheduler_api_key.get_secret_value(),
                "X-Request-ID": str(request.state.request_id),
                "Accept": "*/*",
            },
            timeout=httpx.Timeout(settings.scheduler_request_timeout_seconds),
        ) as client:
            response = await client.post(
                sync_path,
                json=request_payload,
            )
    except httpx.RequestError:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data={"job_number": normalized_job_number, "integration_id": str(integration.id)},
            status="FAILED",
        )
        _set_flash(
            request,
            "The integration API could not be reached. Please try again.",
            "danger",
        )
        return redirect

    payload_value = _json_response_value(response)
    payload = payload_value if isinstance(payload_value, dict) else {}
    if not response.is_success:
        _set_flash(
            request,
            _internal_api_error(payload, response.status_code),
            "danger",
        )
        return redirect

    if is_client_scoped_cch:
        jobs = payload_value if isinstance(payload_value, list) else []
        if not jobs:
            _set_flash(
                request,
                f"Job {normalized_job_number} did not require CCH client sync "
                "or was not eligible.",
                "warning",
            )
            return redirect

        job = jobs[0] if isinstance(jobs[0], dict) else {}
        eligibility = job.get("eligibility")
        if (
            isinstance(eligibility, dict)
            and eligibility.get("status") == "ineligible"
        ):
            reason = eligibility.get("reason")
            _set_flash(
                request,
                str(reason or f"Engagement {normalized_job_number} is not eligible to sync with CCH."),
                "warning",
            )
            return redirect

        failure_message = _client_scoped_job_failure(job)
        if failure_message:
            _set_flash(
                request,
                f"Job {normalized_job_number}: {failure_message}",
                "danger",
            )
            return redirect
        success_message = (
            f"Job {normalized_job_number} was synchronized with CCH/XCM "
            "successfully."
        )
    elif is_caseware:
        sync_action = str(payload.get("syncAction", "completed"))
        if sync_action.upper() == "FAILED":
            message = str(
                payload.get("syncError")
                or "The job could not be synchronized."
            )
            _set_flash(
                request,
                f"Job {normalized_job_number}: {message}",
                "danger",
            )
            return redirect
        success_message = (
            f"Job {normalized_job_number} sync completed "
            f"({sync_action.replace('_', ' ').title()})."
        )
    else:
        success_message = (
            f"Job {normalized_job_number} was synchronized with CCH/XCM "
            "successfully."
        )

    await log_activity(
        session,
        action="manual_retry",
        user=current_user.username,
        service=integration.identifier_unique_name,
        data={"job_number": normalized_job_number, "integration_id": str(integration.id)},
        status="SUCCESS",
    )
    _set_flash(request, success_message, "success")
    return redirect


@router.post(
    "/integrations/{integration_id}/retry-paycor-employee",
    name="retry_paycor_employee",
    include_in_schema=False,
)
async def retry_paycor_employee(
    integration_id: uuid.UUID,
    request: Request,
    current_user: AuthenticatedUser,
    csrf_token: Annotated[str, Form(min_length=1)],
    retry_action: Annotated[str, Form(min_length=1)],
    session: Annotated[AsyncSession, Depends(get_db)],
    paycor_employee_number: Annotated[str | None, Form(max_length=100)] = None,
) -> RedirectResponse:
    """Manually retry a Paycor employee create or update synchronization."""
    if not valid_csrf_token(request, csrf_token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired form token.",
        )

    result = await session.execute(
        select(IntegrationService).where(
            IntegrationService.id == integration_id,
            IntegrationService.identifier_unique_name.in_(
                _PAYCOR_INTEGRATION_IDENTIFIERS
            ),
            IntegrationService.is_deleted.is_(False),
        )
    )
    integration = result.scalar_one_or_none()
    if integration is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Paycor employee synchronization integration service not found.",
        )

    redirect = RedirectResponse(
        request.url_for("integration_logs", integration_id=integration.id),
        status_code=status.HTTP_303_SEE_OTHER,
    )
    settings = get_settings()

    if retry_action == "sync_concur":
        sync_path = (
            f"{settings.api_v1_prefix.rstrip('/')}/sap-concur-employees/sync-cycle"
        )
        activity_data = {
            "retry_action": retry_action,
            "integration_id": str(integration.id),
        }
        try:
            async with httpx.AsyncClient(
                base_url=settings.scheduler_api_url,
                headers={
                    "X-API-KEY": settings.scheduler_api_key.get_secret_value(),
                    "X-Request-ID": str(request.state.request_id),
                    "Accept": "*/*",
                },
                timeout=httpx.Timeout(settings.scheduler_request_timeout_seconds),
            ) as client:
                response = await client.post(sync_path)
        except httpx.RequestError:
            await log_activity(
                session,
                action="manual_retry",
                user=current_user.username,
                service=integration.identifier_unique_name,
                data=activity_data,
                status="FAILED",
            )
            _set_flash(
                request,
                "The SAP Concur employee synchronization API could not be reached. Please try again.",
                "danger",
            )
            return redirect

        payload_value = _json_response_value(response)
        payload = payload_value if isinstance(payload_value, dict) else {}
        if not response.is_success:
            await log_activity(
                session,
                action="manual_retry",
                user=current_user.username,
                service=integration.identifier_unique_name,
                data=activity_data,
                status="FAILED",
            )
            _set_flash(
                request,
                _internal_api_error(payload, response.status_code),
                "danger",
            )
            return redirect

        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="SUCCESS",
        )
        updated_cnt = payload.get("updated", 0)
        skipped_cnt = payload.get("skipped", 0)
        failed_cnt = payload.get("failed", 0)
        _set_flash(
            request,
            (
                f"Maconomy to SAP Concur employee sync completed successfully "
                f"(Updated: {updated_cnt}, Skipped: {skipped_cnt}, Failed: {failed_cnt})."
            ),
            "success",
        )
        return redirect

    normalized_employee_number = (
        paycor_employee_number.strip() if paycor_employee_number else ""
    )
    if not normalized_employee_number:
        _set_flash(
            request,
            "Enter a valid Paycor employee number.",
            "danger",
        )
        return redirect

    paths_by_action = {
        "create": "sync-with-maconomy",
        "update": "update-with-maconomy",
    }
    endpoint_action = paths_by_action.get(retry_action)
    if endpoint_action is None:
        _set_flash(request, "Select a valid Paycor retry action.", "danger")
        return redirect

    encoded_employee_number = quote(
        normalized_employee_number,
        safe="",
    )
    sync_path = (
        f"{settings.api_v1_prefix.rstrip('/')}/paycor/employees/"
        f"by-number/{encoded_employee_number}/{endpoint_action}"
    )
    activity_data = {
        "paycor_employee_number": (
            normalized_employee_number
        ),
        "retry_action": retry_action,
        "integration_id": str(integration.id),
    }
    try:
        async with httpx.AsyncClient(
            base_url=settings.scheduler_api_url,
            headers={
                "X-API-KEY": settings.scheduler_api_key.get_secret_value(),
                "X-Request-ID": str(request.state.request_id),
                "Accept": "*/*",
            },
            timeout=httpx.Timeout(settings.scheduler_request_timeout_seconds),
        ) as client:
            response = await client.post(sync_path)
    except httpx.RequestError:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="FAILED",
        )
        _set_flash(
            request,
            "The Paycor integration API could not be reached. Please try again.",
            "danger",
        )
        return redirect

    payload_value = _json_response_value(response)
    payload = payload_value if isinstance(payload_value, dict) else {}
    if not response.is_success:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="FAILED",
        )
        _set_flash(
            request,
            _internal_api_error(payload, response.status_code),
            "danger",
        )
        return redirect

    await log_activity(
        session,
        action="manual_retry",
        user=current_user.username,
        service=integration.identifier_unique_name,
        data=activity_data,
        status="SUCCESS",
    )
    operation = "create" if retry_action == "create" else "update"
    _set_flash(
        request,
        "Paycor employee "
        f"{normalized_employee_number} {operation} retry "
        "completed successfully.",
        "success",
    )
    return redirect


@router.post(
    "/integrations/{integration_id}/retry-paycor-timesheets",
    name="retry_paycor_timesheets",
    include_in_schema=False,
)
async def retry_paycor_timesheets(
    integration_id: uuid.UUID,
    request: Request,
    current_user: AuthenticatedUser,
    csrf_token: Annotated[str, Form(min_length=1)],
    start_date: Annotated[str, Form(min_length=10, max_length=10)],
    end_date: Annotated[str, Form(min_length=10, max_length=10)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> RedirectResponse:
    """Manually retry complete Maconomy timesheet source weeks."""

    if not valid_csrf_token(request, csrf_token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired form token.",
        )

    result = await session.execute(
        select(IntegrationService).where(
            IntegrationService.id == integration_id,
            IntegrationService.identifier_unique_name
            == IntegrationServiceIdentifier
            .PAYCOR_SYNC_TIMESHEETS.value,
            IntegrationService.is_deleted.is_(False),
        )
    )
    integration = result.scalar_one_or_none()

    if integration is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                "Paycor timesheet synchronization "
                "integration service not found."
            ),
        )

    redirect = RedirectResponse(
        request.url_for(
            "integration_logs",
            integration_id=integration.id,
        ),
        status_code=status.HTTP_303_SEE_OTHER,
    )

    try:
        parsed_start_date = date.fromisoformat(
            start_date.strip()
        )
        parsed_end_date = date.fromisoformat(
            end_date.strip()
        )
    except ValueError:
        _set_flash(
            request,
            "Enter valid start and end dates.",
            "danger",
        )
        return redirect

    inclusive_days = (
        parsed_end_date - parsed_start_date
    ).days + 1

    if (
        parsed_end_date < parsed_start_date
        or inclusive_days % 7 != 0
        or inclusive_days > 21
        or parsed_start_date.weekday() != 0
        or parsed_end_date.weekday() != 6
    ):
        _set_flash(
            request,
            "Select one to three complete "
            "Monday-through-Sunday weeks.",
            "danger",
        )
        return redirect

    settings = get_settings()
    sync_path = (
        f"{settings.api_v1_prefix.rstrip('/')}"
        "/paycor/timesheets/paygrid-by-daterange"
    )
    activity_data = {
        "start_date": parsed_start_date.isoformat(),
        "end_date": parsed_end_date.isoformat(),
        "integration_id": str(integration.id),
    }

    try:
        async with httpx.AsyncClient(
            base_url=settings.scheduler_api_url,
            headers={
                "X-API-KEY": (
                    settings.scheduler_api_key
                    .get_secret_value()
                ),
                "X-Request-ID": str(
                    request.state.request_id
                ),
                "Accept": "*/*",
            },
            timeout=httpx.Timeout(
                settings.scheduler_request_timeout_seconds
            ),
        ) as client:
            response = await client.post(
                sync_path,
                params={
                    "start_date": (
                        parsed_start_date.isoformat()
                    ),
                    "end_date": (
                        parsed_end_date.isoformat()
                    ),
                },
            )
    except httpx.RequestError:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="FAILED",
        )
        _set_flash(
            request,
            "The Paycor timesheet integration API could "
            "not be reached. Please try again.",
            "danger",
        )
        return redirect

    payload_value = _json_response_value(response)
    payload = (
        payload_value
        if isinstance(payload_value, dict)
        else {}
    )

    if not response.is_success:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="FAILED",
        )
        _set_flash(
            request,
            _internal_api_error(
                payload,
                response.status_code,
            ),
            "danger",
        )
        return redirect

    await log_activity(
        session,
        action="manual_retry",
        user=current_user.username,
        service=integration.identifier_unique_name,
        data=activity_data,
        status="SUCCESS",
    )
    batch_count = payload.get("batchCount", 0)
    _set_flash(
        request,
        "Paycor timesheet retry completed for "
        f"{batch_count} batch(es).",
        "success",
    )
    return redirect


@router.post(
    "/integrations/{integration_id}/retry-paycor-payroll",
    name="retry_paycor_payroll",
    include_in_schema=False,
)
async def retry_paycor_payroll(
    integration_id: uuid.UUID,
    request: Request,
    current_user: AuthenticatedUser,
    csrf_token: Annotated[str, Form(min_length=1)],
    from_check_date: Annotated[str, Form(min_length=10, max_length=10)],
    to_check_date: Annotated[str | None, Form()] = None,
    session: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Manually sync/retry Paycor payroll payruns for a specific check date range."""
    if not valid_csrf_token(request, csrf_token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired form token.",
        )

    result = await session.execute(
        select(IntegrationService).where(
            IntegrationService.id == integration_id,
            IntegrationService.identifier_unique_name
            == IntegrationServiceIdentifier.PAYCOR_PAYROLL_JOURNAL_SYNC.value,
            IntegrationService.is_deleted.is_(False),
        )
    )
    integration = result.scalar_one_or_none()

    if integration is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Paycor payroll synchronization integration service not found.",
        )

    redirect = RedirectResponse(
        request.url_for(
            "integration_logs",
            integration_id=integration.id,
        ),
        status_code=status.HTTP_303_SEE_OTHER,
    )

    try:
        parsed_from_date = date.fromisoformat(from_check_date.strip())
        parsed_to_date = (
            date.fromisoformat(to_check_date.strip())
            if to_check_date and to_check_date.strip()
            else None
        )
    except ValueError:
        _set_flash(
            request,
            "Enter valid check dates in YYYY-MM-DD format.",
            "danger",
        )
        return redirect

    if parsed_to_date and parsed_to_date < parsed_from_date:
        _set_flash(
            request,
            "To check date cannot be earlier than From check date.",
            "danger",
        )
        return redirect

    settings = get_settings()
    sync_path = f"{settings.api_v1_prefix.rstrip('/')}/paycor/payroll/sync-payroll-to-maconomy"
    
    formatted_from = f"{parsed_from_date.isoformat()}T00:00:00"
    params: dict[str, str] = {"fromCheckDate": formatted_from}
    if parsed_to_date:
        params["toCheckDate"] = f"{parsed_to_date.isoformat()}T23:59:59"

    activity_data = {
        "from_check_date": formatted_from,
        "to_check_date": params.get("toCheckDate"),
        "integration_id": str(integration.id),
    }

    try:
        async with httpx.AsyncClient(
            base_url=settings.scheduler_api_url,
            headers={
                "X-API-KEY": settings.scheduler_api_key.get_secret_value(),
                "X-Request-ID": str(request.state.request_id),
                "Accept": "*/*",
            },
            timeout=httpx.Timeout(settings.scheduler_request_timeout_seconds),
        ) as client:
            response = await client.post(sync_path, params=params)
    except httpx.RequestError:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="FAILED",
        )
        _set_flash(
            request,
            "The Paycor payroll integration API could not be reached. Please try again.",
            "danger",
        )
        return redirect

    payload_value = _json_response_value(response)
    payload = payload_value if isinstance(payload_value, dict) else {}

    if not response.is_success:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="FAILED",
        )
        _set_flash(
            request,
            _internal_api_error(payload, response.status_code),
            "danger",
        )
        return redirect

    retry_status = str(payload.get("status") or "FAILED").upper()
    journal_number = str(payload.get("maconomyJournalNumber") or "").strip()
    lines_submitted = payload.get("linesSubmitted", 0)
    lines_failed = payload.get("linesFailed", 0)

    activity_status = {
        "SUCCESS": "SUCCESS",
        "SKIPPED": "SUCCESS",
        "PARTIAL_SUCCESS": "PARTIAL_SUCCESS",
    }.get(retry_status, "FAILED")
    flash_category = {
        "SUCCESS": "success",
        "SKIPPED": "warning",
        "PARTIAL_SUCCESS": "warning",
    }.get(retry_status, "danger")

    if retry_status == "SUCCESS":
        flash_message = (
            f"Paycor payroll sync completed from {parsed_from_date.isoformat()}."
            + (
                f" Created Maconomy journal {journal_number} ({lines_submitted} line(s))."
                if journal_number
                else ""
            )
        )
    elif retry_status == "PARTIAL_SUCCESS":
        journal_info = f" for journal {journal_number}" if journal_number else ""
        flash_message = (
            f"Paycor payroll sync completed with errors{journal_info} "
            f"({lines_submitted} submitted, {lines_failed} failed)."
        )
    elif retry_status == "SKIPPED":
        flash_message = str(
            payload.get("message")
            or f"Paycor payroll sync skipped from {parsed_from_date.isoformat()}."
        )
    else:
        flash_message = str(
            payload.get("message")
            or f"Paycor payroll sync failed ({lines_failed} line(s) failed)."
        )

    await log_activity(
        session,
        action="manual_retry",
        user=current_user.username,
        service=integration.identifier_unique_name,
        data=activity_data,
        status=activity_status,
    )
    _set_flash(request, flash_message, flash_category)
    return redirect


@router.post(
    "/integrations/{integration_id}/retry-sap-concur-invoice-v2",
    name="retry_sap_concur_invoice_v2",
    include_in_schema=False,
)
async def retry_sap_concur_invoice_v2(
    integration_id: uuid.UUID,
    request: Request,
    current_user: AuthenticatedUser,
    csrf_token: Annotated[str, Form(min_length=1)],
    invoice_id: Annotated[str, Form()],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> RedirectResponse:
    if not valid_csrf_token(request, csrf_token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired form token.",
        )

    result = await session.execute(
        select(IntegrationService).where(
            IntegrationService.id == integration_id,
            IntegrationService.identifier_unique_name
            == IntegrationServiceIdentifier.MACONOMY_SAP_CONCUR_INVOICE_V2_SYNC.value,
            IntegrationService.is_deleted.is_(False),
        )
    )
    integration = result.scalar_one_or_none()
    if integration is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="SAP Concur Invoice v2 integration service not found.",
        )

    redirect = RedirectResponse(
        request.url_for("integration_logs", integration_id=integration.id),
        status_code=status.HTTP_303_SEE_OTHER,
    )
    if not integration.is_active:
        _set_flash(request, "Enable Invoice v2 before retrying an invoice.", "warning")
        return redirect

    invoice_id = invoice_id.strip()
    if not invoice_id:
        _set_flash(request, "Enter a SAP Concur invoice ID.", "danger")
        return redirect

    settings = get_settings()
    sync_path = (
        f"{settings.api_v1_prefix.rstrip('/')}"
        "/sap-concur-invoices-v2/retry-invoice-sync"
    )
    retry_status = "FAILED"
    categories = {
        "SUCCESS": "success",
        "SKIPPED": "warning",
        "PARTIALLY_SUCCESS": "warning",
        "FAILED": "danger",
    }
    try:
        async with httpx.AsyncClient(
            base_url=settings.scheduler_api_url,
            headers={
                "X-API-KEY": settings.scheduler_api_key.get_secret_value(),
                "X-Request-ID": str(request.state.request_id),
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(settings.scheduler_request_timeout_seconds),
        ) as client:
            response = await client.post(sync_path, json={"invoice_id": invoice_id})
    except httpx.RequestError:
        message = "The retry API did not respond. Refresh invoice activity before retrying again."
    else:
        value = _json_response_value(response)
        payload = value if isinstance(value, dict) else {}
        if response.is_success:
            outcome = str(payload.get("status") or "FAILED")
            retry_status = outcome if outcome in categories else "FAILED"
            fallback = f"Invoice retry returned {retry_status.lower().replace('_', ' ')}."
            message = str(payload.get("message") or fallback)
        else:
            message = _internal_api_error(payload, response.status_code)

    await log_activity(
        session,
        action="manual_retry",
        user=current_user.username,
        service=integration.identifier_unique_name,
        data={"invoice_id": invoice_id, "integration_id": str(integration.id)},
        status=retry_status,
    )
    _set_flash(request, message, categories[retry_status])
    return redirect


@router.post(
    "/integrations/{integration_id}/retry-sap-concur-invoice-v2",
    name="retry_sap_concur_invoice_v2",
    include_in_schema=False,
)
async def retry_sap_concur_invoice_v2(
    integration_id: uuid.UUID,
    request: Request,
    current_user: AuthenticatedUser,
    csrf_token: Annotated[str, Form(min_length=1)],
    invoice_id: Annotated[str, Form()],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> RedirectResponse:
    if not valid_csrf_token(request, csrf_token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired form token.",
        )

    result = await session.execute(
        select(IntegrationService).where(
            IntegrationService.id == integration_id,
            IntegrationService.identifier_unique_name
            == IntegrationServiceIdentifier.MACONOMY_SAP_CONCUR_INVOICE_V2_SYNC.value,
            IntegrationService.is_deleted.is_(False),
        )
    )
    integration = result.scalar_one_or_none()
    if integration is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="SAP Concur Invoice v2 integration service not found.",
        )

    redirect = RedirectResponse(
        request.url_for("integration_logs", integration_id=integration.id),
        status_code=status.HTTP_303_SEE_OTHER,
    )
    if not integration.is_active:
        _set_flash(request, "Enable Invoice v2 before retrying an invoice.", "warning")
        return redirect

    invoice_id = invoice_id.strip()
    if not invoice_id:
        _set_flash(request, "Enter a SAP Concur invoice ID.", "danger")
        return redirect

    settings = get_settings()
    sync_path = (
        f"{settings.api_v1_prefix.rstrip('/')}"
        "/sap-concur-invoices-v2/retry-invoice-sync"
    )
    retry_status = "FAILED"
    categories = {
        "SUCCESS": "success",
        "SKIPPED": "warning",
        "PARTIALLY_SUCCESS": "warning",
        "FAILED": "danger",
    }
    try:
        async with httpx.AsyncClient(
            base_url=settings.scheduler_api_url,
            headers={
                "X-API-KEY": settings.scheduler_api_key.get_secret_value(),
                "X-Request-ID": str(request.state.request_id),
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(settings.scheduler_request_timeout_seconds),
        ) as client:
            response = await client.post(sync_path, json={"invoice_id": invoice_id})
    except httpx.RequestError:
        message = "The retry API did not respond. Refresh invoice activity before retrying again."
    else:
        value = _json_response_value(response)
        payload = value if isinstance(value, dict) else {}
        if response.is_success:
            outcome = str(payload.get("status") or "FAILED")
            retry_status = outcome if outcome in categories else "FAILED"
            fallback = f"Invoice retry returned {retry_status.lower().replace('_', ' ')}."
            message = str(payload.get("message") or fallback)
        else:
            message = _internal_api_error(payload, response.status_code)

    await log_activity(
        session,
        action="manual_retry",
        user=current_user.username,
        service=integration.identifier_unique_name,
        data={"invoice_id": invoice_id, "integration_id": str(integration.id)},
        status=retry_status,
    )
    _set_flash(request, message, categories[retry_status])
    return redirect


@router.post(
    "/integrations/{integration_id}/retry-sap-concur-expense-report",
    name="retry_sap_concur_expense_report",
    include_in_schema=False,
)
async def retry_sap_concur_expense_report(
    integration_id: uuid.UUID,
    request: Request,
    current_user: AuthenticatedUser,
    csrf_token: Annotated[str, Form(min_length=1)],
    report_id: Annotated[str, Form(min_length=1, max_length=200)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> RedirectResponse:
    """Manually retry one SAP Concur expense report synchronization."""
    if not valid_csrf_token(request, csrf_token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired form token.",
        )

    result = await session.execute(
        select(IntegrationService).where(
            IntegrationService.id == integration_id,
            IntegrationService.identifier_unique_name
            == IntegrationServiceIdentifier.MACONOMY_SAP_CONCUR_EXPENSE_SYNC.value,
            IntegrationService.is_deleted.is_(False),
        )
    )
    integration = result.scalar_one_or_none()
    if integration is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="SAP Concur expense synchronization integration service not found.",
        )

    redirect = RedirectResponse(
        request.url_for("integration_logs", integration_id=integration.id),
        status_code=status.HTTP_303_SEE_OTHER,
    )
    normalized_report_id = report_id.strip()
    if not normalized_report_id:
        _set_flash(request, "Enter a valid SAP Concur report ID.", "danger")
        return redirect

    settings = get_settings()
    sync_path = (
        f"{settings.api_v1_prefix.rstrip('/')}"
        "/sap-concur/retry-expense-report-sync"
    )
    activity_data = {
        "report_id": normalized_report_id,
        "integration_id": str(integration.id),
    }
    try:
        async with httpx.AsyncClient(
            base_url=settings.scheduler_api_url,
            headers={
                "X-API-KEY": settings.scheduler_api_key.get_secret_value(),
                "X-Request-ID": str(request.state.request_id),
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(settings.scheduler_request_timeout_seconds),
        ) as client:
            response = await client.post(
                sync_path,
                json={"report_id": normalized_report_id},
            )
    except httpx.RequestError:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="FAILED",
        )
        _set_flash(
            request,
            "The SAP Concur integration API could not be reached. Please try again.",
            "danger",
        )
        return redirect

    payload_value = _json_response_value(response)
    payload = payload_value if isinstance(payload_value, dict) else {}
    if not response.is_success:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="FAILED",
        )
        _set_flash(
            request,
            _internal_api_error(payload, response.status_code),
            "danger",
        )
        return redirect

    retry_status = str(payload.get("status") or "FAILED").upper()
    retry_message = str(
        payload.get("message")
        or f"SAP Concur expense report {normalized_report_id} retry completed."
    )
    activity_status = {
        "SUCCESS": "SUCCESS",
        "SKIPPED": "SUCCESS",
        "PARTIALLY_SUCCESS": "PARTIAL_SUCCESS",
    }.get(retry_status, "FAILED")
    flash_category = {
        "SUCCESS": "success",
        "SKIPPED": "warning",
        "PARTIALLY_SUCCESS": "warning",
    }.get(retry_status, "danger")
    await log_activity(
        session,
        action="manual_retry",
        user=current_user.username,
        service=integration.identifier_unique_name,
        data=activity_data,
        status=activity_status,
    )
    _set_flash(request, retry_message, flash_category)
    return redirect


@router.post(
    "/integrations/{integration_id}/retry-sap-concur-engagement",
    name="retry_sap_concur_engagement",
    include_in_schema=False,
)
async def retry_sap_concur_engagement(
    integration_id: uuid.UUID,
    request: Request,
    current_user: AuthenticatedUser,
    csrf_token: Annotated[str, Form(min_length=1)],
    engagement_no: Annotated[str, Form(min_length=1, max_length=200)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> RedirectResponse:
    """Manually retry one Maconomy engagement synchronization."""
    if not valid_csrf_token(request, csrf_token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired form token.",
        )

    result = await session.execute(
        select(IntegrationService).where(
            IntegrationService.id == integration_id,
            IntegrationService.identifier_unique_name
            == IntegrationServiceIdentifier.MACONOMY_SAP_CONCUR_ENGAGEMENTS_AND_TASKS_SYNC.value,
            IntegrationService.is_deleted.is_(False),
        )
    )
    integration = result.scalar_one_or_none()
    if integration is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="SAP Concur engagements and tasks synchronization integration service not found.",
        )

    redirect = RedirectResponse(
        request.url_for("integration_logs", integration_id=integration.id),
        status_code=status.HTTP_303_SEE_OTHER,
    )
    normalized_engagement_no = engagement_no.strip()
    if not normalized_engagement_no:
        _set_flash(
            request, "Enter a valid Maconomy engagement number.", "danger"
        )
        return redirect

    settings = get_settings()
    sync_path = (
        f"{settings.api_v1_prefix.rstrip('/')}"
        "/sap-concur-engagements-and-tasks/retry-engagement-sync"
    )
    activity_data = {
        "engagement_no": normalized_engagement_no,
        "integration_id": str(integration.id),
    }
    try:
        async with httpx.AsyncClient(
            base_url=settings.scheduler_api_url,
            headers={
                "X-API-KEY": settings.scheduler_api_key.get_secret_value(),
                "X-Request-ID": str(request.state.request_id),
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(settings.scheduler_request_timeout_seconds),
        ) as client:
            response = await client.post(
                sync_path,
                json={"engagement_no": normalized_engagement_no},
            )
    except httpx.RequestError:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="FAILED",
        )
        _set_flash(
            request,
            "The SAP Concur integration API could not be reached. Please try again.",
            "danger",
        )
        return redirect

    payload_value = _json_response_value(response)
    payload = payload_value if isinstance(payload_value, dict) else {}
    if not response.is_success:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="FAILED",
        )
        _set_flash(
            request,
            _internal_api_error(payload, response.status_code),
            "danger",
        )
        return redirect

    retry_status = str(payload.get("status") or "FAILED").upper()
    retry_message = str(
        payload.get("message")
        or (
            "SAP Concur engagement "
            f"{normalized_engagement_no} retry completed."
        )
    )
    activity_status = {
        "SUCCESS": "SUCCESS",
        "SKIPPED": "SUCCESS",
        "PARTIAL_SUCCESS": "PARTIAL_SUCCESS",
    }.get(retry_status, "FAILED")
    flash_category = {
        "SUCCESS": "success",
        "SKIPPED": "warning",
        "PARTIAL_SUCCESS": "warning",
    }.get(retry_status, "danger")
    await log_activity(
        session,
        action="manual_retry",
        user=current_user.username,
        service=integration.identifier_unique_name,
        data=activity_data,
        status=activity_status,
    )
    _set_flash(request, retry_message, flash_category)
    return redirect


@router.post(
    "/integrations/{integration_id}/retry-sap-concur-vendor",
    name="retry_sap_concur_vendor",
    include_in_schema=False,
)
async def retry_sap_concur_vendor(
    integration_id: uuid.UUID,
    request: Request,
    current_user: AuthenticatedUser,
    csrf_token: Annotated[str, Form(min_length=1)],
    vendor_code: Annotated[str, Form(min_length=1, max_length=200)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> RedirectResponse:
    """Manually retry one SAP Concur vendor synchronization."""
    if not valid_csrf_token(request, csrf_token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired form token.",
        )

    result = await session.execute(
        select(IntegrationService).where(
            IntegrationService.id == integration_id,
            IntegrationService.identifier_unique_name
            == IntegrationServiceIdentifier.MACONOMY_SAP_CONCUR_VENDOR_SYNC.value,
            IntegrationService.is_deleted.is_(False),
        )
    )
    integration = result.scalar_one_or_none()
    if integration is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="SAP Concur vendor synchronization integration service not found.",
        )

    redirect = RedirectResponse(
        request.url_for("integration_logs", integration_id=integration.id),
        status_code=status.HTTP_303_SEE_OTHER,
    )
    normalized_vendor_code = vendor_code.strip()
    if not normalized_vendor_code:
        _set_flash(request, "Enter a valid SAP Concur vendor code.", "danger")
        return redirect

    settings = get_settings()
    sync_path = (
        f"{settings.api_v1_prefix.rstrip('/')}"
        "/sap-concur-vendors/retry-vendor-sync"
    )
    activity_data = {
        "vendor_code": normalized_vendor_code,
        "integration_id": str(integration.id),
    }
    try:
        async with httpx.AsyncClient(
            base_url=settings.scheduler_api_url,
            headers={
                "X-API-KEY": settings.scheduler_api_key.get_secret_value(),
                "X-Request-ID": str(request.state.request_id),
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(settings.scheduler_request_timeout_seconds),
        ) as client:
            response = await client.post(
                sync_path,
                json={"vendor_code": normalized_vendor_code},
            )
    except httpx.RequestError:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="FAILED",
        )
        _set_flash(
            request,
            "The SAP Concur integration API could not be reached. Please try again.",
            "danger",
        )
        return redirect

    payload_value = _json_response_value(response)
    payload = payload_value if isinstance(payload_value, dict) else {}
    if not response.is_success:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="FAILED",
        )
        _set_flash(
            request,
            _internal_api_error(payload, response.status_code),
            "danger",
        )
        return redirect

    retry_status = str(payload.get("status") or "FAILED").upper()
    retry_message = str(
        payload.get("message")
        or f"SAP Concur vendor {normalized_vendor_code} retry completed."
    )
    activity_status = {
        "SUCCESS": "SUCCESS",
        "SKIPPED": "SUCCESS",
    }.get(retry_status, "FAILED")
    flash_category = {
        "SUCCESS": "success",
        "SKIPPED": "warning",
    }.get(retry_status, "danger")
    await log_activity(
        session,
        action="manual_retry",
        user=current_user.username,
        service=integration.identifier_unique_name,
        data=activity_data,
        status=activity_status,
    )
    _set_flash(request, retry_message, flash_category)
    return redirect


@router.post(
    "/integrations/{integration_id}/retry-hubspot-consolidated-record",
    name="retry_hubspot_consolidated_record",
    include_in_schema=False,
)
async def retry_hubspot_consolidated_record(
    integration_id: uuid.UUID,
    request: Request,
    current_user: AuthenticatedUser,
    csrf_token: Annotated[str, Form(min_length=1)],
    record_type: Annotated[str, Form(min_length=1)],
    record_number: Annotated[str, Form(min_length=1, max_length=100)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> RedirectResponse:
    """Manually retry a v1 Company and its Contact Persons."""
    if not valid_csrf_token(request, csrf_token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired form token.",
        )

    result = await session.execute(
        select(IntegrationService).where(
            IntegrationService.id == integration_id,
            IntegrationService.identifier_unique_name
            == IntegrationServiceIdentifier.MACONOMY_HUBSPOT_CONTACT_CONSOLIDATED_SYNC.value,
            IntegrationService.is_deleted.is_(False),
        )
    )
    integration = result.scalar_one_or_none()
    if integration is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Consolidated HubSpot synchronization service not found.",
        )

    redirect = RedirectResponse(
        request.url_for("integration_logs", integration_id=integration.id),
        status_code=status.HTTP_303_SEE_OTHER,
    )
    normalized_type = record_type.strip().lower()
    normalized_number = record_number.strip()
    if (
        normalized_type != "customer"
        or not normalized_number.isascii()
        or not all(char.isalnum() or char in "_-" for char in normalized_number)
        or not any(char.isdigit() for char in normalized_number)
        or len(normalized_number) > 30
    ):
        _set_flash(
            request,
            "Enter a valid Maconomy Customer number for Company retry.",
            "danger",
        )
        return redirect

    settings = get_settings()
    encoded_number = quote(normalized_number, safe="")
    sync_path = (
        f"{settings.api_v1_prefix.rstrip('/')}/hubspot-consolidated/"
        f"companies/{encoded_number}/sync"
    )
    activity_data = {
        "record_type": normalized_type,
        "record_number": normalized_number,
        "integration_id": str(integration.id),
    }
    try:
        async with httpx.AsyncClient(
            base_url=settings.scheduler_api_url,
            headers={
                "X-API-KEY": settings.scheduler_api_key.get_secret_value(),
                "X-Request-ID": str(request.state.request_id),
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(settings.scheduler_request_timeout_seconds),
        ) as client:
            response = await client.post(sync_path)
    except httpx.RequestError:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="FAILED",
        )
        _set_flash(
            request,
            "The consolidated HubSpot API could not be reached. Please try again.",
            "danger",
        )
        return redirect

    payload_value = _json_response_value(response)
    payload = payload_value if isinstance(payload_value, dict) else {}
    if not response.is_success:
        await log_activity(
            session,
            action="manual_retry",
            user=current_user.username,
            service=integration.identifier_unique_name,
            data=activity_data,
            status="FAILED",
        )
        _set_flash(
            request,
            _internal_api_error(payload, response.status_code),
            "danger",
        )
        return redirect

    retry_status = str(payload.get("status") or "success")
    await log_activity(
        session,
        action="manual_retry",
        user=current_user.username,
        service=integration.identifier_unique_name,
        data=activity_data,
        status="SUCCESS" if retry_status == "success" else "PARTIAL_SUCCESS",
    )
    if retry_status == "partial_success":
        _set_flash(
            request,
            f"Customer {normalized_number} retry completed with synchronization errors. Check the latest run details.",
            "warning",
        )
    else:
        _set_flash(
            request,
            f"Customer {normalized_number}, its Contact Persons, and Company links were synchronized.",
            "success",
        )
    return redirect


@router.get(
    "/integrations/{integration_id}/logs",
    response_class=HTMLResponse,
    name="integration_logs",
    include_in_schema=False,
)
async def integration_logs(
    integration_id: uuid.UUID,
    request: Request,
    current_user: AuthenticatedUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> HTMLResponse:
    result = await session.execute(
        select(IntegrationService).where(
            IntegrationService.id == integration_id,
            IntegrationService.is_deleted.is_(False),
            IntegrationService.identifier_unique_name != "MACONOMY_HUBSPOT_SYNC",
        )
    )
    integration = result.scalar_one_or_none()
    if integration is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Integration service not found.",
        )

    await log_activity(
        session,
        action="opened_monitoring",
        user=current_user.username,
        service=integration.identifier_unique_name,
    )

    flash_message = request.session.pop("flash_message", None)
    flash_category = request.session.pop("flash_category", "success")
    if (
        integration.identifier_unique_name
        == IntegrationServiceIdentifier.MACONOMY_SAP_CONCUR_INVOICE_V2_SYNC.value
    ):
        log_result = await session.execute(
            select(SAPConcurInvoiceIntegrationLogV2)
            .options(selectinload(SAPConcurInvoiceIntegrationLogV2.invoice_mapping))
            .order_by(
                SAPConcurInvoiceIntegrationLogV2.created_on_utc.desc(),
                SAPConcurInvoiceIntegrationLogV2.id.desc(),
            )
            .limit(1000)
        )
        activity_logs = list(log_result.scalars().all())
        total_logs = len(activity_logs)
        successful_logs = sum(log.status.value == "SUCCESS" for log in activity_logs)
        return templates.TemplateResponse(
            request=request,
            name="sap_concur_invoice_v2_dashboard.html",
            context={
                "current_user": current_user,
                "csrf_token": ensure_csrf_token(request),
                "integration": integration,
                "activity_logs": activity_logs,
                "metrics": {
                    "total_activity": total_logs,
                    "success_rate": (
                        round(successful_logs / total_logs * 100, 1) if total_logs else 0
                    ),
                    "created": sum(log.action.value == "CREATE" for log in activity_logs),
                    "failed": sum(log.status.value == "FAILED" for log in activity_logs),
                    "latest_activity": activity_logs[0] if activity_logs else None,
                },
                "flash_message": flash_message,
                "flash_category": flash_category,
            },
        )

    print("Integration Logs", "*"*50)
    print(integration.identifier_unique_name)
    if integration.identifier_unique_name == IntegrationServiceIdentifier.PAYCOR_SYNC_EMPLOYEES.value:
        print("Paycor Logs","*"*50)
        log_result = await session.execute(
            select(PaycorIntegrationLog)
            .options(
                selectinload(PaycorIntegrationLog.employee_mapping_log)
            )
            .order_by(PaycorIntegrationLog.created_on_utc.desc())
            .limit(1000)
        )
        activity_logs = list(log_result.scalars().all())
        successful_logs = sum(
            log.status.value == "SUCCESS" for log in activity_logs
        )
        total_logs = len(activity_logs)
        print("*"*50)
        print(total_logs)
        print("*"*50)

        update_log_result = await session.execute(
            select(EmployeeSyncLog)
            .order_by(EmployeeSyncLog.created_at.desc())
            .limit(1000)
        )
        update_logs = list(update_log_result.scalars().all())

        return templates.TemplateResponse(
            request=request,
            name="paycor_dashboard.html",
            context={
                "current_user": current_user,
                "csrf_token": ensure_csrf_token(request),
                "integration": integration,
                "activity_logs": activity_logs,
                "update_logs": update_logs,
                "metrics": {
                    "total_activity": total_logs,
                    "success_rate": (
                        round(successful_logs / total_logs * 100, 1)
                        if total_logs
                        else 0
                    ),
                    "created": sum(
                        log.action.value == "CREATE"
                        for log in activity_logs
                    ),
                    "failed": sum(
                        log.status.value == "FAILED"
                        for log in activity_logs
                    ),
                    "latest_activity": (
                        activity_logs[0] if activity_logs else None
                    ),
                },
                "flash_message": flash_message,
                "flash_category": flash_category,
            },
        )

    if (
        integration.identifier_unique_name
        == IntegrationServiceIdentifier
        .PAYCOR_SYNC_TIMESHEETS.value
    ):
        log_result = await session.execute(
            select(PaycorTimesheetIntegrationLog)
            .options(
                selectinload(
                    PaycorTimesheetIntegrationLog
                    .timesheet_batch
                )
            )
            .order_by(
                PaycorTimesheetIntegrationLog
                .created_on_utc.desc()
            )
            .limit(1000)
        )
        activity_logs = list(
            log_result.scalars().all()
        )
        total_logs = len(activity_logs)
        accepted_logs = sum(
            log.status.value == "ACCEPTED"
            for log in activity_logs
        )

        return templates.TemplateResponse(
            request=request,
            name="paycor_timesheet_dashboard.html",
            context={
                "current_user": current_user,
                "csrf_token": ensure_csrf_token(request),
                "integration": integration,
                "activity_logs": activity_logs,
                "metrics": {
                    "total_activity": total_logs,
                    "accepted": accepted_logs,
                    "failed": sum(
                        log.status.value == "FAILED"
                        for log in activity_logs
                    ),
                    "unknown": sum(
                        log.status.value == "UNKNOWN"
                        for log in activity_logs
                    ),
                    "append": sum(
                        log.submission_mode.value == "APPEND"
                        for log in activity_logs
                    ),
                    "replace": sum(
                        log.submission_mode.value == "REPLACE"
                        for log in activity_logs
                    ),
                    "success_rate": (
                        round(
                            accepted_logs
                            / total_logs
                            * 100,
                            1,
                        )
                        if total_logs
                        else 0
                    ),
                    "latest_activity": (
                        activity_logs[0]
                        if activity_logs
                        else None
                    ),
                },
                "flash_message": flash_message,
                "flash_category": flash_category,
            },
        )

    if integration.identifier_unique_name == IntegrationServiceIdentifier.PAYCOR_PAYROLL_JOURNAL_SYNC.value:
        journal_result = await session.execute(
            select(
                PaycorPayrollJournalMappingLog.maconomy_journal_number.label("journal_number"),
                func.max(PaycorPayrollJournalMappingLog.maconomy_instance_id).label("instance_id"),
                func.max(PaycorPayrollJournalMappingLog.paycor_planner_id).label("planner_id"),
                func.count(PaycorPayrollJournalMappingLog.id).label("journal_lines_count"),
                func.coalesce(func.sum(PaycorPayrollJournalMappingLog.lines_count), 0).label("raw_records_count"),
                func.max(PaycorPayrollJournalMappingLog.created_on_utc).label("created_on_utc"),
            )
            .where(
                PaycorPayrollJournalMappingLog.maconomy_journal_number.is_not(None),
                PaycorPayrollJournalMappingLog.maconomy_journal_number != "",
            )
            .group_by(PaycorPayrollJournalMappingLog.maconomy_journal_number)
            .order_by(func.max(PaycorPayrollJournalMappingLog.created_on_utc).desc())
            .limit(250)
        )
        journal_entries = [
            {
                "journal_number": row.journal_number,
                "instance_id": row.instance_id,
                "planner_id": row.planner_id,
                "journal_lines_count": row.journal_lines_count,
                "raw_records_count": row.raw_records_count,
                "created_on_utc": row.created_on_utc,
                "status": "SUCCESS",
            }
            for row in journal_result.all()
        ]
        failed_count_result = await session.execute(
            select(func.count(PaycorPayrollIntegrationLog.id)).where(
                PaycorPayrollIntegrationLog.status == "FAILED"
            )
        )
        failed_logs_count = int(failed_count_result.scalar_one() or 0)
        total_journals = len(journal_entries)

        return templates.TemplateResponse(
            request=request,
            name="paycor_payroll_dashboard.html",
            context={
                "current_user": current_user,
                "csrf_token": ensure_csrf_token(request),
                "integration": integration,
                "journal_entries": journal_entries,
                "metrics": {
                    "total_activity": total_journals,
                    "success_rate": 100.0 if total_journals and failed_logs_count == 0 else (
                        round(total_journals / (total_journals + failed_logs_count) * 100, 1)
                        if (total_journals + failed_logs_count) > 0
                        else 0
                    ),
                    "created_journals": total_journals,
                    "failed": failed_logs_count,
                    "latest_activity": journal_entries[0] if journal_entries else None,
                },
                "flash_message": flash_message,
                "flash_category": flash_category,
            },
        )

    if (
        integration.identifier_unique_name
        == IntegrationServiceIdentifier.MACONOMY_CASEWARE_CLOUD_SYNC.value
    ):
        run_result = await session.execute(
            select(MaconomyCasewareRequestLog)
            .where(
                MaconomyCasewareRequestLog.job_number.is_(None),
                MaconomyCasewareRequestLog.action == "SYNC",
            )
            .order_by(MaconomyCasewareRequestLog.created_on_utc.desc())
            .limit(250)
        )
        job_result = await session.execute(
            select(MaconomyCasewareRequestLog)
            .where(MaconomyCasewareRequestLog.job_number.is_not(None))
            .order_by(MaconomyCasewareRequestLog.created_on_utc.desc())
            .limit(1000)
        )
        run_logs = list(run_result.scalars().all())
        job_logs = list(job_result.scalars().all())
        successful_runs = sum(log.status == "SUCCESS" for log in run_logs)
        total_runs = len(run_logs)

        return templates.TemplateResponse(
            request=request,
            name="maconomy_caseware_dashboard.html",
            context={
                "current_user": current_user,
                "csrf_token": ensure_csrf_token(request),
                "integration": integration,
                "run_logs": run_logs,
                "job_logs": job_logs,
                "metrics": {
                    "total_runs": total_runs,
                    "success_rate": (
                        round(successful_runs / total_runs * 100, 1)
                        if total_runs
                        else 0
                    ),
                    "jobs_processed": sum(
                        _detail_count(log, "processed") for log in run_logs
                    ),
                    "failed_jobs": sum(
                        _detail_count(log, "failed") for log in run_logs
                    ),
                    "latest_run": run_logs[0] if run_logs else None,
                },
                "flash_message": flash_message,
                "flash_category": flash_category,
            },
        )

    if (
        integration.identifier_unique_name
        == IntegrationServiceIdentifier.MACONOMY_CCH_XCM_CLIENT_SCOPED.value
    ):
        run_result = await session.execute(
            select(XCMCCHClientScopedRunLog)
            .order_by(XCMCCHClientScopedRunLog.started_on_utc.desc())
            .limit(250)
        )
        run_logs = list(run_result.scalars().all())
        successful_runs = sum(log.status == "SUCCESS" for log in run_logs)
        total_runs = len(run_logs)

        return templates.TemplateResponse(
            request=request,
            name="maconomy_cch_client_scoped_dashboard.html",
            context={
                "current_user": current_user,
                "csrf_token": ensure_csrf_token(request),
                "integration": integration,
                "run_logs": run_logs,
                "status_badges": {
                    "SUCCESS": "text-bg-success",
                    "PARTIAL_SUCCESS": "text-bg-warning",
                    "FAILED": "text-bg-danger",
                    "RUNNING": "text-bg-primary",
                },
                "metrics": {
                    "total_runs": total_runs,
                    "success_rate": (
                        round(successful_runs / total_runs * 100, 1)
                        if total_runs
                        else 0
                    ),
                    "jobs_succeeded": sum(
                        log.jobs_succeeded for log in run_logs
                    ),
                    "jobs_failed": sum(log.failed_count for log in run_logs),
                    "latest_run": run_logs[0] if run_logs else None,
                },
                "flash_message": flash_message,
                "flash_category": flash_category,
            },
        )

    if (
        integration.identifier_unique_name
        == IntegrationServiceIdentifier.MACONOMY_CCH_XCM_TASK_MAPPING.value
    ):
        run_result = await session.execute(
            select(XCMCCHIntegrationRunLog)
            .order_by(XCMCCHIntegrationRunLog.started_on_utc.desc())
            .limit(250)
        )
        run_logs = list(run_result.scalars().all())
        successful_runs = sum(log.status == "SUCCESS" for log in run_logs)
        total_runs = len(run_logs)

        return templates.TemplateResponse(
            request=request,
            name="maconomy_cch_dashboard.html",
            context={
                "current_user": current_user,
                "csrf_token": ensure_csrf_token(request),
                "integration": integration,
                "run_logs": run_logs,
                "status_badges": {
                    "SUCCESS": "text-bg-success",
                    "PARTIAL_SUCCESS": "text-bg-warning",
                    "FAILED": "text-bg-danger",
                    "RUNNING": "text-bg-primary",
                },
                "metrics": {
                    "total_runs": total_runs,
                    "success_rate": (
                        round(successful_runs / total_runs * 100, 1)
                        if total_runs
                        else 0
                    ),
                    "tasks_mapped": sum(
                        log.tasks_linked + log.tasks_created for log in run_logs
                    ),
                    "attention_required": sum(
                        max(
                            log.manual_review_count + log.failed_count,
                            1 if log.failure_stage else 0,
                        )
                        for log in run_logs
                    ),
                    "latest_run": run_logs[0] if run_logs else None,
                },
                "flash_message": flash_message,
                "flash_category": flash_category,
            },
        )

    if (
        integration.identifier_unique_name
        == IntegrationServiceIdentifier.MACONOMY_HUBSPOT_CONTACT_CONSOLIDATED_SYNC.value
    ):
        run_result = await session.execute(
            select(ConsolidationRunLog)
            .order_by(ConsolidationRunLog.started_on_utc.desc())
            .limit(250)
        )
        run_logs = list(run_result.scalars().all())
        successful_runs = sum(log.status == "SUCCESS" for log in run_logs)
        total_runs = len(run_logs)

        return templates.TemplateResponse(
            request=request,
            name="maconomy_hubspot_dashboard.html",
            context={
                "current_user": current_user,
                "csrf_token": ensure_csrf_token(request),
                "integration": integration,
                "run_logs": run_logs,
                "retry_url": request.url_for(
                    "retry_hubspot_consolidated_record",
                    integration_id=integration.id,
                ),
                "status_badges": {
                    "SUCCESS": "text-bg-success",
                    "PARTIAL_SUCCESS": "text-bg-warning",
                    "FAILED": "text-bg-danger",
                    "RUNNING": "text-bg-primary",
                    "SKIPPED": "text-bg-secondary",
                },
                "metrics": {
                    "total_runs": total_runs,
                    "success_rate": (
                        round(successful_runs / total_runs * 100, 1)
                        if total_runs
                        else 0
                    ),
                    "records_succeeded": sum(
                        log.customers_succeeded + log.contacts_succeeded
                        for log in run_logs
                    ),
                    "attention_required": sum(
                        log.failed_count + log.skipped_count
                        for log in run_logs
                    ),
                    "latest_run": run_logs[0] if run_logs else None,
                },
                "flash_message": flash_message,
                "flash_category": flash_category,
            },
        )

    if (
        integration.identifier_unique_name
        == IntegrationServiceIdentifier.MACONOMY_SAP_CONCUR_EXPENSE_SYNC.value
    ):
        log_result = await session.execute(
            select(SAPConcurIntegrationLog)
            .options(
                selectinload(SAPConcurIntegrationLog.expensesheet_expensereport_mapping)
            )
            .order_by(SAPConcurIntegrationLog.created_on_utc.desc())
            .limit(1000)
        )
        activity_logs = list(log_result.scalars().all())
        successful_logs = sum(
            log.status.value == "SUCCESS" for log in activity_logs
        )
        total_logs = len(activity_logs)

        return templates.TemplateResponse(
            request=request,
            name="sap_concur_dashboard.html",
            context={
                "current_user": current_user,
                "csrf_token": ensure_csrf_token(request),
                "integration": integration,
                "activity_logs": activity_logs,
                "metrics": {
                    "total_activity": total_logs,
                    "success_rate": (
                        round(successful_logs / total_logs * 100, 1)
                        if total_logs
                        else 0
                    ),
                    "created": sum(
                        log.action.value == "CREATE"
                        for log in activity_logs
                    ),
                    "failed": sum(
                        log.status.value == "FAILED"
                        for log in activity_logs
                    ),
                    "latest_activity": (
                        activity_logs[0] if activity_logs else None
                    ),
                },
                "flash_message": flash_message,
                "flash_category": flash_category,
            },
        )

    if integration.identifier_unique_name == (
        IntegrationServiceIdentifier.MACONOMY_SAP_CONCUR_ENGAGEMENTS_AND_TASKS_SYNC
    ).value:
        log_result = await session.execute(
            select(SAPConcurEngagementTaskIntegrationLog)
            .options(
                selectinload(
                    SAPConcurEngagementTaskIntegrationLog.engagement_task_mapping
                )
            )
            .order_by(SAPConcurEngagementTaskIntegrationLog.created_on_utc.desc())
            .limit(1000)
        )
        activity_logs = list(log_result.scalars().all())
        successful_logs = sum(
            log.status.value == "SUCCESS" for log in activity_logs
        )
        total_logs = len(activity_logs)
        return templates.TemplateResponse(
            request=request,
            name="sap_concur_engagement_task_dashboard.html",
            context={
                "current_user": current_user,
                "csrf_token": ensure_csrf_token(request),
                "integration": integration,
                "activity_logs": activity_logs,
                "metrics": {
                    "total_activity": total_logs,
                    "success_rate": (
                        round(successful_logs / total_logs * 100, 1)
                        if total_logs
                        else 0
                    ),
                    "synced": sum(
                        log.status.value == "SUCCESS"
                        for log in activity_logs
                    ),
                    "failed": sum(
                        log.status.value == "FAILED"
                        for log in activity_logs
                    ),
                    "latest_activity": (
                        activity_logs[0] if activity_logs else None
                    ),
                },
                "flash_message": flash_message,
                "flash_category": flash_category,
            },
        )

    if (
        integration.identifier_unique_name
        == IntegrationServiceIdentifier.MACONOMY_SAP_CONCUR_INVOICE_SYNC.value
    ):
        log_result = await session.execute(
            select(SAPConcurInvoiceIntegrationLog)
            .options(
                selectinload(SAPConcurInvoiceIntegrationLog.invoice_mapping)
            )
            .order_by(SAPConcurInvoiceIntegrationLog.created_on_utc.desc())
            .limit(1000)
        )
        activity_logs = list(log_result.scalars().all())
        successful_logs = sum(
            log.status.value == "SUCCESS" for log in activity_logs
        )
        total_logs = len(activity_logs)

        return templates.TemplateResponse(
            request=request,
            name="sap_concur_invoice_dashboard.html",
            context={
                "current_user": current_user,
                "csrf_token": ensure_csrf_token(request),
                "integration": integration,
                "activity_logs": activity_logs,
                "metrics": {
                    "total_activity": total_logs,
                    "success_rate": (
                        round(successful_logs / total_logs * 100, 1)
                        if total_logs
                        else 0
                    ),
                    "created": sum(
                        log.action.value == "CREATE"
                        for log in activity_logs
                    ),
                    "failed": sum(
                        log.status.value == "FAILED"
                        for log in activity_logs
                    ),
                    "latest_activity": (
                        activity_logs[0] if activity_logs else None
                    ),
                },
                "flash_message": flash_message,
                "flash_category": flash_category,
            },
        )

    if (
        integration.identifier_unique_name
        == IntegrationServiceIdentifier.MACONOMY_SAP_CONCUR_VENDOR_SYNC.value
    ):
        log_result = await session.execute(
            select(SAPConcurVendorIntegrationLog)
            .options(
                selectinload(SAPConcurVendorIntegrationLog.vendor_mapping)
            )
            .order_by(SAPConcurVendorIntegrationLog.created_on_utc.desc())
            .limit(1000)
        )
        activity_logs = list(log_result.scalars().all())
        successful_logs = sum(
            log.status.value == "SUCCESS" for log in activity_logs
        )
        total_logs = len(activity_logs)

        return templates.TemplateResponse(
            request=request,
            name="sap_concur_vendor_dashboard.html",
            context={
                "current_user": current_user,
                "csrf_token": ensure_csrf_token(request),
                "integration": integration,
                "activity_logs": activity_logs,
                "metrics": {
                    "total_activity": total_logs,
                    "success_rate": (
                        round(successful_logs / total_logs * 100, 1)
                        if total_logs
                        else 0
                    ),
                    "created": sum(
                        log.status.value == "SUCCESS"
                        for log in activity_logs
                    ),
                    "skipped": sum(
                        log.status.value == "SKIPPED"
                        for log in activity_logs
                    ),
                    "failed": sum(
                        log.status.value == "FAILED"
                        for log in activity_logs
                    ),
                    "latest_activity": (
                        activity_logs[0] if activity_logs else None
                    ),
                },
                "flash_message": flash_message,
                "flash_category": flash_category,
            },
        )

    return templates.TemplateResponse(
        request=request,
        name="integration_logs_pending.html",
        context={
            "current_user": current_user,
            "csrf_token": ensure_csrf_token(request),
            "integration": integration,
            "flash_message": flash_message,
            "flash_category": flash_category,
        },
    )


@router.get(
    "/integrations/{integration_id}/runs/{request_id}/jobs",
    name="caseware_run_jobs",
    include_in_schema=False,
)
async def caseware_run_jobs(
    integration_id: uuid.UUID,
    request_id: uuid.UUID,
    current_user: AuthenticatedUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, object]:
    integration_result = await session.execute(
        select(IntegrationService).where(
            IntegrationService.id == integration_id,
            IntegrationService.identifier_unique_name
            == IntegrationServiceIdentifier.MACONOMY_CASEWARE_CLOUD_SYNC.value,
            IntegrationService.is_deleted.is_(False),
        )
    )
    if integration_result.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="CaseWare Cloud integration service not found.",
        )

    result = await session.execute(
        select(MaconomyCasewareRequestLog)
        .where(
            MaconomyCasewareRequestLog.request_id == request_id,
            MaconomyCasewareRequestLog.action != "SYNC",
        )
        .order_by(
            MaconomyCasewareRequestLog.created_on_utc.asc(),
            MaconomyCasewareRequestLog.job_number.asc(),
        )
    )
    logs = list(result.scalars().all())
    return {
        "request_id": str(request_id),
        "jobs": [_caseware_job_log_payload(log) for log in logs],
    }


@router.get(
    "/integrations/{integration_id}/payroll-journals/{journal_number}/lines",
    name="paycor_payroll_journal_lines",
    include_in_schema=False,
)
async def paycor_payroll_journal_lines(
    integration_id: uuid.UUID,
    journal_number: str,
    current_user: AuthenticatedUser,
    session: Annotated[AsyncSession, Depends(get_db)],
    tab: str = "lines",
    offset: int = 0,
    limit: int = 50,
) -> dict[str, object]:
    """Fetch paginated journal lines, skipped, or failed logs for a journal."""
    integration_result = await session.execute(
        select(IntegrationService).where(
            IntegrationService.id == integration_id,
            IntegrationService.identifier_unique_name
            == IntegrationServiceIdentifier.PAYCOR_PAYROLL_JOURNAL_SYNC.value,
            IntegrationService.is_deleted.is_(False),
        )
    )
    if integration_result.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Paycor payroll integration service not found.",
        )

    safe_offset = max(0, offset)
    safe_limit = min(max(1, limit), 200)
    normalized_tab = tab.strip().lower()
    if normalized_tab not in {"lines", "skipped", "failed"}:
        normalized_tab = "lines"

    lines_count_res = await session.execute(
        select(func.count(PaycorPayrollJournalMappingLog.id)).where(
            PaycorPayrollJournalMappingLog.maconomy_journal_number == journal_number,
            (PaycorPayrollJournalMappingLog.status == "SUCCESS")
            | (PaycorPayrollJournalMappingLog.status.is_(None)),
        )
    )
    skipped_conditions = [
        PaycorPayrollJournalMappingLog.maconomy_journal_number == journal_number,
        PaycorPayrollJournalMappingLog.status == "SKIPPED",
    ]
    failed_conditions = [
        PaycorPayrollJournalMappingLog.maconomy_journal_number == journal_number,
        PaycorPayrollJournalMappingLog.status == "FAILED",
    ]

    skipped_count_res = await session.execute(
        select(func.count(PaycorPayrollJournalMappingLog.id)).where(*skipped_conditions)
    )
    failed_count_res = await session.execute(
        select(func.count(PaycorPayrollJournalMappingLog.id)).where(*failed_conditions)
    )
    counts = {
        "lines": int(lines_count_res.scalar_one() or 0),
        "skipped": int(skipped_count_res.scalar_one() or 0),
        "failed": int(failed_count_res.scalar_one() or 0),
    }

    if normalized_tab == "lines":
        lines_result = await session.execute(
            select(PaycorPayrollJournalMappingLog)
            .where(
                PaycorPayrollJournalMappingLog.maconomy_journal_number == journal_number,
                (PaycorPayrollJournalMappingLog.status == "SUCCESS")
                | (PaycorPayrollJournalMappingLog.status.is_(None)),
            )
            .order_by(
                PaycorPayrollJournalMappingLog.account_number.asc(),
                PaycorPayrollJournalMappingLog.entity_code.asc(),
                PaycorPayrollJournalMappingLog.work_location.asc(),
            )
            .offset(safe_offset)
            .limit(safe_limit)
        )
        rows = list(lines_result.scalars().all())
        items = [
            {
                "account_number": row.account_number,
                "entity_code": row.entity_code or "-",
                "work_location": row.work_location or "-",
                "stakeholder_code": row.stakeholder_code or "",
                "lines_count": row.lines_count or 0,
                "status": "Successful",
                "created_on_utc": row.created_on_utc.strftime("%d %b %Y, %H:%M:%S UTC"),
            }
            for row in rows
        ]
    else:
        target_conditions = skipped_conditions if normalized_tab == "skipped" else failed_conditions
        logs_result = await session.execute(
            select(PaycorPayrollJournalMappingLog)
            .where(*target_conditions)
            .order_by(PaycorPayrollJournalMappingLog.created_on_utc.desc())
            .offset(safe_offset)
            .limit(safe_limit)
        )
        rows = list(logs_result.scalars().all())
        items = [
            {
                "account_number": row.account_number or "-",
                "planner_id": row.paycor_planner_id or "-",
                "message": row.message or "No message recorded",
                "status": "Skipped" if normalized_tab == "skipped" else "Failed",
                "created_on_utc": row.created_on_utc.strftime("%d %b %Y, %H:%M:%S UTC"),
            }
            for row in rows
        ]

    total_count = counts[normalized_tab]
    return {
        "journal_number": journal_number,
        "tab": normalized_tab,
        "counts": counts,
        "total_count": total_count,
        "offset": safe_offset,
        "limit": safe_limit,
        "has_more": (safe_offset + len(items)) < total_count,
        "items": items,
    }


@router.get(
    "/user-activities",
    response_class=HTMLResponse,
    name="user_activities",
    include_in_schema=False,
)
async def user_activities(
    request: Request,
    current_user: AuthenticatedUser,
    session: Annotated[AsyncSession, Depends(get_db)],
    user: str | None = None,
) -> HTMLResponse:
    flash_message = request.session.pop("flash_message", None)
    flash_category = request.session.pop("flash_category", "success")

    query = select(UserActivityLog).order_by(UserActivityLog.created_on_utc.desc())
    if user:
        query = query.where(UserActivityLog.user == user)
    result = await session.execute(query.limit(500))
    activity_logs = list(result.scalars().all())

    distinct_result = await session.execute(
        select(UserActivityLog.user)
        .where(
            ~(
                (UserActivityLog.action == "login")
                & (UserActivityLog.status == "FAILED")
            )
        )
        .distinct()
        .order_by(UserActivityLog.user)
    )
    distinct_users = [row[0] for row in distinct_result.all()]

    return templates.TemplateResponse(
        request=request,
        name="user_activities.html",
        context={
            "current_user": current_user,
            "csrf_token": ensure_csrf_token(request),
            "activity_logs": activity_logs,
            "distinct_users": distinct_users,
            "selected_user": user,
            "flash_message": flash_message,
            "flash_category": flash_category,
        },
    )


def _detail_count(log: MaconomyCasewareRequestLog, key: str) -> int:
    value = (log.details or {}).get(key, 0)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _caseware_job_log_payload(
    log: MaconomyCasewareRequestLog,
) -> dict[str, object | None]:
    details = log.details if isinstance(log.details, dict) else {}
    checkpoint = details.get("text19")
    checkpoint = checkpoint if isinstance(checkpoint, dict) else {}
    return {
        "job_number": log.job_number,
        "action": log.action,
        "status": log.status,
        "message": log.message,
        "version_number": details.get("versionnumber"),
        "entity_number": checkpoint.get("entityNo"),
        "entity_id": checkpoint.get("entityId"),
        "created_on_utc": log.created_on_utc.isoformat(),
    }


def _set_flash(request: Request, message: str, category: str) -> None:
    request.session["flash_message"] = message
    request.session["flash_category"] = category


def _json_response_value(response: httpx.Response) -> object:
    try:
        return response.json()
    except ValueError:
        return {}


def _client_scoped_job_failure(job: dict[str, object]) -> str | None:
    stages = (
        ("CCH client creation", job.get("cchclientcreation")),
        ("CCH task creation", job.get("cchtaskcreation")),
    )
    for stage_name, stage_value in stages:
        if not isinstance(stage_value, dict):
            return f"{stage_name} result was not recorded."
        if stage_value.get("status") != "created":
            reason = stage_value.get("error") or f"{stage_name} failed."
            return str(reason)

    if job.get("maconomywritebackstatus") != "updated":
        reason = job.get("maconomywritebackerror")
        return str(reason or "Maconomy writeback failed.")
    return None


def _internal_api_error(payload: dict[str, object], status_code: int) -> str:
    detail = payload.get("detail")
    if isinstance(detail, dict):
        message = detail.get("message")
        if isinstance(message, str):
            return message
    if isinstance(detail, str):
        return detail
    return f"The job sync request failed with status {status_code}."
