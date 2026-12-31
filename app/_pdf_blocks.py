"""HTML section/table block builders for v2 PDF receipts and notices.

Zero SQLAlchemy, FastAPI, or v1 dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from markupsafe import Markup, escape

from app import greek_utils, i18n_loader
from app._pdf_i18n import (
    EN_MONTHS,
    format_amount_words,
    format_date,
    format_decimal,
    format_money,
    format_period_text,
)
from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import CommonChargeAssessmentRecord
from app.engines._common import quantize_money
from app.engines._split_ledger_payers import PayerLiabilityShare
from app.engines.billing_cycle_engine import ApartmentMonthlyBreakdown
from app.engines.split_ledger_engine import (
    PeriodBalanceResult,
    RentInstallmentResult,
    calculate_period_balance,
    resolve_rent_installment_label,
)

_ZERO = Decimal("0.00")
_HUNDRED = Decimal("100.00")


@dataclass(frozen=True, slots=True)
class RentReceiptAllocation:
    """Issued charge and verified cash snapshot for one payer allocation."""

    period_start: date
    period_end: date
    contractual_rent: Decimal
    amount_due: Decimal
    previous_paid: Decimal
    current_payment: Decimal
    currency: str
    payer_share_uuid: str

    def period_text(self, lang: str) -> str:
        last_day = self.period_end - timedelta(days=1)
        if self.period_start.day == self.period_end.day == 1 and (
            self.period_start.year, self.period_start.month
        ) == (last_day.year, last_day.month):
            return format_period_text(self.period_start.year, self.period_start.month, "calendar_month", lang)
        return f"{format_date(self.period_start, lang)} – {format_date(last_day, lang)}"

    def installment(self, lang: str) -> RentInstallmentResult:
        return resolve_rent_installment_label(
            self.amount_due, self.previous_paid, self.current_payment, lang=lang, currency=self.currency,
        )


def build_rent_allocation_table(
    rows: Sequence[tuple[RentReceiptAllocation, RentInstallmentResult]],
    labels: Mapping[str, str],
    lang: str,
) -> Markup:
    headers = ("period", "monthly_rent", "rent_amount_due", "previous_rent_paid",
               "current_rent_paid", "remaining_rent", "rent_installment_label")
    parts = [
        f'<div class="block"><h3>{escape(labels["rent_breakdown"])}</h3>',
        '<table class="utilities rent-allocations"><thead><tr>',
        *(f'<th scope="col">{escape(labels[key])}</th>' for key in headers),
        "</tr></thead><tbody>",
    ]
    for allocation, installment in rows:
        amounts = (
            allocation.contractual_rent, installment.monthly_rent, installment.previous_verified_paid,
            installment.current_payment, installment.remaining_balance,
        )
        parts.append(f'<tr><th scope="row">{escape(allocation.period_text(lang))}</th>')
        parts.extend(
            f'<td class="numeric">{escape(format_money(amount, allocation.currency, lang))}</td>'
            for amount in amounts
        )
        parts.append(f'<td>{escape(installment.label)}</td></tr>')
    parts.append("</tbody></table></div>")
    return Markup("".join(parts))


def summarize_rent_allocations(
    rows: Sequence[tuple[RentReceiptAllocation, RentInstallmentResult]],
) -> RentInstallmentResult:
    """Summarize cash and count each issued payer obligation once."""
    by_share: dict[str, list[RentInstallmentResult]] = {}
    for allocation, installment in rows:
        by_share.setdefault(allocation.payer_share_uuid, []).append(installment)

    amount_due = previous_paid = current_payment = remaining = _ZERO
    for installments in by_share.values():
        due = installments[0].monthly_rent
        previous = min(item.previous_verified_paid for item in installments)
        paid = sum(item.current_payment for item in installments)
        amount_due += due
        previous_paid += previous
        current_payment += paid
        remaining += max(due - previous - paid, _ZERO)

    first = rows[0][1]
    return RentInstallmentResult(
        code=first.code,
        label=first.label if len(rows) == 1 else "",
        monthly_rent=amount_due,
        previous_verified_paid=previous_paid,
        current_payment=current_payment,
        remaining_balance=remaining,
        is_fully_settled=remaining == _ZERO,
    )


@dataclass(frozen=True, slots=True)
class OilSettlementItem:
    """Single heating-oil purchase settlement row for receipts/notices."""

    description: str
    charge_amount: Decimal
    paid_amount: Decimal = _ZERO
    balance_amount: Decimal = _ZERO
    purchase_date: date | None = None


@dataclass(frozen=True, slots=True)
class PaymentTargetItem:
    """Actual receivable target covered by a verified payment receipt."""

    target_type: str
    description: str
    applied_amount: Decimal
    period_text: str = ""
    amount_due: Decimal | None = None
    currency: str | None = None


@dataclass(frozen=True, slots=True)
class OilTankChargeItem:
    """Move-in oil tank valuation participation row for receipts/notices."""

    measurement_date: date
    level_cm: Decimal | None
    liters: Decimal
    unit_price: Decimal
    share_pct: Decimal
    charge_amount: Decimal
    reference_label: str | None = None
    settlement_type: str = "move_in"
    gross_amount: Decimal | None = None
    offset_amount: Decimal = _ZERO
    paid_amount: Decimal = _ZERO
    balance_amount: Decimal | None = None
    payment_status: str | None = None
    layers: tuple["OilTankChargeLayer", ...] = ()


@dataclass(frozen=True, slots=True)
class OilTankChargeLayer:
    """Immutable printable snapshot of one N -> N-1 valuation layer."""

    label: str
    measurement_date: date | None
    liters: Decimal
    unit_price: Decimal
    share_pct: Decimal
    amount: Decimal


def build_html_blocks(
    *,
    labels: Mapping[str, str],
    lang: str,
    currency: str,
    recipient: Mapping[str, Any],
    apartment_breakdown: ApartmentMonthlyBreakdown | None,
    hide_utilities: bool,
    balance: PeriodBalanceResult,
    rent_installment: RentInstallmentResult | None,
    oil_settlements: Sequence[OilSettlementItem],
    oil_tank_charge: OilTankChargeItem | None,
    owner_name: str,
    credit_applied_amount: Decimal = _ZERO,
    surplus_credit_amount: Decimal = _ZERO,
    payment_targets: Sequence[PaymentTargetItem] = (),
) -> dict[str, Any]:
    """Render conditional HTML table/signature blocks as safe ``Markup`` fragments."""
    responsibility = recipient["responsibility"]
    share_pct: Decimal = recipient["share_pct"]

    payer_share_block = Markup("")
    if share_pct < _HUNDRED or recipient["role_code"] in {"co_tenant", "third_party_subsidy", "usufruct"}:
        payer_share_block = Markup(
            f'<div class="payer-share-note"><strong>{escape(labels["payer_share"])}:</strong> '
            f'{escape(recipient["recipient_name"])} ({escape(recipient["role_label"])} — '
            f'{escape(format_decimal(share_pct, lang, 2))}%)</div>'
        )

    utilities_rows: list[dict[str, str]] = []
    if not hide_utilities and apartment_breakdown is not None:
        for item in apartment_breakdown.visible_lines:
            raw_charge = item.owner_charge if responsibility == "owner" else item.tenant_charge
            effective_charge = (
                quantize_money(raw_charge * share_pct / _HUNDRED, decimals=2)
                if share_pct < _HUNDRED
                else quantize_money(raw_charge, decimals=2)
            )
            if effective_charge == _ZERO and item.effective_share_pct <= Decimal("0"):
                continue
            cat_label = labels["category_heating"] if item.display_group == "heating" else labels["category_general"]
            utilities_rows.append(
                {
                    "description": item.bill.title,
                    "category": cat_label,
                    "share_pct": f"{format_decimal(item.effective_share_pct, lang, 2)}%",
                    "amount": format_money(effective_charge, currency, lang),
                }
            )

    utilities_summary_rows: list[tuple[str, str]] = []
    if not hide_utilities and (
        utilities_rows or balance.current_period_charges > _ZERO or balance.previous_carryover != _ZERO
    ):
        utilities_summary_rows = [
            (labels["previous_carryover"], format_money(balance.previous_carryover, currency, lang)),
            (labels["current_charges"], format_money(balance.current_period_charges, currency, lang)),
            (labels["period_total"], format_money(balance.total_due, currency, lang)),
            (labels["verified_paid"], format_money(balance.verified_paid, currency, lang)),
        ]
        if balance.pending_review_amount > _ZERO:
            utilities_summary_rows.append(
                (labels["pending_review"], format_money(balance.pending_review_amount, currency, lang))
            )
        if credit_applied_amount > _ZERO:
            utilities_summary_rows.append(
                (labels["credit_applied"], format_money(credit_applied_amount, currency, lang))
            )
        utilities_summary_rows.append(
            (labels["next_carryover"], format_money(balance.next_carryover, currency, lang))
        )

    utilities_table_html = Markup("")
    if utilities_rows or utilities_summary_rows:
        parts = [f'<div class="block"><h3>{escape(labels["utilities_breakdown"])}</h3>']
        if utilities_rows:
            parts.append(
                f'<table class="utilities"><thead><tr>'
                f'<th>{escape(labels["description"])}</th><th>{escape(labels["category"])}</th>'
                f'<th class="numeric">{escape(labels["share_pct"])}</th>'
                f'<th class="numeric">{escape(labels["amount"])}</th></tr></thead><tbody>'
            )
            for row in utilities_rows:
                parts.append(
                    f"<tr><td>{escape(row['description'])}</td><td>{escape(row['category'])}</td>"
                    f'<td class="numeric">{escape(row["share_pct"])}</td>'
                    f'<td class="numeric payable">{escape(row["amount"])}</td></tr>'
                )
            parts.append("</tbody></table>")
        if utilities_summary_rows:
            parts.append('<table class="summary-grid"><tbody>')
            for lbl, val in utilities_summary_rows:
                parts.append(f'<tr><td class="label">{escape(lbl)}</td><td class="numeric payable">{escape(val)}</td></tr>')
            parts.append("</tbody></table>")
        parts.append("</div>")
        utilities_table_html = Markup("".join(parts))

    rent_table_html = Markup("")
    if rent_installment is not None:
        rent_rows = [
            (labels["monthly_rent"], format_money(rent_installment.monthly_rent, currency, lang)),
            (labels["previous_rent_paid"], format_money(rent_installment.previous_verified_paid, currency, lang)),
            (labels["current_rent_paid"], format_money(rent_installment.current_payment, currency, lang)),
            (labels["remaining_rent"], format_money(rent_installment.remaining_balance, currency, lang)),
        ]
        r_parts = [f'<div class="block"><h3>{escape(labels["rent_breakdown"])}</h3><table class="summary-grid"><tbody>']
        for lbl, val in rent_rows:
            r_parts.append(f'<tr><td class="label">{escape(lbl)}</td><td class="numeric payable">{escape(val)}</td></tr>')
        r_parts.append("</tbody></table></div>")
        rent_table_html = Markup("".join(r_parts))

    oil_table_html = Markup("")
    if not hide_utilities and oil_settlements:
        o_parts = [
            f'<div class="block"><h3>{escape(labels["oil_settlement"])}</h3>'
            f'<table class="utilities"><thead><tr><th>{escape(labels["description"])}</th>'
            f'<th class="numeric">{escape(labels["amount"])}</th>'
            f'<th class="numeric">{escape(labels["paid"])}</th>'
            f'<th class="numeric">{escape(labels["balance"])}</th></tr></thead><tbody>'
        ]
        for row in oil_settlements:
            o_parts.append(
                f"<tr><td>{escape(row.description)}</td>"
                f'<td class="numeric">{escape(format_money(row.charge_amount, currency, lang))}</td>'
                f'<td class="numeric">{escape(format_money(row.paid_amount, currency, lang))}</td>'
                f'<td class="numeric payable">{escape(format_money(row.balance_amount, currency, lang))}</td></tr>'
            )
        o_parts.append("</tbody></table></div>")
        oil_table_html = Markup("".join(o_parts))

    tank_table_html = Markup("")
    if not hide_utilities and oil_tank_charge is not None:
        layer_rows = oil_tank_charge.layers or (
            OilTankChargeLayer(
                label=oil_tank_charge.reference_label or "N",
                measurement_date=oil_tank_charge.measurement_date,
                liters=oil_tank_charge.liters,
                unit_price=oil_tank_charge.unit_price,
                share_pct=oil_tank_charge.share_pct,
                amount=oil_tank_charge.charge_amount,
            ),
        )
        layer_parts = [
            f'<div class="block"><h3>{escape(labels["oil_tank_balance"])}</h3>',
            '<table class="utilities oil-tank-layers"><thead><tr>',
            f'<th>{escape(labels["description"])}</th>',
            f'<th>{escape(labels["measurement_date"])}</th>',
            f'<th class="numeric">{escape(labels["liters"])}</th>',
            f'<th class="numeric">{escape(labels["unit_price"])}</th>',
            f'<th class="numeric">{escape(labels["share_pct"])}</th>',
            f'<th class="numeric">{escape(labels["amount"])}</th></tr></thead><tbody>',
        ]
        for layer in layer_rows:
            layer_parts.append(
                f'<tr><th scope="row">{escape(layer.label)}</th>'
                f'<td>{escape(format_date(layer.measurement_date, lang))}</td>'
                f'<td class="numeric">{escape(format_decimal(layer.liters, lang, 2))}</td>'
                f'<td class="numeric">{escape(format_money(layer.unit_price, currency, lang))}</td>'
                f'<td class="numeric">{escape(format_decimal(layer.share_pct, lang, 2))}%</td>'
                f'<td class="numeric payable">{escape(format_money(layer.amount, currency, lang))}</td></tr>'
            )
        layer_parts.append("</tbody></table>")
        if oil_tank_charge.settlement_type == "move_out":
            layer_parts.append(
                '<table class="summary-grid"><tbody>'
                f'<tr><td class="label">{escape(labels["amount"])}</td>'
                f'<td class="numeric payable">{escape(format_money(oil_tank_charge.gross_amount or oil_tank_charge.charge_amount, currency, lang))}</td></tr>'
                f'<tr><td class="label">{escape(labels["balance"])}</td>'
                f'<td class="numeric payable">{escape(format_money(oil_tank_charge.offset_amount, currency, lang))}</td></tr>'
                f'<tr><td class="label">{escape(labels["paid"])}</td>'
                f'<td class="numeric payable">{escape(format_money(oil_tank_charge.charge_amount, currency, lang))}</td></tr>'
                "</tbody></table>"
            )
        if oil_tank_charge.payment_status:
            layer_parts.append(
                f'<p class="payment-status"><strong>{escape(labels["balance"])}:</strong> '
                f'{escape(oil_tank_charge.payment_status)}</p>'
            )
        layer_parts.append("</div>")
        tank_table_html = Markup(
            "".join(layer_parts)
        )

    credit_applied_block = Markup("")
    if credit_applied_amount > _ZERO:
        credit_applied_block = Markup(
            f'<div class="summary-note"><strong>{escape(labels["credit_applied"])}:</strong> '
            f'{escape(format_money(credit_applied_amount, currency, lang))}</div>'
        )

    surplus_credit_block = Markup("")
    if surplus_credit_amount > _ZERO:
        surplus_credit_block = Markup(
            f'<div class="summary-note"><strong>{escape(labels["surplus_credit"])}:</strong> '
            f'{escape(format_money(surplus_credit_amount, currency, lang))} — '
            f'{escape(labels["surplus_credit_note"])}</div>'
        )

    payment_targets_html = Markup("")
    if payment_targets:
        t_parts = [
            f'<div class="block"><h3>{escape(labels["payment_targets_heading"])}</h3>'
            f'<table class="utilities payment-targets"><thead><tr>'
            f'<th>{escape(labels["target_type"])}</th>'
            f'<th>{escape(labels["target_description"])}</th>'
            f'<th>{escape(labels["period"])}</th>'
            f'<th class="numeric">{escape(labels["amount"])}</th></tr></thead><tbody>'
        ]
        for target in payment_targets:
            t_cur = (target.currency or currency).upper()
            type_label = labels.get(f"target_{target.target_type}", target.target_type)
            t_parts.append(
                f"<tr><td>{escape(type_label)}</td>"
                f"<td>{escape(target.description)}</td>"
                f"<td>{escape(target.period_text)}</td>"
                f'<td class="numeric payable">{escape(format_money(target.applied_amount, t_cur, lang))}</td></tr>'
            )
        t_parts.append("</tbody></table></div>")
        payment_targets_html = Markup("".join(t_parts))

    signatures_html = Markup(
        '<div class="signatures">'
        f'<div class="sig-box"><div class="sig-title">{escape(labels["signature_received"])}</div>'
        f'<div class="sig-name">{escape(owner_name)}</div></div>'
        f'<div class="sig-box"><div class="sig-title">{escape(labels["signature_paid"])}</div>'
        f'<div class="sig-name">{escape(recipient["recipient_name"])}</div></div>'
        "</div>"
    )

    return {
        "payer_share_block": payer_share_block,
        "utilities_bills_table": utilities_table_html,
        "rent_breakdown_table": rent_table_html,
        "oil_settlement_table": oil_table_html,
        "oil_tank_balance_table": tank_table_html,
        "credit_applied_block": credit_applied_block,
        "surplus_credit_block": surplus_credit_block,
        "payment_targets_table": payment_targets_html,
        "signatures_block": signatures_html,
    }


def resolve_recipient(
    building: BuildingRecord,
    apartment: ApartmentRecord,
    lease: LeaseRecord | None,
    lease_payer: LeasePayerRecord | None,
    unit_owner: UnitOwnerRecord | None,
    payer_share: PayerLiabilityShare | None,
    assessment: CommonChargeAssessmentRecord | None,
    lang: str,
    labels: Mapping[str, str],
    *,
    occupant_name: str | None = None,
    is_closed: bool | None = None,
) -> dict[str, Any]:
    """Resolve recipient name, role, salutation, and share percentage for receipts/notices."""
    resp = (
        payer_share.payer_responsibility
        if payer_share is not None
        else (assessment.payer_responsibility if assessment is not None else None)
    )
    is_owner_ctx = resp == "owner" or (lease is None and unit_owner is not None)

    if not is_owner_ctx and lease_payer is not None:
        raw_name = lease_payer.payer_name
        role_code = lease_payer.payer_role
        gender = lease.salutation_gender if lease and lease_payer.payer_name == lease.tenant_name else None
        effective_resp = "tenant"
    elif is_owner_ctx and unit_owner is not None:
        raw_name = unit_owner.owner_name
        role_code = unit_owner.ownership_type
        gender = None
        effective_resp = "owner"
    elif is_closed is not None:
        raw_name = (occupant_name if resp == "tenant" else None) or apartment.name
        role_code = "primary_tenant" if resp == "tenant" else "owner"
        gender = None
        effective_resp = "tenant" if resp == "tenant" else "owner"
    elif lease is not None:
        raw_name = lease.tenant_name
        role_code = "owner_occupied" if lease.is_owner_occupied else "primary_tenant"
        gender = lease.salutation_gender if not lease.is_owner_occupied else None
        effective_resp = "owner" if lease.is_owner_occupied else "tenant"
    else:
        raw_name = building.beneficiary_name or ""
        role_code = "owner"
        gender = None
        effective_resp = "owner"

    if payer_share is not None:
        share_pct = quantize_money(payer_share.share_pct, decimals=2)
    elif not is_owner_ctx and lease_payer is not None and lease_payer.split_type == "percentage":
        share_pct = quantize_money(lease_payer.split_value, decimals=2)
    elif is_owner_ctx and unit_owner is not None:
        share_pct = quantize_money(unit_owner.ownership_share_pct, decimals=2)
    else:
        share_pct = _HUNDRED

    is_closed = lease is None if is_closed is None else is_closed
    apt_display = f"{apartment.name} ({labels['closed_suffix']})" if is_closed else apartment.name
    salutation = i18n_loader.format_salutation(raw_name, gender, lang=lang)
    return {
        "recipient_name": raw_name,
        "salutation": salutation or raw_name,
        "role_code": role_code,
        "role_label": labels.get(f"role_{role_code}", role_code),
        "responsibility": effective_resp,
        "share_pct": share_pct,
        "apartment_display": apt_display,
        "is_closed": is_closed,
    }


def resolve_period_balance(
    *,
    responsibility: str,
    apartment_breakdown: ApartmentMonthlyBreakdown | None,
    assessment: CommonChargeAssessmentRecord | None,
    period_balance: PeriodBalanceResult | None,
) -> PeriodBalanceResult:
    """Resolve period balance from explicit engine output, assessment, or breakdown."""
    if period_balance is not None:
        return period_balance
    if assessment is not None:
        current = quantize_money(assessment.amount_due, decimals=2)
        paid = quantize_money(assessment.amount_paid, decimals=2)
    elif apartment_breakdown is not None:
        current = (
            apartment_breakdown.total_owner_charge
            if responsibility == "owner"
            else apartment_breakdown.total_tenant_charge
        )
        paid = _ZERO
    else:
        current = _ZERO
        paid = _ZERO
    return calculate_period_balance(
        previous_carryover=_ZERO,
        current_period_charges=current,
        verified_payments=paid,
    )


def build_common_context(
    *,
    building: BuildingRecord,
    apartment: ApartmentRecord,
    year: int,
    month: int,
    lease: LeaseRecord | None,
    lease_payer: LeasePayerRecord | None,
    unit_owner: UnitOwnerRecord | None,
    payer_share: PayerLiabilityShare | None,
    apartment_breakdown: ApartmentMonthlyBreakdown | None,
    assessment: CommonChargeAssessmentRecord | None,
    period_balance: PeriodBalanceResult | None,
    issue_date: date | None,
    due_date: date | None,
    base: str,
    labels: Mapping[str, str],
    currency_sym: str,
    currency_override: str | None,
    rent_installment: RentInstallmentResult | None,
    hide_utilities: bool,
    oil_settlements: Sequence[OilSettlementItem],
    oil_tank_charge: OilTankChargeItem | None,
    credit_applied_amount: Decimal = _ZERO,
    surplus_credit_amount: Decimal = _ZERO,
    payment_targets: Sequence[PaymentTargetItem] = (),
    occupant_name: str | None = None,
    is_closed: bool | None = None,
) -> dict[str, Any]:
    """Assemble shared Jinja2 template context for v2 receipts and common-charge notices."""
    currency = (
        currency_override
        or (assessment.currency if assessment is not None else None)
        or (lease.currency if lease is not None else None)
        or building.base_currency
    ).upper()
    recipient = resolve_recipient(
        building, apartment, lease, lease_payer, unit_owner, payer_share, assessment, base, labels,
        occupant_name=occupant_name, is_closed=is_closed,
    )
    balance = resolve_period_balance(
        responsibility=recipient["responsibility"],
        apartment_breakdown=apartment_breakdown,
        assessment=assessment,
        period_balance=period_balance,
    )
    owner_name = unit_owner.owner_name if unit_owner is not None else (building.beneficiary_name or building.name)
    eff_issue_date = issue_date or date.today()
    period_text = format_period_text(year, month, building.rent_period_type, base)
    month_gen = greek_utils.month_name_genitive(month) if base == "el" else EN_MONTHS[month]
    summary_line = (
        f"{format_money(balance.current_period_charges, currency, base)} "
        f"+ {format_money(balance.previous_carryover, currency, base)} {labels['from_prev_phrase']} "
        f"= {format_money(balance.total_due, currency, base)}"
    )
    if assessment is not None:
        status_label = labels.get(f"status_{assessment.status}", assessment.status)
    elif balance.next_carryover <= _ZERO and balance.total_due > _ZERO:
        status_label = labels["status_paid"]
    elif balance.verified_paid > _ZERO:
        status_label = labels["status_partially_paid"]
    else:
        status_label = labels["status_unpaid"]

    paid_status_text = (
        f"{labels['verified_paid']}: {format_money(balance.verified_paid, currency, base)} ({status_label})"
    )
    blocks = build_html_blocks(
        labels=labels,
        lang=base,
        currency=currency,
        recipient=recipient,
        apartment_breakdown=apartment_breakdown,
        hide_utilities=hide_utilities,
        balance=balance,
        rent_installment=rent_installment,
        oil_settlements=oil_settlements,
        oil_tank_charge=oil_tank_charge,
        owner_name=owner_name,
        credit_applied_amount=credit_applied_amount,
        surplus_credit_amount=surplus_credit_amount,
        payment_targets=payment_targets,
    )

    rent_paid = rent_installment.current_payment if rent_installment is not None else _ZERO
    rent_monthly = (
        rent_installment.monthly_rent
        if rent_installment is not None
        else (quantize_money(lease.monthly_rent, decimals=2) if lease is not None else _ZERO)
    )
    rent_prev = rent_installment.previous_verified_paid if rent_installment is not None else _ZERO
    rent_rem = rent_installment.remaining_balance if rent_installment is not None else _ZERO
    targets_total = sum((t.applied_amount for t in payment_targets), _ZERO)
    payment_received = (
        rent_paid
        if rent_installment is not None
        else (targets_total + surplus_credit_amount if payment_targets else balance.verified_paid)
    )
    net_notice_due = max(balance.total_due - balance.verified_paid - credit_applied_amount, _ZERO)
    total_payable = (
        rent_paid if rent_installment is not None else net_notice_due
    )
    if rent_installment is None and total_payable == _ZERO and balance.total_due > _ZERO and credit_applied_amount <= _ZERO:
        total_payable = balance.total_due

    ctx: dict[str, Any] = {
        "lang": base,
        "labels": labels,
        "currency": currency,
        "currency_symbol": currency_sym,
        "owner_name": owner_name,
        "building_name": building.name,
        "building_street": building.address or building.name,
        "building_city": building.city,
        "apartment_name": recipient["apartment_display"],
        "apartment_floor": apartment.floor or "",
        "tenant_name": recipient["recipient_name"],
        "payer_name": recipient["recipient_name"],
        "payer_role": recipient["role_label"],
        "payer_responsibility": recipient["responsibility"],
        "payer_share_pct": f"{format_decimal(recipient['share_pct'], base, 2)}%",
        "salutation_accusative": recipient["salutation"],
        "issue_date": format_date(eff_issue_date, base),
        "due_date": format_date(due_date or (assessment.due_date if assessment else None), base),
        "period_text": period_text,
        "rent_period_text": period_text,
        "utilities_month_genitive": month_gen,
        "year": str(year),
        "rent_monthly_amount": format_money(rent_monthly, currency, base),
        # Documented §8 receipt contract aliases.  Keep the established v2
        # names above for existing templates while exposing the canonical
        # rent-management names to custom templates.
        "contractual_rent": format_money(rent_monthly, currency, base),
        "rent_amount_due": format_money(rent_monthly, currency, base),
        "rent_paid_amount": format_money(rent_paid, currency, base),
        "rent_current_payment": format_money(rent_paid, currency, base),
        "rent_paid_amount_words": format_amount_words(rent_paid, currency, base, case="genitive"),
        "rent_paid_amount_words_nom": format_amount_words(rent_paid, currency, base, case="nominative"),
        "rent_payment_kind_text": rent_installment.label if rent_installment is not None else "",
        "rent_previous_payments": format_money(rent_prev, currency, base),
        "rent_previous_paid": format_money(rent_prev, currency, base),
        "rent_remaining_balance": format_money(rent_rem, currency, base),
        "rent_installment_label": rent_installment.label if rent_installment is not None else "",
        "rent_payer_name": recipient["recipient_name"],
        "rent_beneficiary_name": owner_name,
        "utilities_current_charges": format_money(balance.current_period_charges, currency, base),
        "utilities_previous_carryover": format_money(balance.previous_carryover, currency, base),
        "utilities_total_due": format_money(balance.total_due, currency, base),
        "utilities_paid_amount": format_money(balance.verified_paid, currency, base),
        "utilities_pending_review": format_money(balance.pending_review_amount, currency, base),
        "utilities_carryover_balance": format_money(balance.next_carryover, currency, base),
        "utilities_summary_line": summary_line,
        "utilities_paid_status_text": paid_status_text,
        "utilities_assessment_status": status_label,
        "credit_applied_amount": format_money(credit_applied_amount, currency, base),
        "surplus_credit_amount": format_money(surplus_credit_amount, currency, base),
        "payment_amount_received": format_money(payment_received, currency, base),
        "has_credit_applied": credit_applied_amount > _ZERO,
        "has_surplus_credit": surplus_credit_amount > _ZERO,
        "has_payment_targets": bool(payment_targets),
        "total_payable_amount": format_money(total_payable, currency, base),
        "amount": format_money(total_payable, currency, base),
        "amount_text": format_amount_words(total_payable, currency, base, case="genitive"),
        "has_utilities": not hide_utilities,
        "has_rent": rent_installment is not None,
    }
    ctx.update(blocks)
    return ctx
