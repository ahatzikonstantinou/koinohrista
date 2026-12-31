"""Domain validation, tank geometry, 1000‰ shares, and record builders for ``PropertyService``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.countries import CountryPack, CountryPackError, CountryRegistry, validate_property_identifiers
from app.domain.building import (
    COLLECTION_MODES,
    POST_ISSUE_CORRECTION_MODES,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    SubmeterParticipantRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord
from app.engines._common import EngineValidationError, quantize_money, to_decimal
from app.engines._split_ledger_payers import VALID_OWNERSHIP_TYPES
from app.iam._auth_helpers import Argon2PasswordService
from app.iam.crypto import FieldCryptoService
from app.iam.interfaces import SiloAccessDeniedError
from app.repositories.interfaces import BuildingRepositoryPort
from app.services._property_auth import (
    AllocationProfileShareView,
    AllocationProfileView,
    ApartmentView,
    BuildingView,
    PropertyConflictError,
    PropertyCryptoError,
    PropertyError,
    PropertyNotFoundError,
    PropertyStepUpRequiredError,
    PropertyValidationError,
    UnitOwnerView,
    authorize_building_creation,
    authorize_silo,
    ensure_utc,
    mask_encrypted_iban,
    normalize_uuid_or_404,
    resolve_iban_mutation,
    resolve_org_and_user,
)

UNSET: Any = object()
PER_MILL_TARGET = Decimal("1000.0000")
_ZERO = Decimal("0.0000")
_HUNDRED_PCT = Decimal("100.0000")
VALID_ALLOCATION_METHODS: frozenset[str] = frozenset(
    {"per_mill", "per_occupant", "per_sqm", "per_sqft", "equal", "submeter", "custom"}
)
_FORBIDDEN_SUBMETER_KEYS: tuple[str, ...] = (
    "previous_reading",
    "current_reading",
    "rollover_max",
    "share_value",
    "closed_unit_owner_pct",
)
_FORBIDDEN_SHARE_READING_KEYS: tuple[str, ...] = (
    "previous_reading",
    "current_reading",
    "rollover_max",
)


def to_building_view(
    building: BuildingRecord,
    *,
    get_crypto_fn: Callable[[], FieldCryptoService],
) -> BuildingView:
    iban_masked, has_iban = mask_encrypted_iban(
        building.iban_encrypted,
        get_crypto_fn=get_crypto_fn,
    )
    raw_postal = building.module_overrides.get("postal_code")
    return BuildingView(
        building=building,
        iban_masked=iban_masked,
        has_iban=has_iban,
        postal_code=str(raw_postal) if raw_postal else None,
        oil_tank_capacity_liters=extract_capacity_liters(building),
    )


def to_dec(value: Any, *, field_name: str) -> Decimal:
    """Parse numeric value to Decimal, translating EngineValidationError to PropertyValidationError."""
    try:
        return to_decimal(value, field_name=field_name)
    except EngineValidationError as exc:
        raise PropertyValidationError(str(exc)) from exc


def clean_required_text(value: str, *, field_name: str, max_length: int) -> str:
    """Strip and validate a required non-empty text field."""
    if not isinstance(value, str):
        raise PropertyValidationError(f"{field_name} must be a string.")
    cleaned = value.strip()
    if not cleaned:
        raise PropertyValidationError(f"{field_name} must not be empty.")
    if len(cleaned) > max_length:
        raise PropertyValidationError(f"{field_name} cannot exceed {max_length} characters.")
    return cleaned


def clean_optional_text(value: str | None, *, field_name: str, max_length: int) -> str | None:
    """Strip an optional string, returning ``None`` when blank."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise PropertyValidationError(f"{field_name} must be a string.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise PropertyValidationError(f"{field_name} cannot exceed {max_length} characters.")
    return cleaned


def load_country_pack(country_code: str) -> CountryPack:
    """Load a declarative CountryPack or raise ``PropertyValidationError``."""
    try:
        return CountryRegistry.load(country_code)
    except CountryPackError as exc:
        raise PropertyValidationError(str(exc)) from exc


def compute_tank_geometry(
    *,
    length_cm: Decimal | None = None,
    width_cm: Decimal | None = None,
    capacity_liters: Decimal | None,
    height_cm: Decimal | None,
    existing_cm_to_liters: Decimal | None,
    module_overrides: dict[str, Any],
) -> tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None, dict[str, Any]]:
    """Derive ``(length_cm, width_cm, height_cm, cm_to_liters, updated_module_overrides)``."""
    overrides = dict(module_overrides)
    for name, val in (
        ("oil_tank_length_cm", length_cm),
        ("oil_tank_width_cm", width_cm),
        ("oil_tank_height_cm", height_cm),
        ("oil_tank_capacity_liters", capacity_liters),
    ):
        if val is not None and val <= Decimal("0"):
            raise PropertyValidationError(f"{name} must be greater than zero.")

    q_len = quantize_money(length_cm, decimals=4) if length_cm is not None else None
    q_wid = quantize_money(width_cm, decimals=4) if width_cm is not None else None
    q_h = quantize_money(height_cm, decimals=4) if height_cm is not None else None

    if q_len is not None and q_wid is not None:
        cm_to_liters = quantize_money((q_len * q_wid) / Decimal("1000"), decimals=4)
        if cm_to_liters <= Decimal("0"):
            raise PropertyValidationError("Computed oil_cm_to_liters must be greater than zero.")
        if capacity_liters is not None and q_h is None:
            overrides["oil_tank_capacity_liters"] = str(quantize_money(capacity_liters, decimals=2))
        else:
            overrides.pop("oil_tank_capacity_liters", None)
        return q_len, q_wid, q_h, cm_to_liters, overrides

    if capacity_liters is not None and q_h is not None:
        cm_to_liters = quantize_money(capacity_liters / q_h, decimals=4)
        if cm_to_liters <= Decimal("0"):
            raise PropertyValidationError("Computed oil_cm_to_liters must be greater than zero.")
        overrides.pop("oil_tank_capacity_liters", None)
        return q_len, q_wid, q_h, cm_to_liters, overrides

    if capacity_liters is not None:
        overrides["oil_tank_capacity_liters"] = str(quantize_money(capacity_liters, decimals=2))
        return q_len, q_wid, None, existing_cm_to_liters, overrides

    overrides.pop("oil_tank_capacity_liters", None)
    if q_h is not None:
        return q_len, q_wid, q_h, existing_cm_to_liters, overrides
    return q_len, q_wid, None, None, overrides


def extract_capacity_liters(building: BuildingRecord) -> Decimal | None:
    """Compute or extract tank capacity in liters for ``BuildingView``."""
    if building.oil_tank_height_cm is not None and building.oil_cm_to_liters is not None:
        return quantize_money(building.oil_tank_height_cm * building.oil_cm_to_liters, decimals=2)
    raw = building.module_overrides.get("oil_tank_capacity_liters")
    if raw is not None:
        try:
            return quantize_money(to_dec(raw, field_name="oil_tank_capacity_liters"), decimals=2)
        except Exception:
            return None
    return None


def validate_apartment_identifiers(pack: CountryPack, identifiers: Mapping[str, Any] | None) -> dict[str, str]:
    """Validate apartment ``property_identifiers`` (e.g. ΚΑΕΚ/ΑΤΑΚ) via CountryPack."""
    if identifiers is None:
        return {}
    if not isinstance(identifiers, Mapping):
        raise PropertyValidationError("property_identifiers must be a JSON object.")
    try:
        return validate_property_identifiers(pack, identifiers, reject_unknown_keys=False)
    except CountryPackError as exc:
        raise PropertyValidationError(str(exc)) from exc


def validate_allocation_method(pack: CountryPack, allocation_method: str) -> str:
    """Normalize and validate an allocation method, unifying metered usage into ``submeter``."""
    method = allocation_method.strip().lower()
    if method == "metered":
        raise PropertyValidationError(
            "Allocation method 'metered' is no longer supported; use 'submeter'."
        )
    if method not in VALID_ALLOCATION_METHODS:
        raise PropertyValidationError(f"Unsupported allocation_method {allocation_method!r}.")
    allowed_methods = (set(pack.allocation_methods) - {"metered"}) | {"submeter"}
    if method not in allowed_methods:
        raise PropertyValidationError(
            f"Allocation method {method!r} is not supported for country {pack.country_code}."
        )
    return method


def validate_default_collection_mode(value: str | None) -> str:
    """Validate the default collection mode for an allocation profile."""
    if value is None:
        return "common_charges"
    mode = value.strip().lower()
    if mode not in COLLECTION_MODES:
        raise PropertyValidationError(
            f"Unsupported default_collection_mode {value!r}; expected one of {sorted(COLLECTION_MODES)}."
        )
    return mode


def validate_submeter_participants(
    *,
    building: BuildingRecord,
    org_id: int,
    participants_input: Sequence[Any],
    building_repo: BuildingRepositoryPort,
) -> list[SubmeterParticipantRecord]:
    """Resolve unique active apartments in ``building`` for a ``submeter`` profile (no readings or mills)."""
    assert building.id is not None
    seen_apts: set[int] = set()
    resolved: list[SubmeterParticipantRecord] = []
    for item in participants_input:
        if isinstance(item, Mapping):
            for forbidden in _FORBIDDEN_SUBMETER_KEYS:
                if item.get(forbidden) is not None:
                    raise PropertyValidationError(
                        f"Submeter participants do not accept {forbidden!r}."
                    )
            apt_uuid = item.get("apartment_uuid")
            is_active = bool(item.get("is_active", True))
        else:
            apt_uuid = item
            is_active = True

        norm_uuid = normalize_uuid_or_404(apt_uuid)
        apt = building_repo.get_apartment_by_uuid(norm_uuid, organization_id=org_id)
        if apt is None or apt.id is None or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")
        if apt.building_id != building.id:
            raise PropertyValidationError(
                "Allocation profile apartment does not belong to target building."
            )
        if apt.id in seen_apts:
            raise PropertyValidationError(
                f"Duplicate apartment_uuid {norm_uuid!r} in submeter participants."
            )
        seen_apts.add(apt.id)
        resolved.append(
            SubmeterParticipantRecord(apartment_id=apt.id, is_active=is_active)
        )
    return resolved


def validate_profile_shares(
    *,
    building: BuildingRecord,
    org_id: int,
    allocation_method: str,
    shares_input: Sequence[Any],
    building_repo: BuildingRepositoryPort,
) -> list[AllocationProfileShareRecord]:
    """Resolve apartment UUIDs, enforce CountryPack methods, and enforce 1000‰ totals for ``per_mill``."""
    assert building.id is not None
    pack = load_country_pack(building.country_code)
    method = validate_allocation_method(pack, allocation_method)
    if method == "submeter":
        if shares_input:
            raise PropertyValidationError(
                "Submeter profiles use apartment participants, not shares or meter readings."
            )
        return []

    seen_apts: set[int] = set()
    resolved_shares: list[AllocationProfileShareRecord] = []
    for item in shares_input:
        if isinstance(item, Mapping):
            for forbidden in _FORBIDDEN_SHARE_READING_KEYS:
                if item.get(forbidden) is not None:
                    raise PropertyValidationError(
                        f"Allocation profile shares do not accept {forbidden!r}."
                    )
            apt_uuid = item.get("apartment_uuid")
            raw_value = item.get("share_value")
        else:
            apt_uuid, raw_value = item

        norm_uuid = normalize_uuid_or_404(apt_uuid)
        apt = building_repo.get_apartment_by_uuid(norm_uuid, organization_id=org_id)
        if apt is None or apt.id is None or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")
        if apt.building_id != building.id:
            raise PropertyValidationError("Allocation profile apartment does not belong to target building.")
        if apt.id in seen_apts:
            raise PropertyValidationError(f"Duplicate apartment_uuid {norm_uuid!r} in allocation shares.")
        seen_apts.add(apt.id)

        if raw_value is None:
            raise PropertyValidationError("Allocation share_value is required.")
        val = quantize_money(to_dec(raw_value, field_name="share_value"), decimals=4)
        if val < Decimal("0"):
            raise PropertyValidationError("Allocation share_value must not be negative.")
        resolved_shares.append(AllocationProfileShareRecord(apartment_id=apt.id, share_value=val))

    if method == "per_mill":
        validate_per_mill_total([s.share_value for s in resolved_shares])
    return resolved_shares


def validate_per_mill_total(values: Sequence[Decimal]) -> None:
    """Enforce exact ``1000.0000‰`` sum across share values."""
    total = sum((quantize_money(v, decimals=4) for v in values), Decimal("0.0000"))
    if total != PER_MILL_TARGET:
        raise PropertyValidationError(
            f"Allocation profile shares for 'per_mill' must sum to {PER_MILL_TARGET}, got {total}."
        )


def _dates_overlap(a_from: date | None, a_to: date | None, b_from: date | None, b_to: date | None) -> bool:
    return not ((a_from is not None and b_to is not None and a_from > b_to) or (b_from is not None and a_to is not None and b_from > a_to))


def validate_owner_shares_and_dates(
    *, existing_owners: Sequence[UnitOwnerRecord], candidate: UnitOwnerRecord, exclude_owner_uuid: str | None = None
) -> None:
    """Validate ``ownership_type``, ``ownership_pct``, date order, and ``<= 100%`` co-owner bounds."""
    if candidate.ownership_type not in VALID_OWNERSHIP_TYPES:
        raise PropertyValidationError(
            f"Unsupported ownership_type {candidate.ownership_type!r}; expected {sorted(VALID_OWNERSHIP_TYPES)}."
        )
    pct = quantize_money(to_dec(candidate.ownership_share_pct, field_name="ownership_pct"), decimals=4)
    if pct <= Decimal("0") or pct > _HUNDRED_PCT:
        raise PropertyValidationError("ownership_pct must be > 0 and <= 100.")
    if candidate.valid_from is not None and candidate.valid_to is not None and candidate.valid_to < candidate.valid_from:
        raise PropertyValidationError("valid_to must be on or after valid_from.")

    concurrent = [
        o for o in existing_owners
        if o.is_active and o.public_uuid != exclude_owner_uuid
        and _dates_overlap(o.valid_from, o.valid_to, candidate.valid_from, candidate.valid_to)
    ] + [candidate]
    op_sum = sum((o.ownership_share_pct for o in concurrent if o.ownership_type in ("full_ownership", "usufruct")), Decimal("0.0000"))
    legal_sum = sum((o.ownership_share_pct for o in concurrent if o.ownership_type in ("full_ownership", "bare_ownership")), Decimal("0.0000"))
    if op_sum > _HUNDRED_PCT:
        raise PropertyValidationError(f"Concurrent full_ownership + usufruct shares cannot exceed 100.0000% (got {op_sum}%).")
    if legal_sum > _HUNDRED_PCT:
        raise PropertyValidationError(f"Concurrent full_ownership + bare_ownership shares cannot exceed 100.0000% (got {legal_sum}%).")


def build_updated_building_record(
    existing: BuildingRecord,
    *,
    user: IamUserRecord,
    name: Any,
    address: Any,
    city: Any,
    postal_code: Any,
    has_oil_tank: Any,
    reserve_fund_target: Any,
    oil_tank_length_cm: Any = UNSET,
    oil_tank_width_cm: Any = UNSET,
    oil_tank_capacity_liters: Any,
    oil_tank_height_cm: Any,
    post_issue_correction_mode: Any = UNSET,
    iban: str | None,
    clear_iban: bool,
    totp_code: str | None,
    current_password: str | None,
    get_crypto_fn: Callable[[], FieldCryptoService],
    password_service: Argon2PasswordService,
    now: datetime,
) -> tuple[BuildingRecord, bool]:
    """Validate and construct an updated ``BuildingRecord`` plus ``iban_changed`` flag."""
    new_name = existing.name if name is UNSET or name is None else clean_required_text(name, field_name="name", max_length=200)
    new_addr = existing.address if address is UNSET else (clean_optional_text(address, field_name="address", max_length=300) or "")
    new_city = existing.city if city is UNSET else (clean_optional_text(city, field_name="city", max_length=120) or "")

    overrides = dict(existing.module_overrides)
    if postal_code is not UNSET:
        clean_postal = clean_optional_text(postal_code, field_name="postal_code", max_length=32)
        overrides.pop("postal_code", None) if clean_postal is None else overrides.__setitem__("postal_code", clean_postal)
    if has_oil_tank is not UNSET and has_oil_tank is not None:
        overrides["has_oil_tank"] = bool(has_oil_tank)

    new_reserve = existing.initial_reserve_fund
    if reserve_fund_target is not UNSET:
        new_reserve = _ZERO if reserve_fund_target is None else quantize_money(to_dec(reserve_fund_target, field_name="reserve_fund_target"), decimals=4)
        if new_reserve < _ZERO:
            raise PropertyValidationError("reserve_fund_target must not be negative.")

    eff_len = existing.oil_tank_length_cm if oil_tank_length_cm is UNSET else (None if oil_tank_length_cm is None else to_dec(oil_tank_length_cm, field_name="oil_tank_length_cm"))
    eff_wid = existing.oil_tank_width_cm if oil_tank_width_cm is UNSET else (None if oil_tank_width_cm is None else to_dec(oil_tank_width_cm, field_name="oil_tank_width_cm"))
    eff_cap = extract_capacity_liters(existing) if oil_tank_capacity_liters is UNSET else (None if oil_tank_capacity_liters is None else to_dec(oil_tank_capacity_liters, field_name="oil_tank_capacity_liters"))
    eff_h = existing.oil_tank_height_cm if oil_tank_height_cm is UNSET else (None if oil_tank_height_cm is None else to_dec(oil_tank_height_cm, field_name="oil_tank_height_cm"))
    new_len, new_wid, new_h, new_c2l, overrides = compute_tank_geometry(
        length_cm=eff_len, width_cm=eff_wid, capacity_liters=eff_cap, height_cm=eff_h,
        existing_cm_to_liters=existing.oil_cm_to_liters, module_overrides=overrides,
    )
    iban_enc, iban_hmac, iban_changed = resolve_iban_mutation(
        user=user, incoming_iban=iban, clear_iban=clear_iban, existing_encrypted=existing.iban_encrypted,
        existing_hmac=existing.iban_hmac, totp_code=totp_code, current_password=current_password,
        get_crypto_fn=get_crypto_fn, password_service=password_service, now=now,
    )
    new_mode = existing.post_issue_correction_mode
    if post_issue_correction_mode is not UNSET and post_issue_correction_mode is not None:
        cleaned_mode = str(post_issue_correction_mode).strip().lower()
        if cleaned_mode not in POST_ISSUE_CORRECTION_MODES:
            raise PropertyValidationError(
                f"Unsupported post_issue_correction_mode {post_issue_correction_mode!r}; expected one of {sorted(POST_ISSUE_CORRECTION_MODES)}."
            )
        new_mode = cleaned_mode

    from app.services._property_linking import normalize_address_key

    new_addr_key = normalize_address_key(new_addr, overrides.get("postal_code"), new_city)
    return replace(
        existing, name=new_name, address=new_addr, city=new_city, module_overrides=overrides,
        initial_reserve_fund=new_reserve, oil_tank_length_cm=new_len, oil_tank_width_cm=new_wid,
        oil_tank_height_cm=new_h, oil_cm_to_liters=new_c2l, iban_encrypted=iban_enc, iban_hmac=iban_hmac,
        post_issue_correction_mode=new_mode, normalized_address_key=new_addr_key,
    ), iban_changed


def build_updated_apartment_record(
    existing: ApartmentRecord,
    *,
    building: BuildingRecord,
    org_id: int,
    building_repo: BuildingRepositoryPort,
    name: Any,
    floor: Any,
    sqm: Any,
    occupant_count: Any,
    property_identifiers: Any,
) -> ApartmentRecord:
    """Validate and construct an updated ``ApartmentRecord``."""
    assert building.id is not None
    new_name = existing.name if name is UNSET or name is None else clean_required_text(name, field_name="name", max_length=120)
    if new_name.lower() != existing.name.strip().lower():
        others = building_repo.list_apartments_for_building(building.id, organization_id=org_id, active_only=False)
        if any(a.public_uuid != existing.public_uuid and a.name.strip().lower() == new_name.lower() for a in others):
            raise PropertyConflictError(f"Apartment named {new_name!r} already exists in building.")

    new_floor = existing.floor if floor is UNSET else clean_optional_text(floor, field_name="floor", max_length=40)
    new_sqm = existing.sqm if sqm is UNSET else (None if sqm is None else quantize_money(to_dec(sqm, field_name="sqm"), decimals=4))
    if new_sqm is not None and new_sqm < _ZERO:
        raise PropertyValidationError("sqm must not be negative.")

    new_occ = existing.occupant_count if occupant_count is UNSET or occupant_count is None else occupant_count
    if isinstance(new_occ, bool) or not isinstance(new_occ, int) or new_occ < 0:
        raise PropertyValidationError("occupant_count must be a non-negative integer.")

    pack = load_country_pack(building.country_code)
    new_ids = existing.property_identifiers if property_identifiers is UNSET else validate_apartment_identifiers(pack, property_identifiers)
    return replace(
        existing, name=new_name, floor=new_floor, sqm=new_sqm, occupant_count=new_occ,
        property_identifiers=new_ids,
    )
