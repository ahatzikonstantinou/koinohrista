"""Hexagonal service for Leases and Lease Payers (Roommates / Third-Party Payers).

Enforces ``OWNERSHIP_SILO`` write authorization (``unit_owner``, ``co_owner``,
``property_manager``, ``org_admin``) and ``TENANCY_SILO`` read isolation with
Zero Enumeration, active-lease date overlap protection, lease lifecycle
transitions (create, update, renew, terminate), ``LeasePayer`` CRUD, and
append-only ``IamAuditLog`` entries.
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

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


from app.services._lease_helpers import (
    LeaseConflictError,
    LeaseError,
    LeasePayerView,
    LeaseValidationError,
    LeaseView,
    _LeaseServiceHelpersMixin,
)

class LeaseService(_LeaseServiceHelpersMixin):
    """Hexagonal CRUD & lifecycle service for leases and lease payers."""

    def __init__(
        self,
        *,
        building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort,
        policy_engine: SiloPolicyEngine | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._building_repo = building_repo
        self._iam_repo = iam_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utcnow

    def _now(self) -> datetime:
        return ensure_utc(self._now_fn())

    def _audit(
        self,
        *,
        org_id: int,
        user_id: int | None,
        action: str,
        entity_type: str,
        entity_uuid: str,
        ip: str | None = None,
        old_val: dict[str, Any] | None = None,
        new_val: dict[str, Any] | None = None,
    ) -> None:
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org_id,
                actor_user_id=user_id,
                ip_address=ip,
                action=action,
                entity_type=entity_type,
                entity_uuid=entity_uuid,
                old_value_json=old_val,
                new_value_json=new_val,
            )
        )

    def list_leases(
        self,
        actor: ActorContext,
        *,
        building_uuid: str | None = None,
        apartment_uuid: str | None = None,
        active_only: bool = False,
        ip_address: str | None = None,
    ) -> list[LeaseView]:
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        now = self._now()

        buildings_by_id: dict[int, BuildingRecord] = {}
        apartments: list[ApartmentRecord] = []

        if apartment_uuid is not None:
            apt = self._building_repo.get_apartment_by_uuid(
                normalize_uuid_or_404(apartment_uuid), organization_id=org.id
            )
            if apt is None or apt.id is None or not apt.is_active:
                raise SiloAccessDeniedError("Target not found.")
            bld = self._building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
            if bld is None or bld.id is None or not bld.is_active:
                raise SiloAccessDeniedError("Target not found.")
            if building_uuid is not None and bld.public_uuid != normalize_uuid_or_404(building_uuid):
                raise SiloAccessDeniedError("Target not found.")
            buildings_by_id[bld.id] = bld
            apartments = [apt]
        elif building_uuid is not None:
            bld = self._building_repo.get_building_by_uuid(
                normalize_uuid_or_404(building_uuid), organization_id=org.id
            )
            if bld is None or bld.id is None or not bld.is_active:
                raise SiloAccessDeniedError("Target not found.")
            buildings_by_id[bld.id] = bld
            apartments = self._building_repo.list_apartments_for_building(bld.id, organization_id=org.id)
        else:
            for bld in self._building_repo.list_buildings(organization_id=org.id, active_only=True):
                if bld.id is not None:
                    buildings_by_id[bld.id] = bld
                    apartments.extend(self._building_repo.list_apartments_for_building(bld.id, organization_id=org.id))

        results: list[LeaseView] = []
        silo = DataSilo.TENANCY_SILO if role in ("tenant", "co_tenant") else DataSilo.OWNERSHIP_SILO
        for apt in apartments:
            if apt.id is None or not apt.is_active or apt.building_id not in buildings_by_id:
                continue
            bld = buildings_by_id[apt.building_id]
            for lease in self._building_repo.list_leases_for_apartment(apt.id, organization_id=org.id):
                if lease.id is None:
                    continue
                if active_only and not lease.is_active:
                    continue
                try:
                    authorize_silo(
                        actor=actor,
                        org=org,
                        user=user,
                        normalized_role=role,
                        silo=silo,
                        target=PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid, lease_uuid=lease.public_uuid),
                        mode=AccessMode.READ,
                        iam_repo=self._iam_repo,
                        policy_engine=self._policy_engine,
                        now=now,
                        ip_address=ip_address,
                    )
                except SiloAccessDeniedError:
                    continue
                results.append(self._build_lease_view(lease, apartment=apt, building=bld, org_id=org.id))
        return results

    def get_lease(
        self,
        actor: ActorContext,
        lease_uuid: str,
        *,
        ip_address: str | None = None,
    ) -> LeaseView:
        org_id, _, bld, apt, lease = self._require_lease_target(
            actor, lease_uuid, mode=AccessMode.READ, ip_address=ip_address
        )
        return self._build_lease_view(lease, apartment=apt, building=bld, org_id=org_id)

    # --- Lease Mutations ---

    def create_lease(
        self,
        actor: ActorContext,
        *,
        apartment_uuid: str,
        start_date: date,
        end_date: date | None = None,
        monthly_rent: Decimal | int | str | float = Decimal("0"),
        deposit_amount: Decimal | int | str | float = Decimal("0"),
        currency: str = "EUR",
        notes: str | None = None,
        payers: Sequence[Mapping[str, Any]] = (),
        ip_address: str | None = None,
    ) -> LeaseView:
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        apt = self._building_repo.get_apartment_by_uuid(
            normalize_uuid_or_404(apartment_uuid), organization_id=org.id
        )
        if apt is None or apt.id is None or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")
        bld = self._building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
        if bld is None or bld.id is None or not bld.is_active:
            raise SiloAccessDeniedError("Target not found.")

        authorize_silo(
            actor=actor,
            org=org,
            user=user,
            normalized_role=role,
            silo=DataSilo.OWNERSHIP_SILO,
            target=PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid),
            mode=AccessMode.WRITE,
            iam_repo=self._iam_repo,
            policy_engine=self._policy_engine,
            now=self._now(),
            ip_address=ip_address,
        )

        if end_date is not None and end_date < start_date:
            raise LeaseValidationError("end_date must be on or after start_date.")
        rent_dec = quantize_money(self._to_dec(monthly_rent, field_name="monthly_rent"), decimals=2)
        dep_dec = quantize_money(self._to_dec(deposit_amount, field_name="deposit_amount"), decimals=2)
        if rent_dec < 0 or dep_dec < 0:
            raise LeaseValidationError("monthly_rent and deposit_amount must be non-negative.")
        cur_clean = currency.strip().upper()
        if len(cur_clean) < 3:
            raise LeaseValidationError("Invalid currency code.")

        validated_payers: list[tuple[str, str | None, str | None, str, str, str, Decimal, int]] = []
        for item in payers:
            p_name, p_val, p_grace = self._validate_payer_fields(
                full_name=str(item.get("full_name", "")),
                payer_role=str(item.get("payer_role", "primary_tenant")),
                charge_category=str(item.get("charge_category", "all")),
                split_type=str(item.get("split_type", "percentage")),
                split_value=item.get("split_value", Decimal("100")),
                grace_days=int(item.get("grace_days", 0)),
            )
            validated_payers.append(
                (
                    p_name,
                    self._clean_opt(item.get("email")),
                    self._clean_opt(item.get("phone")),
                    str(item.get("payer_role", "primary_tenant")),
                    str(item.get("charge_category", "all")),
                    str(item.get("split_type", "percentage")),
                    p_val,
                    p_grace,
                )
            )

        self._check_active_overlap(
            org_id=org.id, apartment_id=apt.id, start_date=start_date, end_date=end_date
        )

        primary = next((p for p in validated_payers if p[3] == "primary_tenant"), None)
        tenant_name = primary[0] if primary else (validated_payers[0][0] if validated_payers else "—")

        created_lease = self._building_repo.create_lease(
            LeaseRecord(
                organization_id=org.id,
                apartment_id=apt.id,
                tenant_name=tenant_name,
                start_date=start_date,
                end_date=end_date,
                monthly_rent=rent_dec,
                currency=cur_clean,
                deposit_amount=dep_dec,
                is_active=True,
                notes=self._clean_opt(notes),
            )
        )
        assert created_lease.id is not None
        for p_name, p_email, p_phone, p_role, p_cat, p_stype, p_sval, p_grace in validated_payers:
            self._building_repo.create_lease_payer(
                LeasePayerRecord(
                    organization_id=org.id,
                    lease_id=created_lease.id,
                    payer_name=p_name,
                    payer_role=p_role,
                    charge_category=p_cat,
                    split_type=p_stype,
                    split_value=p_sval,
                    grace_days=p_grace,
                    preferred_currency=cur_clean,
                    is_active=True,
                )
            )

        self._audit(
            org_id=org.id,
            user_id=user.id,
            action="lease.create",
            entity_type="lease",
            entity_uuid=created_lease.public_uuid,
            ip=ip_address,
            new_val={
                "apartment_uuid": apt.public_uuid,
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat() if end_date else None,
                "monthly_rent": str(rent_dec),
                "currency": cur_clean,
            },
        )
        return self._build_lease_view(created_lease, apartment=apt, building=bld, org_id=org.id)

    def update_lease(
        self,
        actor: ActorContext,
        lease_uuid: str,
        *,
        start_date: Any = UNSET,
        end_date: Any = UNSET,
        monthly_rent: Any = UNSET,
        deposit_amount: Any = UNSET,
        currency: Any = UNSET,
        notes: Any = UNSET,
        ip_address: str | None = None,
    ) -> LeaseView:
        org_id, user_id, bld, apt, existing = self._require_lease_target(
            actor, lease_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert existing.id is not None and apt.id is not None

        new_start = existing.start_date if start_date is UNSET or start_date is None else start_date
        new_end = existing.end_date if end_date is UNSET else end_date
        if new_end is not None and new_end < new_start:
            raise LeaseValidationError("end_date must be on or after start_date.")

        new_rent = (
            existing.monthly_rent
            if monthly_rent is UNSET or monthly_rent is None
            else quantize_money(self._to_dec(monthly_rent, field_name="monthly_rent"), decimals=2)
        )
        new_dep = (
            existing.deposit_amount
            if deposit_amount is UNSET or deposit_amount is None
            else quantize_money(self._to_dec(deposit_amount, field_name="deposit_amount"), decimals=2)
        )
        if new_rent < 0 or new_dep < 0:
            raise LeaseValidationError("monthly_rent and deposit_amount must be non-negative.")

        new_cur = existing.currency if currency is UNSET or currency is None else str(currency).strip().upper()
        if len(new_cur) < 3:
            raise LeaseValidationError("Invalid currency code.")

        if existing.is_active and (new_start != existing.start_date or new_end != existing.end_date):
            self._check_active_overlap(
                org_id=org_id,
                apartment_id=apt.id,
                start_date=new_start,
                end_date=new_end,
                exclude_lease_id=existing.id,
            )

        updated = self._building_repo.update_lease(
            replace(
                existing,
                start_date=new_start,
                end_date=new_end,
                monthly_rent=new_rent,
                deposit_amount=new_dep,
                currency=new_cur,
                notes=existing.notes if notes is UNSET else self._clean_opt(notes),
            ),
            organization_id=org_id,
        )
        if updated is None:
            raise SiloAccessDeniedError("Target not found.")

        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="lease.update",
            entity_type="lease",
            entity_uuid=updated.public_uuid,
            ip=ip_address,
            old_val={"monthly_rent": str(existing.monthly_rent), "end_date": str(existing.end_date)},
            new_val={"monthly_rent": str(updated.monthly_rent), "end_date": str(updated.end_date)},
        )
        return self._build_lease_view(updated, apartment=apt, building=bld, org_id=org_id)

    def renew_lease(
        self,
        actor: ActorContext,
        lease_uuid: str,
        *,
        new_end_date: date,
        new_monthly_rent: Decimal | int | str | float | None = None,
        notes: str | None = None,
        ip_address: str | None = None,
    ) -> LeaseView:
        org_id, user_id, bld, apt, existing = self._require_lease_target(
            actor, lease_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert existing.id is not None and apt.id is not None
        if not existing.is_active:
            raise LeaseConflictError("Cannot renew a terminated lease.")
        if new_end_date < existing.start_date:
            raise LeaseValidationError("new_end_date must be on or after start_date.")
        if existing.end_date is not None and new_end_date <= existing.end_date:
            raise LeaseValidationError("new_end_date must be after the current end_date.")

        rent_dec = existing.monthly_rent
        if new_monthly_rent is not None:
            rent_dec = quantize_money(self._to_dec(new_monthly_rent, field_name="new_monthly_rent"), decimals=2)
            if rent_dec < 0:
                raise LeaseValidationError("new_monthly_rent must be non-negative.")

        self._check_active_overlap(
            org_id=org_id,
            apartment_id=apt.id,
            start_date=existing.start_date,
            end_date=new_end_date,
            exclude_lease_id=existing.id,
        )
        updated = self._building_repo.update_lease(
            replace(
                existing,
                end_date=new_end_date,
                monthly_rent=rent_dec,
                notes=existing.notes if notes is None else self._clean_opt(notes),
            ),
            organization_id=org_id,
        )
        if updated is None:
            raise SiloAccessDeniedError("Target not found.")

        self._audit(
            org_id=org_id,
            user_id=user_id,
            action="lease.renew",
            entity_type="lease",
            entity_uuid=updated.public_uuid,
            ip=ip_address,
            old_val={"end_date": str(existing.end_date), "monthly_rent": str(existing.monthly_rent)},
            new_val={"end_date": new_end_date.isoformat(), "monthly_rent": str(rent_dec)},
        )
        return self._build_lease_view(updated, apartment=apt, building=bld, org_id=org_id)

