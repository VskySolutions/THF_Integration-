from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status

from app.features.auth.dependencies import require_api_key
from app.features.sap_concur_vendor_payment_integration.services.sap_concur_service import (
    SAPConcurVendorPaymentService,
    SAPConcurVendorPaymentServiceError,
)


router = APIRouter(
    prefix="/sap-concur-vendor-payments",
    tags=["sap-concur-vendor-payment-integration"],
    dependencies=[Depends(require_api_key)],
)


@router.post(
    "/sync-sap-concur-vendor-payments",
    response_model=dict[str, list[dict[str, Any]]],
)
async def sync_sap_concur_vendor_payments() -> dict[str, list[dict[str, Any]]]:
    sap_concur_service = SAPConcurVendorPaymentService()
    try:
        payments = await sap_concur_service.get_vendor_payments()
    except SAPConcurVendorPaymentServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to retrieve SAP Concur vendor payments: {exc}",
        ) from exc

    return {"payments": payments}
