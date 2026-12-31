"""Read operating expenses, heating oil, natural gas and oil payments."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

from app.importer import ExpenseBillRow, OilPurchaseRow, OilTankBalanceRow, PaymentRow, RawSheet
from scripts._personal_ledger import identity
from scripts._personal_cells import (
    _OIL_CM_TO_LITERS_DEFAULT, _ONE_FX, _ZERO, _clean_apt_name, _col_map, _dec, _dt,
    _extract_leading_date, _find_col, _find_header_row, _is_helper_header, _is_summary_row,
    _norm, _parse_int, _parse_month, _text,
)

def _parse_expense_bills(sheet: RawSheet | None, default_building: str) -> list[ExpenseBillRow]:
    """Parse `Λογαριασμοί κοινοχρήστων` (excluding Helper columns and summary rows)."""
    if sheet is None:
        return []
    h_idx = _find_header_row(sheet.rows, ("ετος", "μηνας", "ποσο"))
    if h_idx is None:
        return []
    cmap = _col_map(sheet.rows[h_idx])
    c_year = _find_col(cmap, "ετος")
    c_month = _find_col(cmap, "μηνας")
    c_addr = _find_col(cmap, "οδος")
    c_title = _find_col(cmap, "περιγραφη", "τιτλος")
    c_type = _find_col(cmap, "τυπος", "κατηγορια")
    c_date = _find_col(cmap, "ημ/νια", "ημερομηνια")
    c_amount = _find_col(cmap, "ποσο")

    bills: list[ExpenseBillRow] = []
    for row in sheet.rows[h_idx + 1 :]:
        if not row or _is_summary_row(row):
            continue
        year = _parse_int(row, c_year)
        month = _parse_month(row, c_month)
        title = _text(row, c_title)
        amount = _dec(row, c_amount)
        if year is None or month is None or not title or amount is None or amount <= _ZERO:
            continue
        raw_type = _norm(_text(row, c_type))
        category = "heating_oil" if "πετρελ" in raw_type else "general"
        addr = _text(row, c_addr) or default_building
        bills.append(
            ExpenseBillRow(
                building_address=addr,
                title=title,
                billing_year=year,
                billing_month=month,
                amount_base=amount,
                amount_original=amount,
                category=category,
                payer_responsibility="tenant",
                include_in_monthly_sheet=True,
                bill_date=_dt(row, c_date),
                currency_original="EUR",
                exchange_rate_to_base=_ONE_FX,
                base_currency="EUR",
            )
        )
    return bills



def _parse_oil_purchases(sheet: RawSheet | None, default_building: str) -> list[OilPurchaseRow]:
    """Parse `Αγορές πετρελαίου` left table (A:I), skipping Helper columns J:K."""
    if sheet is None:
        return []
    h_idx = _find_header_row(sheet.rows, ("λιτρα",))
    if h_idx is None:
        return []
    # Restrict header scan to left purchase table (columns before M / col 11)
    left_header = sheet.rows[h_idx][:11]
    cmap = _col_map(left_header)
    c_date = _find_col(cmap, "ημ/νια αγορας", "ημ/νια", "ημερομηνια")
    c_addr = _find_col(cmap, "οδος")
    c_liters = _find_col(cmap, "λιτρα")
    c_price = _find_col(cmap, "τιμη")
    c_total = _find_col(cmap, "συνολο", "συνολικο", "κοστος", "ποσο")
    c_supplier = _find_col(cmap, "προμηθευτης")
    c_invoice = _find_col(cmap, "τιμολογιο", "αρ.")
    c_paid = _find_col(cmap, "εξοφληση", "πληρωμη παροχου")

    purchases: list[OilPurchaseRow] = []
    for row in sheet.rows[h_idx + 1 :]:
        if not row or _is_summary_row(row):
            continue
        p_date = _dt(row, c_date)
        liters = _dec(row, c_liters)
        price = _dec(row, c_price)
        if p_date is None or liters is None or liters <= _ZERO or price is None or price <= _ZERO:
            continue
        total = _dec(row, c_total)
        if total is None or total <= _ZERO:
            total = (liters * price).quantize(Decimal("0.01"))
        purchases.append(
            OilPurchaseRow(
                building_address=_text(row, c_addr) or default_building,
                purchase_date=p_date,
                liters=liters,
                price_per_liter=price,
                total_cost=total,
                supplier_name=_text(row, c_supplier),
                invoice_number=_text(row, c_invoice),
                billing_year=p_date.year,
                billing_month=p_date.month,
                provider_paid_date=_dt(row, c_paid),
            )
        )
    return purchases


@dataclass(frozen=True, slots=True)
class ParsedOilAdvance:
    """Single `Προκαταβολή` entry extracted from `Πληρωμές πετρελαίου`."""

    building_address: str
    apartment_name: str
    payer_name: str | None
    payment_date: date
    amount: Decimal
    reference_purchase_date: date | None = None
    currency: str = "EUR"


def _parse_oil_payments(
    sheet: RawSheet | None,
    default_building: str,
) -> tuple[list[PaymentRow], list[ParsedOilAdvance]]:
    """Parse `Πληρωμές πετρελαίου`, splitting `Προκαταβολή` rows from regular `Πληρωμή` rows."""
    if sheet is None:
        return [], []
    h_idx = _find_header_row(sheet.rows, ("διαμερισμα", "ποσο"))
    if h_idx is None:
        return [], []
    cmap = _col_map(sheet.rows[h_idx])
    c_type = _find_col(cmap, "τυπος")
    c_addr = _find_col(cmap, "οδος")
    c_apt = _find_col(cmap, "διαμερισμα")
    c_payer = _find_col(cmap, "ενοικος", "ενοικιαστης", "πληρωτης")
    c_date = _find_col(cmap, "ημ/νια πληρωμης", "ημ/νια", "ημερομηνια")
    c_amt = _find_col(cmap, "ποσο")
    c_ref = _find_col(cmap, "αγορα", "αφορα")

    payments: list[PaymentRow] = []
    advances: list[ParsedOilAdvance] = []
    for row in sheet.rows[h_idx + 1 :]:
        if not row or _is_summary_row(row):
            continue
        apt = _clean_apt_name(_text(row, c_apt))
        p_date = _dt(row, c_date)
        amt = _dec(row, c_amt)
        if not apt or p_date is None or amt is None or amt <= _ZERO:
            continue
        b_addr = _text(row, c_addr) or default_building
        payer_name = _text(row, c_payer)
        ref_date = _dt(row, c_ref) or _extract_leading_date(_text(row, c_ref))
        p_type = _norm(_text(row, c_type))
        if "προκαταβολ" in p_type:
            advances.append(
                ParsedOilAdvance(
                    building_address=b_addr,
                    apartment_name=apt,
                    payer_name=payer_name,
                    payment_date=p_date,
                    amount=amt,
                    reference_purchase_date=ref_date,
                    currency="EUR",
                )
            )
            continue
        payments.append(
            PaymentRow(
                building_address=b_addr,
                apartment_name=apt,
                payment_date=p_date,
                amount_base=amt,
                amount_original=amt,
                payer_name=payer_name,
                payer_type="tenant",
                payment_method="bank_transfer",
                target_type="oil",
                billing_year=p_date.year,
                billing_month=p_date.month,
                reference_purchase_date=ref_date,
                currency_original="EUR",
                exchange_rate_to_base=_ONE_FX,
                base_currency="EUR",
                notes=None,
            )
        )
    return payments, advances


@dataclass(frozen=True)
class OilHandover:
    balance: OilTankBalanceRow
    apartment: str
    tenant: str
    share_pct: Decimal
    amount: Decimal
    paid_on: date | None


def _parse_oil_tank_balances(sheet: RawSheet | None, default_building: str) -> tuple[list[OilTankBalanceRow], list[OilHandover]]:
    """Parse `Υπόλοιπο πετρελαίου` (A:E measurement + H:N tenant charge, ignoring Helper col F)."""
    if sheet is None:
        return [], []
    h_idx = _find_header_row(sheet.rows, ("λιτρα",))
    if h_idx is None:
        return [], []
    header = sheet.rows[h_idx]
    left_map = _col_map(header[:6])
    right_map = {
        _norm(cell): idx
        for idx, cell in enumerate(header)
        if idx >= 6 and _norm(cell) and not _is_helper_header(_norm(cell))
    }

    c_ref = _find_col(left_map, "αγορα")
    c_date = _find_col(left_map, "ημ/νια", "ημερομηνια")
    c_cm = _find_col(left_map, "εκατοστα", "cm", "σταθμη")
    c_liters = _find_col(left_map, "λιτρα")
    c_val = _find_col(left_map, "αξια", "ποσο")

    c_addr = _find_col(right_map, "οδος")
    c_apt = _find_col(right_map, "διαμερισμα")
    c_tenant = _find_col(right_map, "ενοικος", "ενοικιαστης")
    c_settled = _find_col(right_map, "εξοφληση")

    balances: dict[str, OilTankBalanceRow] = {}
    handovers: list[OilHandover] = []
    share_col = _find_col(right_map, "ποσοστο")
    amount_col = _find_col(right_map, "ποσο")
    for row in sheet.rows[h_idx + 1 :]:
        if not row or _is_summary_row(row):
            continue
        m_date = _dt(row, c_date)
        cm = _dec(row, c_cm)
        liters = _dec(row, c_liters)
        if m_date is None and cm is None and liters is None:
            continue
        if m_date is None:
            continue
        if liters is None and cm is not None:
            liters = cm * _OIL_CM_TO_LITERS_DEFAULT
        if liters is None:
            liters = _ZERO
        est_val = _dec(row, c_val, default=_ZERO) or _ZERO
        apt = _clean_apt_name(_text(row, c_apt))
        tenant = _text(row, c_tenant)
        unit_price = (est_val / liters).quantize(Decimal("0.0001")) if liters > _ZERO and est_val > _ZERO else None
        address = _text(row, c_addr) or default_building
        measurement_uuid = identity("tank-measurement", address, m_date)
        balance = OilTankBalanceRow(
            building_address=address, public_uuid=measurement_uuid,
            measured_at=datetime(m_date.year, m_date.month, m_date.day, tzinfo=timezone.utc),
            level_cm=cm, liters=liters, unit_price=unit_price, estimated_value=est_val,
            measurement_type="periodic",
            reference_purchase_date=_dt(row, c_ref) or _extract_leading_date(_text(row, c_ref)),
        )
        if balances.setdefault(measurement_uuid, balance) != balance:
            raise ValueError(f"Conflicting tank measurements for {address} on {m_date}")
        if apt or tenant:
            share = _dec(row, share_col)
            amount = _dec(row, amount_col)
            if not apt or not tenant or share is None or amount is None:
                raise ValueError(f"Incomplete oil handover for {address} on {m_date}")
            # ODS percentage cells store fractions; plain numeric cells can contain percent points.
            pct = share
            if 0 < share <= 1 and abs(est_val * share - amount) < abs(est_val * share / 100 - amount):
                pct = share * 100
            handovers.append(OilHandover(balance, apt, tenant, pct, amount.quantize(Decimal("0.01")), _dt(row, c_settled)))
    return list(balances.values()), handovers


@dataclass(frozen=True, slots=True)
class ParsedGasReading:
    """Single chronological submeter reading or bill extracted from `Φυσικό αέριο`."""

    bill_type: str
    reading_date: date
    period_label: str
    amount: Decimal
    readings_by_unit: dict[str, Decimal]
    provider_paid_date: date | None = None
    notes: str | None = None

    @property
    def normalized_type(self) -> str:
        t = _norm(self.bill_type)
        if "αρχικ" in t or self.amount <= _ZERO:
            return "initial"
        if "εναντ" in t:
            return "estimate"
        return "settlement"


@dataclass(frozen=True, slots=True)
class ParsedNaturalGas:
    """Parsed natural gas submeter profile, baseline reading, bills, and review warnings."""

    building_address: str
    profile_name: str
    participant_apartments: tuple[str, ...]
    baseline: ParsedGasReading | None
    readings: tuple[ParsedGasReading, ...]
    bills: tuple[ExpenseBillRow, ...]
    warnings: tuple[str, ...] = ()


def _canonical_gas_unit(raw_label: str) -> str | None:
    norm = _norm(raw_label)
    if not norm:
        return None
    if "γκαρσονιερ" in norm:
        return "Γκαρσονιέρα"
    if "4ος" in norm:
        return "4ος"
    if "5ος" in norm:
        return "5ος"
    for prefix in ("ωρομετρητης ", "ωρωμετρητης ", "μετρητης "):
        if norm.startswith(prefix):
            cleaned = raw_label.strip()[len(prefix):].strip()
            return cleaned or None
    return raw_label.strip() or None


def _parse_natural_gas(
    sheet: RawSheet | None,
    default_building: str,
) -> ParsedNaturalGas:
    """Parse `Φυσικό αέριο` (grouped or flat headers) into baseline, readings, and standalone bills."""
    empty = ParsedNaturalGas(
        building_address=default_building,
        profile_name="Φυσικό αέριο",
        participant_apartments=(),
        baseline=None,
        readings=(),
        bills=(),
        warnings=(),
    )
    if sheet is None:
        return empty
    h_idx = _find_header_row(sheet.rows, ("τυπος", "ημερομηνια"))
    if h_idx is None:
        h_idx = _find_header_row(sheet.rows, ("τυπος", "ημ/νια"))
    if h_idx is None:
        return empty

    top_row = sheet.rows[h_idx]
    sub_row = sheet.rows[h_idx + 1] if (h_idx + 1) < len(sheet.rows) else ()
    has_sub_header = any(
        _norm(c) in ("απο", "εως", "γκαρσονιερα", "4ος", "5ος") for c in sub_row
    )
    data_start = h_idx + 2 if has_sub_header else h_idx + 1

    c_type = c_date = c_from = c_to = c_period = None
    c_paid = c_amt = None
    meter_cols: list[tuple[int, str]] = []
    seen_units: set[str] = set()

    active_group = ""
    max_cols = max(len(top_row), len(sub_row))
    for idx in range(max_cols):
        t_raw = str(top_row[idx]).strip() if idx < len(top_row) and top_row[idx] is not None else ""
        s_raw = (
            str(sub_row[idx]).strip()
            if (has_sub_header and idx < len(sub_row) and sub_row[idx] is not None)
            else ""
        )
        t_norm = _norm(t_raw)
        s_norm = _norm(s_raw)
        if t_norm and not _is_helper_header(t_norm):
            if "περιοδ" in t_norm:
                active_group = "period"
            elif "ωρομετρ" in t_norm or "ωρωμετρ" in t_norm:
                active_group = "meter"
            elif "απο προηγ" in t_norm or "%" in t_norm or "€" in t_norm or t_norm == "πληρωμη":
                active_group = "derived"
            else:
                active_group = ""

        if c_type is None and t_norm == "τυπος":
            c_type = idx
        elif c_date is None and ("ημερομηνια" in t_norm or "ημ/νια" in t_norm):
            c_date = idx
        elif active_group == "period":
            if s_norm == "απο" and c_from is None:
                c_from = idx
            elif s_norm == "εως" and c_to is None:
                c_to = idx
            elif not has_sub_header and c_period is None:
                c_period = idx
        elif active_group == "meter":
            raw_unit = s_raw if has_sub_header else t_raw
            unit_name = _canonical_gas_unit(raw_unit)
            if unit_name and unit_name not in seen_units:
                seen_units.add(unit_name)
                meter_cols.append((idx, unit_name))
        elif t_norm == "πληρωμη" and c_paid is None:
            c_paid = idx
        elif t_norm == "ποσο" and c_amt is None:
            c_amt = idx

    participants = tuple(unit_name for _, unit_name in meter_cols)
    baseline: ParsedGasReading | None = None
    readings: list[ParsedGasReading] = []
    bills: list[ExpenseBillRow] = []
    warnings: list[str] = []

    for row in sheet.rows[data_start:]:
        if not row or _is_summary_row(row):
            continue
        b_type = _text(row, c_type)
        b_date = _dt(row, c_date)
        if not b_type or b_date is None:
            continue

        unit_readings: dict[str, Decimal] = {}
        for col_idx, unit_name in meter_cols:
            val = _dec(row, col_idx)
            if val is not None:
                unit_readings[unit_name] = val

        amt = _dec(row, c_amt)
        amt_val = amt if amt is not None else _ZERO

        d_from = _dt(row, c_from)
        d_to = _dt(row, c_to)
        if d_from and d_to:
            period = f"{d_from.strftime('%d/%m/%Y')} - {d_to.strftime('%d/%m/%Y')}"
        else:
            period = _text(row, c_period) or f"{b_date.month:02d}/{b_date.year}"

        notes_parts = [f"{unit}={val}h" for unit, val in unit_readings.items()]
        notes = " | ".join(notes_parts) if notes_parts else None
        is_baseline_row = amt_val <= _ZERO or "αρχικ" in _norm(b_type)

        if is_baseline_row:
            if unit_readings and set(unit_readings) == set(participants):
                if baseline is None:
                    baseline = ParsedGasReading(
                        bill_type="Αρχική",
                        reading_date=b_date,
                        period_label=period,
                        amount=_ZERO,
                        readings_by_unit=unit_readings,
                        provider_paid_date=None,
                        notes=notes,
                    )
                else:
                    warnings.append(
                        f"Φυσικό αέριο {b_date.isoformat()}: επιπλέον μηδενική γραμμή ({b_type}) αγνοήθηκε."
                    )
            continue

        paid_date = _dt(row, c_paid)
        reading = ParsedGasReading(
            bill_type=b_type,
            reading_date=b_date,
            period_label=period,
            amount=amt_val,
            readings_by_unit=unit_readings,
            provider_paid_date=paid_date,
            notes=notes,
        )
        readings.append(reading)
        bills.append(
            ExpenseBillRow(
                building_address=default_building,
                title=f"Φυσικό αέριο ({b_type}) {period}",
                billing_year=b_date.year,
                billing_month=b_date.month,
                amount_base=amt_val,
                amount_original=amt_val,
                allocation_profile_name="Φυσικό αέριο",
                category="natural_gas",
                payer_responsibility="tenant",
                include_in_monthly_sheet=False,
                bill_date=b_date,
                provider_paid_date=paid_date,
                currency_original="EUR",
                exchange_rate_to_base=_ONE_FX,
                base_currency="EUR",
                notes=notes,
                origin_type="manual",
                entry_direction="charge",
                collection_mode="standalone",
                status="issued",
                silo="building",
                beneficiary_type="building",
            )
        )

    if readings and baseline is None:
        warnings.append(
            "Φυσικό αέριο: λείπει αρχική μέτρηση αναφοράς (βάση 0h) — δεν δημιουργήθηκαν αυτόματες αναλογίες."
        )
    prev_reading: ParsedGasReading | None = baseline
    for reading in readings:
        if prev_reading is not None and reading.readings_by_unit == prev_reading.readings_by_unit:
            warnings.append(
                f"Φυσικό αέριο {reading.reading_date.strftime('%d/%m/%Y')}: ίδιες ενδείξεις με "
                f"{prev_reading.reading_date.strftime('%d/%m/%Y')} ({reading.amount:.2f} EUR) — "
                "έλεγχος βάσης εκκαθαριστικού."
            )
        prev_reading = reading

    return ParsedNaturalGas(
        building_address=default_building,
        profile_name="Φυσικό αέριο",
        participant_apartments=participants,
        baseline=baseline,
        readings=tuple(readings),
        bills=tuple(bills),
        warnings=tuple(warnings),
    )
