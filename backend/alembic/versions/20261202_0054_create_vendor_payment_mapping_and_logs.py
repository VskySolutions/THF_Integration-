"""Create SAP Concur vendor-payment mapping and integration log tables."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op


revision: str = "20261202_0054"
down_revision: str | None = "20261202_00053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MAPPING_TABLE = "sap_concur_vendor_payment_mapping"
_LOG_TABLE = "sap_concur_vendor_payment_integration_logs"

_POSTING_STATUS = postgresql.ENUM(
    "SUCCESS",
    "FAILURE",
    "SKIPPED",
    name="sap_concur_vendor_payment_posting_status",
    create_type=False,
)

_LOG_ACTION = postgresql.ENUM(
    "CREATE",
    "UPDATE",
    "RETRY_CREATE",
    name="sap_concur_vendor_payment_integration_action",
    create_type=False,
)

_LOG_STATUS = postgresql.ENUM(
    "SUCCESS",
    "FAILED",
    "SKIPPED",
    "PARTIALLY_SUCCESS",
    name="sap_concur_vendor_payment_integration_status",
    create_type=False,
)


def upgrade() -> None:
    bind = op.get_bind()
    _POSTING_STATUS.create(bind, checkfirst=False)
    _LOG_ACTION.create(bind, checkfirst=False)
    _LOG_STATUS.create(bind, checkfirst=False)

    op.create_table(
        _MAPPING_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sap_concur_payment_id", sa.Text(), nullable=False),
        sa.Column("journalnumber", sa.Text(), nullable=False),
        sa.Column("invoice_number", sa.Text(), nullable=False),
        sa.Column("is_posted", _POSTING_STATUS, server_default="SKIPPED", nullable=False),
        sa.Column(
            "created_on_utc",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("updated_on_utc", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{_MAPPING_TABLE}")),
        sa.UniqueConstraint(
            "sap_concur_payment_id",
            name=op.f(f"uq_{_MAPPING_TABLE}_sap_concur_payment_id"),
        ),
    )

    op.create_table(
        _LOG_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("mapping_id", sa.Uuid(), nullable=True),
        sa.Column("sap_payment_id", sa.Text(), nullable=False),
        sa.Column("action", _LOG_ACTION, nullable=False),
        sa.Column("processing_stage", sa.Text(), nullable=False),
        sa.Column("journalnumber", sa.Text(), nullable=True),
        sa.Column("instance", sa.Text(), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("status", _LOG_STATUS, nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column(
            "created_on_utc",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("updated_on_utc", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{_LOG_TABLE}")),
        sa.ForeignKeyConstraint(
            ["mapping_id"],
            [f"{_MAPPING_TABLE}.id"],
            name=op.f(f"fk_{_LOG_TABLE}_mapping_id"),
        ),
    )
    op.create_index(op.f(f"ix_{_LOG_TABLE}_mapping_id"), _LOG_TABLE, ["mapping_id"])
    op.create_index(
        op.f(f"ix_{_LOG_TABLE}_sap_payment_id"), _LOG_TABLE, ["sap_payment_id"]
    )


def downgrade() -> None:
    op.drop_table(_LOG_TABLE)
    op.drop_table(_MAPPING_TABLE)

    bind = op.get_bind()
    _LOG_STATUS.drop(bind, checkfirst=False)
    _LOG_ACTION.drop(bind, checkfirst=False)
    _POSTING_STATUS.drop(bind, checkfirst=False)
