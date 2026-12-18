"""Monitoring groups new attempts while leaving uncorrelated history alone."""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from app.features.paycor_integration.services import integration_log_service
from app.features.paycor_integration.services.paycor_employee_sync_service import (
    PaycorEmployeeSyncService,
)

from app.features.paycor_integration.constants import IntegrationAction, IntegrationStatus
from app.features.paycor_integration.services.integration_log_service import (
    current_attempt_id,
    employee_attempt,
)
from app.web.employee_activity import employee_activity_summaries


NOW = datetime(2026, 12, 16, 17, 0, tzinfo=timezone.utc)


def log(step, status, *, attempt_id=None, destination=None, offset=0, base_url="maconomy"):
    return SimpleNamespace(
        id=uuid.uuid4(),
        attempt_id=attempt_id,
        destination=destination,
        step=step,
        created_on_utc=NOW + timedelta(seconds=offset),
        paycor_employee_number="309",
        paycor_employee_id=uuid.uuid4(),
        employee_mapping_log=SimpleNamespace(
            maconomy_employee_number="309", sap_concur_user_id=None
        ),
        paycor_employee_mapping_log_id=uuid.uuid4(),
        base_url=base_url,
        instance="402085",
        action=IntegrationAction.CREATE,
        status=status,
        message=f"{step}: {status.value}",
    )


def test_new_employee_attempt_groups_steps_without_losing_partial_failure():
    attempt = uuid.uuid4()
    rows = [
        log("specification5", IntegrationStatus.SUCCESS, attempt_id=attempt, destination="PAYCOR_MACONOMY"),
        log("purpose", IntegrationStatus.SUCCESS, attempt_id=attempt, destination="PAYCOR_MACONOMY", offset=1),
        log("dimensions", IntegrationStatus.SUCCESS, attempt_id=attempt, destination="PAYCOR_MACONOMY", offset=2),
        log("employee", IntegrationStatus.SUCCESS, attempt_id=attempt, destination="PAYCOR_MACONOMY", offset=3),
        log("sap_user", IntegrationStatus.FAILED, attempt_id=attempt, destination="SAP_CONCUR", offset=2),
    ]

    paycor, sap = employee_activity_summaries(rows, [], "sap")

    assert len(paycor) == len(sap) == 1
    assert paycor[0].status == IntegrationStatus.SUCCESS
    assert len(paycor[0].step_logs) == 4
    assert {step["step"] for step in paycor[0].step_logs} == {
        "employee", "specification5", "purpose", "dimensions"
    }
    assert sap[0].status == "FAILED"
    assert sap[0].action == "CREATE"


def test_retry_and_legacy_logs_are_not_merged_by_employee_or_time():
    rows = [
        log("employee", IntegrationStatus.FAILED, attempt_id=uuid.uuid4(), destination="PAYCOR_MACONOMY"),
        log("employee", IntegrationStatus.SUCCESS, attempt_id=uuid.uuid4(), destination="PAYCOR_MACONOMY"),
        log(None, IntegrationStatus.SUCCESS),
        log(None, IntegrationStatus.SUCCESS, base_url="sap/"),
    ]
    paycor, sap = employee_activity_summaries(rows, [], "sap")
    assert len(paycor) == 3
    assert len(sap) == 1


def test_standalone_sap_create_and_update_are_displayed():
    standalone = [SimpleNamespace(
        created_at=NOW,
        maconomy_employee_number="309",
        sap_concur_user_id="user-1",
        action=action,
        status="SUCCESS",
        old_version=None,
        new_version="1",
        message=action,
    ) for action in ("CREATE", "UPDATE")]
    paycor, sap = employee_activity_summaries([], standalone, "sap")
    assert not paycor
    assert [row.action for row in sap] == ["CREATE", "UPDATE"]


def test_employee_attempt_context_isolated_between_retries():
    with employee_attempt() as first:
        assert current_attempt_id() == first
    with employee_attempt() as second:
        assert current_attempt_id() == second
    assert first != second


def test_one_employee_sync_shares_id_across_steps_and_retry_gets_new_id():
    service = PaycorEmployeeSyncService.__new__(PaycorEmployeeSyncService)
    seen = []

    async def sync_one(*args, **kwargs):
        seen.extend([current_attempt_id(), current_attempt_id()])
        return {"status": "CREATED"}

    service._sync_one_employee = sync_one
    for _ in range(2):
        result = asyncio.run(service._sync_mapped_employee(
            AsyncMock(), {"employeeNumber": "309"}, maconomy_employee_numbers=set()
        ))
        assert result["status"] == "CREATED"
    assert seen[0] == seen[1]
    assert seen[2] == seen[3]
    assert seen[0] != seen[2]


def test_log_writer_stores_category_step_and_attempt(monkeypatch):
    monkeypatch.setattr(
        integration_log_service,
        "get_settings",
        lambda: SimpleNamespace(paycor_url="https://paycor.test"),
    )
    session = SimpleNamespace(add=MagicMock(), commit=AsyncMock(), refresh=AsyncMock())
    with employee_attempt() as attempt:
        result = asyncio.run(integration_log_service.create_log(
            session,
            mapping_id=None,
            paycor_employee_id=uuid.uuid4(),
            paycor_employee_number="309",
            legal_entity_id=402085,
            status=IntegrationStatus.SUCCESS,
            action=IntegrationAction.CREATE,
            message="Employee created",
        ))
    assert result.attempt_id == attempt
    assert result.destination == "PAYCOR_MACONOMY"
    assert result.step == "employee"
    session.add.assert_called_once_with(result)
