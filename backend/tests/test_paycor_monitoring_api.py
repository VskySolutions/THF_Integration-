"""Read-only Paycor monitoring endpoints use existing records and pagination."""

import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings
from app.db.session import get_db
from app.features.paycor_integration.constants import (
    IntegrationAction,
    IntegrationStatus,
    TimesheetSubmissionMode,
    TimesheetSubmissionStatus,
)
from app.features.paycor_integration.models.employee_mapping_log import (
    PaycorEmployeeMappingLog,
)
from app.features.paycor_integration.models.employee_sync_execution import (
    EmployeeSyncExecution,
)
from app.features.paycor_integration.models.integration_log import PaycorIntegrationLog
from app.features.paycor_integration.models.timesheet_batch import PaycorTimesheetBatch
from app.features.paycor_integration.models.timesheet_integration_log import (
    PaycorTimesheetIntegrationLog,
)
from app.features.paycor_integration.routers.paycor_monitoring import router


def test_monitoring_routes_share_swagger_groups_with_sync_routes():
    from app.features.paycor_integration.routers.paycor_sync_employees import (
        router as employee_router,
    )
    from app.features.paycor_integration.routers.paycor_update_employees import (
        router as update_router,
    )
    from app.features.paycor_integration.routers.paycor_timesheets import (
        router as timesheet_router,
    )

    app = FastAPI()
    for existing in (employee_router, update_router, timesheet_router, router):
        app.include_router(existing, prefix="/api/v1")
    paths = app.openapi()["paths"]
    post_tags = {
        tag for operations in paths.values() for method, operation in operations.items()
        if method == "post" for tag in operation.get("tags", [])
    }
    for path in ("/api/v1/paycor/employee-executions",
                 "/api/v1/paycor/employee-executions/{execution_id}"):
        assert paths[path]["get"]["tags"] == [
            "paycor-integration", "paycor-integration-update",
        ]
        assert set(paths[path]["get"]["tags"]) <= post_tags
    for path in ("/api/v1/paycor/timesheets/submissions",
                 "/api/v1/paycor/timesheets/submissions/{submission_id}"):
        assert paths[path]["get"]["tags"] == ["paycor-timesheet-integration"]
        assert "paycor-timesheet-integration" in post_tags


class AsyncSessionAdapter:
    """Awaitable reads over an isolated, in-memory ORM test session."""

    def __init__(self, session):
        self.session = session

    async def scalar(self, query):
        return self.session.scalar(query)

    async def scalars(self, query):
        return self.session.scalars(query)

    async def get(self, model, key, **kwargs):
        return self.session.get(model, key, **kwargs)


def test_monitoring_lists_details_and_authentication():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    tables = [
        PaycorEmployeeMappingLog.__table__, EmployeeSyncExecution.__table__,
        PaycorIntegrationLog.__table__, PaycorTimesheetBatch.__table__,
        PaycorTimesheetIntegrationLog.__table__,
    ]
    with engine.begin() as connection:
        for table in tables:
            table.create(connection)

    session = Session(engine, expire_on_commit=False)
    try:
        now = datetime(2026, 12, 26, 7, 55, tzinfo=timezone.utc)
        runs = [
            EmployeeSyncExecution(
                id=uuid.uuid4(), source="PAYCOR_MACONOMY", action="UPDATE",
                started_at=now + timedelta(minutes=index), status="SUCCESS",
                total_checked=1, succeeded=1, failed=0, skipped=0,
                legal_entities=["402085"], message="Updated",
                employee_results=[{"paycorEmployeeNumber": "151", "status": "UPDATED"}],
            ) for index in range(27)
        ]
        sap_run = EmployeeSyncExecution(
            id=uuid.uuid4(), source="SAP_CONCUR", action="CREATE", started_at=now,
            status="SUCCESS", total_checked=0, succeeded=0, failed=0, skipped=0,
            legal_entities=[], employee_results=[],
        )
        session.add_all([*runs, sap_run])
        session.add(PaycorIntegrationLog(
            run_id=runs[-1].id, paycor_employee_id=uuid.uuid4(),
            paycor_employee_number="151", instance="402085",
            base_url="https://paycor.test", status=IntegrationStatus.SUCCESS,
            action=IntegrationAction.UPDATE, step="employee", message="Updated",
            created_on_utc=now,
        ))
        batch = PaycorTimesheetBatch(
            id=uuid.uuid4(), paycor_legal_entity_id=402085,
            source_start_date=date(2026, 12, 7), source_end_date=date(2026, 12, 20),
            pay_group_id="group-1", pay_period_start=date(2026, 12, 5),
            pay_period_end=date(2026, 12, 18), process_id=uuid.uuid4(),
        )
        attempts = [
            PaycorTimesheetIntegrationLog(
                id=uuid.uuid4(), timesheet_batch=batch, process_id=batch.process_id,
                submission_mode=TimesheetSubmissionMode.APPEND,
                status=status, payload={}, http_status=http_status,
                response=response, message=message,
                created_on_utc=now + timedelta(minutes=index),
            ) for index, (status, http_status, response, message) in enumerate([
                (TimesheetSubmissionStatus.FAILED, 503, {"error": "Unavailable"}, "Failed"),
                (TimesheetSubmissionStatus.ACCEPTED, 201, "Created", "Submitted"),
            ])
        ]
        attempts.extend(
            PaycorTimesheetIntegrationLog(
                id=uuid.uuid4(), timesheet_batch=batch, process_id=batch.process_id,
                submission_mode=TimesheetSubmissionMode.APPEND,
                status=TimesheetSubmissionStatus.FAILED, payload={},
                http_status=503, message="Retry failed",
                created_on_utc=now + timedelta(minutes=index + 2),
            ) for index in range(25)
        )
        session.add_all(attempts)
        session.commit()

        app = FastAPI()
        app.include_router(router, prefix="/api/v1")

        async def test_db():
            yield AsyncSessionAdapter(session)

        app.dependency_overrides[get_db] = test_db
        app.dependency_overrides[get_settings] = lambda: SimpleNamespace(
            accepted_api_keys=("test-key",)
        )
        with TestClient(app) as client:
            base = "/api/v1/paycor"
            assert client.get(f"{base}/employee-executions").status_code == 401
            assert client.get(f"{base}/timesheets/submissions").status_code == 401
            assert client.get(f"{base}/employee-executions", headers={"X-API-KEY": "bad"}).status_code == 403
            client.headers["X-API-KEY"] = "test-key"

            first = client.get(f"{base}/employee-executions").json()
            assert first["meta"] == {
                "page_no": 1, "page_size": 25, "page_count": 2, "total_rows": 27,
            }
            assert len(first["records"]) == 25
            assert first["records"][0]["execution_id"] == str(runs[-1].id)
            assert first["records"][0]["result"] == "Updated"
            assert len(client.get(f"{base}/employee-executions?page_no=2").json()["records"]) == 2
            assert client.get(f"{base}/employee-executions?page_no=3").json()["records"] == []
            assert client.get(f"{base}/employee-executions?page_no=0").status_code == 422

            detail = client.get(f"{base}/employee-executions/{runs[-1].id}").json()
            assert detail["employee_results"][0]["steps"][0]["message"] == "Updated"
            assert detail["total_checked"] == 1
            assert client.get(f"{base}/employee-executions/{sap_run.id}").status_code == 404
            assert client.get(f"{base}/employee-executions/{uuid.uuid4()}").status_code == 404

            timesheets = client.get(f"{base}/timesheets/submissions").json()
            assert timesheets["meta"] == {
                "page_no": 1, "page_size": 25, "page_count": 2, "total_rows": 27,
            }
            assert len(timesheets["records"]) == 25
            assert timesheets["records"][0]["submission_id"] == str(attempts[-1].id)
            assert timesheets["records"][0]["source_start_date"] == "2026-12-07"
            second = client.get(f"{base}/timesheets/submissions?page_no=2").json()
            assert len(second["records"]) == 2
            assert second["records"][0]["submission_id"] == str(attempts[1].id)
            assert second["records"][0]["status"] == "ACCEPTED"
            assert second["records"][0]["result"] == "Timesheet batch was submitted successfully to Paycor."
            assert second["records"][1]["status"] == "FAILED"
            assert client.get(f"{base}/timesheets/submissions?page_no=3").json()["records"] == []

            submission = client.get(f"{base}/timesheets/submissions/{attempts[1].id}").json()
            assert submission["timesheet_batch_id"] == str(batch.id)
            assert submission["process_id"] == str(batch.process_id)
            assert submission["response"] == "Created"
            assert client.get(f"{base}/timesheets/submissions/{uuid.uuid4()}").status_code == 404
    finally:
        session.close()
        engine.dispose()
