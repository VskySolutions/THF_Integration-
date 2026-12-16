from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import DateTime, ForeignKey, Text, func
from sqlalchemy.dialects.postgresql import ENUM, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.features.sap_concur_vendor_payment_integration.constants import (
    IntegrationAction,
    IntegrationStatus,
)

if TYPE_CHECKING:
    from .payment_mapping import SAPConcurVendorPaymentMapping


class SAPConcurVendorPaymentIntegrationLog(Base):
    """Record the outcome of a vendor-payment attempt."""

    __tablename__ = "sap_concur_vendor_payment_integration_logs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    mapping_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "sap_concur_vendor_payment_mapping.id",
            name="fk_sap_concur_vendor_payment_integration_logs_mapping_id",
        ),
        index=True,
    )
    sap_payment_id: Mapped[str] = mapped_column(Text, index=True)
    action: Mapped[IntegrationAction] = mapped_column(
        ENUM(
            IntegrationAction,
            name="sap_concur_vendor_payment_integration_action",
            create_type=False,
        )
    )
    processing_stage: Mapped[str] = mapped_column(Text)
    journalnumber: Mapped[str | None] = mapped_column(Text)
    instance: Mapped[str] = mapped_column(Text)
    base_url: Mapped[str] = mapped_column(Text)
    status: Mapped[IntegrationStatus] = mapped_column(
        ENUM(
            IntegrationStatus,
            name="sap_concur_vendor_payment_integration_status",
            create_type=False,
        )
    )
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    message: Mapped[str | None] = mapped_column(Text)
    created_on_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_on_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now()
    )

    payment_mapping: Mapped[SAPConcurVendorPaymentMapping | None] = relationship(
        back_populates="integration_logs"
    )
