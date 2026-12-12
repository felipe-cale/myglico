"""Personal integration tokens (hashed) and glucose idempotency receipts."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "20261013_0018"
down_revision = "20261013_0017"
branch_labels = None
depends_on = None


def _datetime():
    return sa.DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql")


def _existing_tables() -> set[str]:
    if op.get_context().as_sql:
        return set()
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    # MySQL DDL commits implicitly, so guard each table to stay re-runnable
    # after a partial failure.
    existing = _existing_tables()
    if "integration_tokens" not in existing:
        _create_tokens_table()
    if "integration_idempotency_records" not in existing:
        _create_idempotency_table()


def _create_tokens_table() -> None:
    op.create_table(
        "integration_tokens",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "user_account_id", sa.String(36),
            sa.ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "patient_id", sa.String(36),
            sa.ForeignKey("patients.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("client_request_id", sa.String(36)),
        sa.Column("token_prefix", sa.String(32), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("created_at", _datetime(), nullable=False),
        sa.Column("expires_at", _datetime()),
        sa.Column("last_used_at", _datetime()),
        sa.Column("revoked_at", _datetime()),
        sa.UniqueConstraint("token_hash", name="uq_integration_tokens_token_hash"),
        sa.UniqueConstraint(
            "user_account_id", "client_request_id",
            name="uq_integration_tokens_client_request",
        ),
    )
    op.create_index(
        "ix_integration_tokens_user_account_id", "integration_tokens", ["user_account_id"]
    )
    op.create_index("ix_integration_tokens_patient_id", "integration_tokens", ["patient_id"])
    op.create_index("ix_integration_tokens_token_hash", "integration_tokens", ["token_hash"])
    op.create_index("ix_integration_tokens_expires_at", "integration_tokens", ["expires_at"])
    op.create_index("ix_integration_tokens_revoked_at", "integration_tokens", ["revoked_at"])


def _create_idempotency_table() -> None:
    op.create_table(
        "integration_idempotency_records",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "integration_token_id", sa.String(36),
            sa.ForeignKey("integration_tokens.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "patient_id", sa.String(36),
            sa.ForeignKey("patients.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column(
            "glucose_record_id", sa.String(36),
            sa.ForeignKey("glucose_records.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("created_at", _datetime(), nullable=False),
        sa.UniqueConstraint(
            "patient_id", "idempotency_key",
            name="uq_integration_idempotency_patient_key",
        ),
    )
    op.create_index(
        "ix_integration_idempotency_records_integration_token_id",
        "integration_idempotency_records", ["integration_token_id"],
    )
    op.create_index(
        "ix_integration_idempotency_records_patient_id",
        "integration_idempotency_records", ["patient_id"],
    )
    op.create_index(
        "ix_integration_idempotency_records_glucose_record_id",
        "integration_idempotency_records", ["glucose_record_id"],
    )


def downgrade() -> None:
    existing = _existing_tables()
    if op.get_context().as_sql or "integration_idempotency_records" in existing:
        op.drop_table("integration_idempotency_records")
    if op.get_context().as_sql or "integration_tokens" in existing:
        op.drop_table("integration_tokens")
