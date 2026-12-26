from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    DateTime,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
    relationship,
)

from app.db.base import Base

if TYPE_CHECKING:
    from app.features.paycor_payroll_integration.models.integration_log import (
        PaycorPayrollIntegrationLog,
    )


class PaycorPayrollJournalMappingLog(Base):
    """Database model mapping Paycor payrun accounts to Maconomy general journals."""

    __tablename__ = "paycor_payroll_journal_mapping_log"

    __table_args__ = (
        UniqueConstraint(
            "paycor_legal_entity_id",
            "paycor_planner_id",
            "maconomy_journal_number",
            "account_number",
            "entity_code",
            "work_location",
            "stakeholder_code",
            name="uq_paycor_payroll_mapping_entity_planner_jrn_acct_ent_wl_stkh",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    paycor_legal_entity_id: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    paycor_planner_id: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    account_number: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    entity_code: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    work_location: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    stakeholder_code: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    status: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    lines_count: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    paycor_run_type: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    maconomy_journal_number: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    maconomy_instance_id: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    created_on_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    updated_on_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        onupdate=func.now(),
    )

    integration_logs: Mapped[list[PaycorPayrollIntegrationLog]] = (
        relationship(
            back_populates="journal_mapping_log",
            cascade="all, delete-orphan",
        )
    )
