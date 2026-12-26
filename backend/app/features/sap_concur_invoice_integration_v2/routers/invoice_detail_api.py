from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status

from app.features.sap_concur_invoice_integration_v2.schemas.invoice_records import (
    InvoiceDetailQuery,
    InvoiceExecutionRecord,
)


router = APIRouter()


@router.get("/records/{execution_id}", response_model=InvoiceExecutionRecord)
async def get_invoice_records(
    execution_id: UUID,
    query: Annotated[InvoiceDetailQuery, Query()],
) -> InvoiceExecutionRecord:
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Invoice detail service is not implemented",
    )
