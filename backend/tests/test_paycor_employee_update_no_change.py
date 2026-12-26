"""Employee updates compare country case-insensitively without logging no-ops."""

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.features.paycor_integration.services import (
    employee_mapping_service,
    maconomy_employee_service,
)
from app.features.paycor_integration.services.maconomy_employee_service import (
    MaconomyEmployeeService,
)
from app.features.paycor_integration.services.paycor_employee_sync_service import (
    PaycorEmployeeSyncService,
)


@pytest.mark.parametrize(
    ("current_country", "desired_country", "updated"),
    [
        ("nj", "NJ", False),
        (" nj ", "NJ", False),
        ("ny", "NJ", True),
    ],
)
def test_employee_country_comparison(
    monkeypatch, current_country, desired_country, updated
):
    employee_id = uuid.uuid4()
    service = MaconomyEmployeeService.__new__(MaconomyEmployeeService)
    service.settings = SimpleNamespace(maconomy_send_name_components=True)
    service.timeout = 1.0
    service._get_reconnect_token = AsyncMock(return_value="reconnect")
    service._start_employee_revision_instance = AsyncMock(
        return_value=("instance", "concurrency")
    )
    service._load_employee_revision = AsyncMock(
        return_value=(
            {
                "employeenumber": "306",
                "remark5": str(employee_id),
                "country": current_country,
            },
            "https://maconomy.test/update",
            "concurrency",
        )
    )
    service._submit_employee_revision_update = AsyncMock(return_value={})
    monkeypatch.setattr(
        maconomy_employee_service,
        "map_paycor_employee_to_maconomy_update",
        lambda employee: {"country": desired_country},
    )

    result = asyncio.run(service.update_employee(
        employee_number="306",
        paycor_employee_data={
            "employeeNumber": "306",
            "paycorEmployeeId": str(employee_id),
        },
    ))

    assert result["updated"] is updated
    if updated:
        assert result["changedFields"] == ["country"]
        submitted = service._submit_employee_revision_update.await_args.args[-1]
        assert submitted["country"] == desired_country
        assert "date5" in submitted
    else:
        service._submit_employee_revision_update.assert_not_awaited()


def test_other_employee_fields_remain_case_sensitive():
    assert MaconomyEmployeeService._update_field_values_differ(
        "name1", "Jane Doe", "jane doe"
    )


def test_manual_update_still_returns_up_to_date_message():
    service = PaycorEmployeeSyncService.__new__(PaycorEmployeeSyncService)
    service.paycor_service = SimpleNamespace(
        get_employee_by_number=AsyncMock(return_value={"employeeNumber": "306"})
    )
    service._load_maconomy_employee_reference_lookups = AsyncMock(
        return_value=({}, {}, {}, None, {}, {})
    )
    service._resolve_maconomy_employee_references = (
        lambda employee, **kwargs: employee
    )
    service._apply_employee_address = lambda employee, **kwargs: employee
    service._apply_employee_working_time = lambda employee: employee
    service._load_maconomy_employee_numbers = AsyncMock(return_value={"306"})
    service._reconcile_existing_employee_mapping = AsyncMock()
    service._update_one_employee = AsyncMock(return_value={
        "status": "SKIPPED",
        "message": "Employee is already up to date; update skipped",
    })

    result = asyncio.run(service.update_employee_by_number(
        AsyncMock(), paycor_employee_number="306"
    ))

    assert result["status"] == "SKIPPED"
    assert "already up to date" in result["message"]
    service._update_one_employee.assert_awaited_once()


@pytest.mark.parametrize("ignored_fields", [[], ["absenceapprover"]])
def test_skipped_employee_update_returns_message_without_log(
    monkeypatch, ignored_fields
):
    employee_id = uuid.uuid4()
    mapping = SimpleNamespace(
        id=uuid.uuid4(),
        maconomy_employee_number="306",
        paycor_employee_number="306",
    )
    monkeypatch.setattr(
        employee_mapping_service,
        "get_mapping_by_paycor_employee",
        AsyncMock(return_value=mapping),
    )
    monkeypatch.setattr(
        employee_mapping_service,
        "update_termination_date",
        AsyncMock(return_value=mapping),
    )
    service = PaycorEmployeeSyncService.__new__(PaycorEmployeeSyncService)
    service._update_maconomy_employee_with_fallback = AsyncMock(
        return_value=({"updated": False, "changedFields": []}, ignored_fields)
    )
    service._write_log = AsyncMock()

    result = asyncio.run(service._update_one_employee(
        AsyncMock(),
        {
            "paycorEmployeeId": str(employee_id),
            "legalEntityId": 1,
            "employeeNumber": "306",
        },
    ))

    assert result["status"] == "SKIPPED"
    assert "update skipped" in result["message"]
    service._write_log.assert_not_awaited()


def test_actual_employee_update_still_writes_log(monkeypatch):
    employee_id = uuid.uuid4()
    mapping = SimpleNamespace(
        id=uuid.uuid4(),
        maconomy_employee_number="306",
        paycor_employee_number="306",
    )
    monkeypatch.setattr(
        employee_mapping_service,
        "get_mapping_by_paycor_employee",
        AsyncMock(return_value=mapping),
    )
    monkeypatch.setattr(
        employee_mapping_service,
        "update_termination_date",
        AsyncMock(return_value=mapping),
    )
    mark_updated = AsyncMock()
    monkeypatch.setattr(
        employee_mapping_service, "mark_mapping_updated", mark_updated
    )
    service = PaycorEmployeeSyncService.__new__(PaycorEmployeeSyncService)
    service._update_maconomy_employee_with_fallback = AsyncMock(
        return_value=({"updated": True, "changedFields": ["country"]}, [])
    )
    service._write_log = AsyncMock()

    result = asyncio.run(service._update_one_employee(
        AsyncMock(),
        {
            "paycorEmployeeId": str(employee_id),
            "legalEntityId": 1,
            "employeeNumber": "306",
        },
    ))

    assert result["status"] == "UPDATED"
    mark_updated.assert_awaited_once()
    service._write_log.assert_awaited_once()
