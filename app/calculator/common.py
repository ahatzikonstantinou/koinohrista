"""Κοινές σταθερές και βοηθητικές συναρτήσεις υπολογισμών με Decimal."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import or_, select

from app.models.models import Lease


ZERO = Decimal("0.00")
CENT = Decimal("0.01")
OWNER_SHARE = Decimal("0.30")
TENANT_SHARE = Decimal("0.70")


def _decimal(value) -> Decimal:
    if value is None:
        return ZERO
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _money(value) -> Decimal:
    value = _decimal(value)
    if abs(value) <= CENT:
        return ZERO
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _previous_month(year: int, month: int) -> tuple[int, int]:
    if month == 1:
        return year - 1, 12
    return year, month - 1


def resolve_active_lease_from_list(leases, year: int, month: int):
    """Επιλύει ενεργό μισθωτήριο in-memory από λίστα Lease: επιστρέφει (status, is_first_month, lease)."""
    if not leases:
        return "Κ", False, None
    period_start = date(year, month, 1)
    best = None
    best_key = None
    for lease in leases:
        if lease.start_date <= period_start and (lease.end_date is None or lease.end_date >= period_start):
            key = (lease.start_date, lease.id or 0)
            if best_key is None or key > best_key:
                best = lease
                best_key = key
    if best is None:
        return "Κ", False, None
    is_first_month = best.start_date.year == year and best.start_date.month == month
    return "Α", is_first_month, best


def build_leases_by_apartment(db, apartment_ids=None) -> dict[int, list[Lease]]:
    """Φορτώνει εφάπαξ τα Lease από τη βάση και τα ομαδοποιεί ανά apartment_id."""
    stmt = select(Lease).order_by(Lease.start_date.desc(), Lease.id.desc())
    if apartment_ids is not None:
        ids_list = list(apartment_ids)
        if not ids_list:
            return {}
        stmt = stmt.where(Lease.apartment_id.in_(ids_list))
    leases_by_apt: dict[int, list[Lease]] = {}
    for lease in db.scalars(stmt).all():
        leases_by_apt.setdefault(lease.apartment_id, []).append(lease)
    return leases_by_apt


def get_active_lease(db, apartment_id, year, month):
    """Επιστρέφει (status, is_first_month, lease)."""
    period_start = date(year, month, 1)
    stmt = (
        select(Lease)
        .where(
            Lease.apartment_id == apartment_id,
            Lease.start_date <= period_start,
            or_(Lease.end_date.is_(None), Lease.end_date >= period_start),
        )
        .order_by(Lease.start_date.desc(), Lease.id.desc())
    )
    lease = db.scalars(stmt).first()
    if lease is None:
        return "Κ", False, None
    is_first_month = lease.start_date.year == year and lease.start_date.month == month
    return "Α", is_first_month, lease


def calculate_closed_redistribution(apartments_with_status, shares_attr):
    """Υπολογίζει ανακατανομή κοινοχρήστων 30%/70%."""
    items = list(apartments_with_status)

    def get_apartment(item):
        return item["apartment"] if isinstance(item, dict) else item.apartment

    def get_status(item):
        return item["status"] if isinstance(item, dict) else item.status

    nominal = {}
    closed = ZERO
    open_total = ZERO
    for item in items:
        apartment = get_apartment(item)
        status = get_status(item)
        nominal_share = _decimal(getattr(apartment, shares_attr))
        nominal[apartment.id] = nominal_share
        if status == "Κ":
            closed += nominal_share
        else:
            open_total += nominal_share

    result = {}
    if open_total == ZERO:
        for item in items:
            apartment = get_apartment(item)
            status = get_status(item)
            result[apartment.id] = OWNER_SHARE * nominal[apartment.id] if status == "Κ" else ZERO
        return result

    for item in items:
        apartment = get_apartment(item)
        status = get_status(item)
        nominal_share = nominal[apartment.id]
        if status == "Κ":
            adjusted = OWNER_SHARE * nominal_share
        else:
            adjusted = nominal_share + (TENANT_SHARE * closed * nominal_share / open_total)
        result[apartment.id] = adjusted
    return result


def _bill_amounts(db, building_id, year, month, bill_type, exclude_ids=None):
    return ZERO


def _bill_period(bill) -> tuple[int, int]:
    b_year = getattr(bill, "billing_year", None)
    b_month = getattr(bill, "billing_month", None)
    if b_year and b_month:
        return int(b_year), int(b_month)
    return bill.bill_date.year, bill.bill_date.month


def _resolve_supply_mode(supply) -> str:
    profile = getattr(supply, "allocation_profile", None)
    if profile is not None:
        prof_mode = getattr(profile, "allocation_mode", None)
        if prof_mode in ("fixed_pct", "closed_30_70", "meter_readings"):
            return prof_mode
    raw_mode = getattr(supply, "allocation_mode", None)
    uses_readings = bool(supply.meter_type.uses_readings) if getattr(supply, "meter_type", None) else False
    if raw_mode == "meter_readings" or (uses_readings and raw_mode in (None, "fixed_pct")):
        return "meter_readings"
    if raw_mode in ("fixed_pct", "closed_30_70"):
        return raw_mode
    return "meter_readings" if uses_readings else "fixed_pct"
