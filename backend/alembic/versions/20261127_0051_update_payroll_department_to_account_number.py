"""Update paycor payroll mapping and logs from department to account_number.

Revision ID: 20261127_0051
Revises: 20261124_0050
Create Date: 2026-11-27 19:17:00.000000

Replaces department-level grouping with account_number + entity_code summarization.
Updates unique constraint on paycor_payroll_journal_mapping_log:
  from: (paycor_legal_entity_id, paycor_planner_id, department)
  to:   (paycor_legal_entity_id, paycor_planner_id, account_number, entity_code)
Renames department -> account_number on paycor_payroll_integration_logs.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "20261127_0051"
down_revision: str | None = "20261124_0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MAPPING_TABLE = "paycor_payroll_journal_mapping_log"
_LOG_TABLE = "paycor_payroll_integration_logs"
_OLD_CONSTRAINT = "uq_paycor_payroll_mapping_entity_planner_department"
_NEW_CONSTRAINT = "uq_paycor_payroll_mapping_entity_planner_account_entity"


def upgrade() -> None:
    # 1. Drop existing unique constraints safely (both old and intermediate names)
    op.execute(
        f"ALTER TABLE {_MAPPING_TABLE} DROP CONSTRAINT IF EXISTS {_OLD_CONSTRAINT};"
    )
    op.execute(
        f"ALTER TABLE {_MAPPING_TABLE} DROP CONSTRAINT IF EXISTS uq_paycor_payroll_mapping_entity_planner_account;"
    )
    op.execute(
        f"ALTER TABLE {_MAPPING_TABLE} DROP CONSTRAINT IF EXISTS {_NEW_CONSTRAINT};"
    )

    # 2. Rename department -> account_number in paycor_payroll_journal_mapping_log
    op.alter_column(
        _MAPPING_TABLE,
        "department",
        new_column_name="account_number",
        existing_type=sa.Text(),
    )

    # 3. Create new unique constraint with account_number and entity_code (supports multi-department accounts)
    op.create_unique_constraint(
        _NEW_CONSTRAINT,
        _MAPPING_TABLE,
        ["paycor_legal_entity_id", "paycor_planner_id", "account_number", "entity_code"],
    )

    # 4. Rename department -> account_number in paycor_payroll_integration_logs
    op.alter_column(
        _LOG_TABLE,
        "department",
        new_column_name="account_number",
        existing_type=sa.Text(),
    )


def downgrade() -> None:
    # 1. Drop new unique constraints safely
    op.execute(
        f"ALTER TABLE {_MAPPING_TABLE} DROP CONSTRAINT IF EXISTS {_NEW_CONSTRAINT};"
    )
    op.execute(
        f"ALTER TABLE {_MAPPING_TABLE} DROP CONSTRAINT IF EXISTS uq_paycor_payroll_mapping_entity_planner_account;"
    )

    # 2. Rename account_number -> department in paycor_payroll_journal_mapping_log
    op.alter_column(
        _MAPPING_TABLE,
        "account_number",
        new_column_name="department",
        existing_type=sa.Text(),
    )

    # 3. Re-create old department unique constraint
    op.create_unique_constraint(
        _OLD_CONSTRAINT,
        _MAPPING_TABLE,
        ["paycor_legal_entity_id", "paycor_planner_id", "department"],
    )

    # 4. Rename account_number -> department in paycor_payroll_integration_logs
    op.alter_column(
        _LOG_TABLE,
        "account_number",
        new_column_name="department",
        existing_type=sa.Text(),
    )
