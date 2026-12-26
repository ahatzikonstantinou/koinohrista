"""Internal KPI and oil-summary builders for ``DashboardPresenter``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal

from app.countries import EffectiveConfig
from app.domain.building import (
    BuildingRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
    ReserveFundEntryRecord,
)
from app.domain.ledger import (
    CommonChargeStatementRecord,
    ExpenseBillRecord,
    PaymentRecord,
    ProviderPaymentRecord,
)
from app.engines import (
    EngineValidationError,
    ReserveFundBalanceResult,
    calculate_reserve_fund_balance,
    convert_tank_cm_to_liters,
    quantize_money,
    valuate_oil_inventory,
)
from app.engines._common import currency_minor_units
from app.presenters._dashboard_models import DashboardKpiCard, OilSummaryCard
from app.presenters._helpers import BuildingSiloScope
from app.presenters.context import SiloName
from app.repositories.interfaces import FinanceLedgerRepositoryPort
from app.schemas.rent import RentChargeOut, RentCurrencyTotalsOut

_ZERO = Decimal("0.00")
_HUNDRED = Decimal("100")


def build_reserve_fund_summary(
    *,
    building: BuildingRecord,
    entries: Sequence[ReserveFundEntryRecord],
    as_of_date: date | None = None,
    target_minimum_balance: Decimal | None = None,
) -> ReserveFundBalanceResult:
    """Compute the live building reserve-fund balance via ``escrow_deposit_engine``."""
    return calculate_reserve_fund_balance(
        building.initial_reserve_fund if building.initial_reserve_fund is not None else _ZERO,
        entries,
        as_of_date=as_of_date,
        target_minimum_balance=target_minimum_balance,
    )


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
    latest_bal: OilTankBalanceRecord | None = (
        max(eligible_balances, key=lambda b: (b.measured_at, b.id or 0))
        if eligible_balances
        else None
    )
    eligible_purchases = [p for p in purchases if p.purchase_date <= period_end]

    remaining_liters = _ZERO
    level_cm: Decimal | None = None
    capacity_liters: Decimal | None = None
    fill_pct: Decimal | None = None
    estimated_value = _ZERO
    unit_price: Decimal | None = None
    last_measured_at: datetime | None = None

    if latest_bal is not None:
        last_measured_at = latest_bal.measured_at
        later_purchases = [p for p in eligible_purchases if p.purchase_date > latest_bal.measured_at.date()]
        base_liters = quantize_money(latest_bal.liters, decimals=2)

        if later_purchases:
            remaining_liters = quantize_money(
                base_liters + sum((p.liters for p in later_purchases), _ZERO), decimals=2
            )
            if building.oil_tank_height_cm is not None and building.oil_tank_height_cm > 0:
                try:
                    cap_conv = convert_tank_cm_to_liters(
                        building.oil_tank_height_cm, building=building, config=effective_config
                    )
                    capacity_liters = cap_conv.liters
                    if capacity_liters > 0:
                        fill_pct = quantize_money((remaining_liters / capacity_liters) * _HUNDRED, decimals=2)
                except EngineValidationError:
                    pass
        else:
            level_cm = latest_bal.level_cm
            remaining_liters = base_liters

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
            purchases=eligible_purchases or purchases,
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


def evaluate_unpaid_provider_bills(
    *,
    all_bills: Sequence[ExpenseBillRecord],
    provider_payments: Sequence[ProviderPaymentRecord],
    scope: BuildingSiloScope,
    year: int,
    month: int,
    currency: str,
) -> tuple[Decimal, int]:
    """Compute unpaid provider payables strictly separate from tenant/owner receivables."""
    if scope.effective_role == "tenant":
        return _ZERO, 0

    pp_by_bill: dict[int, list[ProviderPaymentRecord]] = defaultdict(list)
    for pp in provider_payments:
        pp_by_bill[pp.expense_bill_id].append(pp)

    total_unpaid = quantize_money(Decimal("0"), currency=currency)
    count = 0
    for bill in all_bills:
        if bill.id is None or bill.status != "issued" or (bill.billing_year, bill.billing_month) > (year, month):
            continue
        if "OWNERSHIP_SILO" in scope.allowed_silos and "BUILDING_SILO" not in scope.allowed_silos:
            if bill.apartment_id not in scope.visible_apartment_ids:
                continue
        elif bill.silo != "building":
            continue

        b_cur = bill.base_currency or currency
        zero_b = quantize_money(Decimal("0"), currency=b_cur)
        amt_base = quantize_money(bill.amount_base, currency=b_cur)
        bps = pp_by_bill.get(bill.id, [])
        if bps:
            bill_eff_cur = bill.currency_original if bill.amount_original is not None else b_cur
            net_eff = sum((-p.amount if p.reverses_id is not None else p.amount for p in bps), Decimal("0"))
            fx = bill.exchange_rate_to_base if bill.exchange_rate_to_base is not None else Decimal("1")
            net_base = quantize_money(
                net_eff * fx if bill.amount_original is not None and bill_eff_cur != b_cur else net_eff,
                currency=b_cur,
            )
            bal = max(zero_b, quantize_money(amt_base - max(zero_b, net_base), currency=b_cur))
        elif bill.provider_paid_date is not None:
            bal = zero_b
        else:
            bal = amt_base

        if bal > zero_b:
            count += 1
            if b_cur == currency:
                total_unpaid = quantize_money(total_unpaid + bal, currency=currency)
    return total_unpaid, count


def evaluate_credit_and_advance_totals(
    *,
    finance_repo: FinanceLedgerRepositoryPort | None,
    org_id: int,
    building_id: int,
    scope: BuildingSiloScope,
    my_payer_ids: frozenset[int],
    payment_by_id: dict[int, PaymentRecord],
    currency: str,
) -> tuple[Decimal | None, Decimal | None, int]:
    """Sum free credits (excluding restricted/unverified) and issued earmarked advances separately."""
    if finance_repo is None:
        return None, None, 0

    zero_c = quantize_money(Decimal("0"), currency=currency)
    is_tenant = scope.effective_role == "tenant"
    has_bld = "BUILDING_SILO" in scope.allowed_silos
    has_own = "OWNERSHIP_SILO" in scope.allowed_silos

    def _rel_visible(rel) -> bool:
        if rel.building_id != building_id or rel.apartment_id not in scope.visible_apartment_ids:
            return False
        if is_tenant:
            return rel.payer_responsibility == "tenant" and rel.lease_payer_id in my_payer_ids
        if rel.silo == "building":
            return has_bld or has_own
        return has_own

    free_total = zero_c
    sources = [
        src for src in finance_repo.list_credit_sources(organization_id=org_id, include_restricted=False)
        if src.id is not None and not src.is_restricted and src.currency == currency and _rel_visible(src.relationship)
    ]
    sources = [
        src for src in sources
        if src.payment_id is None
        or (
            src.payment_id in payment_by_id
            and payment_by_id[src.payment_id].verification_status == "verified"
        )
    ]
    if sources:
        used_by_src: dict[int, Decimal] = defaultdict(Decimal)
        for entry in finance_repo.list_credit_entries(
            organization_id=org_id, credit_source_ids=[s.id for s in sources if s.id is not None]
        ):
            if entry.entry_type in ("application", "refund", "reversal"):
                used_by_src[entry.credit_source_id] += entry.amount
        for src in sources:
            assert src.id is not None
            avail = max(zero_c, quantize_money(src.original_amount - used_by_src.get(src.id, zero_c), currency=currency))
            free_total = quantize_money(free_total + avail, currency=currency)

    earmarked_total = zero_c
    earmarked_count = 0
    for adv in finance_repo.list_advance_requests(
        organization_id=org_id, building_id=building_id, status="issued"
    ):
        if adv.id is None:
            continue
        for comm in finance_repo.list_advance_commitments(organization_id=org_id, advance_request_id=adv.id):
            if comm.currency != currency or not _rel_visible(comm.relationship):
                continue
            amt = quantize_money(comm.collected_amount, decimals=currency_minor_units(comm.currency))
            if amt > zero_c:
                earmarked_total = quantize_money(earmarked_total + amt, currency=currency)
                earmarked_count += 1
    return free_total, earmarked_total, earmarked_count


def compose_dashboard_kpis(
    *,
    scope: BuildingSiloScope,
    currency: str,
    year: int,
    month: int,
    all_bills: list[ExpenseBillRecord],
    stmt_by_id: dict[int, CommonChargeStatementRecord],
    rent_kpis: tuple[DashboardKpiCard, ...],
    base_rent_due: Decimal,
    unpaid_cc_total: Decimal,
    unpaid_cc_count: int,
    unpaid_spec_total: Decimal,
    unpaid_spec_count: int,
    pending_pmt_total: Decimal,
    pending_pmt_count: int,
    unpaid_provider_total: Decimal = _ZERO,
    unpaid_provider_count: int = 0,
    free_credit_total: Decimal | None = None,
    earmarked_advance_total: Decimal | None = None,
    earmarked_advance_count: int = 0,
) -> tuple[DashboardKpiCard, ...]:
    """Assemble Bento KPI cards scoped strictly to the actor's allowed Silos."""
    if scope.effective_role == "tenant":
        return _compose_tenant_kpis(
            scope=scope,
            currency=currency,
            rent_kpis=rent_kpis,
            base_rent_due=base_rent_due,
            unpaid_cc_total=unpaid_cc_total,
            unpaid_cc_count=unpaid_cc_count,
            unpaid_spec_total=unpaid_spec_total,
            unpaid_spec_count=unpaid_spec_count,
            free_credit_total=free_credit_total,
            earmarked_advance_total=earmarked_advance_total,
            earmarked_advance_count=earmarked_advance_count,
        )

    cards = list(rent_kpis)

    if "OWNERSHIP_SILO" not in scope.allowed_silos and "BUILDING_SILO" in scope.allowed_silos:
        monthly_bills = [
            b
            for b in all_bills
            if b.billing_year == year
            and b.billing_month == month
            and b.collection_mode == "common_charges"
            and b.status != "void"
            and b.silo == "building"
        ]
        monthly_total = quantize_money(sum((b.amount_base for b in monthly_bills), _ZERO), currency=currency)
        if monthly_total == _ZERO:
            cur_stmt = next((s for s in stmt_by_id.values() if s.year == year and s.month == month), None)
            if cur_stmt is not None and cur_stmt.total_amount > _ZERO:
                monthly_total = quantize_money(cur_stmt.total_amount, currency=currency)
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

    cards.append(
        DashboardKpiCard(
            id="unpaid_provider_bills", label_key="expenses.filter_unpaid_provider",
            silo=spec_silo, value=unpaid_provider_total, currency=currency, count=unpaid_provider_count,
            tone="warning" if unpaid_provider_total > _ZERO else "success",
            is_read_only=scope.is_read_only if spec_silo == "OWNERSHIP_SILO" else not scope.building_silo_write,
            route="#expenses", guide_id="kpi-unpaid-provider-bills",
        )
    )

    if free_credit_total is not None:
        cards.append(
            DashboardKpiCard(
                id="free_credit_available", label_key="tenant_portal.free_credit_label",
                silo=spec_silo, value=free_credit_total, currency=currency,
                tone="success" if free_credit_total > _ZERO else "neutral",
                is_read_only=True, route="#payments", guide_id="kpi-free-credit-available",
            )
        )
    if earmarked_advance_total is not None:
        cards.append(
            DashboardKpiCard(
                id="earmarked_advances", label_key="tenant_portal.earmarked_advances_title",
                silo="BUILDING_SILO", value=earmarked_advance_total, currency=currency, count=earmarked_advance_count,
                tone="neutral",
                is_read_only=True, route="#expenses", guide_id="kpi-earmarked-advances",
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


def build_rent_kpis(
    *,
    scope: BuildingSiloScope,
    currency: str,
    charges: tuple[RentChargeOut, ...],
    totals: tuple[RentCurrencyTotalsOut, ...],
    cash: dict[str, Decimal],
) -> tuple[tuple[DashboardKpiCard, ...], Decimal]:
    """Render the common rent projection by currency, with separate cash receipts."""
    is_tenant = scope.effective_role == "tenant"
    silo: SiloName = "TENANCY_SILO" if is_tenant else "OWNERSHIP_SILO"
    route = "/portal/tenant" if is_tenant else "#leases"
    unpaid_id = "my_rent_due" if is_tenant else "rent_unpaid"
    historical: dict[str, Decimal] = defaultdict(Decimal)
    for charge in charges:
        for payer in charge.payers:
            historical[charge.currency] += sum(
                (entry.amount for entry in payer.settlements if entry.settlement_type == "historical"), _ZERO,
            )

    by_currency = {total.currency: total for total in totals}
    base_total = by_currency.get(currency)
    cards = []
    for code in sorted((by_currency.keys() | cash.keys()) or {currency}):
        total = by_currency.get(code) or RentCurrencyTotalsOut(
            currency=code, amount_due=_ZERO, verified_paid=_ZERO, pending_payment=_ZERO, settled=_ZERO,
            outstanding=_ZERO, credit=_ZERO, overdue=_ZERO, earlier_outstanding=_ZERO, earlier_overdue=_ZERO,
        )
        suffix = "" if code == currency else f":{code}"
        metrics = (
            ("rent_expected", total.amount_due, "neutral", total.verified_paid, "rent_ledger.verified_paid"),
            (unpaid_id, total.outstanding, "danger" if total.outstanding else "success",
             total.overdue, "dashboard.kpi.rent_overdue"),
            ("rent_earlier_outstanding", total.earlier_outstanding, "neutral",
             total.earlier_overdue, "rent_ledger.earlier_overdue"),
            ("rent_settled", total.settled, "neutral", historical[code], "dashboard.kpi.rent_historical"),
            ("rent_pending", total.pending_payment, "warning" if total.pending_payment else "neutral", None, None),
            ("rent_cash_received", cash.get(code, _ZERO), "neutral", None, None),
        )
        cards.extend(
            DashboardKpiCard(
                id=f"{key}{suffix}", label_key=f"dashboard.kpi.{key}", silo=silo,
                value=value, currency=code, tone=tone, secondary_value=secondary,
                secondary_label_key=secondary_label, is_read_only=scope.is_read_only,
                route=route, guide_id=f"kpi-{key.replace('_', '-')}",
            )
            for key, value, tone, secondary, secondary_label in metrics
        )
    base_due = base_total.outstanding + base_total.earlier_outstanding if base_total else _ZERO
    return tuple(cards), base_due


def _compose_tenant_kpis(
    *,
    scope: BuildingSiloScope,
    currency: str,
    rent_kpis: tuple[DashboardKpiCard, ...],
    base_rent_due: Decimal,
    unpaid_cc_total: Decimal,
    unpaid_cc_count: int,
    unpaid_spec_total: Decimal,
    unpaid_spec_count: int,
    free_credit_total: Decimal | None = None,
    earmarked_advance_total: Decimal | None = None,
    earmarked_advance_count: int = 0,
) -> tuple[DashboardKpiCard, ...]:
    total_balance = quantize_money(unpaid_cc_total + base_rent_due + unpaid_spec_total, currency=currency)
    cards = [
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
        *rent_kpis,
        DashboardKpiCard(
            id="my_specific_bills_due", label_key="dashboard.kpi.my_specific_bills_due",
            silo="TENANCY_SILO", value=unpaid_spec_total, currency=currency, count=unpaid_spec_count,
            tone="warning" if unpaid_spec_total > _ZERO else "success", is_read_only=scope.is_read_only,
            route="/portal/tenant", guide_id="kpi-my-specific-bills",
        ),
    ]
    if free_credit_total is not None and free_credit_total > _ZERO:
        cards.append(
            DashboardKpiCard(
                id="my_free_credit_available", label_key="tenant_portal.free_credit_label",
                silo="TENANCY_SILO", value=free_credit_total, currency=currency,
                tone="success", is_read_only=True, route="/portal/tenant",
                guide_id="kpi-my-free-credit",
            )
        )
    if earmarked_advance_total is not None and earmarked_advance_total > _ZERO:
        cards.append(
            DashboardKpiCard(
                id="my_earmarked_advances", label_key="tenant_portal.earmarked_advances_title",
                silo="TENANCY_SILO", value=earmarked_advance_total, currency=currency,
                count=earmarked_advance_count, tone="neutral", is_read_only=True,
                route="/portal/tenant", guide_id="kpi-my-earmarked-advances",
            )
        )
    return tuple(cards)
