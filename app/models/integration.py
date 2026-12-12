"""Personal integration tokens and their glucose-write idempotency receipts.

A token is bound to exactly one patient account. Only a SHA-256 hash of the
token is stored; the plaintext is shown to the patient once at creation.
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.mysql import DATETIME as MySQLDateTime
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy import DateTime

from app.db.base import Base


_DATETIME = DateTime().with_variant(MySQLDateTime(fsp=6), "mysql")


def _uuid() -> str:
    return str(uuid4())


def _now() -> datetime:
    return datetime.utcnow()


class IntegrationToken(Base):
    __tablename__ = "integration_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_integration_tokens_token_hash"),
        UniqueConstraint(
            "user_account_id", "client_request_id",
            name="uq_integration_tokens_client_request",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_account_id: Mapped[str] = mapped_column(
        ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    patient_id: Mapped[str] = mapped_column(
        ForeignKey("patients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    # Client-generated idempotency key for token creation (double-submit safe).
    client_request_id: Mapped[str | None] = mapped_column(String(36))
    # Display-only fragment (e.g. "myglico_pat_AbCd1234"); never enough to auth.
    token_prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    scopes: Mapped[list] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_DATETIME, default=_now, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(_DATETIME, index=True)
    last_used_at: Mapped[datetime | None] = mapped_column(_DATETIME)
    revoked_at: Mapped[datetime | None] = mapped_column(_DATETIME, index=True)

    idempotency_records: Mapped[list["IntegrationIdempotencyRecord"]] = relationship(
        back_populates="token", cascade="all, delete-orphan"
    )


class IntegrationIdempotencyRecord(Base):
    """One receipt per (token, idempotency key) glucose registration."""

    __tablename__ = "integration_idempotency_records"
    __table_args__ = (
        # Scoped by patient, not token: rotating a token must not reopen
        # duplicate registration of the same confirmed reading.
        UniqueConstraint(
            "patient_id", "idempotency_key",
            name="uq_integration_idempotency_patient_key",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    integration_token_id: Mapped[str] = mapped_column(
        ForeignKey("integration_tokens.id", ondelete="CASCADE"), nullable=False, index=True
    )
    patient_id: Mapped[str] = mapped_column(
        ForeignKey("patients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    glucose_record_id: Mapped[str] = mapped_column(
        ForeignKey("glucose_records.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(_DATETIME, default=_now, nullable=False)

    token: Mapped[IntegrationToken] = relationship(back_populates="idempotency_records")
