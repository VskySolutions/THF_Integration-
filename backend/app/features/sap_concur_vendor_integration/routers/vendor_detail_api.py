from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.features.sap_concur_vendor_integration.schemas.sap_concur_vendors import (
    VendorDetailQuery,
    VendorExecutionRecord,
)
from app.features.sap_concur_vendor_integration.services.vendor_detail_api import (
    get_vendor_execution,
)


router = APIRouter()


@router.get("/records/{execution_id}", response_model=VendorExecutionRecord)
async def get_vendor_records(
    execution_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db)],
    query: Annotated[VendorDetailQuery, Query()],
) -> VendorExecutionRecord:
    execution = await get_vendor_execution(session, execution_id, query)
    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Vendor execution not found",
        )
    return execution
