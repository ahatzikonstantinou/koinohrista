"""BuildingPresenter — Silo-scoped Unified Building, Allocation Profiles & Oil ViewModel.

Depends exclusively on repository ports (``IAMRepositoryPort``, ``BuildingRepositoryPort``),
``SiloPolicyEngine``, ``CountryRegistry``, ``FieldCryptoService``, and Pydantic v2 —
zero SQLAlchemy or FastAPI imports.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from app.domain.building import AllocationProfileRecord, ApartmentRecord, BuildingRecord, OilPurchaseRecord, OilTankBalanceRecord
from app.domain.iam import IamUserRecord
from app.iam.crypto import CryptoError, FieldCryptoService, get_field_crypto_service, mask_iban
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters._dashboard_kpis import build_oil_summary_card, build_reserve_fund_summary
from app.presenters._dashboard_models import OilSummaryCard
from app.presenters._helpers import (
    BuildingSiloScope,
    normalize_utc_datetime,
    resolve_building_effective_config,
    resolve_building_in_org,
    resolve_building_silo_scope,
    resolve_org_and_user,
    resolve_period_bounds,
    resolve_user_locale_inputs,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort

_ZERO = Decimal("0.00")
_BLOCKED_ROLES: frozenset[str] = frozenset({"tenant", "co_tenant", "magic_link", "field_staff", "agent"})
_BUILDING_EDIT_ROLES: frozenset[str] = frozenset({"org_admin", "building_admin"})

__all__ = [
    "BuildingAllocationProfileItem",
    "BuildingApartmentOption",
    "BuildingDetailViewModel",
    "BuildingOilBalanceItem",
    "BuildingOilDataViewModel",
    "BuildingOilPurchaseBalanceRef",
    "BuildingOilPurchaseItem",
    "BuildingPresenter",
    "BuildingReserveFundSummary",
    "BuildingShareItem",
    "BuildingSubmeterParticipantItem",
]


class BuildingApartmentOption(BaseModel):
    """Visible apartment summary for allocation profile share editing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    name: str
    floor: str | None = None
    sqm: Decimal | None = None
    occupant_count: int = 1


class BuildingShareItem(BaseModel):
    """Single apartment share inside a non-submeter allocation profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str
    apartment_name: str | None = None
    share_value: Decimal


class BuildingSubmeterParticipantItem(BaseModel):
    """Single participating apartment inside a ``submeter`` allocation profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str
    apartment_name: str | None = None
    is_active: bool = True


class BuildingAllocationProfileItem(BaseModel):
    """Allocation profile with Silo-scoped apartment shares or submeter participants."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    name: str
    allocation_method: str
    default_collection_mode: str = "common_charges"
    closed_unit_owner_pct: Decimal
    is_default: bool
    total_shares: Decimal = _ZERO
    shares: tuple[BuildingShareItem, ...] = ()
    participants: tuple[BuildingSubmeterParticipantItem, ...] = ()


class BuildingOilPurchaseBalanceRef(BaseModel):
    """Compact linked oil tank balance attached to an oil purchase."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    measured_at: datetime
    level_cm: Decimal | None = None
    liters: Decimal
    estimated_value: Decimal | None = None
    measurement_type: str
    notes: str | None = None


class BuildingOilPurchaseItem(BaseModel):
    """Oil purchase history row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    purchase_date: date
    liters: Decimal
    price_per_liter: Decimal
    total_cost: Decimal
    remaining_liters: Decimal | None = None
    supplier_name: str | None = None
    invoice_number: str | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    expense_bill_uuid: str | None = None
    before_balance: BuildingOilPurchaseBalanceRef | None = None
    after_balance: BuildingOilPurchaseBalanceRef | None = None


class BuildingOilBalanceItem(BaseModel):
    """Oil tank level measurement history row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    measured_at: datetime
    level_cm: Decimal | None = None
    liters: Decimal
    measurement_type: str
    apartment_name: str | None = None
    estimated_value: Decimal | None = None
    notes: str | None = None
    source_purchase_uuid: str | None = None


class BuildingOilDataViewModel(BaseModel):
    """Conditional heating-oil tab payload (present ONLY when ``has_oil_tank == True``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    summary: OilSummaryCard
    purchases: tuple[BuildingOilPurchaseItem, ...] = ()
    balances: tuple[BuildingOilBalanceItem, ...] = ()


class BuildingReserveFundSummary(BaseModel):
    """Live building reserve-fund balance computed via ``calculate_reserve_fund_balance``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    currency: str = "EUR"
    initial_reserve_fund: Decimal = _ZERO
    total_contributions: Decimal = _ZERO
    total_withdrawals: Decimal = _ZERO
    closing_balance: Decimal = _ZERO
    owner_portion_balance: Decimal = _ZERO
    tenant_portion_balance: Decimal = _ZERO
    building_portion_balance: Decimal = _ZERO
    target_minimum_balance: Decimal | None = None
    replenishment_needed: Decimal = _ZERO
    entries_processed: int = 0


class BuildingDetailViewModel(BaseModel):
    """Unified Building ViewModel supporting both active buildings and empty-DB bootstrap."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    building_uuid: str | None = None
    is_empty: bool = False
    active_role: str
    effective_role: str
    can_create_building: bool = False
    can_edit_building: bool = False
    can_edit_profiles: bool = False
    can_edit_oil: bool = False
    name: str | None = None
    address: str | None = None
    city: str | None = None
    postal_code: str | None = None
    country_code: str | None = None
    base_currency: str | None = None
    subdivision: str | None = None
    locality: str | None = None
    time_zone: str | None = None
    billing_model: str = "monthly_actual"
    post_issue_correction_mode: Literal["reissue", "carryover_adjustment"] = "reissue"
    has_oil_tank: bool = False
    reserve_fund_target: Decimal | None = None
    oil_tank_length_cm: Decimal | None = None
    oil_tank_width_cm: Decimal | None = None
    oil_tank_capacity_liters: Decimal | None = None
    oil_tank_height_cm: Decimal | None = None
    iban_masked: str | None = None
    iban_full: str | None = None
    has_iban: bool = False
    requires_totp: bool = False
    supported_allocation_methods: tuple[str, ...] = ("per_mill", "per_occupant", "per_sqm", "equal", "submeter")
    apartments: tuple[BuildingApartmentOption, ...] = ()
    allocation_profiles: tuple[BuildingAllocationProfileItem, ...] = ()
    oil: BuildingOilDataViewModel | None = None
    reserve_fund: BuildingReserveFundSummary | None = None


class BuildingPresenter:
    """Pure hexagonal presenter assembling the unified Building ViewModel."""

    def __init__(
        self,
        *,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        policy_engine: SiloPolicyEngine,
        ledger_repo: LedgerRepositoryPort | None = None,
        crypto_service: FieldCryptoService | None = None,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._policy_engine = policy_engine
        self._ledger_repo = ledger_repo
        self._crypto_service = crypto_service

    def present(
        self,
        actor: ActorContext,
        *,
        building_uuid: str | None = None,
        year: int | None = None,
        month: int | None = None,
        as_of: datetime | None = None,
    ) -> BuildingDetailViewModel:
        """Assemble the Silo-scoped ``BuildingDetailViewModel`` (or empty-DB bootstrap state)."""
        now = normalize_utc_datetime(as_of)
        org, user = resolve_org_and_user(iam_repo=self._iam_repo, actor=actor)
        assert org.id is not None

        normalized_role = actor.active_role.strip().lower()
        if actor.is_magic_link or normalized_role in _BLOCKED_ROLES:
            raise SiloAccessDeniedError("Target not found.")

        can_create = self._can_create_building(actor=actor, user=user, org_id=org.id, as_of=now)

        if building_uuid is None or not building_uuid.strip():
            return BuildingDetailViewModel(
                organization_uuid=org.public_uuid,
                building_uuid=None,
                is_empty=True,
                active_role=actor.active_role,
                effective_role=normalized_role,
                can_create_building=can_create,
                can_edit_building=False,
                can_edit_profiles=False,
                can_edit_oil=False,
                oil=None,
            )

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
        if scope.effective_role in _BLOCKED_ROLES or "BUILDING_SILO" not in scope.allowed_silos:
            raise SiloAccessDeniedError("Target not found.")

        _, user_locale_input = resolve_user_locale_inputs(actor=actor, user=user)
        effective_config = resolve_building_effective_config(
            building=building, user_locale_input=user_locale_input
        )
        has_oil_tank = effective_config.is_module_enabled("has_oil_tank")

        can_edit = not scope.is_read_only and scope.effective_role in _BUILDING_EDIT_ROLES
        iban_masked, iban_full, has_iban = self._resolve_building_iban(building, include_full=can_edit)
        apartments = self._build_apartment_options(scope.visible_apartments)
        profiles = self._build_allocation_profiles(
            building_id=building.id,
            org_id=org.id,
            visible_apartments=scope.visible_apartments,
        )

        oil_data: BuildingOilDataViewModel | None = None
        if has_oil_tank:
            target_year, target_month, _, period_end = resolve_period_bounds(
                year=year, month=month, reference_date=now.date()
            )
            balances = self._building_repo.list_oil_tank_balances(building.id, organization_id=org.id)
            purchases = self._building_repo.list_oil_purchases(building.id, organization_id=org.id)
            summary = build_oil_summary_card(
                building=building,
                effective_config=effective_config,
                scope=scope,
                balances=balances,
                purchases=purchases,
                year=target_year,
                month=target_month,
                period_end=period_end,
            )
            bill_uuid_by_id: dict[int, str] = {}
            if self._ledger_repo is not None:
                bill_ids = [p.expense_bill_id for p in purchases if p.expense_bill_id is not None]
                if bill_ids:
                    for bill in self._ledger_repo.list_expense_bills_by_ids(bill_ids, organization_id=org.id):
                        if bill.id is not None:
                            bill_uuid_by_id[bill.id] = bill.public_uuid
            oil_data = BuildingOilDataViewModel(
                summary=summary,
                purchases=self._build_oil_purchases(
                    purchases, balances=balances, bill_uuid_by_id=bill_uuid_by_id
                ),
                balances=self._build_oil_balances(
                    balances, purchases=purchases,
                    apartment_names={a.id: a.name for a in scope.visible_apartments if a.id is not None},
                ),
            )

        reserve_entries = self._building_repo.list_reserve_fund_entries(
            organization_id=org.id, building_id=building.id
        )
        rf_res = build_reserve_fund_summary(
            building=building,
            entries=reserve_entries,
            as_of_date=now.date(),
        )
        reserve_fund = BuildingReserveFundSummary(
            currency=effective_config.base_currency,
            initial_reserve_fund=rf_res.initial_reserve_fund,
            total_contributions=rf_res.total_contributions,
            total_withdrawals=rf_res.total_withdrawals,
            closing_balance=rf_res.closing_balance,
            owner_portion_balance=rf_res.owner_portion_balance,
            tenant_portion_balance=rf_res.tenant_portion_balance,
            building_portion_balance=rf_res.building_portion_balance,
            target_minimum_balance=rf_res.target_minimum_balance,
            replenishment_needed=rf_res.replenishment_needed,
            entries_processed=rf_res.entries_processed,
        )

        postal_raw = building.module_overrides.get("postal_code")
        postal_code = str(postal_raw).strip() if isinstance(postal_raw, str) and postal_raw.strip() else None
        tank_capacity = self._resolve_tank_capacity(building)

        return BuildingDetailViewModel(
            organization_uuid=org.public_uuid,
            building_uuid=building.public_uuid,
            is_empty=False,
            active_role=actor.active_role,
            effective_role=scope.effective_role,
            can_create_building=can_create,
            can_edit_building=can_edit,
            can_edit_profiles=can_edit,
            can_edit_oil=can_edit and has_oil_tank,
            name=building.name,
            address=building.address or None,
            city=building.city or None,
            postal_code=postal_code,
            country_code=building.country_code,
            base_currency=building.base_currency,
            post_issue_correction_mode=building.post_issue_correction_mode,
            subdivision=building.subdivision,
            locality=building.locality,
            time_zone=building.time_zone,
            billing_model=effective_config.billing_model,
            has_oil_tank=has_oil_tank,
            reserve_fund_target=building.initial_reserve_fund,
            oil_tank_length_cm=building.oil_tank_length_cm,
            oil_tank_width_cm=building.oil_tank_width_cm,
            oil_tank_capacity_liters=tank_capacity,
            oil_tank_height_cm=building.oil_tank_height_cm,
            iban_masked=iban_masked,
            iban_full=iban_full,
            has_iban=has_iban,
            requires_totp=bool(user.totp_secret_enc),
            apartments=apartments,
            allocation_profiles=profiles,
            oil=oil_data,
            reserve_fund=reserve_fund,
            supported_allocation_methods=self._normalize_allocation_methods(effective_config.allocation_methods),
        )

    def _can_create_building(
        self,
        *,
        actor: ActorContext,
        user: IamUserRecord | None,
        org_id: int,
        as_of: datetime,
    ) -> bool:
        if actor.is_magic_link or user is None or user.id is None:
            return False
        normalized_role = actor.active_role.strip().lower()
        if normalized_role not in {"org_admin", "building_admin", "unit_owner"}:
            return False
        roles = self._iam_repo.list_active_user_roles(user.id, organization_id=org_id, as_of=as_of)
        if normalized_role == "org_admin":
            return any(
                r.role in {"org_admin", "building_admin"} and r.scope_type == "organization" and not r.is_read_only
                for r in roles
            )
        if normalized_role == "building_admin":
            return any(
                r.role == "building_admin" and r.scope_type == "organization" and not r.is_read_only
                for r in roles
            )
        has_org_owner = any(
            r.role == "unit_owner" and r.scope_type == "organization" and not r.is_read_only
            for r in roles
        )
        if not has_org_owner:
            return False
        return not self._building_repo.list_buildings(organization_id=org_id, active_only=False)

    def _resolve_building_iban(self, building: BuildingRecord, *, include_full: bool) -> tuple[str | None, str | None, bool]:
        if not building.iban_encrypted:
            return None, None, False
        try:
            crypto = self._crypto_service or get_field_crypto_service()
            decrypted = crypto.decrypt_iban(building.iban_encrypted)
            return mask_iban(decrypted), (decrypted if include_full else None), True
        except CryptoError:
            return "****", None, True

    @staticmethod
    def _resolve_tank_capacity(building: BuildingRecord) -> Decimal | None:
        if building.oil_cm_to_liters is not None and building.oil_tank_height_cm is not None:
            return (building.oil_cm_to_liters * building.oil_tank_height_cm).quantize(Decimal("0.01"))
        if (
            building.oil_tank_length_cm is not None
            and building.oil_tank_width_cm is not None
            and building.oil_tank_height_cm is not None
        ):
            liters = (
                building.oil_tank_length_cm * building.oil_tank_width_cm * building.oil_tank_height_cm
            ) / Decimal("1000")
            return liters.quantize(Decimal("0.01"))
        return None

    @staticmethod
    def _build_apartment_options(
        visible_apartments: tuple[ApartmentRecord, ...],
    ) -> tuple[BuildingApartmentOption, ...]:
        return tuple(
            BuildingApartmentOption(
                public_uuid=apt.public_uuid,
                name=apt.name,
                floor=apt.floor,
                sqm=apt.sqm,
                occupant_count=apt.occupant_count,
            )
            for apt in visible_apartments
        )

    @staticmethod
    def _normalize_allocation_methods(methods: tuple[str, ...] | list[str]) -> tuple[str, ...]:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in methods:
            method = "submeter" if raw == "metered" else raw
            if method and method not in seen:
                seen.add(method)
                normalized.append(method)
        return tuple(normalized)

    def _build_allocation_profiles(
        self,
        *,
        building_id: int,
        org_id: int,
        visible_apartments: tuple[ApartmentRecord, ...],
    ) -> tuple[BuildingAllocationProfileItem, ...]:
        apt_by_id = {apt.id: apt for apt in visible_apartments if apt.id is not None}
        profiles: list[AllocationProfileRecord] = self._building_repo.list_allocation_profiles_for_building(
            building_id, organization_id=org_id
        )
        items: list[BuildingAllocationProfileItem] = []
        for prof in profiles:
            method = "submeter" if prof.allocation_method == "metered" else prof.allocation_method
            if method == "submeter":
                participant_items: list[BuildingSubmeterParticipantItem] = []
                for p in prof.participants:
                    apt = apt_by_id.get(p.apartment_id)
                    if apt is None:
                        continue
                    participant_items.append(
                        BuildingSubmeterParticipantItem(
                            apartment_uuid=apt.public_uuid,
                            apartment_name=apt.name,
                            is_active=p.is_active,
                        )
                    )
                items.append(
                    BuildingAllocationProfileItem(
                        public_uuid=prof.public_uuid,
                        name=prof.name,
                        allocation_method="submeter",
                        default_collection_mode=prof.default_collection_mode,
                        closed_unit_owner_pct=_ZERO,
                        is_default=prof.is_default,
                        total_shares=_ZERO,
                        shares=(),
                        participants=tuple(participant_items),
                    )
                )
                continue

            share_items: list[BuildingShareItem] = []
            for s in prof.shares:
                apt = apt_by_id.get(s.apartment_id)
                if apt is None:
                    continue
                share_items.append(
                    BuildingShareItem(
                        apartment_uuid=apt.public_uuid,
                        apartment_name=apt.name,
                        share_value=s.share_value,
                    )
                )
            total_shares = sum((s.share_value for s in share_items), _ZERO)
            items.append(
                BuildingAllocationProfileItem(
                    public_uuid=prof.public_uuid,
                    name=prof.name,
                    allocation_method=method,
                    default_collection_mode=prof.default_collection_mode,
                    closed_unit_owner_pct=prof.closed_unit_owner_pct,
                    is_default=prof.is_default,
                    total_shares=total_shares,
                    shares=tuple(share_items),
                    participants=(),
                )
            )
        return tuple(items)

    @staticmethod
    def _build_oil_purchases(
        purchases: list[OilPurchaseRecord],
        *,
        balances: list[OilTankBalanceRecord] = (),
        bill_uuid_by_id: dict[int, str] | None = None,
    ) -> tuple[BuildingOilPurchaseItem, ...]:
        uuid_map = bill_uuid_by_id or {}
        balances_by_purchase: dict[int, dict[str, BuildingOilPurchaseBalanceRef]] = {}
        for b in balances:
            if b.source_purchase_id is None:
                continue
            balances_by_purchase.setdefault(b.source_purchase_id, {})[b.measurement_type] = (
                BuildingOilPurchaseBalanceRef(
                    public_uuid=b.public_uuid,
                    measured_at=b.measured_at,
                    level_cm=b.level_cm,
                    liters=b.liters,
                    estimated_value=b.estimated_value,
                    measurement_type=b.measurement_type,
                    notes=b.notes,
                )
            )
        ordered = sorted(purchases, key=lambda p: (p.purchase_date, p.id or 0), reverse=True)
        return tuple(
            BuildingOilPurchaseItem(
                public_uuid=p.public_uuid,
                purchase_date=p.purchase_date,
                liters=p.liters,
                price_per_liter=p.price_per_liter,
                total_cost=p.total_cost,
                remaining_liters=p.remaining_liters,
                supplier_name=p.supplier_name,
                invoice_number=p.invoice_number,
                billing_year=p.billing_year,
                billing_month=p.billing_month,
                expense_bill_uuid=(
                    uuid_map.get(p.expense_bill_id) if p.expense_bill_id is not None else None
                ),
                before_balance=(
                    balances_by_purchase.get(p.id, {}).get("purchase_before")
                    if p.id is not None
                    else None
                ),
                after_balance=(
                    balances_by_purchase.get(p.id, {}).get("purchase_after")
                    if p.id is not None
                    else None
                ),
            )
            for p in ordered
        )

    @staticmethod
    def _build_oil_balances(
        balances: list[OilTankBalanceRecord],
        *,
        apartment_names: dict[int, str],
        purchases: list[OilPurchaseRecord] = (),
    ) -> tuple[BuildingOilBalanceItem, ...]:
        purchase_uuid_by_id = {p.id: p.public_uuid for p in purchases if p.id is not None}
        ordered = sorted(balances, key=lambda b: (b.measured_at, b.id or 0), reverse=True)
        return tuple(
            BuildingOilBalanceItem(
                public_uuid=b.public_uuid,
                measured_at=b.measured_at,
                level_cm=b.level_cm,
                liters=b.liters,
                measurement_type=b.measurement_type,
                apartment_name=apartment_names.get(b.apartment_id) if b.apartment_id is not None else None,
                estimated_value=b.estimated_value if (
                    (b.apartment_id is None or b.apartment_id in apartment_names)
                    and (b.estimated_value or b.unit_price is not None)
                ) else None,
                notes=b.notes,
                source_purchase_uuid=(
                    purchase_uuid_by_id.get(b.source_purchase_id)
                    if b.source_purchase_id is not None
                    else None
                ),
            )
            for b in ordered
        )
