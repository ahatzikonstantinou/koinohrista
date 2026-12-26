"""Pure rent calculations on local dates. All internal intervals are half-open."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any, TypeVar
from uuid import UUID

from app.domain.building import LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.rent import LeaseRentTermRecord

from ._billing_rules import adjust_business_date, clamped_date, ym_from_index, ym_index
from ._common import EngineValidationError, currency_minor_units, money_calculation_context, quantize_money
from ._split_ledger_payers import (
    OPERATIONAL_OWNERSHIP_TYPES,
    VALID_OWNERSHIP_TYPES,
    matches_charge_category,
    ownership_weight,
    reconcile_fractional_shares,
    tenant_split_amounts,
)

_Party = TypeVar("_Party", LeasePayerRecord, UnitOwnerRecord)
_Coverage = tuple[date, date]


@dataclass(frozen=True, slots=True)
class RentPeriod:
    period_start: date
    period_end: date
    coverage_from: date
    coverage_to: date


@dataclass(frozen=True, slots=True)
class RentSegment:
    """Unrounded inputs to the day-weighted calculation for one historical term."""

    term_id: int | None
    term_uuid: str
    start: date
    end: date
    cycle_amount: Decimal


@dataclass(frozen=True, slots=True)
class RentChargeCalculation(RentPeriod):
    lease_uuid: str
    issue_date: date
    billing_day: int
    due_date: date
    grace_days: int
    overdue_from: date
    currency: str
    contractual_amount: Decimal
    amount_due: Decimal
    proration_strategy: str
    segments: tuple[RentSegment, ...]


@dataclass(frozen=True, slots=True)
class RentPayerAllocation:
    """A missing payer record identifies the contractual tenant of the supplied lease."""

    payer: LeasePayerRecord | None
    amount_responsible: Decimal
    due_date: date
    grace_days: int
    overdue_from: date
    coverage: tuple[_Coverage, ...]


@dataclass(frozen=True, slots=True)
class RentBeneficiaryAllocation:
    owner: UnitOwnerRecord
    amount_expected: Decimal
    share_percentage: Decimal
    coverage: tuple[_Coverage, ...]


@dataclass(frozen=True, slots=True)
class RentChargeAllocations:
    lease_uuid: str
    payers: tuple[RentPayerAllocation, ...]
    beneficiaries: tuple[RentBeneficiaryAllocation, ...]
    collector_uuid: str | None


def _month_anchor(index: int, day: int) -> date:
    year, month = ym_from_index(index)
    if not date.min.year <= year <= date.max.year:
        raise EngineValidationError("Rent month outside the supported date range")
    return clamped_date(year, month, day)


def _boundaries(
    origin: date, first: date, stop: date, cycle: Mapping[str, Any],
) -> Iterator[tuple[date, date]]:
    """Seek from the lease's original anchor, never from a clipped month or query."""
    unit, interval, day = cycle.get("unit"), cycle.get("interval"), cycle.get("anchor_day")
    if unit not in ("month", "week") or type(interval) is not int or interval < 1:
        raise EngineValidationError("Invalid rent cycle unit or interval")
    if type(day) is not int or not 1 <= day <= (7 if unit == "week" else 31):
        raise EngineValidationError("Invalid rent cycle anchor_day")

    if unit == "week":
        anchor = origin - timedelta(days=(origin.isoweekday() - day) % 7)
        stride = timedelta(weeks=interval)
        start = first - (first - anchor) % stride
        while start < stop:
            yield start, start + stride
            start += stride
        return

    base = ym_index(origin.year, origin.month)
    if _month_anchor(base, day) > origin:
        base -= 1
    index = ym_index(first.year, first.month)
    index -= (index - base) % interval
    if _month_anchor(index, day) > first:
        index -= interval
    start = _month_anchor(index, day)
    while start < stop:
        index += interval
        end = _month_anchor(index, day)
        yield start, end
        start = end


def rent_periods(
    lease: LeaseRecord, *, cycle: Mapping[str, Any], window_start: date, window_end: date,
) -> Iterator[RentPeriod]:
    """Select intersecting cycles. Only lease dates, never report filters, clip coverage."""
    if window_end <= window_start:
        raise EngineValidationError("Rent window must be non-empty")
    if lease.end_date is not None and lease.end_date < lease.start_date:
        raise EngineValidationError("Lease ends before it starts")
    # The contract includes the last occupied day. This is the only conversion.
    lease_stop = date.max
    if lease.end_date is not None and lease.end_date < date.max:
        lease_stop = lease.end_date + timedelta(days=1)
    first = max(lease.start_date, window_start)
    stop = min(lease_stop, window_end)
    if first >= stop:
        return
    try:
        for start, end in _boundaries(lease.start_date, first, stop, cycle):
            yield RentPeriod(start, end, max(start, lease.start_date), min(end, lease_stop))
    except OverflowError as exc:
        raise EngineValidationError("Rent cycle outside the supported date range") from exc


def _due_date(earliest: date, billing_day: int, short_month: str) -> date:
    """First contractual day of the month on or after eligibility."""
    if type(billing_day) is not int or not 1 <= billing_day <= 31:
        raise EngineValidationError("Invalid billing_day")
    if short_month not in ("last_day", "reject"):
        raise EngineValidationError("Unknown short_month rule")
    month = ym_index(earliest.year, earliest.month)
    if billing_day < earliest.day:
        month += 1
    due = _month_anchor(month, billing_day)
    if due.day != billing_day and short_month == "reject":
        raise EngineValidationError("billing_day does not exist in the due month")
    return due


def rent_issue_date(period: RentPeriod, settings: Mapping[str, Any]) -> date:
    rule = settings.get("issue", {})
    relative_to = rule.get("relative_to")
    if relative_to not in ("period_start", "period_end") or type(rule.get("offset_days")) is not int:
        raise EngineValidationError("Invalid rent issue rule")
    base = period.period_start if relative_to == "period_start" else period.period_end
    try:
        return base + timedelta(days=rule["offset_days"])
    except OverflowError as exc:
        raise EngineValidationError("Rent issue date outside the supported date range") from exc


def _dates(
    period: RentPeriod, billing_day: int, settings: Mapping[str, Any],
) -> tuple[date, date, int, date]:
    grace = settings.get("grace_days", 0)
    if type(grace) is not int or grace < 0:
        raise EngineValidationError("Invalid rent grace_days")
    short_month = settings.get("due", {}).get("short_month", "")
    try:
        issue = rent_issue_date(period, settings)
        due = _due_date(max(issue, period.coverage_from), billing_day, short_month)
        if "calendar" in settings:
            due = adjust_business_date(due, settings["calendar"])
        return issue, due, grace, due + timedelta(days=grace + 1)
    except OverflowError as exc:
        raise EngineValidationError("Rent date outside the supported date range") from exc


def _segments(
    period: RentPeriod, terms: list[LeaseRentTermRecord], index: int, cycle_unit: str,
) -> tuple[RentSegment, ...]:
    opening = terms[index]
    billing_cycle = {"month": "monthly", "week": "weekly"}[cycle_unit]
    cursor = period.coverage_from
    segments = []
    while cursor < period.coverage_to and index < len(terms):
        term = terms[index]
        if term.billing_cycle != billing_cycle:
            raise EngineValidationError("Historical term does not match the billing cycle")
        if term.currency != opening.currency or term.proration_strategy != opening.proration_strategy:
            raise EngineValidationError("Cannot mix currencies or proration strategies within a cycle")
        if term.valid_from > cursor or (term.coverage_from and term.coverage_from > cursor):
            raise EngineValidationError("Gap in historical rent coverage")
        end = min(period.coverage_to, term.valid_to or date.max, term.coverage_to or date.max)
        if end <= cursor or (end < period.coverage_to and end != term.valid_to):
            raise EngineValidationError("Incomplete historical rent coverage")
        segments.append(RentSegment(term.id, term.public_uuid, cursor, end, term.monthly_amount))
        cursor = end
        index += 1
    if cursor != period.coverage_to:
        raise EngineValidationError("Incomplete historical rent coverage")
    return tuple(segments)


def _calculate(
    lease: LeaseRecord, period: RentPeriod, opening: LeaseRentTermRecord, segments: tuple[RentSegment, ...],
    settings: Mapping[str, Any],
) -> RentChargeCalculation:
    # The opening term freezes the resolved billing_day and proration for this charge.
    issue, due, grace, overdue = _dates(period, opening.due_day, settings)
    strategy = opening.proration_strategy
    if strategy not in ("actual_days", "full_period"):
        raise EngineValidationError("Unknown rent proration strategy")
    covered_days = (period.coverage_to - period.coverage_from).days
    cycle_days = (period.period_end - period.period_start).days
    with money_calculation_context():
        # Sum before dividing. A mid-cycle change never creates a second full charge.
        weighted = sum(s.cycle_amount * (s.end - s.start).days for s in segments)
        contractual = quantize_money(weighted / covered_days, currency=opening.currency)
        amount = contractual if strategy == "full_period" else quantize_money(
            weighted / cycle_days, currency=opening.currency,
        )
    return RentChargeCalculation(
        period_start=period.period_start,
        period_end=period.period_end,
        coverage_from=period.coverage_from,
        coverage_to=period.coverage_to,
        lease_uuid=lease.public_uuid,
        issue_date=issue,
        billing_day=opening.due_day,
        due_date=due,
        grace_days=grace,
        overdue_from=overdue,
        currency=opening.currency,
        contractual_amount=contractual,
        amount_due=amount,
        proration_strategy=strategy,
        segments=segments,
    )


def calculate_rent_charges(
    lease: LeaseRecord,
    terms: Iterable[LeaseRentTermRecord],
    *,
    rental_settings: Mapping[str, Any],
    window_start: date,
    window_end: date,
) -> tuple[RentChargeCalculation, ...]:
    """Calculate complete charges for one resolved schedule and a local [start, end) window.

    Pass EffectiveConfig.rental_settings and all terms covering the selected cycles.
    The historical term stores the agreed amount per cycle in monthly_amount, plus
    due_day and proration_strategy. Current lease amounts and activity are irrelevant.
    Eligibility by issue date and persistence belong to the calling service.
    """
    history = sorted(terms, key=lambda term: term.valid_from)
    previous = None
    for term in history:
        if term.organization_id != lease.organization_id or term.lease_id != lease.id:
            raise EngineValidationError("Rent term belongs to another organization or lease")
        if term.valid_to is not None and term.valid_to <= term.valid_from:
            raise EngineValidationError("Empty historical rent term")
        if previous and (previous.valid_to is None or previous.valid_to > term.valid_from):
            raise EngineValidationError("Overlapping historical rent terms")
        previous = term

    cycle = rental_settings.get("cycle", {})
    charges = []
    index = 0
    for period in rent_periods(lease, cycle=cycle, window_start=window_start, window_end=window_end):
        while index < len(history) and (history[index].valid_to or date.max) <= period.coverage_from:
            index += 1
        if index == len(history):
            raise EngineValidationError("Missing historical rent term")
        segments = _segments(period, history, index, cycle["unit"])
        charges.append(_calculate(lease, period, history[index], segments, rental_settings))
    return tuple(charges)


def _party_windows(
    parties: Iterable[_Party], charge: RentChargeCalculation, *, inclusive_end: bool = False,
) -> list[tuple[date, date, _Party]]:
    windows = []
    seen_uuids: set[str] = set()
    seen_ids: set[int] = set()
    for party in sorted(parties, key=lambda row: (row.id is None, row.id or 0, row.public_uuid)):
        if not party.is_active and party.valid_to is None:
            continue
        start = max(charge.coverage_from, party.valid_from or date.min)
        end = charge.coverage_to
        if party.valid_to is not None and party.valid_to < end:
            end = party.valid_to + timedelta(days=1) if inclusive_end else party.valid_to
        if start >= end:
            continue
        if party.public_uuid in seen_uuids or party.id in seen_ids:
            raise EngineValidationError("Duplicate rent allocation party")
        seen_uuids.add(party.public_uuid)
        if party.id is not None:
            seen_ids.add(party.id)
        windows.append((start, end, party))
    return windows


def _allocation_slices(
    charge: RentChargeCalculation, windows: Sequence[tuple[date, date, _Party]],
) -> Iterator[tuple[_Coverage, Fraction, tuple[_Party, ...]]]:
    """Distribute the rounded charge using the contractual amount-day weights."""
    boundaries = {charge.coverage_from, charge.coverage_to}
    for start, end, _ in windows:
        boundaries.update((start, end))
    ordered = sorted(boundaries)
    segments = [(s.start, s.end, Fraction(s.cycle_amount)) for s in charge.segments]
    total_weight = sum(amount * (end - start).days for start, end, amount in segments)
    if total_weight <= 0:
        raise EngineValidationError("Positive rent charge requires positive contractual coverage")
    for start, end in zip(ordered, ordered[1:]):
        weight = sum(
            amount * max(0, (min(end, stop) - max(start, begin)).days)
            for begin, stop, amount in segments
        )
        if weight:
            amount = Fraction(charge.amount_due) * weight / total_weight
            yield (start, end), amount, tuple(p for a, b, p in windows if a <= start and end <= b)


def _payer_allocation(
    charge: RentChargeCalculation, payer: LeasePayerRecord | None,
    amount: Decimal, coverage: Sequence[_Coverage],
) -> RentPayerAllocation:
    grace = charge.grace_days + (payer.grace_days if payer is not None else 0)
    try:
        overdue_from = charge.due_date + timedelta(days=grace + 1)
    except OverflowError as exc:
        raise EngineValidationError("Payer deadline outside the supported date range") from exc
    return RentPayerAllocation(payer, amount, charge.due_date, grace, overdue_from, tuple(coverage))


def _rent_payers(
    lease: LeaseRecord, charge: RentChargeCalculation, payers: Iterable[LeasePayerRecord], decimals: int,
) -> tuple[RentPayerAllocation, ...]:
    windows = _party_windows((
        p for p in payers if p.organization_id == lease.organization_id and p.lease_id == lease.id
        and matches_charge_category(p.charge_category, "rent")
    ), charge)
    if not windows:
        if lease.tenant_name.strip() in {"", "—"}:
            raise EngineValidationError("Rent has no identified contractual tenant")
        return (_payer_allocation(
            charge, None, charge.amount_due, [(charge.coverage_from, charge.coverage_to)],
        ),)

    totals: dict[LeasePayerRecord, Fraction] = {}
    coverage: dict[LeasePayerRecord, list[_Coverage]] = {}
    days = (charge.coverage_to - charge.coverage_from).days
    for interval, amount, active in _allocation_slices(charge, windows):
        if not active:
            raise EngineValidationError(f"Gap in rent payer coverage on {interval[0].isoformat()}")
        fraction = Fraction((interval[1] - interval[0]).days, days)
        for payer, share in zip(active, tenant_split_amounts(amount, active, fixed_fraction=fraction)):
            totals[payer] = totals.get(payer, Fraction(0)) + share
            coverage.setdefault(payer, []).append(interval)
    ordered = [payer for _, _, payer in windows if payer in totals]
    amounts = reconcile_fractional_shares(charge.amount_due, [totals[p] for p in ordered], decimals=decimals)
    return tuple(_payer_allocation(charge, p, a, coverage[p]) for p, a in zip(ordered, amounts))


def _rent_beneficiaries(
    lease: LeaseRecord, charge: RentChargeCalculation, owners: Iterable[UnitOwnerRecord],
    rights: frozenset[str], decimals: int,
) -> tuple[RentBeneficiaryAllocation, ...]:
    windows = _party_windows((
        owner for owner in owners if owner.organization_id == lease.organization_id
        and owner.apartment_id == lease.apartment_id and owner.ownership_type in rights
    ), charge, inclusive_end=True)
    weights = {owner: Fraction(ownership_weight(owner)) for _, _, owner in windows}
    totals: dict[UnitOwnerRecord, Fraction] = {}
    coverage: dict[UnitOwnerRecord, list[_Coverage]] = {}
    for interval, amount, active in _allocation_slices(charge, windows):
        # Full ownership participates in both layers. An explicit policy can include
        # both usufruct and bare ownership, which share the same underlying property.
        operational = sum(weights[o] for o in active if o.ownership_type in OPERATIONAL_OWNERSHIP_TYPES)
        legal = sum(weights[o] for o in active if o.ownership_type != "usufruct")
        if operational > 100 or legal > 100:
            raise EngineValidationError(f"Ambiguous rent beneficiary rights on {interval[0].isoformat()}")
        total_weight = sum(weights[o] for o in active)
        if not total_weight:
            raise EngineValidationError(f"No eligible rent beneficiary on {interval[0].isoformat()}")
        for owner in active:
            if weights[owner]:
                totals[owner] = totals.get(owner, Fraction(0)) + amount * weights[owner] / total_weight
                coverage.setdefault(owner, []).append(interval)

    ordered = [owner for _, _, owner in windows if owner in totals]
    amounts = reconcile_fractional_shares(charge.amount_due, [totals[o] for o in ordered], decimals=decimals)
    beneficiaries = []
    with money_calculation_context():
        for owner, amount in zip(ordered, amounts):
            share = 100 * totals[owner] / Fraction(charge.amount_due)
            percentage = quantize_money(Decimal(share.numerator) / Decimal(share.denominator), decimals=4)
            beneficiaries.append(RentBeneficiaryAllocation(owner, amount, percentage, tuple(coverage[owner])))
    return tuple(beneficiaries)


def allocate_rent_charge(
    lease: LeaseRecord, charge: RentChargeCalculation,
    lease_payers: Iterable[LeasePayerRecord], unit_owners: Iterable[UnitOwnerRecord], *,
    rental_settings: Mapping[str, Any], approved_collector_uuid: str | None = None,
) -> RentChargeAllocations:
    """Calculate both sides of one charge made by calculate_rent_charges for the lease.

    Fixed splits are per charge and scale by the days each composition covers.
    Payer validity is half-open. Ownership validity has an inclusive final day.
    A charge without applicable payer splits targets the lease's named tenant.
    The caller resolves that target to a persisted payer before issuing the charge.
    The caller also verifies scope and approval of any common collector supplied here.
    Without an appointment, a sole beneficiary may collect. Multiple beneficiaries
    require individual collection instructions.
    """
    if charge.lease_uuid != lease.public_uuid:
        raise EngineValidationError("Rent charge belongs to another lease")
    if not charge.amount_due:
        return RentChargeAllocations(lease.public_uuid, (), (), None)
    rights = rental_settings.get("beneficiary_rights", OPERATIONAL_OWNERSHIP_TYPES)
    if not isinstance(rights, (list, tuple, set, frozenset)) or not rights or any(
        not isinstance(right, str) or right not in VALID_OWNERSHIP_TYPES for right in rights
    ):
        raise EngineValidationError("Invalid rent beneficiary_rights")
    decimals = currency_minor_units(charge.currency)
    payers = _rent_payers(lease, charge, lease_payers, decimals)
    beneficiaries = _rent_beneficiaries(lease, charge, unit_owners, frozenset(rights), decimals)
    collector = None
    if approved_collector_uuid is not None:
        try:
            collector = str(UUID(approved_collector_uuid))
        except (ValueError, TypeError, AttributeError) as exc:
            raise EngineValidationError("Invalid approved rent collector UUID") from exc
    elif len(beneficiaries) == 1:
        collector = beneficiaries[0].owner.public_uuid
    return RentChargeAllocations(lease.public_uuid, payers, beneficiaries, collector)
