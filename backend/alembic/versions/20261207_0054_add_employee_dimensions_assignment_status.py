"""Track assignment of Specification 5 and Purpose to Employees."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op


revision: str = "20261207_0054"
down_revision: str | None = "20261202_00053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    assignment_status = sa.Enum(
        "PENDING",
        "SUCCESS",
        "FAILED",
        name="paycor_employee_dimensions_assignment_status",
    )
    assignment_status.create(op.get_bind(), checkfirst=True)

    op.add_column(
        "paycor_employee_mapping_log",
        sa.Column(
            "employee_dimensions_assignment_status",
            assignment_status,
            nullable=True,
        ),
    )
    op.add_column(
        "paycor_employee_mapping_log",
        sa.Column(
            "employee_dimensions_assignment_error",
            sa.Text(),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column(
        "paycor_employee_mapping_log",
        "employee_dimensions_assignment_error",
    )
    op.drop_column(
        "paycor_employee_mapping_log",
        "employee_dimensions_assignment_status",
    )
    sa.Enum(
        "PENDING",
        "SUCCESS",
        "FAILED",
        name="paycor_employee_dimensions_assignment_status",
    ).drop(op.get_bind(), checkfirst=True)
