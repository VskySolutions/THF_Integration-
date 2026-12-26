"""include maconomy_journal_number in paycor_payroll_journal_mapping_log unique constraint

Revision ID: 20261223_0062
Revises: 20261217_0061
Create Date: 2026-12-23 00:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261223_0062"
down_revision: Union[str, Sequence[str], None] = "20261217_0061"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE_NAME = "paycor_payroll_journal_mapping_log"
_OLD_CONSTRAINT = "uq_paycor_payroll_mapping_entity_planner_acct_ent_wl_stkh"
_NEW_CONSTRAINT = "uq_paycor_payroll_mapping_entity_planner_jrn_acct_ent_wl_stkh"


def upgrade() -> None:
    """Include maconomy_journal_number in the unique constraint and add status/message columns."""
    op.execute(f"ALTER TABLE {_TABLE_NAME} DROP CONSTRAINT IF EXISTS {_OLD_CONSTRAINT}")
    op.add_column(_TABLE_NAME, sa.Column("status", sa.Text(), nullable=True))
    op.add_column(_TABLE_NAME, sa.Column("message", sa.Text(), nullable=True))
    op.create_unique_constraint(
        _NEW_CONSTRAINT,
        _TABLE_NAME,
        [
            "paycor_legal_entity_id",
            "paycor_planner_id",
            "maconomy_journal_number",
            "account_number",
            "entity_code",
            "work_location",
            "stakeholder_code",
        ],
    )


def downgrade() -> None:
    """Restore previous unique constraint and drop status/message columns."""
    op.execute(f"ALTER TABLE {_TABLE_NAME} DROP CONSTRAINT IF EXISTS {_NEW_CONSTRAINT}")
    op.drop_column(_TABLE_NAME, "message")
    op.drop_column(_TABLE_NAME, "status")
    op.create_unique_constraint(
        _OLD_CONSTRAINT,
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

