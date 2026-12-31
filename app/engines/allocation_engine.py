"""Pure stateless expense allocation, occupancy resolution, and submeter engine.

Implements:
- Occupancy resolution (`Α` open / `Κ` closed, `is_first_month`, display name) per §2.1.3.
- Expense allocation (`per_mill` with 30%/70% closed-unit redistribution, `per_occupant`,
  `per_sqm`, `per_sqft`, `equal`) with exact cent reconciliation via Hamilton's
  largest-remainder method and `tenant_charge` vs `owner_charge` separation (§2.3).
- Natural gas submeter allocation (`Έναντι` vs `Εκκαθαριστικός` hour deltas, §2.7).

Zero framework, database, or repository dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal

from app.domain.building import (
    AllocationProfileRecord,
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
)
from app.engines._common import (
    EngineValidationError,
    allocate_with_largest_remainder,
    currency_minor_units,
    quantize_money,
    to_decimal,
)

OCCUPANCY_OPEN = "Α"
OCCUPANCY_CLOSED = "Κ"
DEFAULT_CLOSED_LABEL = "(κλειστό)"
DEFAULT_CLOSED_UNIT_OWNER_PCT = Decimal("30.00")
SQM_TO_SQFT = Decimal("10.7639104167")

SUPPORTED_ALLOCATION_METHODS: frozenset[str] = frozenset(
    {"per_mill", "per_occupant", "per_sqm", "per_sqft", "equal"}
)

_BILL_TYPE_ALIASES: dict[str, Literal["initial", "estimate", "settlement"]] = {
    "αρχική": "initial",
    "αρχικη": "initial",
    "initial": "initial",
    "baseline": "initial",
    "έναντι": "estimate",
    "εναντι": "estimate",
    "enanti": "estimate",
    "estimate": "estimate",
    "εκκαθαριστικός": "settlement",
    "εκκαθαριστικος": "settlement",
    "ekkatharistikos": "settlement",
    "settlement": "settlement",
}

_ZERO_MONEY = Decimal("0.00")
_ZERO_PCT = Decimal("0.0000")
_HUNDRED = Decimal("100")


@dataclass(frozen=True, slots=True)
class ApartmentOccupancy:
    """Resolved occupancy state for a single apartment in a billing period."""

    apartment_id: int
    apartment_name: str
    display_name: str
    status: str  # "Α" (open) or "Κ" (closed)
    occupancy_status: Literal["occupied", "vacant", "owner_occupied"]
    reference_date: date
    occupancy_period: ApartmentOccupancyPeriodRecord | None
    occupant_display_name: str | None
    is_owner_occupied: bool
    is_first_month: bool

    @property
    def is_open(self) -> bool:
        return self.status == OCCUPANCY_OPEN

    @property
    def is_closed(self) -> bool:
        return self.status == OCCUPANCY_CLOSED


@dataclass(frozen=True, slots=True)
class ApartmentAllocationLine:
    """Per-apartment result of allocating a single expense."""

    apartment_id: int
    apartment_name: str
    display_name: str
    status: str
    nominal_weight: Decimal
    adjusted_weight: Decimal
    effective_share_pct: Decimal
    total_charge: Decimal
    tenant_charge: Decimal
    owner_charge: Decimal


@dataclass(frozen=True, slots=True)
class ExpenseAllocationResult:
    """Aggregated result of allocating an expense across building apartments."""

    allocation_method: str
    total_amount: Decimal
    total_allocated: Decimal
    total_tenant_charge: Decimal
    total_owner_charge: Decimal
    closed_unit_owner_pct: Decimal
    closed_unit_rule_applied: bool
    lines: tuple[ApartmentAllocationLine, ...]

    def by_apartment(self) -> dict[int, ApartmentAllocationLine]:
        """Return allocation lines indexed by apartment_id."""
        return {line.apartment_id: line for line in self.lines}


@dataclass(frozen=True, slots=True)
class MeterReplacement:
    """Metadata for a broken/replaced meter on a unit during a reading interval.

    ``old_final_reading`` is the last reading of the old meter before removal
    (defaults to the previous recorded reading if ``None``).
    ``new_initial_reading`` is the starting reading of the replacement meter
    (defaults to ``0``).
    """

    old_final_reading: Decimal | None = None
    new_initial_reading: Decimal = Decimal("0")


@dataclass(frozen=True, slots=True)
class MeteredUtilityReading:
    """Single chronological metered-utility bill & cumulative submeter reading."""

    bill_date: date
    bill_type: str  # "Έναντι" / "estimate" or "Εκκαθαριστικός" / "settlement"
    amount: Decimal
    readings_by_unit: Mapping[str, Decimal]
    reading_id: str | int | None = None
    replacements_by_unit: Mapping[str, MeterReplacement] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MeteredUtilityAllocationResult:
    """Computed consumption deltas, percentages, and reconciled charges for one bill."""

    bill_date: date
    bill_type: str
    normalized_bill_type: Literal["initial", "estimate", "settlement"]
    reference_bill_date: date | None
    amount: Decimal
    deltas_by_unit: Mapping[str, Decimal]
    total_delta: Decimal
    shares_pct_by_unit: Mapping[str, Decimal]
    charges_by_unit: Mapping[str, Decimal]
    reading_id: str | int | None = None
    replaced_units: tuple[str, ...] = ()
    rolled_over_units: tuple[str, ...] = ()


def _validate_period(year: int, month: int) -> date:
    if isinstance(year, bool) or not isinstance(year, int):
        raise EngineValidationError(f"year must be an integer, got {year!r}")
    if isinstance(month, bool) or not isinstance(month, int):
        raise EngineValidationError(f"month must be an integer, got {month!r}")
    try:
        return date(year, month, 1)
    except ValueError as exc:
        raise EngineValidationError(f"Invalid billing period: year={year}, month={month}") from exc


def resolve_apartment_occupancy(
    apartments: Sequence[ApartmentRecord],
    occupancy_periods: Sequence[ApartmentOccupancyPeriodRecord],
    year: int,
    month: int,
    *,
    closed_label: str = DEFAULT_CLOSED_LABEL,
) -> dict[int, ApartmentOccupancy]:
    """Determine open (`Α`) / closed (`Κ`) status per apartment from building-silo occupancy periods (§10.1).

    Uses reference date ``D_ref = date(year, month, 1)``.
    For each apartment, picks the occupancy period matching
    ``valid_from <= D_ref`` and ``(valid_to is None or valid_to >= D_ref)``.
    If multiple periods match, picks the one with the latest ``valid_from``
    (breaking ties by highest period ``id`` then later input position).
    ``occupied`` and ``owner_occupied`` resolve to ``OCCUPANCY_OPEN`` (`Α`);
    ``vacant`` or the absence of an active period resolves to ``OCCUPANCY_CLOSED`` (`Κ`).
    """
    ref_date = _validate_period(year, month)

    periods_by_apt: dict[int, list[tuple[int, ApartmentOccupancyPeriodRecord]]] = {}
    for idx, period in enumerate(occupancy_periods):
        if period.is_active_on(ref_date):
            periods_by_apt.setdefault(period.apartment_id, []).append((idx, period))

    result: dict[int, ApartmentOccupancy] = {}
    for apt in apartments:
        if apt.id is None:
            raise EngineValidationError(
                f"Apartment '{apt.name}' must have a non-None id for occupancy resolution"
            )
        if apt.id in result:
            raise EngineValidationError(f"Duplicate apartment id {apt.id} in apartments sequence")

        candidates = periods_by_apt.get(apt.id, [])
        active_period = (
            max(
                candidates,
                key=lambda item: (item[1].valid_from, item[1].id or 0, item[0]),
            )[1]
            if candidates
            else None
        )

        if active_period is not None and active_period.status in ("occupied", "owner_occupied"):
            is_owner_occ = active_period.status == "owner_occupied"
            is_first_month = (
                active_period.valid_from.year == year
                and active_period.valid_from.month == month
                and active_period.valid_to is None
                and not is_owner_occ
            )
            occ_status: Literal["occupied", "vacant", "owner_occupied"] = (
                "owner_occupied" if is_owner_occ else "occupied"
            )
            result[apt.id] = ApartmentOccupancy(
                apartment_id=apt.id,
                apartment_name=apt.name,
                display_name=apt.name,
                status=OCCUPANCY_OPEN,
                occupancy_status=occ_status,
                reference_date=ref_date,
                occupancy_period=active_period,
                occupant_display_name=active_period.occupant_display_name,
                is_owner_occupied=is_owner_occ,
                is_first_month=is_first_month,
            )
        else:
            display = f"{apt.name} {closed_label}".strip() if closed_label else apt.name
            result[apt.id] = ApartmentOccupancy(
                apartment_id=apt.id,
                apartment_name=apt.name,
                display_name=display,
                status=OCCUPANCY_CLOSED,
                occupancy_status="vacant",
                reference_date=ref_date,
                occupancy_period=active_period,
                occupant_display_name=None,
                is_owner_occupied=False,
                is_first_month=False,
            )

    return result


def _extract_nominal_weights(
    apartments: Sequence[ApartmentRecord],
    occupancies: Mapping[int, ApartmentOccupancy],
    method: str,
    profile: AllocationProfileRecord | None,
    custom_weights: Mapping[int, Decimal | int | str | float] | None,
) -> dict[int, Decimal]:
    if custom_weights is not None:
        weights: dict[int, Decimal] = {}
        for apt in apartments:
            assert apt.id is not None
            raw = custom_weights.get(apt.id, Decimal("0"))
            val = to_decimal(raw, field_name=f"custom_weights[{apt.id}]")
            if val < 0:
                raise EngineValidationError(
                    f"Custom weight for apartment {apt.id} must be non-negative"
                )
            weights[apt.id] = val
        return weights

    if method == "per_mill":
        if profile is None:
            raise EngineValidationError(
                "per_mill allocation requires an explicit allocation profile"
            )
        if not profile.shares:
            raise EngineValidationError(
                f"Allocation profile '{profile.name}' has no apartment shares"
            )

        share_map: dict[int, Decimal] = {}
        for share in profile.shares:
            if share.apartment_id in share_map:
                raise EngineValidationError(
                    f"Duplicate apartment_id {share.apartment_id} in allocation profile shares"
                )
            val = to_decimal(
                share.share_value,
                field_name=f"share[{share.apartment_id}]",
            )
            if val < 0:
                raise EngineValidationError(
                    f"Profile share for apartment {share.apartment_id} must be non-negative"
                )
            share_map[share.apartment_id] = val

        weights: dict[int, Decimal] = {}
        for apt in apartments:
            assert apt.id is not None
            if apt.is_active and apt.id not in share_map:
                raise EngineValidationError(
                    f"Allocation profile '{profile.name}' is missing a share "
                    f"for active apartment {apt.id}"
                )
            weights[apt.id] = (
                share_map.get(apt.id, Decimal("0")) if apt.is_active else Decimal("0")
            )
        return weights

    if method == "per_occupant":
        weights = {}
        for apt in apartments:
            assert apt.id is not None
            if apt.occupant_count < 0:
                raise EngineValidationError(
                    f"occupant_count for apartment {apt.id} must be non-negative"
                )
            occ = occupancies[apt.id]
            weights[apt.id] = Decimal(apt.occupant_count) if occ.is_open else Decimal("0")
        return weights

    if method == "per_sqm":
        weights = {}
        for apt in apartments:
            assert apt.id is not None
            val = to_decimal(apt.sqm, field_name=f"sqm[{apt.id}]") if apt.sqm is not None else Decimal("0")
            if val < 0:
                raise EngineValidationError(f"sqm for apartment {apt.id} must be non-negative")
            weights[apt.id] = val
        return weights

    if method == "per_sqft":
        weights = {}
        for apt in apartments:
            assert apt.id is not None
            if "sqft" in apt.property_identifiers and apt.property_identifiers["sqft"] is not None:
                val = to_decimal(apt.property_identifiers["sqft"], field_name=f"sqft[{apt.id}]")
            elif apt.sqm is not None:
                val = to_decimal(apt.sqm, field_name=f"sqm[{apt.id}]") * SQM_TO_SQFT
            else:
                val = Decimal("0")
            if val < 0:
                raise EngineValidationError(f"sqft for apartment {apt.id} must be non-negative")
            weights[apt.id] = val
        return weights

    if method == "equal":
        return {apt.id: Decimal("1") for apt in apartments if apt.id is not None}

    raise EngineValidationError(f"Unsupported allocation_method: {method!r}")


def allocate_expense(
    total_amount: Decimal | int | str | float,
    apartments: Sequence[ApartmentRecord],
    occupancies: Mapping[int, ApartmentOccupancy],
    *,
    profile: AllocationProfileRecord | None = None,
    allocation_method: str | None = None,
    closed_unit_owner_pct: Decimal | int | str | float | None = None,
    custom_weights: Mapping[int, Decimal | int | str | float] | None = None,
    apply_closed_unit_rule: bool | None = None,
) -> ExpenseAllocationResult:
    """Allocate an expense across apartments with exact cent reconciliation.

    Supports ``per_mill`` (with closed-unit 30%/70% redistribution based on
    ``closed_unit_owner_pct``), ``per_occupant``, ``per_sqm``, ``per_sqft``, and ``equal``.
    Splits each apartment's charge into ``tenant_charge`` (when open `Α`) or
    ``owner_charge`` (when closed `Κ`).
    """
    if not apartments:
        raise EngineValidationError("apartments must not be empty")

    seen_ids: set[int] = set()
    for apt in apartments:
        if apt.id is None:
            raise EngineValidationError(
                f"Apartment '{apt.name}' must have a non-None id for expense allocation"
            )
        if apt.id in seen_ids:
            raise EngineValidationError(f"Duplicate apartment id {apt.id} in apartments sequence")
        if apt.id not in occupancies:
            raise EngineValidationError(f"Missing occupancy entry for apartment id {apt.id}")
        seen_ids.add(apt.id)

    method = allocation_method or (profile.allocation_method if profile is not None else "per_mill")
    if method not in SUPPORTED_ALLOCATION_METHODS:
        raise EngineValidationError(
            f"Unsupported allocation_method {method!r}; expected one of {sorted(SUPPORTED_ALLOCATION_METHODS)}"
        )

    if closed_unit_owner_pct is not None:
        owner_pct = to_decimal(closed_unit_owner_pct, field_name="closed_unit_owner_pct")
    elif profile is not None:
        owner_pct = to_decimal(profile.closed_unit_owner_pct, field_name="closed_unit_owner_pct")
    else:
        owner_pct = DEFAULT_CLOSED_UNIT_OWNER_PCT

    if owner_pct < 0 or owner_pct > _HUNDRED:
        raise EngineValidationError(
            f"closed_unit_owner_pct must be between 0 and 100, got {owner_pct}"
        )

    use_closed_rule = (method == "per_mill") if apply_closed_unit_rule is None else bool(apply_closed_unit_rule)
    total_q = quantize_money(total_amount, decimals=2)

    nominal_weights = _extract_nominal_weights(
        apartments, occupancies, method, profile, custom_weights
    )

    s_closed = sum(
        (nominal_weights[apt.id] for apt in apartments if apt.id is not None and occupancies[apt.id].is_closed),
        Decimal("0"),
    )
    s_open = sum(
        (nominal_weights[apt.id] for apt in apartments if apt.id is not None and occupancies[apt.id].is_open),
        Decimal("0"),
    )

    adjusted_weights: dict[int, Decimal] = {}
    rule_actually_applied = use_closed_rule and s_closed > 0 and s_open > 0

    if rule_actually_applied:
        owner_ratio = owner_pct / _HUNDRED
        redistribute_pool = (Decimal("1") - owner_ratio) * s_closed
        for apt in apartments:
            assert apt.id is not None
            w = nominal_weights[apt.id]
            if w <= 0:
                adjusted_weights[apt.id] = Decimal("0")
            elif occupancies[apt.id].is_closed:
                adjusted_weights[apt.id] = owner_ratio * w
            else:
                adjusted_weights[apt.id] = w + (redistribute_pool * w / s_open)
    else:
        for apt in apartments:
            assert apt.id is not None
            adjusted_weights[apt.id] = nominal_weights[apt.id]

    charges_by_apt = allocate_with_largest_remainder(total_q, adjusted_weights, decimals=2)
    total_adjusted = sum(adjusted_weights.values(), Decimal("0"))

    lines: list[ApartmentAllocationLine] = []
    total_tenant = _ZERO_MONEY
    total_owner = _ZERO_MONEY

    for apt in apartments:
        assert apt.id is not None
        occ = occupancies[apt.id]
        adj_w = adjusted_weights[apt.id]
        share_pct = (
            quantize_money((adj_w / total_adjusted) * _HUNDRED, decimals=4)
            if total_adjusted > 0
            else _ZERO_PCT
        )
        charge = charges_by_apt[apt.id]
        if occ.is_open:
            tenant_charge = charge
            owner_charge = _ZERO_MONEY
        else:
            tenant_charge = _ZERO_MONEY
            owner_charge = charge

        total_tenant += tenant_charge
        total_owner += owner_charge

        lines.append(
            ApartmentAllocationLine(
                apartment_id=apt.id,
                apartment_name=apt.name,
                display_name=occ.display_name,
                status=occ.status,
                nominal_weight=quantize_money(nominal_weights[apt.id], decimals=4),
                adjusted_weight=quantize_money(adj_w, decimals=4),
                effective_share_pct=share_pct,
                total_charge=charge,
                tenant_charge=tenant_charge,
                owner_charge=owner_charge,
            )
        )

    return ExpenseAllocationResult(
        allocation_method=method,
        total_amount=total_q,
        total_allocated=quantize_money(total_tenant + total_owner, decimals=2),
        total_tenant_charge=quantize_money(total_tenant, decimals=2),
        total_owner_charge=quantize_money(total_owner, decimals=2),
        closed_unit_owner_pct=quantize_money(owner_pct, decimals=2),
        closed_unit_rule_applied=rule_actually_applied,
        lines=tuple(lines),
    )


def _normalize_meter_bill_type(bill_type: str) -> Literal["initial", "estimate", "settlement"]:
    if not isinstance(bill_type, str) or not bill_type.strip():
        raise EngineValidationError(f"Invalid metered utility bill_type: {bill_type!r}")
    normalized = _BILL_TYPE_ALIASES.get(bill_type.strip().lower())
    if normalized is None:
        raise EngineValidationError(
            f"Unsupported metered utility bill_type {bill_type!r}; "
            "expected 'Αρχική'/'initial', 'Έναντι'/'estimate' or 'Εκκαθαριστικός'/'settlement'"
        )
    return normalized


def allocate_metered_utility(
    readings: Sequence[MeteredUtilityReading],
    *,
    zero_consumption_fallback: Literal["zero", "equal", "error"] = "zero",
    rollover_max_by_unit: Mapping[str, Decimal | int | str | float | None] | None = None,
    currency: str | None = None,
) -> tuple[MeteredUtilityAllocationResult, ...]:
    """Allocate metered-utility bills (gas, water, electricity, heating) using submeter readings (§2.7, §9.3).

    Readings are processed chronologically by ``bill_date`` (stable tie-break by input order):
    - Reading 0 (initial reference reading): must have zero amount; deltas, shares, and charges are zero.
    - ``Αρχική`` (``initial``): allowed only as reading 0.
    - ``Έναντι`` (``estimate``): delta relative to immediately preceding reading ``k - 1``.
    - ``Εκκαθαριστικός`` (``settlement``): delta relative to the most recent prior
      ``Εκκαθαριστικός`` reading ``j < k`` (or reading 0 if none exists).
    - Continuity is checked per physical meter before choosing the reference base:
      - Rollover wrap-around (when ``rollover_max_by_unit[unit]`` is configured) computes
        ``rollover_max - previous + current`` (e.g. ``9998 -> 5`` with limit ``10000`` = ``7``).
      - Meter replacements (``replacements_by_unit``) seamlessly bridge broken-meter resets
        (and optional old-meter rollover when ``rollover_max`` is configured) across both
        ``estimate`` and ``settlement`` bills via monotonic cumulative offsets.
    - Charges are reconciled to the exact currency minor unit via ``allocate_with_largest_remainder``.
    """
    if not readings:
        return ()

    if zero_consumption_fallback not in ("zero", "equal", "error"):
        raise EngineValidationError(
            f"Unsupported zero_consumption_fallback: {zero_consumption_fallback!r}"
        )

    money_decimals = currency_minor_units(currency) if currency is not None else 2
    zero_money = quantize_money(0, decimals=money_decimals)

    ordered = [r for _, r in sorted(enumerate(readings), key=lambda pair: (pair[1].bill_date, pair[0]))]

    unit_keys = tuple(ordered[0].readings_by_unit.keys())
    if not unit_keys:
        raise EngineValidationError("Metered utility readings must include at least one unit")
    expected_key_set = set(unit_keys)

    rollover_limits: dict[str, Decimal | None] = {u: None for u in unit_keys}
    if rollover_max_by_unit is not None:
        unknown_rollover = set(rollover_max_by_unit.keys()) - expected_key_set
        if unknown_rollover:
            raise EngineValidationError(
                f"rollover_max_by_unit contains unknown units: {sorted(unknown_rollover)}"
            )
        for unit, raw_limit in rollover_max_by_unit.items():
            if raw_limit is None:
                continue
            limit = to_decimal(raw_limit, field_name=f"rollover_max_by_unit[{unit}]")
            if limit <= 0:
                raise EngineValidationError(
                    f"rollover_max for unit '{unit}' must be positive, got {limit}"
                )
            rollover_limits[unit] = limit

    parsed_meters: list[dict[str, Decimal]] = []
    normalized_types: list[Literal["initial", "estimate", "settlement"]] = []

    for idx, rec in enumerate(ordered):
        if set(rec.readings_by_unit.keys()) != expected_key_set:
            raise EngineValidationError(
                f"Reading at index {idx} ({rec.bill_date}) has mismatched unit keys"
            )
        unknown_repl = set(rec.replacements_by_unit.keys()) - expected_key_set
        if unknown_repl:
            raise EngineValidationError(
                f"Reading at index {idx} ({rec.bill_date}) has replacement entries for unknown units: "
                f"{sorted(unknown_repl)}"
            )
        if idx == 0 and rec.replacements_by_unit:
            raise EngineValidationError(
                "Meter replacement cannot be specified on the initial baseline reading"
            )
        norm_type = _normalize_meter_bill_type(rec.bill_type)
        if idx > 0 and norm_type == "initial":
            raise EngineValidationError(
                f"Initial baseline reading on {rec.bill_date} can only be the first chronological reading"
            )
        normalized_types.append(norm_type)

        meters: dict[str, Decimal] = {}
        for unit in unit_keys:
            val = to_decimal(rec.readings_by_unit[unit], field_name=f"readings[{idx}][{unit}]")
            if val < 0:
                raise EngineValidationError(
                    f"Submeter reading for unit '{unit}' at {rec.bill_date} must be non-negative"
                )
            limit = rollover_limits[unit]
            if limit is not None and val > limit:
                raise EngineValidationError(
                    f"Submeter reading ({val}) for unit '{unit}' at {rec.bill_date} "
                    f"exceeds rollover_max ({limit})"
                )
            meters[unit] = val
        parsed_meters.append(meters)

    results: list[MeteredUtilityAllocationResult] = []
    last_settlement_idx: int | None = None
    cumulative_offsets: dict[str, Decimal] = {u: Decimal("0") for u in unit_keys}
    effective_meters: list[dict[str, Decimal]] = []

    for idx, rec in enumerate(ordered):
        norm_type = normalized_types[idx]
        amount_q = quantize_money(rec.amount, decimals=money_decimals)

        if idx == 0:
            if amount_q != 0:
                raise EngineValidationError(
                    f"Initial baseline reading on {rec.bill_date} must have zero amount, got {amount_q}; "
                    "cannot allocate a bill without a baseline reading"
                )
            effective_meters.append(dict(parsed_meters[0]))
            results.append(
                MeteredUtilityAllocationResult(
                    bill_date=rec.bill_date,
                    bill_type=rec.bill_type,
                    normalized_bill_type=norm_type,
                    reference_bill_date=None,
                    amount=amount_q,
                    deltas_by_unit={u: Decimal("0") for u in unit_keys},
                    total_delta=Decimal("0"),
                    shares_pct_by_unit={u: _ZERO_PCT for u in unit_keys},
                    charges_by_unit={u: zero_money for u in unit_keys},
                    reading_id=rec.reading_id,
                    replaced_units=(),
                    rolled_over_units=(),
                )
            )
            if norm_type == "settlement":
                last_settlement_idx = 0
            continue

        replaced_units: list[str] = []
        rolled_over_units: list[str] = []
        for unit in unit_keys:
            prev_raw = parsed_meters[idx - 1][unit]
            cur_raw = parsed_meters[idx][unit]
            limit = rollover_limits[unit]

            if unit in rec.replacements_by_unit:
                repl = rec.replacements_by_unit[unit]
                new_init = to_decimal(
                    repl.new_initial_reading,
                    field_name=f"replacements[{idx}][{unit}].new_initial_reading",
                )
                if new_init < 0:
                    raise EngineValidationError(
                        f"new_initial_reading for unit '{unit}' on {rec.bill_date} must be non-negative"
                    )
                if cur_raw < new_init:
                    raise EngineValidationError(
                        f"New meter reading ({cur_raw}) cannot be less than new_initial_reading "
                        f"({new_init}) for unit '{unit}' on {rec.bill_date}"
                    )
                if repl.old_final_reading is not None:
                    old_final = to_decimal(
                        repl.old_final_reading,
                        field_name=f"replacements[{idx}][{unit}].old_final_reading",
                    )
                    if old_final < 0:
                        raise EngineValidationError(
                            f"old_final_reading for unit '{unit}' on {rec.bill_date} must be non-negative"
                        )
                    if limit is not None and old_final > limit:
                        raise EngineValidationError(
                            f"old_final_reading ({old_final}) exceeds rollover_max ({limit}) "
                            f"for unit '{unit}' on {rec.bill_date}"
                        )
                    if old_final < prev_raw:
                        if limit is None:
                            raise EngineValidationError(
                                f"old_final_reading ({old_final}) cannot be less than previous reading "
                                f"({prev_raw}) for unit '{unit}' on {rec.bill_date}"
                            )
                        cumulative_offsets[unit] += limit
                        rolled_over_units.append(unit)
                else:
                    old_final = prev_raw
                cumulative_offsets[unit] += old_final - new_init
                replaced_units.append(unit)
            elif cur_raw < prev_raw:
                if limit is None:
                    raise EngineValidationError(
                        f"Negative consumption delta for unit '{unit}' on {rec.bill_date}: "
                        f"{cur_raw} < {prev_raw}"
                    )
                cumulative_offsets[unit] += limit
                rolled_over_units.append(unit)

        effective_meters.append(
            {u: parsed_meters[idx][u] + cumulative_offsets[u] for u in unit_keys}
        )

        if norm_type == "estimate":
            ref_idx = idx - 1
        else:
            ref_idx = last_settlement_idx if last_settlement_idx is not None else 0

        ref_eff = effective_meters[ref_idx]
        cur_eff = effective_meters[idx]

        deltas: dict[str, Decimal] = {}
        for unit in unit_keys:
            delta = cur_eff[unit] - ref_eff[unit]
            if delta < 0:
                raise EngineValidationError(
                    f"Negative consumption delta for unit '{unit}' on {rec.bill_date}: "
                    f"{cur_eff[unit]} < {ref_eff[unit]}"
                )
            deltas[unit] = delta

        total_delta = sum(deltas.values(), Decimal("0"))

        if total_delta > 0:
            shares_pct = {
                u: quantize_money((deltas[u] / total_delta) * _HUNDRED, decimals=4)
                for u in unit_keys
            }
            charges = allocate_with_largest_remainder(amount_q, deltas, decimals=money_decimals)
        else:
            if zero_consumption_fallback == "error" and amount_q != 0:
                raise EngineValidationError(
                    f"Cannot allocate non-zero metered utility bill ({amount_q}) on {rec.bill_date} "
                    "with zero consumption"
                )
            if zero_consumption_fallback == "equal" and amount_q != 0:
                equal_weights = {u: Decimal("1") for u in unit_keys}
                shares_pct = {
                    u: quantize_money(_HUNDRED / Decimal(len(unit_keys)), decimals=4)
                    for u in unit_keys
                }
                charges = allocate_with_largest_remainder(
                    amount_q, equal_weights, decimals=money_decimals
                )
            else:
                shares_pct = {u: _ZERO_PCT for u in unit_keys}
                charges = {u: zero_money for u in unit_keys}

        results.append(
            MeteredUtilityAllocationResult(
                bill_date=rec.bill_date,
                bill_type=rec.bill_type,
                normalized_bill_type=norm_type,
                reference_bill_date=ordered[ref_idx].bill_date,
                amount=amount_q,
                deltas_by_unit=deltas,
                total_delta=total_delta,
                shares_pct_by_unit=shares_pct,
                charges_by_unit=charges,
                reading_id=rec.reading_id,
                replaced_units=tuple(replaced_units),
                rolled_over_units=tuple(rolled_over_units),
            )
        )

        if norm_type == "settlement":
            last_settlement_idx = idx

    return tuple(results)
