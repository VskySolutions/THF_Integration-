"""add maconomy_journal_number to paycor_payroll_integration_log

Revision ID: 20261217_0061
Revises: 20261217_0060
Create Date: 2026-12-17 00:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261217_0061"
down_revision: Union[str, Sequence[str], None] = "20261217_0060"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE_NAME = "paycor_payroll_integration_logs"
_INDEX_NAME = "ix_paycor_payroll_integration_logs_maconomy_journal_number"


def upgrade() -> None:
    """Add maconomy_journal_number column and index."""
    op.add_column(
        _TABLE_NAME,
        sa.Column("maconomy_journal_number", sa.Text(), nullable=True),
    )
    op.create_index(
        _INDEX_NAME,
        _TABLE_NAME,
        ["maconomy_journal_number"],
    )


def downgrade() -> None:
    """Remove maconomy_journal_number index and column."""
    op.drop_index(_INDEX_NAME, table_name=_TABLE_NAME)
    op.drop_column(_TABLE_NAME, "maconomy_journal_number")
