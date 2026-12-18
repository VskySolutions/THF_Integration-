"""Execution summaries persist no-change and empty runs without employee no-op logs."""

import asyncio
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from app.features.paycor_integration.models.employee_sync_execution import (
    EmployeeSyncExecution,
)
from app.features.paycor_integration.services.employee_execution_service import (
    run_employee_execution,
)
from app.features.paycor_integration.services.integration_log_service import (
    current_run_id,
    record_legal_entity,
)
from app.web.templating import templates


def session():
    db = SimpleNamespace(
        add=MagicMock(), commit=AsyncMock(), rollback=AsyncMock(),
        scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: [])),
    )
    db.get = AsyncMock(side_effect=lambda *args, **kwargs: db.add.call_args.args[0])
    return db


def test_update_no_changes_has_one_execution_row_and_summary():
    db = session()

    async def operation():
        assert current_run_id() is not None
        record_legal_entity(402085)
        return {"totalChecked": 3, "updatedCount": 0, "failedCount": 0,
                "skippedCount": 3, "results": []}

    asyncio.run(run_employee_execution(
        db, source="PAYCOR_MACONOMY", action="UPDATE", operation=operation,
    ))
    run = db.add.call_args.args[0]
    assert run.total_checked == run.skipped == 3
    assert run.employee_results == []
    assert run.legal_entities == ["402085"]
    assert "already up to date" in run.message
    assert run.status == "SUCCESS"
    db.add.assert_called_once()


def test_create_empty_run_is_visible():
    db = session()
    asyncio.run(run_employee_execution(
        db, source="PAYCOR_MACONOMY", action="CREATE",
        operation=AsyncMock(return_value=[]),
    ))
    run = db.add.call_args.args[0]
    assert run.status == "SUCCESS"
    assert run.total_checked == 0
    assert run.message == "No eligible employees found"


def test_mixed_create_counts_employees_not_component_logs():
    db = session()
    asyncio.run(run_employee_execution(
        db, source="PAYCOR_MACONOMY", action="CREATE",
        operation=AsyncMock(return_value=[
            {"paycorEmployeeNumber": "309", "status": "CREATED", "message": "Employee created"},
            {"paycorEmployeeNumber": "310", "status": "FAILED", "message": "Cannot map address"},
        ]),
    ))
    run = db.add.call_args.args[0]
    assert (run.total_checked, run.succeeded, run.failed, run.skipped) == (2, 1, 1, 0)
    assert run.status == "PARTIAL"
    assert len(run.employee_results) == 2


def test_initial_fetch_error_is_recorded_and_reraised():
    db = session()
    with pytest.raises(ValueError, match="Paycor unavailable"):
        asyncio.run(run_employee_execution(
            db, source="PAYCOR_MACONOMY", action="UPDATE",
            operation=AsyncMock(side_effect=ValueError("Paycor unavailable")),
        ))
    run = db.add.call_args.args[0]
    assert run.status == "FAILED"
    assert "Paycor unavailable" in run.message
    db.rollback.assert_awaited_once()


def test_sap_update_execution_retains_actionable_employee_results():
    db = session()
    asyncio.run(run_employee_execution(
        db, source="SAP_CONCUR", action="UPDATE",
        operation=AsyncMock(return_value={
            "total_fetched": 2, "updated": 1, "failed": 0, "skipped": 1,
            "results": [
                {"employee_number": "309", "action": "UPDATED", "status": "SUCCESS"},
                {"employee_number": "310", "action": "SKIPPED"},
            ],
        }),
    ))
    run = db.add.call_args.args[0]
    assert run.total_checked == 2
    assert run.succeeded == 1 and run.skipped == 1
    assert len(run.employee_results) == 1


def test_paycor_create_tracks_sap_failure_without_failing_maconomy():
    db = session()
    sap_log = SimpleNamespace(
        attempt_id=uuid.uuid4(), paycor_employee_number="309",
        paycor_employee_id=uuid.uuid4(),
        destination="SAP_CONCUR", step="sap_user",
        status=SimpleNamespace(value="FAILED"),
        message="SAP Concur user creation returned no created records",
    )
    db.scalars.return_value.all = lambda: [sap_log]
    asyncio.run(run_employee_execution(
        db, source="PAYCOR_MACONOMY", action="CREATE",
        operation=AsyncMock(return_value=[
            {"paycorEmployeeNumber": "309", "status": "CREATED", "message": "Maconomy employee created"},
        ]),
    ))
    paycor_run, sap_run = [call.args[0] for call in db.add.call_args_list]
    assert paycor_run.status == "SUCCESS"
    assert sap_run.status == "FAILED"
    assert sap_run.source == "SAP_CONCUR" and sap_run.action == "CREATE"
    assert sap_run.employee_results[0]["parentRunId"] == str(paycor_run.id)


def test_optional_maconomy_step_failure_is_visible_without_failing_employee():
    db = session()
    db.scalars.return_value.all = lambda: [SimpleNamespace(
        destination="PAYCOR_MACONOMY", step="specification5",
        status=SimpleNamespace(value="FAILED"),
    )]
    asyncio.run(run_employee_execution(
        db, source="PAYCOR_MACONOMY", action="CREATE",
        operation=AsyncMock(return_value=[
            {"paycorEmployeeNumber": "309", "status": "CREATED", "message": "Maconomy employee created"},
        ]),
    ))
    run = db.add.call_args.args[0]
    assert run.succeeded == 1 and run.failed == 0
    assert run.status == "PARTIAL"
    assert "related Maconomy step" in run.message


def test_execution_reloads_expired_run_after_employee_rollback():
    # An in-memory ORM session models the rollback of the shared request session.
    engine = create_engine("sqlite+pysqlite:///:memory:")
    EmployeeSyncExecution.__table__.create(engine)

    class AsyncAdapter:
        def __init__(self):
            self.sync = Session(engine, expire_on_commit=False)
            self.get_calls = []

        def add(self, value):
            self.sync.add(value)

        async def commit(self):
            self.sync.commit()

        async def rollback(self):
            self.sync.rollback()

        async def get(self, model, key, **kwargs):
            self.get_calls.append(kwargs)
            return self.sync.get(model, key, **kwargs)

        async def scalars(self, query):
            # The test only needs the execution table; no Paycor step logs exist.
            return SimpleNamespace(all=lambda: [])

    db = AsyncAdapter()

    async def operation():
        run = db.sync.get(EmployeeSyncExecution, current_run_id())
        db.sync.execute(select(EmployeeSyncExecution))
        db.sync.rollback()
        assert inspect(run).expired
        return {"totalChecked": 2, "updatedCount": 1, "failedCount": 1,
                "skippedCount": 0, "results": [
                    {"paycorEmployeeNumber": "306", "status": "UPDATED"},
                    {"paycorEmployeeNumber": "309", "status": "FAILED"},
                ]}

    try:
        asyncio.run(run_employee_execution(
            db, source="PAYCOR_MACONOMY", action="UPDATE", operation=operation,
        ))
        run = db.sync.get(EmployeeSyncExecution, db.sync.scalars(
            select(EmployeeSyncExecution.id)
        ).one())
        assert run.status == "PARTIAL"
        assert (run.succeeded, run.failed) == (1, 1)
        assert db.get_calls == [{"populate_existing": True}]
    finally:
        db.sync.close()
        engine.dispose()


def test_dashboard_renders_execution_as_latest_activity():
    run = EmployeeSyncExecution(
        id=uuid.uuid4(), source="PAYCOR_MACONOMY", action="UPDATE",
        started_at=datetime(2026, 12, 17, 17, 5, 1, tzinfo=timezone.utc),
        status="SUCCESS", total_checked=2, succeeded=0, failed=0, skipped=2,
        legal_entities=["402085"], message="2 already up to date",
        employee_results=[],
    )
    run.display_results = []
    html = templates.env.get_template("paycor_dashboard.html").render(
        current_user=None,
        url_for=lambda name, **kwargs: "/" + name,
        integration=SimpleNamespace(
            id=uuid.uuid4(), display_name="Paycor to Maconomy",
            source_system="Paycor", target_system="Maconomy", is_active=True,
        ),
        metrics=SimpleNamespace(
            latest_activity=run, total_activity=1, success_rate=100,
            created=0, failed=0,
        ),
        paycor_runs=[run], sap_runs=[], activity_logs=[], update_logs=[],
        flash_message=None, flash_category=None, csrf_token="test-token",
    )
    assert "17 Dec 2026, 17:05:01" in html
    assert "2 already up to date" in html


def test_execution_employee_details_are_attached_below_the_selected_row():
    template = templates.env.get_template("paycor_dashboard.html")
    source = template.environment.loader.get_source(
        template.environment, "paycor_dashboard.html"
    )[0]

    assert 'id="executionEmployeeDetail"' not in source
    assert "detailRow.addClass('execution-employee-detail').appendTo(body);" in source
    assert "row.appendTo(body);\n                detailRow.addClass" in source
    assert "detailRow.toggleClass('d-none', !opening);" in source
    assert "detailButton.attr('aria-expanded', String(opening));" in source
