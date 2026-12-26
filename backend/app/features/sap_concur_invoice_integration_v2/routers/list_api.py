from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status

from app.features.sap_concur_invoice_integration_v2.schemas.invoice_records import (
    InvoiceExecutionPage,
    InvoiceListQuery,
)


router = APIRouter()


@router.get("/records", response_model=InvoiceExecutionPage)
async def list_invoice_records(
    query: Annotated[InvoiceListQuery, Query()],
) -> InvoiceExecutionPage:
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Invoice list service is not implemented",
    )
