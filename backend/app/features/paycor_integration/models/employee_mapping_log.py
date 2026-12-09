from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Date,
    DateTime,
    Enum,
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
from app.features.paycor_integration.constants import (
    EmpVendorCreationStatus,
    EmployeeDimensionsAssignmentStatus,
    PurposeCreationStatus,
    SAPConcurUserCreationStatus,
    Spec5CreationStatus,
)

if TYPE_CHECKING:
    from app.features.paycor_integration.models.integration_log import (
        PaycorIntegrationLog,
    )


class PaycorEmployeeMappingLog(Base):
    __tablename__ = "paycor_employee_mapping_log"

    __table_args__ = (
        UniqueConstraint(
            "paycor_legal_entity_id",
            "paycor_employee_id",
            name="uq_paycor_mapping_legal_entity_employee",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    paycor_employee_id: Mapped[uuid.UUID] = mapped_column(
        nullable=False,
    )

    paycor_legal_entity_id: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    paycor_employee_number: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    maconomy_employee_number: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    paycor_user_type: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    paycor_termination_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
    )

    is_emp_vendor_created: Mapped[
        EmpVendorCreationStatus | None
    ] = mapped_column(
        Enum(
            EmpVendorCreationStatus,
            name="paycor_emp_vendor_creation_status",
        ),
        nullable=True,
    )

    maconomy_emp_vendor_number: Mapped[
        str | None
    ] = mapped_column(
        Text,
        nullable=True,
    )

    is_spec5_created: Mapped[
        Spec5CreationStatus | None
    ] = mapped_column(
        Enum(
            Spec5CreationStatus,
            name="paycor_spec5_creation_status",
        ),
        nullable=True,
    )

    maconomy_spec5_name: Mapped[
        str | None
    ] = mapped_column(
        Text,
        nullable=True,
    )

    is_purpose_created: Mapped[
        PurposeCreationStatus | None
    ] = mapped_column(
        Enum(
            PurposeCreationStatus,
            name="paycor_purpose_creation_status",
        ),
        nullable=True,
    )

    maconomy_purpose_name: Mapped[
        str | None
    ] = mapped_column(
        Text,
        nullable=True,
    )

    employee_dimensions_assignment_status: Mapped[
        EmployeeDimensionsAssignmentStatus | None
    ] = mapped_column(
        Enum(
            EmployeeDimensionsAssignmentStatus,
            name="paycor_employee_dimensions_assignment_status",
        ),
        nullable=True,
    )

    employee_dimensions_assignment_error: Mapped[
        str | None
    ] = mapped_column(
        Text,
        nullable=True,
    )

    is_sap_concur_created: Mapped[
        SAPConcurUserCreationStatus | None
    ] = mapped_column(
        Enum(
            SAPConcurUserCreationStatus,
            name="paycor_sap_concur_user_creation_status",
        ),
        nullable=True,
    )

    sap_concur_user_id: Mapped[
        str | None
    ] = mapped_column(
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

    integration_logs: Mapped[list[PaycorIntegrationLog]] = (
        relationship(
            back_populates="employee_mapping_log",
        )
    )
