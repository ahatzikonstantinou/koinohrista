"""Translate personal workbook periods into the explicit v2 rent ledger."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import re
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, uuid5

from app.engines.allocation_engine import MeteredUtilityReading, allocate_metered_utility
from app.importer.schema import (
    AdvanceRequestRow,
    AdvanceSettlementRow,
    AllocationShareRow,
    CreditSourceRow,
    ExpenseAllocationRow,
    ExpenseBillRow,
    LeasePayerRow,
    LeaseRentTermRow,
    LeaseRow,
    MeterReadingRow,
    OilPurchaseRow,
    PaymentRow,
    RentChargeBeneficiaryRow,
    RentChargePayerRow,
    RentChargeRow,
    RentPaymentAllocationRow,
    RentPaymentRow,
    SubmeterParticipantRow,
    WorkbookBundle,
)
from scripts._personal_cells import _norm

if TYPE_CHECKING:
    from scripts._personal_expenses import ParsedNaturalGas, ParsedOilAdvance

_ZERO = Decimal("0.0000")
_OFFSET_MOVEMENT_RE = re.compile(r"κίνηση\s+(-?\d+(?:[.,]\d+)?)\s*EUR", re.IGNORECASE)
_DOCUMENTED_CREDIT_KEYWORDS: tuple[str, ...] = (
    "αποφραξ",
    "απορροφητηρ",
    "επισκευ",
    "αντικατ",
    "συντηρησ",
    "υδραυλ",
    "ηλεκτρολ",
    "αγορα",
)


def _extract_offset_movement(notes: str | None) -> Decimal | None:
    if not notes:
        return None
    match = _OFFSET_MOVEMENT_RE.search(notes)
    if not match:
        return None
    raw = match.group(1).replace(",", ".")
    return Decimal(raw)


def _is_documented_third_party_credit(notes: str | None, offset_value: Decimal | None) -> bool:
    if offset_value is None or offset_value >= _ZERO or not notes:
        return False
    norm_notes = _norm(notes)
    return any(kw in norm_notes for kw in _DOCUMENTED_CREDIT_KEYWORDS)


def identity(kind: str, *parts: object) -> str:
    """Portable IDs, independent of row order, for one personal migration."""
    return str(uuid5(NAMESPACE_URL, repr(("koinohrista/personal", kind, *parts))))


def _period(row: PaymentRow, mid_month: bool) -> tuple[date, date]:
    month = date(row.billing_year, row.billing_month, 1)
    if mid_month:
        return (month - timedelta(days=1)).replace(day=15), month.replace(day=15)
    return month, (month + timedelta(days=31)).replace(day=1)


def _until(lease: LeaseRow) -> date | None:
    return lease.end_date + timedelta(days=1) if lease.end_date else None


def _match(leases, row, start, end):
    matches = [
        lease for lease in leases[row.building_address, row.apartment_name]
        if lease.start_date < end and (lease.end_date is None or lease.end_date >= start)
    ]
    if len(matches) != 1:
        raise ValueError(f"{row.reference_code}: {len(matches)} leases for "
                         f"{row.building_address}, {row.apartment_name}, {start}")
    return matches[0]


def _transfer_key(row: PaymentRow, lease: LeaseRow, occurrence: int):
    # Confirmed bank transfer in this workbook. Other equal dates/amounts alone
    # are not evidence of a single transfer (e.g. the August/September entries).
    if (row.building_address == "Ποσειδώνος 65" and row.payment_date == date(2026, 7, 6)
            and row.billing_year == 2026 and row.billing_month in (5, 6, 7)
            and row.amount_base == 500 and occurrence == 0):
        return identity("transfer", lease.public_uuid, row.payment_date, "May-July")
    return identity("rent-payment", lease.public_uuid, row.billing_year, row.billing_month,
                    row.payment_date, occurrence)


def _match_on_date(leases, building_address: str, apartment_name: str, target_date: date, label: str) -> LeaseRow:
    matches = [
        lease for lease in leases[building_address, apartment_name]
        if lease.start_date <= target_date and (lease.end_date is None or lease.end_date >= target_date)
    ]
    if len(matches) != 1:
        raise ValueError(
            f"{label}: {len(matches)} leases for {building_address}, {apartment_name}, {target_date}"
        )
    return matches[0]


def _build_gas_ledger(
    gas: ParsedNaturalGas,
    *,
    bld_by_addr: dict[str, object],
    apt_by_key: dict[tuple[str, str], object],
    by_unit: dict[tuple[str, str], list[LeaseRow]],
    payers: dict[str, LeasePayerRow],
    non_gas_bills: tuple[ExpenseBillRow, ...],
) -> tuple[
    tuple[AllocationShareRow, ...],
    tuple[SubmeterParticipantRow, ...],
    tuple[MeterReadingRow, ...],
    tuple[ExpenseBillRow, ...],
    tuple[ExpenseAllocationRow, ...],
]:
    """Build deterministic submeter profile, readings, standalone bills, and tenant allocations."""
    bld = bld_by_addr[gas.building_address]
    profile_uuid = identity("profile", gas.building_address, "natural_gas")
    baseline = gas.baseline
    baseline_units = baseline.readings_by_unit if baseline is not None else {}

    shares: list[AllocationShareRow] = []
    participants: list[SubmeterParticipantRow] = []
    meter_readings: list[MeterReadingRow] = []
    submeter_uuids: dict[str, str] = {}
    apt_uuids: dict[str, str] = {}

    for unit_name in gas.participant_apartments:
        apt = apt_by_key.get((gas.building_address, unit_name))
        if apt is None or not apt.public_uuid:
            raise ValueError(f"Φυσικό αέριο: λείπει διαμέρισμα '{unit_name}' στο κτήριο '{gas.building_address}'.")
        submeter_uuid = identity("submeter", gas.building_address, "natural_gas", unit_name)
        submeter_uuids[unit_name] = submeter_uuid
        apt_uuids[unit_name] = apt.public_uuid
        init_val = baseline_units.get(unit_name)
        shares.append(
            AllocationShareRow(
                building_address=gas.building_address,
                profile_name=gas.profile_name,
                apartment_name=unit_name,
                share_value=_ZERO,
                profile_code="natural_gas",
                allocation_method="submeter",
                closed_unit_owner_pct=_ZERO,
                is_default=False,
                profile_public_uuid=profile_uuid,
                default_collection_mode="standalone",
                is_submeter_participant=True,
                submeter_uuid=submeter_uuid,
                submeter_label=f"{gas.profile_name} - {unit_name}",
                initial_reading=init_val,
            )
        )
        participants.append(
            SubmeterParticipantRow(
                public_uuid=identity("submeter-participant", profile_uuid, apt.public_uuid),
                profile_uuid=profile_uuid,
                apartment_uuid=apt.public_uuid,
                is_active=True,
                notes=None,
            )
        )
        if baseline is not None and init_val is not None:
            meter_readings.append(
                MeterReadingRow(
                    public_uuid=identity("meter-reading", submeter_uuid, "initial", baseline.reading_date),
                    submeter_uuid=submeter_uuid,
                    profile_uuid=profile_uuid,
                    apartment_uuid=apt.public_uuid,
                    expense_bill_uuid=None,
                    reading_type="initial",
                    reading_value=init_val,
                    reading_date=baseline.reading_date,
                    notes=f"Αρχική βάση {baseline.reading_date.strftime('%d/%m/%Y')}",
                )
            )

    gas_bills: list[ExpenseBillRow] = []
    bill_uuids: list[str] = []
    for idx, (reading, raw_bill) in enumerate(zip(gas.readings, gas.bills, strict=True)):
        bill_uuid = identity(
            "gas-bill",
            gas.building_address,
            reading.reading_date,
            reading.normalized_type,
            reading.amount,
            idx,
        )
        bill_uuids.append(bill_uuid)
        gas_bills.append(
            replace(
                raw_bill,
                public_uuid=bill_uuid,
                allocation_profile_name=gas.profile_name,
                allocation_profile_uuid=profile_uuid,
                payer_responsibility="tenant",
                include_in_monthly_sheet=False,
                collection_mode="standalone",
                status="issued",
                silo="building",
                beneficiary_type="building",
                beneficiary_unit_owner_uuid=None,
            )
        )

    allocations: list[ExpenseAllocationRow] = []
    if baseline is not None and gas.readings:
        engine_inputs = [
            MeteredUtilityReading(
                bill_date=baseline.reading_date,
                bill_type="initial",
                amount=_ZERO,
                readings_by_unit=baseline.readings_by_unit,
                reading_id="baseline",
            )
        ]
        for idx, reading in enumerate(gas.readings):
            engine_inputs.append(
                MeteredUtilityReading(
                    bill_date=reading.reading_date,
                    bill_type=reading.normalized_type,
                    amount=reading.amount,
                    readings_by_unit=reading.readings_by_unit,
                    reading_id=idx,
                )
            )
        results = allocate_metered_utility(
            engine_inputs,
            currency="EUR",
            zero_consumption_fallback="error",
        )
        for res in results:
            if res.reading_id == "baseline":
                continue
            r_idx = int(res.reading_id)
            reading = gas.readings[r_idx]
            bill_uuid = bill_uuids[r_idx]
            ref_label = res.reference_bill_date.strftime("%d/%m/%Y") if res.reference_bill_date else "-"
            for unit_name in gas.participant_apartments:
                sm_uuid = submeter_uuids[unit_name]
                apt_uuid = apt_uuids[unit_name]
                delta = res.deltas_by_unit[unit_name]
                meter_readings.append(
                    MeterReadingRow(
                        public_uuid=identity("meter-reading", sm_uuid, bill_uuid),
                        submeter_uuid=sm_uuid,
                        profile_uuid=profile_uuid,
                        apartment_uuid=apt_uuid,
                        expense_bill_uuid=bill_uuid,
                        reading_type=res.normalized_bill_type,
                        reading_value=reading.readings_by_unit[unit_name],
                        reading_date=reading.reading_date,
                        notes=f"Δ={delta}h (βάση {ref_label})",
                    )
                )
                lease = _match_on_date(
                    by_unit,
                    gas.building_address,
                    unit_name,
                    reading.reading_date,
                    f"Φυσικό αέριο {reading.reading_date}",
                )
                payer = payers[lease.public_uuid]
                allocations.append(
                    ExpenseAllocationRow(
                        public_uuid=identity("gas-alloc", bill_uuid, unit_name, payer.public_uuid),
                        expense_bill_uuid=bill_uuid,
                        apartment_uuid=apt_uuid,
                        lease_uuid=lease.public_uuid,
                        lease_payer_uuid=payer.public_uuid,
                        unit_owner_uuid=None,
                        payer_responsibility="tenant",
                        payer_name=lease.tenant_name,
                        share_pct=res.shares_pct_by_unit[unit_name],
                        currency="EUR",
                        amount_due=res.charges_by_unit[unit_name],
                        amount_paid=_ZERO,
                        status="unpaid",
                        due_date=reading.reading_date,
                        notes=f"{delta}h / {res.total_delta}h (βάση {ref_label})",
                    )
                )

    assert bld.public_uuid
    return (
        tuple(shares),
        tuple(participants),
        tuple(meter_readings),
        (*non_gas_bills, *gas_bills),
        tuple(allocations),
    )


def _assign_oil_purchase_uuids(
    oil_purchases: tuple[OilPurchaseRow, ...],
) -> tuple[OilPurchaseRow, ...]:
    """Assign deterministic UUIDs to oil purchases that do not already carry one."""
    occurrences: dict[tuple[str, date, Decimal, Decimal, str], int] = defaultdict(int)
    result: list[OilPurchaseRow] = []
    for op in oil_purchases:
        inv = op.invoice_number or ""
        nat_k = (op.building_address, op.purchase_date, op.liters, op.total_cost, inv)
        occ = occurrences[nat_k]
        occurrences[nat_k] += 1
        op_uuid = op.public_uuid or identity(
            "oil-purchase", op.building_address, op.purchase_date, op.liters, op.total_cost, inv, occ,
        )
        result.append(replace(op, public_uuid=op_uuid))
    return tuple(result)


def _build_oil_advances(
    oil_advances: Sequence[ParsedOilAdvance],
    *,
    bld_by_addr: dict[str, object],
    allocation_shares: tuple[AllocationShareRow, ...],
    oil_purchases: tuple[OilPurchaseRow, ...],
) -> tuple[tuple[AdvanceRequestRow, ...], tuple[AdvanceSettlementRow, ...]]:
    """Group legacy oil `Προκαταβολή` entries into canonical `AdvanceRequestRow` / `AdvanceSettlementRow`."""
    if not oil_advances:
        return (), ()

    profile_uuid_by_bld: dict[str, str] = {}
    for share in allocation_shares:
        if share.profile_code == "heating" and share.profile_public_uuid:
            profile_uuid_by_bld[share.building_address] = share.profile_public_uuid
    for share in allocation_shares:
        if (
            share.building_address not in profile_uuid_by_bld
            and share.is_default
            and share.profile_public_uuid
        ):
            profile_uuid_by_bld[share.building_address] = share.profile_public_uuid

    purchases_by_bld_date: dict[tuple[str, date], list[OilPurchaseRow]] = defaultdict(list)
    for op in oil_purchases:
        purchases_by_bld_date[(op.building_address, op.purchase_date)].append(op)

    grouped: dict[tuple[object, ...], list[ParsedOilAdvance]] = defaultdict(list)
    for adv in oil_advances:
        if adv.reference_purchase_date is not None:
            key: tuple[object, ...] = (adv.building_address, "purchase", adv.reference_purchase_date)
        else:
            key = (adv.building_address, "period", adv.payment_date.year, adv.payment_date.month)
        grouped[key].append(adv)

    requests: list[AdvanceRequestRow] = []
    settlements: list[AdvanceSettlementRow] = []
    used_purchase_uuids: set[str] = set()

    for key in sorted(grouped, key=lambda k: tuple(str(x) for x in k)):
        group = sorted(
            grouped[key],
            key=lambda a: (a.payment_date, a.apartment_name, a.payer_name or "", a.amount),
        )
        bld_addr = str(key[0])
        kind = str(key[1])
        bld = bld_by_addr[bld_addr]
        assert bld.public_uuid
        currency = group[0].currency or "EUR"
        total_amount = sum((a.amount for a in group), _ZERO).quantize(Decimal("0.01"))
        if total_amount <= _ZERO:
            continue

        matched_purchase: OilPurchaseRow | None = None
        if kind == "purchase":
            ref_date = key[2]
            assert isinstance(ref_date, date)
            for candidate in purchases_by_bld_date.get((bld_addr, ref_date), ()):
                if candidate.public_uuid and candidate.public_uuid not in used_purchase_uuids:
                    matched_purchase = candidate
                    used_purchase_uuids.add(candidate.public_uuid)
                    break
            req_uuid = identity("advance-request", bld_addr, "purchase", ref_date)
            title = f"Προκαταβολή πετρελαίου {ref_date.strftime('%d/%m/%Y')}"
            due_date = ref_date
        else:
            billing_year = int(key[2])
            billing_month = int(key[3])
            req_uuid = identity("advance-request", bld_addr, "period", billing_year, billing_month)
            title = f"Προκαταβολή πετρελαίου {billing_month:02d}/{billing_year}"
            due_date = group[0].payment_date

        detail_lines = [
            f"{a.apartment_name}"
            + (f" ({a.payer_name})" if a.payer_name else "")
            + f": {a.amount:.2f} {a.currency} ({a.payment_date.strftime('%d/%m/%Y')})"
            for a in group
        ]
        status = "settled" if matched_purchase is not None else "issued"
        requests.append(
            AdvanceRequestRow(
                public_uuid=req_uuid,
                building_uuid=bld.public_uuid,
                allocation_profile_uuid=profile_uuid_by_bld.get(bld_addr),
                title=title,
                status=status,
                currency=currency,
                total_amount=total_amount,
                billing_year=due_date.year,
                billing_month=due_date.month,
                due_date=due_date,
                notes="\n".join(detail_lines),
            )
        )
        if matched_purchase is not None and matched_purchase.public_uuid is not None:
            settlements.append(
                AdvanceSettlementRow(
                    public_uuid=identity("advance-settlement", req_uuid, matched_purchase.public_uuid),
                    advance_request_uuid=req_uuid,
                    expense_bill_uuid=None,
                    oil_purchase_uuid=matched_purchase.public_uuid,
                    currency=currency,
                    actual_amount=matched_purchase.total_cost.quantize(Decimal("0.01")),
                    collected_amount=total_amount,
                    settled_date=matched_purchase.purchase_date,
                    notes=f"Εκκαθάριση προκαταβολών ({len(group)} καταβολές)",
                )
            )

    return tuple(requests), tuple(settlements)


def with_ledger(
    bundle: WorkbookBundle,
    movements: list[PaymentRow],
    *,
    gas: ParsedNaturalGas | None = None,
    oil_advances: Sequence[ParsedOilAdvance] | None = None,
) -> WorkbookBundle:
    buildings = tuple(
        replace(b, public_uuid=b.public_uuid or identity("building", b.address.strip() or b.name.strip()))
        for b in bundle.buildings
    )
    apartments = tuple(
        replace(a, public_uuid=a.public_uuid or identity("apartment", a.building_address, a.name))
        for a in bundle.apartments
    )
    owners = tuple(replace(o, public_uuid=identity(
        "owner", o.building_address, o.apartment_name, o.owner_name, o.valid_from,
    )) for o in bundle.owners)
    bld_by_addr = {(b.address.strip() or b.name.strip()): b for b in buildings}
    apt_by_key = {(a.building_address, a.name): a for a in apartments}
    rights = defaultdict(list)
    for owner in owners:
        rights[owner.building_address, owner.apartment_name].append(owner)

    by_unit = defaultdict(list)
    leases, payers, terms = [], {}, {}
    for raw in bundle.leases:
        uid = identity("lease", raw.building_address, raw.apartment_name, raw.start_date, raw.tenant_name)
        if uid in payers:
            raise ValueError(f"Duplicate lease: {raw.apartment_name}, {raw.start_date}")
        lease = replace(raw, public_uuid=uid)
        leases.append(lease)
        by_unit[lease.building_address, lease.apartment_name].append(lease)
        payers[uid] = LeasePayerRow(
            public_uuid=identity("payer", uid), lease_uuid=uid, payer_name=lease.tenant_name,
            payer_role="primary_tenant", charge_category="all", split_type="percentage",
            split_value=Decimal(100), grace_days=0, currency=lease.currency,
            is_active=lease.is_active, valid_from=lease.start_date, valid_to=_until(lease),
        )
        if lease.is_owner_occupied or not lease.monthly_rent:
            continue
        terms[uid] = LeaseRentTermRow(
            public_uuid=identity("term", uid), lease_uuid=uid, monthly_amount=lease.monthly_rent,
            valid_from=lease.start_date, valid_to=_until(lease), coverage_from=None, coverage_to=None,
            currency=lease.currency, billing_cycle="monthly", due_day=lease.start_date.day,
            proration_strategy="actual_days", clause_code=None, source="import", snapshot={},
        )

    mid_month = {b.address for b in buildings if b.rent_period_type == "mid_month_15"}
    charges, shares, beneficiaries, allocations = {}, {}, [], []
    transfers = defaultdict(list)
    occurrences = defaultdict(int)
    totals = defaultdict(Decimal)
    common = []
    credit_sources: list[CreditSourceRow] = list(bundle.credit_sources)
    for row in movements:
        rent = row.target_type == "rent"
        start, end = _period(row, rent and row.building_address in mid_month)
        lease = _match(by_unit, row, start, end)
        uid = lease.public_uuid
        key = (uid, row.target_type, start, row.payment_date)
        occurrence = occurrences[key]
        occurrences[key] += 1
        if not rent:
            payment_id = identity("common", *key, occurrence)
            common.append(replace(row, public_uuid=payment_id, payer_name=lease.tenant_name,
                                  reference_code=f"CC-{start:%Y%m}-{payment_id}"))
            if row.payment_method == "credit_offset":
                offset_val = _extract_offset_movement(row.notes)
                if _is_documented_third_party_credit(row.notes, offset_val):
                    assert offset_val is not None
                    bld = bld_by_addr[row.building_address]
                    apt = apt_by_key[(row.building_address, row.apartment_name)]
                    assert bld.public_uuid and apt.public_uuid
                    credit_sources.append(
                        CreditSourceRow(
                            public_uuid=identity("credit-source", payment_id),
                            building_uuid=bld.public_uuid,
                            apartment_uuid=apt.public_uuid,
                            lease_uuid=uid,
                            lease_payer_uuid=payers[uid].public_uuid,
                            unit_owner_uuid=None,
                            silo="building",
                            beneficiary_type="building",
                            beneficiary_unit_owner_uuid=None,
                            source_type="third_party_expense",
                            currency=row.base_currency,
                            amount=abs(offset_val).quantize(Decimal("0.01")),
                            effective_date=row.payment_date,
                            is_restricted=False,
                            notes=row.notes,
                        )
                    )
            continue

        term = terms.get(uid)
        if not term or row.amount_base <= 0:
            raise ValueError(f"{row.reference_code}: invalid payment or missing rental terms")
        payer = payers[uid]
        amount = term.monthly_amount
        charge_id = identity("charge", uid, start)
        if charge_id not in charges:
            coverage_from = max(start, lease.start_date)
            coverage_to = min(end, _until(lease) or end)
            charges[charge_id] = RentChargeRow(
                public_uuid=charge_id, lease_uuid=uid, rent_term_uuid=term.public_uuid,
                period_start=start, period_end=end, coverage_from=coverage_from,
                coverage_to=coverage_to, issued_at=datetime.combine(coverage_from, time.min, timezone.utc),
                due_date=coverage_from, contractual_amount=amount, amount_due=amount,
                currency=lease.currency, source="import", snapshot={},
            )
            shares[charge_id] = RentChargePayerRow(
                public_uuid=identity("share", charge_id), rent_charge_uuid=charge_id,
                lease_payer_uuid=payer.public_uuid, amount_responsible=amount,
                allocation_type=payer.split_type, allocation_value=payer.split_value,
                due_date=coverage_from, grace_days=0, valid_from=payer.valid_from,
                valid_to=payer.valid_to, currency=lease.currency, snapshot={},
            )
            owners_here = rights[row.building_address, row.apartment_name]
            if len(owners_here) != 1 or owners_here[0].ownership_share_pct != 100:
                raise ValueError(f"{row.reference_code}: expected one full owner")
            owner = owners_here[0]
            beneficiaries.append(RentChargeBeneficiaryRow(
                public_uuid=identity("beneficiary", charge_id, owner.public_uuid),
                rent_charge_uuid=charge_id, beneficiary_uuid=owner.public_uuid,
                amount_expected=amount, ownership_right=owner.ownership_type,
                share_percentage=owner.ownership_share_pct, currency=lease.currency, snapshot={},
            ))
        totals[charge_id] += row.amount_base
        if totals[charge_id] > amount:
            raise ValueError(f"{row.reference_code}: rent payments exceed contract for {start}")
        payment_id = _transfer_key(row, lease, occurrence)
        transfers[payment_id].append((row, payer))
        allocations.append(RentPaymentAllocationRow(
            public_uuid=identity("allocation", payment_id, charge_id), payment_uuid=payment_id,
            rent_charge_payer_uuid=shares[charge_id].public_uuid, allocated_amount=row.amount_base,
            currency=lease.currency, notes=row.notes,
        ))

    payments = []
    for payment_id, group in transfers.items():
        first, payer = group[0]
        total = sum(row.amount_base for row, _ in group)
        payments.append(RentPaymentRow(
            public_uuid=payment_id, lease_uuid=payer.lease_uuid, lease_payer_uuid=payer.public_uuid,
            payment_date=first.payment_date, payer_type="tenant", payment_method=first.payment_method,
            currency_original=first.currency_original, amount_original=total,
            exchange_rate_to_base=first.exchange_rate_to_base, currency=first.base_currency,
            amount_base=total, withholding_tax_amount=Decimal(0), verification_status="verified",
            reference_code=None, receipt_printed=any(row.receipt_printed for row, _ in group),
            notes="\n".join(dict.fromkeys(row.notes for row, _ in group if row.notes)) or None,
        ))

    allocation_shares = tuple(
        replace(
            s,
            profile_public_uuid=(
                s.profile_public_uuid
                or identity("profile", s.building_address, s.profile_code)
            ),
        )
        for s in bundle.allocation_shares
    )
    oil_purchases = _assign_oil_purchase_uuids(bundle.oil_purchases)
    submeter_participants = bundle.submeter_participants
    meter_readings = bundle.meter_readings
    expense_bills = bundle.expense_bills
    expense_allocations = bundle.expense_allocations
    if gas is not None and gas.participant_apartments:
        non_gas_bills = tuple(b for b in bundle.expense_bills if b.category != "natural_gas")
        gas_shares, gas_participants, gas_readings, expense_bills, gas_allocs = _build_gas_ledger(
            gas,
            bld_by_addr=bld_by_addr,
            apt_by_key=apt_by_key,
            by_unit=by_unit,
            payers=payers,
            non_gas_bills=non_gas_bills,
        )
        allocation_shares = (*allocation_shares, *gas_shares)
        submeter_participants = (*submeter_participants, *gas_participants)
        meter_readings = (*meter_readings, *gas_readings)
        expense_allocations = (*expense_allocations, *gas_allocs)

    advance_requests = bundle.advance_requests
    advance_settlements = bundle.advance_settlements
    if oil_advances:
        new_reqs, new_settlements = _build_oil_advances(
            oil_advances,
            bld_by_addr=bld_by_addr,
            allocation_shares=allocation_shares,
            oil_purchases=oil_purchases,
        )
        advance_requests = (*advance_requests, *new_reqs)
        advance_settlements = (*advance_settlements, *new_settlements)

    return replace(
        bundle,
        buildings=buildings,
        apartments=apartments,
        owners=owners,
        allocation_shares=allocation_shares,
        leases=tuple(leases),
        lease_payers=tuple(payers.values()),
        lease_rent_terms=tuple(terms.values()),
        rent_charges=tuple(charges.values()),
        rent_charge_payers=tuple(shares.values()),
        rent_charge_beneficiaries=tuple(beneficiaries),
        rent_payments=tuple(payments),
        rent_payment_allocations=tuple(allocations),
        expense_bills=expense_bills,
        expense_allocations=expense_allocations,
        submeter_participants=submeter_participants,
        meter_readings=meter_readings,
        credit_sources=tuple(credit_sources),
        advance_requests=advance_requests,
        advance_settlements=advance_settlements,
        oil_purchases=oil_purchases,
        payments=tuple(common) + bundle.payments,
    )
