"""Pure stateless billing-cycle engine (monthly_actual, annual_budget_advance & future/recurring rules).

Zero framework, database, or repository dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from app.countries.registry import EffectiveConfig
from app.domain.building import (
    AllocationProfileRecord,
    ApartmentRecord,
    BuildingRecord,
    LeaseRecord,
)
from app.domain.ledger import CommonChargeStatementRecord, ExpenseBillRecord
from app.engines._billing_annual import (
    AnnualBudgetReconciliationResult,
    ApartmentAnnualReconciliation,
    BudgetAdvanceEntry,
    reconcile_annual_budget_advance,
)
from app.engines._billing_recurring import (
    RecurringExpenseTemplate,
    RecurringWindow,
    generate_recurring_expenses,
    recurring_template_from_bill,
)
from app.engines._billing_rules import (
    VALID_PAYER_RESPONSIBILITIES,
    ExpenseBillValidationResult,
    allocate_single_bill,
    classify_bill_group,
    index_profiles,
    validate_building_and_apartments,
    validate_expense_bill,
    validate_period_bounds,
)
from app.engines._common import EngineValidationError, quantize_money
from app.engines.allocation_engine import (
    DEFAULT_CLOSED_UNIT_OWNER_PCT,
    ApartmentOccupancy,
    ExpenseAllocationResult,
    resolve_apartment_occupancy,
)

SUPPORTED_BILLING_MODELS: frozenset[str] = frozenset(
    {"monthly_actual", "annual_budget_advance"}
)
VALID_STATEMENT_STATUSES: frozenset[str] = frozenset(
    {"draft", "issued", "partially_paid", "paid", "void"}
)
_ZERO_MONEY = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class MonthlyStatementBillLine:
    """Ordered monthly-sheet bill with its computed apartment allocation."""

    bill: ExpenseBillRecord
    display_group: Literal["general", "heating"]
    allocation: ExpenseAllocationResult


@dataclass(frozen=True, slots=True)
class ApartmentStatementLineItem:
    """Single non-zero expense line shown on an apartment's receipt/notice (§2.3.3)."""

    bill: ExpenseBillRecord
    display_group: Literal["general", "heating"]
    allocation_method: str
    effective_share_pct: Decimal
    total_charge: Decimal
    tenant_charge: Decimal
    owner_charge: Decimal


@dataclass(frozen=True, slots=True)
class ApartmentMonthlyBreakdown:
    """Per-apartment summary inside a consolidated monthly_actual statement."""

    apartment_id: int
    apartment_name: str
    display_name: str
    status: str
    occupancy: ApartmentOccupancy
    visible_lines: tuple[ApartmentStatementLineItem, ...]
    hidden_zero_share_bill_count: int
    general_tenant_charge: Decimal
    heating_tenant_charge: Decimal
    total_tenant_charge: Decimal
    general_owner_charge: Decimal
    heating_owner_charge: Decimal
    total_owner_charge: Decimal
    total_charge: Decimal


@dataclass(frozen=True, slots=True)
class MonthlyActualStatementResult:
    """Consolidated monthly_actual common-charge statement and per-apartment breakdowns."""

    statement: CommonChargeStatementRecord
    billing_model: str
    bill_lines: tuple[MonthlyStatementBillLine, ...]
    apartment_statements: tuple[ApartmentMonthlyBreakdown, ...]
    excluded_bills: tuple[ExpenseBillRecord, ...]
    total_amount: Decimal
    total_tenant_charge: Decimal
    total_owner_charge: Decimal

    def by_apartment(self) -> dict[int, ApartmentMonthlyBreakdown]:
        """Return apartment breakdowns indexed by apartment_id."""
        return {item.apartment_id: item for item in self.apartment_statements}


def build_monthly_actual_statement(
    building: BuildingRecord,
    apartments: Sequence[ApartmentRecord],
    leases: Sequence[LeaseRecord],
    bills: Sequence[ExpenseBillRecord],
    year: int,
    month: int,
    *,
    profiles: Mapping[int, AllocationProfileRecord] | Sequence[AllocationProfileRecord] | None = None,
    occupancies: Mapping[int, ApartmentOccupancy] | None = None,
    country_config: EffectiveConfig | None = None,
    due_date: date | None = None,
    notes: str | None = None,
    statement_status: str = "draft",
    issued_at: datetime | None = None,
    reference_date: date | None = None,
) -> MonthlyActualStatementResult:
    """Consolidate monthly-sheet bills into one period ``CommonChargeStatementRecord`` (GR/ES/IT).

    - Enforces ``billing_model == "monthly_actual"``.
    - Filters to ``(billing_year, billing_month) == (year, month)`` and ``include_in_monthly_sheet=True``.
    - Orders bills with ``general`` first and ``heating``/``oil`` after (§2.3.3).
    - Hides 0% share lines per apartment so receipts/notices contain no zero-share rows (§2.3.3).
    """
    validate_period_bounds(year, month, label="statement")
    apt_ids = validate_building_and_apartments(building, apartments)

    effective_model = country_config.billing_model if country_config is not None else building.billing_model
    if effective_model != "monthly_actual":
        raise EngineValidationError(
            f"build_monthly_actual_statement requires billing_model='monthly_actual', got {effective_model!r}"
        )

    if statement_status not in VALID_STATEMENT_STATUSES:
        raise EngineValidationError(
            f"Unsupported statement status {statement_status!r}; expected one of {sorted(VALID_STATEMENT_STATUSES)}"
        )

    occ = (
        dict(occupancies)
        if occupancies is not None
        else resolve_apartment_occupancy(apartments, leases, year, month)
    )
    for apt_id in apt_ids:
        if apt_id not in occ:
            raise EngineValidationError(f"Missing occupancy entry for apartment id {apt_id}")

    profiles_by_id, ordered_profiles = index_profiles(profiles)
    default_method = (
        country_config.default_allocation_method
        if country_config is not None and country_config.default_allocation_method != "submeter"
        else "per_mill"
    )
    default_closed_pct = (
        country_config.closed_unit_owner_pct
        if country_config is not None
        else DEFAULT_CLOSED_UNIT_OWNER_PCT
    )
    currency = country_config.base_currency if country_config is not None else building.base_currency

    included_with_rank: list[tuple[int, int, ExpenseBillRecord]] = []
    excluded_bills: list[ExpenseBillRecord] = []

    for idx, bill in enumerate(bills):
        if bill.building_id != building.id or bill.organization_id != building.organization_id:
            raise EngineValidationError(
                f"Expense bill '{bill.title}' does not belong to building {building.id}"
            )
        if bill.billing_year != year or bill.billing_month != month:
            continue
        if reference_date is not None:
            validate_expense_bill(bill, reference_date)
        if not bill.include_in_monthly_sheet:
            excluded_bills.append(bill)
            continue
        if bill.track_settlement:
            raise EngineValidationError(
                f"Monthly-sheet bill '{bill.title}' cannot have track_settlement=True"
            )
        prof = (
            profiles_by_id.get(bill.allocation_profile_id)
            if bill.allocation_profile_id is not None
            else None
        )
        rank, _, _ = classify_bill_group(bill, prof)
        included_with_rank.append((rank, idx, bill))

    included_with_rank.sort(key=lambda item: (item[0], item[1]))

    bill_lines: list[MonthlyStatementBillLine] = []
    per_apt_visible: dict[int, list[ApartmentStatementLineItem]] = {apt_id: [] for apt_id in apt_ids}
    per_apt_hidden_count: dict[int, int] = {apt_id: 0 for apt_id in apt_ids}
    per_apt_totals: dict[int, dict[str, Decimal]] = {
        apt_id: {
            "gen_tenant": _ZERO_MONEY,
            "heat_tenant": _ZERO_MONEY,
            "gen_owner": _ZERO_MONEY,
            "heat_owner": _ZERO_MONEY,
        }
        for apt_id in apt_ids
    }

    total_amount = _ZERO_MONEY
    total_tenant = _ZERO_MONEY
    total_owner = _ZERO_MONEY

    for _, _, bill in included_with_rank:
        alloc, display_group = allocate_single_bill(
            bill,
            apartments,
            occ,
            apt_ids,
            profiles_by_id,
            ordered_profiles,
            default_method=default_method,
            default_closed_pct=default_closed_pct,
        )
        bill_lines.append(
            MonthlyStatementBillLine(bill=bill, display_group=display_group, allocation=alloc)
        )
        total_amount += alloc.total_allocated
        total_tenant += alloc.total_tenant_charge
        total_owner += alloc.total_owner_charge

        for line in alloc.lines:
            if line.effective_share_pct <= Decimal("0"):
                per_apt_hidden_count[line.apartment_id] += 1
                continue

            per_apt_visible[line.apartment_id].append(
                ApartmentStatementLineItem(
                    bill=bill,
                    display_group=display_group,
                    allocation_method=alloc.allocation_method,
                    effective_share_pct=line.effective_share_pct,
                    total_charge=line.total_charge,
                    tenant_charge=line.tenant_charge,
                    owner_charge=line.owner_charge,
                )
            )
            bucket = per_apt_totals[line.apartment_id]
            if display_group == "heating":
                bucket["heat_tenant"] += line.tenant_charge
                bucket["heat_owner"] += line.owner_charge
            else:
                bucket["gen_tenant"] += line.tenant_charge
                bucket["gen_owner"] += line.owner_charge

    total_amount_q = quantize_money(total_amount, decimals=2)
    total_tenant_q = quantize_money(total_tenant, decimals=2)
    total_owner_q = quantize_money(total_owner, decimals=2)

    apt_statements: list[ApartmentMonthlyBreakdown] = []
    for apt in apartments:
        assert apt.id is not None
        o = occ[apt.id]
        bucket = per_apt_totals[apt.id]
        gen_t = quantize_money(bucket["gen_tenant"], decimals=2)
        heat_t = quantize_money(bucket["heat_tenant"], decimals=2)
        tot_t = quantize_money(gen_t + heat_t, decimals=2)
        gen_o = quantize_money(bucket["gen_owner"], decimals=2)
        heat_o = quantize_money(bucket["heat_owner"], decimals=2)
        tot_o = quantize_money(gen_o + heat_o, decimals=2)
        apt_statements.append(
            ApartmentMonthlyBreakdown(
                apartment_id=apt.id,
                apartment_name=apt.name,
                display_name=o.display_name,
                status=o.status,
                occupancy=o,
                visible_lines=tuple(per_apt_visible[apt.id]),
                hidden_zero_share_bill_count=per_apt_hidden_count[apt.id],
                general_tenant_charge=gen_t,
                heating_tenant_charge=heat_t,
                total_tenant_charge=tot_t,
                general_owner_charge=gen_o,
                heating_owner_charge=heat_o,
                total_owner_charge=tot_o,
                total_charge=quantize_money(tot_t + tot_o, decimals=2),
            )
        )

    assert building.id is not None
    statement = CommonChargeStatementRecord(
        organization_id=building.organization_id,
        building_id=building.id,
        year=year,
        month=month,
        status=statement_status,
        total_amount=total_amount_q,
        currency=currency,
        issued_at=issued_at,
        due_date=due_date,
        notes=notes,
    )

    return MonthlyActualStatementResult(
        statement=statement,
        billing_model=effective_model,
        bill_lines=tuple(bill_lines),
        apartment_statements=tuple(apt_statements),
        excluded_bills=tuple(excluded_bills),
        total_amount=total_amount_q,
        total_tenant_charge=total_tenant_q,
        total_owner_charge=total_owner_q,
    )


__all__ = [
    "SUPPORTED_BILLING_MODELS",
    "VALID_PAYER_RESPONSIBILITIES",
    "VALID_STATEMENT_STATUSES",
    "AnnualBudgetReconciliationResult",
    "ApartmentAnnualReconciliation",
    "ApartmentMonthlyBreakdown",
    "ApartmentStatementLineItem",
    "BudgetAdvanceEntry",
    "ExpenseBillValidationResult",
    "MonthlyActualStatementResult",
    "MonthlyStatementBillLine",
    "RecurringExpenseTemplate",
    "RecurringWindow",
    "build_monthly_actual_statement",
    "generate_recurring_expenses",
    "reconcile_annual_budget_advance",
    "recurring_template_from_bill",
    "validate_expense_bill",
]
