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
from app.presenters._report_ledger import (
    ReportBeneficiaryReceipt,
    ReportCashItem,
    ReportRentCycleItem,
    project_beneficiary_receipts,
    project_cash,
    project_rent_cycles,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort

_ZERO = Decimal("0.00")
_HUNDRED = Decimal("100")
_BLOCKED_ROLES: frozenset[str] = frozenset({"tenant", "co_tenant", "magic_link", "field_staff", "agent"})
_OWNERSHIP_FOCUSED_ROLES: frozenset[str] = frozenset({"unit_owner", "co_owner", "property_manager"})

__all__ = [
    "ReportApartmentSummaryItem",
    "ReportCategoryBreakdownItem",
    "ReportCurrencyTotalsItem",
    "ReportMonthlyTrendItem",
    "ReportsPresenter",
    "ReportsViewModel",
]


class ReportCategoryBreakdownItem(BaseModel):
    """Aggregated expenses grouped by allocation profile or direct charge origin."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category: str
    bill_count: int
    total_amount: Decimal
    share_percent: Decimal = _ZERO
    group_type: Literal["profile", "direct"] = "direct"
    allocation_profile_uuid: str | None = None
    allocation_profile_name: str | None = None
    origin_type: str = "manual"
    currency: str = "EUR"


class ReportCurrencyTotalsItem(BaseModel):
    """Report totals isolated per ISO 4217 currency."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    currency: str
    total_expenses: Decimal = _ZERO
    total_charges_assessed: Decimal = _ZERO
    total_payments_collected: Decimal = _ZERO
    total_outstanding_balance: Decimal = _ZERO
    collection_rate_percent: Decimal = _ZERO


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
    expenses_by_profile: tuple[ReportCategoryBreakdownItem, ...] = ()
    totals_by_currency: tuple[ReportCurrencyTotalsItem, ...] = ()
    monthly_breakdown: tuple[ReportMonthlyTrendItem, ...] = ()
    apartment_summaries: tuple[ReportApartmentSummaryItem, ...] = ()
    can_view_rent: bool = False
    rent_cycles: tuple[ReportRentCycleItem, ...] = ()
    cash_receipts: tuple[ReportCashItem, ...] = ()
    beneficiary_receipts: tuple[ReportBeneficiaryReceipt, ...] = ()


class ReportsPresenter:
    """Pure hexagonal presenter assembling strictly Read-Only Silo-scoped Reports."""

    def __init__(
        self,
        *,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        ledger_repo: LedgerRepositoryPort,
        rent_repo: RentRepositoryPort,
        policy_engine: SiloPolicyEngine,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._ledger_repo = ledger_repo
        self._rent_repo = rent_repo
        self._policy_engine = policy_engine

    def _eval_read(
        self, actor: ActorContext, silo: DataSilo, target: PolicyTarget, as_of: datetime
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
        if payment.payment_domain in ("rent", "combined") or any(
            a.target_type == "rent" or a.payment_domain == "rent" for a in allocs
        ):
            return False
        for alloc in allocs:
            if alloc.target_type == "specific_bill" and alloc.expense_bill_id is not None:
                bill = bills_by_id.get(alloc.expense_bill_id)
                if bill is None or bill.silo != "building":
                    return False
        return bool(allocs or payment.lease_id is None or payment.payer_type == "owner")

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
        normalized_role = actor.active_role.strip().lower()
        if actor.is_magic_link or normalized_role in _BLOCKED_ROLES:
            raise SiloAccessDeniedError("Target not found.")
        if scope not in ("period", "year"):
            raise EngineValidationError(f"Unsupported scope {scope!r}; expected 'period' or 'year'.")

        target_year, target_month, _, _ = resolve_period_bounds(
            year=year, month=month, reference_date=now.date()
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
        base_cur = eff_cfg.base_currency

        all_apts = [
            a for a in self._building_repo.list_apartments_for_building(
                building.id, organization_id=org.id, active_only=True
            ) if a.id is not None
        ]
        apt_by_id = {a.id: a for a in all_apts if a.id is not None}
        has_bld_read, bld_eff_role = self._eval_read(
            actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=building.public_uuid), now
        )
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
            visible_apt_ids, effective_role = frozenset(ownership_read_ids), own_eff_role or normalized_role
        elif has_bld_read:
            silo_scope = "BUILDING_SILO"
            visible_apt_ids, effective_role = frozenset(apt_by_id), bld_eff_role or normalized_role
        elif ownership_read_ids:
            silo_scope = "OWNERSHIP_SILO"
            visible_apt_ids, effective_role = frozenset(ownership_read_ids), own_eff_role or normalized_role
        else:
            raise SiloAccessDeniedError("Target not found.")

        filter_apt_uuid: str | None = None
        if apartment_uuid is not None:
            matched = next((a for a in all_apts if a.public_uuid == apartment_uuid.strip()), None)
            if matched is None or matched.id is None or matched.id not in visible_apt_ids:
                raise SiloAccessDeniedError("Target not found.")
            visible_apt_ids, filter_apt_uuid = frozenset({matched.id}), matched.public_uuid

        all_building_bills = self._ledger_repo.list_expense_bills(building.id, organization_id=org.id)
        bills_by_id = {b.id: b for b in all_building_bills if b.id is not None}
        profile_by_id = {
            p.id: p for p in self._building_repo.list_allocation_profiles_for_building(building.id, organization_id=org.id)
            if p.id is not None
        }
        scoped_bills = [
            b for b in all_building_bills
            if b.status != "void" and b.billing_year == target_year
            and (effective_month is None or b.billing_month == effective_month)
            and (
                (b.silo == "building" and (filter_apt_uuid is None or b.apartment_id is None or b.apartment_id in visible_apt_ids))
                if silo_scope == "BUILDING_SILO" else b.apartment_id in visible_apt_ids
            )
        ]

        statements = self._ledger_repo.list_statements_for_building(building.id, year=target_year, organization_id=org.id)
        scoped_assessments: list[tuple[int, CommonChargeAssessmentRecord]] = [
            (stmt.month, assess)
            for stmt in statements
            if stmt.id is not None and stmt.status != "void" and (effective_month is None or stmt.month == effective_month)
            for assess in self._ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org.id)
            if assess.apartment_id in visible_apt_ids
        ]

        rent_apt_ids = visible_apt_ids & ownership_read_ids
        rent_leases = {
            lease.id: apt_id
            for apt_id in sorted(rent_apt_ids)
            for lease in self._building_repo.list_leases_for_apartment(apt_id, organization_id=org.id)
            if lease.id is not None
        }
        rent_charges = self._rent_repo.list_rent_charges(org.id, lease_ids=tuple(rent_leases)) if rent_leases else ()

        raw_payments = self._ledger_repo.list_payments(building.id, verification_status="verified", organization_id=org.id)
        scoped_payments: list[tuple[PaymentRecord, list[PaymentAllocationRecord]]] = []
        for pmt in raw_payments:
            if pmt.id is None or pmt.apartment_id not in visible_apt_ids:
                continue
            if pmt.payment_date.year != target_year or (effective_month is not None and pmt.payment_date.month != effective_month):
                continue
            if pmt.payment_domain == "rent" and rent_leases.get(pmt.lease_id) != pmt.apartment_id:
                continue
            if pmt.payment_domain == "private_bill" and pmt.apartment_id not in ownership_read_ids:
                continue
            allocs = self._ledger_repo.list_allocations_for_payment(pmt.id, organization_id=org.id)
            if pmt.payment_domain == "common_charges" and silo_scope == "BUILDING_SILO" and not self._is_building_silo_payment(pmt, allocs, bills_by_id):
                continue
            scoped_payments.append((pmt, allocs))

        rent_cycles = project_rent_cycles(
            self._rent_repo,
            [c for c in rent_charges if c.period_start.year == target_year and (effective_month is None or c.period_start.month == effective_month)],
            org_id=org.id,
        )
        beneficiary_receipts = project_beneficiary_receipts(
            self._ledger_repo, self._rent_repo, self._building_repo,
            {c.public_uuid: c for c in rent_charges}, scoped_payments, org_id=org.id,
        )

        # Aggregate expenses by allocation profile or direct origin, isolated per currency
        grp_totals: dict[tuple[str, str, str | None, str | None, str], Decimal] = {}
        grp_counts: dict[tuple[str, str, str | None, str | None, str], int] = {}
        exp_by_cur: dict[str, Decimal] = {}
        monthly_exp: dict[int, Decimal] = {}
        for bill in scoped_bills:
            cur = bill.base_currency or base_cur
            amt = quantize_money(bill.amount_base, currency=cur)
            prof = profile_by_id.get(bill.allocation_profile_id) if bill.allocation_profile_id is not None else None
            key = (cur, "profile" if prof else "direct", prof.public_uuid if prof else None, prof.name if prof else None, bill.origin_type)
            grp_totals[key] = grp_totals.get(key, Decimal("0")) + amt
            grp_counts[key] = grp_counts.get(key, 0) + 1
            exp_by_cur[cur] = exp_by_cur.get(cur, Decimal("0")) + amt
            if cur == base_cur:
                monthly_exp[bill.billing_month] = monthly_exp.get(bill.billing_month, _ZERO) + amt

        expenses_by_profile = tuple(
            ReportCategoryBreakdownItem(
                category=p_name if p_name is not None else (f"direct:{origin}" if origin != "manual" else "direct"),
                group_type=g_type,  # type: ignore[arg-type]
                allocation_profile_uuid=p_uuid, allocation_profile_name=p_name, origin_type=origin, currency=cur,
                bill_count=grp_counts[(cur, g_type, p_uuid, p_name, origin)],
                total_amount=quantize_money(amt, currency=cur),
                share_percent=(
                    quantize_money((amt / exp_by_cur[cur]) * _HUNDRED, decimals=2)
                    if exp_by_cur.get(cur, Decimal("0")) > Decimal("0") else _ZERO
                ),
            )
            for (cur, g_type, p_uuid, p_name, origin), amt in sorted(
                grp_totals.items(), key=lambda kv: (kv[0][0], -kv[1], kv[0][3] or kv[0][4])
            )
        )

        chg_by_cur: dict[str, Decimal] = {}
        paid_by_cur: dict[str, Decimal] = {}
        bal_by_cur: dict[str, Decimal] = {}
        monthly_charges: dict[int, Decimal] = {}
        monthly_paid: dict[int, Decimal] = {}
        monthly_bal: dict[int, Decimal] = {}
        apt_charges: dict[int, Decimal] = {}
        apt_paid: dict[int, Decimal] = {}
        apt_bal: dict[int, Decimal] = {}
        for m, assess in scoped_assessments:
            cur = assess.currency or base_cur
            zero_c = quantize_money(Decimal("0"), currency=cur)
            due, paid = quantize_money(assess.amount_due, currency=cur), quantize_money(assess.amount_paid, currency=cur)
            bal = max(zero_c, due - paid)
            chg_by_cur[cur] = chg_by_cur.get(cur, zero_c) + due
            bal_by_cur[cur] = bal_by_cur.get(cur, zero_c) + bal
            if cur == base_cur:
                monthly_charges[m] = monthly_charges.get(m, _ZERO) + due
                monthly_bal[m] = monthly_bal.get(m, _ZERO) + bal
                apt_charges[assess.apartment_id] = apt_charges.get(assess.apartment_id, _ZERO) + due
                apt_bal[assess.apartment_id] = apt_bal.get(assess.apartment_id, _ZERO) + bal

        for pmt, _ in scoped_payments:
            cur = pmt.base_currency or base_cur
            amt_p = quantize_money(pmt.amount_base, currency=cur)
            paid_by_cur[cur] = paid_by_cur.get(cur, quantize_money(Decimal("0"), currency=cur)) + amt_p
            if cur == base_cur:
                m = pmt.payment_date.month
                monthly_paid[m] = monthly_paid.get(m, _ZERO) + amt_p
                apt_paid[pmt.apartment_id] = apt_paid.get(pmt.apartment_id, _ZERO) + amt_p

        all_currencies = sorted(set(exp_by_cur) | set(chg_by_cur) | set(paid_by_cur) | set(bal_by_cur))
        totals_by_currency = tuple(
            ReportCurrencyTotalsItem(
                currency=cur,
                total_expenses=quantize_money(exp_by_cur.get(cur, Decimal("0")), currency=cur),
                total_charges_assessed=quantize_money(chg_by_cur.get(cur, Decimal("0")), currency=cur),
                total_payments_collected=quantize_money(paid_by_cur.get(cur, Decimal("0")), currency=cur),
                total_outstanding_balance=quantize_money(bal_by_cur.get(cur, Decimal("0")), currency=cur),
                collection_rate_percent=(
                    quantize_money((chg_by_cur[cur] - bal_by_cur.get(cur, Decimal("0"))) / chg_by_cur[cur] * _HUNDRED, decimals=2)
                    if chg_by_cur.get(cur, Decimal("0")) > Decimal("0") else _ZERO
                ),
            )
            for cur in all_currencies
        )
        base_zero = quantize_money(Decimal("0"), currency=base_cur)
        total_expenses = quantize_money(exp_by_cur.get(base_cur, base_zero), currency=base_cur)

        months_range = (effective_month,) if effective_month is not None else tuple(range(1, 13))
        monthly_breakdown = tuple(
            ReportMonthlyTrendItem(
                billing_year=target_year, billing_month=m,
                expenses_total=monthly_exp.get(m, _ZERO), charges_assessed=monthly_charges.get(m, _ZERO),
                payments_collected=monthly_paid.get(m, _ZERO), outstanding_balance=monthly_bal.get(m, _ZERO),
            )
            for m in months_range
            if effective_month is not None or m in monthly_exp or m in monthly_charges or m in monthly_paid or m in monthly_bal
        )
        apartment_summaries = tuple(
            ReportApartmentSummaryItem(
                apartment_uuid=apt.public_uuid, apartment_name=apt.name,
                charges_assessed=apt_charges.get(apt.id, _ZERO),
                payments_collected=apt_paid.get(apt.id, _ZERO),
                outstanding_balance=apt_bal.get(apt.id, _ZERO),
            )
            for apt in all_apts if apt.id is not None and apt.id in visible_apt_ids
        )
        total_charges = sum(apt_charges.values(), _ZERO)
        total_collected = quantize_money(sum(apt_paid.values(), _ZERO), currency=base_cur)
        total_outstanding = sum(apt_bal.values(), _ZERO)
        collection_rate = (
            quantize_money((total_charges - total_outstanding) / total_charges * _HUNDRED, decimals=2)
            if total_charges > _ZERO else _ZERO
        )
        export_params = [("building_uuid", building.public_uuid), ("year", str(target_year))]
        if effective_month is not None:
            export_params.append(("month", str(effective_month)))
        if filter_apt_uuid is not None:
            export_params.append(("apartment_uuid", filter_apt_uuid))

        return ReportsViewModel(
            organization_uuid=org.public_uuid, building_uuid=building.public_uuid, building_name=building.name,
            active_role=normalized_role, effective_role=effective_role, silo_scope=silo_scope, is_read_only=True,
            billing_year=target_year, billing_month=effective_month, scope=scope, base_currency=base_cur,
            total_expenses=total_expenses, total_charges_assessed=total_charges,
            total_payments_collected=total_collected, total_outstanding_balance=total_outstanding,
            collection_rate_percent=collection_rate,
            export_xlsx_url=f"/api/v2/export/xlsx?{urlencode(export_params)}",
            expenses_by_category=expenses_by_profile, expenses_by_profile=expenses_by_profile,
            totals_by_currency=totals_by_currency, monthly_breakdown=monthly_breakdown,
            apartment_summaries=apartment_summaries, can_view_rent=bool(rent_apt_ids),
            rent_cycles=rent_cycles, cash_receipts=project_cash(scoped_payments),
            beneficiary_receipts=beneficiary_receipts,
        )
