"""DB-agnostic SQLAlchemy 2.0 ORM models for IAM organizations, users, roles, emergency delegations, magic links, and sessions."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    event,
    false,
    text,
)
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app.database import Base
from app.db.models.building import new_uuid, utcnow
from app.db.types import UTCDateTime, UUIDString


class IamOrganization(Base):
    """Tenant organization owning buildings, units, ledger records, and IAM memberships."""

    __tablename__ = "iam_organizations"
    __table_args__ = (
        CheckConstraint(
            "subscription_status IN ('active', 'trialing', 'grace', 'expired', 'suspended')",
            name="subscription_status",
        ),
        CheckConstraint(
            "max_buildings IS NULL OR max_buildings > 0",
            name="positive_max_buildings",
        ),
        CheckConstraint(
            "max_units IS NULL OR max_units > 0",
            name="positive_max_units",
        ),
        CheckConstraint(
            "length(property_country_code) BETWEEN 2 AND 4 "
            "AND property_country_code = upper(trim(property_country_code))",
            name="property_country_code",
        ),
        CheckConstraint(
            "property_subdivision IS NULL OR length(trim(property_subdivision)) > 0",
            name="property_subdivision",
        ),
        CheckConstraint("length(trim(property_time_zone)) > 0", name="property_time_zone"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    public_uuid: Mapped[str] = mapped_column(
        UUIDString(),
        unique=True,
        index=True,
        nullable=False,
        default=new_uuid,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    subscription_tier: Mapped[str] = mapped_column(String(32), nullable=False, default="free")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )
    subscription_status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    trial_ends_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    grace_ends_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    current_period_ends_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    max_buildings: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_units: Mapped[int | None] = mapped_column(Integer, nullable=True)
    billing_customer_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    property_country_code: Mapped[str] = mapped_column(String(4), nullable=False, default="GR")
    property_subdivision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    property_time_zone: Mapped[str] = mapped_column(
        String(128), nullable=False, default="Europe/Athens"
    )
    allow_multi_country: Mapped[bool] = mapped_column(
        Boolean(create_constraint=True, name="allow_multi_country"),
        nullable=False,
        default=False,
        server_default=false(),
    )
    allow_address_discovery: Mapped[bool] = mapped_column(
        Boolean(create_constraint=True, name="allow_address_discovery"),
        nullable=False,
        default=False,
        server_default=false(),
    )

    roles: Mapped[list[IamUserRole]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
    )
    emergency_delegations: Mapped[list[IamEmergencyDelegation]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
    )
    magic_links: Mapped[list[IamMagicLink]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
    )
    sessions: Mapped[list[IamSession]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
    )


class IamUser(Base):
    """Authenticated user account with locale pack, UI accessibility preferences, and emergency delegate settings."""

    __tablename__ = "iam_users"
    __table_args__ = (
        CheckConstraint("font_scale_pct IN (100, 120, 140)", name="font_scale_pct"),
        CheckConstraint(
            "theme_mode IN ('light', 'dark', 'high_contrast')",
            name="theme_mode",
        ),
        CheckConstraint("emergency_inactivity_days > 0", name="positive_emergency_inactivity_days"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    public_uuid: Mapped[str] = mapped_column(
        UUIDString(),
        unique=True,
        index=True,
        nullable=False,
        default=new_uuid,
    )
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    phone_e164: Mapped[str | None] = mapped_column(String(32), nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    totp_secret_enc: Mapped[str | None] = mapped_column(String(512), nullable=True)
    webauthn_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    locale_country_code: Mapped[str] = mapped_column(String(4), nullable=False, default="GR")
    ui_language: Mapped[str] = mapped_column(String(10), nullable=False, default="el")
    reporting_currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    tax_residence_country: Mapped[str] = mapped_column(String(4), nullable=False, default="GR")
    preferred_messaging: Mapped[str] = mapped_column(String(32), nullable=False, default="email")
    font_scale_pct: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    theme_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="light")
    ui_preferences_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    emergency_delegate_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    emergency_inactivity_days: Mapped[int] = mapped_column(Integer, nullable=False, default=90)
    last_active_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )
    is_platform_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    roles: Mapped[list[IamUserRole]] = relationship(
        back_populates="user",
        foreign_keys="[IamUserRole.user_id]",
        cascade="all, delete-orphan",
    )
    sessions: Mapped[list[IamSession]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )


class IamUserRole(Base):
    """Scoped RBAC role assignment inside an organization."""

    __tablename__ = "iam_user_roles"
    __table_args__ = (
        CheckConstraint(
            "scope_type IN ('organization', 'building', 'unit', 'lease')",
            name="scope_type",
        ),
        CheckConstraint(
            "role IN ('org_admin', 'building_admin', 'unit_owner', 'co_owner', 'property_manager', 'tenant', 'field_staff', 'accountant', 'agent')",
            name="role",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("iam_organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("iam_users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    scope_type: Mapped[str] = mapped_column(String(24), index=True, nullable=False)
    scope_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    role: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    is_read_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    granted_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    revocation_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)

    organization: Mapped[IamOrganization] = relationship(back_populates="roles")
    user: Mapped[IamUser] = relationship(
        back_populates="roles",
        foreign_keys=[user_id],
    )
    granted_by_user: Mapped[IamUser | None] = relationship(foreign_keys=[granted_by_user_id])


class IamEmergencyDelegation(Base):
    """Break-Glass emergency delegation state machine record."""

    __tablename__ = "iam_emergency_delegations"
    __table_args__ = (
        CheckConstraint(
            "scope_type IN ('organization', 'building', 'unit', 'lease')",
            name="scope_type",
        ),
        CheckConstraint(
            "status IN ('inactive', 'pending_grace', 'active', 'revoked', 'expired')",
            name="status",
        ),
        CheckConstraint("inactivity_threshold_days > 0", name="positive_inactivity_threshold_days"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    public_uuid: Mapped[str] = mapped_column(
        UUIDString(),
        unique=True,
        index=True,
        nullable=False,
        default=new_uuid,
    )
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("iam_organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    grantor_user_id: Mapped[int] = mapped_column(
        ForeignKey("iam_users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    delegate_email: Mapped[str] = mapped_column(String(320), index=True, nullable=False)
    delegate_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    scope_type: Mapped[str] = mapped_column(String(24), nullable=False, default="organization")
    scope_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(24), index=True, nullable=False, default="inactive")
    inactivity_threshold_days: Mapped[int] = mapped_column(Integer, nullable=False, default=90)
    triggered_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    grace_ends_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    revocation_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    organization: Mapped[IamOrganization] = relationship(back_populates="emergency_delegations")
    grantor_user: Mapped[IamUser] = relationship(foreign_keys=[grantor_user_id])
    delegate_user: Mapped[IamUser | None] = relationship(foreign_keys=[delegate_user_id])


class IamMagicLink(Base):
    """Scoped 256-bit magic link (only SHA-256 token_hash is persisted)."""

    __tablename__ = "iam_magic_links"
    __table_args__ = (
        CheckConstraint(
            "scope_type IN ('organization', 'building', 'unit', 'lease')",
            name="scope_type",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    public_uuid: Mapped[str] = mapped_column(
        UUIDString(),
        unique=True,
        index=True,
        nullable=False,
        default=new_uuid,
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("iam_organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    scope_type: Mapped[str] = mapped_column(String(24), nullable=False)
    scope_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    permissions_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)

    organization: Mapped[IamOrganization] = relationship(back_populates="magic_links")
    user: Mapped[IamUser | None] = relationship()


class IamSession(Base):
    """Stateful server-side authenticated session (only SHA-256 token_hash is persisted)."""

    __tablename__ = "iam_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    public_uuid: Mapped[str] = mapped_column(
        UUIDString(),
        unique=True,
        index=True,
        nullable=False,
        default=new_uuid,
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("iam_organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("iam_users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    active_role: Mapped[str] = mapped_column(String(32), nullable=False)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(500), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    active_roles_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )

    organization: Mapped[IamOrganization] = relationship(back_populates="sessions")
    user: Mapped[IamUser] = relationship(back_populates="sessions")


class AuditLogImmutableError(RuntimeError):
    """Raised when code attempts to update or delete an append-only iam_audit_logs record."""


class IamAuditLog(Base):
    """Append-only IAM and security audit log record."""

    __tablename__ = "iam_audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("iam_organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    actor_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    actor_magic_link_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_magic_links.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    action: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    entity_type: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    entity_uuid: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    old_value_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    new_value_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True, nullable=False, default=utcnow)

    organization: Mapped[IamOrganization] = relationship()
    actor_user: Mapped[IamUser | None] = relationship()
    actor_magic_link: Mapped[IamMagicLink | None] = relationship()


@event.listens_for(IamAuditLog, "before_update")
def _prevent_audit_log_update(mapper, connection, target) -> None:
    """Enforce append-only immutability by rejecting ORM updates on IamAuditLog."""
    raise AuditLogImmutableError("iam_audit_logs records are append-only and cannot be updated.")


@event.listens_for(IamAuditLog, "before_delete")
def _prevent_audit_log_delete(mapper, connection, target) -> None:
    """Enforce append-only immutability by rejecting ORM deletions on IamAuditLog."""
    raise AuditLogImmutableError("iam_audit_logs records are append-only and cannot be deleted.")


@event.listens_for(Session, "do_orm_execute")
def _prevent_bulk_audit_log_mutation(orm_execute_state) -> None:
    """Reject bulk ORM update/delete statements targeting IamAuditLog."""
    if not (orm_execute_state.is_update or orm_execute_state.is_delete):
        return
    mapper = orm_execute_state.bind_mapper
    if mapper is not None and mapper.class_ is IamAuditLog:
        raise AuditLogImmutableError("iam_audit_logs records are append-only and cannot be updated or deleted.")
    statement_table = getattr(orm_execute_state.statement, "table", None)
    if statement_table is not None and statement_table.name == IamAuditLog.__tablename__:
        raise AuditLogImmutableError("iam_audit_logs records are append-only and cannot be updated or deleted.")
