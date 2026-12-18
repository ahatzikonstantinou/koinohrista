"""Helper mixin, exceptions, and view dataclasses for LeaseService."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.domain.building import ApartmentRecord, BuildingRecord, LeasePayerRecord, LeaseRecord
from app.domain.iam import IamAuditLogRecord
from app.engines._common import EngineValidationError, quantize_money, to_decimal
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.services._property_auth import (
    authorize_silo,
    ensure_utc,
    normalize_uuid_or_404,
    resolve_org_and_user,
)
from app.services._property_helpers import UNSET

_ZERO_MONEY = Decimal("0.00")
_MAX_PCT = Decimal("100.00")
_VALID_PAYER_ROLES: frozenset[str] = frozenset({"primary_tenant", "roommate", "guarantor", "third_party"})
_VALID_CHARGE_CATEGORIES: frozenset[str] = frozenset({"all", "rent", "common_charges", "heating", "utilities"})
_VALID_SPLIT_TYPES: frozenset[str] = frozenset({"percentage", "fixed_amount"})



class LeaseError(Exception):
    """Base application error for leases and lease payers."""

    http_status: int = 400
    error_key: str = "errors.lease_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class LeaseValidationError(LeaseError):
    """Raised when lease or payer inputs violate domain invariants (HTTP 422)."""

    http_status: int = 422
    error_key: str = "errors.lease_validation_failed"


class LeaseConflictError(LeaseError):
    """Raised on overlapping active leases or invalid state transitions (HTTP 409)."""

    http_status: int = 409
    error_key: str = "errors.lease_conflict"


@dataclass(frozen=True, slots=True)
class LeasePayerView:
    """LeasePayer projection with parent lease public UUID."""

    payer: LeasePayerRecord
    lease_uuid: str


@dataclass(frozen=True, slots=True)
class LeaseView:
    """Lease projection with apartment/building UUIDs and active payers."""

    lease: LeaseRecord
    apartment_uuid: str
    apartment_name: str
    building_uuid: str
    status: str
    payers: tuple[LeasePayerView, ...] = ()



class _LeaseServiceHelpersMixin:
    @staticmethod
    def _clean_opt(value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @staticmethod
    @staticmethod
    def _to_dec(value: Any, *, field_name: str) -> Decimal:
        try:
            return to_decimal(value, field_name=field_name)
        except EngineValidationError as exc:
            raise LeaseValidationError(str(exc)) from exc

    @staticmethod
    @staticmethod
    def _derive_status(lease: LeaseRecord, *, today: date) -> str:
        if not lease.is_active:
            return "terminated"
        if lease.end_date is not None and lease.end_date < today:
            return "expired"
        return "active"

    @staticmethod
    @staticmethod
    def _dates_overlap(s1: date, e1: date | None, s2: date, e2: date | None) -> bool:
        end1 = e1 or date.max
        end2 = e2 or date.max
        return s1 <= end2 and s2 <= end1

    def _check_active_overlap(
        self,
        *,
        org_id: int,
        apartment_id: int,
        start_date: date,
        end_date: date | None,
        exclude_lease_id: int | None = None,
    ) -> None:
        for other in self._building_repo.list_leases_for_apartment(apartment_id, organization_id=org_id):
            if not other.is_active:
                continue
            if exclude_lease_id is not None and other.id == exclude_lease_id:
                continue
            if self._dates_overlap(start_date, end_date, other.start_date, other.end_date):
                raise LeaseConflictError("Apartment already has an overlapping active lease.")

    def _validate_payer_fields(
        self,
        *,
        full_name: str,
        payer_role: str,
        charge_category: str,
        split_type: str,
        split_value: Any,
        grace_days: int,
    ) -> tuple[str, Decimal, int]:
        cleaned_name = full_name.strip()
        if not cleaned_name:
            raise LeaseValidationError("Payer full_name cannot be empty.")
        if payer_role not in _VALID_PAYER_ROLES:
            raise LeaseValidationError(f"Unsupported payer_role {payer_role!r}.")
        if charge_category not in _VALID_CHARGE_CATEGORIES:
            raise LeaseValidationError(f"Unsupported charge_category {charge_category!r}.")
        if split_type not in _VALID_SPLIT_TYPES:
            raise LeaseValidationError(f"Unsupported split_type {split_type!r}.")
        val = quantize_money(self._to_dec(split_value, field_name="split_value"), decimals=2)
        if val < 0:
            raise LeaseValidationError("split_value must be non-negative.")
        if split_type == "percentage" and val > _MAX_PCT:
            raise LeaseValidationError("Percentage split_value cannot exceed 100.00.")
        if isinstance(grace_days, bool) or not (0 <= int(grace_days) <= 90):
            raise LeaseValidationError("grace_days must be between 0 and 90.")
        return cleaned_name, val, int(grace_days)

    def _build_lease_view(
        self,
        lease: LeaseRecord,
        *,
        apartment: ApartmentRecord,
        building: BuildingRecord,
        org_id: int,
    ) -> LeaseView:
        assert lease.id is not None
        payers = self._building_repo.list_lease_payers(lease.id, organization_id=org_id, active_only=True)
        return LeaseView(
            lease=lease,
            apartment_uuid=apartment.public_uuid,
            apartment_name=apartment.name,
            building_uuid=building.public_uuid,
            status=self._derive_status(lease, today=self._now().date()),
            payers=tuple(LeasePayerView(payer=p, lease_uuid=lease.public_uuid) for p in payers),
        )

    def _require_lease_target(
        self,
        actor: ActorContext,
        lease_uuid: str,
        *,
        mode: AccessMode,
        ip_address: str | None,
    ) -> tuple[int, int, BuildingRecord, ApartmentRecord, LeaseRecord]:
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        lease = self._building_repo.get_lease_by_uuid(normalize_uuid_or_404(lease_uuid), organization_id=org.id)
        if lease is None or lease.id is None:
            raise SiloAccessDeniedError("Target not found.")
        apt = self._building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org.id)
        if apt is None or apt.id is None or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")
        bld = self._building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
        if bld is None or bld.id is None or not bld.is_active:
            raise SiloAccessDeniedError("Target not found.")

        silo = DataSilo.TENANCY_SILO if (mode == AccessMode.READ and role in ("tenant", "co_tenant")) else DataSilo.OWNERSHIP_SILO
        authorize_silo(
            actor=actor,
            org=org,
            user=user,
            normalized_role=role,
            silo=silo,
            target=PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid, lease_uuid=lease.public_uuid),
            mode=mode,
            iam_repo=self._iam_repo,
            policy_engine=self._policy_engine,
            now=self._now(),
            ip_address=ip_address,
        )
        return org.id, user.id, bld, apt, lease

    # --- Lease Queries ---


    def terminate_lease(
        self,
        actor: ActorContext,
        lease_uuid: str,
        *,
        termination_date: date,
        notes: str | None = None,
        ip_address: str | None = None,
    ) -> LeaseView:
        org_id, user_id, bld, apt, existing = self._require_lease_target(
            actor, lease_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        if not existing.is_active:
            raise LeaseConflictError("Lease is already terminated.")
        if termination_date < existing.start_date:
            raise LeaseValidationError("termination_date must be on or after start_date.")

        updated = self._building_repo.update_lease(
            replace(
                existing,
                end_date=termination_date,
                is_active=False,
                notes=existing.notes if notes is None else self._clean_opt(notes),
            ),
            organization_id=org_id,
        )
        if updated is None:
            raise SiloAccessDeniedError("Target not found.")

        assert existing.id is not None
        revoked_links_count = self._iam_repo.revoke_magic_links_by_scope(
            org_id,
            "lease",
            existing.id,
            revoked_at=self._now(),
        )

        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="lease.terminate",
            entity_type="lease",
            entity_uuid=updated.public_uuid,
            ip=ip_address,
            old_val={"is_active": True, "end_date": str(existing.end_date)},
            new_val={
                "is_active": False,
                "end_date": termination_date.isoformat(),
                "auto_revoked_magic_links_count": revoked_links_count,
            },
        )
        if revoked_links_count > 0:
            self._audit(
                org_id=org_id,
                user_id=user_id,
                action="magic_links.auto_revoked_on_lease_termination",
                entity_type="lease",
                entity_uuid=updated.public_uuid,
                ip=ip_address,
                new_val={
                    "scope_type": "lease",
                    "scope_id": existing.id,
                    "revoked_count": revoked_links_count,
                },
            )
        return self._build_lease_view(updated, apartment=apt, building=bld, org_id=org_id)

    # --- Lease Payers ---

    def create_lease_payer(
        self,
        actor: ActorContext,
        lease_uuid: str,
        *,
        full_name: str,
        payer_role: str = "primary_tenant",
        charge_category: str = "all",
        split_type: str = "percentage",
        split_value: Decimal | int | str | float = Decimal("100"),
        grace_days: int = 0,
        ip_address: str | None = None,
    ) -> LeasePayerView:
        org_id, user_id, _, _, lease = self._require_lease_target(
            actor, lease_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert lease.id is not None
        p_name, p_val, p_grace = self._validate_payer_fields(
            full_name=full_name,
            payer_role=payer_role,
            charge_category=charge_category,
            split_type=split_type,
            split_value=split_value,
            grace_days=grace_days,
        )
        created = self._building_repo.create_lease_payer(
            LeasePayerRecord(
                organization_id=org_id,
                lease_id=lease.id,
                payer_name=p_name,
                payer_role=payer_role,
                charge_category=charge_category,
                split_type=split_type,
                split_value=p_val,
                grace_days=p_grace,
                preferred_currency=lease.currency,
                is_active=True,
            )
        )
        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="lease_payer.create",
            entity_type="lease_payer",
            entity_uuid=created.public_uuid,
            ip=ip_address,
            new_val={
                "lease_uuid": lease.public_uuid,
                "payer_name": created.payer_name,
                "payer_role": created.payer_role,
                "split_type": created.split_type,
                "split_value": str(created.split_value),
                "grace_days": created.grace_days,
            },
        )
        return LeasePayerView(payer=created, lease_uuid=lease.public_uuid)

    def update_lease_payer(
        self,
        actor: ActorContext,
        lease_uuid: str,
        payer_uuid: str,
        *,
        full_name: Any = UNSET,
        payer_role: Any = UNSET,
        charge_category: Any = UNSET,
        split_type: Any = UNSET,
        split_value: Any = UNSET,
        grace_days: Any = UNSET,
        ip_address: str | None = None,
    ) -> LeasePayerView:
        org_id, user_id, _, _, lease = self._require_lease_target(
            actor, lease_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert lease.id is not None
        existing = self._building_repo.get_lease_payer_by_uuid(
            normalize_uuid_or_404(payer_uuid), organization_id=org_id
        )
        if existing is None or existing.lease_id != lease.id:
            raise SiloAccessDeniedError("Target not found.")

        p_name, p_val, p_grace = self._validate_payer_fields(
            full_name=existing.payer_name if full_name is UNSET or full_name is None else str(full_name),
            payer_role=existing.payer_role if payer_role is UNSET or payer_role is None else str(payer_role),
            charge_category=(
                existing.charge_category if charge_category is UNSET or charge_category is None else str(charge_category)
            ),
            split_type=existing.split_type if split_type is UNSET or split_type is None else str(split_type),
            split_value=existing.split_value if split_value is UNSET or split_value is None else split_value,
            grace_days=existing.grace_days if grace_days is UNSET or grace_days is None else grace_days,
        )
        updated = self._building_repo.update_lease_payer(
            replace(
                existing,
                payer_name=p_name,
                payer_role=existing.payer_role if payer_role is UNSET or payer_role is None else str(payer_role),
                charge_category=(
                    existing.charge_category
                    if charge_category is UNSET or charge_category is None
                    else str(charge_category)
                ),
                split_type=existing.split_type if split_type is UNSET or split_type is None else str(split_type),
                split_value=p_val,
                grace_days=p_grace,
            ),
            organization_id=org_id,
        )
        if updated is None:
            raise SiloAccessDeniedError("Target not found.")

        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="lease_payer.update",
            entity_type="lease_payer",
            entity_uuid=updated.public_uuid,
            ip=ip_address,
            old_val={"split_value": str(existing.split_value), "grace_days": existing.grace_days},
            new_val={"split_value": str(updated.split_value), "grace_days": updated.grace_days},
        )
        return LeasePayerView(payer=updated, lease_uuid=lease.public_uuid)

    def delete_lease_payer(
        self,
        actor: ActorContext,
        lease_uuid: str,
        payer_uuid: str,
        *,
        ip_address: str | None = None,
    ) -> None:
        org_id, user_id, _, _, lease = self._require_lease_target(
            actor, lease_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert lease.id is not None
        existing = self._building_repo.get_lease_payer_by_uuid(
            normalize_uuid_or_404(payer_uuid), organization_id=org_id
        )
        if existing is None or existing.lease_id != lease.id:
            raise SiloAccessDeniedError("Target not found.")
        if not self._building_repo.delete_lease_payer(existing.public_uuid, organization_id=org_id):
            raise SiloAccessDeniedError("Target not found.")
        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="lease_payer.delete",
            entity_type="lease_payer",
            entity_uuid=existing.public_uuid,
            ip=ip_address,
            old_val={"lease_uuid": lease.public_uuid, "payer_name": existing.payer_name},
        )
