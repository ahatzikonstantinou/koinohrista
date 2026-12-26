"""LeasesPresenter — Silo-scoped Leases & Lease Payers ViewModel.

Depends exclusively on repository ports (``IAMRepositoryPort``, ``BuildingRepositoryPort``),
``SiloPolicyEngine``, ``CountryRegistry``, and Pydantic v2 — zero SQLAlchemy or FastAPI imports.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.countries import CountryPackError, CountryRegistry
from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilTankSettlementRecord,
)
from app.domain.ledger import ExpenseAllocationRecord, ExpenseBillRecord
from app.domain.rent import LeaseRentTermRecord
from app.engines._billing_rules import property_local_date, resolve_property_time_zone
from app.engines._common import quantize_money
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
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort

LeaseStatus = Literal["active", "upcoming", "expired", "terminated"]

_ZERO = Decimal("0.00")
_OIL_ORIGIN_TYPES: frozenset[str] = frozenset({"oil_purchase", "oil_move_in", "oil_move_out"})
_BLOCKED_ROLES: frozenset[str] = frozenset(
    {"building_admin", "field_staff", "agent", "tenant", "co_tenant", "magic_link"}
)
_WRITE_ROLES: frozenset[str] = frozenset({"org_admin", "unit_owner", "co_owner", "property_manager"})

__all__ = [
    "LeaseApartmentOption",
    "LeaseItemViewModel",
    "LeaseOilExpenseItem",
    "LeaseOilSettlementItem",
    "LeaseOilSettlementPayerItem",
    "LeasePayerItem",
    "LeaseRentTermItem",
    "LeaseStrategyOption",
    "LeaseWriteCapabilities",
    "LeaseStatus",
    "LeasesPresenter",
    "LeasesViewModel",
]


class LeaseOilSettlementPayerItem(BaseModel):
    """Per-payer oil Move-In/Move-Out settlement allocation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    lease_payer_uuid: str
    payer_name: str
    split_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal


class LeaseOilSettlementItem(BaseModel):
    """Move-In or Move-Out oil tank settlement attached to a lease."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    settlement_type: str
    settlement_date: date
    remaining_liters: Decimal
    share_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal
    currency: str = "EUR"
    status: str
    manual_override: bool = False
    desync_warning: str | None = None
    expense_bill_uuid: str | None = None
    payers: tuple[LeaseOilSettlementPayerItem, ...] = ()


class LeaseOilExpenseItem(BaseModel):
    """Open oil expense balance scoped to a lease payer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    title: str
    origin_type: str
    entry_direction: str = "charge"
    billing_year: int
    billing_month: int
    currency: str = "EUR"
    total_amount: Decimal
    paid_amount: Decimal = _ZERO
    balance_due: Decimal
    manual_override: bool = False
    desync_warning: str | None = None
    lease_payer_uuid: str | None = None
    payer_name: str | None = None
    allocation_profile_uuid: str | None = None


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
    valid_from: date | None = None
    valid_to: date | None = None


class LeaseStrategyOption(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    default: object
    allowed: tuple[object, ...] = ()
    minimum: int | None = None
    maximum: int | None = None
    override_at: tuple[str, ...] = ()


class LeaseRentTermItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    lease_uuid: str
    monthly_amount: Decimal
    valid_from: date
    valid_to: date | None = None
    coverage_from: date | None = None
    coverage_to: date | None = None
    currency: str
    billing_cycle: str
    cycle: dict[str, int | str] | None = None
    due_day: int
    proration_strategy: str
    clause_code: str | None = None


class LeaseWriteCapabilities(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    can_create: bool = False
    can_update: bool = False
    can_renew: bool = False
    can_terminate: bool = False
    can_manage_payers: bool = False
    can_manage_terms: bool = False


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
    write_capabilities: LeaseWriteCapabilities = LeaseWriteCapabilities()
    allowed_strategies: dict[str, LeaseStrategyOption] = Field(default_factory=dict)
    active_term: LeaseRentTermItem | None = None
    rent_terms: tuple[LeaseRentTermItem, ...] = ()
    payers: tuple[LeasePayerItem, ...] = ()
    oil_settlements: tuple[LeaseOilSettlementItem, ...] = ()
    open_oil_expenses: tuple[LeaseOilExpenseItem, ...] = ()
    open_oil_totals_by_currency: dict[str, Decimal] = Field(default_factory=dict)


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
    property_today: date
    allowed_strategies: dict[str, LeaseStrategyOption] = Field(default_factory=dict)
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
        rent_repo: RentRepositoryPort,
        ledger_repo: LedgerRepositoryPort | None = None,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._policy_engine = policy_engine
        self._rent_repo = rent_repo
        self._ledger_repo = ledger_repo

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
        ref_date = property_local_date(now, resolve_property_time_zone({"time_zone": building.time_zone}))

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
        strategies = self._allowed_strategies(building, as_of=ref_date)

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
        lease_ids = tuple(ls.id for ls in raw_leases if ls.id is not None)
        rent_terms = self._rent_repo.list_rent_terms(org.id, lease_ids=lease_ids)
        terms_by_lease: dict[int, list[LeaseRentTermRecord]] = {}
        for term in rent_terms:
            terms_by_lease.setdefault(term.lease_id, []).append(term)

        settlements_by_lease: dict[int, list[OilTankSettlementRecord]] = defaultdict(list)
        if lease_ids:
            for st in self._building_repo.list_oil_tank_settlements(
                organization_id=org.id, lease_ids=lease_ids
            ):
                settlements_by_lease[st.lease_id].append(st)

        oil_bills_by_lease: dict[int, list[ExpenseBillRecord]] = defaultdict(list)
        bill_uuid_by_id: dict[int, str] = {}
        profile_uuid_by_id: dict[int, str] = {}
        allocs_by_bill: dict[int, list[ExpenseAllocationRecord]] = defaultdict(list)
        if self._ledger_repo is not None and lease_ids:
            lease_id_set = set(lease_ids)
            all_bills = self._ledger_repo.list_expense_bills(building.id, organization_id=org.id)
            oil_bill_ids: list[int] = []
            for bill in all_bills:
                if bill.id is not None:
                    bill_uuid_by_id[bill.id] = bill.public_uuid
                if bill.lease_id in lease_id_set and bill.origin_type in _OIL_ORIGIN_TYPES:
                    oil_bills_by_lease[bill.lease_id].append(bill)
                    if bill.id is not None:
                        oil_bill_ids.append(bill.id)
            if oil_bill_ids:
                profile_uuid_by_id = {
                    p.id: p.public_uuid
                    for p in self._building_repo.list_allocation_profiles_for_building(building.id, organization_id=org.id)
                    if p.id is not None
                }
                for alloc in self._ledger_repo.list_expense_allocations(
                    organization_id=org.id, expense_bill_ids=oil_bill_ids
                ):
                    allocs_by_bill[alloc.expense_bill_id].append(alloc)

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
                lease.id, organization_id=org.id, active_only=False
            )
            payer_by_id = {p.id: p for p in payers if p.id is not None}
            oil_settlement_items = self._build_oil_settlement_items(
                settlements=settlements_by_lease.get(lease.id, ()),
                payer_by_id=payer_by_id,
                bill_uuid_by_id=bill_uuid_by_id,
            )
            open_oil_items = self._build_open_oil_expense_items(
                bills=oil_bills_by_lease.get(lease.id, ()),
                allocs_by_bill=allocs_by_bill,
                payer_by_id=payer_by_id,
                profile_uuid_by_id=profile_uuid_by_id,
            )
            item = self._build_lease_item(
                lease=lease,
                apartment=apt,
                building_uuid=building.public_uuid,
                payers=payers,
                ref_date=ref_date,
                can_write=can_write_role and (apt.id in scope.writable_apartment_ids),
                terms=terms_by_lease.get(lease.id, []),
                allowed_strategies=strategies,
                oil_settlements=oil_settlement_items,
                open_oil_expenses=open_oil_items,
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
            property_today=ref_date,
            allowed_strategies=strategies,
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

    @staticmethod
    def _build_oil_settlement_items(
        *,
        settlements: list[OilTankSettlementRecord] | tuple[OilTankSettlementRecord, ...],
        payer_by_id: dict[int, LeasePayerRecord],
        bill_uuid_by_id: dict[int, str],
    ) -> tuple[LeaseOilSettlementItem, ...]:
        ordered = sorted(
            settlements, key=lambda s: (s.settlement_date, s.id or 0), reverse=True
        )
        items: list[LeaseOilSettlementItem] = []
        for st in ordered:
            payer_rows = tuple(
                LeaseOilSettlementPayerItem(
                    public_uuid=sp.public_uuid,
                    lease_payer_uuid=(
                        payer_by_id[sp.lease_payer_id].public_uuid
                        if sp.lease_payer_id in payer_by_id
                        else ""
                    ),
                    payer_name=sp.payer_name or (
                        payer_by_id[sp.lease_payer_id].payer_name
                        if sp.lease_payer_id in payer_by_id
                        else ""
                    ),
                    split_pct=sp.split_pct,
                    gross_amount=quantize_money(sp.gross_amount, currency=st.currency),
                    offset_amount=quantize_money(sp.offset_amount, currency=st.currency),
                    net_amount=quantize_money(sp.net_amount, currency=st.currency),
                )
                for sp in st.payers
            )
            items.append(
                LeaseOilSettlementItem(
                    public_uuid=st.public_uuid,
                    settlement_type=st.settlement_type,
                    settlement_date=st.settlement_date,
                    remaining_liters=st.remaining_liters,
                    share_pct=st.share_pct,
                    gross_amount=quantize_money(st.gross_amount, currency=st.currency),
                    offset_amount=quantize_money(st.offset_amount, currency=st.currency),
                    net_amount=quantize_money(st.net_amount, currency=st.currency),
                    currency=st.currency,
                    status=st.status,
                    manual_override=bool(st.manual_override),
                    desync_warning="manual_override_desynced" if st.manual_override else None,
                    expense_bill_uuid=(
                        bill_uuid_by_id.get(st.expense_bill_id)
                        if st.expense_bill_id is not None
                        else None
                    ),
                    payers=payer_rows,
                )
            )
        return tuple(items)

    @staticmethod
    def _build_open_oil_expense_items(
        *,
        bills: list[ExpenseBillRecord] | tuple[ExpenseBillRecord, ...],
        allocs_by_bill: dict[int, list[ExpenseAllocationRecord]],
        payer_by_id: dict[int, LeasePayerRecord],
        profile_uuid_by_id: Mapping[int, str] = (),  # type: ignore[assignment]
    ) -> tuple[LeaseOilExpenseItem, ...]:
        prof_map = profile_uuid_by_id if isinstance(profile_uuid_by_id, Mapping) else {}
        items: list[LeaseOilExpenseItem] = []
        for bill in bills:
            if (
                bill.id is None
                or bill.collection_mode != "standalone"
                or bill.status != "issued"
                or bill.entry_direction != "charge"
            ):
                continue
            prof_uuid = prof_map.get(bill.allocation_profile_id) if bill.allocation_profile_id is not None else None
            allocs = allocs_by_bill.get(bill.id, [])
            if allocs:
                for alloc in allocs:
                    cur = alloc.currency or bill.base_currency or bill.currency_original
                    bal = quantize_money(alloc.balance_due, currency=cur)
                    if bal <= quantize_money(Decimal("0"), currency=cur) or alloc.status == "paid":
                        continue
                    lp = (
                        payer_by_id.get(alloc.lease_payer_id)
                        if alloc.lease_payer_id is not None
                        else None
                    )
                    items.append(
                        LeaseOilExpenseItem(
                            public_uuid=bill.public_uuid,
                            title=bill.title,
                            origin_type=bill.origin_type,
                            entry_direction=bill.entry_direction,
                            billing_year=bill.billing_year,
                            billing_month=bill.billing_month,
                            currency=cur,
                            total_amount=quantize_money(alloc.amount_due, currency=cur),
                            paid_amount=quantize_money(alloc.amount_paid, currency=cur),
                            balance_due=bal,
                            manual_override=bool(bill.manual_override),
                            desync_warning="manual_override_desynced" if bill.manual_override else None,
                            lease_payer_uuid=lp.public_uuid if lp is not None else None,
                            payer_name=lp.payer_name if lp is not None else alloc.payer_name,
                            allocation_profile_uuid=prof_uuid,
                        )
                    )
            else:
                cur = bill.base_currency or bill.currency_original
                amt = quantize_money(bill.amount_base, currency=cur)
                zero_c = quantize_money(Decimal("0"), currency=cur)
                if amt > zero_c:
                    items.append(
                        LeaseOilExpenseItem(
                            public_uuid=bill.public_uuid,
                            title=bill.title,
                            origin_type=bill.origin_type,
                            entry_direction=bill.entry_direction,
                            billing_year=bill.billing_year,
                            billing_month=bill.billing_month,
                            currency=cur,
                            total_amount=amt,
                            paid_amount=zero_c,
                            balance_due=amt,
                            manual_override=bool(bill.manual_override),
                            desync_warning="manual_override_desynced" if bill.manual_override else None,
                            allocation_profile_uuid=prof_uuid,
                        )
                    )
        return tuple(items)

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
        terms: list[LeaseRentTermRecord],
        allowed_strategies: dict[str, LeaseStrategyOption],
        oil_settlements: tuple[LeaseOilSettlementItem, ...] = (),
        open_oil_expenses: tuple[LeaseOilExpenseItem, ...] = (),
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
                valid_from=p.valid_from,
                valid_to=p.valid_to,
            )
            for p in payers
        )
        term_items = tuple(cls._term_item(term, lease.public_uuid) for term in terms)
        contract_day = max(lease.start_date, min(ref_date, lease.end_date or date.max))
        projected_term = next(
            (term for term in term_items if term.valid_from <= contract_day < (term.valid_to or date.max)),
            None,
        )
        active_term = projected_term if contract_day == ref_date else None
        primary_payer = next((
            p for p in payer_items
            if p.payer_role == "primary_tenant" and (p.is_active or p.valid_to is not None)
            and (p.valid_from or lease.start_date) <= contract_day < (p.valid_to or date.max)
        ), None)
        capabilities = LeaseWriteCapabilities(
            can_create=can_write,
            can_update=can_write and lease.is_active,
            can_renew=can_write and lease.is_active,
            can_terminate=can_write and lease.is_active,
            can_manage_payers=can_write,
            can_manage_terms=can_write and lease.is_active,
        )
        oil_totals: dict[str, Decimal] = {}
        for exp in open_oil_expenses:
            oil_totals[exp.currency] = quantize_money(
                oil_totals.get(exp.currency, Decimal("0")) + exp.balance_due,
                currency=exp.currency,
            )
        return LeaseItemViewModel(
            public_uuid=lease.public_uuid,
            apartment_uuid=apartment.public_uuid,
            apartment_name=apartment.name,
            building_uuid=building_uuid,
            tenant_name=primary_payer.payer_name if primary_payer else lease.tenant_name,
            start_date=lease.start_date,
            end_date=lease.end_date,
            monthly_rent=projected_term.monthly_amount if projected_term else lease.monthly_rent,
            deposit_amount=lease.deposit_amount,
            currency=projected_term.currency if projected_term else lease.currency,
            is_active=lease.is_active,
            status=cls._resolve_status(lease, ref_date=ref_date),
            is_owner_occupied=lease.is_owner_occupied,
            notes=lease.notes,
            can_write=can_write,
            payers=payer_items,
            write_capabilities=capabilities,
            allowed_strategies=allowed_strategies,
            active_term=active_term,
            rent_terms=term_items,
            oil_settlements=oil_settlements,
            open_oil_expenses=open_oil_expenses,
            open_oil_totals_by_currency=oil_totals,
        )

    @staticmethod
    def _term_item(term: LeaseRentTermRecord, lease_uuid: str) -> LeaseRentTermItem:
        return LeaseRentTermItem(
            public_uuid=term.public_uuid,
            lease_uuid=lease_uuid,
            monthly_amount=term.monthly_amount,
            valid_from=term.valid_from,
            valid_to=term.valid_to,
            coverage_from=term.coverage_from,
            coverage_to=term.coverage_to,
            currency=term.currency,
            billing_cycle=term.billing_cycle,
            cycle=term.snapshot.get("cycle"),
            due_day=term.due_day,
            proration_strategy=term.proration_strategy,
            clause_code=term.clause_code,
        )

    @staticmethod
    def _allowed_strategies(
        building: BuildingRecord, *, as_of: date
    ) -> dict[str, LeaseStrategyOption]:
        try:
            resolved = CountryRegistry.resolve(
                building.country_code,
                subdivision=building.subdivision,
                locality=building.locality,
                contract_category="residential",
                reference_date=as_of,
            )
        except CountryPackError:
            return {}
        result: dict[str, LeaseStrategyOption] = {}
        for policy in resolved.applied_rental_policies:
            for name, rule in policy.rent.items():
                result[name] = LeaseStrategyOption(
                    default=dict(rule.default) if isinstance(rule.default, Mapping) else rule.default,
                    allowed=tuple(dict(value) if isinstance(value, Mapping) else value for value in rule.allowed),
                    minimum=rule.minimum,
                    maximum=rule.maximum,
                    override_at=rule.override_at,
                )
        return result
