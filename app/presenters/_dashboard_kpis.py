"""Internal KPI and oil-summary builders for ``DashboardPresenter``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from app.countries import EffectiveConfig
from app.domain.building import (
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
)
from app.domain.ledger import (
    CommonChargeStatementRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines import (
    EngineValidationError,
    convert_tank_cm_to_liters,
    quantize_money,
    resolve_payment_credit,
    split_tenant_liability,
    valuate_oil_inventory,
    zero_if_dust,
)
from app.presenters._dashboard_models import DashboardKpiCard, OilSummaryCard
from app.presenters._helpers import BuildingSiloScope
from app.presenters.context import SiloName

_ZERO = Decimal("0.00")
_HUNDRED = Decimal("100")


def build_oil_summary_card(
    *,
    building: BuildingRecord,
    effective_config: EffectiveConfig,
    scope: BuildingSiloScope,
    balances: list[OilTankBalanceRecord],
    purchases: list[OilPurchaseRecord],
    year: int,
    month: int,
    period_end: date,
) -> OilSummaryCard:
    """Assemble the heating-oil summary card using ``inventory_settlement_engine``."""
    period_purchases = [
        p
        for p in purchases
        if (p.billing_year or p.purchase_date.year) == year
        and (p.billing_month or p.purchase_date.month) == month
    ]
    period_liters = quantize_money(sum((p.liters for p in period_purchases), _ZERO), decimals=2)
    period_cost = quantize_money(sum((p.total_cost for p in period_purchases), _ZERO), decimals=2)

    eligible_balances = [b for b in balances if b.measured_at.date() <= period_end]
    latest_bal: OilTankBalanceRecord | None = eligible_balances[-1] if eligible_balances else None

    remaining_liters = _ZERO
    level_cm: Decimal | None = None
    capacity_liters: Decimal | None = None
    fill_pct: Decimal | None = None
    estimated_value = _ZERO
    unit_price: Decimal | None = None
    last_measured_at: datetime | None = None

    if latest_bal is not None:
        last_measured_at = latest_bal.measured_at
        level_cm = latest_bal.level_cm
        remaining_liters = quantize_money(latest_bal.liters, decimals=2)

        if level_cm is not None:
            try:
                conv = convert_tank_cm_to_liters(level_cm, building=building, config=effective_config)
                if remaining_liters <= _ZERO and conv.liters > _ZERO:
                    remaining_liters = conv.liters
                capacity_liters = conv.capacity_liters
                fill_pct = conv.fill_pct
            except EngineValidationError:
                pass
        elif building.oil_tank_height_cm is not None and building.oil_tank_height_cm > 0:
            try:
                cap_conv = convert_tank_cm_to_liters(
                    building.oil_tank_height_cm, building=building, config=effective_config
                )
                capacity_liters = cap_conv.liters
                if capacity_liters > 0:
                    fill_pct = quantize_money((remaining_liters / capacity_liters) * _HUNDRED, decimals=2)
            except EngineValidationError:
                pass

        estimated_value, unit_price = _valuate_oil_snapshot(
            remaining_liters=remaining_liters,
            latest_bal=latest_bal,
            purchases=purchases,
            building=building,
            effective_config=effective_config,
        )
    elif purchases:
        remaining_from_layers = sum(
            (p.remaining_liters for p in purchases if p.remaining_liters is not None), _ZERO
        )
        if remaining_from_layers > _ZERO:
            remaining_liters = quantize_money(remaining_from_layers, decimals=2)
            estimated_value, unit_price = _valuate_oil_snapshot(
                remaining_liters=remaining_liters,
                latest_bal=None,
                purchases=purchases,
                building=building,
                effective_config=effective_config,
            )

    return OilSummaryCard(
        silo="BUILDING_SILO",
        currency=effective_config.base_currency,
        remaining_liters=remaining_liters,
        estimated_value=estimated_value,
        effective_unit_price=unit_price,
        level_cm=level_cm,
        capacity_liters=capacity_liters,
        fill_pct=fill_pct,
        last_measured_at=last_measured_at,
        period_purchases_liters=period_liters,
        period_purchases_cost=period_cost,
        is_read_only=not scope.building_silo_write,
    )


def _valuate_oil_snapshot(
    *,
    remaining_liters: Decimal,
    latest_bal: OilTankBalanceRecord | None,
    purchases: list[OilPurchaseRecord],
    building: BuildingRecord,
    effective_config: EffectiveConfig,
) -> tuple[Decimal, Decimal | None]:
    if remaining_liters <= _ZERO:
        return _ZERO, (latest_bal.unit_price if latest_bal is not None else None)
    if purchases:
        for method in ("fifo", "weighted_average"):
            try:
                val = valuate_oil_inventory(
                    remaining_liters, purchases, method=method, building=building, config=effective_config
                )
                return val.estimated_value, val.effective_unit_price
            except EngineValidationError:
                continue
    if latest_bal is not None:
        est = quantize_money(latest_bal.estimated_value, decimals=2)
        u_price = latest_bal.unit_price
        if est <= _ZERO and u_price is not None and u_price > _ZERO:
            est = quantize_money(remaining_liters * u_price, decimals=2)
        return est, u_price
    return _ZERO, None


def compose_dashboard_kpis(
    *,
    scope: BuildingSiloScope,
    currency: str,
    year: int,
    month: int,
    period_start: date,
    period_end: date,
    all_bills: list[ExpenseBillRecord],
    stmt_by_id: dict[int, CommonChargeStatementRecord],
    occ_leases: tuple[LeaseRecord, ...],
    payers_by_lease: dict[int, list[LeasePayerRecord]],
    my_payer_ids: frozenset[int],
    payment_by_id: dict[int, PaymentRecord],
    all_allocations: list[PaymentAllocationRecord],
    unpaid_cc_total: Decimal,
    unpaid_cc_count: int,
    unpaid_spec_total: Decimal,
    unpaid_spec_count: int,
    pending_pmt_total: Decimal,
    pending_pmt_count: int,
) -> tuple[DashboardKpiCard, ...]:
    """Assemble Bento KPI cards scoped strictly to the actor's allowed Silos."""
    if scope.effective_role == "tenant":
        return _compose_tenant_kpis(
            scope=scope,
            currency=currency,
            year=year,
            month=month,
            period_start=period_start,
            period_end=period_end,
            occ_leases=occ_leases,
            payers_by_lease=payers_by_lease,
            my_payer_ids=my_payer_ids,
            payment_by_id=payment_by_id,
            all_allocations=all_allocations,
            unpaid_cc_total=unpaid_cc_total,
            unpaid_cc_count=unpaid_cc_count,
            unpaid_spec_total=unpaid_spec_total,
            unpaid_spec_count=unpaid_spec_count,
        )

    cards: list[DashboardKpiCard] = []
    if "OWNERSHIP_SILO" in scope.allowed_silos:
        active_leases = [
            ls
            for ls in occ_leases
            if ls.is_active
            and not ls.is_owner_occupied
            and ls.apartment_id in scope.visible_apartment_ids
            and ls.start_date <= period_end
            and (ls.end_date is None or ls.end_date >= period_start)
        ]
        rent_expected, rent_collected = _compute_rent_totals(
            leases=active_leases, year=year, month=month, payment_by_id=payment_by_id, all_allocations=all_allocations
        )
        rent_unpaid = max(_ZERO, zero_if_dust(rent_expected - rent_collected))
        cards.extend(
            [
                DashboardKpiCard(
                    id="rent_expected", label_key="dashboard.kpi.rent_expected", silo="OWNERSHIP_SILO",
                    value=rent_expected, currency=currency, secondary_value=rent_collected,
                    secondary_label_key="dashboard.kpi.rent_collected", is_read_only=scope.is_read_only,
                    route="#leases", guide_id="kpi-rent-expected",
                ),
                DashboardKpiCard(
                    id="rent_unpaid", label_key="dashboard.kpi.rent_unpaid", silo="OWNERSHIP_SILO",
                    value=rent_unpaid, currency=currency, tone="danger" if rent_unpaid > _ZERO else "success",
                    is_read_only=scope.is_read_only, route="#payments", guide_id="kpi-rent-unpaid",
                ),
            ]
        )

    if "OWNERSHIP_SILO" not in scope.allowed_silos and "BUILDING_SILO" in scope.allowed_silos:
        monthly_bills = [
            b for b in all_bills if b.billing_year == year and b.billing_month == month and b.include_in_monthly_sheet
        ]
        monthly_total = quantize_money(sum((b.amount_base for b in monthly_bills), _ZERO), decimals=2)
        if monthly_total == _ZERO:
            cur_stmt = next((s for s in stmt_by_id.values() if s.year == year and s.month == month), None)
            if cur_stmt is not None and cur_stmt.total_amount > _ZERO:
                monthly_total = quantize_money(cur_stmt.total_amount, decimals=2)
        cards.append(
            DashboardKpiCard(
                id="monthly_common_charges", label_key="dashboard.kpi.monthly_common_charges",
                silo="BUILDING_SILO", value=monthly_total, currency=currency, count=len(monthly_bills),
                is_read_only=not scope.building_silo_write, route="#common-charges",
                guide_id="kpi-monthly-common-charges",
            )
        )

    cards.append(
        DashboardKpiCard(
            id="unpaid_common_charges", label_key="dashboard.kpi.unpaid_common_charges",
            silo="BUILDING_SILO", value=unpaid_cc_total, currency=currency, count=unpaid_cc_count,
            tone="danger" if unpaid_cc_total > _ZERO else "success",
            is_read_only=not scope.building_silo_write, route="#common-charges",
            guide_id="kpi-unpaid-common-charges",
        )
    )

    spec_silo: SiloName = "OWNERSHIP_SILO" if "OWNERSHIP_SILO" in scope.allowed_silos else "BUILDING_SILO"
    cards.append(
        DashboardKpiCard(
            id="unpaid_specific_bills", label_key="dashboard.kpi.unpaid_specific_bills",
            silo=spec_silo, value=unpaid_spec_total, currency=currency, count=unpaid_spec_count,
            tone="warning" if unpaid_spec_total > _ZERO else "success",
            is_read_only=scope.is_read_only if spec_silo == "OWNERSHIP_SILO" else not scope.building_silo_write,
            route="#expenses", guide_id="kpi-unpaid-specific-bills",
        )
    )

    if not scope.is_read_only:
        rev_silo: SiloName = "OWNERSHIP_SILO" if "OWNERSHIP_SILO" in scope.allowed_silos else "BUILDING_SILO"
        cards.append(
            DashboardKpiCard(
                id="pending_review_payments", label_key="dashboard.kpi.pending_review_payments",
                silo=rev_silo, value=pending_pmt_total, currency=currency, count=pending_pmt_count,
                tone="warning" if pending_pmt_count > 0 else "success", is_read_only=False,
                route="#payments", guide_id="kpi-pending-review-payments",
            )
        )
    return tuple(cards)


def _compute_rent_totals(
    *,
    leases: list[LeaseRecord],
    year: int,
    month: int,
    payment_by_id: dict[int, PaymentRecord],
    all_allocations: list[PaymentAllocationRecord],
) -> tuple[Decimal, Decimal]:
    lease_ids = {ls.id for ls in leases if ls.id is not None}
    expected = quantize_money(sum((ls.monthly_rent for ls in leases), _ZERO), decimals=2)
    collected = _ZERO
    for alloc in all_allocations:
        if alloc.target_type != "rent" or alloc.billing_year != year or alloc.billing_month != month:
            continue
        pmt = payment_by_id.get(alloc.payment_id)
        if pmt is not None and pmt.lease_id in lease_ids and resolve_payment_credit(pmt).is_verified:
            collected = quantize_money(collected + alloc.allocated_amount, decimals=2)
    return expected, collected


def _compose_tenant_kpis(
    *,
    scope: BuildingSiloScope,
    currency: str,
    year: int,
    month: int,
    period_start: date,
    period_end: date,
    occ_leases: tuple[LeaseRecord, ...],
    payers_by_lease: dict[int, list[LeasePayerRecord]],
    my_payer_ids: frozenset[int],
    payment_by_id: dict[int, PaymentRecord],
    all_allocations: list[PaymentAllocationRecord],
    unpaid_cc_total: Decimal,
    unpaid_cc_count: int,
    unpaid_spec_total: Decimal,
    unpaid_spec_count: int,
) -> tuple[DashboardKpiCard, ...]:
    rent_due_total = _ZERO
    for ls in occ_leases:
        if (
            ls.id is None
            or not ls.is_active
            or ls.is_owner_occupied
            or ls.start_date > period_end
            or (ls.end_date is not None and ls.end_date < period_start)
        ):
            continue
        lease_expected = quantize_money(ls.monthly_rent, decimals=2)
        active_payers = [p for p in payers_by_lease.get(ls.id, []) if p.is_active]
        lease_payer_ids = {p.id for p in active_payers if p.id is not None}
        if my_payer_ids and (my_payer_ids & lease_payer_ids) and lease_expected > _ZERO:
            try:
                shares = split_tenant_liability(lease_expected, ls, active_payers, charge_category="rent")
                if any(s.lease_payer_id is not None for s in shares):
                    lease_expected = quantize_money(
                        sum((s.amount_due for s in shares if s.lease_payer_id in my_payer_ids), _ZERO),
                        decimals=2,
                    )
            except EngineValidationError:
                pass

        lease_paid = _ZERO
        for alloc in all_allocations:
            if alloc.target_type != "rent" or alloc.billing_year != year or alloc.billing_month != month:
                continue
            pmt = payment_by_id.get(alloc.payment_id)
            if pmt is None or pmt.lease_id != ls.id or not resolve_payment_credit(pmt).is_verified:
                continue
            if my_payer_ids:
                eff_payer_id = alloc.lease_payer_id if alloc.lease_payer_id is not None else pmt.lease_payer_id
                if eff_payer_id is not None and eff_payer_id not in my_payer_ids:
                    continue
            lease_paid = quantize_money(lease_paid + alloc.allocated_amount, decimals=2)

        rent_due_total = quantize_money(
            rent_due_total + max(_ZERO, zero_if_dust(lease_expected - lease_paid)), decimals=2
        )

    total_balance = quantize_money(unpaid_cc_total + rent_due_total + unpaid_spec_total, decimals=2)
    return (
        DashboardKpiCard(
            id="my_total_balance_due", label_key="dashboard.kpi.my_total_balance_due",
            silo="TENANCY_SILO", value=total_balance, currency=currency,
            tone="danger" if total_balance > _ZERO else "success", is_read_only=scope.is_read_only,
            route="/portal/tenant", guide_id="kpi-my-total-balance",
        ),
        DashboardKpiCard(
            id="my_common_charges_due", label_key="dashboard.kpi.my_common_charges_due",
            silo="TENANCY_SILO", value=unpaid_cc_total, currency=currency, count=unpaid_cc_count,
            tone="danger" if unpaid_cc_total > _ZERO else "success", is_read_only=True,
            route="/portal/tenant", guide_id="kpi-my-common-charges",
        ),
        DashboardKpiCard(
            id="my_rent_due", label_key="dashboard.kpi.my_rent_due",
            silo="TENANCY_SILO", value=rent_due_total, currency=currency,
            tone="danger" if rent_due_total > _ZERO else "success", is_read_only=scope.is_read_only,
            route="/portal/tenant", guide_id="kpi-my-rent",
        ),
        DashboardKpiCard(
            id="my_specific_bills_due", label_key="dashboard.kpi.my_specific_bills_due",
            silo="TENANCY_SILO", value=unpaid_spec_total, currency=currency, count=unpaid_spec_count,
            tone="warning" if unpaid_spec_total > _ZERO else "success", is_read_only=scope.is_read_only,
            route="/portal/tenant", guide_id="kpi-my-specific-bills",
        ),
    )
