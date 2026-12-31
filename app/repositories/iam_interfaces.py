"""Hexagonal repository port (interface) for IAM using typing.Protocol.

This contract depends exclusively on pure ``app.domain.iam`` dataclasses and
standard-library primitives so that ``app/iam/`` remains completely decoupled
from SQLAlchemy or any specific database backend.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol, runtime_checkable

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


@runtime_checkable
class IAMRepositoryPort(Protocol):
    """Port for IAM organizations, users, scoped roles, emergency delegations, magic links, sessions, and append-only audit logs."""

    # --- Organizations ---
    def create_organization(self, record: IamOrganizationRecord) -> IamOrganizationRecord: ...

    def get_organization_by_id(self, organization_id: int) -> IamOrganizationRecord | None: ...

    def get_organization_by_uuid(self, public_uuid: str) -> IamOrganizationRecord | None: ...

    def list_organizations(self, *, active_only: bool = True) -> list[IamOrganizationRecord]: ...

    def update_organization(self, record: IamOrganizationRecord) -> IamOrganizationRecord | None: ...

    # --- Users ---
    def count_users(self) -> int: ...

    def count_users_for_organization(self, organization_id: int) -> int: ...

    def create_user(self, record: IamUserRecord) -> IamUserRecord: ...

    def get_user_by_id(self, user_id: int) -> IamUserRecord | None: ...

    def get_user_by_uuid(self, public_uuid: str) -> IamUserRecord | None: ...

    def get_user_by_email(self, email: str) -> IamUserRecord | None: ...

    def list_users_for_organization(
        self,
        organization_id: int,
        *,
        include_inactive: bool = False,
    ) -> list[IamUserRecord]: ...

    def update_user(self, record: IamUserRecord) -> IamUserRecord | None: ...

    def touch_user_last_active(
        self,
        user_id: int,
        *,
        at: datetime | None = None,
    ) -> IamUserRecord | None: ...

    # --- Scoped User Roles ---
    def grant_user_role(self, record: IamUserRoleRecord) -> IamUserRoleRecord: ...

    def get_user_role_by_id(
        self,
        role_id: int,
        *,
        organization_id: int | None = None,
    ) -> IamUserRoleRecord | None: ...

    def list_active_user_roles(
        self,
        user_id: int,
        *,
        organization_id: int | None = None,
        as_of: datetime | None = None,
    ) -> list[IamUserRoleRecord]: ...

    def list_user_roles_for_organization(
        self,
        organization_id: int,
        *,
        include_revoked: bool = False,
    ) -> list[IamUserRoleRecord]: ...

    def revoke_user_role(
        self,
        role_id: int,
        *,
        organization_id: int | None = None,
        revocation_reason: str | None = None,
        revoked_at: datetime | None = None,
    ) -> IamUserRoleRecord | None: ...

    def revoke_all_user_roles(
        self,
        user_id: int,
        *,
        organization_id: int | None = None,
        revocation_reason: str | None = None,
        revoked_at: datetime | None = None,
    ) -> int: ...

    # --- Emergency Delegations (Break-Glass) ---
    def create_emergency_delegation(
        self,
        record: IamEmergencyDelegationRecord,
    ) -> IamEmergencyDelegationRecord: ...

    def get_emergency_delegation_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> IamEmergencyDelegationRecord | None: ...

    def list_emergency_delegations_by_grantor(
        self,
        grantor_user_id: int,
        *,
        organization_id: int | None = None,
    ) -> list[IamEmergencyDelegationRecord]: ...

    def list_emergency_delegations_by_delegate(
        self,
        *,
        organization_id: int | None = None,
        delegate_user_id: int | None = None,
        delegate_email: str | None = None,
    ) -> list[IamEmergencyDelegationRecord]: ...

    def update_emergency_delegation(
        self,
        record: IamEmergencyDelegationRecord,
        *,
        organization_id: int | None = None,
    ) -> IamEmergencyDelegationRecord | None: ...

    # --- Magic Links ---
    def create_magic_link(self, record: IamMagicLinkRecord) -> IamMagicLinkRecord: ...

    def get_magic_link_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> IamMagicLinkRecord | None: ...

    def get_magic_link_by_token_hash(self, token_hash: str) -> IamMagicLinkRecord | None: ...

    def list_magic_links_for_organization(
        self,
        organization_id: int,
        *,
        active_only: bool = True,
        as_of: datetime | None = None,
    ) -> list[IamMagicLinkRecord]: ...

    def list_magic_links_for_user(
        self,
        user_id: int,
        *,
        organization_id: int | None = None,
        active_only: bool = True,
        as_of: datetime | None = None,
    ) -> list[IamMagicLinkRecord]: ...

    def revoke_magic_link(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
        revoked_at: datetime | None = None,
    ) -> IamMagicLinkRecord | None: ...

    def revoke_magic_links_by_scope(
        self,
        organization_id: int,
        scope_type: str,
        scope_id: int | None = None,
        *,
        revoked_at: datetime | None = None,
    ) -> int: ...

    # --- Sessions ---
    def create_session(self, record: IamSessionRecord) -> IamSessionRecord: ...

    def get_session_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> IamSessionRecord | None: ...

    def get_session_by_token_hash(self, token_hash: str) -> IamSessionRecord | None: ...

    def list_sessions_for_user(
        self,
        user_id: int,
        *,
        organization_id: int | None = None,
        active_only: bool = True,
        as_of: datetime | None = None,
    ) -> list[IamSessionRecord]: ...

    def touch_session_last_seen(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
        at: datetime | None = None,
    ) -> IamSessionRecord | None: ...

    def update_session_active_role(
        self,
        public_uuid: str,
        active_role: str,
        *,
        organization_id: int | None = None,
        at: datetime | None = None,
    ) -> IamSessionRecord | None: ...

    def update_session_active_roles(
        self,
        public_uuid: str,
        active_roles: Sequence[str],
        *,
        organization_id: int | None = None,
        at: datetime | None = None,
    ) -> IamSessionRecord | None: ...

    def update_session_organization_and_role(
        self,
        public_uuid: str,
        target_organization_id: int,
        active_role: str,
        *,
        active_roles: Sequence[str] | None = None,
        organization_id: int | None = None,
        at: datetime | None = None,
    ) -> IamSessionRecord | None: ...

    def revoke_session(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
        revoked_at: datetime | None = None,
    ) -> IamSessionRecord | None: ...

    def revoke_all_sessions_for_user(
        self,
        user_id: int,
        *,
        organization_id: int | None = None,
        revoked_at: datetime | None = None,
    ) -> int: ...

    # --- Append-Only Audit Logs ---
    def append_audit_log(self, record: IamAuditLogRecord) -> IamAuditLogRecord: ...

    def list_audit_logs(
        self,
        organization_id: int,
        *,
        entity_type: str | None = None,
        entity_uuid: str | None = None,
        action: str | None = None,
        actor_user_id: int | None = None,
        entity_uuids: Sequence[str] | None = None,
        limit: int | None = 100,
    ) -> list[IamAuditLogRecord]: ...

    # --- Document Templates ---
    def get_document_template(
        self,
        organization_id: int,
        template_key: str,
        *,
        scope_type: str = "organization",
        scope_id: int | None = None,
        lang: str = "el",
    ) -> DocumentTemplateRecord | None: ...

    def upsert_document_template(
        self,
        record: DocumentTemplateRecord,
    ) -> DocumentTemplateRecord: ...

    def delete_document_template(
        self,
        organization_id: int,
        template_key: str,
        *,
        scope_type: str = "organization",
        scope_id: int | None = None,
        lang: str = "el",
    ) -> bool: ...

    def list_document_templates(
        self,
        organization_id: int,
        *,
        scope_type: str | None = None,
        scope_id: int | None = None,
    ) -> list[DocumentTemplateRecord]: ...
