"""ReportsPresenter — Strictly Read-Only Silo-scoped Financial Reports ViewModel.

Projects period (``scope="period"``) and annual (``scope="year"``) financial summaries
for ``accountant``, ``org_admin``, ``building_admin`` (``BUILDING_SILO``) and
``unit_owner`` / ``co_owner`` / ``property_manager`` (``OWNERSHIP_SILO`` — strictly
filtered to their own apartments with 404 Zero Enumeration), plus ready-to-download
``export_xlsx_url``. Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict

from app.domain.ledger import CommonChargeAssessmentRecord, ExpenseBillRecord, PaymentAllocationRecord, PaymentRecord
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
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort

_ZERO = Decimal("0.00")
_HUNDRED = Decimal("100")
_BLOCKED_ROLES: frozenset[str] = frozenset({"tenant", "co_tenant", "magic_link", "field_staff", "agent"})
_OWNERSHIP_FOCUSED_ROLES: frozenset[str] = frozenset({"unit_owner", "co_owner", "property_manager"})

__all__ = [
    "ReportApartmentSummaryItem",
    "ReportCategoryBreakdownItem",
    "ReportMonthlyTrendItem",
    "ReportsPresenter",
    "ReportsViewModel",
]


class ReportCategoryBreakdownItem(BaseModel):
    """Aggregated expenses for a single category."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category: str
    bill_count: int
    total_amount: Decimal
    share_percent: Decimal = _ZERO


class ReportMonthlyTrendItem(BaseModel):
    """Monthly financial summary (expenses, assessed charges, collected payments, balance)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    billing_year: int
    billing_month: int
    expenses_total: Decimal = _ZERO
    charges_assessed: Decimal = _ZERO
    payments_collected: Decimal = _ZERO
    outstanding_balance: Decimal = _ZERO


class ReportApartmentSummaryItem(BaseModel):
    """Apartment-level financial summary within the actor's Silo."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str
    apartment_name: str
    charges_assessed: Decimal = _ZERO
    payments_collected: Decimal = _ZERO
    outstanding_balance: Decimal = _ZERO


class ReportsViewModel(BaseModel):
    """Top-level strictly Read-Only Silo-scoped Financial Reports ViewModel."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    building_uuid: str
    building_name: str
    active_role: str
    effective_role: str
    silo_scope: Literal["BUILDING_SILO", "OWNERSHIP_SILO"]
    is_read_only: bool = True
    billing_year: int
    billing_month: int | None = None
    scope: Literal["period", "year"] = "period"
    base_currency: str = "EUR"
    total_expenses: Decimal = _ZERO
    total_charges_assessed: Decimal = _ZERO
    total_payments_collected: Decimal = _ZERO
    total_outstanding_balance: Decimal = _ZERO
    collection_rate_percent: Decimal = _ZERO
    export_xlsx_url: str
    expenses_by_category: tuple[ReportCategoryBreakdownItem, ...] = ()
    monthly_breakdown: tuple[ReportMonthlyTrendItem, ...] = ()
    apartment_summaries: tuple[ReportApartmentSummaryItem, ...] = ()


class ReportsPresenter:
    """Pure hexagonal presenter assembling strictly Read-Only Silo-scoped Reports."""

    def __init__(
        self,
        *,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        ledger_repo: LedgerRepositoryPort,
        policy_engine: SiloPolicyEngine,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._ledger_repo = ledger_repo
        self._policy_engine = policy_engine

    def _eval_read(
        self,
        actor: ActorContext,
        silo: DataSilo,
        target: PolicyTarget,
        as_of: datetime,
    ) -> tuple[bool, str | None]:
        try:
            dec = self._policy_engine.evaluate(actor, silo, target, AccessMode.READ, as_of=as_of)
            return True, dec.effective_role
        except SiloAccessDeniedError:
            return False, None

    @staticmethod
    def _is_building_silo_payment(
        payment: PaymentRecord,
        allocs: list[PaymentAllocationRecord],
        bills_by_id: dict[int, ExpenseBillRecord],
    ) -> bool:
        if any(a.target_type == "rent" for a in allocs):
            return False
        for alloc in allocs:
            if alloc.target_type == "specific_bill" and alloc.expense_bill_id is not None:
                bill = bills_by_id.get(alloc.expense_bill_id)
                if bill is None or not bill.include_in_monthly_sheet:
                    return False
        if not allocs and payment.lease_id is not None and payment.payer_type != "owner":
            return False
        return True

    @staticmethod
    def _payment_month_in_year(
        payment: PaymentRecord,
        allocs: list[PaymentAllocationRecord],
        *,
        target_year: int,
        target_month: int | None,
    ) -> int | None:
        if target_month is not None:
            if payment.payment_date.year == target_year and payment.payment_date.month == target_month:
                return target_month
            if any(a.billing_year == target_year and a.billing_month == target_month for a in allocs):
                return target_month
            return None
        if payment.payment_date.year == target_year:
            return payment.payment_date.month
        for alloc in allocs:
            if alloc.billing_year == target_year and alloc.billing_month is not None:
                return alloc.billing_month
        return None

    def present(
        self,
        actor: ActorContext,
        *,
        building_uuid: str,
        year: int | None = None,
        month: int | None = None,
        scope: Literal["period", "year"] = "period",
        apartment_uuid: str | None = None,
        as_of: datetime | None = None,
    ) -> ReportsViewModel:
        """Assemble the strictly Read-Only ``ReportsViewModel`` for ``building_uuid``."""
        now = normalize_utc_datetime(as_of)
        ref_date = now.date()
        normalized_role = actor.active_role.strip().lower()
        if actor.is_magic_link or normalized_role in _BLOCKED_ROLES:
            raise SiloAccessDeniedError("Target not found.")
        if scope not in ("period", "year"):
            raise EngineValidationError(f"Unsupported scope {scope!r}; expected 'period' or 'year'.")

        target_year, target_month, _, _ = resolve_period_bounds(
            year=year, month=month, reference_date=ref_date
        )
        effective_month = None if scope == "year" else target_month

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
        has_bld_read, bld_eff_role = self._eval_read(actor, DataSilo.BUILDING_SILO, bld_target, now)

        ownership_read_ids: set[int] = set()
        own_eff_role: str | None = None
        for apt in all_apts:
            assert apt.id is not None
            tgt = PolicyTarget(building_uuid=building.public_uuid, apartment_uuid=apt.public_uuid)
            can_r, r_role = self._eval_read(actor, DataSilo.OWNERSHIP_SILO, tgt, now)
            if can_r:
                ownership_read_ids.add(apt.id)
                if own_eff_role is None and r_role is not None:
                    own_eff_role = r_role

        if normalized_role in _OWNERSHIP_FOCUSED_ROLES:
            if not ownership_read_ids:
                raise SiloAccessDeniedError("Target not found.")
            silo_scope: Literal["BUILDING_SILO", "OWNERSHIP_SILO"] = "OWNERSHIP_SILO"
            visible_apt_ids = frozenset(ownership_read_ids)
            effective_role = own_eff_role or normalized_role
        elif has_bld_read:
            silo_scope = "BUILDING_SILO"
            visible_apt_ids = frozenset(apt_by_id.keys())
            effective_role = bld_eff_role or normalized_role
        elif ownership_read_ids:
            silo_scope = "OWNERSHIP_SILO"
            visible_apt_ids = frozenset(ownership_read_ids)
            effective_role = own_eff_role or normalized_role
        else:
            raise SiloAccessDeniedError("Target not found.")

        filter_apt_uuid: str | None = None
        if apartment_uuid is not None:
            matched = next((a for a in all_apts if a.public_uuid == apartment_uuid.strip()), None)
            if matched is None or matched.id is None or matched.id not in visible_apt_ids:
                raise SiloAccessDeniedError("Target not found.")
            visible_apt_ids = frozenset({matched.id})
            filter_apt_uuid = matched.public_uuid

        # Load bills in scope
        all_building_bills = self._ledger_repo.list_expense_bills(building.id, organization_id=org.id)
        bills_by_id = {b.id: b for b in all_building_bills if b.id is not None}

        scoped_bills: list[ExpenseBillRecord] = []
        for bill in all_building_bills:
            if bill.billing_year != target_year:
                continue
            if effective_month is not None and bill.billing_month != effective_month:
                continue
            is_common = bool(bill.include_in_monthly_sheet or bill.apartment_id is None)
            if silo_scope == "BUILDING_SILO":
                if not is_common:
                    continue
                if filter_apt_uuid is not None and bill.apartment_id is not None and bill.apartment_id not in visible_apt_ids:
                    continue
            else:
                if bill.apartment_id not in visible_apt_ids:
                    continue
            scoped_bills.append(bill)

        # Load statements & assessments in scope
        statements = self._ledger_repo.list_statements_for_building(
            building.id, year=target_year, organization_id=org.id
        )
        scoped_assessments: list[tuple[int, CommonChargeAssessmentRecord]] = []
        for stmt in statements:
            if stmt.id is None or stmt.status == "void":
                continue
            if effective_month is not None and stmt.month != effective_month:
                continue
            for assess in self._ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org.id):
                if assess.apartment_id in visible_apt_ids:
                    scoped_assessments.append((stmt.month, assess))

        # Load verified payments in scope
        raw_payments = self._ledger_repo.list_payments(
            building.id, verification_status="verified", organization_id=org.id
        )
        scoped_payments: list[tuple[int, PaymentRecord]] = []
        for pmt in raw_payments:
            if pmt.id is None or pmt.apartment_id not in visible_apt_ids:
                continue
            allocs = self._ledger_repo.list_allocations_for_payment(pmt.id, organization_id=org.id)
            if silo_scope == "BUILDING_SILO" and not self._is_building_silo_payment(pmt, allocs, bills_by_id):
                continue
            pmt_month = self._payment_month_in_year(
                pmt, allocs, target_year=target_year, target_month=effective_month
            )
            if pmt_month is not None:
                scoped_payments.append((pmt_month, pmt))

        # Aggregate expenses by category
        cat_totals: dict[str, Decimal] = {}
        cat_counts: dict[str, int] = {}
        monthly_exp: dict[int, Decimal] = {}
        for bill in scoped_bills:
            amt = quantize_money(bill.amount_base, decimals=2)
            cat_totals[bill.category] = quantize_money(cat_totals.get(bill.category, _ZERO) + amt, decimals=2)
            cat_counts[bill.category] = cat_counts.get(bill.category, 0) + 1
            monthly_exp[bill.billing_month] = quantize_money(
                monthly_exp.get(bill.billing_month, _ZERO) + amt, decimals=2
            )

        total_expenses = quantize_money(sum(cat_totals.values(), _ZERO), decimals=2)
        expenses_by_category = tuple(
            ReportCategoryBreakdownItem(
                category=cat,
                bill_count=cat_counts[cat],
                total_amount=amt,
                share_percent=(
                    quantize_money((amt / total_expenses) * _HUNDRED, decimals=2)
                    if total_expenses > _ZERO
                    else _ZERO
                ),
            )
            for cat, amt in sorted(cat_totals.items(), key=lambda kv: (-kv[1], kv[0]))
        )

        # Aggregate monthly & apartment charges/payments/balances
        monthly_charges: dict[int, Decimal] = {}
        monthly_paid: dict[int, Decimal] = {}
        monthly_bal: dict[int, Decimal] = {}
        apt_charges: dict[int, Decimal] = {}
        apt_paid: dict[int, Decimal] = {}
        apt_bal: dict[int, Decimal] = {}

        for m, assess in scoped_assessments:
            due = quantize_money(assess.amount_due, decimals=2)
            paid = quantize_money(assess.amount_paid, decimals=2)
            bal = max(_ZERO, quantize_money(due - paid, decimals=2))
            monthly_charges[m] = quantize_money(monthly_charges.get(m, _ZERO) + due, decimals=2)
            monthly_bal[m] = quantize_money(monthly_bal.get(m, _ZERO) + bal, decimals=2)
            apt_charges[assess.apartment_id] = quantize_money(apt_charges.get(assess.apartment_id, _ZERO) + due, decimals=2)
            apt_bal[assess.apartment_id] = quantize_money(apt_bal.get(assess.apartment_id, _ZERO) + bal, decimals=2)

        for m, pmt in scoped_payments:
            amt = quantize_money(pmt.amount_base, decimals=2)
            monthly_paid[m] = quantize_money(monthly_paid.get(m, _ZERO) + amt, decimals=2)
            apt_paid[pmt.apartment_id] = quantize_money(apt_paid.get(pmt.apartment_id, _ZERO) + amt, decimals=2)

        months_range = (effective_month,) if effective_month is not None else tuple(range(1, 13))
        monthly_breakdown = tuple(
            ReportMonthlyTrendItem(
                billing_year=target_year,
                billing_month=m,
                expenses_total=monthly_exp.get(m, _ZERO),
                charges_assessed=monthly_charges.get(m, _ZERO),
                payments_collected=monthly_paid.get(m, _ZERO),
                outstanding_balance=monthly_bal.get(m, _ZERO),
            )
            for m in months_range
            if effective_month is not None
            or m in monthly_exp
            or m in monthly_charges
            or m in monthly_paid
            or m in monthly_bal
        )

        apartment_summaries = tuple(
            ReportApartmentSummaryItem(
                apartment_uuid=apt.public_uuid,
                apartment_name=apt.name,
                charges_assessed=apt_charges.get(apt.id, _ZERO),
                payments_collected=apt_paid.get(apt.id, _ZERO),
                outstanding_balance=apt_bal.get(apt.id, _ZERO),
            )
            for apt in all_apts
            if apt.id is not None and apt.id in visible_apt_ids
        )

        total_charges = quantize_money(sum(apt_charges.values(), _ZERO), decimals=2)
        total_collected = quantize_money(sum(apt_paid.values(), _ZERO), decimals=2)
        total_outstanding = quantize_money(sum(apt_bal.values(), _ZERO), decimals=2)
        collection_rate = (
            min(_HUNDRED, quantize_money((total_collected / total_charges) * _HUNDRED, decimals=2))
            if total_charges > _ZERO
            else _ZERO
        )

        export_params: list[tuple[str, str]] = [
            ("building_uuid", building.public_uuid),
            ("year", str(target_year)),
        ]
        if effective_month is not None:
            export_params.append(("month", str(effective_month)))
        if filter_apt_uuid is not None:
            export_params.append(("apartment_uuid", filter_apt_uuid))
        export_xlsx_url = f"/api/v2/export/xlsx?{urlencode(export_params)}"

        return ReportsViewModel(
            organization_uuid=org.public_uuid,
            building_uuid=building.public_uuid,
            building_name=building.name,
            active_role=normalized_role,
            effective_role=effective_role,
            silo_scope=silo_scope,
            is_read_only=True,
            billing_year=target_year,
            billing_month=effective_month,
            scope=scope,
            base_currency=eff_cfg.base_currency,
            total_expenses=total_expenses,
            total_charges_assessed=total_charges,
            total_payments_collected=total_collected,
            total_outstanding_balance=total_outstanding,
            collection_rate_percent=collection_rate,
            export_xlsx_url=export_xlsx_url,
            expenses_by_category=expenses_by_category,
            monthly_breakdown=monthly_breakdown,
            apartment_summaries=apartment_summaries,
        )
