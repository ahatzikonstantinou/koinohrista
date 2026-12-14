"""Break-Glass emergency delegation state machine service."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from app.domain.iam import (
    IamAuditLogRecord,
    IamEmergencyDelegationRecord,
    IamOrganizationRecord,
    IamUserRecord,
)
from app.iam._auth_helpers import ensure_utc, utcnow
from app.iam.interfaces import EmergencyDelegationError
from app.repositories.iam_interfaces import IAMRepositoryPort

VALID_SCOPE_TYPES: frozenset[str] = frozenset({"organization", "building", "unit", "lease"})
ALLOWED_DELEGATION_TRANSITIONS: dict[str, frozenset[str]] = {
    "inactive": frozenset({"pending_grace", "revoked", "expired"}),
    "pending_grace": frozenset({"active", "revoked", "expired"}),
    "active": frozenset({"revoked", "expired"}),
    "revoked": frozenset(),
    "expired": frozenset(),
}
DEFAULT_EMERGENCY_GRACE_DAYS = 7


class BreakGlassService:
    """Manages Break-Glass emergency delegation configuration and state transitions."""

    def __init__(self, repo: IAMRepositoryPort) -> None:
        self._repo = repo

    def create_delegation(
        self,
        *,
        organization_uuid: str,
        grantor_user_uuid: str,
        delegate_email: str,
        scope_type: str = "organization",
        scope_id: int | None = None,
        inactivity_threshold_days: int | None = None,
    ) -> IamEmergencyDelegationRecord:
        """Register an inactive Break-Glass emergency delegation for a grantor."""
        if scope_type not in VALID_SCOPE_TYPES:
            raise EmergencyDelegationError(f"Invalid scope_type: {scope_type!r}")

        org = self._repo.get_organization_by_uuid(organization_uuid)
        if org is None or org.id is None or not org.is_active:
            raise EmergencyDelegationError("Organization not found or inactive.")

        grantor = self._repo.get_user_by_uuid(grantor_user_uuid)
        if grantor is None or grantor.id is None or not grantor.is_active:
            raise EmergencyDelegationError("Grantor user not found or inactive.")

        normalized_delegate = delegate_email.strip().lower()
        if not normalized_delegate:
            raise EmergencyDelegationError("delegate_email must not be empty.")
        if normalized_delegate == grantor.email.strip().lower():
            raise EmergencyDelegationError("Grantor cannot designate themselves as emergency delegate.")

        threshold_days = (
            grantor.emergency_inactivity_days
            if inactivity_threshold_days is None
            else inactivity_threshold_days
        )
        if threshold_days <= 0:
            raise EmergencyDelegationError("inactivity_threshold_days must be positive.")

        delegate_user = self._repo.get_user_by_email(normalized_delegate)
        return self._repo.create_emergency_delegation(
            IamEmergencyDelegationRecord(
                organization_id=org.id,
                grantor_user_id=grantor.id,
                delegate_email=normalized_delegate,
                delegate_user_id=delegate_user.id if delegate_user is not None else None,
                scope_type=scope_type,
                scope_id=scope_id,
                status="inactive",
                inactivity_threshold_days=threshold_days,
            )
        )

    def trigger_delegation(
        self,
        delegation_uuid: str,
        *,
        organization_uuid: str,
        grace_period_days: int = DEFAULT_EMERGENCY_GRACE_DAYS,
        grace_ends_at: datetime | None = None,
        as_of: datetime | None = None,
        actor_user_uuid: str | None = None,
        ip_address: str | None = None,
    ) -> IamEmergencyDelegationRecord:
        """Transition ``inactive -> pending_grace`` after verifying grantor inactivity threshold."""
        org, delegation = self._require_for_transition(delegation_uuid, organization_uuid, "pending_grace")
        actor_user_id = self._resolve_actor_user_id(actor_user_uuid)
        grantor = self._repo.get_user_by_id(delegation.grantor_user_id)
        if grantor is None or not grantor.is_active:
            raise EmergencyDelegationError("Grantor user not found or inactive.")

        now = ensure_utc(as_of or utcnow())
        ref_activity = grantor.last_active_at or grantor.created_at
        if ref_activity is None:
            raise EmergencyDelegationError("Cannot verify grantor inactivity without activity timestamp.")
        if (now - ensure_utc(ref_activity)) < timedelta(days=delegation.inactivity_threshold_days):
            raise EmergencyDelegationError("Grantor inactivity threshold has not been reached.")

        if grace_ends_at is None:
            if grace_period_days <= 0:
                raise EmergencyDelegationError("grace_period_days must be positive.")
            effective_grace_end = now + timedelta(days=grace_period_days)
        else:
            effective_grace_end = ensure_utc(grace_ends_at)
            if effective_grace_end <= now:
                raise EmergencyDelegationError("grace_ends_at must be strictly after trigger time.")

        assert org.id is not None
        updated = self._repo.update_emergency_delegation(
            replace(
                delegation,
                status="pending_grace",
                triggered_at=now,
                grace_ends_at=effective_grace_end,
            ),
            organization_id=org.id,
        )
        assert updated is not None
        self._append_transition_audit_log(
            organization_id=org.id,
            actor_user_id=actor_user_id,
            ip_address=ip_address,
            action="break_glass_triggered",
            previous=delegation,
            updated=updated,
            occurred_at=now,
        )
        return updated

    def activate_delegation(
        self,
        delegation_uuid: str,
        *,
        organization_uuid: str,
        as_of: datetime | None = None,
        actor_user_uuid: str | None = None,
        ip_address: str | None = None,
    ) -> IamEmergencyDelegationRecord:
        """Transition ``pending_grace -> active`` once grace_ends_at has elapsed without grantor activity."""
        org, delegation = self._require_for_transition(delegation_uuid, organization_uuid, "active")
        actor_user_id = self._resolve_actor_user_id(actor_user_uuid)
        now = ensure_utc(as_of or utcnow())
        if delegation.grace_ends_at is None or now < ensure_utc(delegation.grace_ends_at):
            raise EmergencyDelegationError("Grace period has not elapsed yet.")

        grantor = self._repo.get_user_by_id(delegation.grantor_user_id)
        if (
            grantor is not None
            and grantor.last_active_at is not None
            and delegation.triggered_at is not None
            and ensure_utc(grantor.last_active_at) > ensure_utc(delegation.triggered_at)
        ):
            raise EmergencyDelegationError("Grantor recorded activity during the grace period.")

        delegate_user_id = delegation.delegate_user_id
        delegate_user = (
            self._repo.get_user_by_id(delegate_user_id)
            if delegate_user_id is not None
            else self._repo.get_user_by_email(delegation.delegate_email)
        )
        if delegate_user is not None:
            if not delegate_user.is_active:
                raise EmergencyDelegationError("Delegate user account is inactive.")
            delegate_user_id = delegate_user.id

        assert org.id is not None
        updated = self._repo.update_emergency_delegation(
            replace(
                delegation,
                status="active",
                delegate_user_id=delegate_user_id,
                activated_at=now,
            ),
            organization_id=org.id,
        )
        assert updated is not None
        self._append_transition_audit_log(
            organization_id=org.id,
            actor_user_id=actor_user_id,
            ip_address=ip_address,
            action="break_glass_activated",
            previous=delegation,
            updated=updated,
            occurred_at=now,
        )
        return updated

    def revoke_delegation(
        self,
        delegation_uuid: str,
        *,
        organization_uuid: str,
        reason: str | None = None,
        as_of: datetime | None = None,
        actor_user_uuid: str | None = None,
        ip_address: str | None = None,
    ) -> IamEmergencyDelegationRecord:
        """Transition ``inactive | pending_grace | active -> revoked``."""
        org, delegation = self._require_for_transition(delegation_uuid, organization_uuid, "revoked")
        actor_user_id = self._resolve_actor_user_id(actor_user_uuid)
        now = ensure_utc(as_of or utcnow())
        assert org.id is not None
        updated = self._repo.update_emergency_delegation(
            replace(delegation, status="revoked", revoked_at=now, revocation_reason=reason),
            organization_id=org.id,
        )
        assert updated is not None
        self._append_transition_audit_log(
            organization_id=org.id,
            actor_user_id=actor_user_id,
            ip_address=ip_address,
            action="break_glass_revoked",
            previous=delegation,
            updated=updated,
            occurred_at=now,
        )
        return updated

    def expire_delegation(
        self,
        delegation_uuid: str,
        *,
        organization_uuid: str,
        as_of: datetime | None = None,
        actor_user_uuid: str | None = None,
        ip_address: str | None = None,
    ) -> IamEmergencyDelegationRecord:
        """Transition ``inactive | pending_grace | active -> expired``."""
        org, delegation = self._require_for_transition(delegation_uuid, organization_uuid, "expired")
        actor_user_id = self._resolve_actor_user_id(actor_user_uuid)
        now = ensure_utc(as_of or utcnow())
        assert org.id is not None
        updated = self._repo.update_emergency_delegation(
            replace(delegation, status="expired"),
            organization_id=org.id,
        )
        assert updated is not None
        self._append_transition_audit_log(
            organization_id=org.id,
            actor_user_id=actor_user_id,
            ip_address=ip_address,
            action="break_glass_expired",
            previous=delegation,
            updated=updated,
            occurred_at=now,
        )
        return updated

    def active_delegations_for_user(
        self,
        user: IamUserRecord,
        *,
        organization_id: int | None = None,
    ) -> list[IamEmergencyDelegationRecord]:
        """List all currently active emergency delegations where user is the delegate."""
        delegations = self._repo.list_emergency_delegations_by_delegate(
            organization_id=organization_id,
            delegate_user_id=user.id,
            delegate_email=user.email,
        )
        return [d for d in delegations if d.status == "active"]

    def _resolve_actor_user_id(self, actor_user_uuid: str | None) -> int | None:
        if actor_user_uuid is None:
            return None
        stripped = actor_user_uuid.strip()
        if not stripped:
            raise EmergencyDelegationError("Actor user not found or inactive.")
        actor = self._repo.get_user_by_uuid(stripped)
        if actor is None or actor.id is None or not actor.is_active:
            raise EmergencyDelegationError("Actor user not found or inactive.")
        return actor.id

    def _append_transition_audit_log(
        self,
        *,
        organization_id: int,
        actor_user_id: int | None,
        ip_address: str | None,
        action: str,
        previous: IamEmergencyDelegationRecord,
        updated: IamEmergencyDelegationRecord,
        occurred_at: datetime,
    ) -> None:
        normalized_ip = ip_address.strip() if isinstance(ip_address, str) and ip_address.strip() else None
        self._repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=organization_id,
                actor_user_id=actor_user_id,
                actor_magic_link_id=None,
                ip_address=normalized_ip,
                action=action,
                entity_type="emergency_delegation",
                entity_uuid=updated.public_uuid,
                old_value_json=_delegation_snapshot(previous),
                new_value_json=_delegation_snapshot(updated),
                created_at=occurred_at,
            )
        )

    def _require_for_transition(
        self,
        delegation_uuid: str,
        organization_uuid: str,
        target_status: str,
    ) -> tuple[IamOrganizationRecord, IamEmergencyDelegationRecord]:
        org = self._repo.get_organization_by_uuid(organization_uuid)
        if org is None or org.id is None or not org.is_active:
            raise EmergencyDelegationError("Organization not found or inactive.")
        delegation = self._repo.get_emergency_delegation_by_uuid(
            delegation_uuid,
            organization_id=org.id,
        )
        if delegation is None:
            raise EmergencyDelegationError("Emergency delegation not found.")
        allowed = ALLOWED_DELEGATION_TRANSITIONS.get(delegation.status, frozenset())
        if target_status not in allowed:
            raise EmergencyDelegationError(
                f"Invalid Break-Glass transition: {delegation.status!r} -> {target_status!r}"
            )
        return org, delegation


def _delegation_snapshot(delegation: IamEmergencyDelegationRecord) -> dict[str, Any]:
    return {
        "status": delegation.status,
        "scope_type": delegation.scope_type,
        "scope_id": delegation.scope_id,
        "grantor_user_id": delegation.grantor_user_id,
        "delegate_user_id": delegation.delegate_user_id,
        "delegate_email": delegation.delegate_email,
        "triggered_at": delegation.triggered_at.isoformat() if delegation.triggered_at is not None else None,
        "grace_ends_at": delegation.grace_ends_at.isoformat() if delegation.grace_ends_at is not None else None,
        "activated_at": delegation.activated_at.isoformat() if delegation.activated_at is not None else None,
        "revoked_at": delegation.revoked_at.isoformat() if delegation.revoked_at is not None else None,
        "revocation_reason": delegation.revocation_reason,
    }
