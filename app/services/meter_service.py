"""Hexagonal service for submeter baseline readings, previews, issuance, and corrections.

Enforces historical consistency:
- Preview and issuance compute identical readings, base snapshots, member sets,
  consumption deltas, shares, and amounts via ``allocate_metered_utility``.
- Stale previews are rejected via SHA-256 ``preview_fingerprint`` verification.
- Frozen snapshots are immutable; silent re-issuance is rejected (``ExpenseConflictError``).
- Corrections issue a separate correction bill with new frozen snapshots, leaving
  the original bill's snapshots untouched.

Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from app.domain.building import (
    AllocationProfileRecord,
    ApartmentRecord,
    BuildingRecord,
    MeterReadingSnapshotRecord,
    SubmeterParticipantRecord,
    SubmeterRecord,
)
from app.domain.iam import IamOrganizationRecord, IamUserRecord
from app.domain.ledger import ExpenseBillRecord
from app.engines._common import EngineValidationError, currency_minor_units, quantize_money, to_decimal
from app.engines.allocation_engine import (
    MeteredUtilityAllocationResult,
    MeteredUtilityReading,
    MeterReplacement,
    allocate_metered_utility,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.services._expense_files import (
    ExpenseConflictError,
    ExpenseValidationError,
    ExpenseView,
    authorize_expense_silo,
    clean_required_str,
)
from app.services._property_auth import normalize_uuid_or_404, resolve_org_and_user

_ZERO = Decimal("0")
_BILL_TYPE_MAP: dict[str, Literal["estimate", "settlement"]] = {
    "έναντι": "estimate",
    "εναντι": "estimate",
    "enanti": "estimate",
    "estimate": "estimate",
    "εκκαθαριστικός": "settlement",
    "εκκαθαριστικος": "settlement",
    "ekkatharistikos": "settlement",
    "settlement": "settlement",
}


@dataclass(frozen=True, slots=True)
class MeterReadingLinePreview:
    """Computed preview line for a single active submeter participant."""

    apartment_id: int
    apartment_uuid: str
    meter_id: int
    meter_uuid: str
    meter_code: str
    unit: str
    base_reading_id: int
    base_reading_uuid: str
    previous_reading: Decimal
    previous_reading_date: date
    current_reading: Decimal
    rollover_max: Decimal | None
    consumption_delta: Decimal
    allocated_share_pct: Decimal
    allocated_amount: Decimal
    replaced: bool = False
    rolled_over: bool = False


@dataclass(frozen=True, slots=True)
class MeteredAllocationPreview:
    """Deterministic preview of a submeter-based expense allocation."""

    organization_id: int
    building_id: int
    building_uuid: str
    profile_id: int
    profile_uuid: str
    bill_type: str
    normalized_bill_type: Literal["estimate", "settlement"]
    reading_date: date
    period_start: date | None
    period_end: date | None
    amount: Decimal
    currency: str
    total_delta: Decimal
    lines: tuple[MeterReadingLinePreview, ...]
    preview_fingerprint: str


def _normalize_bill_reading_type(bill_type: str) -> Literal["estimate", "settlement"]:
    if not isinstance(bill_type, str) or not bill_type.strip():
        raise ExpenseValidationError(f"Invalid metered reading bill_type: {bill_type!r}")
    normalized = _BILL_TYPE_MAP.get(bill_type.strip().lower())
    if normalized is None:
        raise ExpenseValidationError(
            f"Unsupported metered reading bill_type {bill_type!r}; expected 'estimate' or 'settlement'."
        )
    return normalized


def _parse_non_negative_reading(value: Decimal | int | str | float, *, field_name: str) -> Decimal:
    if isinstance(value, bool):
        raise ExpenseValidationError(f"{field_name} must be numeric, not bool.")
    try:
        dec = to_decimal(value, field_name=field_name)
    except EngineValidationError as exc:
        raise ExpenseValidationError(str(exc)) from exc
    if dec < _ZERO:
        raise ExpenseValidationError(f"{field_name} must be non-negative.")
    return dec


def _pick_base_snapshot(
    snapshots: list[MeterReadingSnapshotRecord],
    *,
    norm_type: Literal["estimate", "settlement"],
    apartment_uuid: str,
    meter_code: str,
) -> MeterReadingSnapshotRecord:
    if not snapshots:
        raise ExpenseValidationError(f"Missing baseline reading for apartment {apartment_uuid} (meter {meter_code}).")
    if norm_type == "estimate":
        return snapshots[-1]
    settlements = [s for s in snapshots if s.reading_type == "settlement"]
    if settlements:
        return settlements[-1]
    baselines = [s for s in snapshots if s.reading_type in ("initial", "replacement_initial")]
    return baselines[-1] if baselines else snapshots[0]


def authorize_building_meter_op(
    *, actor: ActorContext, iam_repo: IAMRepositoryPort, building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine, now: datetime, building_uuid: str, profile_uuid: str,
    mode: AccessMode, ip_address: str | None,
) -> tuple[IamOrganizationRecord, IamUserRecord, BuildingRecord, AllocationProfileRecord]:
    org, user, role = resolve_org_and_user(actor=actor, iam_repo=iam_repo)
    assert org.id is not None
    bld = building_repo.get_building_by_uuid(normalize_uuid_or_404(building_uuid), organization_id=org.id)
    if bld is None or bld.id is None or not bld.is_active:
        raise SiloAccessDeniedError("Target not found.")
    authorize_expense_silo(
        actor=actor, org=org, user=user, role=role, silo=DataSilo.BUILDING_SILO,
        target=PolicyTarget(building_uuid=bld.public_uuid), mode=mode,
        iam_repo=iam_repo, policy_engine=policy_engine, now=now, ip_address=ip_address,
    )
    prof = building_repo.get_allocation_profile_by_uuid(normalize_uuid_or_404(profile_uuid), organization_id=org.id)
    if prof is None or prof.id is None or prof.building_id != bld.id:
        raise SiloAccessDeniedError("Target not found.")
    return org, user, bld, prof


def _compute_preview_fingerprint(
    *,
    organization_id: int,
    building_id: int,
    profile_id: int,
    normalized_bill_type: str,
    reading_date: date,
    period_start: date | None,
    period_end: date | None,
    amount: Decimal,
    currency: str,
    lines: tuple[MeterReadingLinePreview, ...],
) -> str:
    payload = {
        "org_id": organization_id,
        "building_id": building_id,
        "profile_id": profile_id,
        "bill_type": normalized_bill_type,
        "reading_date": reading_date.isoformat(),
        "period_start": period_start.isoformat() if period_start else None,
        "period_end": period_end.isoformat() if period_end else None,
        "amount": str(amount),
        "currency": currency,
        "lines": [
            {
                "apt_id": ln.apartment_id,
                "meter_id": ln.meter_id,
                "base_id": ln.base_reading_id,
                "prev": str(ln.previous_reading),
                "prev_date": ln.previous_reading_date.isoformat(),
                "curr": str(ln.current_reading),
                "rollover_max": str(ln.rollover_max) if ln.rollover_max is not None else None,
                "delta": str(ln.consumption_delta),
                "share_pct": str(ln.allocated_share_pct),
                "amount": str(ln.allocated_amount),
                "replaced": ln.replaced,
                "rolled_over": ln.rolled_over,
            }
            for ln in sorted(lines, key=lambda item: (item.apartment_id, item.meter_id))
        ],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


class MeterService:
    """Domain service for submeter baselines, allocation previews, issuance, and corrections."""

    def __init__(self, *, building_repo: BuildingRepositoryPort) -> None:
        self._building_repo = building_repo

    def _require_submeter_profile(
        self, org_id: int, building: BuildingRecord, profile: AllocationProfileRecord
    ) -> list[SubmeterParticipantRecord]:
        if profile.building_id != building.id or profile.organization_id != org_id:
            raise SiloAccessDeniedError("Target not found.")
        if profile.allocation_method != "submeter":
            raise ExpenseValidationError(f"Profile '{profile.name}' uses '{profile.allocation_method}', not 'submeter'.")
        active = [p for p in profile.participants if p.is_active]
        if not active:
            raise ExpenseValidationError(f"Submeter profile '{profile.name}' has no active participants.")
        return sorted(active, key=lambda p: p.apartment_id)

    def _resolve_participant_meter(
        self, *, org_id: int, building_id: int, profile_id: int, participant: SubmeterParticipantRecord, apt: ApartmentRecord
    ) -> SubmeterRecord:
        if participant.meter_id is not None:
            meter = self._building_repo.get_submeter_by_id(participant.meter_id, organization_id=org_id, building_id=building_id)
            if meter is None or meter.id is None or not meter.is_active or meter.apartment_id != apt.id:
                raise ExpenseValidationError(f"Active submeter not found for apartment {apt.public_uuid}.")
            return meter
        meters = self._building_repo.list_submeters_for_building(
            building_id, organization_id=org_id, profile_id=profile_id, apartment_id=apt.id, active_only=True
        ) or self._building_repo.list_submeters_for_building(
            building_id, organization_id=org_id, apartment_id=apt.id, active_only=True
        )
        if len(meters) != 1 or meters[0].id is None:
            raise ExpenseValidationError(f"Expected 1 active submeter for apartment {apt.public_uuid}, found {len(meters)}.")
        return meters[0]

    def record_initial_reading(
        self,
        *,
        organization_id: int,
        building_id: int,
        meter: SubmeterRecord,
        reading_date: date | None = None,
        reading_value: Decimal | int | str | float | None = None,
        reading_type: Literal["initial", "replacement_initial"] = "initial",
        notes: str | None = None,
    ) -> MeterReadingSnapshotRecord:
        """Record a frozen baseline reading (``expense_bill_id=None``) for a submeter."""
        assert meter.id is not None
        if meter.organization_id != organization_id or meter.building_id != building_id:
            raise SiloAccessDeniedError("Target not found.")
        if reading_type not in ("initial", "replacement_initial"):
            raise ExpenseValidationError(f"Invalid baseline reading_type: {reading_type!r}.")
        if self._building_repo.list_meter_reading_snapshots(
            meter.id, organization_id=organization_id, building_id=building_id, reading_types=(reading_type,)
        ):
            raise ExpenseConflictError(f"Meter '{meter.meter_code}' already has a '{reading_type}' baseline reading.")
        value = meter.initial_reading if reading_value is None else _parse_non_negative_reading(reading_value, field_name="reading_value")
        if meter.rollover_max is not None and value > meter.rollover_max:
            raise ExpenseValidationError(f"Baseline reading ({value}) exceeds rollover_max ({meter.rollover_max}).")
        return self._building_repo.create_meter_reading_snapshot(
            MeterReadingSnapshotRecord(
                organization_id=organization_id, building_id=building_id, apartment_id=meter.apartment_id,
                meter_id=meter.id, expense_bill_id=None, base_reading_id=None,
                reading_date=reading_date or meter.initial_reading_date, current_reading=value,
                reading_type=reading_type, rollover_max=meter.rollover_max, unit=meter.unit, is_frozen=True, notes=notes,
            )
        )

    def preview_metered_expense(
        self,
        *,
        organization_id: int,
        building: BuildingRecord,
        profile: AllocationProfileRecord,
        bill_type: str,
        reading_date: date,
        amount: Decimal | int | str | float,
        currency: str,
        readings_by_apartment_uuid: Mapping[str, Decimal | int | str | float],
        period_start: date | None = None,
        period_end: date | None = None,
        replacements_by_apartment_uuid: Mapping[str, MeterReplacement] | None = None,
        zero_consumption_fallback: Literal["zero", "equal", "error"] = "zero",
        exclude_expense_bill_id: int | None = None,
    ) -> MeteredAllocationPreview:
        """Compute a deterministic submeter preview against each meter's stored baseline."""
        assert building.id is not None and profile.id is not None
        norm_type = _normalize_bill_reading_type(bill_type)
        if period_start is not None and period_end is not None and period_start > period_end:
            raise ExpenseValidationError("period_start must be on or before period_end.")
        try:
            amount_q = quantize_money(amount, decimals=currency_minor_units(currency))
        except EngineValidationError as exc:
            raise ExpenseValidationError(str(exc)) from exc
        if amount_q <= _ZERO:
            raise ExpenseValidationError("amount must be greater than zero.")

        participants = self._require_submeter_profile(organization_id, building, profile)
        all_apts = {
            a.id: a
            for a in self._building_repo.list_apartments_for_building(building.id, organization_id=organization_id, active_only=False)
            if a.id is not None
        }
        expected_apt_uuids: set[str] = set()
        member_rows: list[tuple[ApartmentRecord, SubmeterRecord, MeterReadingSnapshotRecord, Decimal]] = []
        for participant in participants:
            apt = all_apts.get(participant.apartment_id)
            if apt is None or apt.id is None:
                raise ExpenseValidationError(f"Participant apartment {participant.apartment_id} not found.")
            expected_apt_uuids.add(apt.public_uuid)
            if apt.public_uuid not in readings_by_apartment_uuid:
                raise ExpenseValidationError(f"Missing submeter reading for participant apartment {apt.public_uuid}.")
            meter = self._resolve_participant_meter(
                org_id=organization_id, building_id=building.id, profile_id=profile.id, participant=participant, apt=apt
            )
            assert meter.id is not None
            snaps = self._building_repo.list_meter_reading_snapshots(
                meter.id, organization_id=organization_id, building_id=building.id, on_or_before=reading_date
            )
            if exclude_expense_bill_id is not None:
                snaps = [s for s in snaps if s.expense_bill_id != exclude_expense_bill_id]
            base_snap = _pick_base_snapshot(snaps, norm_type=norm_type, apartment_uuid=apt.public_uuid, meter_code=meter.meter_code)
            if base_snap.id is None:
                raise ExpenseValidationError("Base reading snapshot is missing an identifier.")
            cur_val = _parse_non_negative_reading(readings_by_apartment_uuid[apt.public_uuid], field_name=f"readings[{apt.public_uuid}]")
            member_rows.append((apt, meter, base_snap, cur_val))

        extra_keys = set(readings_by_apartment_uuid.keys()) - expected_apt_uuids
        if extra_keys:
            raise ExpenseValidationError(f"Readings provided for non-participant apartments: {sorted(extra_keys)}.")
        repl_map = dict(replacements_by_apartment_uuid or {})
        unknown_repl = set(repl_map.keys()) - expected_apt_uuids
        if unknown_repl:
            raise ExpenseValidationError(f"Replacements provided for non-participant apartments: {sorted(unknown_repl)}.")
        min_base_date = min(row[2].reading_date for row in member_rows)
        if reading_date < min_base_date:
            raise ExpenseValidationError("reading_date cannot precede the baseline reading date.")

        engine_readings = (
            MeteredUtilityReading(
                bill_date=min_base_date, bill_type="initial", amount=_ZERO,
                readings_by_unit={apt.public_uuid: base.current_reading for apt, _, base, _ in member_rows},
            ),
            MeteredUtilityReading(
                bill_date=reading_date, bill_type=bill_type, amount=amount_q,
                readings_by_unit={apt.public_uuid: cur for apt, _, _, cur in member_rows},
                replacements_by_unit=repl_map,
            ),
        )
        try:
            computed: tuple[MeteredUtilityAllocationResult, ...] = allocate_metered_utility(
                engine_readings,
                zero_consumption_fallback=zero_consumption_fallback,
                rollover_max_by_unit={apt.public_uuid: meter.rollover_max for apt, meter, _, _ in member_rows},
                currency=currency,
            )
        except EngineValidationError as exc:
            raise ExpenseValidationError(str(exc)) from exc

        res = computed[-1]
        lines = tuple(
            MeterReadingLinePreview(
                apartment_id=apt.id, apartment_uuid=apt.public_uuid,  # type: ignore[arg-type]
                meter_id=meter.id, meter_uuid=meter.public_uuid, meter_code=meter.meter_code, unit=meter.unit,  # type: ignore[arg-type]
                base_reading_id=base.id, base_reading_uuid=base.public_uuid,  # type: ignore[arg-type]
                previous_reading=base.current_reading, previous_reading_date=base.reading_date,
                current_reading=cur, rollover_max=meter.rollover_max,
                consumption_delta=res.deltas_by_unit[apt.public_uuid],
                allocated_share_pct=res.shares_pct_by_unit[apt.public_uuid],
                allocated_amount=res.charges_by_unit[apt.public_uuid],
                replaced=apt.public_uuid in res.replaced_units,
                rolled_over=apt.public_uuid in res.rolled_over_units,
            )
            for apt, meter, base, cur in member_rows
        )
        fingerprint = _compute_preview_fingerprint(
            organization_id=organization_id, building_id=building.id, profile_id=profile.id,
            normalized_bill_type=norm_type, reading_date=reading_date, period_start=period_start,
            period_end=period_end, amount=amount_q, currency=currency, lines=lines,
        )
        return MeteredAllocationPreview(
            organization_id=organization_id, building_id=building.id, building_uuid=building.public_uuid,
            profile_id=profile.id, profile_uuid=profile.public_uuid, bill_type=bill_type,
            normalized_bill_type=norm_type, reading_date=reading_date, period_start=period_start,
            period_end=period_end, amount=amount_q, currency=currency, total_delta=res.total_delta,
            lines=lines, preview_fingerprint=fingerprint,
        )

    def issue_metered_snapshots(
        self,
        *,
        bill: ExpenseBillRecord,
        building: BuildingRecord,
        profile: AllocationProfileRecord,
        bill_type: str,
        reading_date: date,
        readings_by_apartment_uuid: Mapping[str, Decimal | int | str | float],
        period_start: date | None = None,
        period_end: date | None = None,
        replacements_by_apartment_uuid: Mapping[str, MeterReplacement] | None = None,
        preview_fingerprint: str | None = None,
        zero_consumption_fallback: Literal["zero", "equal", "error"] = "zero",
        notes: str | None = None,
        exclude_expense_bill_id: int | None = None,
    ) -> tuple[MeteredAllocationPreview, tuple[MeterReadingSnapshotRecord, ...]]:
        """Persist frozen reading snapshots for an expense bill after verifying consistency."""
        assert bill.id is not None and building.id is not None
        if self._building_repo.list_meter_readings_for_building(building.id, organization_id=bill.organization_id, expense_bill_id=bill.id):
            raise ExpenseConflictError(
                "Expense bill already has frozen meter reading snapshots; silent re-issuance is forbidden. "
                "Create an explicit correction instead."
            )
        preview = self.preview_metered_expense(
            organization_id=bill.organization_id, building=building, profile=profile, bill_type=bill_type,
            reading_date=reading_date, amount=bill.amount_base, currency=bill.base_currency,
            readings_by_apartment_uuid=readings_by_apartment_uuid, period_start=period_start, period_end=period_end,
            replacements_by_apartment_uuid=replacements_by_apartment_uuid,
            zero_consumption_fallback=zero_consumption_fallback, exclude_expense_bill_id=exclude_expense_bill_id,
        )
        if preview_fingerprint is not None and preview.preview_fingerprint != preview_fingerprint:
            raise ExpenseConflictError(
                "Meter allocation preview is stale (members, readings, bases, or amount changed); recalculate preview before issuing."
            )
        saved = [
            self._building_repo.create_meter_reading_snapshot(
                MeterReadingSnapshotRecord(
                    organization_id=bill.organization_id, building_id=building.id,
                    apartment_id=ln.apartment_id, meter_id=ln.meter_id, expense_bill_id=bill.id,
                    base_reading_id=ln.base_reading_id, reading_date=preview.reading_date,
                    current_reading=ln.current_reading, reading_type=preview.normalized_bill_type,
                    previous_reading=ln.previous_reading, previous_reading_date=ln.previous_reading_date,
                    rollover_max=ln.rollover_max, consumption_delta=ln.consumption_delta,
                    allocated_share_pct=ln.allocated_share_pct, allocated_amount=ln.allocated_amount,
                    unit=ln.unit, period_start=preview.period_start, period_end=preview.period_end,
                    is_frozen=True, notes=notes,
                )
            )
            for ln in preview.lines
        ]
        return preview, tuple(saved)


def create_and_snapshot_metered_expense(
    *,
    meter_service: MeterService,
    ledger_repo: LedgerRepositoryPort,
    attach_statement_fn,
    audit_fn,
    org_id: int,
    user_id: int,
    bld: BuildingRecord,
    prof: AllocationProfileRecord,
    now: datetime,
    title: str,
    billing_year: int,
    billing_month: int,
    amount_base: Decimal | int | str | float,
    currency: str,
    payer_responsibility: str,
    reading_bill_type: str,
    reading_date: date,
    readings_by_apartment_uuid: Mapping[str, Decimal | int | str | float],
    period_start: date | None = None,
    period_end: date | None = None,
    due_date: date | None = None,
    replacements_by_apartment_uuid: Mapping[str, MeterReplacement] | None = None,
    preview_fingerprint: str | None = None,
    notes: str | None = None,
    origin_type: str = "manual",
    collection_mode: str | None = None,
    audit_action: str = "metered_expense_issued",
    audit_extra: dict[str, object] | None = None,
    exclude_bill_id: int | None = None,
    ip_address: str | None = None,
) -> tuple[ExpenseView, MeteredAllocationPreview, tuple[MeterReadingSnapshotRecord, ...]]:
    """Preview, persist the bill, freeze its snapshots, and audit atomically."""
    assert bld.id is not None
    preview = meter_service.preview_metered_expense(
        organization_id=org_id, building=bld, profile=prof, bill_type=reading_bill_type,
        reading_date=reading_date, amount=amount_base, currency=currency,
        readings_by_apartment_uuid=readings_by_apartment_uuid, period_start=period_start, period_end=period_end,
        replacements_by_apartment_uuid=replacements_by_apartment_uuid, exclude_expense_bill_id=exclude_bill_id,
    )
    if preview_fingerprint is not None and preview.preview_fingerprint != preview_fingerprint:
        raise ExpenseConflictError("Meter allocation preview is stale; recalculate preview before issuing.")
    mode = collection_mode or prof.default_collection_mode
    if mode not in ("common_charges", "standalone"):
        raise ExpenseValidationError(f"Unsupported collection_mode {mode!r}.")
    bill_record = ExpenseBillRecord(
        organization_id=org_id, building_id=bld.id, allocation_profile_id=prof.id,
        title=clean_required_str(title, max_len=200, field_name="title"),
        payer_responsibility=payer_responsibility,
        collection_mode=mode, status="issued", issued_at=now,
        silo="building", beneficiary_type="building",
        include_in_monthly_sheet=(mode == "common_charges"),
        track_settlement=(mode == "standalone"),
        billing_year=billing_year, billing_month=billing_month, bill_date=reading_date, due_date=due_date,
        currency_original=currency, amount_original=preview.amount, base_currency=currency,
        amount_base=preview.amount, notes=notes, origin_type=origin_type,
    )
    if mode == "common_charges":
        bill_record = attach_statement_fn(bill=bill_record, ref_date=now.date(), org_id=org_id, building_id=bld.id)
    created = ledger_repo.create_expense_bill(bill_record)
    _, snaps = meter_service.issue_metered_snapshots(
        bill=created, building=bld, profile=prof, bill_type=reading_bill_type, reading_date=reading_date,
        readings_by_apartment_uuid=readings_by_apartment_uuid, period_start=period_start, period_end=period_end,
        replacements_by_apartment_uuid=replacements_by_apartment_uuid,
        preview_fingerprint=preview.preview_fingerprint, notes=notes, exclude_expense_bill_id=exclude_bill_id,
    )
    allocs: tuple = ()
    if mode == "standalone":
        from app.services._expense_allocations import sync_bill_expense_allocations

        allocs = sync_bill_expense_allocations(
            ledger_repo=ledger_repo, building_repo=meter_service._building_repo,
            org_id=org_id, bill=created, fallback_closed_to_owner=True,
        )
    audit_fn(
        org_id=org_id, user_id=user_id, action=audit_action, entity_uuid=created.public_uuid,
        ip=ip_address, new_val={**(audit_extra or {}), "collection_mode": mode, "fingerprint": preview.preview_fingerprint, "snapshot_count": len(snaps)},
    )
    return ExpenseView(bill=created, building_uuid=bld.public_uuid, allocation_profile_uuid=prof.public_uuid, allocations=allocs), preview, snaps
