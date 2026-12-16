import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException, Request

from app.features.sap_concur_vendor_integration.models.integration_log import (
    VendorIntegrationStatus,
)
from app.features.sap_concur_vendor_integration.routers import sap_concur_vendors
from app.features.sap_concur_vendor_integration.services.sap_concur_services import (
    SAPConcurVendorService,
    SAPConcurVendorServiceError,
)


ORIGIN = "https://concur.example"
VENDOR_URL = f"{ORIGIN}/api/v3.1/invoice/vendors"
FIRST_PAGE_URL = f"{VENDOR_URL}?approved=true&limit=999"


@pytest.fixture
def mock_concur(monkeypatch):
    real_async_client = httpx.AsyncClient

    def install(responses):
        pending = iter(responses)
        requests = []
        clients = []

        def handle(request):
            assert request.method == "GET"
            assert request.headers["Authorization"] == "Bearer test-token"
            requests.append(str(request.url))
            return next(pending)

        def create_client(**kwargs):
            client = real_async_client(transport=httpx.MockTransport(handle), **kwargs)
            clients.append(client)
            return client

        service = SAPConcurVendorService(
            SimpleNamespace(sap_concur_api_base_url=f"{ORIGIN}/")
        )
        monkeypatch.setattr(service, "_cached_access_token", "test-token")
        monkeypatch.setattr(service, "_cached_token_expires_at", float("inf"))
        monkeypatch.setattr(httpx, "AsyncClient", create_client)
        return service, requests, clients

    return install


@pytest.mark.parametrize("terminal", [{}, {"NextPage": None}, {"NextPage": "  "}])
def test_stops_when_there_is_no_next_page(mock_concur, terminal):
    service, requests, _ = mock_concur(
        [httpx.Response(200, json={"Vendor": [{"VendorCode": "V-1"}], **terminal})]
    )

    result = asyncio.run(service.get_approved_vendors())

    assert [vendor["VendorCode"] for vendor in result["vendors"]] == ["V-1"]
    assert requests == [FIRST_PAGE_URL]


def test_follows_absolute_and_relative_links_and_preserves_query(mock_concur):
    second_page = f"{ORIGIN}/api/v3.1/invoice/vendors?cursor=a%2fb&key=a+b&key=c"
    third_page = "?cursor=last%2Bpage"
    service, requests, clients = mock_concur(
        [
            httpx.Response(
                200,
                json={
                    "Vendor": [{"VendorCode": str(i)} for i in range(999)],
                    "NextPage": second_page,
                },
            ),
            httpx.Response(200, json={"Vendor": [], "NextPage": third_page}),
            httpx.Response(
                200,
                json={
                    "Vendor": [
                        {"VendorCode": "999", "UnexpectedField": "ignored"},
                        {"VendorCode": "1000"},
                    ]
                },
            ),
        ]
    )

    result = asyncio.run(service.get_approved_vendors())

    assert requests == [FIRST_PAGE_URL, second_page, f"{VENDOR_URL}{third_page}"]
    assert len(clients) == 1
    assert [vendor["VendorCode"] for vendor in result["vendors"]] == [
        str(i) for i in range(1001)
    ]
    assert "UnexpectedField" not in result["vendors"][-2]


@pytest.mark.parametrize(
    ("next_page", "error"),
    [
        ("https://other.example/vendors", "outside the configured origin"),
        ("http://concur.example/vendors", "outside the configured origin"),
        ("//concur.example:8443/vendors", "outside the configured origin"),
        ("https://concur.example:bad/vendors", "Invalid SAP Concur vendor NextPage"),
        ("https:/vendors", "Invalid SAP Concur vendor NextPage"),
        ("?page=next page", "Invalid SAP Concur vendor NextPage"),
        ({"url": VENDOR_URL}, "Invalid SAP Concur vendor NextPage"),
        (FIRST_PAGE_URL, "repeated a page URL"),
    ],
)
def test_rejects_invalid_or_repeated_links_before_request(
    mock_concur, next_page, error
):
    service, requests, _ = mock_concur(
        [httpx.Response(200, json={"NextPage": next_page})]
    )

    with pytest.raises(SAPConcurVendorServiceError, match=error):
        asyncio.run(service.get_approved_vendors())

    assert requests == [FIRST_PAGE_URL]


@pytest.mark.parametrize(
    ("last_page", "error"),
    [
        (httpx.Response(503), "vendors request failed"),
        (httpx.Response(200, text="not JSON"), "Invalid SAP Concur vendors response"),
        (httpx.Response(200, json=[]), "Invalid SAP Concur vendors response"),
        (
            httpx.Response(200, json={"Vendor": "wrong type"}),
            "Invalid SAP Concur vendors response",
        ),
    ],
)
def test_later_page_errors_fail_the_fetch(mock_concur, last_page, error):
    service, requests, _ = mock_concur(
        [
            httpx.Response(
                200, json={"Vendor": [{"VendorCode": "V-1"}], "NextPage": "?page=2"}
            ),
            last_page,
        ]
    )

    with pytest.raises(SAPConcurVendorServiceError, match=error):
        asyncio.run(service.get_approved_vendors())

    assert requests == [FIRST_PAGE_URL, f"{VENDOR_URL}?page=2"]


@pytest.mark.parametrize("has_extra_page", [False, True])
def test_enforces_page_ceiling_only_if_another_page_is_needed(
    mock_concur, monkeypatch, has_extra_page
):
    service, requests, _ = mock_concur(
        [
            httpx.Response(200, json={"NextPage": "?page=2"}),
            httpx.Response(
                200,
                json={
                    "Vendor": [{"VendorCode": "V-2"}],
                    "NextPage": "?page=3" if has_extra_page else None,
                },
            ),
        ]
    )
    monkeypatch.setattr(service, "_MAX_VENDOR_PAGES", 2)

    if has_extra_page:
        with pytest.raises(SAPConcurVendorServiceError, match="exceeded 2 pages"):
            asyncio.run(service.get_approved_vendors())
    else:
        result = asyncio.run(service.get_approved_vendors())
        assert result["vendors"][0]["VendorCode"] == "V-2"

    assert requests == [FIRST_PAGE_URL, f"{VENDOR_URL}?page=2"]


def test_sync_does_not_process_partial_batch(mock_concur, monkeypatch):
    service, requests, _ = mock_concur(
        [
            httpx.Response(
                200, json={"Vendor": [{"VendorCode": "V-1"}], "NextPage": "?page=2"}
            ),
            httpx.Response(503),
        ]
    )
    maconomy = Mock()
    create_log = AsyncMock()
    monkeypatch.setattr(sap_concur_vendors, "SAPConcurVendorService", lambda: service)
    monkeypatch.setattr(sap_concur_vendors, "MaconomyService", maconomy)
    monkeypatch.setattr(sap_concur_vendors, "_safe_create_log", create_log)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            sap_concur_vendors.sync_vendors_sap_maconomy(
                Request({"type": "http"}), None
            )
        )

    assert exc.value.status_code == 502
    assert len(requests) == 2
    maconomy.assert_not_called()
    create_log.assert_awaited_once()
    assert (
        create_log.await_args.kwargs["status_value"] == VendorIntegrationStatus.FAILED
    )
