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
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
    BuildingRecord,
)
from app.domain.ledger import (
    CommonChargeStatementRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
)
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
from app.engines._common import EngineValidationError, currency_minor_units, quantize_money, to_decimal
from app.engines.allocation_engine import (
    DEFAULT_CLOSED_UNIT_OWNER_PCT,
    ApartmentAllocationLine,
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
_ZERO_PCT = Decimal("0.0000")
_HUNDRED = Decimal("100")


@dataclass(frozen=True, slots=True)
class MonthlyStatementBillLine:
    """Ordered monthly-sheet bill with its computed apartment allocation."""

    bill: ExpenseBillRecord
    display_group: Literal["general", "heating"]
    allocation: ExpenseAllocationResult
    category_key: str
    expense_allocations: tuple[ExpenseAllocationRecord, ...] = ()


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


def _validate_precomputed_allocation(
    bill: ExpenseBillRecord,
    alloc: ExpenseAllocationResult,
    apt_ids: set[int],
    *,
    decimals: int,
) -> ExpenseAllocationResult:
    """Validate a caller-supplied ``ExpenseAllocationResult`` against building & bill totals."""
    zero = quantize_money(0, decimals=decimals)
    bill_total = quantize_money(to_decimal(bill.amount_base, field_name="amount_base"), decimals=decimals)
    seen_apts: set[int] = set()
    sum_total = zero
    sum_tenant = zero
    sum_owner = zero
    for line in alloc.lines:
        if line.apartment_id not in apt_ids:
            raise EngineValidationError(
                f"Precomputed allocation for bill '{bill.title}' references unknown apartment_id {line.apartment_id}"
            )
        if line.apartment_id in seen_apts:
            raise EngineValidationError(
                f"Precomputed allocation for bill '{bill.title}' duplicates apartment_id {line.apartment_id}"
            )
        seen_apts.add(line.apartment_id)
        t_q = quantize_money(to_decimal(line.tenant_charge, field_name="tenant_charge"), decimals=decimals)
        o_q = quantize_money(to_decimal(line.owner_charge, field_name="owner_charge"), decimals=decimals)
        tot_q = quantize_money(to_decimal(line.total_charge, field_name="total_charge"), decimals=decimals)
        if t_q < zero or o_q < zero or tot_q < zero:
            raise EngineValidationError(
                f"Precomputed allocation for bill '{bill.title}' cannot contain negative charges"
            )
        if t_q + o_q != tot_q:
            raise EngineValidationError(
                f"Precomputed allocation line for apartment {line.apartment_id} does not reconcile "
                f"(tenant {t_q} + owner {o_q} != total {tot_q})"
            )
        sum_total += tot_q
        sum_tenant += t_q
        sum_owner += o_q
    if sum_total != bill_total:
        raise EngineValidationError(
            f"Precomputed allocation for bill '{bill.title}' totals {sum_total}, expected bill amount {bill_total}"
        )
    if sum_total != quantize_money(to_decimal(alloc.total_allocated, field_name="total_allocated"), decimals=decimals):
        raise EngineValidationError(
            f"Precomputed allocation for bill '{bill.title}' has inconsistent total_allocated ({alloc.total_allocated} != {sum_total})"
        )
    if sum_tenant != quantize_money(to_decimal(alloc.total_tenant_charge, field_name="total_tenant_charge"), decimals=decimals):
        raise EngineValidationError(
            f"Precomputed allocation for bill '{bill.title}' has inconsistent total_tenant_charge"
        )
    if sum_owner != quantize_money(to_decimal(alloc.total_owner_charge, field_name="total_owner_charge"), decimals=decimals):
        raise EngineValidationError(
            f"Precomputed allocation for bill '{bill.title}' has inconsistent total_owner_charge"
        )
    return alloc


def _allocation_result_from_records(
    bill: ExpenseBillRecord,
    records: Sequence[ExpenseAllocationRecord],
    apartments: Sequence[ApartmentRecord],
    occupancies: Mapping[int, ApartmentOccupancy],
    apt_ids: set[int],
    profile: AllocationProfileRecord | None,
    *,
    currency: str,
    decimals: int,
) -> ExpenseAllocationResult:
    """Aggregate validated ``common_charges`` cost-breakdown records into an ``ExpenseAllocationResult``."""
    zero = quantize_money(0, decimals=decimals)
    bill_total = quantize_money(to_decimal(bill.amount_base, field_name="amount_base"), decimals=decimals)
    tenant_by_apt: dict[int, Decimal] = {}
    owner_by_apt: dict[int, Decimal] = {}
    pct_by_apt: dict[int, Decimal] = {}
    for rec in records:
        if rec.organization_id != bill.organization_id:
            raise EngineValidationError(
                f"ExpenseAllocation (id={rec.id}) organization {rec.organization_id} does not match bill {bill.organization_id}"
            )
        if rec.building_id is not None and rec.building_id != bill.building_id:
            raise EngineValidationError(
                f"ExpenseAllocation (id={rec.id}) building {rec.building_id} does not match bill {bill.building_id}"
            )
        if rec.collection_mode != "common_charges":
            raise EngineValidationError(
                f"ExpenseAllocation (id={rec.id}) for monthly-sheet bill '{bill.title}' must have collection_mode='common_charges'"
            )
        if rec.beneficiary_type != "building" or rec.beneficiary_unit_owner_id is not None:
            raise EngineValidationError(
                f"ExpenseAllocation (id={rec.id}) for monthly-sheet bill '{bill.title}' must target beneficiary_type='building'"
            )
        paid_q = quantize_money(to_decimal(rec.amount_paid, field_name="amount_paid"), decimals=decimals)
        if paid_q != zero or rec.status != "unpaid":
            raise EngineValidationError(
                f"Cost-breakdown ExpenseAllocation (id={rec.id}) cannot carry payment allocations (amount_paid={paid_q}, status={rec.status!r})"
            )
        if rec.currency.strip().upper() != currency:
            raise EngineValidationError(
                f"ExpenseAllocation (id={rec.id}) currency {rec.currency!r} does not match statement currency {currency!r}"
            )
        if rec.apartment_id not in apt_ids:
            raise EngineValidationError(
                f"ExpenseAllocation (id={rec.id}) references unknown apartment_id {rec.apartment_id}"
            )
        amt = quantize_money(to_decimal(rec.amount_due, field_name="amount_due"), decimals=decimals)
        if amt < zero:
            raise EngineValidationError(
                f"ExpenseAllocation (id={rec.id}) amount_due must not be negative"
            )
        if rec.payer_responsibility == "tenant":
            tenant_by_apt[rec.apartment_id] = tenant_by_apt.get(rec.apartment_id, zero) + amt
        elif rec.payer_responsibility == "owner":
            owner_by_apt[rec.apartment_id] = owner_by_apt.get(rec.apartment_id, zero) + amt
        else:
            raise EngineValidationError(
                f"Unsupported payer_responsibility {rec.payer_responsibility!r} on ExpenseAllocation (id={rec.id})"
            )
        pct_by_apt[rec.apartment_id] = pct_by_apt.get(rec.apartment_id, _ZERO_PCT) + to_decimal(
            rec.share_pct, field_name="share_pct"
        )

    lines: list[ApartmentAllocationLine] = []
    sum_total = zero
    sum_tenant = zero
    sum_owner = zero
    for apt in apartments:
        assert apt.id is not None
        o = occupancies[apt.id]
        t_amt = tenant_by_apt.get(apt.id, zero)
        o_amt = owner_by_apt.get(apt.id, zero)
        tot_amt = t_amt + o_amt
        if tot_amt > zero and pct_by_apt.get(apt.id, _ZERO_PCT) > _ZERO_PCT:
            eff_pct = quantize_money(pct_by_apt[apt.id], decimals=4)
        elif tot_amt > zero and bill_total > zero:
            eff_pct = quantize_money((tot_amt / bill_total) * _HUNDRED, decimals=4)
        else:
            eff_pct = _ZERO_PCT
        lines.append(
            ApartmentAllocationLine(
                apartment_id=apt.id,
                apartment_name=apt.name,
                display_name=o.display_name,
                status=o.status,
                nominal_weight=eff_pct,
                adjusted_weight=eff_pct,
                effective_share_pct=eff_pct,
                total_charge=tot_amt,
                tenant_charge=t_amt,
                owner_charge=o_amt,
            )
        )
        sum_total += tot_amt
        sum_tenant += t_amt
        sum_owner += o_amt

    if sum_total != bill_total:
        raise EngineValidationError(
            f"ExpenseAllocations for bill '{bill.title}' total {sum_total}, expected bill amount {bill_total}"
        )
    method = profile.allocation_method if profile is not None else "per_mill"
    return ExpenseAllocationResult(
        allocation_method=method,
        total_amount=bill_total,
        total_allocated=sum_total,
        total_tenant_charge=sum_tenant,
        total_owner_charge=sum_owner,
        closed_unit_owner_pct=_ZERO_PCT,
        closed_unit_rule_applied=False,
        lines=tuple(lines),
    )


def build_monthly_actual_statement(
    building: BuildingRecord,
    apartments: Sequence[ApartmentRecord],
    occupancy_periods: Sequence[ApartmentOccupancyPeriodRecord],
    bills: Sequence[ExpenseBillRecord],
    year: int,
    month: int,
    *,
    profiles: Mapping[int, AllocationProfileRecord] | Sequence[AllocationProfileRecord] | None = None,
    occupancies: Mapping[int, ApartmentOccupancy] | None = None,
    precomputed_allocations: Mapping[int, ExpenseAllocationResult] | None = None,
    expense_allocations: Sequence[ExpenseAllocationRecord] | None = None,
    country_config: EffectiveConfig | None = None,
    due_date: date | None = None,
    notes: str | None = None,
    statement_status: str = "draft",
    issued_at: datetime | None = None,
    reference_date: date | None = None,
) -> MonthlyActualStatementResult:
    """Consolidate monthly-sheet bills into one period ``CommonChargeStatementRecord`` (GR/ES/IT).

    - Enforces ``billing_model == "monthly_actual"``.
    - Filters to ``(billing_year, billing_month) == (year, month)``, ``collection_mode == "common_charges"``,
      ``silo == "building"``, ``beneficiary_type == "building"``, non-void, and ``include_in_monthly_sheet=True``.
    - Accepts precomputed ``ExpenseAllocationResult`` mappings (e.g., submeter bills) or persisted
      ``common_charges`` cost-breakdown ``ExpenseAllocationRecord`` sequences (without direct payments).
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
        else resolve_apartment_occupancy(apartments, occupancy_periods, year, month)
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
    currency = (country_config.base_currency if country_config is not None else building.base_currency).strip().upper()
    decimals = currency_minor_units(currency)
    zero = quantize_money(0, decimals=decimals)

    records_by_bill_id: dict[int, list[ExpenseAllocationRecord]] = {}
    if expense_allocations is not None:
        for rec in expense_allocations:
            records_by_bill_id.setdefault(rec.expense_bill_id, []).append(rec)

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
        if (
            bill.status == "void"
            or bill.collection_mode != "common_charges"
            or not bill.include_in_monthly_sheet
            or bill.silo != "building"
            or bill.beneficiary_type != "building"
        ):
            excluded_bills.append(bill)
            continue
        if bill.track_settlement:
            raise EngineValidationError(
                f"Monthly-sheet bill '{bill.title}' cannot have track_settlement=True"
            )
        if bill.base_currency.strip().upper() != currency:
            raise EngineValidationError(
                f"Expense bill '{bill.title}' currency {bill.base_currency!r} does not match statement currency {currency!r}"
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
            "gen_tenant": zero,
            "heat_tenant": zero,
            "gen_owner": zero,
            "heat_owner": zero,
        }
        for apt_id in apt_ids
    }

    total_amount = zero
    total_tenant = zero
    total_owner = zero

    for _, _, bill in included_with_rank:
        prof = (
            profiles_by_id.get(bill.allocation_profile_id)
            if bill.allocation_profile_id is not None
            else None
        )
        has_precomputed = precomputed_allocations is not None and bill.id is not None and bill.id in precomputed_allocations
        bill_records = tuple(records_by_bill_id.get(bill.id, ())) if bill.id is not None else ()
        if has_precomputed and bill_records:
            raise EngineValidationError(
                f"Bill '{bill.title}' cannot supply both precomputed_allocations and expense_allocations"
            )
        if has_precomputed:
            assert bill.id is not None and precomputed_allocations is not None
            alloc = _validate_precomputed_allocation(bill, precomputed_allocations[bill.id], apt_ids, decimals=decimals)
            _, display_group, category_key = classify_bill_group(bill, prof)
        elif bill_records:
            alloc = _allocation_result_from_records(
                bill, bill_records, apartments, occ, apt_ids, prof, currency=currency, decimals=decimals
            )
            _, display_group, category_key = classify_bill_group(bill, prof)
        else:
            alloc, display_group, category_key = allocate_single_bill(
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
            MonthlyStatementBillLine(
                bill=bill,
                display_group=display_group,
                allocation=alloc,
                category_key=category_key,
                expense_allocations=bill_records,
            )
        )
        total_amount += alloc.total_allocated
        total_tenant += alloc.total_tenant_charge
        total_owner += alloc.total_owner_charge

        seen_in_alloc: set[int] = set()
        for line in alloc.lines:
            seen_in_alloc.add(line.apartment_id)
            if line.effective_share_pct <= Decimal("0") and line.total_charge == zero:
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
        for missing_apt_id in apt_ids - seen_in_alloc:
            per_apt_hidden_count[missing_apt_id] += 1

    total_amount_q = quantize_money(total_amount, decimals=decimals)
    total_tenant_q = quantize_money(total_tenant, decimals=decimals)
    total_owner_q = quantize_money(total_owner, decimals=decimals)

    apt_statements: list[ApartmentMonthlyBreakdown] = []
    for apt in apartments:
        assert apt.id is not None
        o = occ[apt.id]
        bucket = per_apt_totals[apt.id]
        gen_t = quantize_money(bucket["gen_tenant"], decimals=decimals)
        heat_t = quantize_money(bucket["heat_tenant"], decimals=decimals)
        tot_t = quantize_money(gen_t + heat_t, decimals=decimals)
        gen_o = quantize_money(bucket["gen_owner"], decimals=decimals)
        heat_o = quantize_money(bucket["heat_owner"], decimals=decimals)
        tot_o = quantize_money(gen_o + heat_o, decimals=decimals)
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
                total_charge=quantize_money(tot_t + tot_o, decimals=decimals),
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
