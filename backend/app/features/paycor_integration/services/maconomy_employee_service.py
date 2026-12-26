"""Service for reading and creating employees in Maconomy."""

import asyncio
import base64
import uuid
from typing import Any, NamedTuple
from urllib.parse import quote
from datetime import datetime,timezone

import httpx

from app.core.config import Settings, get_settings


from app.features.paycor_integration.mappers import (
    map_paycor_employee_to_maconomy,
    map_paycor_employee_to_maconomy_update,
)

AUTH_CONTENT_TYPE = (
    "application/vnd.deltek.maconomy.authentication+json; "
    "charset=utf-8; version=3.0"
)
CONTAINER_ACCEPT = (
    "application/vnd.deltek.maconomy.containers+json; "
    "charset=utf-8; version=9.0"
)
CONTAINER_CONTENT_TYPE = (
    "application/vnd.deltek.maconomy.containers+json; "
    "charset=UTF-8; version=9.0"
)

EMPLOYEE_FIELDS = (
    "employeenumber",
    "name1",
    "firstname",
    "middlename",
    "lastname",
    # "initials",
    "specification4name",
    "employeetype",
    "remark5",
    "country",
    "dateemployed",
    "electronicmailaddress",
    "position",
    "superioremployee",
    "absenceapprover",
    "instancekey",
    "text10",
    "personaltitle",
    "entityname",
    "name2",
    "name3",
    "name5",
    "postaldistrict",
    "zipcode",
    "fixedworkingtimemonday",
    "fixedworkingtimetuesday",
    "fixedworkingtimewednesday",
    "fixedworkingtimethursday",
    "fixedworkingtimefriday",
    "fixedworkingtimesaturday",
    "fixedworkingtimesunday",
    "primaryemployeecategorynumber",
    "jobpricegroupnumber",
    
)

EMPLOYEE_LOOKUP_FIELDS = (
    "employeenumber",
)

USER_SOURCE_EMPLOYEE_FIELDS = (
    "employeenumber",
    "electronicmailaddress",
    "dateemployed",
)


EMPLOYEE_REVISION_CARD_FIELDS = (
    "selectioncriteriavar",
    "selectionfromdatevar",
    "selectiontodatevar",
)

EMPLOYEE_REVISION_TABLE_FIELDS = (
    "employeenumber",
    "name1",
    "firstname",
    "middlename",
    "lastname",
    # "initials",
    "country",
    "dateemployed",
    "electronicmailaddress",
    "position",
    "specification4name",
    "employeetype",
    "jobpricegroupnumber",
    "remark5",
    "text10",
    "date5",
    "instancekey",
    "personaltitle",
    "entityname",
    "superioremployee",
    "absenceapprover",
    "specification5name",
    "purposename",
    "name2",
    "name3",
    "name5",
    "postaldistrict",
    "zipcode",
    "fixedworkingtimemonday",
    "fixedworkingtimetuesday",
    "fixedworkingtimewednesday",
    "fixedworkingtimethursday",
    "fixedworkingtimefriday",
    "fixedworkingtimesaturday",
    "fixedworkingtimesunday",
)


class MaconomyCountryLookups(NamedTuple):
    us_states_by_name: dict[str, str]
    non_us_countries_by_alias: dict[str, str]


EMPLOYEE_FILTER_PAGE_SIZE = 1000


class MaconomyEmployeeServiceError(Exception):
    """Raised when a Maconomy employee operation fails."""


class MaconomyEmployeeService:
    def __init__(
        self,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.timeout = 60.0
        self.max_filter_pages = 1000

    async def get_all_employee_numbers(
        self,
    ) -> set[str]:
        """Return all existing Maconomy employee numbers."""

        try:
            async with httpx.AsyncClient(
                timeout=self.timeout
            ) as client:
                reconnect_token = (
                    await self._get_reconnect_token(
                        client
                    )
                )

                return await (
                    self._get_paginated_employee_numbers(
                        client,
                        reconnect_token,
                    )
                )

        except httpx.HTTPError as exc:
            raise MaconomyEmployeeServiceError(
                "Unable to retrieve Maconomy employees"
            ) from exc

    async def get_employee_by_number(
        self,
        employee_number: str,
    ) -> dict[str, Any] | None:
        """Return one Maconomy employee by employee number."""

        normalized_employee_number = str(
            employee_number
        ).strip()

        if not normalized_employee_number:
            raise MaconomyEmployeeServiceError(
                "Maconomy employee number is required"
            )

        try:
            async with httpx.AsyncClient(
                timeout=self.timeout
            ) as client:
                reconnect_token = (
                    await self._get_reconnect_token(
                        client
                    )
                )

                return await self._get_employee_by_number(
                    client,
                    reconnect_token,
                    normalized_employee_number,
                )

        except MaconomyEmployeeServiceError:
            raise

        except httpx.HTTPError as exc:
            raise MaconomyEmployeeServiceError(
                "Unable to retrieve Maconomy employee"
            ) from exc

    async def get_employee_reference_lookups(
        self,
    ) -> tuple[
        dict[str, str],
        dict[str, str],
        dict[str, str],
        MaconomyCountryLookups,
        dict[str, str],
        dict[str, str | None],
    ]:
        """Return employee reference lookups."""

        try:
            async with httpx.AsyncClient(
                timeout=self.timeout
            ) as client:
                reconnect_token = (
                    await self._get_reconnect_token(
                        client
                    )
                )

                (
                    entity_lookups,
                    specification4_lookups,
                    country_lookups,
                    employee_types_by_description,
                    job_price_groups_by_description,
                ) = await asyncio.gather(
                    self._get_reference_lookup(
                        client,
                        reconnect_token,
                        container_name="entities",
                        code_field="entityname",
                    ),
                    self._get_reference_lookup(
                        client,
                        reconnect_token,
                        container_name="specification4",
                        code_field="specification4name",
                    ),
                    self._get_country_lookup(
                        client,
                        reconnect_token,
                    ),
                    self._get_employee_type_lookup(
                        client,
                        reconnect_token,
                    ),
                    self._get_job_price_group_lookup(
                        client,
                        reconnect_token,
                    ),
                )

                entities_by_description, active_entities_by_code = (
                    entity_lookups
                )
                specification4_by_description, _ = (
                    specification4_lookups
                )

                return (
                    entities_by_description,
                    active_entities_by_code,
                    specification4_by_description,
                    country_lookups,
                    employee_types_by_description,
                    job_price_groups_by_description,
                )

        except MaconomyEmployeeServiceError:
            raise
        except httpx.HTTPError as exc:
            raise MaconomyEmployeeServiceError(
                "Unable to retrieve Maconomy employee reference data"
            ) from exc

    async def create_employee(
        self,
        paycor_employee_data: dict[str, Any],
    ) -> dict[str, Any]:
        """Create one Maconomy employee from one Paycor employee."""

        try:
            employee_payload = (
                map_paycor_employee_to_maconomy(
                    paycor_employee_data,
                    include_name_components=(
                        self.settings
                        .maconomy_send_name_components
                    ),
                )
            )

        except ValueError as exc:
            raise MaconomyEmployeeServiceError(
                str(exc)
            ) from exc

        mapped_data = employee_payload.get("data")

        if not isinstance(mapped_data, dict):
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy employee payload"
            )

        try:
            async with httpx.AsyncClient(
                timeout=self.timeout
            ) as client:
                reconnect_token = (
                    await self._get_reconnect_token(
                        client
                    )
                )

                instance_id, concurrency_token = (
                    await self._start_employee_creation(
                        client,
                        reconnect_token,
                    )
                )

                initialized_data, concurrency_token = (
                    await self._initialize_employee_card(
                        client,
                        reconnect_token,
                        instance_id,
                        concurrency_token,
                    )
                )

                employee_data = {
                    **initialized_data,
                    **mapped_data,
                }

                return await self._submit_employee_card(
                    client,
                    reconnect_token,
                    instance_id,
                    concurrency_token,
                    employee_data,
                )

        except httpx.RequestError as exc:
            request = getattr(
                exc,
                "request",
                None,
            )

            request_url = (
                str(request.url)
                if request is not None
                else self.settings.maconomy_url
            )

            raise MaconomyEmployeeServiceError(
                "Unable to connect to Maconomy: "
                f"{type(exc).__name__} while calling "
                f"{request_url}: {exc}"
            ) from exc
            
            
    #update employee
    async def update_employee(
        self,
        *,
        employee_number: str,
        paycor_employee_data: dict[str, Any],
        excluded_fields: set[str] | None = None,
    ) -> dict[str, Any]:
        """Update one current Maconomy employee revision."""

        normalized_employee_number = (
            str(employee_number).strip()
        )

        if not normalized_employee_number:
            raise MaconomyEmployeeServiceError(
                "Maconomy employee number is required"
            )

        try:
            expected_paycor_employee_number = str(
                paycor_employee_data.get(
                    "employeeNumber",
                    "",
                )
            ).strip()

            if not expected_paycor_employee_number:
                raise ValueError(
                    "Paycor employee number is required"
                )

            expected_paycor_employee_id = str(
                uuid.UUID(
                    str(
                        paycor_employee_data.get(
                            "paycorEmployeeId"
                        )
                    )
                )
            )

            desired_data = (
                map_paycor_employee_to_maconomy_update(
                    paycor_employee_data
                )
            )
            
            if (
                self.settings
                .maconomy_send_name_components
            ):
                desired_data.pop("name1", None)
            else:
                desired_data.pop("firstname", None)
                desired_data.pop("middlename", None)
                desired_data.pop("lastname", None)
            for field_name in excluded_fields or set():
                desired_data.pop(field_name, None)

        except (TypeError, ValueError) as exc:
            raise MaconomyEmployeeServiceError(
                str(exc)
            ) from exc

        try:
            async with httpx.AsyncClient(
                timeout=self.timeout
            ) as client:
                reconnect_token = (
                    await self._get_reconnect_token(
                        client
                    )
                )

                instance_id, concurrency_token = (
                    await self
                    ._start_employee_revision_instance(
                        client,
                        reconnect_token,
                    )
                )

                (
                    current_employee,
                    update_url,
                    concurrency_token,
                ) = await self._load_employee_revision(
                    client,
                    reconnect_token,
                    instance_id,
                    concurrency_token,
                    normalized_employee_number,
                )

                loaded_employee_number = str(
                    current_employee.get(
                        "employeenumber",
                        "",
                    )
                ).strip()

                if (
                    loaded_employee_number
                    != normalized_employee_number
                ):
                    raise MaconomyEmployeeServiceError(
                        "Maconomy returned a different "
                        "employee number"
                    )

                if (
                    loaded_employee_number
                    != expected_paycor_employee_number
                ):
                    raise MaconomyEmployeeServiceError(
                        "Maconomy employee number does not match "
                        "the Paycor employee number; "
                        "manual reconciliation is required"
                    )

                current_paycor_employee_id = str(
                    current_employee.get(
                        "remark5",
                        "",
                    )
                ).strip()

                if (
                    current_paycor_employee_id
                    and current_paycor_employee_id
                    != expected_paycor_employee_id
                ):
                    raise MaconomyEmployeeServiceError(
                        "Maconomy remark5 does not match "
                        "the Paycor employee UUID; manual "
                        "reconciliation is required"
                    )

                changed_data = {
                    field_name: desired_value
                    for field_name, desired_value
                    in desired_data.items()
                    if self._update_field_values_differ(
                        field_name,
                        current_employee.get(field_name),
                        desired_value,
                    )
                }

                if not changed_data:
                    return {
                        "updated": False,
                        "changedFields": [],
                        "employee": current_employee,
                    }

                changed_fields = sorted(
                    changed_data
                )

                changed_data["date5"] = (
                    datetime.now(timezone.utc)
                    .date()
                    .isoformat()
                )

                updated_employee = (
                    await self
                    ._submit_employee_revision_update(
                        client,
                        reconnect_token,
                        update_url,
                        concurrency_token,
                        current_employee,
                        changed_data,
                    )
                )

                return {
                    "updated": True,
                    "changedFields": changed_fields,
                    "employee": updated_employee,
                }

        except httpx.HTTPStatusError as exc:
            response_body = (
                exc.response.text.strip()
            )

            message = (
                "Maconomy employee update failed "
                f"with HTTP {exc.response.status_code}"
            )

            if response_body:
                message = (
                    f"{message}: "
                    f"{response_body[:2000]}"
                )

            raise MaconomyEmployeeServiceError(
                message
            ) from exc

        except httpx.HTTPError as exc:
            raise MaconomyEmployeeServiceError(
                "Maconomy employee update request failed"
            ) from exc
            
    

    async def assign_employee_dimensions(
        self,
        *,
        employee_number: str,
        specification5_name: str,
        purpose_name: str,
    ) -> dict[str, Any]:
        """Assign existing Specification 5 and Purpose to one Employee."""

        employee_number = str(employee_number).strip()
        specification5_name = str(specification5_name).strip()
        purpose_name = str(purpose_name).strip()

        if not all((employee_number, specification5_name, purpose_name)):
            raise MaconomyEmployeeServiceError(
                "Employee number, Specification 5, and Purpose "
                "are required for dimension assignment"
            )

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                reconnect_token = await self._get_reconnect_token(client)
                instance_id, concurrency_token = (
                    await self._start_employee_revision_instance(
                        client,
                        reconnect_token,
                    )
                )
                current_employee, update_url, concurrency_token = (
                    await self._load_employee_revision(
                        client,
                        reconnect_token,
                        instance_id,
                        concurrency_token,
                        employee_number,
                    )
                )

                loaded_employee_number = str(
                    current_employee.get("employeenumber") or ""
                ).strip()
                if loaded_employee_number != employee_number:
                    raise MaconomyEmployeeServiceError(
                        "Maconomy returned a different employee number"
                    )

                desired_data = {
                    "specification5name": specification5_name,
                    "purposename": purpose_name,
                }
                changed_data = {
                    field_name: value
                    for field_name, value in desired_data.items()
                    if str(current_employee.get(field_name) or "").strip()
                    != value
                }

                if not changed_data:
                    return {"updated": False, "changedFields": []}

                await self._submit_employee_revision_update(
                    client,
                    reconnect_token,
                    update_url,
                    concurrency_token,
                    current_employee,
                    changed_data,
                )

                return {
                    "updated": True,
                    "changedFields": sorted(changed_data),
                }

        except httpx.HTTPStatusError as exc:
            raise MaconomyEmployeeServiceError(
                "Maconomy Employee dimension assignment failed "
                f"with HTTP {exc.response.status_code}: "
                f"{exc.response.text.strip()[:2000]}"
            ) from exc

        except httpx.HTTPError as exc:
            raise MaconomyEmployeeServiceError(
                "Maconomy Employee dimension assignment request failed"
            ) from exc

    async def _get_reconnect_token(
        self,
        client: httpx.AsyncClient,
    ) -> str:
        shortname = quote(
            self.settings.maconomy_shortname,
            safe="",
        )

        url = (
            f"{self.settings.maconomy_url}"
            f"/maconomy-api/auth/{shortname}/login"
        )

        credentials = (
            f"{self.settings.maconomy_username}:"
            f"{self.settings.maconomy_password.get_secret_value()}"
        )

        encoded_credentials = base64.b64encode(
            credentials.encode("utf-8")
        ).decode("ascii")

        response = await client.get(
            url,
            headers={
                "Accept": AUTH_CONTENT_TYPE,
                "Maconomy-Authentication": "X-Reconnect",
                "Authorization": (
                    f"Basic {encoded_credentials}"
                ),
            },
        )
        response.raise_for_status()

        reconnect_token = response.headers.get(
            "Maconomy-Reconnect",
            "",
        ).strip()

        if (
            response.status_code != 204
            or not reconnect_token
        ):
            raise MaconomyEmployeeServiceError(
                "Maconomy authentication failed"
            )

        return reconnect_token

    async def _get_paginated_employee_numbers(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
    ) -> set[str]:
        url = f"{self._employees_read_url()}/filter"
        headers = self._container_headers(reconnect_token)

        employee_numbers: set[str] = set()
        page_size = EMPLOYEE_FILTER_PAGE_SIZE
        offset = 0

        for _ in range(self.max_filter_pages):
            payload = {
                "fields": list(EMPLOYEE_LOOKUP_FIELDS),
                "offset": offset,
                "limit": page_size,
            }

            response = await client.post(
                url,
                headers=headers,
                json=payload,
            )
            response.raise_for_status()

            try:
                filter_pane = response.json()["panes"]["filter"]
                meta = filter_pane["meta"]
                records = filter_pane["records"]

            except (KeyError, TypeError, ValueError) as exc:
                raise MaconomyEmployeeServiceError(
                    "Invalid Maconomy employee filter response"
                ) from exc

            if (
                not isinstance(meta, dict)
                or not isinstance(records, list)
            ):
                raise MaconomyEmployeeServiceError(
                    "Invalid Maconomy employee filter response"
                )

            row_total_count = self._parse_optional_filter_count(
                meta.get("rowTotalCount"),
                "rowTotalCount",
            )

            row_count = self._parse_filter_count(
                meta.get("rowCount"),
                "rowCount",
            )

            row_offset = self._parse_filter_count(
                meta.get("rowOffset"),
                "rowOffset",
            )

            if row_count != len(records):
                raise MaconomyEmployeeServiceError(
                    "Maconomy employee filter returned "
                    "an inconsistent row count"
                )

            if row_count == 0:
                if (
                    row_total_count is None
                    or offset >= row_total_count
                ):
                    return employee_numbers

                raise MaconomyEmployeeServiceError(
                    "Maconomy employee filter ended "
                    "before all records were returned"
                )

            if row_offset != offset:
                raise MaconomyEmployeeServiceError(
                    "Maconomy employee filter returned "
                    f"offset {row_offset}; expected {offset}"
                )

            for record in records:
                if not isinstance(record, dict):
                    raise MaconomyEmployeeServiceError(
                        "Invalid Maconomy employee record"
                    )

                employee_data = record.get("data")

                if not isinstance(employee_data, dict):
                    raise MaconomyEmployeeServiceError(
                        "Invalid Maconomy employee record"
                    )

                employee_number = employee_data.get(
                    "employeenumber"
                )

                if employee_number is None:
                    continue

                normalized_employee_number = str(
                    employee_number
                ).strip()

                if not normalized_employee_number:
                    continue

                employee_numbers.add(
                    normalized_employee_number
                )

            next_offset = row_offset + row_count

            if (
                row_total_count is not None
                and next_offset >= row_total_count
            ):
                return employee_numbers

            if next_offset <= offset:
                raise MaconomyEmployeeServiceError(
                    "Maconomy employee filter pagination "
                    "did not advance"
                )

            offset = next_offset

        raise MaconomyEmployeeServiceError(
            "Maconomy employee filter exceeded "
            "the maximum page limit"
        )

    async def _get_employee_by_number(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        employee_number: str,
    ) -> dict[str, Any] | None:
        escaped_employee_number = (
            employee_number.replace("'", "''")
        )
        response = await client.post(
            f"{self._employees_read_url()}/filter",
            headers=self._container_headers(
                reconnect_token
            ),
            json={
                "restriction": (
                    "employeenumber="
                    f"'{escaped_employee_number}'"
                ),
                "fields": list(
                    USER_SOURCE_EMPLOYEE_FIELDS
                ),
                "offset": 0,
                "limit": 2,
            },
        )
        response.raise_for_status()

        try:
            records = response.json()["panes"]["filter"][
                "records"
            ]

        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy employee filter response"
            ) from exc

        if not isinstance(records, list):
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy employee filter response"
            )

        employees: list[dict[str, Any]] = []

        for record in records:
            if not isinstance(record, dict):
                raise MaconomyEmployeeServiceError(
                    "Invalid Maconomy employee record"
                )

            employee = record.get("data")

            if not isinstance(employee, dict):
                raise MaconomyEmployeeServiceError(
                    "Invalid Maconomy employee record"
                )

            employees.append(employee)

        if not employees:
            return None

        if len(employees) > 1:
            raise MaconomyEmployeeServiceError(
                "Maconomy returned multiple employees for "
                f"employee number {employee_number}"
            )

        loaded_employee_number = str(
            employees[0].get("employeenumber", "")
        ).strip()

        if loaded_employee_number != employee_number:
            raise MaconomyEmployeeServiceError(
                "Maconomy returned a different employee number"
            )

        return employees[0]

    async def _get_reference_lookup(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        *,
        container_name: str,
        code_field: str,
    ) -> tuple[dict[str, str], dict[str, str]]:
        shortname = quote(
            self.settings.maconomy_shortname,
            safe="",
        )
        url = (
            f"{self.settings.maconomy_url}"
            "/maconomy-api/containers/"
            f"{shortname}/{container_name}/filter"
        )
        response = await client.post(
            url,
            headers=self._container_headers(
                reconnect_token
            ),
            json={
                "fields": [
                    code_field,
                    "description",
                    "blocked",
                ],
                "offset": 0,
                "limit": 1000,
            },
        )
        response.raise_for_status()

        try:
            filter_pane = response.json()["panes"][
                "filter"
            ]
            records = filter_pane["records"]
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy "
                f"{container_name} filter response"
            ) from exc

        if not isinstance(records, list):
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy "
                f"{container_name} filter response"
            )

        lookup: dict[str, str] = {}
        active_codes: dict[str, str] = {}

        for record in records:
            if not isinstance(record, dict):
                raise MaconomyEmployeeServiceError(
                    "Invalid Maconomy "
                    f"{container_name} record"
                )

            data = record.get("data")

            if not isinstance(data, dict):
                raise MaconomyEmployeeServiceError(
                    "Invalid Maconomy "
                    f"{container_name} record"
                )

            if data.get("blocked") is True:
                continue

            description_value = data.get(
                "description"
            )
            code_value = data.get(code_field)

            description = (
                str(description_value).strip()
                if description_value is not None
                else ""
            )
            code = (
                str(code_value).strip()
                if code_value is not None
                else ""
            )

            if code:
                active_codes[code.casefold()] = code

            if not description or not code:
                continue

            normalized_description = (
                " ".join(description.split()).casefold()
            )
            existing_code = lookup.get(
                normalized_description
            )

            if (
                existing_code is not None
                and existing_code != code
            ):
                raise MaconomyEmployeeServiceError(
                    "Maconomy reference data contains "
                    "multiple active codes for description "
                    f"{description!r}"
                )

            lookup[normalized_description] = code

        return lookup, active_codes

    async def _get_job_price_group_lookup(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
    ) -> dict[str, str | None]:
        """Map Maconomy Job Price Group descriptions to their numbers."""
        shortname = quote(self.settings.maconomy_shortname, safe="")
        container_url = (
            f"{self.settings.maconomy_url}/maconomy-api/containers/"
            f"{shortname}/jobpricegroups"
        )
        instance_response = await client.post(
            f"{container_url}/instances",
            headers=self._container_headers(reconnect_token),
            json={"panes": {
                "card": {"fields": [
                    "fromjobpricegroupnumber", "tojobpricegroupnumber",
                ]},
                "table": {"fields": ["jobpricegroupnumber", "description"]},
            }},
        )
        instance_response.raise_for_status()
        try:
            instance_id = str(uuid.UUID(
                instance_response.json()["meta"]["containerInstanceId"]
            ))
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy Job Price Groups instance response"
            ) from exc
        concurrency_token = self._get_concurrency_token(instance_response)

        url = f"{container_url}/instances/{instance_id}/data;any"
        page_size = 1000
        offset = 0
        lookup: dict[str, str | None] = {}

        for _ in range(self.max_filter_pages):
            headers = self._container_headers(reconnect_token)
            headers["Maconomy-Concurrency-Control"] = concurrency_token
            response = await client.post(
                url,
                headers=headers,
                json={"offset": offset, "limit": page_size},
            )
            response.raise_for_status()
            try:
                pane = response.json()["panes"]["table"]
                meta = pane["meta"]
                records = pane["records"]
            except (KeyError, TypeError, ValueError) as exc:
                raise MaconomyEmployeeServiceError(
                    "Invalid Maconomy Job Price Groups data response"
                ) from exc

            if not isinstance(meta, dict) or not isinstance(records, list):
                raise MaconomyEmployeeServiceError(
                    "Invalid Maconomy Job Price Groups data response"
                )
            row_count = self._parse_filter_count(meta.get("rowCount"), "rowCount")
            row_offset = self._parse_filter_count(meta.get("rowOffset"), "rowOffset")
            row_total_count = self._parse_optional_filter_count(
                meta.get("rowTotalCount"), "rowTotalCount"
            )
            if row_offset != offset or row_count != len(records):
                raise MaconomyEmployeeServiceError(
                    "Maconomy Job Price Groups returned inconsistent pagination"
                )
            if row_count == 0 and row_total_count is not None and offset < row_total_count:
                raise MaconomyEmployeeServiceError(
                    "Maconomy Job Price Groups ended before all records were returned"
                )

            for record in records:
                data = record.get("data") if isinstance(record, dict) else None
                if not isinstance(data, dict):
                    raise MaconomyEmployeeServiceError(
                        "Invalid Maconomy Job Price Group record"
                    )
                description = self._normalize_lookup_value(data.get("description"))
                number = self._normalize_lookup_value(data.get("jobpricegroupnumber"))
                if not description or not number:
                    continue
                key = " ".join(description.split()).casefold()
                if key in lookup and lookup[key] != number:
                    lookup[key] = None  # Ambiguous: reject only employees using this group.
                else:
                    lookup[key] = number

            offset += row_count
            if row_total_count is not None and offset >= row_total_count:
                break
            if row_count == 0 or (row_total_count is None and row_count < page_size):
                break
            concurrency_token = response.headers.get(
                "Maconomy-Concurrency-Control", concurrency_token
            ).strip()
        else:
            raise MaconomyEmployeeServiceError(
                "Maconomy Job Price Groups exceeded the maximum page limit"
            )

        if not lookup:
            raise MaconomyEmployeeServiceError(
                "Maconomy Job Price Groups returned no usable values"
            )
        return lookup

    async def _get_employee_type_lookup(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
    ) -> dict[str, str]:
        """Return employee-type aliases mapped to canonical values."""

        shortname = quote(
            self.settings.maconomy_shortname,
            safe="",
        )
        base_url = (
            f"{self.settings.maconomy_url}"
            "/maconomy-api/containers/"
            f"{shortname}"
        )
        headers = self._container_headers(reconnect_token)
        specification_response = await client.get(
            f"{base_url}/employees/specification",
            headers=headers,
        )
        specification_response.raise_for_status()

        try:
            panes = specification_response.json()["panes"]
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy Employees specification response"
            ) from exc

        if not isinstance(panes, dict):
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy Employees specification response"
            )

        subtype_container: str | None = None

        for pane in panes.values():
            if not isinstance(pane, dict):
                continue

            fields = pane.get("fields")

            if not isinstance(fields, dict):
                continue

            field = fields.get("employeetype")

            if not isinstance(field, dict):
                continue

            subtype_value = field.get("subtypeContainer")

            if (
                isinstance(subtype_value, str)
                and subtype_value.strip()
            ):
                subtype_container = subtype_value.strip()
                break

        if subtype_container is None:
            raise MaconomyEmployeeServiceError(
                "Maconomy Employees employeetype popup metadata "
                "is unavailable"
            )

        popup_response = await client.post(
            f"{base_url}/{quote(subtype_container, safe='')}/filter",
            headers=headers,
            json={
                "fields": [
                    "value",
                    "title",
                    "hidden",
                ],
                "offset": 0,
                "limit": 1000,
            },
        )
        popup_response.raise_for_status()

        try:
            records = popup_response.json()["panes"][
                "filter"
            ]["records"]
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy Employee Type popup response"
            ) from exc

        if not isinstance(records, list):
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy Employee Type popup response"
            )

        lookup: dict[str, str] = {}

        for record in records:
            data = (
                record.get("data")
                if isinstance(record, dict)
                else None
            )

            if not isinstance(data, dict) or data.get("hidden") is True:
                continue

            value = self._normalize_lookup_value(
                data.get("value")
            )

            if value is None:
                continue

            aliases = {
                value,
                self._normalize_lookup_value(
                    data.get("title")
                ),
            }

            for alias in aliases:
                if alias is None:
                    continue

                key = " ".join(alias.split()).casefold()
                existing_value = lookup.get(key)

                if (
                    existing_value is not None
                    and existing_value != value
                ):
                    raise MaconomyEmployeeServiceError(
                        "Maconomy Employee Type popup contains "
                        f"ambiguous value {alias!r}"
                    )

                lookup[key] = value

        if not lookup:
            raise MaconomyEmployeeServiceError(
                "Maconomy Employee Type popup returned no usable values"
            )

        return lookup

    @staticmethod
    def _normalize_lookup_value(value: Any) -> str | None:
        if value is None:
            return None

        normalized_value = " ".join(str(value).split())
        return normalized_value or None

    async def _get_country_lookup(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
    ) -> MaconomyCountryLookups:
        """Return separate US-state and non-US Country lookups."""

        shortname = quote(
            self.settings.maconomy_shortname,
            safe="",
        )
        url = (
            f"{self.settings.maconomy_url}"
            "/maconomy-api/containers/"
            f"{shortname}/countries/filter"
        )
        headers = self._container_headers(reconnect_token)
        page_size = 1000
        offset = 0
        us_states_by_name: dict[str, str] = {}
        ambiguous_us_state_names: set[str] = set()
        non_us_countries_by_alias: dict[str, str] = {}
        ambiguous_non_us_aliases: set[str] = set()

        for _ in range(self.max_filter_pages):
            response = await client.post(
                url,
                headers=headers,
                json={
                    "fields": [
                        "countrynumber",
                        "name",
                        "isocode",
                        "countrycode",
                        "eucountrycode",
                    ],
                    "offset": offset,
                    "limit": page_size,
                },
            )
            response.raise_for_status()

            try:
                filter_pane = response.json()["panes"]["filter"]
                meta = filter_pane["meta"]
                records = filter_pane["records"]
            except (KeyError, TypeError, ValueError) as exc:
                raise MaconomyEmployeeServiceError(
                    "Invalid Maconomy countries filter response"
                ) from exc

            if not isinstance(meta, dict) or not isinstance(
                records,
                list,
            ):
                raise MaconomyEmployeeServiceError(
                    "Invalid Maconomy countries filter response"
                )

            row_count = self._parse_filter_count(
                meta.get("rowCount"),
                "rowCount",
            )
            row_offset = self._parse_filter_count(
                meta.get("rowOffset"),
                "rowOffset",
            )

            if row_offset != offset or row_count != len(records):
                raise MaconomyEmployeeServiceError(
                    "Maconomy countries filter returned inconsistent pagination"
                )

            if row_count == 0:
                break

            for record in records:
                if not isinstance(record, dict):
                    raise MaconomyEmployeeServiceError(
                        "Invalid Maconomy country record"
                    )

                data = record.get("data")

                if not isinstance(data, dict):
                    raise MaconomyEmployeeServiceError(
                        "Invalid Maconomy country record"
                    )

                name_value = data.get("name")
                canonical_name = (
                    str(name_value).strip()
                    if name_value is not None
                    else ""
                )

                if not canonical_name:
                    continue

                iso_code = self._normalize_lookup_value(
                    data.get("isocode")
                )

                if (
                    iso_code is not None
                    and iso_code.casefold() == "us"
                ):
                    alias = (
                        " ".join(canonical_name.split()).casefold()
                    )

                    if alias in ambiguous_us_state_names:
                        continue

                    existing_name = us_states_by_name.get(alias)

                    if (
                        existing_name is not None
                        and existing_name != canonical_name
                    ):
                        us_states_by_name.pop(alias, None)
                        ambiguous_us_state_names.add(alias)
                        continue

                    us_states_by_name[alias] = canonical_name
                    continue

                for alias_value in (
                    canonical_name,
                    iso_code,
                    data.get("countrycode"),
                    data.get("eucountrycode"),
                ):
                    alias = (
                        " ".join(str(alias_value).split()).casefold()
                        if alias_value is not None
                        else ""
                    )

                    if (
                        not alias
                        or alias in ambiguous_non_us_aliases
                    ):
                        continue

                    existing_name = non_us_countries_by_alias.get(
                        alias
                    )

                    if (
                        existing_name is not None
                        and existing_name != canonical_name
                    ):
                        non_us_countries_by_alias.pop(alias, None)
                        ambiguous_non_us_aliases.add(alias)
                        continue

                    non_us_countries_by_alias[alias] = canonical_name

            offset = row_offset + row_count

            if row_count < page_size:
                break
        else:
            raise MaconomyEmployeeServiceError(
                "Maconomy countries filter exceeded the maximum page limit"
            )

        if (
            not us_states_by_name
            and not non_us_countries_by_alias
        ):
            raise MaconomyEmployeeServiceError(
                "Maconomy Countries master data returned no usable values"
            )

        return MaconomyCountryLookups(
            us_states_by_name=us_states_by_name,
            non_us_countries_by_alias=(
                non_us_countries_by_alias
            ),
        )

    async def _start_employee_creation(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
    ) -> tuple[str, str]:
        url = f"{self._employees_url()}/instances"

        payload = {
            "panes": {
                "card": {
                    "fields": list(EMPLOYEE_FIELDS),
                }
            }
        }

        response = await client.post(
            url,
            headers=self._container_headers(
                reconnect_token
            ),
            json=payload,
        )
        response.raise_for_status()

        try:
            instance_id = response.json()["meta"][
                "containerInstanceId"
            ]
            instance_id = str(
                uuid.UUID(instance_id)
            )

        except (
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy employee "
                "instance response"
            ) from exc

        concurrency_token = (
            self._get_concurrency_token(response)
        )

        return instance_id, concurrency_token
    
    async def _start_employee_revision_instance(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
    ) -> tuple[str, str]:
        url = (
            f"{self._employee_revisions_url()}"
            "/instances"
        )

        payload = {
            "panes": {
                "card": {
                    "fields": list(
                        EMPLOYEE_REVISION_CARD_FIELDS
                    ),
                },
                "table": {
                    "fields": list(
                        EMPLOYEE_REVISION_TABLE_FIELDS
                    ),
                },
            }
        }

        response = await client.post(
            url,
            headers=self._container_headers(
                reconnect_token
            ),
            json=payload,
        )
        response.raise_for_status()

        try:
            instance_id = response.json()["meta"][
                "containerInstanceId"
            ]

            instance_id = str(
                uuid.UUID(instance_id)
            )

        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy employee revision "
                "instance response"
            ) from exc

        concurrency_token = (
            self._get_concurrency_token(
                response
            )
        )

        return instance_id, concurrency_token
    
    async def _load_employee_revision(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        instance_id: str,
        concurrency_token: str,
        employee_number: str,
    ) -> tuple[dict[str, Any], str, str]:
        encoded_employee_number = quote(
            employee_number,
            safe="",
        )

        url = (
            f"{self._employee_revisions_url()}"
            f"/instances/{instance_id}/data;"
            f"employeenumber={encoded_employee_number}"
        )

        headers = self._container_headers(
            reconnect_token
        )
        headers["Maconomy-Concurrency-Control"] = (
            concurrency_token
        )

        response = await client.post(
            url,
            headers=headers,
            json={
                "offset": 0,
                "limit": 100,
            },
        )
        response.raise_for_status()

        try:
            table = response.json()["panes"][
                "table"
            ]
            records = table["records"]

            if (
                table["meta"]["rowCount"] != 1
                or len(records) != 1
            ):
                raise MaconomyEmployeeServiceError(
                    "Unexpected Maconomy employee "
                    "revision record count"
                )

            employee_data = records[0]["data"]

            update_link = table["links"][
                "action:update"
            ]

            update_url = update_link.get("href")

            if update_url is None:
                update_template = update_link[
                    "template"
                ]
                update_url = (
                    update_template.replace(
                        "{row}",
                        "0",
                    )
                )

        except MaconomyEmployeeServiceError:
            raise

        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy employee "
                "revision response"
            ) from exc

        if not isinstance(employee_data, dict):
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy employee "
                "revision data"
            )

        if (
            not isinstance(update_url, str)
            or not update_url.strip()
        ):
            raise MaconomyEmployeeServiceError(
                "Maconomy employee revision "
                "update URL is missing"
            )

        concurrency_token = (
            self._get_concurrency_token(
                response
            )
        )

        return (
            dict(employee_data),
            update_url,
            concurrency_token,
        )

    async def _initialize_employee_card(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        instance_id: str,
        concurrency_token: str,
    ) -> tuple[dict[str, Any], str]:
        url = (
            f"{self._employees_url()}/instances/"
            f"{instance_id}/data/panes/card/init"
        )

        headers = self._container_headers(
            reconnect_token
        )
        headers["Maconomy-Concurrency-Control"] = (
            concurrency_token
        )

        response = await client.post(
            url,
            headers=headers,
            json={},
        )
        response.raise_for_status()

        try:
            initialized_data = response.json()["data"]

        except (
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy employee "
                "initialization response"
            ) from exc

        if not isinstance(initialized_data, dict):
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy employee "
                "initialization response"
            )

        instance_key = initialized_data.get(
            "instancekey"
        )

        if (
            not isinstance(instance_key, str)
            or not instance_key.strip()
        ):
            raise MaconomyEmployeeServiceError(
                "Maconomy employee instance key "
                "is missing"
            )

        new_concurrency_token = (
            self._get_concurrency_token(response)
        )

        return (
            dict(initialized_data),
            new_concurrency_token,
        )

    async def _submit_employee_card(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        instance_id: str,
        concurrency_token: str,
        employee_data: dict[str, Any],
    ) -> dict[str, Any]:
        url = (
            f"{self._employees_url()}/instances/"
            f"{instance_id}/data/panes/card"
        )

        headers = self._container_headers(
            reconnect_token
        )
        headers["Maconomy-Concurrency-Control"] = (
            concurrency_token
        )
        response = await client.post(
            url,
            headers=headers,
            json={"data": employee_data},
        )
        
        if response.is_error:
            response_text = (
                response.text.strip()
                or "<empty Maconomy response body>"
            )

            raise MaconomyEmployeeServiceError(
                "Maconomy rejected the employee card "
                f"with HTTP {response.status_code}: "
                f"{response_text[:2000]}"
            )

        try:
            card = response.json()["panes"]["card"]
            records = card["records"]

            if (
                card["meta"]["rowCount"] != 1
                or len(records) != 1
            ):
                raise MaconomyEmployeeServiceError(
                    "Unexpected Maconomy employee "
                    "record count"
                )

            created_employee = records[0]["data"]

        except MaconomyEmployeeServiceError:
            raise

        except (
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy employee "
                "creation response"
            ) from exc

        if not isinstance(created_employee, dict):
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy employee "
                "creation response"
            )

        employee_number = created_employee.get(
            "employeenumber"
        )

        if (
            not isinstance(employee_number, str)
            or not employee_number.strip()
        ):
            raise MaconomyEmployeeServiceError(
                "Maconomy did not return an "
                "employee number"
            )

        return created_employee
    
    async def _submit_employee_revision_update(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        update_url: str,
        concurrency_token: str,
        current_employee: dict[str, Any],
        changed_data: dict[str, Any],
    ) -> dict[str, Any]:
        headers = self._container_headers(
            reconnect_token
        )
        headers["Maconomy-Concurrency-Control"] = (
            concurrency_token
        )

        response = await client.post(
            update_url,
            headers=headers,
            json={
                "data": changed_data,
                "offset": 0,
                "limit": 100,
            },
        )
        response.raise_for_status()

        return {
            **current_employee,
            **changed_data,
        }
        
    def _employees_url(self) -> str:
        shortname = quote(
            self.settings.maconomy_shortname,
            safe="",
        )

        return (
            f"{self.settings.maconomy_url}"
            f"/maconomy-api/containers/"
            f"{shortname}/employees"
        )

    def _employees_read_url(self) -> str:
        shortname = quote(
            self.settings.maconomy_shortname,
            safe="",
        )

        return (
            f"{self.settings.maconomy_url}"
            "/maconomy-api/containers/"
            f"{shortname}/showemployeeshr"
        )
        
    def _employee_revisions_url(self) -> str:
        shortname = quote(
            self.settings.maconomy_shortname,
            safe="",
        )

        return (
            f"{self.settings.maconomy_url}"
            "/maconomy-api/containers/"
            f"{shortname}/showemployeerevisions"
        )

    @staticmethod
    def _get_concurrency_token(
        response: httpx.Response,
    ) -> str:
        concurrency_token = response.headers.get(
            "Maconomy-Concurrency-Control",
            "",
        ).strip()

        try:
            return str(
                uuid.UUID(concurrency_token)
            )

        except (
            TypeError,
            ValueError,
        ) as exc:
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy concurrency token"
            ) from exc

    @staticmethod
    def _container_headers(
        reconnect_token: str,
    ) -> dict[str, str]:
        return {
            "Accept": CONTAINER_ACCEPT,
            "Content-Type": CONTAINER_CONTENT_TYPE,
            "Authorization": (
                f"X-Reconnect {reconnect_token}"
            ),
        }

    @staticmethod
    def _parse_filter_count(
        value: Any,
        field_name: str,
    ) -> int:
        if isinstance(value, bool):
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy employee filter "
                f"{field_name}: {value!r}"
            )

        if isinstance(value, int) and value >= 0:
            return value

        if isinstance(value, str):
            normalized_value = value.strip()

            if normalized_value.isdigit():
                return int(normalized_value)

        raise MaconomyEmployeeServiceError(
            "Invalid Maconomy employee filter "
            f"{field_name}: {value!r}"
        )


    @staticmethod
    def _parse_optional_filter_count(
        value: Any,
        field_name: str,
    ) -> int | None:
        if value is None:
            return None

        if isinstance(value, bool):
            raise MaconomyEmployeeServiceError(
                "Invalid Maconomy employee filter "
                f"{field_name}: {value!r}"
            )

        if isinstance(value, int):
            if value == -1:
                return None

            if value >= 0:
                return value

        if isinstance(value, str):
            normalized_value = value.strip()

            if normalized_value in {"", "-1"}:
                return None

            if normalized_value.isdigit():
                return int(normalized_value)

            if (
                normalized_value.endswith("+")
                and normalized_value[:-1].isdigit()
            ):
                return None

        raise MaconomyEmployeeServiceError(
            "Invalid Maconomy employee filter "
            f"{field_name}: {value!r}"
        )
        
    @staticmethod
    def _update_field_values_differ(
        field_name: str,
        current_value: Any,
        desired_value: Any,
    ) -> bool:
        if (
            field_name == "country"
            and isinstance(current_value, str)
            and isinstance(desired_value, str)
        ):
            return (
                current_value.strip().casefold()
                != desired_value.strip().casefold()
            )

        return MaconomyEmployeeService._values_differ(
            current_value,
            desired_value,
        )

    @staticmethod
    def _values_differ(
        current_value: Any,
        desired_value: Any,
    ) -> bool:
        if (
            isinstance(current_value, str)
            and isinstance(desired_value, str)
        ):
            return (
                current_value.strip()
                != desired_value.strip()
            )

        return current_value != desired_value
