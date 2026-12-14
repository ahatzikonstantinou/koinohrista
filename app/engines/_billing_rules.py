"""Validation rules and shared allocation helpers for billing cycles.

Zero framework, database, or repository dependencies.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from app.domain.building import AllocationProfileRecord, ApartmentRecord, BuildingRecord
from app.domain.ledger import ExpenseBillRecord
from app.engines._common import EngineValidationError, to_decimal
from app.engines.allocation_engine import (
    ApartmentAllocationLine,
    ApartmentOccupancy,
    ExpenseAllocationResult,
    allocate_expense,
)

VALID_PAYER_RESPONSIBILITIES: frozenset[str] = frozenset({"tenant", "owner", "shared"})

_GENERAL_PRIMARY_CATEGORIES: frozenset[str] = frozenset({"general", "γενικό", "γενικο"})
_HEATING_CATEGORIES: frozenset[str] = frozenset(
    {
        "heating",
        "oil",
        "πετρέλαιο",
        "πετρελαίου",
        "πετρελαιου",
        "θέρμανση",
        "θερμανση",
        "θέρμανσης",
        "θερμανσης",
    }
)
_ELEVATOR_CATEGORIES: frozenset[str] = frozenset(
    {"elevator", "ανελκυστήρας", "ανελκυστηρας", "ασανσέρ", "ασανσερ"}
)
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
    classification: Literal["monthly_sheet", "specific_bill", "untracked"]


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
    - Monthly-sheet bills (``include_in_monthly_sheet=True``) cannot enable ``track_settlement=True``.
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
    if bill.include_in_monthly_sheet and bill.track_settlement:
        raise EngineValidationError(
            "Monthly-sheet expense bills cannot use per-bill settlement tracking (track_settlement=True)"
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
    classification: Literal["monthly_sheet", "specific_bill", "untracked"] = (
        "monthly_sheet"
        if bill.include_in_monthly_sheet
        else ("specific_bill" if bill.track_settlement else "untracked")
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
    cat = (bill.category or "general").strip().lower()
    prof_code = profile.code.strip().lower() if profile is not None and profile.code else ""
    if cat in _HEATING_CATEGORIES or prof_code in ("heating", "oil"):
        return 2, "heating", "heating"
    if cat in _GENERAL_PRIMARY_CATEGORIES:
        return 0, "general", "general"
    if cat in _ELEVATOR_CATEGORIES or prof_code == "elevator":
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

    cat = (bill.category or "general").strip().lower()
    target_codes = (
        ("heating", "oil")
        if cat in _HEATING_CATEGORIES
        else (("elevator",) if cat in _ELEVATOR_CATEGORIES else ("general",))
    )
    for prof in ordered_profiles:
        if prof.code.strip().lower() in target_codes:
            return prof
    if target_codes == ("general",):
        for prof in ordered_profiles:
            if prof.is_default:
                return prof

    return AllocationProfileRecord(
        organization_id=bill.organization_id,
        building_id=bill.building_id,
        name=target_codes[0],
        code=target_codes[0],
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
