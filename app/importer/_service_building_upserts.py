"""Building-domain idempotent upsert helpers for `WorkbookImportService`.

Handles buildings, apartments, unit owners, allocation profiles/shares, leases,
heating-oil purchases, and oil tank balance snapshots using `BuildingRepositoryPort`.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    MeterReadingSnapshotRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
    SubmeterParticipantRecord,
    SubmeterRecord,
    UnitOwnerRecord,
)
from app.iam.crypto import FieldCryptoService
from app.importer._service_guards import (
    ZERO_ENUMERATION_ERROR_MSG,
    ImportScope,
    ImportValidationError,
    merge_masked_identifiers,
    resolve_iban_update,
)
from app.importer.schema import WorkbookBundle
from app.repositories.interfaces import BuildingRepositoryPort


def _as_utc_dt(value: datetime | date) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)


def upsert_buildings(
    building_repo: BuildingRepositoryPort,
    bundle: WorkbookBundle,
    org_id: int,
    scope: ImportScope,
    preserved_ibans: dict[str, tuple[str | None, str | None]],
    crypto_service: FieldCryptoService | None,
    counts: dict[str, int],
) -> dict[str, BuildingRecord]:
    """Upsert buildings by `public_uuid` or natural key `(address | name)`."""
    existing_list = building_repo.list_buildings(organization_id=org_id, active_only=False)
    by_uuid = {b.public_uuid: b for b in existing_list}
    by_key = {(b.address.strip() or b.name.strip()): b for b in existing_list}

    for row in bundle.buildings:
        b_key = row.address.strip() or row.name.strip()
        existing = (by_uuid.get(row.public_uuid) if row.public_uuid else None) or by_key.get(b_key)

        prev_enc, prev_hmac = (
            (existing.iban_encrypted, existing.iban_hmac)
            if existing is not None
            else preserved_ibans.get(row.public_uuid or "", (None, None))
        )
        if prev_enc is None and f"key:{b_key}" in preserved_ibans:
            prev_enc, prev_hmac = preserved_ibans[f"key:{b_key}"]

        iban_enc, iban_hmac = resolve_iban_update(
            row.iban_masked,
            prev_enc,
            prev_hmac,
            step_up_2fa_verified=scope.step_up_2fa_verified,
            crypto_service=crypto_service,
        )

        overrides = dict(existing.module_overrides) if existing else {}
        if row.has_oil_tank is not None:
            overrides["has_oil_tank"] = row.has_oil_tank

        if existing is not None:
            updated = building_repo.update_building(
                replace(
                    existing,
                    post_issue_correction_mode=(
                        row.post_issue_correction_mode or existing.post_issue_correction_mode
                    ),
                    name=row.name,
                    address=row.address,
                    city=row.city,
                    country_code=row.country_code,
                    base_currency=row.base_currency,
                    billing_model=row.billing_model,
                    rent_period_type=row.rent_period_type,
                    includes_utilities=row.includes_utilities,
                    module_overrides=overrides,
                    initial_reserve_fund=row.initial_reserve_fund,
                    oil_tank_length_cm=row.oil_tank_length_cm,
                    oil_tank_width_cm=row.oil_tank_width_cm,
                    oil_tank_height_cm=row.oil_tank_height_cm,
                    oil_cm_to_liters=row.oil_cm_to_liters,
                    beneficiary_name=row.beneficiary_name,
                    iban_encrypted=iban_enc,
                    iban_hmac=iban_hmac,
                    is_active=row.is_active,
                ),
                organization_id=org_id,
            )
            assert updated is not None
            by_uuid[updated.public_uuid] = updated
            by_key[b_key] = updated
            counts["buildings_updated"] += 1
        else:
            kwargs: dict[str, Any] = {"public_uuid": row.public_uuid} if row.public_uuid else {}
            created = building_repo.create_building(
                BuildingRecord(
                    organization_id=org_id,
                    post_issue_correction_mode=row.post_issue_correction_mode or "reissue",
                    name=row.name,
                    address=row.address,
                    city=row.city,
                    country_code=row.country_code,
                    base_currency=row.base_currency,
                    billing_model=row.billing_model,
                    rent_period_type=row.rent_period_type,
                    includes_utilities=row.includes_utilities,
                    module_overrides=overrides,
                    initial_reserve_fund=row.initial_reserve_fund,
                    oil_tank_length_cm=row.oil_tank_length_cm,
                    oil_tank_width_cm=row.oil_tank_width_cm,
                    oil_tank_height_cm=row.oil_tank_height_cm,
                    oil_cm_to_liters=row.oil_cm_to_liters,
                    beneficiary_name=row.beneficiary_name,
                    iban_encrypted=iban_enc,
                    iban_hmac=iban_hmac,
                    is_active=row.is_active,
                    **kwargs,
                )
            )
            by_uuid[created.public_uuid] = created
            by_key[b_key] = created
            counts["buildings_created"] += 1

    return by_key


def upsert_apartments(
    building_repo: BuildingRepositoryPort,
    bundle: WorkbookBundle,
    org_id: int,
    bld_by_key: dict[str, BuildingRecord],
    preserved_apt_meta: dict[str, dict[str, Any]],
    counts: dict[str, int],
) -> dict[tuple[str, str], ApartmentRecord]:
    """Upsert apartments by `public_uuid` or `(building_address, apartment_name)`."""
    apt_by_key: dict[tuple[str, str], ApartmentRecord] = {}
    apt_by_uuid: dict[str, ApartmentRecord] = {}
    for b_key, bld in bld_by_key.items():
        assert bld.id is not None
        for apt in building_repo.list_apartments_for_building(
            bld.id, organization_id=org_id, active_only=False
        ):
            apt_by_key[(b_key, apt.name)] = apt
            apt_by_uuid[apt.public_uuid] = apt

    for row in bundle.apartments:
        bld = bld_by_key.get(row.building_address)
        if bld is None or bld.id is None:
            raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
        existing = (
            apt_by_uuid.get(row.public_uuid) if row.public_uuid else None
        ) or apt_by_key.get((row.building_address, row.name))
        if existing is not None and existing.building_id != bld.id:
            raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)

        prev_ids = (
            existing.property_identifiers
            if existing is not None
            else (
                preserved_apt_meta.get(row.public_uuid or "")
                or preserved_apt_meta.get(f"key:{row.building_address}|{row.name}")
            )
        )
        merged_prop_ids = merge_masked_identifiers(row.property_identifiers, prev_ids)

        if existing is not None:
            updated = building_repo.update_apartment(
                replace(
                    existing,
                    name=row.name,
                    floor=row.floor,
                    sqm=row.sqm,
                    unit_mode=row.unit_mode,
                    occupant_count=row.occupant_count,
                    str_night_cap=row.str_night_cap,
                    str_license_number=row.str_license_number,
                    ical_import_url=row.ical_import_url,
                    property_identifiers=merged_prop_ids,
                    is_active=row.is_active,
                ),
                organization_id=org_id,
            )
            assert updated is not None
            apt_by_key[(row.building_address, updated.name)] = updated
            apt_by_uuid[updated.public_uuid] = updated
            counts["apartments_updated"] += 1
        else:
            kwargs: dict[str, Any] = {"public_uuid": row.public_uuid} if row.public_uuid else {}
            created = building_repo.create_apartment(
                ApartmentRecord(
                    organization_id=org_id,
                    building_id=bld.id,
                    name=row.name,
                    floor=row.floor,
                    sqm=row.sqm,
                    unit_mode=row.unit_mode,
                    occupant_count=row.occupant_count,
                    str_night_cap=row.str_night_cap,
                    str_license_number=row.str_license_number,
                    ical_import_url=row.ical_import_url,
                    property_identifiers=merged_prop_ids,
                    is_active=row.is_active,
                    **kwargs,
                )
            )
            apt_by_key[(row.building_address, created.name)] = created
            apt_by_uuid[created.public_uuid] = created
            counts["apartments_created"] += 1

    return apt_by_key


def upsert_owners(
    building_repo: BuildingRepositoryPort,
    bundle: WorkbookBundle,
    org_id: int,
    apt_by_key: dict[tuple[str, str], ApartmentRecord],
    scope: ImportScope,
    preserved_ibans: dict[str, tuple[str | None, str | None]],
    preserved_user_ids: dict[str, int | None],
    crypto_service: FieldCryptoService | None,
    counts: dict[str, int],
) -> tuple[dict[int, list[UnitOwnerRecord]], tuple[UnitOwnerRecord, ...]]:
    """Upsert unit owners by `public_uuid` or `(apartment_id, owner_name, valid_from)`."""
    owners_by_apt: dict[int, list[UnitOwnerRecord]] = defaultdict(list)
    by_uuid: dict[str, UnitOwnerRecord] = {}
    by_nat: dict[tuple[int, str, date | None], UnitOwnerRecord] = {}
    imported: dict[str, UnitOwnerRecord] = {}

    for apt in apt_by_key.values():
        assert apt.id is not None
        for own in building_repo.list_unit_owners_for_apartment(
            apt.id, organization_id=org_id, active_only=False
        ):
            owners_by_apt[apt.id].append(own)
            by_uuid[own.public_uuid] = own
            by_nat[(apt.id, own.owner_name, own.valid_from)] = own

    for row in bundle.owners:
        apt = apt_by_key.get((row.building_address, row.apartment_name))
        if apt is None or apt.id is None:
            raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)

        existing = (by_uuid.get(row.public_uuid) if row.public_uuid else None) or by_nat.get(
            (apt.id, row.owner_name, row.valid_from)
        )
        if existing is not None and existing.apartment_id != apt.id:
            raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
        prev_enc, prev_hmac = (
            (existing.payout_iban_encrypted, existing.payout_iban_hmac)
            if existing is not None
            else preserved_ibans.get(row.public_uuid or "", (None, None))
        )
        nat_key = f"key:{row.building_address}|{row.apartment_name}|{row.owner_name}"
        if prev_enc is None and nat_key in preserved_ibans:
            prev_enc, prev_hmac = preserved_ibans[nat_key]

        iban_enc, iban_hmac = resolve_iban_update(
            row.payout_iban_masked,
            prev_enc,
            prev_hmac,
            step_up_2fa_verified=scope.step_up_2fa_verified,
            crypto_service=crypto_service,
        )

        contact_fields = {}
        if row.preferred_delivery is not None or any((row.contact_email, row.contact_phone, row.postal_address)):
            contact_fields = {
                "contact_email": row.contact_email,
                "contact_phone": row.contact_phone,
                "postal_address": row.postal_address,
                "preferred_delivery": row.preferred_delivery or (existing.preferred_delivery if existing else "print"),
            }

        if existing is not None:
            updated = building_repo.update_unit_owner(
                replace(
                    existing,
                    owner_name=row.owner_name,
                    ownership_share_pct=row.ownership_share_pct,
                    ownership_type=row.ownership_type,
                    valid_from=row.valid_from,
                    valid_to=row.valid_to,
                    acquisition_reason=row.acquisition_reason,
                    deed_reference=row.deed_reference,
                    preferred_currency=row.preferred_currency,
                    payout_iban_encrypted=iban_enc,
                    payout_iban_hmac=iban_hmac,
                    is_active=row.is_active,
                    **contact_fields,
                ),
                organization_id=org_id,
            )
            assert updated is not None
            by_uuid[updated.public_uuid] = updated
            by_nat[(apt.id, updated.owner_name, updated.valid_from)] = updated
            owners_by_apt[apt.id] = [
                updated if o.id == updated.id else o for o in owners_by_apt[apt.id]
            ]
            counts["owners_updated"] += 1
            imported[updated.public_uuid] = updated
        else:
            preserved_uid = preserved_user_ids.get(row.public_uuid or "")
            if preserved_uid is None:
                preserved_uid = preserved_user_ids.get(nat_key)
            kwargs: dict[str, Any] = {"public_uuid": row.public_uuid} if row.public_uuid else {}
            created = building_repo.create_unit_owner(
                UnitOwnerRecord(
                    organization_id=org_id,
                    apartment_id=apt.id,
                    user_id=preserved_uid,
                    **contact_fields,
                    owner_name=row.owner_name,
                    ownership_share_pct=row.ownership_share_pct,
                    ownership_type=row.ownership_type,
                    valid_from=row.valid_from,
                    valid_to=row.valid_to,
                    acquisition_reason=row.acquisition_reason,
                    deed_reference=row.deed_reference,
                    preferred_currency=row.preferred_currency,
                    payout_iban_encrypted=iban_enc,
                    payout_iban_hmac=iban_hmac,
                    is_active=row.is_active,
                    **kwargs,
                )
            )
            owners_by_apt[apt.id].append(created)
            by_uuid[created.public_uuid] = created
            by_nat[(apt.id, created.owner_name, created.valid_from)] = created
            counts["owners_created"] += 1
            imported[created.public_uuid] = created

    return owners_by_apt, tuple(imported.values())


def upsert_occupancy_periods(
    building_repo: BuildingRepositoryPort,
    bundle: WorkbookBundle,
    org_id: int,
    apt_by_key: dict[tuple[str, str], ApartmentRecord],
    counts: dict[str, int],
) -> None:
    """Apply workbook rows by UUID or apartment/start date after validating each final timeline."""
    timelines: dict[int, dict[str, ApartmentOccupancyPeriodRecord]] = {}
    pending: dict[str, ApartmentOccupancyPeriodRecord] = {}
    for row in bundle.occupancy_periods:
        apt = apt_by_key.get((row.building_address, row.apartment_name))
        if apt is None or apt.id is None:
            raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)

        if apt.id not in timelines:
            timelines[apt.id] = {
                period.public_uuid: period
                for period in building_repo.list_occupancy_periods_for_apartment(apt.id, organization_id=org_id)
            }
        timeline = timelines[apt.id]
        if row.public_uuid:
            existing = building_repo.get_occupancy_period_by_uuid(row.public_uuid, organization_id=org_id)
            if existing is not None and existing.apartment_id != apt.id:
                raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
        else:
            existing = next((period for period in timeline.values() if period.valid_from == row.valid_from), None)
        uuid_kwargs = {"public_uuid": row.public_uuid} if row.public_uuid else {}
        try:
            candidate = ApartmentOccupancyPeriodRecord(
                organization_id=org_id, building_id=apt.building_id, apartment_id=apt.id,
                valid_from=row.valid_from, valid_to=row.valid_to, status=row.status,
                occupant_display_name=row.occupant_display_name, contact_email=row.contact_email,
                contact_phone=row.contact_phone, postal_address=row.postal_address,
                preferred_delivery=row.preferred_delivery or (existing.preferred_delivery if existing else "print"),
                notes=row.notes, id=existing.id if existing is not None else None,
                **({"public_uuid": existing.public_uuid} if existing is not None else uuid_kwargs),
            )
        except ValueError as exc:
            raise ImportValidationError(str(exc)) from exc

        if candidate.public_uuid in pending:
            raise ImportValidationError("Διπλή εγγραφή περιόδου κατοίκησης.")
        timeline[candidate.public_uuid] = candidate
        pending[candidate.public_uuid] = candidate

    for timeline in timelines.values():
        ordered = sorted(timeline.values(), key=lambda period: period.valid_from)
        for previous, following in zip(ordered, ordered[1:]):
            if previous.valid_to is None or previous.valid_to >= following.valid_from:
                raise ImportValidationError("Οι περίοδοι κατοίκησης του διαμερίσματος επικαλύπτονται.")

    for candidate in pending.values():
        if candidate.id is None:
            building_repo.create_occupancy_period(candidate)
            counts["occupancy_periods_created"] += 1
        else:
            if building_repo.update_occupancy_period(candidate, organization_id=org_id) is None:
                raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
            counts["occupancy_periods_updated"] += 1


def upsert_allocation_profiles(
    building_repo: BuildingRepositoryPort,
    bundle: WorkbookBundle,
    org_id: int,
    bld_by_key: dict[str, BuildingRecord],
    apt_by_key: dict[tuple[str, str], ApartmentRecord],
    counts: dict[str, int],
) -> dict[tuple[str, str], AllocationProfileRecord]:
    """Upsert custom allocation profiles and replace their apartment shares."""
    existing_by_key: dict[tuple[str, str], AllocationProfileRecord] = {}
    existing_by_uuid: dict[str, AllocationProfileRecord] = {}
    for b_key, bld in bld_by_key.items():
        assert bld.id is not None
        for prof in building_repo.list_allocation_profiles_for_building(
            bld.id, organization_id=org_id
        ):
            existing_by_key[(b_key, prof.name)] = prof
            existing_by_uuid[prof.public_uuid] = prof

    grouped: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for sh in bundle.allocation_shares:
        grouped[(sh.building_address, sh.profile_name)].append(sh)

    for (b_addr, prof_name), share_rows in grouped.items():
        bld = bld_by_key.get(b_addr)
        if bld is None or bld.id is None:
            raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
        first = share_rows[0]
        share_records: list[AllocationProfileShareRecord] = []
        shared_apartment_ids: list[int] = []
        for sh in share_rows:
            apt = apt_by_key.get((b_addr, sh.apartment_name))
            if apt is None or apt.id is None:
                raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
            shared_apartment_ids.append(apt.id)
            share_records.append(
                AllocationProfileShareRecord(apartment_id=apt.id, share_value=sh.share_value)
            )

        if first.allocation_method == "submeter":
            if len(shared_apartment_ids) != len(set(shared_apartment_ids)):
                raise ImportValidationError(
                    f"Allocation profile '{prof_name}' must include each apartment at most once."
                )

        if first.allocation_method == "per_mill":
            active_apartments = building_repo.list_apartments_for_building(
                bld.id, organization_id=org_id, active_only=True
            )
            active_apartment_ids = {apt.id for apt in active_apartments if apt.id is not None}
            supplied_apartment_ids = set(shared_apartment_ids)
            if (
                len(shared_apartment_ids) != len(supplied_apartment_ids)
                or supplied_apartment_ids != active_apartment_ids
            ):
                raise ImportValidationError(
                    f"Allocation profile '{prof_name}' must include each active apartment exactly once."
                )
            if sum((sh.share_value for sh in share_rows), Decimal("0")) != Decimal("1000"):
                raise ImportValidationError(
                    f"Allocation profile '{prof_name}' per-mill shares must total 1000."
                )

        existing = (
            existing_by_uuid.get(first.profile_public_uuid)
            if first.profile_public_uuid
            else None
        ) or existing_by_key.get((b_addr, prof_name))

        if existing is not None and existing.id is not None:
            if existing.building_id != bld.id:
                raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
            if (
                existing.default_collection_mode != first.default_collection_mode
                or existing.allocation_method != first.allocation_method
                or existing.closed_unit_owner_pct != first.closed_unit_owner_pct
                or existing.is_default != first.is_default
            ):
                existing = building_repo.update_allocation_profile(
                    replace(
                        existing,
                        allocation_method=first.allocation_method,
                        default_collection_mode=first.default_collection_mode,
                        closed_unit_owner_pct=first.closed_unit_owner_pct,
                        is_default=first.is_default,
                    ),
                    organization_id=org_id,
                )
                assert existing is not None and existing.id is not None
            updated = building_repo.replace_allocation_profile_shares(
                existing.id, share_records, organization_id=org_id
            )
            assert updated is not None
            profile_obj = updated
            existing_by_key[(b_addr, prof_name)] = updated
            existing_by_uuid[updated.public_uuid] = updated
        else:
            kwargs: dict[str, Any] = (
                {"public_uuid": first.profile_public_uuid} if first.profile_public_uuid else {}
            )
            created = building_repo.create_allocation_profile(
                AllocationProfileRecord(
                    organization_id=org_id,
                    building_id=bld.id,
                    name=prof_name,
                    code=first.profile_code,
                    allocation_method=first.allocation_method,
                    default_collection_mode=first.default_collection_mode,
                    closed_unit_owner_pct=first.closed_unit_owner_pct,
                    is_default=first.is_default,
                    shares=tuple(share_records),
                    **kwargs,
                )
            )
            profile_obj = created
            existing_by_key[(b_addr, prof_name)] = created
            existing_by_uuid[created.public_uuid] = created

        if first.allocation_method == "submeter" and profile_obj.id is not None:
            has_explicit_submeter = any(
                sh.is_submeter_participant is not None
                or sh.submeter_uuid is not None
                or sh.initial_reading is not None
                for sh in share_rows
            )
            if has_explicit_submeter or existing is None:
                initial_dates = {
                    r.submeter_uuid: r.reading_date
                    for r in bundle.meter_readings
                    if r.reading_type == "initial"
                }
                existing_meters = building_repo.list_submeters_for_building(
                    bld.id, organization_id=org_id, profile_id=profile_obj.id, active_only=False
                )
                meters_by_uuid = {m.public_uuid: m for m in existing_meters}
                meters_by_apt = {m.apartment_id: m for m in existing_meters if m.is_active}
                participants: list[SubmeterParticipantRecord] = []
                for sh, apt_id in zip(share_rows, shared_apartment_ids, strict=True):
                    if sh.is_submeter_participant is False:
                        continue
                    meter = (
                        meters_by_uuid.get(sh.submeter_uuid)
                        if sh.submeter_uuid
                        else meters_by_apt.get(apt_id)
                    )
                    if meter is not None and meter.apartment_id != apt_id:
                        raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
                    if meter is None and (sh.submeter_uuid is not None or sh.initial_reading is not None):
                        baseline = sh.initial_reading if sh.initial_reading is not None else Decimal("0.0000")
                        if baseline < Decimal("0"):
                            raise ImportValidationError("Η αρχική ένδειξη υπομετρητή δεν μπορεί να είναι αρνητική.")
                        m_date = initial_dates.get(sh.submeter_uuid or "", date(2020, 1, 1))
                        m_code = (sh.submeter_label or f"{prof_name}-{sh.apartment_name}").strip()[:80]
                        m_kwargs: dict[str, Any] = {"public_uuid": sh.submeter_uuid} if sh.submeter_uuid else {}
                        meter = building_repo.create_submeter(
                            SubmeterRecord(
                                organization_id=org_id,
                                building_id=bld.id,
                                apartment_id=apt_id,
                                profile_id=profile_obj.id,
                                meter_code=m_code,
                                unit="unit",
                                initial_reading=baseline,
                                initial_reading_date=m_date,
                                **m_kwargs,
                            )
                        )
                        assert meter.id is not None
                        has_reading_row = any(
                            r.submeter_uuid == meter.public_uuid and r.reading_type == "initial"
                            for r in bundle.meter_readings
                        )
                        if not has_reading_row:
                            building_repo.create_meter_reading_snapshot(
                                MeterReadingSnapshotRecord(
                                    organization_id=org_id,
                                    building_id=bld.id,
                                    apartment_id=apt_id,
                                    meter_id=meter.id,
                                    reading_date=m_date,
                                    current_reading=baseline,
                                    reading_type="initial",
                                    unit=meter.unit,
                                    is_frozen=True,
                                )
                            )
                        meters_by_uuid[meter.public_uuid] = meter
                        meters_by_apt[apt_id] = meter
                    elif meter is not None and sh.initial_reading is not None and meter.initial_reading != sh.initial_reading:
                        raise ImportValidationError("Η αρχική ένδειξη υπομετρητή διαφέρει από την αποθηκευμένη βάση.")
                    participants.append(
                        SubmeterParticipantRecord(
                            apartment_id=apt_id,
                            profile_id=profile_obj.id,
                            meter_id=meter.id if meter is not None else None,
                            is_active=True,
                        )
                    )
                updated_prof = building_repo.replace_submeter_participants(
                    profile_obj.id, participants, organization_id=org_id, building_id=bld.id
                )
                if updated_prof is not None:
                    existing_by_key[(b_addr, prof_name)] = updated_prof
                    existing_by_uuid[updated_prof.public_uuid] = updated_prof
        counts["allocation_shares_written"] += len(share_records)

    return existing_by_key


def upsert_leases(
    building_repo: BuildingRepositoryPort,
    bundle: WorkbookBundle,
    org_id: int,
    apt_by_key: dict[tuple[str, str], ApartmentRecord],
    counts: dict[str, int],
    *,
    protected_lease_ids: set[int],
) -> dict[int, list[LeaseRecord]]:
    """Upsert leases by `public_uuid` or `(apartment_id, tenant_name, start_date)`."""
    leases_by_apt: dict[int, list[LeaseRecord]] = defaultdict(list)
    by_uuid: dict[str, LeaseRecord] = {}
    by_nat: dict[tuple[int, str, date], LeaseRecord] = {}

    for apt in apt_by_key.values():
        assert apt.id is not None
        for ls in building_repo.list_leases_for_apartment(apt.id, organization_id=org_id):
            leases_by_apt[apt.id].append(ls)
            by_uuid[ls.public_uuid] = ls
            by_nat[(apt.id, ls.tenant_name, ls.start_date)] = ls

    ledger_leases = {
        row.lease_uuid for rows in (
            bundle.lease_rent_terms, bundle.lease_payers, bundle.rent_charges,
            bundle.rent_payments, bundle.deposit_movements,
        ) for row in rows
    }
    for row in bundle.leases:
        apt = apt_by_key.get((row.building_address, row.apartment_name))
        if apt is None or apt.id is None:
            raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
        existing = (by_uuid.get(row.public_uuid) if row.public_uuid else None) or by_nat.get(
            (apt.id, row.tenant_name, row.start_date)
        )
        if existing is not None:
            if existing.apartment_id != apt.id:
                raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
            if existing.id in protected_lease_ids:
                fields = ("start_date", "end_date", "monthly_rent", "currency", "deposit_amount", "is_active")
                if any(getattr(row, field) != getattr(existing, field) for field in fields):
                    raise ImportValidationError("Οι οικονομικοί όροι υπάρχουσας μίσθωσης απαιτούν ξεχωριστή έγκριση.")
            updated = building_repo.update_lease(
                replace(
                    existing,
                    tenant_name=row.tenant_name,
                    start_date=row.start_date,
                    end_date=row.end_date,
                    monthly_rent=row.monthly_rent,
                    currency=row.currency,
                    opening_balance=row.opening_balance,
                    deposit_amount=row.deposit_amount,
                    salutation_gender=row.salutation_gender,
                    extra_doorbell_name=row.extra_doorbell_name,
                    is_owner_occupied=row.is_owner_occupied,
                    is_active=row.is_active,
                    notes=row.notes,
                ),
                organization_id=org_id,
            )
            assert updated is not None
            lease_obj = updated
            leases_by_apt[apt.id] = [
                updated if ls.id == updated.id else ls for ls in leases_by_apt[apt.id]
            ]
            counts["leases_updated"] += 1
        else:
            kwargs: dict[str, Any] = {"public_uuid": row.public_uuid} if row.public_uuid else {}
            created = building_repo.create_lease(
                LeaseRecord(
                    organization_id=org_id,
                    apartment_id=apt.id,
                    tenant_name=row.tenant_name,
                    start_date=row.start_date,
                    end_date=row.end_date,
                    monthly_rent=row.monthly_rent,
                    currency=row.currency,
                    opening_balance=row.opening_balance,
                    deposit_amount=row.deposit_amount,
                    salutation_gender=row.salutation_gender,
                    extra_doorbell_name=row.extra_doorbell_name,
                    is_owner_occupied=row.is_owner_occupied,
                    is_active=row.is_active,
                    notes=row.notes,
                    **kwargs,
                )
            )
            lease_obj = created
            leases_by_apt[apt.id].append(created)
            counts["leases_created"] += 1

        by_uuid[lease_obj.public_uuid] = lease_obj
        by_nat[(apt.id, lease_obj.tenant_name, lease_obj.start_date)] = lease_obj
        assert lease_obj.id is not None
        if lease_obj.public_uuid not in ledger_leases and not building_repo.list_lease_payers(
            lease_obj.id, organization_id=org_id, active_only=False
        ):
            building_repo.create_lease_payer(
                LeasePayerRecord(
                    organization_id=org_id,
                    lease_id=lease_obj.id,
                    payer_name=lease_obj.tenant_name,
                    preferred_currency=lease_obj.currency,
                )
            )

    return leases_by_apt


def upsert_oil_purchases(
    building_repo: BuildingRepositoryPort,
    bundle: WorkbookBundle,
    org_id: int,
    bld_by_key: dict[str, BuildingRecord],
    counts: dict[str, int],
) -> dict[tuple[int, date], OilPurchaseRecord]:
    """Upsert oil delivery invoices by `public_uuid` or `(building_id, date, liters, total_cost)`."""
    by_uuid: dict[str, OilPurchaseRecord] = {}
    by_nat: dict[tuple[int, date, Decimal, Decimal], OilPurchaseRecord] = {}
    by_date: dict[tuple[int, date], OilPurchaseRecord] = {}
    for bld in bld_by_key.values():
        assert bld.id is not None
        for op in building_repo.list_oil_purchases(bld.id, organization_id=org_id):
            by_uuid[op.public_uuid] = op
            by_nat[(bld.id, op.purchase_date, op.liters, op.total_cost)] = op
            by_date[(bld.id, op.purchase_date)] = op

    for row in bundle.oil_purchases:
        bld = bld_by_key.get(row.building_address)
        if bld is None or bld.id is None:
            raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
        nat_key = (bld.id, row.purchase_date, row.liters, row.total_cost)
        existing = by_uuid.get(row.public_uuid) if row.public_uuid else None
        if existing is None and (not row.public_uuid or not bundle.oil_ledger_row_count):
            existing = by_nat.get(nat_key)
        if existing is not None:
            updated = building_repo.update_oil_purchase(
                replace(
                    existing,
                    purchase_date=row.purchase_date,
                    liters=row.liters,
                    price_per_liter=row.price_per_liter,
                    total_cost=row.total_cost,
                    supplier_name=row.supplier_name,
                    invoice_number=row.invoice_number,
                    billing_year=row.billing_year,
                    billing_month=row.billing_month,
                    remaining_liters=row.remaining_liters,
                    provider_paid_date=row.provider_paid_date,
                    notes=row.notes,
                ),
                organization_id=org_id,
            )
            assert updated is not None
            by_uuid[updated.public_uuid] = updated
            by_nat[nat_key] = updated
            by_date[(bld.id, updated.purchase_date)] = updated
            counts["oil_purchases_updated"] += 1
        else:
            kwargs: dict[str, Any] = {"public_uuid": row.public_uuid} if row.public_uuid else {}
            created = building_repo.create_oil_purchase(
                OilPurchaseRecord(
                    organization_id=org_id,
                    building_id=bld.id,
                    purchase_date=row.purchase_date,
                    liters=row.liters,
                    price_per_liter=row.price_per_liter,
                    total_cost=row.total_cost,
                    supplier_name=row.supplier_name,
                    invoice_number=row.invoice_number,
                    billing_year=row.billing_year,
                    billing_month=row.billing_month,
                    remaining_liters=row.remaining_liters,
                    provider_paid_date=row.provider_paid_date,
                    notes=row.notes,
                    **kwargs,
                )
            )
            by_uuid[created.public_uuid] = created
            by_nat[nat_key] = created
            by_date[(bld.id, created.purchase_date)] = created
            counts["oil_purchases_created"] += 1

    return by_date


def upsert_oil_balances(
    building_repo: BuildingRepositoryPort,
    bundle: WorkbookBundle,
    org_id: int,
    bld_by_key: dict[str, BuildingRecord],
    apt_by_key: dict[tuple[str, str], ApartmentRecord],
    leases_by_apt: dict[int, list[LeaseRecord]],
    oil_purchases_by_date: dict[tuple[int, date], OilPurchaseRecord],
    counts: dict[str, int],
) -> None:
    """Idempotently record oil tank balance snapshots."""
    by_uuid: dict[str, OilTankBalanceRecord] = {}
    purchases_by_uuid = {}
    by_nat: dict[tuple[int, datetime, str, int | None], OilTankBalanceRecord] = {}
    for bld in bld_by_key.values():
        assert bld.id is not None
        purchases_by_uuid.update({op.public_uuid: op for op in building_repo.list_oil_purchases(
            bld.id, organization_id=org_id,
        )})
        for ot in building_repo.list_oil_tank_balances(bld.id, organization_id=org_id):
            by_uuid[ot.public_uuid] = ot
            by_nat[(bld.id, _as_utc_dt(ot.measured_at), ot.measurement_type, ot.apartment_id)] = ot

    for row in bundle.oil_tank_balances:
        bld = bld_by_key.get(row.building_address)
        if bld is None or bld.id is None:
            raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
        apt_id: int | None = None
        lease_id: int | None = None
        if row.apartment_name:
            apt = apt_by_key.get((row.building_address, row.apartment_name))
            if apt is not None and apt.id is not None:
                apt_id = apt.id
                if row.lease_uuid:
                    lease = next((lease for lease in leases_by_apt.get(apt.id, ()) if lease.public_uuid == row.lease_uuid), None)
                    if lease is None:
                        raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
                    lease_id = lease.id
                elif row.tenant_name:
                    for ls in leases_by_apt.get(apt.id, ()):
                        if ls.tenant_name == row.tenant_name:
                            lease_id = ls.id
                            break
        ref_purchase_id: int | None = None
        if row.reference_purchase_uuid:
            purchase = purchases_by_uuid.get(row.reference_purchase_uuid)
            if purchase is not None and purchase.building_id != bld.id:
                raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
            ref_purchase_id = purchase.id if purchase is not None else None
        elif row.reference_purchase_date:
            op = oil_purchases_by_date.get((bld.id, row.reference_purchase_date))
            ref_purchase_id = op.id if op is not None else None

        source_purchase_id: int | None = None
        if row.source_purchase_uuid:
            src_purchase = purchases_by_uuid.get(row.source_purchase_uuid)
            if src_purchase is None or src_purchase.building_id != bld.id:
                raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
            source_purchase_id = src_purchase.id
        is_purchase_level = row.measurement_type in ("purchase_before", "purchase_after")
        if is_purchase_level != (source_purchase_id is not None):
            raise ImportValidationError(
                "Οι μετρήσεις purchase_before/purchase_after απαιτούν έγκυρη σύνδεση πηγής αγοράς."
            )

        measured_dt = _as_utc_dt(row.measured_at)
        nat_key = (bld.id, measured_dt, row.measurement_type, apt_id)
        if row.public_uuid in by_uuid or ((not row.public_uuid or not bundle.oil_ledger_row_count) and nat_key in by_nat):
            counts["oil_tank_balances_updated"] += 1
            continue

        kwargs: dict[str, Any] = {"public_uuid": row.public_uuid} if row.public_uuid else {}
        created = building_repo.record_oil_tank_balance(
            OilTankBalanceRecord(
                organization_id=org_id,
                building_id=bld.id,
                measured_at=measured_dt,
                level_cm=row.level_cm,
                liters=row.liters,
                unit_price=row.unit_price,
                estimated_value=row.estimated_value,
                measurement_type=row.measurement_type,
                apartment_id=apt_id,
                lease_id=lease_id,
                reference_purchase_id=ref_purchase_id,
                source_purchase_id=source_purchase_id,
                notes=row.notes,
                **kwargs,
            )
        )
        by_uuid[created.public_uuid] = created
        by_nat[nat_key] = created
        counts["oil_tank_balances_created"] += 1
