#!/usr/bin/env python3
"""Standalone one-off CLI utility for migrating personal `single_file.ods` to Koinohrista v2.

Lives intentionally outside `app/` so it can be removed after one-time personal migration
without leaving any legacy code or technical debt in the core application.

Supported modes:
  - `--to-xlsx <out.xlsx>`: Convert `single_file.ods` to a Canonical Human-Readable `.xlsx`
    via `ExcelExporter`.
  - `--import-direct`: Import `single_file.ods` directly into a v2 database via
    `WorkbookImportService` (Repositories + Pure Engines).
  - `--verify-parity`: Execute both pipelines (Direct DB Import vs. ODS -> Canonical `.xlsx`
    -> Standard Import) in isolated temporary Alembic-migrated SQLite databases and verify
    property, rent and payment parity. Only direct import provisions accounts.
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
from itertools import zip_longest
from pathlib import Path
import re

# Ensure repository root is importable when executed directly as `python3.10.exe scripts/convert_personal_ods.py`
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from app.exporter import ExcelExporter
from app.importer import CarryoverRow, PaymentRow, RawSheet, RawWorkbook, WorkbookBundle, read_spreadsheet
from app.importer._smart_extractors import derive_occupancy_from_leases
from app.importer.schema import OilTankSettlementRow, OilTankSettlementPayerRow
from scripts._personal_cells import (
    _ZERO, _clean_apt_name, _col_map, _dec, _dt, _find_col, _find_header_row, _flag,
    _is_helper_header, _is_summary_row, _norm, _parse_int, _parse_month, _text,
)
from scripts._personal_expenses import (
    OilHandover, ParsedNaturalGas, _parse_expense_bills, _parse_natural_gas, _parse_oil_payments,
    _parse_oil_purchases, _parse_oil_tank_balances,
)
from scripts._personal_import import import_bundle_direct, verify_parity
from scripts._personal_ledger import _extract_offset_movement, identity, with_ledger
from scripts._personal_properties import _ensure_building, _parse_doorbells, _parse_tenants_sheet

DEFAULT_PRIMARY_BUILDING = "Ευδόξου 26"

# Explicitly excluded legacy / helper sheets (never imported)
IGNORED_SHEETS: frozenset[str] = frozenset(
    {
        "sheet1",
        "sheet2",
        "επισκοπηση",
        "οδηγιες χρησης",
        "αποδειξη",
        "πινακας κοινοχρηστων ευδοξου",
    }
)

@dataclass(frozen=True, slots=True)
class ConversionResult:
    """Result of parsing `single_file.ods` into a normalized `WorkbookBundle`."""

    bundle: WorkbookBundle
    processed_sheets: tuple[str, ...]
    ignored_sheets: tuple[str, ...]
    warnings: tuple[str, ...] = ()


def _parse_tenant_payments(sheet: RawSheet | None, carryovers: list[CarryoverRow]) -> list[PaymentRow]:
    """Read both levels of merged headers. Keep the charge and the receipt distinct."""
    if sheet is None:
        return []
    header = _find_header_row(sheet.rows, ("οδος", "διαμερισμα", "κοινοχρ"))
    if header is None or header + 1 >= len(sheet.rows):
        raise ValueError(f"{sheet.name}: missing payment header")
    top, sub = sheet.rows[header:header + 2]
    columns = {}
    group = None
    for i, (a, b) in enumerate(zip_longest(top, sub)):
        label, detail = _norm(a), _norm(b)
        if _is_helper_header(label) or _is_helper_header(detail):
            continue
        if label:
            group = None
            if label in ("ενοικιο", "πληρωμη ενοικιου"):
                group = "rent"
            elif label == "κοινοχρηστα":
                group = "common"
            elif "αποδειξη" in label:
                columns["printed"] = i
            elif "υπολοιπο" in label:
                columns["balance"] = i
            elif "παρατηρησ" in label:
                columns["notes"] = i
        for key in ("ετος", "μηνας", "οδος", "διαμερισμα"):
            if key in (label, detail):
                columns[key] = i
        if group and detail.startswith("ημ"):
            columns[group + "_date"] = i
        elif group and detail == "πληρωμη":
            columns[group] = i
        elif group and detail == "ποσο":
            columns.setdefault(group, i)

    required = {"ετος", "μηνας", "οδος", "διαμερισμα", "rent_date", "rent", "common_date", "common"}
    if missing := required - columns.keys():
        raise ValueError(f"{sheet.name}: missing columns {sorted(missing)}")
    balances = {(c.building_address, c.apartment_name, c.billing_year, c.billing_month):
                c.carryover_balance for c in carryovers}
    payments = []
    for line, row in enumerate(sheet.rows[header + 2:], header + 3):
        if not row or _is_summary_row(row):
            continue
        year = _parse_int(row, columns["ετος"])
        month = _parse_month(row, columns["μηνας"])
        addr = _text(row, columns["οδος"])
        apt = _clean_apt_name(_text(row, columns["διαμερισμα"]))
        for kind in ("rent", "common"):
            if _text(row, columns[kind]) is None:
                continue
            value = _dec(row, columns[kind])
            paid = _dt(row, columns[kind + "_date"])
            source = f"{sheet.name} #{line}"
            if value is None or not all((year, month, addr, apt, paid)):
                raise ValueError(f"{source}: incomplete {kind} movement")
            notes = _text(row, columns.get("notes"))
            method = "bank_transfer"
            if kind == "common":
                balance = _dec(row, columns.get("balance"))
                if balance is None:
                    balance = balances.get((addr, apt, year, month))
                details = []
                if value <= 0:
                    method = "credit_offset"
                    details.append(f"Συμψηφισμός {month:02d}/{year} · κίνηση {value:.2f} EUR")
                    value = _ZERO
                if balance is not None:
                    details.append(f"Υπόλοιπο {balance:.2f} EUR")
                notes = "\n".join(filter(None, [notes, *details])) or None
            payments.append(PaymentRow(
                building_address=addr, apartment_name=apt, payment_date=paid,
                amount_base=value, amount_original=value, payment_method=method,
                target_type="rent" if kind == "rent" else "common_charge_assessment",
                billing_year=year, billing_month=month, reference_code=source,
                receipt_printed=_flag(row, columns.get("printed")), notes=notes,
            ))
    return payments


def _parse_receipts_carryovers(sheet: RawSheet | None) -> list[CarryoverRow]:
    """Parse `Αποδείξεις` into `CarryoverRow` records."""
    if sheet is None:
        return []
    h_idx = _find_header_row(sheet.rows, ("οδος", "διαμερισμα", "υπολοιπο"))
    if h_idx is None:
        return []
    cmap = _col_map(sheet.rows[h_idx])
    c_year = _find_col(cmap, "ετος")
    c_month = _find_col(cmap, "μηνας")
    if "ημερομηνια ενοικιου" in cmap:
        c_year = cmap["ημερομηνια ενοικιου"]
        c_month = c_year + 1
    c_addr = _find_col(cmap, "οδος")
    c_apt = _find_col(cmap, "διαμερισμα")
    c_tenant = _find_col(cmap, "ενοικος", "ενοικιαστης")
    c_date = _find_col(cmap, "ημ/νια", "ημερομηνια")
    c_bal = _find_col(cmap, "υπολοιπο")

    carryovers: list[CarryoverRow] = []
    for row in sheet.rows[h_idx + 1 :]:
        if not row or _is_summary_row(row):
            continue
        year = _parse_int(row, c_year)
        month = _parse_month(row, c_month)
        addr = _text(row, c_addr)
        apt = _clean_apt_name(_text(row, c_apt))
        tenant = _text(row, c_tenant)
        if year is None or month is None or not addr or not apt or not tenant:
            continue
        bal = _dec(row, c_bal)
        if bal is None:
            continue
        carryovers.append(
            CarryoverRow(
                building_address=addr,
                apartment_name=apt,
                billing_year=year,
                billing_month=month,
                tenant_name=tenant,
                carryover_balance=bal,
                issued_date=_dt(row, c_date),
            )
        )
    return carryovers


_DISCREPANCY_AMOUNT_RE = re.compile(
    r"(?:σωστά\s+κοινόχρηστα\s+είναι|πραγματικό\s+ποσό)\s+(\d+(?:[.,]\d+)?)\s*€?",
    re.IGNORECASE,
)


def _collect_review_warnings(bundle: WorkbookBundle, gas: ParsedNaturalGas) -> tuple[str, ...]:
    """Emit explicit review diagnostics without inventing payments or auto-closing gaps."""
    warnings: list[str] = list(gas.warnings)

    periods = {
        (b.building_address, b.billing_year, b.billing_month)
        for b in bundle.expense_bills
        if b.include_in_monthly_sheet
    }
    missing_bill_payments = [
        p for p in bundle.payments
        if p.target_type == "common_charge_assessment"
        and p.payment_method != "credit_offset"
        and p.amount_base > _ZERO
        and (p.building_address, p.billing_year, p.billing_month) not in periods
    ]
    for p in missing_bill_payments:
        warnings.append(f"{p.reference_code}: {p.amount_base:.2f} EUR without source bills for this period")
    if missing_bill_payments:
        missing_total = sum((p.amount_base for p in missing_bill_payments), _ZERO)
        warnings.append(
            f"Σύνοψη χωρίς δαπάνες πηγής: {len(missing_bill_payments)} κινήσεις, "
            f"σύνολο {missing_total:.2f} EUR — απαιτείται έλεγχος πριν την οριστική εισαγωγή."
        )

    documented_credit_notes = {cs.notes for cs in bundle.credit_sources if cs.notes}
    for p in bundle.payments:
        norm_notes = _norm(p.notes)
        if p.payment_method == "credit_offset":
            offset_val = _extract_offset_movement(p.notes)
            if p.notes and p.notes in documented_credit_notes:
                warnings.append(
                    f"{p.reference_code}: τεκμηριωμένη πίστωση/συμψηφισμός ({offset_val or _ZERO:.2f} EUR) — "
                    "έλεγχος συμφωνίας με ιστορικό υπόλοιπο."
                )
            else:
                warnings.append(
                    f"{p.reference_code}: ασαφής συμψηφισμός/μηδενική κίνηση ({offset_val or _ZERO:.2f} EUR) — "
                    "δεν δημιουργήθηκε πίστωση."
                )
        if p.target_type == "oil" and p.reference_purchase_date is None and "προκαταβολ" not in norm_notes:
            warnings.append(
                f"{p.reference_code or p.apartment_name}: πληρωμή πετρελαίου ({p.amount_base:.2f} EUR) "
                "χωρίς ημερομηνία αγοράς αναφοράς."
            )
        if p.notes and (
            "σφαλμα" in norm_notes or "διαφορ" in norm_notes or "λαθος" in norm_notes
            or "αντι " in norm_notes or "16,32" in p.notes or "16.32" in p.notes
        ):
            match = _DISCREPANCY_AMOUNT_RE.search(p.notes)
            noted_info = f" (σημείωση: {match.group(1).replace(',', '.')} EUR)" if match else ""
            warnings.append(
                f"{p.reference_code or p.apartment_name}: απόκλιση υπολογισμού περιόδου "
                f"{p.billing_month:02d}/{p.billing_year}{noted_info} — απαιτείται έλεγχος."
            )

    by_date_amount: dict[tuple[str, object, Decimal], list[str]] = defaultdict(list)
    for rp in bundle.rent_payments:
        by_date_amount[(rp.lease_uuid, rp.payment_date, rp.amount_base)].append(rp.public_uuid)
    for (_, p_date, p_amt), ids in by_date_amount.items():
        if len(ids) > 1:
            warnings.append(
                f"Ενοίκιο {p_date}: {len(ids)} ξεχωριστές κινήσεις με ίδιο ποσό ({p_amt:.2f} EUR) — "
                "επιβεβαιώστε αν πρόκειται για χωριστές καταβολές."
            )

    return tuple(warnings)


def _link_oil_handovers(bundle: WorkbookBundle, handovers: list[OilHandover]) -> WorkbookBundle:
    buildings = {b.address: b for b in bundle.buildings}
    apartments = {(a.building_address, a.name): a for a in bundle.apartments}
    measurements = []
    for measurement in bundle.oil_tank_balances:
        purchases = [p for p in bundle.oil_purchases if p.building_address == measurement.building_address
                     and p.purchase_date == measurement.reference_purchase_date]
        measurements.append(replace(measurement, reference_purchase_uuid=(
            purchases[0].public_uuid if len(purchases) == 1 else None
        )))
    settlements = []
    payers = []
    for row in handovers:
        balance = row.balance
        day = balance.measured_at.date()
        leases = [lease for lease in bundle.leases
                  if (lease.building_address, lease.apartment_name) == (balance.building_address, row.apartment)
                  and _norm(lease.tenant_name) == _norm(row.tenant)
                  and lease.start_date <= day <= (lease.end_date or day)]
        if len(leases) != 1:
            raise ValueError(f"{day}: expected one lease for {row.apartment} / {row.tenant}, found {len(leases)}")
        lease = leases[0]
        payer, = [p for p in bundle.lease_payers if p.lease_uuid == lease.public_uuid
                  and _norm(p.payer_name) == _norm(row.tenant)]
        uid = identity("oil-move-in", balance.public_uuid, lease.public_uuid)
        settlements.append(OilTankSettlementRow(
            public_uuid=uid, building_uuid=buildings[balance.building_address].public_uuid,
            apartment_uuid=apartments[balance.building_address, row.apartment].public_uuid,
            lease_uuid=lease.public_uuid, oil_tank_balance_uuid=balance.public_uuid,
            expense_bill_uuid=None, settlement_type="move_in", settlement_date=day,
            currency=lease.currency, valuation_method="manual", remaining_liters=balance.liters,
            effective_unit_price=balance.unit_price or _ZERO, tank_total_value=balance.estimated_value,
            share_pct=row.share_pct, gross_amount=row.amount, offset_amount=_ZERO, net_amount=row.amount,
            status="settled" if row.paid_on else "confirmed", manual_override=False,
            valuation_snapshot={"settled_date": row.paid_on.isoformat()} if row.paid_on else {}, notes=None,
        ))
        payers.append(OilTankSettlementPayerRow(
            public_uuid=identity("oil-move-in-payer", uid, payer.public_uuid), settlement_uuid=uid,
            lease_payer_uuid=payer.public_uuid, payer_name=payer.payer_name, split_pct=Decimal(100),
            gross_amount=row.amount, offset_amount=_ZERO, net_amount=row.amount, offset_details=[],
        ))
    return replace(bundle, oil_tank_balances=tuple(measurements), oil_tank_settlements=tuple(settlements),
                   oil_tank_settlement_payers=tuple(payers))


def parse_personal_ods(
    source: Path | str | bytes,
    *,
    filename: str | None = None,
) -> ConversionResult:
    """Parse `single_file.ods` into a v2 `WorkbookBundle`, excluding all Helper sheets/columns."""
    raw_wb: RawWorkbook = read_spreadsheet(source, filename=filename)
    by_norm_name: dict[str, RawSheet] = {}
    ignored: list[str] = []
    processed: list[str] = []

    for sheet in raw_wb.sheets:
        n = _norm(sheet.name)
        if n in IGNORED_SHEETS:
            ignored.append(sheet.name)
        else:
            by_norm_name[n] = sheet

    def _pick(*names: str) -> RawSheet | None:
        for name in names:
            s = by_norm_name.get(name)
            if s is not None:
                processed.append(s.name)
                return s
        return None

    doorbells_sheet = _pick("κουδουνια")
    tenants_sheet = _pick("ενοικιαστες")
    bills_sheet = _pick("λογαριασμοι κοινοχρηστων")
    payments_sheet = _pick("πληρωμες ενοικιαστων")
    receipts_sheet = _pick("αποδειξεις")
    oil_purchases_sheet = _pick("αγορες πετρελαιου")
    oil_payments_sheet = _pick("πληρωμες πετρελαιου")
    oil_balance_sheet = _pick("υπολοιπο πετρελαιου")
    gas_sheet = _pick("φυσικο αεριο")

    doorbell_extras = _parse_doorbells(doorbells_sheet)
    buildings, apartments, owners, leases, allocation_shares = _parse_tenants_sheet(
        tenants_sheet,
        doorbell_extras,
    )

    primary_building = (
        next((b.address for b in buildings if b.includes_utilities), None)
        or (buildings[0].address if buildings else DEFAULT_PRIMARY_BUILDING)
    )

    expense_bills = _parse_expense_bills(bills_sheet, primary_building)
    parsed_gas = _parse_natural_gas(gas_sheet, primary_building)
    expense_bills.extend(parsed_gas.bills)

    carryovers = _parse_receipts_carryovers(receipts_sheet)
    movements = _parse_tenant_payments(payments_sheet, carryovers)
    payments, oil_advances = _parse_oil_payments(oil_payments_sheet, primary_building)
    oil_purchases = _parse_oil_purchases(oil_purchases_sheet, primary_building)
    oil_balances, handovers = _parse_oil_tank_balances(oil_balance_sheet, primary_building)

    # Ensure any building referenced by bills/payments/oil exists in `buildings`
    b_map = {b.address: b for b in buildings}
    for addr in (
        [b.building_address for b in expense_bills]
        + [p.building_address for p in payments]
        + [a.building_address for a in oil_advances]
        + [c.building_address for c in carryovers]
        + [op.building_address for op in oil_purchases]
        + [ob.building_address for ob in oil_balances]
    ):
        _ensure_building(b_map, addr)
    buildings = list(b_map.values())

    bundle = WorkbookBundle(
        source_format="personal_ods",
        exported_at=datetime.now(timezone.utc).isoformat(),
        buildings=tuple(buildings),
        apartments=tuple(apartments),
        occupancy_periods=derive_occupancy_from_leases(leases),
        owners=tuple(owners),
        allocation_shares=tuple(allocation_shares),
        leases=tuple(leases),
        expense_bills=tuple(expense_bills),
        payments=tuple(payments),
        oil_purchases=tuple(oil_purchases),
        oil_tank_balances=tuple(oil_balances),
        carryovers=tuple(carryovers),
    )
    bundle = with_ledger(bundle, movements, gas=parsed_gas, oil_advances=oil_advances)
    bundle = _link_oil_handovers(bundle, handovers)
    warnings = _collect_review_warnings(bundle, parsed_gas)
    return ConversionResult(
        bundle=bundle,
        processed_sheets=tuple(processed),
        ignored_sheets=tuple(ignored),
        warnings=warnings,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="One-off CLI converter & migrator for personal `single_file.ods` -> Koinohrista v2."
    )
    parser.add_argument("input_ods", type=Path, help="Path to personal `.ods` workbook (e.g. single_file.ods)")
    parser.add_argument("--to-xlsx", type=Path, default=None, help="Output path for Canonical `.xlsx` workbook")
    parser.add_argument("--theme", type=str, default="corporate_navy", help="ExcelTheme preset name")
    parser.add_argument("--import-direct", action="store_true", help="Import bundle directly into v2 database")
    parser.add_argument("--verify-parity", action="store_true", help="Verify 100%% Direct vs. Canonical .xlsx parity")
    parser.add_argument("--database-url", type=str, default=None, help="Target SQLAlchemy DATABASE_URL")
    parser.add_argument("--organization", type=str, default="Default Organization", help="Target organization name")
    parser.add_argument("--strategy", choices=("append_upsert", "replace_scope"), default="append_upsert")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if not args.to_xlsx and not args.import_direct and not args.verify_parity:
        parser.error("Specify at least one action: --to-xlsx, --import-direct, or --verify-parity.")

    conv = parse_personal_ods(args.input_ods)
    for warning in conv.warnings:
        print(f"[warning] {warning}", file=sys.stderr)
    print(
        f"[convert_personal_ods] Parsed '{args.input_ods.name}': "
        f"{conv.bundle.total_rows} rows across {len(conv.processed_sheets)} sheets "
        f"(ignored {len(conv.ignored_sheets)} helper/legacy sheets)."
    )

    if args.verify_parity:
        report = verify_parity(conv.bundle)
        if not report.is_identical:
            print("[verify-parity] FAILED — differences detected:", file=sys.stderr)
            for diff in report.differences:
                print(f"  - {diff}", file=sys.stderr)
            return 1
        print(f"[verify-parity] PASSED — property and ledger parity ({report.direct_counts}).")

    if args.to_xlsx:
        xlsx_bytes = ExcelExporter(theme=args.theme).export_bundle_to_xlsx(conv.bundle)
        args.to_xlsx.parent.mkdir(parents=True, exist_ok=True)
        args.to_xlsx.write_bytes(xlsx_bytes)
        print(f"[to-xlsx] Wrote canonical workbook to '{args.to_xlsx}' ({len(xlsx_bytes)} bytes).")

    if args.import_direct:
        result = import_bundle_direct(
            conv.bundle,
            database_url=args.database_url,
            organization_name=args.organization,
            strategy=args.strategy,
        )
        print(
            f"[import-direct] Committed ({result.import_strategy}): "
            f"buildings=+{result.buildings_created}/~{result.buildings_updated}, "
            f"apartments=+{result.apartments_created}/~{result.apartments_updated}, "
            f"leases=+{result.leases_created}/~{result.leases_updated}, "
            f"bills=+{result.expense_bills_created}/~{result.expense_bills_updated}, "
            f"payments=+{result.payments_created}/~{result.payments_updated}, "
            f"oil_purchases=+{result.oil_purchases_created}, "
            f"statements={result.statements_recalculated}."
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
