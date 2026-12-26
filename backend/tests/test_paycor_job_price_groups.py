"""Paycor skill labels resolve against Maconomy Job Price Group numbers."""

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.features.paycor_integration.mappers.employee_mapper import (
    map_paycor_employee_to_maconomy,
    map_paycor_employee_to_maconomy_update,
)
from app.features.paycor_integration.services.maconomy_employee_service import (
    MaconomyEmployeeService,
)
from app.features.paycor_integration.services.paycor_employee_sync_service import (
    PaycorEmployeeSyncService,
    PaycorEmployeeSyncServiceError,
)


def test_job_price_groups_are_loaded_from_instance_with_ambiguity_detected():
    service = MaconomyEmployeeService.__new__(MaconomyEmployeeService)
    service.settings = SimpleNamespace(
        maconomy_url="https://maconomy.test", maconomy_shortname="thmast01"
    )
    service.max_filter_pages = 2
    instance_id = "93273216-514f-417b-bc27-79451d215108"
    token = "82011b6b-bb06-4d91-bdd4-bc41a3c00425"
    paths = []

    def respond(request):
        assert request.method == "POST"
        paths.append(request.url.path)
        if request.url.path.endswith("/thmast01/jobpricegroups/instances"):
            assert json.loads(request.content)["panes"]["table"]["fields"] == [
                "jobpricegroupnumber", "description"
            ]
            return httpx.Response(200, headers={"Maconomy-Concurrency-Control": token},
                                  json={"meta": {"containerInstanceId": instance_id}})
        assert request.url.path.endswith(f"/instances/{instance_id}/data;any")
        assert request.headers["Maconomy-Concurrency-Control"] == token
        assert json.loads(request.content) == {"offset": 0, "limit": 1000}
        return httpx.Response(200, json={"panes": {"table": {
            "meta": {"rowCount": 4, "rowOffset": 0, "rowTotalCount": 4},
            "records": [{"data": {"description": name, "jobpricegroupnumber": code}}
                        for name, code in [
                            ("ICS", "1110"), ("Staff", "1080"),
                            ("Manager", "1040"), (" manager ", "9999"),
                        ]],
        }}})

    async def load():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await service._get_job_price_group_lookup(client, "token")

    assert asyncio.run(load()) == {"ics": "1110", "staff": "1080", "manager": None}
    assert len(paths) == 2


def test_job_price_groups_load_all_instance_data_pages():
    service = MaconomyEmployeeService.__new__(MaconomyEmployeeService)
    service.settings = SimpleNamespace(
        maconomy_url="https://maconomy.test", maconomy_shortname="thmast01"
    )
    service.max_filter_pages = 2
    offsets = []
    instance_id = "93273216-514f-417b-bc27-79451d215108"
    first_token = "82011b6b-bb06-4d91-bdd4-bc41a3c00425"
    next_token = "51cd7dfd-9dd5-4352-aec1-503731623349"

    def respond(request):
        if request.url.path.endswith("/jobpricegroups/instances"):
            return httpx.Response(200, headers={"Maconomy-Concurrency-Control": first_token},
                                  json={"meta": {"containerInstanceId": instance_id}})
        assert request.url.path.endswith(f"/instances/{instance_id}/data;any")
        offset = json.loads(request.content)["offset"]
        assert request.headers["Maconomy-Concurrency-Control"] == (
            first_token if offset == 0 else next_token
        )
        offsets.append(offset)
        names = [f"Group {i}" for i in range(1000)] if offset == 0 else ["ICS"]
        return httpx.Response(200, headers={"Maconomy-Concurrency-Control": next_token},
                              json={"panes": {"table": {
            "meta": {"rowCount": len(names), "rowOffset": offset,
                     "rowTotalCount": 1001},
            "records": [{"data": {
                "description": name, "jobpricegroupnumber": str(offset + index)
            }} for index, name in enumerate(names)],
        }}})

    async def load():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await service._get_job_price_group_lookup(client, "token")

    lookup = asyncio.run(load())
    assert offsets == [0, 1000]
    assert len(lookup) == 1001
    assert lookup["ics"] == "1000"


def resolve(skill_level, groups):
    return PaycorEmployeeSyncService._resolve_maconomy_employee_references(
        {"departmentNumber": "123456", "workLocationName": "Nashville",
         "skillLevel": skill_level},
        entities_by_description={"default": "ENTITY"},
        active_entities_by_code={},
        specification4_by_description={"nashville": "NASH"},
        employee_types_by_description={},
        job_price_groups_by_description=groups,
    )


@pytest.mark.parametrize(
    ("skill_level", "number"),
    [(" AdMiN ", "1110"), (" staff ", "1080"), ("ICS", "1110")],
)
def test_skill_level_resolves_to_number_for_create_and_update(skill_level, number):
    employee = resolve(skill_level, {"ics": "1110", "staff": "1080"})
    employee.update({
        "paycorEmployeeId": str(uuid.uuid4()), "employeeNumber": "151",
        "legalEntityId": 402085,
    })
    for mapper in (map_paycor_employee_to_maconomy, map_paycor_employee_to_maconomy_update):
        if mapper is map_paycor_employee_to_maconomy:
            payload = mapper(employee, require_address=False)
        else:
            payload = mapper(employee)
        data = payload.get("data", payload)
        assert data["jobpricegroupnumber"] == number


@pytest.mark.parametrize(
    ("skill_level", "groups", "message"),
    [("Unknown", {"ics": "1110"}, "No Maconomy Job Price Group"),
     ("Admin", {"ics": None}, "Ambiguous Maconomy Job Price Group")],
)
def test_unmatched_or_ambiguous_skill_level_fails_explicitly(skill_level, groups, message):
    with pytest.raises(PaycorEmployeeSyncServiceError, match=message):
        resolve(skill_level, groups)


def test_empty_skill_level_does_not_send_job_price_group():
    employee = resolve(None, {"ics": "1110"})
    employee.update({
        "paycorEmployeeId": str(uuid.uuid4()), "employeeNumber": "151",
        "legalEntityId": 402085,
    })
    assert "jobpricegroupnumber" not in map_paycor_employee_to_maconomy(
        employee, require_address=False
    )["data"]


def test_batch_continues_after_employee_with_unknown_skill_level(monkeypatch):
    from app.features.paycor_integration.services import paycor_employee_sync_service as module

    monkeypatch.setattr(module, "get_active_service", AsyncMock())
    monkeypatch.setattr(module, "map_paycor_employee", lambda employee, **kwargs: employee)
    service = PaycorEmployeeSyncService.__new__(PaycorEmployeeSyncService)
    employees = [
        {"id": str(uuid.uuid4()), "paycorEmployeeId": str(uuid.uuid4()),
         "employeeNumber": number, "legalEntityId": 402085,
         "departmentNumber": "123456", "workLocationName": "Nashville",
         "skillLevel": skill}
        for number, skill in [("151", "Unknown"), ("152", "Staff")]
    ]
    service.paycor_service = SimpleNamespace(
        get_all_employee_data=AsyncMock(return_value=(employees, [], {}, {})),
        enrich_employee_with_person=lambda employee, **kwargs: employee,
        enrich_employee_with_annual_hours=lambda employee, **kwargs: employee,
    )
    service._load_maconomy_employee_numbers = AsyncMock(return_value={"151", "152"})
    service._load_maconomy_employee_reference_lookups = AsyncMock(return_value=(
        {"default": "ENTITY"}, {}, {"nashville": "NASH"}, None, {},
        {"ics": "1110", "staff": "1080"},
    ))
    service._apply_employee_address = lambda employee, **kwargs: employee
    service._apply_employee_working_time = lambda employee: employee
    service._reconcile_existing_employee_mapping = AsyncMock(
        return_value=SimpleNamespace(id=uuid.uuid4())
    )
    service._update_one_employee = AsyncMock(return_value={
        "status": "UPDATED", "message": "updated",
    })
    service._write_log = AsyncMock()
    session = SimpleNamespace(rollback=AsyncMock())

    result = asyncio.run(service.sync_updated_employees(session))

    assert result["failedCount"] == 1
    assert result["updatedCount"] == 1
    assert "No Maconomy Job Price Group" in result["results"][0]["message"]
    assert service._update_one_employee.await_args.args[1][
        "maconomyJobPriceGroupNumber"
    ] == "1080"


def test_manual_create_resolves_skill_level_after_custom_field_enrichment():
    service = PaycorEmployeeSyncService.__new__(PaycorEmployeeSyncService)
    service.paycor_service = SimpleNamespace(
        get_employee_by_number=AsyncMock(return_value={
            "paycorEmployeeId": str(uuid.uuid4()), "employeeNumber": "151",
            "legalEntityId": 402085, "departmentNumber": "123456",
            "workLocationName": "Nashville",
        }),
        get_creation_custom_fields_by_employee_ids=AsyncMock(return_value={
            "151": {"skillLevel": "Admin"},
        }),
        enrich_employee_with_custom_fields=lambda employee, **kwargs: {
            **employee, "skillLevel": "Admin",
        },
    )
    service._load_maconomy_employee_reference_lookups = AsyncMock(return_value=(
        {"default": "ENTITY"}, {}, {"nashville": "NASH"}, None, {},
        {"ics": "1110"},
    ))
    service._apply_employee_address = lambda employee, **kwargs: employee
    service._apply_employee_working_time = lambda employee: employee
    service._load_maconomy_employee_numbers = AsyncMock(return_value=set())
    service._sync_mapped_employee = AsyncMock(return_value={"status": "CREATED"})

    result = asyncio.run(service.sync_employee_by_number(
        SimpleNamespace(), paycor_employee_number="151"
    ))

    assert result["status"] == "CREATED"
    assert service._sync_mapped_employee.await_args.args[1][
        "maconomyJobPriceGroupNumber"
    ] == "1110"
