"""Validation rules and shared allocation helpers for billing cycles.

Zero framework, database, or repository dependencies.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from struct import error as StructError
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.countries.rental_policy import validate_time_zone_key
from app.domain.building import AllocationProfileRecord, ApartmentRecord, BuildingRecord
from app.domain.ledger import (
    BENEFICIARY_TYPES,
    COLLECTION_MODES,
    EXPENSE_BILL_SILOS,
    EXPENSE_BILL_STATUSES,
    ExpenseBillRecord,
)
from app.engines._common import EngineValidationError, to_decimal
from app.engines.allocation_engine import (
    ApartmentAllocationLine,
    ApartmentOccupancy,
    ExpenseAllocationResult,
    allocate_expense,
)

VALID_PAYER_RESPONSIBILITIES: frozenset[str] = frozenset({"tenant", "owner", "shared"})

_ZERO_MONEY = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class ExpenseBillValidationResult:
    """Validated period metadata and flags for a single expense bill."""

    bill: ExpenseBillRecord
    reference_date: date
    period_start: date
    period_end: date
    is_future_period: bool
    is_future: bool
    is_reminder_active: bool
    classification: Literal["common_charges", "standalone"]


def validate_period_bounds(year: int, month: int, *, label: str = "billing") -> tuple[date, date]:
    if isinstance(year, bool) or not isinstance(year, int) or year < 1900 or year > 2200:
        raise EngineValidationError(
            f"{label}_year must be an integer between 1900 and 2200, got {year!r}"
        )
    if isinstance(month, bool) or not isinstance(month, int) or month < 1 or month > 12:
        raise EngineValidationError(
            f"{label}_month must be an integer between 1 and 12, got {month!r}"
        )
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def ym_index(year: int, month: int) -> int:
    return year * 12 + (month - 1)


def ym_from_index(idx: int) -> tuple[int, int]:
    return idx // 12, (idx % 12) + 1


def validate_day_of_month(day: int | None, *, field_name: str) -> None:
    if day is None:
        return
    if isinstance(day, bool) or not isinstance(day, int) or day < 1 or day > 31:
        raise EngineValidationError(f"{field_name} must be an integer between 1 and 31, got {day!r}")


def clamped_date(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, monthrange(year, month)[1]))


def resolve_property_time_zone(
    rental_settings: Mapping[str, object], *, tzif_root: Path | None = None,
) -> ZoneInfo:
    """Load the effective property zone from local IANA data or a trusted TZif directory."""
    if "time_zone" not in rental_settings:
        raise EngineValidationError("The effective rental policy must define time_zone")
    try:
        key = validate_time_zone_key(rental_settings["time_zone"])
    except ValueError as exc:
        raise EngineValidationError(str(exc)) from exc

    if tzif_root is None:
        try:
            return ZoneInfo(key)
        except ZoneInfoNotFoundError as exc:
            raise EngineValidationError(
                f"IANA time zone {key!r} is unavailable. Install local IANA data or set PYTHONTZPATH "
                "to an absolute directory containing compiled TZif files."
            ) from exc
        except (OSError, ValueError, EOFError, StructError) as exc:
            raise EngineValidationError(f"Unable to read local data for IANA time zone {key!r}: {exc}") from exc

    if not tzif_root.is_absolute():
        raise EngineValidationError("The local TZif directory must be an absolute path")
    try:
        root = tzif_root.resolve(strict=True)
        zone_file = root.joinpath(*key.split("/")).resolve(strict=True)
        if not zone_file.is_relative_to(root) or not zone_file.is_file():
            raise ValueError("the resolved path must be a file inside the TZif directory")
        with zone_file.open("rb") as source:
            return ZoneInfo.from_file(source, key=key)
    except (OSError, ValueError, RuntimeError, EOFError, StructError) as exc:
        raise EngineValidationError(f"Unable to load IANA time zone {key!r} from {tzif_root}: {exc}") from exc


def property_local_date(timestamp: datetime, zone: ZoneInfo) -> date:
    """Convert an aware UTC timestamp to the property's civil date."""
    if not isinstance(timestamp, datetime) or timestamp.utcoffset() != timedelta(0):
        raise EngineValidationError("timestamp must be an aware UTC datetime")
    return timestamp.astimezone(zone).date()


def adjust_business_date(day: date, calendar: Mapping[str, Any]) -> date:
    """Apply the validated calendar rule using ISO weekdays and local holiday dates."""
    adjustment = calendar["adjustment"]
    if adjustment == "none":
        return day
    step = timedelta(days=1 if adjustment == "following" else -1)
    weekdays = calendar["working_weekdays"]
    holidays = frozenset(calendar["holidays"])
    try:
        while day.isoweekday() not in weekdays or day in holidays:
            day += step
    except OverflowError as exc:
        raise EngineValidationError("No business date within the supported date range") from exc
    return day


def validate_expense_bill(
    bill: ExpenseBillRecord,
    reference_date: date | None = None,
) -> ExpenseBillValidationResult:
    """Validate an expense bill including future-expense ``bill_date`` and ``reminder_start_date`` rules.

    - Future period ``(billing_year, billing_month) > (ref.year, ref.month)`` permits ``bill_date is None``;
      current or past periods require ``bill_date is not None``.
    - ``due_date`` (when present) must not precede ``bill_date`` (when present).
    - ``reminder_start_date`` (when present) must be ``<= period_end``, ``<= due_date`` (if set),
      and ``>= bill_date`` (if set).
    - Ownership-silo bills must use ``collection_mode='standalone'``; ``common_charges`` bills
      must target ``beneficiary_type='building'``.
    """
    ref = date.today() if reference_date is None else reference_date
    if isinstance(ref, datetime) or not isinstance(ref, date):
        raise EngineValidationError(f"reference_date must be a date, got {type(ref).__name__}")
    if not isinstance(bill.title, str) or not bill.title.strip():
        raise EngineValidationError("Expense bill title must not be empty")

    period_start, period_end = validate_period_bounds(
        bill.billing_year, bill.billing_month, label="billing"
    )
    if bill.payer_responsibility not in VALID_PAYER_RESPONSIBILITIES:
        raise EngineValidationError(
            f"Unsupported payer_responsibility {bill.payer_responsibility!r}; "
            f"expected one of {sorted(VALID_PAYER_RESPONSIBILITIES)}"
        )
    if bill.collection_mode not in COLLECTION_MODES:
        raise EngineValidationError(
            f"Unsupported collection_mode {bill.collection_mode!r}; expected one of {sorted(COLLECTION_MODES)}"
        )
    if bill.status not in EXPENSE_BILL_STATUSES:
        raise EngineValidationError(
            f"Unsupported status {bill.status!r}; expected one of {sorted(EXPENSE_BILL_STATUSES)}"
        )
    if bill.silo not in EXPENSE_BILL_SILOS:
        raise EngineValidationError(
            f"Unsupported silo {bill.silo!r}; expected one of {sorted(EXPENSE_BILL_SILOS)}"
        )
    if bill.beneficiary_type not in BENEFICIARY_TYPES:
        raise EngineValidationError(
            f"Unsupported beneficiary_type {bill.beneficiary_type!r}; expected one of {sorted(BENEFICIARY_TYPES)}"
        )
    if bill.silo == "ownership" and bill.collection_mode != "standalone":
        raise EngineValidationError(
            "Ownership-silo expense bills must use collection_mode='standalone'"
        )
    if bill.collection_mode == "common_charges" and bill.beneficiary_type != "building":
        raise EngineValidationError(
            "common_charges expense bills must target beneficiary_type='building'"
        )

    if to_decimal(bill.amount_base, field_name="amount_base") < 0:
        raise EngineValidationError(f"amount_base must be non-negative, got {bill.amount_base}")
    if to_decimal(bill.exchange_rate_to_base, field_name="exchange_rate_to_base") <= 0:
        raise EngineValidationError(
            f"exchange_rate_to_base must be positive, got {bill.exchange_rate_to_base}"
        )
    if bill.amount_original is not None and to_decimal(bill.amount_original, field_name="amount_original") < 0:
        raise EngineValidationError(f"amount_original must be non-negative, got {bill.amount_original}")

    is_future_period = (bill.billing_year, bill.billing_month) > (ref.year, ref.month)
    if not is_future_period and bill.bill_date is None:
        raise EngineValidationError(
            f"bill_date is required for current/past period {bill.billing_year:04d}-{bill.billing_month:02d}"
        )

    if bill.due_date is not None and bill.bill_date is not None and bill.due_date < bill.bill_date:
        raise EngineValidationError(
            f"due_date ({bill.due_date}) cannot be earlier than bill_date ({bill.bill_date})"
        )

    if bill.reminder_start_date is not None:
        if bill.reminder_start_date > period_end:
            raise EngineValidationError(
                f"reminder_start_date ({bill.reminder_start_date}) cannot exceed period end ({period_end})"
            )
        if bill.due_date is not None and bill.reminder_start_date > bill.due_date:
            raise EngineValidationError(
                f"reminder_start_date ({bill.reminder_start_date}) cannot exceed due_date ({bill.due_date})"
            )
        if bill.bill_date is not None and bill.reminder_start_date < bill.bill_date:
            raise EngineValidationError(
                f"reminder_start_date ({bill.reminder_start_date}) cannot precede bill_date ({bill.bill_date})"
            )

    is_future = is_future_period or (bill.bill_date is not None and bill.bill_date > ref)
    is_reminder_active = bill.reminder_start_date is not None and bill.reminder_start_date <= ref
    classification: Literal["common_charges", "standalone"] = (
        "common_charges" if bill.collection_mode == "common_charges" else "standalone"
    )
    return ExpenseBillValidationResult(
        bill=bill,
        reference_date=ref,
        period_start=period_start,
        period_end=period_end,
        is_future_period=is_future_period,
        is_future=is_future,
        is_reminder_active=is_reminder_active,
        classification=classification,
    )


def validate_building_and_apartments(
    building: BuildingRecord,
    apartments: Sequence[ApartmentRecord],
) -> set[int]:
    if building.id is None:
        raise EngineValidationError("Building must have a non-None id")
    if not apartments:
        raise EngineValidationError("apartments must not be empty")
    apt_ids: set[int] = set()
    for apt in apartments:
        if apt.id is None:
            raise EngineValidationError(f"Apartment '{apt.name}' must have a non-None id")
        if apt.building_id != building.id or apt.organization_id != building.organization_id:
            raise EngineValidationError(
                f"Apartment '{apt.name}' ({apt.id}) does not belong to building {building.id}"
            )
        if apt.id in apt_ids:
            raise EngineValidationError(f"Duplicate apartment id {apt.id}")
        apt_ids.add(apt.id)
    return apt_ids


def index_profiles(
    profiles: Mapping[int, AllocationProfileRecord] | Sequence[AllocationProfileRecord] | None,
) -> tuple[dict[int, AllocationProfileRecord], tuple[AllocationProfileRecord, ...]]:
    if profiles is None:
        return {}, ()
    if isinstance(profiles, Mapping):
        return dict(profiles), tuple(profiles.values())
    by_id: dict[int, AllocationProfileRecord] = {}
    ordered = tuple(profiles)
    for prof in ordered:
        if prof.id is not None:
            by_id[prof.id] = prof
    return by_id, ordered


def classify_bill_group(
    bill: ExpenseBillRecord,
    profile: AllocationProfileRecord | None,
) -> tuple[int, Literal["general", "heating"], str]:
    del bill
    prof_code = profile.code.strip().lower() if profile is not None and profile.code else ""
    if prof_code in ("heating", "oil"):
        return 2, "heating", "heating"
    if prof_code == "general":
        return 0, "general", "general"
    if prof_code == "elevator":
        return 1, "general", "elevator"
    return 1, "general", "general"


def resolve_bill_profile(
    bill: ExpenseBillRecord,
    profiles_by_id: Mapping[int, AllocationProfileRecord],
    ordered_profiles: Sequence[AllocationProfileRecord],
    *,
    default_method: str,
    default_closed_pct: Decimal,
) -> AllocationProfileRecord:
    if bill.allocation_profile_id is not None:
        resolved = profiles_by_id.get(bill.allocation_profile_id)
        if resolved is None:
            raise EngineValidationError(
                f"Unknown allocation_profile_id {bill.allocation_profile_id} for bill '{bill.title}'"
            )
        return resolved

    for prof in ordered_profiles:
        if prof.is_default:
            return prof
    for prof in ordered_profiles:
        if prof.code.strip().lower() == "general":
            return prof

    return AllocationProfileRecord(
        organization_id=bill.organization_id,
        building_id=bill.building_id,
        name="general",
        code="general",
        allocation_method=default_method,
        closed_unit_owner_pct=default_closed_pct,
    )


def allocate_single_bill(
    bill: ExpenseBillRecord,
    apartments: Sequence[ApartmentRecord],
    occupancies: Mapping[int, ApartmentOccupancy],
    apt_ids: set[int],
    profiles_by_id: Mapping[int, AllocationProfileRecord],
    ordered_profiles: Sequence[AllocationProfileRecord],
    *,
    default_method: str,
    default_closed_pct: Decimal,
) -> tuple[ExpenseAllocationResult, Literal["general", "heating"]]:
    if bill.apartment_id is not None:
        if bill.apartment_id not in apt_ids:
            raise EngineValidationError(
                f"Bill '{bill.title}' targets unknown apartment_id {bill.apartment_id}"
            )
        resolved_profile = (
            profiles_by_id.get(bill.allocation_profile_id)
            if bill.allocation_profile_id is not None
            else None
        )
        _, display_group, _ = classify_bill_group(bill, resolved_profile)
        raw_alloc = allocate_expense(
            bill.amount_base,
            apartments,
            occupancies,
            allocation_method="per_mill",
            custom_weights={bill.apartment_id: Decimal("1")},
            apply_closed_unit_rule=False,
        )
    else:
        resolved_profile = resolve_bill_profile(
            bill,
            profiles_by_id,
            ordered_profiles,
            default_method=default_method,
            default_closed_pct=default_closed_pct,
        )
        _, display_group, _ = classify_bill_group(bill, resolved_profile)
        apply_closed = None if bill.payer_responsibility != "owner" else False
        raw_alloc = allocate_expense(
            bill.amount_base,
            apartments,
            occupancies,
            profile=resolved_profile,
            apply_closed_unit_rule=apply_closed,
        )

    if bill.payer_responsibility == "owner":
        reassigned_lines = tuple(
            ApartmentAllocationLine(
                apartment_id=line.apartment_id,
                apartment_name=line.apartment_name,
                display_name=line.display_name,
                status=line.status,
                nominal_weight=line.nominal_weight,
                adjusted_weight=line.adjusted_weight,
                effective_share_pct=line.effective_share_pct,
                total_charge=line.total_charge,
                tenant_charge=_ZERO_MONEY,
                owner_charge=line.total_charge,
            )
            for line in raw_alloc.lines
        )
        raw_alloc = ExpenseAllocationResult(
            allocation_method=raw_alloc.allocation_method,
            total_amount=raw_alloc.total_amount,
            total_allocated=raw_alloc.total_allocated,
            total_tenant_charge=_ZERO_MONEY,
            total_owner_charge=raw_alloc.total_allocated,
            closed_unit_owner_pct=raw_alloc.closed_unit_owner_pct,
            closed_unit_rule_applied=False,
            lines=reassigned_lines,
        )

    return raw_alloc, display_group
