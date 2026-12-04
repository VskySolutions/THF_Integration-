from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, Text, func
from sqlalchemy.dialects.postgresql import ENUM
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.features.sap_concur_vendor_payment_integration.constants import (
    VendorPaymentPostingStatus,
)

if TYPE_CHECKING:
    from .integration_log import SAPConcurVendorPaymentIntegrationLog


class SAPConcurVendorPaymentMapping(Base):
    """Link one Concur payment to its Maconomy journal and invoice."""

    __tablename__ = "sap_concur_vendor_payment_mapping"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    sap_concur_payment_id: Mapped[str] = mapped_column(Text, unique=True)
    journalnumber: Mapped[str] = mapped_column(Text)
    invoice_number: Mapped[str] = mapped_column(Text)
    is_posted: Mapped[VendorPaymentPostingStatus] = mapped_column(
        ENUM(
            VendorPaymentPostingStatus,
            name="sap_concur_vendor_payment_posting_status",
            create_type=False,
        ),
        server_default=VendorPaymentPostingStatus.SKIPPED.value,
    )
    created_on_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_on_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now()
    )

    integration_logs: Mapped[list[SAPConcurVendorPaymentIntegrationLog]] = relationship(
        back_populates="payment_mapping"
    )
