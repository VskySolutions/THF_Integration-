import base64
import uuid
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
            f"{instance_url}/data/panes/card/init", headers=headers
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
    ) -> dict[str, Any]:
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
        return created_card

    async def create_journal(self, card_data: dict[str, Any]) -> dict[str, Any]:
        populated_fields = {
            field: value
            for field, value in card_data.items()
            if value is not None
            and (not isinstance(value, str) or value.strip() not in ("", "nil"))
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            reconnect_token = await self._get_reconnect_token(client)
            instance_url, concurrency_token = await self._create_journal_instance(
                client, reconnect_token
            )
            concurrency_token = await self._initialize_journal_card(
                client, reconnect_token, instance_url, concurrency_token
            )
            return await self._create_journal_card(
                client,
                reconnect_token,
                instance_url,
                concurrency_token,
                populated_fields,
            )

    async def create_journal_line(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        instance_url: str,
        concurrency_token: str,
        line_data: dict[str, str | int],
    ) -> str:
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
        return self._get_concurrency_token(created)


    async def get_vendor_invoice(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        instance_url: str,
        concurrency_token: str,
        invoice_number: str,
    ) -> dict[str, Any] | None:
        """Return the first approved, posted invoice matching the invoice number."""
        invoice_number = invoice_number.strip()
        if not invoice_number:
            raise MaconomyVendorPaymentServiceError("Invoice number is required")

        escaped_invoice_number = invoice_number.replace("'", "''")
        shortname = quote(self.settings.maconomy_shortname, safe="")
        url = (
            f"{self.settings.maconomy_url}/maconomy-api/containers/"
            f"{shortname}/showvendorinvoices/filter"
        )
        payload = {
            "restriction": (
                f"invoicenumber = '{escaped_invoice_number}' "
                "and Approved = true and posted = true"
            ),
            "fields": [
                "entrydate",
                "entrytext",
                "invoicenumber",
                "journalnumber",
                "linenumber",
                "name1",
                "remark5",
                "transactionnumber",
                "vendornumber",
            ],
        }

        try:
            response = await client.post(
                url,
                headers=self._container_headers(reconnect_token),
                json=payload,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise MaconomyVendorPaymentServiceError(
                f"Failed to retrieve vendor invoice: {exc}"
            ) from exc

        try:
            records = response.json()["panes"]["filter"]["records"]
            if not isinstance(records, list):
                raise TypeError("Expected a list of vendor invoice records")
            if not records:
                return None

            invoice = records[0]["data"]
            if not isinstance(invoice, dict):
                raise TypeError("Expected a vendor invoice data object")
        except (KeyError, TypeError, ValueError) as exc:
            raise MaconomyVendorPaymentServiceError(
                "Invalid Maconomy vendor invoice response"
            ) from exc

        return invoice


    async def get_vendor_payments_from_maconomy(
        self,
        client: httpx.AsyncClient,
        reconnect_token: str,
        payment_ids: list[str],
    ) -> list[dict[str, Any]]:
        """Return posted journal line records matching the supplied payment IDs."""
        trimmed_ids = (payment_id.strip() for payment_id in payment_ids)
        unique_ids = list(
            dict.fromkeys(payment_id for payment_id in trimmed_ids if payment_id)
        )
        if not unique_ids:
            return []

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

        for start in range(0, len(unique_ids), batch_size):
            batch = unique_ids[start : start + batch_size]
            escaped_ids = (payment_id.replace("'", "''") for payment_id in batch)
            clauses = " or ".join(
                f"remark5 = '{payment_id}'" for payment_id in escaped_ids
            )
            restriction = f"({clauses}) and posted = true"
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



