"""Routers package for Paycor Payroll Integration."""

from app.features.paycor_payroll_integration.routers.list_api import router as list_api_router
from app.features.paycor_payroll_integration.routers.payroll_detail import router as payroll_detail_router
from app.features.paycor_payroll_integration.routers.payroll_processing import router as payroll_processing_router

__all__ = [
    "list_api_router",
    "payroll_detail_router",
    "payroll_processing_router",
]
