"""SQLAlchemy 2.0 repository adapter implementing ``IAMRepositoryPort``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.db.models.building import utcnow
from app.db.models.iam import (
    IamAuditLog,
    IamEmergencyDelegation,
    IamMagicLink,
    IamOrganization,
    IamSession,
    IamUser,
    IamUserRole,
)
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
from app.repositories._iam_mappers import (
    AUDIT_LOG_FIELDS,
    EMERGENCY_DELEGATION_FIELDS,
    MAGIC_LINK_FIELDS,
    ORGANIZATION_FIELDS,
    SESSION_FIELDS,
    USER_FIELDS,
    USER_ROLE_FIELDS,
    copy_optional_json_dict,
    normalize_email,
    to_audit_log_record,
    to_emergency_delegation_record,
    to_magic_link_record,
    to_organization_record,
    to_session_record,
    to_user_record,
    to_user_role_record,
)
from app.repositories._iam_templates import (
    delete_document_template_impl,
    get_document_template_impl,
    list_document_templates_impl,
    upsert_document_template_impl,
)
from app.repositories.base import BaseRepository, extract_fields


def _assign_user_fields(orm: IamUser, record: IamUserRecord) -> None:
    orm.email = normalize_email(record.email)
    orm.webauthn_json = copy_json_dict(record.webauthn_json)
    orm.ui_preferences_json = copy_json_dict(record.ui_preferences_json)
    if record.emergency_delegate_email is not None:
        orm.emergency_delegate_email = normalize_email(record.emergency_delegate_email)


class SQLAlchemyIAMRepository(BaseRepository[IamOrganization]):
    """SQLAlchemy 2.0 adapter satisfying ``IAMRepositoryPort`` with immutable domain outputs."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, IamOrganization)

    # --- Organizations ---

    def create_organization(self, record: IamOrganizationRecord) -> IamOrganizationRecord:
        kwargs = extract_fields(record, ORGANIZATION_FIELDS)
        kwargs["public_uuid"] = record.public_uuid
        orm = IamOrganization(**kwargs)
        self.session.add(orm)
        self.session.flush()
        return to_organization_record(orm)

    def get_organization_by_id(self, organization_id: int) -> IamOrganizationRecord | None:
        return self._get_record(IamOrganization, to_organization_record, entity_id=organization_id)

    def lock_active_organization(self, organization_id: int) -> bool:
        """Serialize changes for an active organization in the caller's transaction."""
        locked = self.session.execute(
            update(IamOrganization)
            .where(IamOrganization.id == organization_id, IamOrganization.is_active.is_(True))
            .values(updated_at=IamOrganization.updated_at)
        )
        return locked.rowcount == 1

    def get_organization_by_uuid(self, public_uuid: str) -> IamOrganizationRecord | None:
        return self._get_record(IamOrganization, to_organization_record, public_uuid=public_uuid)

    def list_organizations(self, *, active_only: bool = True) -> list[IamOrganizationRecord]:
        criteria = (IamOrganization.is_active.is_(True),) if active_only else ()
        return self._list_records(IamOrganization, to_organization_record, *criteria)

    def update_organization(self, record: IamOrganizationRecord) -> IamOrganizationRecord | None:
        return self._update_entity(IamOrganization, record, ORGANIZATION_FIELDS, to_organization_record)

    # --- Users ---

    def count_users(self) -> int:
        stmt = select(func.count()).select_from(IamUser)
        return int(self.session.scalar(stmt) or 0)

    def count_users_for_organization(self, organization_id: int) -> int:
        stmt = (
            select(func.count(func.distinct(IamUserRole.user_id)))
            .where(IamUserRole.organization_id == organization_id)
        )
        return int(self.session.scalar(stmt) or 0)

    def create_user(self, record: IamUserRecord) -> IamUserRecord:
        kwargs = extract_fields(record, USER_FIELDS)
        kwargs["public_uuid"] = record.public_uuid
        kwargs["email"] = normalize_email(record.email)
        if record.emergency_delegate_email is not None:
            kwargs["emergency_delegate_email"] = normalize_email(record.emergency_delegate_email)
        kwargs["webauthn_json"] = copy_json_dict(record.webauthn_json)
        kwargs["ui_preferences_json"] = copy_json_dict(record.ui_preferences_json)
        orm = IamUser(**kwargs)
        self.session.add(orm)
        self.session.flush()
        return to_user_record(orm)

    def get_user_by_id(self, user_id: int) -> IamUserRecord | None:
        return self._get_record(IamUser, to_user_record, entity_id=user_id)

    def get_user_by_uuid(self, public_uuid: str) -> IamUserRecord | None:
        return self._get_record(IamUser, to_user_record, public_uuid=public_uuid)

    def get_user_by_email(self, email: str) -> IamUserRecord | None:
        stmt = self.select(IamUser).where(func.lower(IamUser.email) == normalize_email(email))
        orm = self.session.scalar(stmt)
        return None if orm is None else to_user_record(orm)

    def list_users_for_organization(
        self,
        organization_id: int,
        *,
        include_inactive: bool = False,
    ) -> list[IamUserRecord]:
        org_user_ids = select(IamUserRole.user_id).where(IamUserRole.organization_id == organization_id)
        stmt = select(IamUser).where(IamUser.id.in_(org_user_ids))
        if not include_inactive:
            stmt = stmt.where(IamUser.is_active.is_(True))
        stmt = stmt.order_by(IamUser.id.asc())
        return [to_user_record(orm) for orm in self.session.scalars(stmt).all()]

    def update_user(self, record: IamUserRecord) -> IamUserRecord | None:
        return self._update_entity(
            IamUser, record, USER_FIELDS, to_user_record, extra_assign=_assign_user_fields
        )

    def touch_user_last_active(self, user_id: int, *, at: datetime | None = None) -> IamUserRecord | None:
        orm = self._get_orm(IamUser, entity_id=user_id)
        if orm is None:
            return None
        orm.last_active_at = utcnow() if at is None else at
        self.session.flush()
        return to_user_record(orm)

    # --- Scoped User Roles ---

    def grant_user_role(self, record: IamUserRoleRecord) -> IamUserRoleRecord:
        kwargs = extract_fields(record, USER_ROLE_FIELDS)
        kwargs["organization_id"] = record.organization_id
        orm = IamUserRole(**kwargs)
        self.session.add(orm)
        self.session.flush()
        return to_user_role_record(orm)

    def get_user_role_by_id(
        self, role_id: int, *, organization_id: int | None = None
    ) -> IamUserRoleRecord | None:
        return self._get_record(IamUserRole, to_user_role_record, entity_id=role_id, organization_id=organization_id)

    def list_active_user_roles(
        self,
        user_id: int,
        *,
        organization_id: int | None = None,
        as_of: datetime | None = None,
    ) -> list[IamUserRoleRecord]:
        ref_time = utcnow() if as_of is None else as_of
        return self._list_records(
            IamUserRole,
            to_user_role_record,
            IamUserRole.user_id == user_id,
            IamUserRole.revoked_at.is_(None),
            or_(IamUserRole.expires_at.is_(None), IamUserRole.expires_at > ref_time),
            organization_id=organization_id,
        )

    def list_user_roles_for_organization(
        self, organization_id: int, *, include_revoked: bool = False
    ) -> list[IamUserRoleRecord]:
        criteria: tuple[Any, ...] = () if include_revoked else (IamUserRole.revoked_at.is_(None),)
        return self._list_records(IamUserRole, to_user_role_record, *criteria, organization_id=organization_id)

    def revoke_user_role(
        self,
        role_id: int,
        *,
        organization_id: int | None = None,
        revocation_reason: str | None = None,
        revoked_at: datetime | None = None,
    ) -> IamUserRoleRecord | None:
        orm = self._get_orm(IamUserRole, entity_id=role_id, organization_id=organization_id)
        if orm is None:
            return None
        if orm.revoked_at is None:
            orm.revoked_at = utcnow() if revoked_at is None else revoked_at
        if revocation_reason is not None:
            orm.revocation_reason = revocation_reason
        self.session.flush()
        return to_user_role_record(orm)

    def revoke_all_user_roles(
        self,
        user_id: int,
        *,
        organization_id: int | None = None,
        revocation_reason: str | None = None,
        revoked_at: datetime | None = None,
    ) -> int:
        ts = utcnow() if revoked_at is None else revoked_at
        values: dict[str, Any] = {"revoked_at": ts}
        if revocation_reason is not None:
            values["revocation_reason"] = revocation_reason
        stmt = (
            update(IamUserRole)
            .where(IamUserRole.user_id == user_id, IamUserRole.revoked_at.is_(None))
            .values(**values)
        )
        if organization_id is not None:
            stmt = stmt.where(IamUserRole.organization_id == organization_id)
        result = self.session.execute(stmt)
        self.session.flush()
        return int(result.rowcount or 0)

    # --- Emergency Delegations (Break-Glass) ---

    def create_emergency_delegation(
        self, record: IamEmergencyDelegationRecord
    ) -> IamEmergencyDelegationRecord:
        return self._create_entity(
            IamEmergencyDelegation,
            record,
            EMERGENCY_DELEGATION_FIELDS,
            to_emergency_delegation_record,
            extra_kwargs={"delegate_email": normalize_email(record.delegate_email)},
        )

    def get_emergency_delegation_by_uuid(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> IamEmergencyDelegationRecord | None:
        return self._get_record(
            IamEmergencyDelegation, to_emergency_delegation_record, public_uuid=public_uuid, organization_id=organization_id
        )

    def list_emergency_delegations_by_grantor(
        self, grantor_user_id: int, *, organization_id: int | None = None
    ) -> list[IamEmergencyDelegationRecord]:
        return self._list_records(
            IamEmergencyDelegation,
            to_emergency_delegation_record,
            IamEmergencyDelegation.grantor_user_id == grantor_user_id,
            organization_id=organization_id,
        )

    def list_emergency_delegations_by_delegate(
        self,
        *,
        organization_id: int | None = None,
        delegate_user_id: int | None = None,
        delegate_email: str | None = None,
    ) -> list[IamEmergencyDelegationRecord]:
        filters = []
        if delegate_user_id is not None:
            filters.append(IamEmergencyDelegation.delegate_user_id == delegate_user_id)
        if delegate_email is not None:
            filters.append(func.lower(IamEmergencyDelegation.delegate_email) == normalize_email(delegate_email))
        if not filters:
            return []
        criterion = filters[0] if len(filters) == 1 else or_(*filters)
        return self._list_records(
            IamEmergencyDelegation, to_emergency_delegation_record, criterion, organization_id=organization_id
        )

    def update_emergency_delegation(
        self, record: IamEmergencyDelegationRecord, *, organization_id: int | None = None
    ) -> IamEmergencyDelegationRecord | None:
        return self._update_entity(
            IamEmergencyDelegation,
            record,
            EMERGENCY_DELEGATION_FIELDS,
            to_emergency_delegation_record,
            organization_id=organization_id,
            extra_assign=lambda orm, rec: setattr(orm, "delegate_email", normalize_email(rec.delegate_email)),
        )

    # --- Magic Links ---

    def create_magic_link(self, record: IamMagicLinkRecord) -> IamMagicLinkRecord:
        return self._create_entity(
            IamMagicLink,
            record,
            MAGIC_LINK_FIELDS,
            to_magic_link_record,
            extra_kwargs={"permissions_json": copy_json_dict(record.permissions_json)},
        )

    def get_magic_link_by_uuid(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> IamMagicLinkRecord | None:
        return self._get_record(IamMagicLink, to_magic_link_record, public_uuid=public_uuid, organization_id=organization_id)

    def get_magic_link_by_token_hash(self, token_hash: str) -> IamMagicLinkRecord | None:
        orm = self.session.scalar(self.select(IamMagicLink).where(IamMagicLink.token_hash == token_hash))
        return None if orm is None else to_magic_link_record(orm)

    def list_magic_links_for_organization(
        self,
        organization_id: int,
        *,
        active_only: bool = True,
        as_of: datetime | None = None,
    ) -> list[IamMagicLinkRecord]:
        criteria: tuple[Any, ...] = ()
        if active_only:
            ref_time = utcnow() if as_of is None else as_of
            criteria = (IamMagicLink.revoked_at.is_(None), IamMagicLink.expires_at > ref_time)
        return self._list_records(IamMagicLink, to_magic_link_record, *criteria, organization_id=organization_id)

    def list_magic_links_for_user(
        self,
        user_id: int,
        *,
        organization_id: int | None = None,
        active_only: bool = True,
        as_of: datetime | None = None,
    ) -> list[IamMagicLinkRecord]:
        criteria: list[Any] = [IamMagicLink.user_id == user_id]
        if active_only:
            ref_time = utcnow() if as_of is None else as_of
            criteria.extend([IamMagicLink.revoked_at.is_(None), IamMagicLink.expires_at > ref_time])
        return self._list_records(IamMagicLink, to_magic_link_record, *criteria, organization_id=organization_id)

    def revoke_magic_link(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
        revoked_at: datetime | None = None,
    ) -> IamMagicLinkRecord | None:
        orm = self._get_orm(IamMagicLink, public_uuid=public_uuid, organization_id=organization_id)
        if orm is None:
            return None
        if orm.revoked_at is None:
            orm.revoked_at = utcnow() if revoked_at is None else revoked_at
        self.session.flush()
        return to_magic_link_record(orm)

    def revoke_magic_links_by_scope(
        self,
        organization_id: int,
        scope_type: str,
        scope_id: int | None = None,
        *,
        revoked_at: datetime | None = None,
    ) -> int:
        ts = utcnow() if revoked_at is None else revoked_at
        stmt = (
            update(IamMagicLink)
            .where(
                IamMagicLink.organization_id == organization_id,
                IamMagicLink.scope_type == scope_type,
                IamMagicLink.revoked_at.is_(None),
            )
            .values(revoked_at=ts)
        )
        stmt = stmt.where(IamMagicLink.scope_id.is_(None) if scope_id is None else IamMagicLink.scope_id == scope_id)
        result = self.session.execute(stmt)
        self.session.flush()
        return int(result.rowcount or 0)

    # --- Sessions ---

    def create_session(self, record: IamSessionRecord) -> IamSessionRecord:
        return self._create_entity(
            IamSession,
            record,
            SESSION_FIELDS,
            to_session_record,
            extra_kwargs={"active_roles_json": list(record.active_roles)},
        )

    def get_session_by_uuid(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> IamSessionRecord | None:
        return self._get_record(IamSession, to_session_record, public_uuid=public_uuid, organization_id=organization_id)

    def get_session_by_token_hash(self, token_hash: str) -> IamSessionRecord | None:
        orm = self.session.scalar(self.select(IamSession).where(IamSession.token_hash == token_hash))
        return None if orm is None else to_session_record(orm)

    def list_sessions_for_user(
        self,
        user_id: int,
        *,
        organization_id: int | None = None,
        active_only: bool = True,
        as_of: datetime | None = None,
    ) -> list[IamSessionRecord]:
        criteria: list[Any] = [IamSession.user_id == user_id]
        if active_only:
            ref_time = utcnow() if as_of is None else as_of
            criteria.extend([IamSession.revoked_at.is_(None), IamSession.expires_at > ref_time])
        return self._list_records(IamSession, to_session_record, *criteria, organization_id=organization_id)

    def touch_session_last_seen(
        self, public_uuid: str, *, organization_id: int | None = None, at: datetime | None = None
    ) -> IamSessionRecord | None:
        orm = self._get_orm(IamSession, public_uuid=public_uuid, organization_id=organization_id)
        if orm is None:
            return None
        orm.last_seen_at = utcnow() if at is None else at
        self.session.flush()
        return to_session_record(orm)

    def update_session_active_role(
        self,
        public_uuid: str,
        active_role: str,
        *,
        organization_id: int | None = None,
        at: datetime | None = None,
    ) -> IamSessionRecord | None:
        normalized_role = active_role.strip()
        if not normalized_role:
            raise ValueError("active_role must not be empty")
        orm = self._get_orm(IamSession, public_uuid=public_uuid, organization_id=organization_id)
        if orm is None:
            return None
        orm.active_role = normalized_role
        orm.active_roles_json = [normalized_role]
        orm.last_seen_at = utcnow() if at is None else at
        self.session.flush()
        return to_session_record(orm)

    def update_session_active_roles(
        self,
        public_uuid: str,
        active_roles: Sequence[str],
        *,
        organization_id: int | None = None,
        at: datetime | None = None,
    ) -> IamSessionRecord | None:
        normalized_roles: list[str] = []
        for raw_role in active_roles:
            role = raw_role.strip()
            if not role:
                raise ValueError("active_roles items must not be empty")
            if role not in normalized_roles:
                normalized_roles.append(role)
        if not normalized_roles:
            raise ValueError("active_roles must not be empty")
        ref_time = utcnow() if at is None else at
        orm = self._get_orm(IamSession, public_uuid=public_uuid, organization_id=organization_id)
        if orm is None or orm.revoked_at is not None or orm.expires_at <= ref_time:
            return None
        orm.active_role = normalized_roles[0]
        orm.active_roles_json = normalized_roles
        orm.last_seen_at = ref_time
        self.session.flush()
        return to_session_record(orm)

    def update_session_organization_and_role(
        self,
        public_uuid: str,
        target_organization_id: int,
        active_role: str,
        *,
        active_roles: Sequence[str] | None = None,
        organization_id: int | None = None,
        at: datetime | None = None,
    ) -> IamSessionRecord | None:
        normalized_role = active_role.strip()
        if not normalized_role:
            raise ValueError("active_role must not be empty")
        normalized_roles: list[str] = [normalized_role]
        if active_roles is not None:
            for raw_role in active_roles:
                role = raw_role.strip()
                if not role:
                    raise ValueError("active_roles items must not be empty")
                if role not in normalized_roles:
                    normalized_roles.append(role)
        ref_time = utcnow() if at is None else at
        orm = self._get_orm(IamSession, public_uuid=public_uuid, organization_id=organization_id)
        if orm is None or orm.revoked_at is not None or orm.expires_at <= ref_time:
            return None
        orm.organization_id = target_organization_id
        orm.active_role = normalized_roles[0]
        orm.active_roles_json = normalized_roles
        orm.last_seen_at = ref_time
        self.session.flush()
        return to_session_record(orm)

    def revoke_session(
        self, public_uuid: str, *, organization_id: int | None = None, revoked_at: datetime | None = None
    ) -> IamSessionRecord | None:
        orm = self._get_orm(IamSession, public_uuid=public_uuid, organization_id=organization_id)
        if orm is None:
            return None
        if orm.revoked_at is None:
            orm.revoked_at = utcnow() if revoked_at is None else revoked_at
        self.session.flush()
        return to_session_record(orm)

    def revoke_all_sessions_for_user(
        self, user_id: int, *, organization_id: int | None = None, revoked_at: datetime | None = None
    ) -> int:
        ts = utcnow() if revoked_at is None else revoked_at
        stmt = update(IamSession).where(IamSession.user_id == user_id, IamSession.revoked_at.is_(None)).values(revoked_at=ts)
        if organization_id is not None:
            stmt = stmt.where(IamSession.organization_id == organization_id)
        result = self.session.execute(stmt)
        self.session.flush()
        return int(result.rowcount or 0)

    # --- Append-Only Audit Logs ---

    def append_audit_log(self, record: IamAuditLogRecord) -> IamAuditLogRecord:
        kwargs = extract_fields(record, AUDIT_LOG_FIELDS)
        kwargs["organization_id"] = record.organization_id
        kwargs["old_value_json"] = copy_optional_json_dict(record.old_value_json)
        kwargs["new_value_json"] = copy_optional_json_dict(record.new_value_json)
        if record.created_at is not None:
            kwargs["created_at"] = record.created_at
        orm = IamAuditLog(**kwargs)
        self.session.add(orm)
        self.session.flush()
        return to_audit_log_record(orm)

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
    ) -> list[IamAuditLogRecord]:
        if limit is not None and limit < 0:
            raise ValueError("limit must be non-negative")
        stmt = self.select(IamAuditLog, organization_id=organization_id)
        if entity_type is not None:
            stmt = stmt.where(IamAuditLog.entity_type == entity_type)
        if entity_uuid is not None:
            stmt = stmt.where(IamAuditLog.entity_uuid == entity_uuid)
        if entity_uuids is not None:
            stmt = stmt.where(IamAuditLog.entity_uuid.in_(entity_uuids))
        if action is not None:
            stmt = stmt.where(IamAuditLog.action == action)
        if actor_user_id is not None:
            stmt = stmt.where(IamAuditLog.actor_user_id == actor_user_id)
        stmt = stmt.order_by(IamAuditLog.created_at.desc(), IamAuditLog.id.desc()).limit(limit)
        return [to_audit_log_record(orm) for orm in self.session.scalars(stmt).all()]

    # --- Document Templates ---

    def get_document_template(
        self,
        organization_id: int,
        template_key: str,
        *,
        scope_type: str = "organization",
        scope_id: int | None = None,
        lang: str = "el",
    ) -> DocumentTemplateRecord | None:
        return get_document_template_impl(
            self.session, organization_id, template_key, scope_type=scope_type, scope_id=scope_id, lang=lang
        )

    def upsert_document_template(self, record: DocumentTemplateRecord) -> DocumentTemplateRecord:
        return upsert_document_template_impl(self.session, record)

    def delete_document_template(
        self,
        organization_id: int,
        template_key: str,
        *,
        scope_type: str = "organization",
        scope_id: int | None = None,
        lang: str = "el",
    ) -> bool:
        return delete_document_template_impl(
            self.session, organization_id, template_key, scope_type=scope_type, scope_id=scope_id, lang=lang
        )

    def list_document_templates(
        self,
        organization_id: int,
        *,
        scope_type: str | None = None,
        scope_id: int | None = None,
    ) -> list[DocumentTemplateRecord]:
        return list_document_templates_impl(self.session, organization_id, scope_type=scope_type, scope_id=scope_id)
