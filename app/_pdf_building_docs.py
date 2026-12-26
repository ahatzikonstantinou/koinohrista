"""Building-wide v2 PDF data builders (utilities summary table & doorbell nameplates).

Zero SQLAlchemy, FastAPI, or v1 dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from app._pdf_i18n import format_decimal, format_money
from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import CommonChargeAssessmentRecord
from app.engines._common import quantize_money
from app.engines.allocation_engine import resolve_apartment_occupancy
from app.engines.billing_cycle_engine import MonthlyActualStatementResult
from app.engines.split_ledger_engine import (
    AssessmentReconciliationResult,
    PeriodAssessmentsResult,
    PeriodBalanceResult,
    ReconciledAssessmentLine,
    calculate_period_balance,
)

_ZERO = Decimal("0.00")


def _index_active_owners(
    unit_owners: Sequence[UnitOwnerRecord],
    ref_date: date,
) -> dict[int, list[str]]:
    by_apt: dict[int, list[str]] = {}
    for owner in unit_owners:
        if not owner.is_active or owner.ownership_type == "bare_ownership":
            continue
        if owner.valid_from is not None and owner.valid_from > ref_date:
            continue
        if owner.valid_to is not None and owner.valid_to < ref_date:
            continue
        names = by_apt.setdefault(owner.apartment_id, [])
        if owner.owner_name and owner.owner_name not in names:
            names.append(owner.owner_name)
    return by_apt


def build_utilities_table_data(
    *,
    building: BuildingRecord,
    statement: MonthlyActualStatementResult,
    assessments: Sequence[CommonChargeAssessmentRecord] | PeriodAssessmentsResult,
    reconciliation: AssessmentReconciliationResult | None,
    period_balances: Mapping[int, PeriodBalanceResult] | None,
    oil_purchase_balances: Mapping[int, Decimal] | None,
    unit_owners: Sequence[UnitOwnerRecord],
    currency: str,
    lang: str,
    labels: Mapping[str, str],
    credit_applied_by_apt: Mapping[int, Decimal] | None = None,
) -> dict[str, Any]:
    """Build formatted rows, totals, and §2.3.3 ordered bill lines for the building table."""
    year = statement.statement.year
    month = statement.statement.month
    owners_by_apt = _index_active_owners(unit_owners, date(year, month, 1))

    raw_assessments: Sequence[CommonChargeAssessmentRecord] = (
        assessments.assessments if isinstance(assessments, PeriodAssessmentsResult) else assessments
    )
    assessments_by_apt: dict[int, list[CommonChargeAssessmentRecord]] = {}
    for item in raw_assessments:
        assessments_by_apt.setdefault(item.apartment_id, []).append(item)

    reconciled_by_apt: dict[int, list[ReconciledAssessmentLine]] = {}
    if reconciliation is not None:
        for line in reconciliation.lines:
            reconciled_by_apt.setdefault(line.assessment.apartment_id, []).append(line)

    oil_map = {
        apt_id: quantize_money(val, decimals=2)
        for apt_id, val in (oil_purchase_balances or {}).items()
    }
    credit_map = {
        apt_id: quantize_money(val, decimals=2)
        for apt_id, val in (credit_applied_by_apt or {}).items()
    }
    show_oil_purchase = building.has_oil_tank or any(val != _ZERO for val in oil_map.values())

    rows: list[dict[str, Any]] = []
    sums = {
        "general": _ZERO,
        "heating": _ZERO,
        "oil_purchase": _ZERO,
        "previous_balance": _ZERO,
        "credit_applied": _ZERO,
        "monthly_charge": _ZERO,
        "paid_amount": _ZERO,
        "next_month_balance": _ZERO,
    }

    for apt_stmt in statement.apartment_statements:
        is_closed = apt_stmt.occupancy.is_closed
        apt_display = (
            f"{apt_stmt.apartment_name} ({labels['closed_suffix']})"
            if is_closed
            else apt_stmt.apartment_name
        )
        status_display = labels["status_closed_short"] if is_closed else labels["status_open_short"]
        if not is_closed and apt_stmt.occupancy.tenant_name:
            payer_display = apt_stmt.occupancy.tenant_name
        else:
            owner_names = owners_by_apt.get(apt_stmt.apartment_id, [])
            payer_display = (
                ", ".join(owner_names)
                if owner_names
                else (building.beneficiary_name or labels["role_owner"])
            )

        if is_closed:
            gen_val = quantize_money(apt_stmt.general_owner_charge, decimals=2)
            heat_val = quantize_money(apt_stmt.heating_owner_charge, decimals=2)
        else:
            gen_val = quantize_money(apt_stmt.general_tenant_charge, decimals=2)
            heat_val = quantize_money(apt_stmt.heating_tenant_charge, decimals=2)

        oil_val = oil_map.get(apt_stmt.apartment_id, _ZERO)
        credit_val = credit_map.get(apt_stmt.apartment_id, _ZERO)
        pb = period_balances.get(apt_stmt.apartment_id) if period_balances is not None else None
        rec_lines = reconciled_by_apt.get(apt_stmt.apartment_id, [])
        apt_assessments = assessments_by_apt.get(apt_stmt.apartment_id, [])

        if pb is not None:
            prev_val = quantize_money(pb.previous_carryover, decimals=2)
            due_val = quantize_money(pb.total_due, decimals=2)
            paid_val = quantize_money(pb.verified_paid, decimals=2)
            next_val = quantize_money(pb.next_carryover, decimals=2)
        else:
            if rec_lines:
                assessed_current = quantize_money(
                    sum((r.assessment.amount_due for r in rec_lines), _ZERO), decimals=2
                )
                paid_val = quantize_money(
                    sum((r.verified_paid for r in rec_lines), _ZERO), decimals=2
                )
            elif apt_assessments:
                assessed_current = quantize_money(
                    sum((a.amount_due for a in apt_assessments), _ZERO), decimals=2
                )
                paid_val = quantize_money(
                    sum((a.amount_paid for a in apt_assessments), _ZERO), decimals=2
                )
            else:
                assessed_current = quantize_money(gen_val + heat_val, decimals=2)
                paid_val = _ZERO

            bal = calculate_period_balance(
                previous_carryover=_ZERO,
                current_period_charges=quantize_money(assessed_current + oil_val, decimals=2),
                verified_payments=paid_val,
            )
            prev_val = bal.previous_carryover
            due_val = bal.total_due
            next_val = bal.next_carryover

        sums["general"] += gen_val
        sums["heating"] += heat_val
        sums["oil_purchase"] += oil_val
        sums["previous_balance"] += prev_val
        sums["credit_applied"] += credit_val
        sums["monthly_charge"] += due_val
        sums["paid_amount"] += paid_val
        sums["next_month_balance"] += next_val

        rows.append(
            {
                "apartment_id": apt_stmt.apartment_id,
                "apartment_name": apt_display,
                "tenant_name": payer_display,
                "status": status_display,
                "is_closed": is_closed,
                "general_charge": format_decimal(gen_val, lang, 2),
                "heating_charge": format_decimal(heat_val, lang, 2),
                "oil_purchase_balance": format_decimal(oil_val, lang, 2),
                "previous_balance": format_decimal(prev_val, lang, 2),
                "credit_applied": format_decimal(credit_val, lang, 2),
                "monthly_charge": format_decimal(due_val, lang, 2),
                "paid_amount": format_decimal(paid_val, lang, 2),
                "next_month_balance": format_decimal(next_val, lang, 2),
            }
        )

    utility_bills: list[dict[str, str]] = []
    for bill_line in statement.bill_lines:
        has_nonzero_share = any(
            line.effective_share_pct > Decimal("0") for line in bill_line.allocation.lines
        )
        if bill_line.allocation.total_allocated <= _ZERO or not has_nonzero_share:
            continue
        cat_label = (
            labels["category_heating"]
            if bill_line.display_group == "heating"
            else labels["category_general"]
        )
        utility_bills.append(
            {
                "description": bill_line.bill.title,
                "category": cat_label,
                "amount": format_money(bill_line.allocation.total_allocated, currency, lang),
            }
        )

    totals = {
        "general_charge": format_decimal(sums["general"], lang, 2),
        "heating_charge": format_decimal(sums["heating"], lang, 2),
        "oil_purchase_balance": format_decimal(sums["oil_purchase"], lang, 2),
        "previous_balance": format_decimal(sums["previous_balance"], lang, 2),
        "credit_applied": format_decimal(sums["credit_applied"], lang, 2),
        "monthly_charge": format_decimal(sums["monthly_charge"], lang, 2),
        "paid_amount": format_decimal(sums["paid_amount"], lang, 2),
        "next_month_balance": format_decimal(sums["next_month_balance"], lang, 2),
    }

    return {
        "rows": rows,
        "totals": totals,
        "utility_bills": utility_bills,
        "show_oil_purchase": show_oil_purchase,
    }


def build_doorbell_labels(
    *,
    apartments: Sequence[ApartmentRecord],
    leases: Sequence[LeaseRecord],
    year: int,
    month: int,
    include_inactive_apartments: bool = False,
) -> list[dict[str, Any]]:
    """Build doorbell nameplate text entries per §2.6 for all apartments in a period."""
    target_apts = [apt for apt in apartments if include_inactive_apartments or apt.is_active]
    occupancy_map = resolve_apartment_occupancy(target_apts, leases, year, month)

    entries: list[dict[str, Any]] = []
    for apt in target_apts:
        assert apt.id is not None
        occ = occupancy_map[apt.id]
        lease = occ.active_lease
        if occ.is_closed or lease is None or not lease.tenant_name.strip():
            entries.append(
                {
                    "apartment_id": apt.id,
                    "apartment_name": apt.name,
                    "tenant_name": "",
                    "extra_doorbell_name": "",
                    "floor_label": "",
                    "text": "",
                    "closed": True,
                }
            )
            continue

        tenant = lease.tenant_name.strip()
        extra = (lease.extra_doorbell_name or "").strip()
        full_name = f"{tenant}\n{extra}" if extra else tenant
        floor_label = apt.name[:6] if len(apt.name) > 12 else apt.name
        separator = " " if len(full_name) > 15 else "\n"
        entries.append(
            {
                "apartment_id": apt.id,
                "apartment_name": apt.name,
                "tenant_name": tenant,
                "extra_doorbell_name": extra,
                "floor_label": floor_label,
                "text": f"{full_name}{separator}{floor_label}",
                "closed": False,
            }
        )
    return entries
