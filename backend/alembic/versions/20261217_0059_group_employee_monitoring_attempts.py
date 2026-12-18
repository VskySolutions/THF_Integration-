"""Record Employee executions and link their step logs without rewriting history."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261217_0059"
down_revision: str | None = "20261204_0058"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "employee_sync_executions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("total_checked", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("succeeded", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("legal_entities", sa.JSON(), nullable=False),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("employee_results", sa.JSON(), nullable=False),
    )
    op.create_index(
        "ix_employee_sync_executions_source_started_at",
        "employee_sync_executions", ["source", "started_at"],
    )
    op.add_column("paycor_integration_logs", sa.Column("attempt_id", sa.Uuid(), nullable=True))
    op.add_column("paycor_integration_logs", sa.Column("run_id", sa.Uuid(), nullable=True))
    op.add_column("paycor_integration_logs", sa.Column("destination", sa.String(32), nullable=True))
    op.add_column("paycor_integration_logs", sa.Column("step", sa.String(32), nullable=True))
    op.create_index("ix_paycor_integration_logs_attempt_id", "paycor_integration_logs", ["attempt_id"])
    op.create_index("ix_paycor_integration_logs_run_id", "paycor_integration_logs", ["run_id"])
    op.add_column("employee_sync_log", sa.Column("attempt_id", sa.Uuid(), nullable=True))
    op.add_column("employee_sync_log", sa.Column("run_id", sa.Uuid(), nullable=True))
    op.create_index("ix_employee_sync_log_run_id", "employee_sync_log", ["run_id"])


def downgrade() -> None:
    op.drop_index("ix_employee_sync_log_run_id", table_name="employee_sync_log")
    op.drop_column("employee_sync_log", "run_id")
    op.drop_column("employee_sync_log", "attempt_id")
    op.drop_index("ix_paycor_integration_logs_run_id", table_name="paycor_integration_logs")
    op.drop_index("ix_paycor_integration_logs_attempt_id", table_name="paycor_integration_logs")
    op.drop_column("paycor_integration_logs", "step")
    op.drop_column("paycor_integration_logs", "destination")
    op.drop_column("paycor_integration_logs", "run_id")
    op.drop_column("paycor_integration_logs", "attempt_id")
    op.drop_table("employee_sync_executions")
