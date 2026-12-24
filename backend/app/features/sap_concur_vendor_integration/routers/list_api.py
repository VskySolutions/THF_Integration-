from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.features.sap_concur_vendor_integration.schemas.sap_concur_vendors import (
    VendorExecutionPage,
    VendorListQuery,
)
from app.features.sap_concur_vendor_integration.services.list_api_services import (
    list_vendor_executions,
)


router = APIRouter()


@router.get("/records", response_model=VendorExecutionPage)
async def list_vendor_records(
    session: Annotated[AsyncSession, Depends(get_db)],
    query: Annotated[VendorListQuery, Query()],
) -> VendorExecutionPage:
    return await list_vendor_executions(session, query)
