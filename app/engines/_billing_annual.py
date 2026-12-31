"""Annual budget-advance reconciliation engine (DE/FR/US annual_budget_advance model).

Zero framework, database, or repository dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from app.countries.registry import EffectiveConfig
from app.domain.building import (
    AllocationProfileRecord,
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
    BuildingRecord,
)
from app.domain.ledger import ExpenseBillRecord
from app.engines._billing_rules import (
    allocate_single_bill,
    index_profiles,
    validate_building_and_apartments,
    validate_period_bounds,
    ym_index,
)
from app.engines._common import (
    DUST_THRESHOLD,
    EngineValidationError,
    quantize_money,
    zero_if_dust,
)
from app.engines.allocation_engine import (
    DEFAULT_CLOSED_UNIT_OWNER_PCT,
    ApartmentOccupancy,
    resolve_apartment_occupancy,
)

_ZERO_MONEY = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class BudgetAdvanceEntry:
    """Periodic budget advance (Hausgeld / Vorauszahlung / provision) credited to a unit."""

    apartment_id: int
    amount: Decimal
    period_year: int | None = None
    period_month: int | None = None
    payer_responsibility: Literal["tenant", "owner"] = "tenant"
    payment_date: date | None = None
    verification_status: str = "verified"
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class ApartmentAnnualReconciliation:
    """Annual actual-vs-advances settlement for a single apartment."""

    apartment_id: int
    apartment_name: str
    actual_tenant_charge: Decimal
    actual_owner_charge: Decimal
    actual_total: Decimal
    tenant_advances: Decimal
    owner_advances: Decimal
    advances_total: Decimal
    tenant_net_settlement: Decimal
    owner_net_settlement: Decimal
    net_settlement: Decimal
    settlement_direction: Literal["charge_due", "refund_credit", "settled"]
    suggested_periodic_advance: Decimal


@dataclass(frozen=True, slots=True)
class AnnualBudgetReconciliationResult:
    """Building-level annual_budget_advance reconciliation summary."""

    building_id: int
    fiscal_year: int
    billing_model: str
    currency: str
    period_start: date
    period_end: date
    advance_installments: int
    total_actual: Decimal
    total_advances: Decimal
    total_net_settlement: Decimal
    total_charge_due: Decimal
    total_refund_credit: Decimal
    ignored_unverified_advances: Decimal
    lines: tuple[ApartmentAnnualReconciliation, ...]

    def by_apartment(self) -> dict[int, ApartmentAnnualReconciliation]:
        """Return annual reconciliation lines indexed by apartment_id."""
        return {item.apartment_id: item for item in self.lines}


def _settlement_direction(net: Decimal) -> Literal["charge_due", "refund_credit", "settled"]:
    if net > 0:
        return "charge_due"
    if net < 0:
        return "refund_credit"
    return "settled"


def reconcile_annual_budget_advance(
    building: BuildingRecord,
    apartments: Sequence[ApartmentRecord],
    fiscal_year: int,
    advances: Sequence[BudgetAdvanceEntry] | Mapping[int, Decimal | int | str | float],
    *,
    actual_bills: Sequence[ExpenseBillRecord] = (),
    occupancy_periods: Sequence[ApartmentOccupancyPeriodRecord] = (),
    profiles: Mapping[int, AllocationProfileRecord] | Sequence[AllocationProfileRecord] | None = None,
    actual_charges_by_apartment: Mapping[int, Decimal | int | str | float] | None = None,
    country_config: EffectiveConfig | None = None,
    period_start: date | None = None,
    period_end: date | None = None,
    advance_installments: int = 12,
    dust_threshold: Decimal | int | str | float = DUST_THRESHOLD,
) -> AnnualBudgetReconciliationResult:
    """Reconcile periodic budget advances against actual annual expenses (DE/FR/US).

    Computes ``actual - advances`` per apartment:
    - Positive ``net_settlement`` -> additional charge due (``charge_due``).
    - Negative ``net_settlement`` -> credit/refund owed back (``refund_credit``).
    - Applies dust zeroing (``|net| <= threshold -> 0.00``) and ignores unverified
      ``BudgetAdvanceEntry`` records (``verification_status != "verified"``).
    """
    validate_period_bounds(fiscal_year, 1, label="fiscal")
    apt_ids = validate_building_and_apartments(building, apartments)

    effective_model = country_config.billing_model if country_config is not None else building.billing_model
    if effective_model != "annual_budget_advance":
        raise EngineValidationError(
            f"reconcile_annual_budget_advance requires billing_model='annual_budget_advance', got {effective_model!r}"
        )

    if isinstance(advance_installments, bool) or not isinstance(advance_installments, int) or advance_installments <= 0:
        raise EngineValidationError(
            f"advance_installments must be a positive integer, got {advance_installments!r}"
        )

    eff_start = date(fiscal_year, 1, 1) if period_start is None else period_start
    eff_end = date(fiscal_year, 12, 31) if period_end is None else period_end
    if eff_end < eff_start:
        raise EngineValidationError(f"period_end ({eff_end}) cannot precede period_start ({eff_start})")

    if actual_charges_by_apartment is not None and actual_bills:
        raise EngineValidationError("Provide either actual_bills or actual_charges_by_apartment, not both")

    actual_tenant_by_apt: dict[int, Decimal] = {apt_id: _ZERO_MONEY for apt_id in apt_ids}
    actual_owner_by_apt: dict[int, Decimal] = {apt_id: _ZERO_MONEY for apt_id in apt_ids}

    start_ym = ym_index(eff_start.year, eff_start.month)
    end_ym = ym_index(eff_end.year, eff_end.month)

    if actual_charges_by_apartment is not None:
        for apt_id, raw_amt in actual_charges_by_apartment.items():
            if apt_id not in apt_ids:
                raise EngineValidationError(
                    f"actual_charges_by_apartment contains unknown apartment_id {apt_id}"
                )
            amt_q = quantize_money(raw_amt, decimals=2)
            if amt_q < 0:
                raise EngineValidationError(
                    f"Actual charge for apartment {apt_id} must be non-negative, got {amt_q}"
                )
            actual_tenant_by_apt[apt_id] = amt_q
    else:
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
        occ_cache: dict[tuple[int, int], dict[int, ApartmentOccupancy]] = {}

        for bill in actual_bills:
            if bill.building_id != building.id or bill.organization_id != building.organization_id:
                raise EngineValidationError(
                    f"Expense bill '{bill.title}' does not belong to building {building.id}"
                )
            validate_period_bounds(bill.billing_year, bill.billing_month, label="billing")
            bill_ym = ym_index(bill.billing_year, bill.billing_month)
            if (
                bill_ym < start_ym
                or bill_ym > end_ym
                or bill.status == "void"
                or bill.collection_mode != "common_charges"
                or bill.silo != "building"
                or bill.beneficiary_type != "building"
            ):
                continue

            period_key = (bill.billing_year, bill.billing_month)
            if period_key not in occ_cache:
                occ_cache[period_key] = resolve_apartment_occupancy(
                    apartments, occupancy_periods, bill.billing_year, bill.billing_month
                )
            alloc, _, _ = allocate_single_bill(
                bill,
                apartments,
                occ_cache[period_key],
                apt_ids,
                profiles_by_id,
                ordered_profiles,
                default_method=default_method,
                default_closed_pct=default_closed_pct,
            )
            for line in alloc.lines:
                actual_tenant_by_apt[line.apartment_id] += line.tenant_charge
                actual_owner_by_apt[line.apartment_id] += line.owner_charge

    tenant_adv_by_apt: dict[int, Decimal] = {apt_id: _ZERO_MONEY for apt_id in apt_ids}
    owner_adv_by_apt: dict[int, Decimal] = {apt_id: _ZERO_MONEY for apt_id in apt_ids}
    ignored_unverified = _ZERO_MONEY

    if isinstance(advances, Mapping):
        for apt_id, raw_adv in advances.items():
            if apt_id not in apt_ids:
                raise EngineValidationError(f"advances contains unknown apartment_id {apt_id}")
            adv_q = quantize_money(raw_adv, decimals=2)
            if adv_q < 0:
                raise EngineValidationError(
                    f"Advance amount for apartment {apt_id} must be non-negative, got {adv_q}"
                )
            if actual_tenant_by_apt[apt_id] == 0 and actual_owner_by_apt[apt_id] > 0:
                owner_adv_by_apt[apt_id] += adv_q
            else:
                tenant_adv_by_apt[apt_id] += adv_q
    else:
        for entry in advances:
            if entry.apartment_id not in apt_ids:
                raise EngineValidationError(
                    f"Advance entry targets unknown apartment_id {entry.apartment_id}"
                )
            if entry.payer_responsibility not in ("tenant", "owner"):
                raise EngineValidationError(
                    f"Advance payer_responsibility must be 'tenant' or 'owner', got {entry.payer_responsibility!r}"
                )
            amt_q = quantize_money(entry.amount, decimals=2)
            if amt_q < 0:
                raise EngineValidationError(
                    f"Advance amount for apartment {entry.apartment_id} must be non-negative, got {amt_q}"
                )

            if entry.period_year is not None:
                if entry.period_month is not None:
                    validate_period_bounds(entry.period_year, entry.period_month, label="advance_period")
                    entry_ym = ym_index(entry.period_year, entry.period_month)
                    if entry_ym < start_ym or entry_ym > end_ym:
                        continue
                else:
                    validate_period_bounds(entry.period_year, 1, label="advance_period")
                    if entry.period_year < eff_start.year or entry.period_year > eff_end.year:
                        continue
            elif entry.payment_date is not None:
                if entry.payment_date < eff_start or entry.payment_date > eff_end:
                    continue

            if entry.verification_status != "verified":
                ignored_unverified += amt_q
                continue

            if entry.payer_responsibility == "owner":
                owner_adv_by_apt[entry.apartment_id] += amt_q
            else:
                tenant_adv_by_apt[entry.apartment_id] += amt_q

    lines: list[ApartmentAnnualReconciliation] = []
    total_actual = _ZERO_MONEY
    total_advances = _ZERO_MONEY
    total_net = _ZERO_MONEY
    total_charge_due = _ZERO_MONEY
    total_refund_credit = _ZERO_MONEY
    installments_dec = Decimal(advance_installments)

    for apt in apartments:
        assert apt.id is not None
        act_t = quantize_money(actual_tenant_by_apt[apt.id], decimals=2)
        act_o = quantize_money(actual_owner_by_apt[apt.id], decimals=2)
        act_tot = quantize_money(act_t + act_o, decimals=2)

        adv_t = quantize_money(tenant_adv_by_apt[apt.id], decimals=2)
        adv_o = quantize_money(owner_adv_by_apt[apt.id], decimals=2)
        adv_tot = quantize_money(adv_t + adv_o, decimals=2)

        net_t = zero_if_dust(act_t - adv_t, threshold=dust_threshold)
        net_o = zero_if_dust(act_o - adv_o, threshold=dust_threshold)
        net_tot = zero_if_dust(act_tot - adv_tot, threshold=dust_threshold)
        direction = _settlement_direction(net_tot)

        total_actual += act_tot
        total_advances += adv_tot
        total_net += net_tot
        if net_tot > 0:
            total_charge_due += net_tot
        elif net_tot < 0:
            total_refund_credit += abs(net_tot)

        lines.append(
            ApartmentAnnualReconciliation(
                apartment_id=apt.id,
                apartment_name=apt.name,
                actual_tenant_charge=act_t,
                actual_owner_charge=act_o,
                actual_total=act_tot,
                tenant_advances=adv_t,
                owner_advances=adv_o,
                advances_total=adv_tot,
                tenant_net_settlement=net_t,
                owner_net_settlement=net_o,
                net_settlement=net_tot,
                settlement_direction=direction,
                suggested_periodic_advance=quantize_money(act_tot / installments_dec, decimals=2),
            )
        )

    currency = country_config.base_currency if country_config is not None else building.base_currency
    return AnnualBudgetReconciliationResult(
        building_id=building.id,
        fiscal_year=fiscal_year,
        billing_model=effective_model,
        currency=currency,
        period_start=eff_start,
        period_end=eff_end,
        advance_installments=advance_installments,
        total_actual=quantize_money(total_actual, decimals=2),
        total_advances=quantize_money(total_advances, decimals=2),
        total_net_settlement=zero_if_dust(total_net, threshold=dust_threshold),
        total_charge_due=quantize_money(total_charge_due, decimals=2),
        total_refund_credit=quantize_money(total_refund_credit, decimals=2),
        ignored_unverified_advances=quantize_money(ignored_unverified, decimals=2),
        lines=tuple(lines),
    )
