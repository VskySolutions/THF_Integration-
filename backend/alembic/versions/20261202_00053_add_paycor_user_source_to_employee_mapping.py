"""Add Paycor User source fields to employee mappings."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op


revision: str = "20261202_00053"
down_revision: str | None = "20261127_0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "paycor_employee_mapping_log",
        sa.Column(
            "paycor_user_type",
            sa.Text(),
            nullable=True,
        ),
    )
    op.add_column(
        "paycor_employee_mapping_log",
        sa.Column(
            "paycor_termination_date",
            sa.Date(),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column(
        "paycor_employee_mapping_log",
        "paycor_termination_date",
    )
    op.drop_column(
        "paycor_employee_mapping_log",
        "paycor_user_type",
    )
