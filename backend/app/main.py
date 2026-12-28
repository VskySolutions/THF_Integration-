from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.middleware.sessions import SessionMiddleware

from app.authentication import router as dashboard_auth_router
from app.core.config import get_settings
from app.features.auth.routers import router as auth_router
from app.features.maconomy_caseware_cloud_intergration.routers import (
    job_sync_router,
    router as maconomy_caseware_cloud_router,
)
from app.features.sap_concur_integration.routers.create_maconomy_expense_sheet import (
    router as sap_concur_router,
)
from app.features.sap_concur_employee_integration.routers import (
    router as sap_concur_employee_router,
)
from app.features.sap_concur_invoice_integration.routers import (
    router as sap_concur_invoice_router,
)
from app.features.sap_concur_invoice_integration_v2.routers import (
    router as sap_concur_invoice_v2_router,
)
from app.features.sap_concur_engagements_and_tasks_integration.routers import (
    router as sap_concur_engagements_tasks_router,
)
from app.features.sap_concur_vendor_integration.routers.sap_concur_vendors import (
    router as sap_concur_vendors_router,
)
from app.features.sap_concur_vendor_payment_integration.routers.sap_concur_vendor_payments import (
    router as sap_concur_vendor_payments_router,    
)
from app.features.exception_logs import install_exception_logging
from app.features.schedular_services import (
    PaycorPayrollSchedulerService,
    PaycorSchedulerService,
    PaycorTimesheetSchedulerService,
    SchedulerService,
)
from app.features.xcm_cch_axcess_integration.routers import (
    manual_cch_task_mapping_router,
    pending_cch_task_mapping_router,
)
from app.features.xcm_cch_client_scoped_integration.routers import (
    router as xcm_cch_client_scoped_router,
)
from app.web import router as web_router

#paycor imports 
#from app.features.paycor_integration.routers import get_new_employees_router
from app.features.paycor_integration.routers import paycor_router,paycor_update_router,paycor_timesheets_router,paycor_monitoring_router
from app.features.paycor_maconomy_user_integration.routes import (
    router as paycor_maconomy_user_router,
)
from app.features.paycor_payroll_integration.routers import (
    list_api_router as paycor_payroll_list_router,
    payroll_detail_router as paycor_payroll_detail_router,
    payroll_processing_router as paycor_payroll_processing_router,
)

#Hubspot imports
from app.features.hubspot_contact_consolidated_integration.routers import (
    consolidated_bulk_sync_router,
    consolidated_company_manual_sync_router,
    consolidated_contact_manual_sync_router,
)
from app.features.hubspot_contact_consolidated_integration_v1.routers import (
    consolidated_bulk_sync_v1_router,
    consolidated_company_sync_v1_router,
    consolidated_contact_sync_v1_router,
)
@asynccontextmanager
async def lifespan(_: FastAPI):
    # Database connections are created lazily by SQLAlchemy and disposed on exit.
    from app.db.session import engine

    scheduler_settings = get_settings()
    scheduler = SchedulerService(scheduler_settings)
    paycor_scheduler = PaycorSchedulerService(scheduler_settings)
    paycor_timesheet_scheduler = (
        PaycorTimesheetSchedulerService(
            scheduler_settings
        )
    )
    paycor_payroll_scheduler = PaycorPayrollSchedulerService(scheduler_settings)
    await scheduler.start()
    try:
        await paycor_scheduler.start()
    except Exception:
        await scheduler.shutdown()
        raise
    try:
        await paycor_timesheet_scheduler.start()
    except Exception:
        await paycor_scheduler.shutdown()
        await scheduler.shutdown()
        raise
    try:
        await paycor_payroll_scheduler.start()
    except Exception:
        await paycor_timesheet_scheduler.shutdown()
        await paycor_scheduler.shutdown()
        await scheduler.shutdown()
        raise
    try:
        yield
    finally:
        await paycor_payroll_scheduler.shutdown()
        await paycor_timesheet_scheduler.shutdown()
        await paycor_scheduler.shutdown()
        await scheduler.shutdown()
        await engine.dispose()


settings = get_settings()
app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    docs_url="/docs" if settings.docs_enabled else None,
    redoc_url="/redoc" if settings.docs_enabled else None,
    lifespan=lifespan,
)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.web_session_secret.get_secret_value(),
    session_cookie="falcon_dashboard_session",
    max_age=settings.web_session_max_age_seconds,
    same_site="lax",
    https_only=settings.web_session_https_only,
)
install_exception_logging(app)


@app.get("/health", tags=["health"])
async def health_check() -> dict[str, str]:
    return {"status": "ok"}


app.include_router(dashboard_auth_router)
app.include_router(web_router)
app.include_router(auth_router, prefix=settings.api_v1_prefix)
app.include_router(maconomy_caseware_cloud_router, prefix=settings.api_v1_prefix)
app.include_router(job_sync_router, prefix=settings.api_v1_prefix)
app.include_router(sap_concur_router, prefix=settings.api_v1_prefix)
app.include_router(sap_concur_employee_router, prefix=settings.api_v1_prefix)
app.include_router(sap_concur_invoice_router, prefix=settings.api_v1_prefix)
app.include_router(sap_concur_invoice_v2_router, prefix=settings.api_v1_prefix)
app.include_router(
    sap_concur_engagements_tasks_router, prefix=settings.api_v1_prefix
)
app.include_router(sap_concur_vendors_router, prefix=settings.api_v1_prefix)
app.include_router(sap_concur_vendor_payments_router, prefix=settings.api_v1_prefix)

app.include_router(pending_cch_task_mapping_router, prefix=settings.api_v1_prefix)
app.include_router(manual_cch_task_mapping_router, prefix=settings.api_v1_prefix)
app.include_router(xcm_cch_client_scoped_router, prefix=settings.api_v1_prefix)

#paycor router
app.include_router(paycor_router, prefix=settings.api_v1_prefix)
app.include_router(paycor_update_router, prefix=settings.api_v1_prefix)
app.include_router(paycor_timesheets_router, prefix=settings.api_v1_prefix)
app.include_router(paycor_monitoring_router, prefix=settings.api_v1_prefix)
app.include_router(paycor_maconomy_user_router, prefix=settings.api_v1_prefix)
app.include_router(paycor_payroll_processing_router, prefix=settings.api_v1_prefix)
app.include_router(paycor_payroll_list_router, prefix=settings.api_v1_prefix)
app.include_router(paycor_payroll_detail_router, prefix=settings.api_v1_prefix)

# Consolidated HubSpot contact integration router
app.include_router(consolidated_bulk_sync_router, prefix=settings.api_v1_prefix)
app.include_router(consolidated_company_manual_sync_router, prefix=settings.api_v1_prefix)
app.include_router(consolidated_contact_manual_sync_router, prefix=settings.api_v1_prefix)
app.include_router(consolidated_bulk_sync_v1_router, prefix=settings.api_v1_prefix)
app.include_router(consolidated_company_sync_v1_router, prefix=settings.api_v1_prefix)
app.include_router(consolidated_contact_sync_v1_router, prefix=settings.api_v1_prefix)
