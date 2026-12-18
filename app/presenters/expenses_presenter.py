"""ExpensesPresenter — Silo-scoped Expense Bills ViewModel.

Depends exclusively on repository ports (``IAMRepositoryPort``, ``BuildingRepositoryPort``,
``LedgerRepositoryPort``, ``IngestionRepositoryPort``), ``SiloPolicyEngine``, ``CountryRegistry``,
and Pydantic v2 — zero SQLAlchemy or FastAPI imports.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.domain.ledger import ExpenseBillRecord
from app.engines._common import EngineValidationError, quantize_money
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
    "ExpenseAllocationProfileOption",
    "ExpenseApartmentOption",
    "ExpenseBillItemViewModel",
    "ExpensesPresenter",
    "ExpensesViewModel",
]


class ExpenseAllocationProfileOption(BaseModel):
    """Allocation profile option for creating/editing common-charge bills."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    name: str
    allocation_method: str
    is_default: bool = False


class ExpenseApartmentOption(BaseModel):
    """Silo-visible apartment option for filtering or creating specific_bill rows."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    name: str
    floor: str | None = None
    can_write: bool = False


class ExpenseBillItemViewModel(BaseModel):
    """Single Silo-scoped expense bill projection."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    apartment_uuid: str | None = None
    apartment_name: str | None = None
    allocation_profile_uuid: str | None = None
    allocation_profile_name: str | None = None
    title: str
    category: str
    payer_responsibility: str
    bill_type: Literal["common_charge", "specific_bill"]
    include_in_monthly_sheet: bool
    track_settlement: bool
    billing_year: int
    billing_month: int
    bill_date: date | None = None
    due_date: date | None = None
    reminder_start_date: date | None = None
    provider_paid_date: date | None = None
    is_future: bool = False
    is_provider_paid: bool = False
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
    common_charge_total: Decimal = _ZERO
    specific_bill_total: Decimal = _ZERO
    future_count: int = 0
    unpaid_provider_count: int = 0
    pending_ocr_jobs_count: int = 0
    allocation_profiles: tuple[ExpenseAllocationProfileOption, ...] = ()
    apartments: tuple[ExpenseApartmentOption, ...] = ()
    items: tuple[ExpenseBillItemViewModel, ...] = ()


class ExpensesPresenter:
    """Pure hexagonal presenter assembling the Silo-scoped Expenses ViewModel."""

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
        bill_type: Literal["common_charge", "specific_bill"] | None = None,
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
            is_common = bool(bill.include_in_monthly_sheet or bill.apartment_id is None)
            if is_common:
                if not has_bld_read:
                    continue
            elif bill.apartment_id not in ownership_read_ids:
                continue
            visible_bills.append(bill)

        future_count = sum(1 for b in visible_bills if b.bill_date is None)
        unpaid_provider_count = sum(1 for b in visible_bills if b.provider_paid_date is None)

        items: list[ExpenseBillItemViewModel] = []
        total_base = _ZERO
        common_total = _ZERO
        specific_total = _ZERO
        for bill in visible_bills:
            is_common = bool(bill.include_in_monthly_sheet or bill.apartment_id is None)
            item_type: Literal["common_charge", "specific_bill"] = "common_charge" if is_common else "specific_bill"
            if bill_type is not None and item_type != bill_type:
                continue
            if future_only and bill.bill_date is not None:
                continue
            if unpaid_provider_only and bill.provider_paid_date is not None:
                continue

            apt = apt_by_id.get(bill.apartment_id) if bill.apartment_id is not None else None
            prof = prof_by_id.get(bill.allocation_profile_id) if bill.allocation_profile_id is not None else None
            amt = quantize_money(bill.amount_base, decimals=2)
            total_base += amt
            if is_common:
                common_total += amt
                item_writable = can_write_building
            else:
                specific_total += amt
                item_writable = (not is_ro_role) and (bill.apartment_id in ownership_write_ids)

            items.append(
                ExpenseBillItemViewModel(
                    public_uuid=bill.public_uuid,
                    building_uuid=building.public_uuid,
                    apartment_uuid=apt.public_uuid if apt is not None else None,
                    apartment_name=apt.name if apt is not None else None,
                    allocation_profile_uuid=prof.public_uuid if prof is not None else None,
                    allocation_profile_name=prof.name if prof is not None else None,
                    title=bill.title,
                    category=bill.category,
                    payer_responsibility=bill.payer_responsibility,
                    bill_type=item_type,
                    include_in_monthly_sheet=bill.include_in_monthly_sheet,
                    track_settlement=bill.track_settlement,
                    billing_year=bill.billing_year,
                    billing_month=bill.billing_month,
                    bill_date=bill.bill_date,
                    due_date=bill.due_date,
                    reminder_start_date=bill.reminder_start_date,
                    provider_paid_date=bill.provider_paid_date,
                    is_future=bill.bill_date is None,
                    is_provider_paid=bill.provider_paid_date is not None,
                    currency_original=bill.currency_original,
                    amount_original=quantize_money(bill.amount_original, decimals=2),
                    exchange_rate_to_base=bill.exchange_rate_to_base,
                    base_currency=bill.base_currency or eff_cfg.base_currency,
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
            base_currency=eff_cfg.base_currency,
            can_write=can_write_building or can_write_ownership,
            can_write_building=can_write_building,
            can_write_ownership=can_write_ownership,
            total_amount_base=quantize_money(total_base, decimals=2),
            common_charge_total=quantize_money(common_total, decimals=2),
            specific_bill_total=quantize_money(specific_total, decimals=2),
            future_count=future_count,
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
