"""LeasesPresenter — Silo-scoped Leases & Lease Payers ViewModel.

Depends exclusively on repository ports (``IAMRepositoryPort``, ``BuildingRepositoryPort``),
``SiloPolicyEngine``, ``CountryRegistry``, and Pydantic v2 — zero SQLAlchemy or FastAPI imports.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.domain.building import ApartmentRecord, LeasePayerRecord, LeaseRecord
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters._helpers import (
    BuildingSiloScope,
    normalize_utc_datetime,
    resolve_building_effective_config,
    resolve_building_in_org,
    resolve_building_silo_scope,
    resolve_org_and_user,
    resolve_user_locale_inputs,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort

LeaseStatus = Literal["active", "upcoming", "expired", "terminated"]

_BLOCKED_ROLES: frozenset[str] = frozenset(
    {"building_admin", "field_staff", "agent", "tenant", "co_tenant", "magic_link"}
)
_WRITE_ROLES: frozenset[str] = frozenset({"org_admin", "unit_owner", "co_owner", "property_manager"})

__all__ = [
    "LeaseApartmentOption",
    "LeaseItemViewModel",
    "LeasePayerItem",
    "LeaseStatus",
    "LeasesPresenter",
    "LeasesViewModel",
]


class LeasePayerItem(BaseModel):
    """Lease payer / roommate / third-party payer projection."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    lease_uuid: str
    payer_name: str
    payer_role: str
    charge_category: str
    split_type: str
    split_value: Decimal
    grace_days: int = 0
    preferred_currency: str = "EUR"
    is_active: bool = True


class LeaseItemViewModel(BaseModel):
    """Single lease projection with nested active payers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    apartment_uuid: str
    apartment_name: str
    building_uuid: str
    tenant_name: str
    start_date: date
    end_date: date | None = None
    monthly_rent: Decimal
    deposit_amount: Decimal
    currency: str = "EUR"
    is_active: bool = True
    status: LeaseStatus = "active"
    is_owner_occupied: bool = False
    notes: str | None = None
    can_write: bool = False
    payers: tuple[LeasePayerItem, ...] = ()


class LeaseApartmentOption(BaseModel):
    """Visible apartment option for filtering or creating leases."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    name: str
    floor: str | None = None
    can_write: bool = False


class LeasesViewModel(BaseModel):
    """Top-level Silo-scoped Leases ViewModel for a building."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    building_uuid: str
    building_name: str
    active_role: str
    effective_role: str
    base_currency: str = "EUR"
    can_write: bool = False
    apartments: tuple[LeaseApartmentOption, ...] = ()
    active_leases: tuple[LeaseItemViewModel, ...] = ()
    past_leases: tuple[LeaseItemViewModel, ...] = ()


class LeasesPresenter:
    """Pure hexagonal presenter assembling the Silo-scoped Leases ViewModel."""

    def __init__(
        self,
        *,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        policy_engine: SiloPolicyEngine,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._policy_engine = policy_engine

    def present(
        self,
        actor: ActorContext,
        *,
        building_uuid: str,
        apartment_uuid: str | None = None,
        as_of: datetime | None = None,
    ) -> LeasesViewModel:
        """Assemble the Silo-filtered ``LeasesViewModel`` for ``building_uuid``."""
        now = normalize_utc_datetime(as_of)
        ref_date = now.date()

        org, user = resolve_org_and_user(iam_repo=self._iam_repo, actor=actor)
        assert org.id is not None

        normalized_role = actor.active_role.strip().lower()
        if actor.is_magic_link or normalized_role in (_BLOCKED_ROLES - {"building_admin"}):
            raise SiloAccessDeniedError("Target not found.")

        building = resolve_building_in_org(
            building_repo=self._building_repo,
            org_id=org.id,
            building_uuid=building_uuid,
        )
        assert building.id is not None

        scope = resolve_building_silo_scope(
            actor=actor,
            org_id=org.id,
            user=user,
            building=building,
            iam_repo=self._iam_repo,
            building_repo=self._building_repo,
            policy_engine=self._policy_engine,
            as_of=now,
        )
        if scope.effective_role in _BLOCKED_ROLES:
            raise SiloAccessDeniedError("Target not found.")
        if scope.effective_role != "org_admin" and "OWNERSHIP_SILO" not in scope.allowed_silos:
            raise SiloAccessDeniedError("Target not found.")

        _, user_locale_input = resolve_user_locale_inputs(actor=actor, user=user)
        effective_config = resolve_building_effective_config(
            building=building, user_locale_input=user_locale_input
        )

        can_write_role = scope.effective_role in _WRITE_ROLES and not scope.is_read_only
        apt_by_id = {apt.id: apt for apt in scope.visible_apartments if apt.id is not None}

        if apartment_uuid is not None and apartment_uuid.strip():
            target_uuid = apartment_uuid.strip().lower()
            matching = [apt for apt in scope.visible_apartments if apt.public_uuid.lower() == target_uuid]
            if not matching:
                raise SiloAccessDeniedError("Target not found.")
            filter_apt_ids = frozenset(a.id for a in matching if a.id is not None)
        else:
            filter_apt_ids = frozenset(apt_by_id.keys())

        raw_leases = self._collect_leases(
            scope=scope,
            org_id=org.id,
            filter_apt_ids=filter_apt_ids,
        )

        apartment_options = tuple(
            LeaseApartmentOption(
                public_uuid=apt.public_uuid,
                name=apt.name,
                floor=apt.floor,
                can_write=can_write_role and (apt.id in scope.writable_apartment_ids),
            )
            for apt in scope.visible_apartments
        )

        active_leases: list[LeaseItemViewModel] = []
        past_leases: list[LeaseItemViewModel] = []
        ordered_leases = sorted(raw_leases, key=lambda ls: (ls.start_date, ls.id or 0), reverse=True)

        for lease in ordered_leases:
            apt = apt_by_id.get(lease.apartment_id)
            if apt is None or lease.id is None:
                continue
            payers = self._building_repo.list_lease_payers(
                lease.id, organization_id=org.id, active_only=True
            )
            item = self._build_lease_item(
                lease=lease,
                apartment=apt,
                building_uuid=building.public_uuid,
                payers=payers,
                ref_date=ref_date,
                can_write=can_write_role and (apt.id in scope.writable_apartment_ids),
            )
            if lease.is_active:
                active_leases.append(item)
            else:
                past_leases.append(item)

        overall_can_write = can_write_role and bool(scope.writable_apartment_ids)
        return LeasesViewModel(
            organization_uuid=org.public_uuid,
            building_uuid=building.public_uuid,
            building_name=building.name,
            active_role=actor.active_role,
            effective_role=scope.effective_role,
            base_currency=effective_config.base_currency,
            can_write=overall_can_write,
            apartments=apartment_options,
            active_leases=tuple(active_leases),
            past_leases=tuple(past_leases),
        )

    def _collect_leases(
        self,
        *,
        scope: BuildingSiloScope,
        org_id: int,
        filter_apt_ids: frozenset[int],
    ) -> list[LeaseRecord]:
        if scope.effective_role == "org_admin":
            leases: list[LeaseRecord] = []
            for apt in scope.visible_apartments:
                if apt.id is not None and apt.id in filter_apt_ids:
                    leases.extend(self._building_repo.list_leases_for_apartment(apt.id, organization_id=org_id))
            return leases
        return [ls for ls in scope.accessible_leases if ls.apartment_id in filter_apt_ids]

    @staticmethod
    def _resolve_status(lease: LeaseRecord, *, ref_date: date) -> LeaseStatus:
        if not lease.is_active:
            return "terminated"
        if lease.start_date > ref_date:
            return "upcoming"
        if lease.end_date is not None and lease.end_date < ref_date:
            return "expired"
        return "active"

    @classmethod
    def _build_lease_item(
        cls,
        *,
        lease: LeaseRecord,
        apartment: ApartmentRecord,
        building_uuid: str,
        payers: list[LeasePayerRecord],
        ref_date: date,
        can_write: bool,
    ) -> LeaseItemViewModel:
        payer_items = tuple(
            LeasePayerItem(
                public_uuid=p.public_uuid,
                lease_uuid=lease.public_uuid,
                payer_name=p.payer_name,
                payer_role=p.payer_role,
                charge_category=p.charge_category,
                split_type=p.split_type,
                split_value=p.split_value,
                grace_days=p.grace_days,
                preferred_currency=p.preferred_currency,
                is_active=p.is_active,
            )
            for p in payers
        )
        return LeaseItemViewModel(
            public_uuid=lease.public_uuid,
            apartment_uuid=apartment.public_uuid,
            apartment_name=apartment.name,
            building_uuid=building_uuid,
            tenant_name=lease.tenant_name,
            start_date=lease.start_date,
            end_date=lease.end_date,
            monthly_rent=lease.monthly_rent,
            deposit_amount=lease.deposit_amount,
            currency=lease.currency,
            is_active=lease.is_active,
            status=cls._resolve_status(lease, ref_date=ref_date),
            is_owner_occupied=lease.is_owner_occupied,
            notes=lease.notes,
            can_write=can_write,
            payers=payer_items,
        )
