import base64
import uuid
from collections.abc import Sequence
from typing import Any
from urllib.parse import quote

import httpx

from app.core.config import Settings, get_settings


AUTH_CONTENT_TYPE = (
    "application/vnd.deltek.maconomy.authentication+json; charset=utf-8; version=3.0"
)
CONTAINER_ACCEPT = (
    "application/vnd.deltek.maconomy.containers+json; charset=utf-8; version=9.0"
)
CONTAINER_CONTENT_TYPE = (
    "application/vnd.deltek.maconomy.containers+json; charset=UTF-8; version=9.0"
)

GENERAL_JOURNAL_CARD_FIELDS = (
    "approvalgroupdatesubmittedvar",
    "approvalgroupinstancekey",
    "approvalgroupsubmittedbyvar",
    "approvalhierarchyenabledheadervar",
    "approvalhierarchyenabledlinesvar",
    "automaticvouchervar",
    "basecurrency",
    "cardentitydescriptionvar",
    "cardlocalspec10descriptionvar",
    "cardlocalspec1descriptionvar",
    "cardlocalspec2descriptionvar",
    "cardlocalspec3descriptionvar",
    "cardlocalspec4descriptionvar",
    "cardlocalspec5descriptionvar",
    "cardlocalspec6descriptionvar",
    "cardlocalspec7descriptionvar",
    "cardlocalspec8descriptionvar",
    "cardlocalspec9descriptionvar",
    "cardlocationdescriptionvar",
    "cardprojectdescriptionvar",
    "cardpurposedescriptionvar",
    "cardrelationtitlevar",
    "cardspecification10descriptionvar",
    "cardspecification1descriptionvar",
    "cardspecification2descriptionvar",
    "cardspecification3descriptionvar",
    "cardspecification4descriptionvar",
    "cardspecification5descriptionvar",
    "cardspecification6descriptionvar",
    "cardspecification7descriptionvar",
    "cardspecification8descriptionvar",
    "cardspecification9descriptionvar",
    "companyname1var",
    "companynumber",
    "createddate",
    "createrevjournal",
    "defaulttransactiontype",
    "documentarchivenumber",
    "documentname",
    "entityname",
    "entrytotalcontrol",
    "entrytotalcurrent",
    "entrytotaldifferencevar",
    "fiscalyear",
    "headerapprovaldatevar",
    "headerapprovedorrejectedbyvar",
    "headercurrentapprovalstatusdescriptionvar",
    "headerremarkvar",
    "intervalforcopying",
    "invertentrieswhencopying",
    "journalnumber",
    "keeplineswhenposting",
    "layoutnamevar",
    "localspec10name",
    "localspec1name",
    "localspec2name",
    "localspec3name",
    "localspec4name",
    "localspec5name",
    "localspec6name",
    "localspec7name",
    "localspec8name",
    "localspec9name",
    "locationname",
    "nameofuser",
    "newentrydatewhencopying",
    "newtransactionnumberwhencopying",
    "newtransactiontypewhencopying",
    "nextheaderapproverdescriptionvar",
    "nextheaderapproveremployeenumbervar",
    "nextheaderapprovernamevar",
    "numberoflinesmissingapprovalvar",
    "numberofrejectedlinesvar",
    "offsetcode1",
    "offsetcode2",
    "offsetcode3",
    "offsetcode4",
    "offsetcode5",
    "offsetentrybalance1var",
    "offsetentrybalance2var",
    "offsetentrybalance3var",
    "offsetentrybalance4var",
    "offsetentrybalance5var",
    "offsetentrysum1var",
    "offsetentrysum2var",
    "offsetentrysum3var",
    "offsetentrysum4var",
    "offsetentrysum5var",
    "onlylineapprovalsbutonlyheaderexistsvar",
    "period",
    "periodend",
    "posted",
    "postrevjournal",
    "projectname",
    "purposename",
    "reuseentryinformationvar",
    "reversingentrydate",
    "reversingtransactionnumber",
    "reversingtransactiontype",
    "specification10name",
    "specification1name",
    "specification2name",
    "specification3name",
    "specification4name",
    "specification5name",
    "specification6name",
    "specification7name",
    "specification8name",
    "specification9name",
    "tablerelationtitlevar",
    "templatename",
    "transactionnumberseries",
    "workflowstatusvar",
)

GENERAL_JOURNAL_TABLE_FIELDS = (
    "accountnumber",
    "accounttext",
    "companynumber",
    "creditbase",
    "debitbase",
    "employeenumber",
    "entityname",
    "entrydate",
    "entrytext",
    "localaccountnumber",
    "localspec10name",
    "localspec1name",
    "localspec2name",
    "localspec3name",
    "localspec4name",
    "localspec5name",
    "localspec6name",
    "localspec7name",
    "localspec8name",
    "localspec9name",
    "locationname",
    "offsetcode",
    "projectname",
    "purposename",
    "reconcilevendorinvoicenumber",
    "registrationcodename",
    "remark1",
    "remark2",
    "remark3",
    "remark4",
    "remark5",
    "specification10name",
    "specification1name",
    "specification2name",
    "specification3name",
    "specification4name",
    "specification5name",
    "specification6name",
    "specification7name",
    "specification8name",
    "specification9name",
    "typeofentry",
    "instancekey",
)


class MaconomyVendorPaymentServiceError(Exception):
    pass


class MaconomyDraftJournalError(MaconomyVendorPaymentServiceError):
    def __init__(
        self,
        message: str,
        *,
        journalnumber: str | None,
        attempted_lines: int,
        confirmed_lines: int,
    ) -> None:
        super().__init__(message)
        self.journalnumber = journalnumber
        self.attempted_lines = attempted_lines
        self.confirmed_lines = confirmed_lines


class MaconomyVendorPaymentService:

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.timeout = 60.0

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
            raise MaconomyVendorPaymentServiceError("Maconomy authentication failed")
        return token

    @staticmethod
    def _container_headers(reconnect_token: str) -> dict[str, str]:
        return {
            "Accept": CONTAINER_ACCEPT,
            "Content-Type": CONTAINER_CONTENT_TYPE,
            "Authorization": f"X-Reconnect {reconnect_token}",
        }

    @staticmethod
    def _get_concurrency_token(response: httpx.Response) -> str:
        concurrency_token = response.headers.get(
            "Maconomy-Concurrency-Control",
            "",
        ).strip()

        try:
            return str(uuid.UUID(concurrency_token))
        except (TypeError, ValueError) as exc:
            raise MaconomyVendorPaymentServiceError(
                "Invalid Maconomy concurrency token"
            ) from exc

    async def _create_journal_instance(
        self, client: httpx.AsyncClient, reconnect_token: str
    ) -> tuple[str, str]:
        shortname = quote(self.settings.maconomy_shortname, safe="")
        url = (
            f"{self.settings.maconomy_url}/maconomy-api/containers/"
            f"{shortname}/generaljournal/instances"
        )
        response = await client.post(
            url,
            headers=self._container_headers(reconnect_token),
            json={
                "panes": {
                    "card": {"fields": GENERAL_JOURNAL_CARD_FIELDS},
                    "table": {"fields": GENERAL_JOURNAL_TABLE_FIELDS},
                }
            },
        )
        response.raise_for_status()
        try:
            instance_id = uuid.UUID(response.json()["meta"]["containerInstanceId"])
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise MaconomyVendorPaymentServiceError(
                "Invalid Maconomy General Journal instance ID"
            ) from exc

        return f"{url}/{instance_id}", self._get_concurrency_token(response)

    async def _initialize_journal_card(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        instance_url: str,
        concurrency_token: str,
    ) -> str:
        headers = self._container_headers(reconnect_token)
        headers["Maconomy-Concurrency-Control"] = concurrency_token
        response = await client.post(
            f"{instance_url}/data/panes/card/init", headers=headers, json={}
        )
        response.raise_for_status()
        return self._get_concurrency_token(response)

    async def _create_journal_card(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        instance_url: str,
        concurrency_token: str,
        card_data: dict[str, Any],
    ) -> tuple[dict[str, Any], httpx.Response]:
        headers = self._container_headers(reconnect_token)
        headers["Maconomy-Concurrency-Control"] = concurrency_token
        response = await client.post(
            f"{instance_url}/data/panes/card",
            headers=headers,
            json={"data": card_data, "offset": 0, "limit": 100},
        )
        response.raise_for_status()
        try:
            payload = response.json()
            records = payload.get("panes", {}).get("card", {}).get("records", [])
            created_card = records[0]["data"] if records else payload["data"]
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise MaconomyVendorPaymentServiceError(
                "Invalid Maconomy General Journal card response"
            ) from exc

        if not isinstance(created_card, dict):
            raise MaconomyVendorPaymentServiceError(
                "Invalid Maconomy General Journal card response"
            )
        return created_card, response

    async def create_journal(
        self,
        card_data: dict[str, Any],
        *,
        line_payloads: Sequence[dict[str, str | int]] = (),
    ) -> dict[str, Any]:
        """Create a draft journal and append its lines using one instance."""
        populated_fields = {
            field: value
            for field, value in card_data.items()
            if value is not None
            and (not isinstance(value, str) or value.strip() not in ("", "nil"))
        }
        journal_number = None
        attempted_lines = 0
        confirmed_lines = 0
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                reconnect_token = await self._get_reconnect_token(client)
                instance_url, concurrency_token = await self._create_journal_instance(
                    client, reconnect_token
                )
                concurrency_token = await self._initialize_journal_card(
                    client, reconnect_token, instance_url, concurrency_token
                )
                journal_card, created = await self._create_journal_card(
                    client,
                    reconnect_token,
                    instance_url,
                    concurrency_token,
                    populated_fields,
                )
                journal_number = str(journal_card.get("journalnumber") or "").strip() or None
                if line_payloads:
                    concurrency_token = self._get_concurrency_token(created)
                    for line_data in line_payloads:
                        attempted_lines += 1
                        created_line = await self.create_journal_line(
                            client,
                            reconnect_token,
                            instance_url,
                            concurrency_token,
                            line_data,
                        )
                        confirmed_lines += 1
                        concurrency_token = self._get_concurrency_token(created_line)
                return journal_card
        except (httpx.HTTPError, MaconomyVendorPaymentServiceError) as exc:
            journal = f" {journal_number}" if journal_number else ""
            raise MaconomyDraftJournalError(
                f"Failed to create Maconomy draft journal{journal}: {exc}",
                journalnumber=journal_number,
                attempted_lines=attempted_lines,
                confirmed_lines=confirmed_lines,
            ) from exc

    async def create_journal_line(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        instance_url: str,
        concurrency_token: str,
        line_data: dict[str, str | int],
    ) -> httpx.Response:
        table_url = f"{instance_url}/data/panes/table"
        headers = self._container_headers(reconnect_token)
        headers["Maconomy-Concurrency-Control"] = concurrency_token
        initialized = await client.post(
            f"{table_url}/init",
            headers=headers,
            json={"row": "end"},
        )
        initialized.raise_for_status()

        headers["Maconomy-Concurrency-Control"] = self._get_concurrency_token(initialized)
        created = await client.post(
            table_url,
            headers=headers,
            json={"data": line_data, "offset": 0, "limit": 100, "row": "end"},
        )
        created.raise_for_status()
        return created


    async def get_existing_vendor_invoices(
        self,
        invoice_numbers: set[str],
    ) -> set[str]:
        """Find approved, posted invoices by number in a single filter request."""
        if not invoice_numbers:
            return set()

        escaped_numbers = (
            number.replace("'", "''") for number in sorted(invoice_numbers)
        )
        restriction = " or ".join(
            f"invoicenumber = '{number}'" for number in escaped_numbers
        )

        shortname = quote(self.settings.maconomy_shortname, safe="")
        url = (
            f"{self.settings.maconomy_url}/maconomy-api/containers/"
            f"{shortname}/showvendorinvoices/filter"
        )
        limit = 500

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                reconnect_token = await self._get_reconnect_token(client)
                response = await client.post(
                    url,
                    headers=self._container_headers(reconnect_token),
                    json={
                        "restriction": (
                            f"({restriction}) and Approved = true and posted = true"
                        ),
                        "fields": ["invoicenumber"],
                        "limit": limit,
                        "offset": 0,
                    },
                )
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise MaconomyVendorPaymentServiceError(
                "Failed to look up Maconomy vendor invoices"
            ) from exc

        try:
            pane = response.json()["panes"]["filter"]
            records = pane["records"]
            meta = pane.get("meta", {})
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise MaconomyVendorPaymentServiceError(
                "Invalid Maconomy vendor invoice response"
            ) from exc

        if not isinstance(records, list) or not isinstance(meta, dict):
            raise MaconomyVendorPaymentServiceError(
                "Invalid Maconomy vendor invoice response"
            )
        row_count = meta.get("rowCount", len(records))
        row_offset = meta.get("rowOffset", 0)
        row_total = meta.get("rowTotalCount")
        if (
            type(row_count) is not int
            or row_count != len(records)
            or type(row_offset) is not int
            or row_offset != 0
            or (
                row_total is not None
                and (type(row_total) is not int or row_total < row_count)
            )
        ):
            raise MaconomyVendorPaymentServiceError(
                "Invalid Maconomy vendor invoice row counts"
            )
        if row_count >= limit or (row_total is not None and row_total > row_count):
            raise MaconomyVendorPaymentServiceError(
                "Maconomy vendor invoice lookup returned an incomplete result"
            )

        matches: set[str] = set()
        try:
            for record in records:
                invoice_number = record["data"]["invoicenumber"].strip()
                if not invoice_number:
                    raise ValueError("Missing invoice number")
                if invoice_number in invoice_numbers:
                    matches.add(invoice_number)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise MaconomyVendorPaymentServiceError(
                "Invalid Maconomy vendor invoice record"
            ) from exc
        return matches

    async def get_vendor_payments_from_maconomy(
        self,
        payment_ids: list[str],
    ) -> list[dict[str, Any]]:
        """Return draft or posted journal lines matching the supplied payment IDs."""
        trimmed_ids = (payment_id.strip() for payment_id in payment_ids)
        unique_ids = list(
            dict.fromkeys(payment_id for payment_id in trimmed_ids if payment_id)
        )
        if not unique_ids:
            return []

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            try:
                reconnect_token = await self._get_reconnect_token(client)
            except httpx.HTTPError as exc:
                raise MaconomyVendorPaymentServiceError(
                    "Failed to authenticate with Maconomy"
                ) from exc
            return await self._filter_payment_lines(
                client, reconnect_token, unique_ids
            )

    async def _filter_payment_lines(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        payment_ids: list[str],
    ) -> list[dict[str, Any]]:
        shortname = quote(self.settings.maconomy_shortname, safe="")
        url = (
            f"{self.settings.maconomy_url}/maconomy-api/containers/"
            f"{shortname}/showgeneraljournallines/filter"
        )
        headers = self._container_headers(reconnect_token)
        fields = [
            "accountnumber",
            "accounttext",
            "activitynumber",
            "amountcurrency",
            "companynumber",
            "creditbase",
            "currency",
            "debitbase",
            "employeenumber",
            "entrydate",
            "entrytext",
            "instancekey",
            "invoicenumber",
            "remark5",
            "jobnumber",
            "journalnumber",
            "linenumber",
            "localaccountnumber",
            "taskname",
            "transactionnumber",
            "transactiontype",
            "typeofentry",
            "vendorinvoicenumber",
        ]
        batch_size = 50
        limit = 500
        matching_records: list[dict[str, Any]] = []

        for start in range(0, len(payment_ids), batch_size):
            batch = payment_ids[start : start + batch_size]
            escaped_ids = (payment_id.replace("'", "''") for payment_id in batch)
            clauses = " or ".join(
                f"remark5 = '{payment_id}'" for payment_id in escaped_ids
            )
            restriction = f"({clauses})"
            offset = 0

            while True:
                try:
                    response = await client.post(
                        url,
                        headers=headers,
                        json={
                            "restriction": restriction,
                            "fields": fields,
                            "limit": limit,
                            "offset": offset,
                        },
                    )
                    response.raise_for_status()
                except httpx.HTTPError as exc:
                    raise MaconomyVendorPaymentServiceError(
                        f"Failed to retrieve Maconomy vendor payments: {exc}"
                    ) from exc

                try:
                    pane = response.json()["panes"]["filter"]
                    records = pane["records"]
                    row_count = pane["meta"]["rowCount"]
                    row_offset = pane["meta"]["rowOffset"]
                except (KeyError, TypeError, ValueError) as exc:
                    raise MaconomyVendorPaymentServiceError(
                        "Invalid Maconomy vendor payment response"
                    ) from exc

                if (
                    not isinstance(records, list)
                    or type(row_count) is not int
                    or row_count != len(records)
                    or row_count > limit
                    or type(row_offset) is not int
                    or row_offset != offset
                    or any(
                        not isinstance(record, dict)
                        or not isinstance(record.get("data"), dict)
                        for record in records
                    )
                ):
                    raise MaconomyVendorPaymentServiceError(
                        "Invalid Maconomy vendor payment response"
                    )

                matching_records.extend(records)
                if row_count < limit:
                    break
                offset += row_count

        return matching_records


    async def post_general_journal(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        concurrency_token: str,
        instance_id: str,
    ) -> None:
        shortname = quote(self.settings.maconomy_shortname, safe="")
        url = (
            f"{self.settings.maconomy_url}/maconomy-api/containers/"
            f"{shortname}/generaljournal/instances/{instance_id}"
            "/data/panes/card/0/action;name=post"
        )
        headers = self._container_headers(reconnect_token)
        headers["Maconomy-Concurrency-Control"] = concurrency_token
        try:
            response = await client.post(
                url,
                headers=headers,
                json={
                    "limit": 100,
                    "offset": 0,
                },
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise MaconomyVendorPaymentServiceError(
                f"Failed to post Maconomy general journal: {exc}"
            ) from exc



