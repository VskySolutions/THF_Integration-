import base64
import uuid
from typing import Any
from urllib.parse import quote

import httpx

from app.core.config import Settings, get_settings
from app.features.sap_concur_integration.mappers import (
    build_job_tasklist_map,
    build_task_code_map,
    map_concur_expense_report_to_maconomy_expensesheet,
    map_concur_expense_to_maconomy_expense,
    normalize,
    resolve_task_code,
)
from app.features.sap_concur_integration.constants import ProcessingStage
from app.features.sap_concur_integration.services.integration_log_service import record_warning
from app.features.sap_concur_integration.services.sap_concur_service import SAPConcurService

AUTH_CONTENT_TYPE = (
    "application/vnd.deltek.maconomy.authentication+json; charset=utf-8; version=3.0"
)
CONTAINER_ACCEPT = (
    "application/vnd.deltek.maconomy.containers+json; charset=utf-8; version=9.0"
)
CONTAINER_CONTENT_TYPE = (
    "application/vnd.deltek.maconomy.containers+json; charset=UTF-8; version=9.0"
)


class MaconomyServiceError(Exception):
    pass


class MaconomyService:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.timeout = 60.0
        self._reference_lookups: dict[str, dict[str, set[str]] | str] = {}

    def extract_job_number_from_client_engagement(self, value: str) -> str:
        """
        Extract job number from Client Engagement value.
        Example: "(75674.T0) 1130 SUCCESS AVE LLC" -> "75674"
        """
        import re
        # Prefer the parenthesized form per docstring: "(75674.T0) ..." -> "75674";
        # fall back to the legacy prefix match for values without parentheses.
        match = re.search(r'\(([^.]+)\.', value) or re.search(r'^([^.]+)', value)
        if match:
            return match.group(1)
        
        return value


    async def _resolve_report_engagement(
        self, expense_sheet_data: dict[str, Any]
    ) -> str:
        """Report customData -> raw engagement code from custom10 list item
        ``code`` (verbatim — no parsing; the code IS the Maconomy job number).

        Non-fatal (Req#26 FR-12/Q-3): missing entry, 404/None list item,
        empty reportId or ANY error -> "" ; the expensesheet is still
        created with available information. custom11 is NOT read here —
        taskname is line-only (user correction 2026-11-06).
        """
        custom_data = expense_sheet_data.get("customData") or []
        if not isinstance(custom_data, list) or not custom_data:
            return ""
        report_id = str(expense_sheet_data.get("reportId") or "")
        sap_concur_service = SAPConcurService()
        for entry in custom_data:
            if not isinstance(entry, dict) or entry.get("id") != "custom10":
                continue
            try:
                list_item = await sap_concur_service.get_list_items_by_id(
                    report_id=report_id,
                    user_id="",
                    context_type="",
                    item_id=str(entry.get("value") or ""),
                )
            except Exception:
                record_warning(
                    "CONCUR_ENGAGEMENT_LOOKUP_FAILED",
                    ProcessingStage.EXPENSE_SHEET_CREATION,
                    "Could not resolve the Concur engagement. The sheet will omit the engagement.",
                )
                return ""
            return str((list_item or {}).get("code") or "").strip()
        return ""


    async def create_expense_sheet(
        self, expense_sheet_data: dict[str, Any], employee_number: str | None = None
    ) -> dict[str, Any]:
        """Create a Maconomy expensesheet from a Concur report (Req#26 FR-9..FR-14).

        Report-level engagement only: report customData ``custom10`` ->
        Concur list item ``code`` (verbatim engagement code, FR-9) ->
        Maconomy ``jobs/filter`` existence check (FR-11) -> card field
        ``jobnumber`` written ONLY when resolved and non-blank (FR-10);
        instance-retrieval card slice includes ``jobnumber`` (FR-13).
        Any resolution failure/absence is non-fatal — the sheet is created
        with available information (FR-12, Q-3). No report-level task —
        ``custom11`` is never read here and ``taskname`` never lands on
        the card (line-only, user correction 2026-11-06). Covers router
        and retry callers alike (FR-14).
        """
        # Concur-side engagement read happens ONCE (not per attempt):
        # report customData custom10 -> raw code (verbatim; "" = absent).
        raw_jobnumber = await self._resolve_report_engagement(expense_sheet_data)

        # Per-attempt mapping so a retry re-derives the payload from scratch.
        def _map_sheet(jobnumber: str) -> dict[str, Any]:
            try:
                return map_concur_expense_report_to_maconomy_expensesheet(
                    expense_sheet_data,
                    employee_number=employee_number,
                    jobnumber=jobnumber,
                )
            except ValueError as map_exc:
                raise MaconomyServiceError(str(map_exc)) from map_exc

        # Transient-fault retry (FR-5): up to 2 attempts (initial + one
        # immediate retry), only on a genuine network failure. Each attempt
        # re-runs the full sequence (fresh token/instance — FR-10). A mapping
        # ValueError is a deterministic failure and is NOT retried. Duplicate
        # safety relies on the upstream pre-create re-check / sap_report_id
        # dedupe (documented trade-off).
        for attempt in range(2):
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    reconnect_token = await self._get_reconnect_token(client)

                    # Maconomy-side engagement resolution (Req#26 FR-11),
                    # after token like the line flow; non-fatal (FR-12/Q-3):
                    # missing/blank/not-found -> jobnumber omitted, sheet
                    # still created. No api_tasks call at report level.
                    jobnumber = ""
                    if raw_jobnumber:
                        try:
                            job_records = await self.get_job_records_by_job_numbers(
                                client, reconnect_token, [raw_jobnumber]
                            )
                            job_tasklist_map = build_job_tasklist_map(job_records)
                        except Exception:
                            record_warning(
                                "MACONOMY_ENGAGEMENT_LOOKUP_FAILED",
                                ProcessingStage.EXPENSE_SHEET_CREATION,
                                "Could not look up the Maconomy engagement. The sheet will omit the engagement.",
                            )
                        else:
                            if job_tasklist_map.get(normalize(raw_jobnumber)):
                                # verbatim — no '.' splitting (FR-2/FR-8)
                                jobnumber = str(raw_jobnumber).strip()
                            else:
                                record_warning(
                                    "MACONOMY_ENGAGEMENT_NOT_FOUND",
                                    ProcessingStage.EXPENSE_SHEET_CREATION,
                                    "The Maconomy engagement was not found. The sheet will omit the engagement.",
                                )

                    expensesheet_data = _map_sheet(jobnumber)

                    instance_id, concurrency_token = await self._retrieve_expense_sheet_instance(
                        client=client,
                        reconnect_token=reconnect_token,
                    )

                    _, concurrency_token = await self._initialize_expense_sheet_card(
                        client=client,
                        reconnect_token=reconnect_token,
                        instance_id=instance_id,
                        concurrency_token=concurrency_token,
                    )

                    url = f"{self._expense_sheet_url()}/instances/{instance_id}/data/panes/card"
                    headers = self._container_headers(reconnect_token)
                    headers["Maconomy-Concurrency-Control"] = concurrency_token
                    response = await client.post(url, headers=headers, json=expensesheet_data)

                    response.raise_for_status()

                    try:
                        payload = response.json()
                    except (KeyError, TypeError, ValueError) as json_exc:
                        raise MaconomyServiceError("Invalid Maconomy expense sheet response") from json_exc

                    if not isinstance(payload, dict):
                        raise MaconomyServiceError(
                            "Invalid Maconomy expense sheet response"
                        )

                    return payload
            except httpx.HTTPError as http_exc:
                if attempt >= 1:
                    # Second failure: surface the original error (NFR-2).
                    raise MaconomyServiceError("Maconomy request failed") from http_exc


    async def _get_reconnect_token(self, client: httpx.AsyncClient) -> str:
        shortname = quote(self.settings.maconomy_shortname, safe="")
        url = f"{self.settings.maconomy_url}/maconomy-api/auth/{shortname}/login"
        credentials = (
            f"{self.settings.maconomy_username}:"
            f"{self.settings.maconomy_password.get_secret_value()}"
        )
        encoded_credentials = base64.b64encode(credentials.encode("utf-8")).decode(
            "ascii"
        )

        response = await client.get(
            url,
            headers={
                "Accept": AUTH_CONTENT_TYPE,
                "Maconomy-Authentication": "X-Reconnect",
                "Authorization": f"Basic {encoded_credentials}",
            },
        )
        response.raise_for_status()

        token = response.headers.get("Maconomy-Reconnect", "").strip()

        if response.status_code != 204 or not token:
            raise MaconomyServiceError("Maconomy authentication failed")
        return token


    def _expense_sheet_url(self) -> str:
        shortname = quote(self.settings.maconomy_shortname, safe="")
        return f"{self.settings.maconomy_url}/maconomy-api/containers/{shortname}/expensesheets"


    def _jobs_url(self) -> str:
        shortname = quote(self.settings.maconomy_shortname, safe="")
        return f"{self.settings.maconomy_url}/maconomy-api/containers/{shortname}/jobs"


    def _api_tasks_url(self) -> str:
        shortname = quote(self.settings.maconomy_shortname, safe="")
        return f"{self.settings.maconomy_url}/maconomy-api/containers/{shortname}/api_tasks"


    async def _get_reference_codes_by_description(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        *,
        container_name: str,
        code_field: str,
        reference_name: str,
    ) -> dict[str, set[str]]:
        shortname = quote(self.settings.maconomy_shortname, safe="")
        url = (
            f"{self.settings.maconomy_url}"
            f"/maconomy-api/containers/{shortname}/{container_name}/filter"
        )
        try:
            response = await client.post(
                url,
                headers=self._container_headers(reconnect_token),
                json={
                    "fields": [code_field, "description", "blocked"],
                    "limit": 1000,
                    "offset": 0,
                },
            )
            response.raise_for_status()
            records = response.json()["panes"]["filter"]["records"]
        except httpx.HTTPError as exc:
            raise MaconomyServiceError(
                f"Maconomy {reference_name} lookup failed: {exc}"
            ) from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyServiceError(
                f"Invalid Maconomy {reference_name} lookup response"
            ) from exc

        if not isinstance(records, list):
            raise MaconomyServiceError(f"Invalid Maconomy {reference_name} lookup records")
        codes_by_description: dict[str, set[str]] = {}
        for record in records:
            if not isinstance(record, dict) or not isinstance(record.get("data"), dict):
                raise MaconomyServiceError(f"Invalid Maconomy {reference_name} lookup record")
            data = record["data"]
            if data.get("blocked") is True:
                continue
            description = normalize(data.get("description"))
            raw_code = data.get(code_field)
            code = str(raw_code).strip() if raw_code is not None else ""
            if description and code:
                codes_by_description.setdefault(description, set()).add(code)
        return codes_by_description


    async def _get_matching_reference_codes(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        description: str | None,
        *,
        container_name: str,
        code_field: str,
        reference_name: str,
    ) -> set[str]:
        description_key = normalize(description)
        if not description_key:
            return set()

        if container_name not in self._reference_lookups:
            try:
                self._reference_lookups[container_name] = (
                    await self._get_reference_codes_by_description(
                        client,
                        reconnect_token,
                        container_name=container_name,
                        code_field=code_field,
                        reference_name=reference_name,
                    )
                )
            except MaconomyServiceError as exc:
                self._reference_lookups[container_name] = str(exc)

        lookup = self._reference_lookups[container_name]
        if isinstance(lookup, str):
            raise MaconomyServiceError(lookup)
        return lookup.get(description_key, set())


    @staticmethod
    def _build_or_restriction(field: str, values: list[str]) -> str:
        escaped = [v.replace("'", "''") for v in values if v and v.strip()]
        return " or ".join(f"{field}='{v}'" for v in escaped)


    async def get_job_records_by_job_numbers(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        job_numbers: list[str],
    ) -> list[dict[str, Any]]:
        """ONE jobs/filter call for all job numbers.
        Returns raw records (jobnumber, tasklist); map building is done by
        task_code_mapper.build_job_tasklist_map (FR-4)."""
        if not job_numbers:
            return []
        restriction = self._build_or_restriction("jobnumber", job_numbers)
        payload = {
            "restriction": restriction,
            "fields": ["jobnumber", "tasklist"],
            "limit": max(len(job_numbers), 1),
        }
        try:
            response = await client.post(
                f"{self._jobs_url()}/filter",
                headers=self._container_headers(reconnect_token),
                json=payload,
            )
            response.raise_for_status()
            records = response.json()["panes"]["filter"]["records"]
        except httpx.HTTPError as exc:
            raise MaconomyServiceError(f"Maconomy jobs request failed: {exc}") from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyServiceError("Invalid Maconomy jobs response") from exc

        return [
            record["data"]
            for record in records
            if isinstance(record, dict) and isinstance(record.get("data"), dict)
        ]


    async def get_task_codes_by_task_lists(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        task_lists: list[str],
    ) -> list[dict[str, Any]]:
        """ONE api_tasks/filter call for all task lists, expense-eligible only.
        Returns raw task records (taskname, tasklist, description,
        activitynumber, activitytype)."""
        if not task_lists:
            return []
        or_clause = self._build_or_restriction("tasklist", task_lists)
        restriction = (
            f"({or_clause}) "
            "and canbeusedforexpenseregistration = true "
            "and allowexpenseregistration = true"
        )
        payload = {
            "restriction": restriction,
            "fields": [
                "taskname",
                "tasklist",
                "description",
                "activitynumber",
                "activitytype",
            ],
            "limit": 2000,
        }
        try:
            response = await client.post(
                f"{self._api_tasks_url()}/filter",
                headers=self._container_headers(reconnect_token),
                json=payload,
            )
            response.raise_for_status()
            records = response.json()["panes"]["filter"]["records"]
        except httpx.HTTPError as exc:
            raise MaconomyServiceError(f"Maconomy tasks request failed: {exc}") from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyServiceError("Invalid Maconomy tasks response") from exc

        return [
            record["data"]
            for record in records
            if isinstance(record, dict) and isinstance(record.get("data"), dict)
        ]


    @staticmethod
    def _container_headers(reconnect_token: str) -> dict[str, str]:
        return {
            "Accept": CONTAINER_ACCEPT,
            "Content-Type": CONTAINER_CONTENT_TYPE,
            "Authorization": f"X-Reconnect {reconnect_token}",
        }


    # Retrieve instance key from maconomy for expense sheet container 
    async def _retrieve_expense_sheet_instance(
            self,
            client: httpx.AsyncClient,
            reconnect_token: str,
        ) -> tuple[str, str]:
            url = f"{self._expense_sheet_url()}/instances"

            payload = {"panes":{"card":{"fields":["description","employeenumber","expensesheettext5","expensesheettext1","jobnumber","currency"]},"table":{"fields":[]}}}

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
                instance_id = str(uuid.UUID(instance_id))
    
            except (KeyError, TypeError, ValueError) as exc:
                raise MaconomyServiceError(
                    "Invalid Maconomy employee instance response"
                ) from exc
    
            concurrency_token = self._get_concurrency_token(
                response
            )
    
            return instance_id, concurrency_token


    # Initialize the expense sheet container with the required fields
    async def _initialize_expense_sheet_card(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        instance_id: str,
        concurrency_token: str,
    ) -> tuple[dict[str, Any], str]:
        url = (
            f"{self._expense_sheet_url()}/instances/"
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
 
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyServiceError(
                "Invalid Maconomy employee initialization response"
            ) from exc
 
        if not isinstance(initialized_data, dict):
            raise MaconomyServiceError(
                "Invalid Maconomy employee initialization response"
            )
 
        # instance_key = response.json["meta"].get("containerInstanceId")
 
        # if (
        #     not isinstance(instance_key, str)
        #     or not instance_key.strip()
        # ):
        #     raise MaconomyServiceError(
        #         "Maconomy expense sheet instance key is missing"
        #     )
 
        new_concurrency_token = self._get_concurrency_token(
            response
        )
        return dict(initialized_data), new_concurrency_token


    @staticmethod
    def _get_concurrency_token(
        response: httpx.Response,
    ) -> str:
        concurrency_token = response.headers.get(
            "Maconomy-Concurrency-Control",
            "",
        ).strip()
 
        try:
            return str(uuid.UUID(concurrency_token))
 
        except (TypeError, ValueError) as exc:
            raise MaconomyServiceError(
                "Invalid Maconomy concurrency token"
            ) from exc


    # ==================== Scoped employee fetch (report owners only) ====================
    async def get_employees_by_emails_from_maconomy(
        self,
        emails: list[str],
    ) -> list[dict[str, Any]]:
        # Normalize: trim, drop empties, dedupe (order preserved)
        normalized: list[str] = []
        for email in emails:
            cleaned = str(email or "").strip()
            if cleaned and cleaned not in normalized:
                normalized.append(cleaned)

        if not normalized:
            # FR-5: no owners → no Maconomy request
            return []


        # Transient-fault retry (FR-6): up to 2 attempts (initial + one
        # immediate retry), only on a genuine network failure. Each attempt
        # re-runs the full sequence (fresh token — FR-10). On the second
        # failure the original error is surfaced (NFR-2). Filter stays
        # electronicmailaddress.
        for attempt in range(2):
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    reconnect_token = await self._get_reconnect_token(client)
                    return await self._get_maconomy_employees_by_emails(
                        client,
                        reconnect_token,
                        normalized,
                    )
            except httpx.HTTPError as http_exc:
                if attempt >= 1:
                    raise MaconomyServiceError("Maconomy request failed") from http_exc


    async def _get_maconomy_employees_by_emails(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        emails: list[str],
    ) -> list[dict[str, Any]]:
        shortname = quote(self.settings.maconomy_shortname, safe="")
        url = f"{self.settings.maconomy_url}/maconomy-api/containers/{shortname}/showemployeeshr/filter"

        # FR-1: restriction mirrors get_expense_sheets_by_report_ids (or-joined equalities)
        # NFR-3: escape single quotes to prevent restriction injection
        id_conditions = " or ".join(
            f"electronicmailaddress = '{email.replace(chr(39), chr(39) * 2)}'"
            for email in emails
        )
        payload = {
            "restriction": id_conditions,
            "fields": ["companyname","companynumber","country","vendornumber","departmentnumber","electronicmailaddress","employeenumber","employeetype","instancekey","name1","position","superioremployee"],
            "limit": 900,
        }

        response = await client.post(
            url,
            headers=self._container_headers(reconnect_token),
            json=payload,
        )
        response.raise_for_status()

        try:
            employee_card = response.json()["panes"]["filter"]["records"]
            filtered_employees = [
                {
                    "employeenumber": item["data"]["employeenumber"],
                    "vendornumber": item["data"]["vendornumber"],
                    "email": item["data"]["electronicmailaddress"],
                    "employeename": item["data"]["name1"],
                    "instancekey": item["data"]["instancekey"],
                }
                for item in employee_card
                if item["data"]["electronicmailaddress"] and item["data"]["vendornumber"]
            ]
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyServiceError("Invalid employee response") from exc

        # FR-8/NFR-4: visibility into what was requested vs returned
        return filtered_employees


    # Maconomy Expenses

    # Expense Line Items
    async def _retrieve_expenses_instance(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
    ) -> tuple[str, str]:
        url = f"{self._expense_sheet_url()}/instances"

        payload = {"panes":{"card":{"fields":["description","employeenumber","expensesheettext5","expensesheettext1"]},"table":{"fields":["entrydate","expensesheetlinetext10","currency","linenumber","numberof","unitpricecurrency","specification4name","entityname","text","jobnumber","taskname","remark1"]}}} # "specification4name","locationname","amountbase", "specification4name"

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
            instance_id = str(uuid.UUID(instance_id))

        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyServiceError(
                "Invalid Maconomy employee instance response"
            ) from exc

        concurrency_token = self._get_concurrency_token(
            response
        )

        return instance_id, concurrency_token

    
    async def _initialize_expense_table(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        instance_id: str,
        concurrency_token: str,
        row: int,
    ) -> tuple[dict[str, Any], str]:
        url = (
            f"{self._expense_sheet_url()}/instances/"
            f"{instance_id}/data/panes/table/init"
        )
 
        headers = self._container_headers(
            reconnect_token
        )
        headers["Maconomy-Concurrency-Control"] = (
            concurrency_token
        )
        payload={"row":"end"}
        response = await client.post(
            url,
            headers=headers,
            json=payload,
        )
 
        response.raise_for_status()
 
        try:
            initialized_data = response.json()["data"]
 
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyServiceError(
                "Invalid Maconomy Expense line initialization response"
            ) from exc
 
        if not isinstance(initialized_data, dict):
            raise MaconomyServiceError(
                "Invalid Maconomy Expense line initialization response"
            )
 
        # instance_key = response.json["meta"].get("containerInstanceId")
 
        # if (
        #     not isinstance(instance_key, str)
        #     or not instance_key.strip()
        # ):
        #     raise MaconomyServiceError(
        #         "Maconomy expense sheet instance key is missing"
        #     )
 
        new_concurrency_token = self._get_concurrency_token(
            response
        )
        return dict(initialized_data), new_concurrency_token


    async def create_expense_line_items(
        self,
        expense_sheet_number: str,
        expense_data: list[dict[str, Any]],
        employee_number: str | None = None,
        report_id: str | None = None,
        user_id: str | None = None,
        context_type: str | None = None,
    ) -> dict[str, Any]:
        """Create Maconomy expense lines fault-tolerantly (3 phases).

        Phase A — per-line SAP Concur pre-resolution: fetch detail +
        resolve customData -> custom10 engagement `code` used VERBATIM as
        job_number (no '.' splitting, Req#26 FR-2/FR-7/FR-8) and custom11
        list-item `shortCode` (the Maconomy task code, matched against
        api_tasks `taskname` — user direction 2026-11-09); expense_type
        stays captured for log
        context only — it is no longer a resolution input. Collect the
        UNIQUE job numbers for the report. Per-line Concur failures are
        recorded (same behavior as before) and never abort the batch.

        Phase B — bulk Maconomy retrieval: ONE jobs/filter call +
        ONE api_tasks/filter call build the in-memory
        `jobnumber -> tasklist` and `jobno|tasklist|taskname ->
        taskcode` maps (Req#26 FR-1/FR-2). A retrieval failure records
        every pre-resolved line as failed and RETURNS — it never raises,
        because the expense sheet already exists (unchanged behavior).
        Phase C — per-line resolution: task code resolved via
        resolve_task_code against the custom11 shortCode (matched to
        api_tasks `taskname`; skip
        reasons verbatim per Req#26 FR-3/FR-4, fault tolerance FR-6),
        then match department and location against active Maconomy descriptions.
        Each reference lookup is loaded on demand once per sync execution.
        One failed/skipped line never terminates the report.

        Shared Maconomy session setup (client + reconnect token) is a
        report-level concern: if setup fails, MaconomyServiceError is
        raised as before.

        Returns (shape unchanged):
            {
                "succeeded": [{"expense_id", "line_number", "response"}, ...],
                "failed": [{"expense_id", "error_type", "message"}, ...],
                "total": int,
                "success_count": int,
                "failure_count": int,
            }
            Skips are recorded in "failed" with error_type "SKIPPED";
            Phase B retrieval failures carry message
            "Maconomy Jobs/Tasks retrieval failed: ...".
        """

        sap_concur_service = SAPConcurService()
        succeeded: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []

        def _record_skip(expense_id: str | None, reason: str) -> None:
            failed.append(
                {
                    "expense_id": expense_id or "",
                    "error_type": "SKIPPED",
                    "message": reason,
                }
            )

        # --- Phase A: per-line SAP Concur pre-resolution (FR-1) ---
        resolved_lines: list[dict[str, Any]] = []
        unique_job_numbers: list[str] = []
        seen_job_numbers: set[str] = set()

        for index, expense_item in enumerate(expense_data):
            expense_id = expense_item.get("expenseId")
            try:
                if not expense_id:
                    _record_skip(None, "missing expenseId")
                    continue


                # 1) Fetch detailed expense data from SAP Concur
                detailed_expense = (
                    await sap_concur_service.get_expenses_by_expense_id(
                        expense_id=expense_id,
                        report_id=report_id or "",
                        user_id=user_id or "",
                        context_type=context_type or "",
                    )
                )
                if detailed_expense is None:
                    _record_skip(
                        str(expense_id),
                        "could not retrieve detailed data for "
                        f"expense_id={expense_id}",
                    )
                    continue

                # 2) Resolve customData list items
                custom_data = detailed_expense.get("customData", [])
                custom_data_values: dict[str, Any] = {}
                skip_expense = False
                skip_reason = ""

                if custom_data:
                    for custom_entry in custom_data:
                        entry_id = custom_entry.get("id")
                        entry_value = custom_entry.get("value", "")

                        if not entry_id:
                            continue

                        # Only process custom1, custom2, custom5, custom9,
                        # custom10 (engagement), custom11 (task) — old
                        # engagement field removed (Req#26 FR-7)
                        if entry_id not in (
                            "custom1",
                            "custom2",
                            "custom5",
                            "custom9",
                            "custom10",
                            "custom11",
                        ):
                            continue

                        uses_default_code = entry_id in ("custom1", "custom2")
                        if uses_default_code and not normalize(entry_value):
                            continue

                        list_item = (
                            await sap_concur_service.get_list_items_by_id(
                                report_id=report_id or "",
                                user_id=user_id or "",
                                context_type=context_type or "",
                                item_id=entry_value,
                            )
                        )

                        if uses_default_code:
                            field = "location" if entry_id == "custom1" else "department"
                            custom_data_values[field] = (list_item or {}).get(
                                "value", ""
                            )
                            continue

                        if list_item is None:
                            skip_reason = (
                                "get_list_items_by_id returned None "
                                f"for {entry_id}={entry_value}"
                            )
                            skip_expense = True
                            break

                        if entry_id == "custom5":
                            # Travel Reason
                            custom_data_values["travel_reason"] = (
                                list_item.get("value", "")
                            )
                        elif entry_id == "custom11":
                            # Task Code — Concur list-item shortCode IS the
                            # Maconomy task code; matched against api_tasks
                            # `taskname` in Phase C (user direction 2026-11-09).
                            # get_list_items_by_id() returns snake_case keys
                            # (code/short_code/value) — read `short_code`.
                            custom_data_values["task_code"] = (
                                list_item.get("short_code", "")
                            )
                        elif entry_id == "custom10":
                            # Engagement — code IS the Maconomy job number
                            # (verbatim, no '.' splitting; Req#26 FR-7/FR-8)
                            engagement_code = list_item.get("code", "")
                            custom_data_values["Engagement"] = engagement_code
                            custom_data_values["job_number"] = engagement_code

                if skip_expense:
                    _record_skip(str(expense_id), skip_reason)
                    continue

                expense_type = str(
                    detailed_expense.get("expenseType", {}).get("name") or ""
                )
                job_number = str(
                    custom_data_values.get("job_number", "") or ""
                )
                detailed_expense["_custom_data_values"] = (
                    custom_data_values
                )

                resolved_lines.append(
                    {
                        "index": index,
                        "expense_id": str(expense_id),
                        "detailed_expense": detailed_expense,
                        "custom_data_values": custom_data_values,
                        "expense_type": expense_type,
                        "job_number": job_number,
                    }
                )

                job_key = job_number.strip()
                if job_key and job_key not in seen_job_numbers:
                    seen_job_numbers.add(job_key)
                    unique_job_numbers.append(job_key)

            except Exception as exc:
                # Same per-line capture behavior as before; never abort batch.
                failed.append(
                    {
                        "expense_id": str(expense_id)
                        if expense_id
                        else "",
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }
                )
                continue

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                # --- Report-level setup (raises on failure, as today) ---
                try:
                    reconnect_token = await self._get_reconnect_token(client)
                except httpx.HTTPError as exc:
                    raise MaconomyServiceError("Maconomy request failed") from exc


                # --- Phase B: ONE jobs/filter + ONE api_tasks/filter (FR-3/FR-8/FR-15) ---
                job_tasklist_map: dict[str, str] = {}
                task_code_map: dict[str, str] = {}

                if unique_job_numbers:
                    try:
                        job_records = (
                            await self.get_job_records_by_job_numbers(
                                client, reconnect_token, unique_job_numbers
                            )
                        )
                        job_tasklist_map = build_job_tasklist_map(job_records)

                        task_lists = sorted(
                            {
                                tl
                                for tl in job_tasklist_map.values()
                                if tl and tl.strip()
                            }
                        )
                        if task_lists:
                            task_records = (
                                await self.get_task_codes_by_task_lists(
                                    client, reconnect_token, task_lists
                                )
                            )
                            task_code_map = build_task_code_map(
                                task_records, job_tasklist_map
                            )
                            maconomy_tasknames = sorted(
                                {
                                    str(r.get("taskname") or "").strip()
                                    for r in task_records
                                    if str(r.get("taskname") or "").strip()
                                }
                            )
                    except Exception as exc:
                        # FR-19: expense sheet already created — never raise.
                        # Raising would roll back the DB mapping row and orphan
                        # the created sheet; instead fail every line here.
                        failure_message = (
                            f"Maconomy Jobs/Tasks retrieval failed: {exc}"
                        )
                        for entry in resolved_lines:
                            failed.append(
                                {
                                    "expense_id": entry["expense_id"],
                                    "error_type": type(exc).__name__,
                                    "message": failure_message,
                                }
                            )
                        return {
                            "succeeded": succeeded,
                            "failed": failed,
                            "total": len(expense_data),
                            "success_count": len(succeeded),
                            "failure_count": len(failed),
                        }

                # --- Phase C: resolve task code (custom11 code keyed,
                #     Req#26 FR-1) + create lines ---
                for entry in resolved_lines:
                    index = entry["index"]
                    expense_id = entry["expense_id"]
                    try:
                        (
                            tasklist,
                            task_code,
                            skip_reason,
                        ) = resolve_task_code(
                            entry["job_number"],
                            entry["custom_data_values"].get("task_code"),
                            job_tasklist_map,
                            task_code_map,
                        )
                        if skip_reason:
                            _record_skip(expense_id, skip_reason)
                            continue

                        department = entry["custom_data_values"].get("department")
                        entity_codes = await self._get_matching_reference_codes(
                            client,
                            reconnect_token,
                            department,
                            container_name="entities",
                            code_field="entityname",
                            reference_name="entity",
                        )
                        if len(entity_codes) > 1:
                            raise MaconomyServiceError(
                                f"Multiple active Maconomy entities match department {department!r}"
                            )

                        location = entry["custom_data_values"].get("location")
                        location_codes = await self._get_matching_reference_codes(
                            client,
                            reconnect_token,
                            location,
                            container_name="specification4",
                            code_field="specification4name",
                            reference_name="Spec4",
                        )
                        if len(location_codes) > 1:
                            raise MaconomyServiceError(
                                f"Multiple active Maconomy Spec4 codes match location {location!r}"
                            )

                        # 3) Map this line with its resolved Maconomy values.
                        expense_line_data = map_concur_expense_to_maconomy_expense(
                            entry["detailed_expense"],
                            expense_sheet_number=expense_sheet_number,
                            employee_number=employee_number,
                            job_number=entry["job_number"],
                            task_code=task_code,
                            entity_name=next(iter(entity_codes), None),
                            location_code=next(iter(location_codes), None),
                        )

                        # 4) Create the line in Maconomy — exact existing
                        #    per-line call sequence preserved
                        instance_id, concurrency_token = (
                            await self._retrieve_expenses_instance(
                                client=client,
                                reconnect_token=reconnect_token,
                            )
                        )

                        # Load existing expense sheet into the container
                        load_url = (
                            f"{self._expense_sheet_url()}/instances/"
                            f"{instance_id}/data;expensesheetnumber="
                            f"{quote(expense_sheet_number, safe='')}"
                        )
                        load_headers = self._container_headers(reconnect_token)
                        load_headers["Maconomy-Concurrency-Control"] = (
                            concurrency_token
                        )
                        load_response = await client.post(
                            load_url, headers=load_headers, json={}
                        )
                        load_response.raise_for_status()
                        concurrency_token = self._get_concurrency_token(
                            load_response
                        )

                        _, concurrency_token = (
                            await self._initialize_expense_table(
                                client=client,
                                reconnect_token=reconnect_token,
                                instance_id=instance_id,
                                concurrency_token=concurrency_token,
                                row=index + 1,
                            )
                        )

                        url = (
                            f"{self._expense_sheet_url()}/instances/"
                            f"{instance_id}/data/panes/table"
                        )
                        headers = self._container_headers(reconnect_token)
                        headers["Maconomy-Concurrency-Control"] = (
                            concurrency_token
                        )
                        response = await client.post(
                            url, headers=headers, json=expense_line_data
                        )
                        response.raise_for_status()

                        try:
                            payload = response.json()
                        except (KeyError, TypeError, ValueError) as json_exc:
                            raise MaconomyServiceError(
                                f"Invalid Maconomy expense line response "
                                f"for line {index}"
                            ) from json_exc

                        if not isinstance(payload, dict):
                            raise MaconomyServiceError(
                                f"Invalid Maconomy expense line response "
                                f"for line {index}"
                            )

                        # Extract line number (same shape the router uses)
                        line_number = ""
                        try:
                            records = (
                                payload.get("panes", {})
                                .get("table", {})
                                .get("records", [])
                            )
                            if records:
                                line_number = str(
                                    records[-1]
                                    .get("data", {})
                                    .get("linenumber", "")
                                )
                        except (KeyError, TypeError, IndexError):
                            line_number = ""

                        succeeded.append(
                            {
                                "expense_id": str(expense_id),
                                "line_number": line_number,
                                "response": payload,
                            }
                        )

                    except Exception as exc:
                        # Line-scoped failure: capture original exception and
                        # CONTINUE with the next line. Never re-raise here.
                        failed.append(
                            {
                                "expense_id": str(expense_id)
                                if expense_id
                                else "",
                                "error_type": type(exc).__name__,
                                "message": str(exc),
                            }
                        )
                        continue


        except MaconomyServiceError:
            raise
        except httpx.HTTPError as exc:
            # Only reachable from report-level setup outside the per-line guard
            raise MaconomyServiceError("Maconomy request failed") from exc

        return {
            "succeeded": succeeded,
            "failed": failed,
            "total": len(expense_data),
            "success_count": len(succeeded),
            "failure_count": len(failed),
        }

# ==================== Get expense sheets by SAP Concur report IDs (restricted) ====================
    async def get_expense_sheets_by_report_ids(
        self,
        report_ids: list[str],
    ) -> list[dict[str, Any]]:
        if not report_ids:
            return []
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                reconnect_token = await self._get_reconnect_token(client)
                return await self._get_maconomy_expense_sheets_by_report_ids(
                    client, reconnect_token, report_ids,
                )
        except httpx.HTTPError as exc:
            raise MaconomyServiceError("Maconomy request failed") from exc

    async def _get_maconomy_expense_sheets_by_report_ids(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        report_ids: list[str],
    )-> dict[str, Any] | None:
        shortname = quote(self.settings.maconomy_shortname, safe="")

        url = f"{self.settings.maconomy_url}/maconomy-api/containers/{shortname}/expensesheets/filter"

        # Restrict the filter to ONLY the given SAP Concur report IDs (order preserved)
        id_conditions = " or ".join(f"expensesheettext5 = '{report_id}'" for report_id in report_ids)
        # restriction = f"template=false and ({id_conditions})"
        restriction = id_conditions


        payload = {
            "restriction": restriction,
            "fields":["amountbase","approvaldate","approved","createddate","description","employeename","employeenumber","expensesheetnumber","expensesheettext5","expensesheettext1","fullyapproved","instancekey","submitted","vendorsettlementstatus"],
            "limit":500,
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
            expensesheets = response.json()["panes"]["filter"]["records"]

            # ONLY expensesheettext5 decides "already synced" (it always carries the
            # SAP Concur report ID when a record is returned); expensesheetnumber and
            # every other field are irrelevant to duplicate detection.
            filtered_expensesheets = []
            for item in expensesheets:
                sap_report_id = str(item["data"]["expensesheettext5"] or "").strip()
                if not sap_report_id:
                    continue
                filtered_expensesheets.append(
                    {
                        "expensesheetnumber": item["data"]["expensesheetnumber"],
                        "employeenumber": item["data"]["employeenumber"],
                        "instancekey": item["data"]["instancekey"],
                        "sap_report_id": sap_report_id,
                        "submitted": bool(item["data"].get("submitted")),
                        "approved": bool(item["data"].get("approved")),
                    }
                )

        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyServiceError("Invalid vendor response", exc) from exc

        extracted_ids = [sheet["sap_report_id"] for sheet in filtered_expensesheets]
        if expensesheets and not extracted_ids:
            # Should never happen under confirmed behavior (a returned record always
            # carries expensesheettext5) — retained as an anomaly tripwire.
            record_warning(
                "MACONOMY_REPORT_IDS_MISSING",
                ProcessingStage.REPORT_FETCH,
                f"Maconomy returned {len(expensesheets)} expense sheets with no Concur report IDs.",
                execution_wide=True,
            )
        return filtered_expensesheets


# ==================== Get expense sheet lines by expense sheet number ====================
    async def get_expense_sheet_lines_by_expensesheetnumber(
        self,
        expense_sheet_number: str,
    ) -> list[dict[str, Any]]:
        """Read existing expense lines of a Maconomy expense sheet.

        Returns one dict per table record:
        {"linenumber": <linenumber>, "expensesheetlinetext10": "<concur expense id>"}
        (`expensesheetlinetext10` stores the SAP Concur expense ID per line —
        FR-13; write side: expense_mapper.py:97).
        """
        if not expense_sheet_number or not expense_sheet_number.strip():
            raise MaconomyServiceError("Invalid expense sheet number")

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                reconnect_token = await self._get_reconnect_token(client)
                return await self._get_expense_sheet_lines_by_expensesheetnumber(
                    client,
                    reconnect_token,
                    expense_sheet_number.strip(),
                )
        except httpx.HTTPError as exc:
            raise MaconomyServiceError("Maconomy request failed") from exc

    async def _get_expense_sheet_lines_by_expensesheetnumber(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        expense_sheet_number: str,
    ) -> list[dict[str, Any]]:
        # 1) Dedicated container instance: card fields for the sheet identity,
        #    table fields limited to what line reconciliation needs.
        url = f"{self._expense_sheet_url()}/instances"
        instance_payload = {
            "panes": {
                "card": {
                    "fields": [
                        "expensesheetnumber",
                    ]
                },
                "table": {
                    "fields": [
                        "linenumber",
                        "expensesheetlinetext10",
                    ]
                },
            }
        }
        response = await client.post(
            url,
            headers=self._container_headers(reconnect_token),
            json=instance_payload,
        )
        response.raise_for_status()

        try:
            instance_id = response.json()["meta"]["containerInstanceId"]
            instance_id = str(uuid.UUID(instance_id))
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyServiceError(
                "Invalid Maconomy expense sheet instance response"
            ) from exc

        concurrency_token = self._get_concurrency_token(response)

        # 2) Load the sheet record and read the table pane (FR-12 payload).
        load_url = (
            f"{self._expense_sheet_url()}/instances/"
            f"{instance_id}/data;expensesheetnumber="
            f"{quote(expense_sheet_number, safe='')}"
        )
        load_headers = self._container_headers(reconnect_token)
        load_headers["Maconomy-Concurrency-Control"] = concurrency_token
        load_response = await client.post(
            load_url,
            headers=load_headers,
            json={"offset": 0, "limit": 100},
        )
        load_response.raise_for_status()

        # 3) Parse panes.table.records[].data (FR-13).
        try:
            load_payload = load_response.json()
            records = load_payload["panes"]["table"]["records"]
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyServiceError(
                "Invalid Maconomy expense sheet lines response"
            ) from exc

        if not isinstance(records, list):
            raise MaconomyServiceError(
                "Invalid Maconomy expense sheet lines response"
            )

        lines: list[dict[str, Any]] = []
        for record in records:
            data = record.get("data", {}) if isinstance(record, dict) else {}
            if not isinstance(data, dict):
                raise MaconomyServiceError(
                    "Invalid Maconomy expense sheet lines response"
                )
            lines.append(
                {
                    "linenumber": data.get("linenumber"),
                    "expensesheetlinetext10": str(
                        data.get("expensesheetlinetext10") or ""
                    ).strip(),
                }
            )
        return lines


# ==================== Submit expense sheet for approval in Maconomy ====================
    async def submit_expense_sheet(
        self,
        expense_sheet_number: str,
    ) -> dict[str, Any]:
        if not expense_sheet_number or not expense_sheet_number.strip():
            raise MaconomyServiceError("Invalid expense sheet number")

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                reconnect_token = await self._get_reconnect_token(client)
                return await self._submit_maconomy_expense_sheet(
                    client,
                    reconnect_token,
                    expense_sheet_number.strip(),
                )
        except httpx.HTTPError as exc:
            raise MaconomyServiceError("Maconomy request failed") from exc

    # Retrieve a container instance whose card pane declares the fields
    # needed to load + inspect an existing expense sheet before submitting.
    async def _retrieve_expense_sheet_instance_for_submit(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
    ) -> tuple[str, str]:
        url = f"{self._expense_sheet_url()}/instances"
        payload = {
            "panes": {
                "card": {
                    "fields": [
                        "expensesheetnumber",
                        "description",
                        "employeenumber",
                        "submitted",
                    ]
                },
                "table": {"fields": []},
            }
        }

        response = await client.post(
            url,
            headers=self._container_headers(reconnect_token),
            json=payload,
        )
        response.raise_for_status()

        try:
            instance_id = response.json()["meta"]["containerInstanceId"]
            instance_id = str(uuid.UUID(instance_id))
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyServiceError(
                "Invalid Maconomy expense sheet instance response"
            ) from exc

        concurrency_token = self._get_concurrency_token(response)
        return instance_id, concurrency_token

    async def _submit_maconomy_expense_sheet(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        expense_sheet_number: str,
    ) -> dict[str, Any]:
        instance_id, concurrency_token = (
            await self._retrieve_expense_sheet_instance_for_submit(
                client, reconnect_token
            )
        )

        # Load the existing expense sheet record into the container instance
        # (same pattern as expense line creation).
        load_url = (
            f"{self._expense_sheet_url()}/instances/"
            f"{instance_id}/data;expensesheetnumber="
            f"{quote(expense_sheet_number, safe='')}"
        )
        load_headers = self._container_headers(reconnect_token)
        load_headers["Maconomy-Concurrency-Control"] = concurrency_token
        load_response = await client.post(
            load_url, headers=load_headers, json={}
        )
        load_response.raise_for_status()
        concurrency_token = self._get_concurrency_token(load_response)

        try:
            load_payload = load_response.json()
            card = load_payload["panes"]["card"]
            records = card["records"]
            row_count = card["meta"]["rowCount"]
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyServiceError(
                "Invalid Maconomy expense sheet response"
            ) from exc

        if row_count != 1 or not records:
            raise MaconomyServiceError(
                f"Expense sheet {expense_sheet_number} not found in Maconomy"
            )

        record_data = (
            records[0].get("data", {})
            if isinstance(records[0], dict)
            else {}
        )

        # Idempotency: never invoke the action twice for the same sheet.
        if record_data.get("submitted"):
            return {
                "expense_sheet_number": expense_sheet_number,
                "submitted": True,
                "status": "ALREADY_SUBMITTED",
                "message": "Expense sheet already submitted",
                "response": load_payload,
            }

        action_url = (
            f"{self._expense_sheet_url()}/instances/"
            f"{instance_id}/data/panes/card/0/action;name=submitexpensesheet"
        )
        action_headers = self._container_headers(reconnect_token)
        action_headers["Maconomy-Concurrency-Control"] = concurrency_token
        response = await client.post(action_url, headers=action_headers, json={})
        response.raise_for_status()

        # The action already succeeded at this point, so a missing/invalid
        # concurrency token on THIS response must not fail the submission.
        try:
            concurrency_token = self._get_concurrency_token(response)
        except MaconomyServiceError:
            pass

        try:
            action_payload = response.json() if response.text.strip() else {}
        except ValueError:
            action_payload = {}

        return {
            "expense_sheet_number": expense_sheet_number,
            "submitted": True,
            "status": "SUBMITTED",
            "message": "Expense sheet submitted for approval",
            "response": action_payload,
        }


# ==================== Approve expense sheet in Maconomy ====================
    async def approve_expense_sheet(
        self,
        expense_sheet_number: str,
    ) -> dict[str, Any]:
        if not expense_sheet_number or not expense_sheet_number.strip():
            raise MaconomyServiceError("Invalid expense sheet number")

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                reconnect_token = await self._get_reconnect_token(client)
                return await self._approve_maconomy_expense_sheet(
                    client,
                    reconnect_token,
                    expense_sheet_number.strip(),
                )
        except httpx.HTTPError as exc:
            raise MaconomyServiceError("Maconomy request failed") from exc

    # Retrieve a container instance whose card pane declares the fields
    # needed to load + inspect an existing expense sheet before approving.
    async def _retrieve_expense_sheet_instance_for_approve(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
    ) -> tuple[str, str]:
        url = f"{self._expense_sheet_url()}/instances"
        payload = {
            "panes": {
                "card": {
                    "fields": [
                        "expensesheetnumber",
                        "description",
                        "employeenumber",
                        "submitted",
                        "approved",
                    ]
                },
                "table": {"fields": []},
            }
        }

        response = await client.post(
            url,
            headers=self._container_headers(reconnect_token),
            json=payload,
        )
        response.raise_for_status()

        try:
            instance_id = response.json()["meta"]["containerInstanceId"]
            instance_id = str(uuid.UUID(instance_id))
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyServiceError(
                "Invalid Maconomy expense sheet instance response"
            ) from exc

        concurrency_token = self._get_concurrency_token(response)
        return instance_id, concurrency_token

    async def _approve_maconomy_expense_sheet(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        expense_sheet_number: str,
    ) -> dict[str, Any]:
        instance_id, concurrency_token = (
            await self._retrieve_expense_sheet_instance_for_approve(
                client, reconnect_token
            )
        )

        # Load the existing expense sheet record into the container instance
        # (same pattern as submit / expense line creation).
        load_url = (
            f"{self._expense_sheet_url()}/instances/"
            f"{instance_id}/data;expensesheetnumber="
            f"{quote(expense_sheet_number, safe='')}"
        )
        load_headers = self._container_headers(reconnect_token)
        load_headers["Maconomy-Concurrency-Control"] = concurrency_token
        load_response = await client.post(
            load_url, headers=load_headers, json={}
        )
        load_response.raise_for_status()
        concurrency_token = self._get_concurrency_token(load_response)

        try:
            load_payload = load_response.json()
            card = load_payload["panes"]["card"]
            records = card["records"]
            row_count = card["meta"]["rowCount"]
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyServiceError(
                "Invalid Maconomy expense sheet response"
            ) from exc

        if row_count != 1 or not records:
            raise MaconomyServiceError(
                f"Expense sheet {expense_sheet_number} not found in Maconomy"
            )

        record_data = (
            records[0].get("data", {})
            if isinstance(records[0], dict)
            else {}
        )

        # Idempotency: never invoke the action twice for the same sheet.
        if record_data.get("approved"):
            return {
                "expense_sheet_number": expense_sheet_number,
                "approved": True,
                "status": "ALREADY_APPROVED",
                "message": "Expense sheet already approved",
                "response": load_payload,
            }

        action_url = (
            f"{self._expense_sheet_url()}/instances/"
            f"{instance_id}/data/panes/card/0/action;name=approveexpensesheet"
        )
        action_headers = self._container_headers(reconnect_token)
        action_headers["Maconomy-Concurrency-Control"] = concurrency_token
        action_body = {"offset": 0, "limit": 100}
        response = await client.post(
            action_url, headers=action_headers, json=action_body
        )
        response.raise_for_status()

        try:
            action_payload = response.json() if response.text.strip() else {}
        except ValueError:
            action_payload = {}

        return {
            "expense_sheet_number": expense_sheet_number,
            "approved": True,
            "status": "APPROVED",
            "message": "Expense sheet approved",
            "response": action_payload,
        }

