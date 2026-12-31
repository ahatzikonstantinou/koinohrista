"""ExpensesPresenter — Silo-scoped §9 Expense Bills ViewModel.

Projects allocation profile & method, collection mode (``common_charges`` / ``standalone``),
lifecycle status (``draft`` / ``issued`` / ``void``), submeter reading bases, and decoupled
provider payables/payments without relying on legacy ``category`` or old flags, and without
exposing tenant/owner receipt collections per invoice.

Depends exclusively on repository ports, ``SiloPolicyEngine``, and Pydantic v2 —
zero SQLAlchemy or FastAPI imports.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.domain.building import MeterReadingSnapshotRecord, SubmeterRecord
from app.domain.ledger import ExpenseAllocationRecord, ExpenseBillRecord, ProviderPaymentRecord
from app.engines._common import EngineValidationError, currency_minor_units, quantize_money
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.presenters._helpers import (
    normalize_utc_datetime,
    resolve_building_effective_config,
    resolve_building_in_org,
    resolve_org_and_user,
    resolve_period_bounds,
    resolve_user_locale_inputs,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.ingestion_interfaces import IngestionRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort

_ZERO = Decimal("0.00")
_BLOCKED_ROLES: frozenset[str] = frozenset({"tenant", "co_tenant", "magic_link", "field_staff", "agent"})
_READ_ONLY_ROLES: frozenset[str] = frozenset({"accountant", "emergency_delegate"})

__all__ = [
    "ExpenseAllocationItemViewModel",
    "ExpenseAllocationProfileOption",
    "ExpenseApartmentOption",
    "ExpenseBillItemViewModel",
    "ExpenseMeterBasisViewModel",
    "ExpensesPresenter",
    "ExpensesViewModel",
]


class ExpenseMeterBasisViewModel(BaseModel):
    """Frozen submeter reading basis attached to an expense bill."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    snapshot_uuid: str
    meter_uuid: str | None = None
    meter_code: str | None = None
    apartment_uuid: str
    apartment_name: str | None = None
    reading_date: date
    reading_type: str
    current_reading: Decimal
    base_reading_date: date | None = None
    base_reading_value: Decimal | None = None
    unit: str


class ExpenseAllocationItemViewModel(BaseModel):
    """Per-obligor split on an expense bill (cost-breakdown line or standalone receivable)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    apartment_uuid: str | None = None
    apartment_name: str | None = None
    collection_mode: Literal["common_charges", "standalone"] = "standalone"
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    payer_responsibility: str
    payer_name: str
    share_pct: Decimal
    currency: str = "EUR"
    amount_due: Decimal
    paid_amount: Decimal | None = None
    balance_due: Decimal | None = None
    status: str | None = None
    due_date: date | None = None
    meter_reading_snapshot_uuid: str | None = None


class ExpenseAllocationProfileOption(BaseModel):
    """Allocation profile option for creating/editing expense bills."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    name: str
    allocation_method: str
    default_collection_mode: Literal["common_charges", "standalone"] = "common_charges"
    is_default: bool = False


class ExpenseApartmentOption(BaseModel):
    """Silo-visible apartment option for filtering or targeting standalone bills."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    name: str
    floor: str | None = None
    can_write: bool = False


class ExpenseBillItemViewModel(BaseModel):
    """Single Silo-scoped §9 expense bill projection with provider payable summary."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    apartment_uuid: str | None = None
    apartment_name: str | None = None
    allocation_profile_uuid: str | None = None
    allocation_profile_name: str | None = None
    allocation_method: str | None = None
    oil_settlement_uuid: str | None = None
    manual_amounts: dict[str, str] | None = None
    title: str
    payer_responsibility: str
    collection_mode: Literal["common_charges", "standalone"]
    status: Literal["draft", "issued", "void"]
    silo: Literal["building", "ownership"]
    beneficiary_type: Literal["building", "unit_owner"]
    billing_year: int
    billing_month: int
    bill_date: date | None = None
    due_date: date | None = None
    issued_at: datetime | None = None
    reminder_start_date: date | None = None
    provider_name: str | None = None
    provider_paid_date: date | None = None
    provider_paid_amount: Decimal = _ZERO
    provider_balance_due: Decimal = _ZERO
    provider_payment_status: Literal["unpaid", "partially_paid", "paid"] = "unpaid"
    provider_payments_count: int = 0
    is_future: bool = False
    currency_original: str = "EUR"
    amount_original: Decimal
    exchange_rate_to_base: Decimal = Decimal("1.000000")
    base_currency: str = "EUR"
    amount_base: Decimal
    has_receipt: bool = False
    receipt_download_url: str | None = None
    ingestion_source: str = "manual"
    verification_status: str = "verified"
    contract_number: str | None = None
    payment_reference_code: str | None = None
    notes: str | None = None
    lease_uuid: str | None = None
    entry_direction: Literal["charge", "refund"] = "charge"
    origin_type: str = "manual"
    manual_override: bool = False
    desync_warning: str | None = None
    meter_bases: tuple[ExpenseMeterBasisViewModel, ...] = ()
    allocations: tuple[ExpenseAllocationItemViewModel, ...] = ()
    can_write: bool = False


class ExpensesViewModel(BaseModel):
    """Top-level Silo-scoped Expenses ViewModel for a building."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    building_uuid: str
    building_name: str
    active_role: str
    effective_role: str
    billing_year: int
    billing_month: int | None = None
    scope: Literal["period", "year", "range", "all"] = "period"
    date_from: date | None = None
    date_to: date | None = None
    base_currency: str = "EUR"
    can_write: bool = False
    can_write_building: bool = False
    can_write_ownership: bool = False
    total_amount_base: Decimal = _ZERO
    common_charges_total: Decimal = _ZERO
    standalone_total: Decimal = _ZERO
    total_provider_paid: Decimal = _ZERO
    total_provider_balance_due: Decimal = _ZERO
    future_count: int = 0
    draft_count: int = 0
    issued_count: int = 0
    unpaid_provider_count: int = 0
    pending_ocr_jobs_count: int = 0
    allocation_profiles: tuple[ExpenseAllocationProfileOption, ...] = ()
    apartments: tuple[ExpenseApartmentOption, ...] = ()
    items: tuple[ExpenseBillItemViewModel, ...] = ()


def _derive_provider_payment_summary(
    bill: ExpenseBillRecord,
    payments: list[ProviderPaymentRecord],
    *,
    decimals: int,
) -> tuple[Decimal, Decimal, Literal["unpaid", "partially_paid", "paid"], int]:
    """Compute signed net paid, payable balance, status, and count for one bill's provider."""
    zero = quantize_money(Decimal("0"), decimals=decimals)
    amt_base = quantize_money(bill.amount_base, decimals=decimals)
    if bill.status == "void":
        return zero, zero, "paid", len(payments)

    bill_currency = bill.currency_original if bill.amount_original is not None else bill.base_currency
    bill_eff = quantize_money(
        bill.amount_original if bill.amount_original is not None else bill.amount_base,
        decimals=currency_minor_units(bill_currency),
    )
    net_paid_eff = sum(
        (-p.amount if p.reverses_id is not None else p.amount for p in payments),
        Decimal("0"),
    )
    fx = bill.exchange_rate_to_base if bill.exchange_rate_to_base is not None else Decimal("1")
    net_paid_base = quantize_money(
        net_paid_eff * fx if bill.amount_original is not None and bill_currency != bill.base_currency else net_paid_eff,
        decimals=decimals,
    )
    if net_paid_base < zero:
        net_paid_base = zero

    if payments:
        bal = max(zero, quantize_money(amt_base - net_paid_base, decimals=decimals))
        if bal == zero and bill_eff > zero:
            status_lit: Literal["unpaid", "partially_paid", "paid"] = "paid"
        elif net_paid_base > zero:
            status_lit = "partially_paid"
        else:
            status_lit = "unpaid"
        return net_paid_base, bal, status_lit, len(payments)

    # Fallback when no ProviderPaymentRecord rows exist yet (legacy date-only marker)
    if bill.provider_paid_date is not None:
        return amt_base, zero, "paid", 0
    return zero, amt_base, "unpaid", 0


class ExpensesPresenter:
    """Pure hexagonal presenter assembling the Silo-scoped §9 Expenses ViewModel."""

    def __init__(
        self,
        *,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        ledger_repo: LedgerRepositoryPort,
        ingestion_repo: IngestionRepositoryPort | None = None,
        policy_engine: SiloPolicyEngine,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._ledger_repo = ledger_repo
        self._ingestion_repo = ingestion_repo
        self._policy_engine = policy_engine

    def _eval_silo(
        self,
        actor: ActorContext,
        silo: DataSilo,
        target: PolicyTarget,
        mode: AccessMode,
        as_of: datetime,
    ) -> tuple[bool, str | None]:
        try:
            dec = self._policy_engine.evaluate(actor, silo, target, mode, as_of=as_of)
            return True, dec.effective_role
        except SiloAccessDeniedError:
            return False, None

    def _count_pending_ocr(
        self,
        *,
        org_id: int,
        building_id: int,
        has_building_read: bool,
        ownership_apt_ids: set[int],
    ) -> int:
        if self._ingestion_repo is None:
            return 0
        seen: set[str] = set()
        if has_building_read:
            for job in self._ingestion_repo.list_ingestion_jobs(
                org_id, scope_type="building", scope_id=building_id, status="pending_review"
            ):
                seen.add(job.public_uuid)
        for apt_id in sorted(ownership_apt_ids):
            for job in self._ingestion_repo.list_ingestion_jobs(
                org_id, scope_type="apartment", scope_id=apt_id, status="pending_review"
            ):
                seen.add(job.public_uuid)
        return len(seen)

    def _load_meter_bases_for_bills(
        self,
        *,
        org_id: int,
        building_id: int,
        visible_bill_ids: set[int],
        apt_by_id: dict[int, object],
    ) -> tuple[dict[int, list[ExpenseMeterBasisViewModel]], dict[int, str]]:
        """Load submeter reading snapshots linked to visible bills in one building pass."""
        bases_by_bill: dict[int, list[ExpenseMeterBasisViewModel]] = defaultdict(list)
        snap_uuid_by_id: dict[int, str] = {}
        submeters = self._building_repo.list_submeters_for_building(
            building_id, organization_id=org_id, active_only=False
        )
        if not submeters:
            return bases_by_bill, snap_uuid_by_id

        meter_by_id: dict[int, SubmeterRecord] = {m.id: m for m in submeters if m.id is not None}
        all_snaps: dict[int, MeterReadingSnapshotRecord] = {}
        for meter in submeters:
            if meter.id is None:
                continue
            for snap in self._building_repo.list_meter_reading_snapshots(
                meter.id, organization_id=org_id, building_id=building_id
            ):
                if snap.id is not None:
                    all_snaps[snap.id] = snap
                    snap_uuid_by_id[snap.id] = snap.public_uuid

        for snap in all_snaps.values():
            if snap.expense_bill_id is None or snap.expense_bill_id not in visible_bill_ids:
                continue
            meter = meter_by_id.get(snap.meter_id)
            apt = apt_by_id.get(snap.apartment_id)
            if apt is None:
                continue
            base_snap = all_snaps.get(snap.base_reading_id) if snap.base_reading_id is not None else None
            bases_by_bill[snap.expense_bill_id].append(
                ExpenseMeterBasisViewModel(
                    snapshot_uuid=snap.public_uuid,
                    meter_uuid=meter.public_uuid if meter is not None else None,
                    meter_code=meter.meter_code if meter is not None else None,
                    apartment_uuid=apt.public_uuid,  # type: ignore[attr-defined]
                    apartment_name=apt.name,  # type: ignore[attr-defined]
                    reading_date=snap.reading_date,
                    reading_type=snap.reading_type,
                    current_reading=snap.current_reading,
                    base_reading_date=base_snap.reading_date if base_snap is not None else None,
                    base_reading_value=base_snap.current_reading if base_snap is not None else None,
                    unit=snap.unit,
                )
            )
        return bases_by_bill, snap_uuid_by_id

    def present(
        self,
        actor: ActorContext,
        *,
        building_uuid: str,
        year: int | None = None,
        month: int | None = None,
        scope: Literal["period", "year", "range", "all"] = "period",
        date_from: date | None = None,
        date_to: date | None = None,
        collection_mode: Literal["common_charges", "standalone"] | None = None,
        status: Literal["draft", "issued", "void"] | None = None,
        future_only: bool = False,
        unpaid_provider_only: bool = False,
        apartment_uuid: str | None = None,
        as_of: datetime | None = None,
    ) -> ExpensesViewModel:
        """Assemble the Silo-filtered ``ExpensesViewModel`` for ``building_uuid``."""
        now = normalize_utc_datetime(as_of)
        ref_date = now.date()
        normalized_role = actor.active_role.strip().lower()
        if actor.is_magic_link or normalized_role in _BLOCKED_ROLES:
            raise SiloAccessDeniedError("Target not found.")
        if scope not in ("period", "year", "range", "all"):
            raise EngineValidationError(f"Unsupported scope {scope!r}.")
        if date_from is not None and date_to is not None and date_from > date_to:
            raise EngineValidationError("date_from must not be after date_to.")

        target_year, target_month, _, _ = resolve_period_bounds(
            year=year, month=month, reference_date=ref_date
        )
        effective_month = target_month if scope == "period" else None

        org, user = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        building = resolve_building_in_org(
            building_repo=self._building_repo, org_id=org.id, building_uuid=building_uuid
        )
        assert building.id is not None

        _, user_locale = resolve_user_locale_inputs(actor=actor, user=user)
        eff_cfg = resolve_building_effective_config(building=building, user_locale_input=user_locale)
        base_currency = eff_cfg.base_currency
        decimals = currency_minor_units(base_currency)
        zero = quantize_money(Decimal("0"), decimals=decimals)

        all_apts = [
            a
            for a in self._building_repo.list_apartments_for_building(
                building.id, organization_id=org.id, active_only=True
            )
            if a.id is not None
        ]
        apt_by_id = {a.id: a for a in all_apts if a.id is not None}

        bld_target = PolicyTarget(building_uuid=building.public_uuid)
        has_bld_read, bld_eff_role = self._eval_silo(
            actor, DataSilo.BUILDING_SILO, bld_target, AccessMode.READ, now
        )
        has_bld_write, _ = self._eval_silo(
            actor, DataSilo.BUILDING_SILO, bld_target, AccessMode.WRITE, now
        )

        ownership_read_ids: set[int] = set()
        ownership_write_ids: set[int] = set()
        own_eff_role: str | None = None
        for apt in all_apts:
            assert apt.id is not None
            tgt = PolicyTarget(building_uuid=building.public_uuid, apartment_uuid=apt.public_uuid)
            can_r, r_role = self._eval_silo(actor, DataSilo.OWNERSHIP_SILO, tgt, AccessMode.READ, now)
            if can_r:
                ownership_read_ids.add(apt.id)
                if own_eff_role is None and r_role is not None:
                    own_eff_role = r_role
                can_w, _ = self._eval_silo(actor, DataSilo.OWNERSHIP_SILO, tgt, AccessMode.WRITE, now)
                if can_w:
                    ownership_write_ids.add(apt.id)

        if not has_bld_read and not ownership_read_ids:
            raise SiloAccessDeniedError("Target not found.")

        effective_role = bld_eff_role or own_eff_role or normalized_role
        is_ro_role = normalized_role in _READ_ONLY_ROLES
        can_write_building = has_bld_write and not is_ro_role
        can_write_ownership = bool(ownership_write_ids) and not is_ro_role

        filter_apt_id: int | None = None
        if apartment_uuid is not None:
            matched = next((a for a in all_apts if a.public_uuid == apartment_uuid.strip()), None)
            if matched is None or matched.id is None:
                raise SiloAccessDeniedError("Target not found.")
            if not has_bld_read and matched.id not in ownership_read_ids:
                raise SiloAccessDeniedError("Target not found.")
            filter_apt_id = matched.id

        profiles = self._building_repo.list_allocation_profiles_for_building(building.id, organization_id=org.id)
        prof_by_id = {p.id: p for p in profiles if p.id is not None}

        query_year = target_year if scope in ("period", "year") else None
        raw_bills = self._ledger_repo.list_expense_bills(
            building.id,
            billing_year=query_year,
            billing_month=effective_month,
            collection_mode=collection_mode,
            status=status,
            apartment_id=filter_apt_id,
            organization_id=org.id,
        )

        visible_bills: list[ExpenseBillRecord] = []
        for bill in raw_bills:
            if scope == "range":
                eff_date = bill.bill_date or date(bill.billing_year, bill.billing_month, 1)
                if date_from is not None and eff_date < date_from:
                    continue
                if date_to is not None and eff_date > date_to:
                    continue
            if bill.collection_mode == "common_charges":
                if not has_bld_read:
                    continue
            elif bill.silo == "ownership":
                if bill.apartment_id not in ownership_read_ids:
                    continue
            else:
                if not has_bld_read and bill.apartment_id not in ownership_read_ids:
                    continue
            visible_bills.append(bill)

        visible_bill_ids = [b.id for b in visible_bills if b.id is not None]
        visible_bill_id_set = set(visible_bill_ids)
        settlement_uuids: dict[int, str] = {}
        if can_write_building:
            oil_bills = {
                b.id: b.origin_type for b in visible_bills
                if b.id is not None and b.silo == "building" and b.status != "void"
                and b.origin_type in {"oil_move_in", "oil_move_out"}
            }
            if oil_bills:
                settlement_uuids = {
                    row.expense_bill_id: row.public_uuid
                    for row in self._building_repo.list_oil_tank_settlements(
                        organization_id=org.id, building_id=building.id, expense_bill_ids=list(oil_bills)
                    )
                    if row.status != "void" and row.expense_bill_id is not None
                    and oil_bills.get(row.expense_bill_id) == f"oil_{row.settlement_type}"
                }

        provider_payments_by_bill: dict[int, list[ProviderPaymentRecord]] = defaultdict(list)
        if visible_bill_ids:
            for pp in self._ledger_repo.list_provider_payments(
                organization_id=org.id, expense_bill_ids=visible_bill_ids
            ):
                provider_payments_by_bill[pp.expense_bill_id].append(pp)

        allocs_by_bill: dict[int, list[ExpenseAllocationRecord]] = defaultdict(list)
        if visible_bill_ids:
            for alloc in self._ledger_repo.list_expense_allocations(
                organization_id=org.id, expense_bill_ids=visible_bill_ids
            ):
                if normalized_role in {"unit_owner", "co_owner"} and alloc.apartment_id not in ownership_read_ids:
                    continue
                allocs_by_bill[alloc.expense_bill_id].append(alloc)

        has_submeter_bill = any(
            b.allocation_profile_id is not None
            and (prof := prof_by_id.get(b.allocation_profile_id)) is not None
            and prof.allocation_method == "submeter"
            for b in visible_bills
        )
        bases_by_bill: dict[int, list[ExpenseMeterBasisViewModel]] = {}
        snap_uuid_by_id: dict[int, str] = {}
        if has_submeter_bill and visible_bill_id_set:
            bases_by_bill, snap_uuid_by_id = self._load_meter_bases_for_bills(
                org_id=org.id,
                building_id=building.id,
                visible_bill_ids=visible_bill_id_set,
                apt_by_id=apt_by_id,
            )

        need_lease_uuids = any(b.lease_id is not None for b in visible_bills)
        need_payer_uuids = any(
            a.lease_payer_id is not None for rows in allocs_by_bill.values() for a in rows
        )
        need_owner_uuids = any(
            a.unit_owner_id is not None for rows in allocs_by_bill.values() for a in rows
        )
        lease_uuid_by_id: dict[int, str] = {}
        payer_uuid_by_id: dict[int, str] = {}
        owner_uuid_by_id: dict[int, str] = {}
        if need_lease_uuids or need_payer_uuids or need_owner_uuids:
            touched_apt_ids = {
                b.apartment_id for b in visible_bills if b.apartment_id is not None
            } | {
                a.apartment_id for rows in allocs_by_bill.values() for a in rows
            }
            for apt_id in touched_apt_ids:
                if need_lease_uuids or need_payer_uuids:
                    for ls in self._building_repo.list_leases_for_apartment(
                        apt_id, organization_id=org.id
                    ):
                        if ls.id is not None:
                            lease_uuid_by_id[ls.id] = ls.public_uuid
                            if need_payer_uuids:
                                for lp in self._building_repo.list_lease_payers(
                                    ls.id, organization_id=org.id, active_only=False
                                ):
                                    if lp.id is not None:
                                        payer_uuid_by_id[lp.id] = lp.public_uuid
                if need_owner_uuids:
                    for uo in self._building_repo.list_unit_owners_for_apartment(
                        apt_id, organization_id=org.id, active_only=False
                    ):
                        if uo.id is not None:
                            owner_uuid_by_id[uo.id] = uo.public_uuid

        future_count = sum(1 for b in visible_bills if b.bill_date is None)
        draft_count = sum(1 for b in visible_bills if b.status == "draft")
        issued_count = sum(1 for b in visible_bills if b.status == "issued")
        unpaid_provider_count = 0

        items: list[ExpenseBillItemViewModel] = []
        total_base = zero
        common_total = zero
        standalone_total = zero
        total_provider_paid = zero
        total_provider_balance = zero

        for bill in visible_bills:
            assert bill.id is not None
            bill_decimals = currency_minor_units(bill.base_currency or base_currency)
            pp_paid, pp_bal, pp_status, pp_count = _derive_provider_payment_summary(
                bill, provider_payments_by_bill.get(bill.id, []), decimals=bill_decimals
            )
            if bill.status != "void" and pp_bal > zero:
                unpaid_provider_count += 1
            if future_only and bill.bill_date is not None:
                continue
            if unpaid_provider_only and (bill.status == "void" or pp_bal <= zero):
                continue

            apt = apt_by_id.get(bill.apartment_id) if bill.apartment_id is not None else None
            prof = prof_by_id.get(bill.allocation_profile_id) if bill.allocation_profile_id is not None else None
            amt = quantize_money(bill.amount_base, decimals=bill_decimals)
            if bill.status != "void":
                total_base += amt
                total_provider_paid += pp_paid
                total_provider_balance += pp_bal
                if bill.collection_mode == "common_charges":
                    common_total += amt
                else:
                    standalone_total += amt

            if bill.collection_mode == "common_charges" or bill.silo == "building":
                item_writable = can_write_building
            else:
                item_writable = (not is_ro_role) and (bill.apartment_id in ownership_write_ids)

            mode_lit: Literal["common_charges", "standalone"] = (
                "standalone" if bill.collection_mode == "standalone" else "common_charges"
            )
            status_lit: Literal["draft", "issued", "void"] = (
                "issued" if bill.status == "issued" else ("void" if bill.status == "void" else "draft")
            )
            silo_lit: Literal["building", "ownership"] = "ownership" if bill.silo == "ownership" else "building"
            beneficiary_lit: Literal["building", "unit_owner"] = (
                "unit_owner" if bill.beneficiary_type == "unit_owner" else "building"
            )

            orig_currency = bill.currency_original or base_currency
            orig_decimals = currency_minor_units(orig_currency)
            orig_amt = quantize_money(
                bill.amount_original if bill.amount_original is not None else bill.amount_base,
                decimals=orig_decimals,
            )

            alloc_vms: list[ExpenseAllocationItemViewModel] = []
            for a in allocs_by_bill.get(bill.id, ()):
                a_dec = currency_minor_units(a.currency or base_currency)
                a_mode: Literal["common_charges", "standalone"] = (
                    "common_charges" if a.collection_mode == "common_charges" else "standalone"
                )
                is_cost_line = a_mode == "common_charges"
                a_apt = apt_by_id.get(a.apartment_id)
                alloc_vms.append(
                    ExpenseAllocationItemViewModel(
                        public_uuid=a.public_uuid,
                        apartment_uuid=a_apt.public_uuid if a_apt is not None else None,
                        apartment_name=a_apt.name if a_apt is not None else None,
                        collection_mode=a_mode,
                        lease_payer_uuid=(
                            payer_uuid_by_id.get(a.lease_payer_id)
                            if a.lease_payer_id is not None
                            else None
                        ),
                        unit_owner_uuid=(
                            owner_uuid_by_id.get(a.unit_owner_id)
                            if a.unit_owner_id is not None
                            else None
                        ),
                        payer_responsibility=a.payer_responsibility,
                        payer_name=a.payer_name,
                        share_pct=a.share_pct,
                        currency=a.currency,
                        amount_due=quantize_money(a.amount_due, decimals=a_dec),
                        paid_amount=None if is_cost_line else quantize_money(a.amount_paid, decimals=a_dec),
                        balance_due=None if is_cost_line else quantize_money(a.balance_due, decimals=a_dec),
                        status=None if is_cost_line else a.status,
                        due_date=a.due_date,
                        meter_reading_snapshot_uuid=(
                            snap_uuid_by_id.get(a.meter_reading_snapshot_id)
                            if a.meter_reading_snapshot_id is not None
                            else None
                        ),
                    )
                )

            items.append(
                ExpenseBillItemViewModel(
                    public_uuid=bill.public_uuid,
                    building_uuid=building.public_uuid,
                    apartment_uuid=apt.public_uuid if apt is not None else None,
                    apartment_name=apt.name if apt is not None else None,
                    allocation_profile_uuid=prof.public_uuid if prof is not None else None,
                    allocation_profile_name=prof.name if prof is not None else None,
                    allocation_method=prof.allocation_method if prof is not None else ("manual" if bill.manual_amounts else None),
                    manual_amounts=bill.manual_amounts if item_writable else None,
                    oil_settlement_uuid=settlement_uuids.get(bill.id),
                    title=bill.title,
                    payer_responsibility=bill.payer_responsibility,
                    collection_mode=mode_lit,
                    status=status_lit,
                    silo=silo_lit,
                    beneficiary_type=beneficiary_lit,
                    billing_year=bill.billing_year,
                    billing_month=bill.billing_month,
                    bill_date=bill.bill_date,
                    due_date=bill.due_date,
                    issued_at=bill.issued_at,
                    reminder_start_date=bill.reminder_start_date,
                    provider_name=bill.provider_name,
                    provider_paid_date=bill.provider_paid_date,
                    provider_paid_amount=pp_paid,
                    provider_balance_due=pp_bal,
                    provider_payment_status=pp_status,
                    provider_payments_count=pp_count,
                    is_future=bill.bill_date is None,
                    currency_original=orig_currency,
                    amount_original=orig_amt,
                    exchange_rate_to_base=bill.exchange_rate_to_base,
                    base_currency=bill.base_currency or base_currency,
                    amount_base=amt,
                    has_receipt=bool(bill.receipt_document_path),
                    receipt_download_url=(
                        f"/api/v2/expenses/{bill.public_uuid}/receipt" if bill.receipt_document_path else None
                    ),
                    ingestion_source=bill.ingestion_source,
                    verification_status=bill.verification_status,
                    contract_number=bill.contract_number,
                    payment_reference_code=bill.payment_reference_code,
                    notes=bill.notes,
                    lease_uuid=lease_uuid_by_id.get(bill.lease_id) if bill.lease_id is not None else None,
                    entry_direction="refund" if bill.entry_direction == "refund" else "charge",
                    origin_type=bill.origin_type,
                    manual_override=bool(bill.manual_override),
                    desync_warning="manual_override_desynced" if bill.manual_override else None,
                    meter_bases=tuple(bases_by_bill.get(bill.id, ())),
                    allocations=tuple(alloc_vms),
                    can_write=item_writable,
                )
            )

        apt_options = tuple(
            ExpenseApartmentOption(
                public_uuid=a.public_uuid,
                name=a.name,
                floor=a.floor,
                can_write=(not is_ro_role) and (a.id in ownership_write_ids),
            )
            for a in all_apts
            if a.id is not None and (has_bld_read or a.id in ownership_read_ids)
        )
        prof_options = tuple(
            ExpenseAllocationProfileOption(
                public_uuid=p.public_uuid,
                name=p.name,
                allocation_method=p.allocation_method,
                default_collection_mode=(
                    "standalone" if p.default_collection_mode == "standalone" else "common_charges"
                ),
                is_default=p.is_default,
            )
            for p in profiles
        )

        return ExpensesViewModel(
            organization_uuid=org.public_uuid,
            building_uuid=building.public_uuid,
            building_name=building.name,
            active_role=normalized_role,
            effective_role=effective_role,
            billing_year=target_year,
            billing_month=effective_month,
            scope=scope,
            date_from=date_from if scope == "range" else None,
            date_to=date_to if scope == "range" else None,
            base_currency=base_currency,
            can_write=can_write_building or can_write_ownership,
            can_write_building=can_write_building,
            can_write_ownership=can_write_ownership,
            total_amount_base=quantize_money(total_base, decimals=decimals),
            common_charges_total=quantize_money(common_total, decimals=decimals),
            standalone_total=quantize_money(standalone_total, decimals=decimals),
            total_provider_paid=quantize_money(total_provider_paid, decimals=decimals),
            total_provider_balance_due=quantize_money(total_provider_balance, decimals=decimals),
            future_count=future_count,
            draft_count=draft_count,
            issued_count=issued_count,
            unpaid_provider_count=unpaid_provider_count,
            pending_ocr_jobs_count=self._count_pending_ocr(
                org_id=org.id,
                building_id=building.id,
                has_building_read=has_bld_read,
                ownership_apt_ids=ownership_read_ids,
            ),
            allocation_profiles=prof_options,
            apartments=apt_options,
            items=tuple(items),
        )
