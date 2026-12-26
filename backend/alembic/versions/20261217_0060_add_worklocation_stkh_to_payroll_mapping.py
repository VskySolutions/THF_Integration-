"""add work_location and stakeholder_code to paycor_payroll_journal_mapping_log

Revision ID: 20261217_0060
Revises: 20261217_0059
Create Date: 2026-12-17 00:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261217_0060"
down_revision: Union[str, Sequence[str], None] = "20261217_0059"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE_NAME = "paycor_payroll_journal_mapping_log"
_OLD_CONSTRAINT = "uq_paycor_payroll_mapping_entity_planner_account_entity"
_NEW_CONSTRAINT = "uq_paycor_payroll_mapping_entity_planner_acct_ent_wl_stkh"


def upgrade() -> None:
    """Add work_location and stakeholder_code columns and update unique constraint."""
    op.execute(f"ALTER TABLE {_TABLE_NAME} DROP CONSTRAINT IF EXISTS {_OLD_CONSTRAINT}")

    op.add_column(
        _TABLE_NAME,
        sa.Column("work_location", sa.Text(), nullable=True),
    )
    op.add_column(
        _TABLE_NAME,
        sa.Column("stakeholder_code", sa.Text(), nullable=True),
    )

    op.create_unique_constraint(
        _NEW_CONSTRAINT,
        _TABLE_NAME,
        [
            "paycor_legal_entity_id",
            "paycor_planner_id",
            "account_number",
            "entity_code",
            "work_location",
            "stakeholder_code",
        ],
    )


def downgrade() -> None:
    """Revert work_location and stakeholder_code columns and restore previous constraint."""
    op.execute(f"ALTER TABLE {_TABLE_NAME} DROP CONSTRAINT IF EXISTS {_NEW_CONSTRAINT}")

    op.drop_column(_TABLE_NAME, "stakeholder_code")
    op.drop_column(_TABLE_NAME, "work_location")

    op.create_unique_constraint(
        _OLD_CONSTRAINT,
        _TABLE_NAME,
        [
            "paycor_legal_entity_id",
            "paycor_planner_id",
            "account_number",
            "entity_code",
        ],
    )
