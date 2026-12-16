"""Add a request ID to SAP Concur vendor integration logs."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261204_0055"
down_revision: str | None = "20261202_0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "sap_concur_vendor_integration_logs"
_INDEX = "ix_sap_concur_vendor_integration_logs_request_id"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("request_id", sa.Uuid(), nullable=True))
    op.create_index(_INDEX, _TABLE, ["request_id"])


def downgrade() -> None:
    op.drop_index(_INDEX, table_name=_TABLE)
    op.drop_column(_TABLE, "request_id")
