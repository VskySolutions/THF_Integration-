import asyncio
import time
from datetime import datetime, timedelta
from typing import Any, ClassVar

import httpx

from app.core.config import Settings, get_settings


class SAPConcurVendorPaymentServiceError(Exception):
    pass


class SAPConcurVendorPaymentService:

    _cached_access_token: ClassVar[str | None] = None
    _cached_token_expires_at: ClassVar[float | None] = None
    _token_lock: ClassVar[asyncio.Lock] = asyncio.Lock()

    # Refresh slightly before actual expiry so a token never expires mid-request.
    _TOKEN_EXPIRY_MARGIN_SECONDS: ClassVar[float] = 60.0
    # Fallback TTL when the token response omits expires_in (Concur ~60 min).
    _DEFAULT_TOKEN_TTL_SECONDS: ClassVar[float] = 3600.0

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.base_url = str(self.settings.sap_concur_api_base_url).rstrip("/")
        self.timeout = 60.0

    # Get Token from Concur API
    async def _get_token_from_refresh_token(
        self, client: httpx.AsyncClient
    ) -> tuple[str, float]:
        """Fetch a fresh access token from Concur.

        Returns:
            (access_token, expires_in_seconds) — expires_in falls back to
            _DEFAULT_TOKEN_TTL_SECONDS when the response omits it.
        """

        response = await client.post(
            f"{self.base_url}/oauth2/v0/token",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "client_id": self.settings.sap_concur_client_id.get_secret_value(),
                "client_secret": (
                    self.settings.sap_concur_client_secret.get_secret_value()
                ),
                "grant_type": "refresh_token",
                "refresh_token": self.settings.sap_concur_refresh_token.get_secret_value(),
            },
        )

        response.raise_for_status()

        try:
            payload = response.json()
            token = payload["access_token"]
        except (KeyError, TypeError, ValueError) as exc:
            raise SAPConcurVendorPaymentServiceError(
                "Invalid SAP Concur authentication response"
            ) from exc

        if not isinstance(token, str) or not token:
            raise SAPConcurVendorPaymentServiceError(
                "Invalid SAP Concur authentication response"
            )

        try:
            expires_in = float(payload.get("expires_in", self._DEFAULT_TOKEN_TTL_SECONDS))
        except (TypeError, ValueError):
            expires_in = self._DEFAULT_TOKEN_TTL_SECONDS
        if expires_in <= 0:
            expires_in = self._DEFAULT_TOKEN_TTL_SECONDS

        return token, expires_in

    async def _get_valid_access_token(self, client: httpx.AsyncClient) -> str:
        """Return a cached SAP Concur access token while still valid.

        Token is generated only when required:
        - no token cached, or
        - cached token within the 60s safety margin of expiry, or
        - cache invalidated after a 401/403 response.

        Async-safe: lock-free fast path (no await between check and return),
        slow path serialized via class-level asyncio.Lock with double-check.
        """

        now = time.time()
        token = self._cached_access_token
        expires_at = self._cached_token_expires_at
        if (
            token
            and expires_at is not None
            and now < expires_at - self._TOKEN_EXPIRY_MARGIN_SECONDS
        ):
            return token

        async with self._token_lock:
            # Double-check: another coroutine may have refreshed while waiting.
            now = time.time()
            token = self._cached_access_token
            expires_at = self._cached_token_expires_at
            if (
                token
                and expires_at is not None
                and now < expires_at - self._TOKEN_EXPIRY_MARGIN_SECONDS
            ):
                return token

            # On fetch failure nothing is cached; existing error propagates.
            token, expires_in = await self._get_token_from_refresh_token(client)
            self._cached_access_token = token
            self._cached_token_expires_at = time.time() + expires_in
            return token

    def _invalidate_access_token(self, failed_token: str | None = None) -> None:
        """Clear the cached token, optionally only if it still matches the
        token that just failed (avoids wiping a token another coroutine
        already refreshed)."""
        if failed_token is None or self._cached_access_token == failed_token:
            self._cached_access_token = None
            self._cached_token_expires_at = None

    async def _request_with_auth(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        """Send an authenticated request using the reusable access token.

        On 401/403: invalidate the cached token, obtain a fresh one, and
        retry exactly once. The caller checks the final response.
        """
        request_headers = dict(headers or {})
        token = await self._get_valid_access_token(client)
        request_headers["Authorization"] = f"Bearer {token}"
        response = await client.request(
            method, url, headers=request_headers, **kwargs
        )

        if response.status_code in (
            httpx.codes.UNAUTHORIZED,
            httpx.codes.FORBIDDEN,
        ):
            self._invalidate_access_token(failed_token=token)
            token = await self._get_valid_access_token(client)
            request_headers["Authorization"] = f"Bearer {token}"
            response = await client.request(
                method, url, headers=request_headers, **kwargs
            )

        return response

    async def get_vendor_payments(self) -> list[dict[str, Any]]:
        today = datetime.now().date()
        url = f"{self.base_url}/invoice/payment-confirmation/v4/payments"
        params = {
            "paymentStatus": "PAID",
            "invoiceFromDate": (today - timedelta(days=1)).isoformat(),
            "invoiceToDate": (today + timedelta(days=1)).isoformat(),
            "limit": 500,
        }
        page = 1
        paid_payments: list[dict[str, Any]] = []
        records_seen = 0

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                while True:
                    response = await self._request_with_auth(
                        client,
                        "GET",
                        url,
                        headers={"Accept": "application/json"},
                        params={**params, "page": page},
                    )
                    response.raise_for_status()
                    try:
                        payload = response.json()
                    except ValueError as exc:
                        raise SAPConcurVendorPaymentServiceError(
                            "Invalid SAP Concur payment response"
                        ) from exc

                    if not isinstance(payload, dict):
                        raise SAPConcurVendorPaymentServiceError(
                            "Invalid SAP Concur payment response"
                        )

                    page_payments = payload.get("payments")
                    total_records = payload.get("totalRecordCount")
                    if (
                        not isinstance(page_payments, list)
                        or any(
                            not isinstance(payment, dict) for payment in page_payments
                        )
                        or type(total_records) is not int
                        or total_records < 0
                        or payload.get("pageNumber") != page
                    ):
                        raise SAPConcurVendorPaymentServiceError(
                            "Invalid SAP Concur payment response"
                        )

                    paid_payments.extend(
                        payment
                        for payment in page_payments
                        if payment.get("paymentStatus") == "PAID"
                    )
                    records_seen += len(page_payments)
                    if records_seen >= total_records:
                        break
                    if not page_payments:
                        raise SAPConcurVendorPaymentServiceError(
                            "SAP Concur returned an incomplete set of payment pages"
                        )
                    page += 1
        except httpx.HTTPStatusError as exc:
            raise SAPConcurVendorPaymentServiceError(
                f"SAP Concur returned HTTP {exc.response.status_code}"
            ) from exc
        except httpx.RequestError as exc:
            raise SAPConcurVendorPaymentServiceError(
                "SAP Concur request failed"
            ) from exc

        return paid_payments
