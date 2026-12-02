"""Add the posting status to V2 invoice mappings."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op


revision: str = "20261201_0052"
down_revision: str | None = "20261127_0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MAPPING_TABLE = "sap_concur_invoice_mapping_v2"
_ACTION_STATUS = postgresql.ENUM(
    "SKIPPED",
    "FAILED",
    "SUCCESS",
    name="sap_concur_invoice_action_status_v2",
    create_type=False,
)


def upgrade() -> None:
    op.add_column(
        _MAPPING_TABLE,
        sa.Column("is_posted", _ACTION_STATUS, nullable=False, server_default="SKIPPED"),
    )


def downgrade() -> None:
    op.drop_column(_MAPPING_TABLE, "is_posted")
