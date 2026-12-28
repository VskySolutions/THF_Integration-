import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.features.sap_concur_vendor_integration.models.integration_log import (
    SAPConcurVendorIntegrationLog,
    VendorIntegrationAction,
    VendorIntegrationStatus,
)

BATCH_EMPTY_MESSAGE = "No vendors fetched from concur"
BATCH_NO_NEW_VENDORS_MESSAGE = "No new vendor found in SAP Concur to sync"
BATCH_FETCH_FAILURE_PREFIX = "Failed to fetch vendors from SAP Concur:"


async def create_log(
    session: AsyncSession,
    *,
    request_id: uuid.UUID,
    mapping_id: uuid.UUID | None,
    sap_concur_vendor_code: str | None,
    maconomy_vendor_code: str | None,
    status: VendorIntegrationStatus,
    action: VendorIntegrationAction,
    message: str,
) -> SAPConcurVendorIntegrationLog:
    settings = get_settings()
    integration_log = SAPConcurVendorIntegrationLog(
        request_id=request_id,
        sap_concur_vendor_mapping_id=mapping_id,
        sap_concur_vendor_code=sap_concur_vendor_code,
        maconomy_vendor_code=maconomy_vendor_code,
        instance=settings.maconomy_shortname,
        base_url=settings.maconomy_url,
        username=settings.maconomy_username,
        status=status,
        message=message[:1000],
        action=action,
    )
    session.add(integration_log)
    await session.commit()
    await session.refresh(integration_log)
    return integration_log
