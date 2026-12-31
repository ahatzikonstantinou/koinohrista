"""Pure ORM <-> domain record mapping helpers for ``SQLAlchemyIAMRepository``."""

from __future__ import annotations

from typing import Any

from app.db.models.iam import (
    IamAuditLog,
    IamEmergencyDelegation,
    IamMagicLink,
    IamOrganization,
    IamSession,
    IamUser,
    IamUserRole,
)
from app.db.models.templates import DocumentTemplate
from app.domain.iam import (
    DocumentTemplateRecord,
    IamAuditLogRecord,
    IamEmergencyDelegationRecord,
    IamMagicLinkRecord,
    IamOrganizationRecord,
    IamSessionRecord,
    IamUserRecord,
    IamUserRoleRecord,
)
from app.repositories._building_mappers import copy_json_dict
from app.repositories.base import extract_fields

ORGANIZATION_FIELDS = (
    "name",
    "subscription_tier",
    "is_active",
    "subscription_status",
    "trial_ends_at",
    "grace_ends_at",
    "current_period_ends_at",
    "max_buildings",
    "max_units",
    "billing_customer_id",
    "property_country_code",
    "property_subdivision",
    "property_time_zone",
    "allow_multi_country",
    "allow_address_discovery",
)

USER_FIELDS = (
    "email",
    "phone_e164",
    "password_hash",
    "totp_secret_enc",
    "locale_country_code",
    "ui_language",
    "reporting_currency",
    "tax_residence_country",
    "preferred_messaging",
    "font_scale_pct",
    "theme_mode",
    "emergency_delegate_email",
    "emergency_inactivity_days",
    "last_active_at",
    "is_active",
    "is_platform_admin",
)

USER_ROLE_FIELDS = (
    "user_id",
    "scope_type",
    "scope_id",
    "role",
    "is_read_only",
    "granted_by_user_id",
    "expires_at",
    "revoked_at",
    "revocation_reason",
)

EMERGENCY_DELEGATION_FIELDS = (
    "grantor_user_id",
    "delegate_email",
    "delegate_user_id",
    "scope_type",
    "scope_id",
    "status",
    "inactivity_threshold_days",
    "triggered_at",
    "grace_ends_at",
    "activated_at",
    "revoked_at",
    "revocation_reason",
)

MAGIC_LINK_FIELDS = (
    "token_hash",
    "user_id",
    "scope_type",
    "scope_id",
    "expires_at",
    "revoked_at",
)

SESSION_FIELDS = (
    "token_hash",
    "user_id",
    "active_role",
    "ip_address",
    "user_agent",
    "expires_at",
    "revoked_at",
    "last_seen_at",
)

AUDIT_LOG_FIELDS = (
    "actor_user_id",
    "actor_magic_link_id",
    "ip_address",
    "action",
    "entity_type",
    "entity_uuid",
)

DOCUMENT_TEMPLATE_FIELDS = (
    "scope_type",
    "scope_id",
    "template_key",
    "lang",
    "custom_title",
    "custom_body",
    "custom_css",
    "updated_by_user_id",
)


def copy_optional_json_dict(value: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return a deep copy of an optional JSON mapping while preserving ``None``."""
    return None if value is None else copy_json_dict(value)


def normalize_email(email: str) -> str:
    """Normalize an email address for case-insensitive storage and lookup."""
    return email.strip().lower()


def to_organization_record(orm: IamOrganization) -> IamOrganizationRecord:
    return IamOrganizationRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, ORGANIZATION_FIELDS),
    )


def to_user_record(orm: IamUser) -> IamUserRecord:
    return IamUserRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        webauthn_json=copy_json_dict(orm.webauthn_json),
        ui_preferences_json=copy_json_dict(orm.ui_preferences_json),
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, USER_FIELDS),
    )


def to_user_role_record(orm: IamUserRole) -> IamUserRoleRecord:
    return IamUserRoleRecord(
        id=orm.id,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        **extract_fields(orm, USER_ROLE_FIELDS),
    )


def to_emergency_delegation_record(orm: IamEmergencyDelegation) -> IamEmergencyDelegationRecord:
    return IamEmergencyDelegationRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, EMERGENCY_DELEGATION_FIELDS),
    )


def to_magic_link_record(orm: IamMagicLink) -> IamMagicLinkRecord:
    return IamMagicLinkRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        permissions_json=copy_json_dict(orm.permissions_json),
        created_at=orm.created_at,
        **extract_fields(orm, MAGIC_LINK_FIELDS),
    )


def to_session_record(orm: IamSession) -> IamSessionRecord:
    raw_roles = tuple(str(r).strip() for r in (orm.active_roles_json or ()) if str(r).strip())
    return IamSessionRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        active_roles=raw_roles or (orm.active_role,),
        created_at=orm.created_at,
        **extract_fields(orm, SESSION_FIELDS),
    )


def to_audit_log_record(orm: IamAuditLog) -> IamAuditLogRecord:
    return IamAuditLogRecord(
        id=orm.id,
        organization_id=orm.organization_id,
        old_value_json=copy_optional_json_dict(orm.old_value_json),
        new_value_json=copy_optional_json_dict(orm.new_value_json),
        created_at=orm.created_at,
        **extract_fields(orm, AUDIT_LOG_FIELDS),
    )


def to_document_template_record(orm: DocumentTemplate) -> DocumentTemplateRecord:
    return DocumentTemplateRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, DOCUMENT_TEMPLATE_FIELDS),
    )
