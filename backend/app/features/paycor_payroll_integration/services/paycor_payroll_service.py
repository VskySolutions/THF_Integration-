"""Service for interacting with Paycor Payroll API."""

import logging
from typing import Any
import httpx

from app.core.config import Settings, get_settings

LOGGER = logging.getLogger(__name__)


class PaycorPayrollServiceError(Exception):
    """Raised when Paycor Payroll API calls fail."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class PaycorPayrollService:
    """Handles Paycor OAuth authentication and Payroll endpoints."""

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._external_client = client
        self.timeout = 60.0

    @property
    def base_url(self) -> str:
        """Get Paycor base URL (prefers LIVE)."""
        if self.settings.paycor_base_url_live:
            return str(self.settings.paycor_base_url_live).rstrip("/")
        return str(self.settings.paycor_base_url).rstrip("/")

    @property
    def client_id(self) -> str:
        """Get Paycor client ID (prefers LIVE)."""
        if self.settings.paycor_client_id_live:
            return self.settings.paycor_client_id_live.get_secret_value().strip()
        return self.settings.paycor_client_id.get_secret_value().strip()

    @property
    def client_secret(self) -> str:
        """Get Paycor client secret (prefers LIVE, strips any 'Secret :' prefix)."""
        if self.settings.paycor_client_secret_live:
            raw = self.settings.paycor_client_secret_live.get_secret_value()
        else:
            raw = self.settings.paycor_client_secret.get_secret_value()
        # Clean up any potential 'Secret :' copy-paste prefix
        if "Secret :" in raw:
            raw = raw.split("Secret :")[-1]
        elif "Secret:" in raw:
            raw = raw.split("Secret:")[-1]
        return raw.strip()

    @property
    def refresh_token(self) -> str:
        """Get Paycor refresh token (prefers LIVE)."""
        if self.settings.paycor_refresh_token_live:
            return self.settings.paycor_refresh_token_live.get_secret_value().strip()
        return self.settings.paycor_refresh_token.get_secret_value().strip()

    @property
    def subscription_key(self) -> str:
        """Get Paycor subscription key (prefers LIVE)."""
        if self.settings.paycor_subscription_key_live:
            return self.settings.paycor_subscription_key_live.get_secret_value().strip()
        return self.settings.paycor_subscription_key.get_secret_value().strip()

    async def _get_client(self) -> httpx.AsyncClient:
        if self._external_client is not None:
            return self._external_client
        return httpx.AsyncClient(timeout=self.timeout)

    async def get_access_token(self, client: httpx.AsyncClient) -> str:
        """Obtain OAuth access token from Paycor STS using refresh token."""
        token_url = f"{self.base_url}/sts/v1/common/token"
        params = {
            "subscription-key": self.subscription_key,
        }
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        data = {
            "grant_type": "refresh_token",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "refresh_token": self.refresh_token,
        }

        try:
            response = await client.post(
                token_url,
                params=params,
                headers=headers,
                data=data,
            )
        except httpx.HTTPError as exc:
            LOGGER.error("Failed to connect to Paycor STS for access token: %s", exc)
            raise PaycorPayrollServiceError(
                f"Failed to connect to Paycor STS: {exc}",
                status_code=502,
            ) from exc

        if response.is_error:
            LOGGER.error(
                "Paycor STS token request failed: %s - %s",
                response.status_code,
                response.text,
            )
            raise PaycorPayrollServiceError(
                f"Paycor token request failed with status {response.status_code}: {response.text}",
                status_code=response.status_code,
            )

        token_data = response.json()
        access_token = token_data.get("access_token")
        if not access_token:
            raise PaycorPayrollServiceError(
                "Paycor STS response missing access_token",
                status_code=502,
            )
        return access_token

    async def get_payroll_processing(
        self,
        legal_entity_id: int | str,
        from_check_date: str | None = None,
        to_check_date: str | None = None,
        include_other_payruns: str = "All",
        continuation_token: str | None = None,
    ) -> dict[str, Any]:
        """Fetch payroll processing data for a legal entity within a check date range."""
        from app.features.paycor_payroll_integration.mappers.payroll_journal_mapper import format_iso_datetime

        client = await self._get_client()
        should_close = self._external_client is None

        # Ensure dynamic live default ISO format (1st or 16th of current month): YYYY-MM-DDTHH:MM:SS
        formatted_from_date = format_iso_datetime(from_check_date)

        try:
            access_token = await self.get_access_token(client)
            url = (
                f"{self.base_url}/v1/legalentities/"
                f"{legal_entity_id}/payrollProcessing"
            )

            all_records: list[dict[str, Any]] = []
            curr_token = continuation_token
            max_pages = 20

            for _ in range(max_pages):
                params: dict[str, Any] = {
                    "fromCheckDate": formatted_from_date,
                    "includeOtherPayruns": include_other_payruns or "All",
                }
                if to_check_date:
                    params["toCheckDate"] = format_iso_datetime(to_check_date)
                if curr_token:
                    params["continuationToken"] = curr_token

                headers = {
                    "Accept": "application/json",
                    "Authorization": f"Bearer {access_token}",
                    "Ocp-Apim-Subscription-Key": self.subscription_key,
                }

                response = await client.get(
                    url,
                    headers=headers,
                    params=params,
                )
                if response.status_code == 401:
                    access_token = await self.get_access_token(client)
                    headers["Authorization"] = f"Bearer {access_token}"
                    response = await client.get(
                        url,
                        headers=headers,
                        params=params,
                    )

                if response.is_error:
                    LOGGER.error(
                        "Paycor payrollProcessing request failed: %s - %s",
                        response.status_code,
                        response.text,
                    )
                    raise PaycorPayrollServiceError(
                        message=response.text,
                        status_code=response.status_code,
                    )

                page_data = response.json()
                page_records = (
                    page_data.get("records", [])
                    if isinstance(page_data, dict) and "records" in page_data
                    else page_data
                    if isinstance(page_data, list)
                    else []
                )
                all_records.extend(page_records)

                if isinstance(page_data, dict):
                    curr_token = page_data.get("continuationToken")
                    has_more = page_data.get("hasMoreResults", False)
                    if not curr_token or not has_more:
                        break
                else:
                    break
            else:
                if curr_token and has_more:
                    raise PaycorPayrollServiceError(
                        message=f"Paycor payrollProcessing exceeded {max_pages} pages.",
                        status_code=502,
                    )

            return {
                "records": all_records,
                "totalRecords": len(all_records),
                "hasMoreResults": False,
                "continuationToken": None,
            }

        except httpx.HTTPError as exc:
            LOGGER.error("Paycor payrollProcessing HTTP communication failure: %s", exc)
            raise PaycorPayrollServiceError(
                f"Paycor API request failed: {exc}",
                status_code=502,
            ) from exc
        finally:
            if should_close:
                await client.aclose()

    async def get_general_ledger_with_employee(
        self,
        legal_entity_id: int | str,
        planner_id: str,
        continuation_token: str | None = None,
        client: httpx.AsyncClient | None = None,
        access_token: str | None = None,
    ) -> dict[str, Any]:
        """Fetch general ledger with employee data for a specific plannerId."""
        passed_client = client is not None
        http_client = client if client is not None else await self._get_client()
        should_close = not passed_client and self._external_client is None

        try:
            if not access_token:
                access_token = await self.get_access_token(http_client)

            url = (
                f"{self.base_url}/v1/legalentities/"
                f"{legal_entity_id}/generalledgerwithemployee"
            )

            all_records: list[dict[str, Any]] = []
            curr_token = continuation_token
            max_pages = 50

            for _ in range(max_pages):
                params: dict[str, Any] = {
                    "plannerId": planner_id,
                }
                if curr_token:
                    params["continuationToken"] = curr_token

                headers = {
                    "Accept": "application/json",
                    "Authorization": f"Bearer {access_token}",
                    "Ocp-Apim-Subscription-Key": self.subscription_key,
                }

                response = await http_client.get(
                    url,
                    headers=headers,
                    params=params,
                )
                if response.status_code == 401:
                    access_token = await self.get_access_token(http_client)
                    headers["Authorization"] = f"Bearer {access_token}"
                    response = await http_client.get(
                        url,
                        headers=headers,
                        params=params,
                    )

                if response.is_error:
                    LOGGER.error(
                        "Paycor generalLedgerWithEmployee request failed for plannerId %s: %s - %s",
                        planner_id,
                        response.status_code,
                        response.text,
                    )
                    raise PaycorPayrollServiceError(
                        message=response.text,
                        status_code=response.status_code,
                    )

                page_data = response.json()
                page_records = (
                    page_data.get("records", [])
                    if isinstance(page_data, dict) and "records" in page_data
                    else page_data
                    if isinstance(page_data, list)
                    else []
                )
                all_records.extend(page_records)

                # Check for next page
                if isinstance(page_data, dict):
                    curr_token = page_data.get("continuationToken")
                    has_more = page_data.get("hasMoreResults", False)
                    if not curr_token or not has_more:
                        break
                else:
                    break
            else:
                if curr_token and has_more:
                    raise PaycorPayrollServiceError(
                        message=f"Paycor generalLedgerWithEmployee exceeded {max_pages} pages for plannerId {planner_id}.",
                        status_code=502,
                    )

            return {
                "plannerId": planner_id,
                "records": all_records,
                "totalRecords": len(all_records),
                "hasMoreResults": False,
                "continuationToken": None,
            }

        except httpx.HTTPError as exc:
            LOGGER.error(
                "Paycor generalLedgerWithEmployee HTTP communication failure for plannerId %s: %s",
                planner_id,
                exc,
            )
            raise PaycorPayrollServiceError(
                f"Paycor API request failed: {exc}",
                status_code=502,
            ) from exc
        finally:
            if should_close:
                await http_client.aclose()

