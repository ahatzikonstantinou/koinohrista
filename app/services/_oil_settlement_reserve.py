"""Reserve fund ledger summary & manual CRUD helpers for ``OilSettlementService``.

Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

from app.domain.building import BuildingRecord, LeaseRecord, ReserveFundEntryRecord
from app.engines._common import EngineValidationError, quantize_money, to_decimal
from app.engines.escrow_deposit_engine import (
    VALID_RESERVE_ENTRY_TYPES,
    VALID_RESERVE_PARTY_TYPES,
    calculate_reserve_fund_balance,
)
from app.iam.interfaces import SiloAccessDeniedError
from app.repositories.interfaces import BuildingRepositoryPort
from app.services._oil_helpers import OilConflictError, OilValidationError, clean_optional_text
from app.services._oil_settlement_helpers import (
    ReserveFundEntryView,
    ReserveFundSummaryView,
    reserve_entry_audit_snapshot,
)
from app.services._property_auth import normalize_uuid_or_404
from app.services._property_helpers import UNSET

_ZERO = Decimal("0.00")


def project_reserve_entries(
    *,
    building_repo: BuildingRepositoryPort,
    org_id: int,
    bld: BuildingRecord,
    entries: list[ReserveFundEntryRecord],
) -> tuple[ReserveFundEntryView, ...]:
    """Attach public UUIDs for apartment, lease, payer, and linked settlement."""
    assert bld.id is not None
    apts = {
        a.id: a.public_uuid
        for a in building_repo.list_apartments_for_building(bld.id, organization_id=org_id, active_only=False)
        if a.id
    }
    settlements = {
        s.id: s.public_uuid
        for s in building_repo.list_oil_tank_settlements(organization_id=org_id, building_id=bld.id)
        if s.id
    }
    lease_cache: dict[int, LeaseRecord | None] = {}
    payer_cache: dict[int, str | None] = {}
    views: list[ReserveFundEntryView] = []
    for e in entries:
        l_uuid: str | None = None
        lp_uuid: str | None = None
        if e.lease_id is not None:
            if e.lease_id not in lease_cache:
                lease_cache[e.lease_id] = building_repo.get_lease_by_id(e.lease_id, organization_id=org_id)
            ls = lease_cache[e.lease_id]
            l_uuid = ls.public_uuid if ls is not None else None
            if e.lease_payer_id is not None:
                if e.lease_payer_id not in payer_cache:
                    for p in building_repo.list_lease_payers(e.lease_id, organization_id=org_id, active_only=False):
                        if p.id is not None:
                            payer_cache[p.id] = p.public_uuid
                lp_uuid = payer_cache.get(e.lease_payer_id)
        views.append(
            ReserveFundEntryView(
                entry=e,
                building_uuid=bld.public_uuid,
                apartment_uuid=apts.get(e.apartment_id) if e.apartment_id is not None else None,
                lease_uuid=l_uuid,
                lease_payer_uuid=lp_uuid,
                settlement_uuid=settlements.get(e.oil_tank_settlement_id) if e.oil_tank_settlement_id is not None else None,
            )
        )
    return tuple(views)


def build_reserve_fund_summary(
    *,
    building_repo: BuildingRepositoryPort,
    org_id: int,
    bld: BuildingRecord,
    as_of_date: date | None = None,
    target_minimum_balance: Decimal | int | str | float | None = None,
) -> ReserveFundSummaryView:
    assert bld.id is not None
    entries = building_repo.list_reserve_fund_entries(organization_id=org_id, building_id=bld.id)
    try:
        bal = calculate_reserve_fund_balance(
            bld.initial_reserve_fund,
            entries,
            as_of_date=as_of_date,
            target_minimum_balance=target_minimum_balance,
        )
    except EngineValidationError as exc:
        raise OilValidationError(str(exc)) from exc
    return ReserveFundSummaryView(
        building_uuid=bld.public_uuid,
        currency=bld.base_currency.strip().upper(),
        balance=bal,
        entries=project_reserve_entries(building_repo=building_repo, org_id=org_id, bld=bld, entries=entries),
    )


def create_manual_reserve_entry(
    *,
    building_repo: BuildingRepositoryPort,
    audit_fn: Callable[..., None],
    org_id: int,
    user_id: int,
    bld: BuildingRecord,
    entry_date: date,
    entry_type: str,
    amount: Decimal | int | str | float,
    party_type: str = "building",
    apartment_uuid: str | None = None,
    lease_uuid: str | None = None,
    lease_payer_uuid: str | None = None,
    description: str = "",
    notes: str | None = None,
    manual_override: bool = True,
    ip_address: str | None = None,
) -> ReserveFundEntryView:
    assert bld.id is not None
    if entry_type not in VALID_RESERVE_ENTRY_TYPES:
        raise OilValidationError(f"Invalid reserve entry_type {entry_type!r}.")
    if party_type not in VALID_RESERVE_PARTY_TYPES:
        raise OilValidationError(f"Invalid reserve party_type {party_type!r}.")
    currency = bld.base_currency.strip().upper()
    try:
        amt = quantize_money(to_decimal(amount, field_name="amount"), currency=currency)
    except EngineValidationError as exc:
        raise OilValidationError(str(exc)) from exc
    if amt <= _ZERO:
        raise OilValidationError("Reserve fund entry amount must be strictly positive.")

    apt_id: int | None = None
    if apartment_uuid is not None:
        apt = building_repo.get_apartment_by_uuid(normalize_uuid_or_404(apartment_uuid), organization_id=org_id)
        if apt is None or apt.id is None or apt.building_id != bld.id:
            raise SiloAccessDeniedError("Target not found.")
        apt_id = apt.id
    lease_id: int | None = None
    if lease_uuid is not None:
        lease = building_repo.get_lease_by_uuid(normalize_uuid_or_404(lease_uuid), organization_id=org_id)
        if lease is None or lease.id is None:
            raise SiloAccessDeniedError("Target not found.")
        apt_l = building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org_id)
        if apt_l is None or apt_l.id is None or apt_l.building_id != bld.id:
            raise SiloAccessDeniedError("Target not found.")
        lease_id = lease.id
        if apt_id is None:
            apt_id = apt_l.id
        elif apt_id != apt_l.id:
            raise SiloAccessDeniedError("Target not found.")
    payer_id: int | None = None
    if lease_payer_uuid is not None:
        lp = building_repo.get_lease_payer_by_uuid(normalize_uuid_or_404(lease_payer_uuid), organization_id=org_id)
        if lp is None or lp.id is None or (lease_id is not None and lp.lease_id != lease_id):
            raise SiloAccessDeniedError("Target not found.")
        payer_id = lp.id

    created = building_repo.create_reserve_fund_entry(
        ReserveFundEntryRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=apt_id,
            lease_id=lease_id,
            lease_payer_id=payer_id,
            entry_date=entry_date,
            entry_type=entry_type,
            party_type=party_type,
            source_type="manual",
            currency=currency,
            amount=amt,
            manual_override=manual_override,
            description=description.strip(),
            notes=clean_optional_text(notes),
            created_by_user_id=user_id,
        )
    )
    audit_fn(
        org_id=org_id,
        user_id=user_id,
        action="reserve_fund_entry.create",
        entity_type="reserve_fund_entry",
        entity_uuid=created.public_uuid,
        ip=ip_address,
        new_val=reserve_entry_audit_snapshot(created, building_uuid=bld.public_uuid),
    )
    return project_reserve_entries(building_repo=building_repo, org_id=org_id, bld=bld, entries=[created])[0]


def update_manual_reserve_entry(
    *,
    building_repo: BuildingRepositoryPort,
    audit_fn: Callable[..., None],
    org_id: int,
    user_id: int,
    bld: BuildingRecord,
    entry_uuid: str,
    entry_date: Any = UNSET,
    entry_type: Any = UNSET,
    amount: Any = UNSET,
    party_type: Any = UNSET,
    description: Any = UNSET,
    notes: Any = UNSET,
    manual_override: Any = UNSET,
    force_manual_override: bool = False,
    ip_address: str | None = None,
) -> ReserveFundEntryView:
    assert bld.id is not None
    existing = building_repo.get_reserve_fund_entry_by_uuid(
        normalize_uuid_or_404(entry_uuid), organization_id=org_id
    )
    if existing is None or existing.building_id != bld.id:
        raise SiloAccessDeniedError("Target not found.")
    if existing.payment_id is not None:
        raise OilConflictError("Reserve fund entry linked to a payment cannot be edited directly.")
    if existing.oil_tank_settlement_id is not None and not force_manual_override:
        raise OilConflictError(
            "Reserve fund entry is coupled to an oil tank settlement; edit the settlement or enable manual override."
        )

    new_type = existing.entry_type if entry_type is UNSET or entry_type is None else str(entry_type)
    if new_type not in VALID_RESERVE_ENTRY_TYPES:
        raise OilValidationError(f"Invalid reserve entry_type {new_type!r}.")
    new_party = existing.party_type if party_type is UNSET or party_type is None else str(party_type)
    if new_party not in VALID_RESERVE_PARTY_TYPES:
        raise OilValidationError(f"Invalid reserve party_type {new_party!r}.")
    try:
        new_amt = (
            existing.amount
            if amount is UNSET or amount is None
            else quantize_money(to_decimal(amount, field_name="amount"), currency=existing.currency)
        )
    except EngineValidationError as exc:
        raise OilValidationError(str(exc)) from exc
    if new_amt <= _ZERO:
        raise OilValidationError("Reserve fund entry amount must be strictly positive.")

    eff_override = (
        True
        if force_manual_override
        else (existing.manual_override if manual_override is UNSET else bool(manual_override))
    )
    updated = building_repo.update_reserve_fund_entry(
        replace(
            existing,
            entry_date=existing.entry_date if entry_date is UNSET or entry_date is None else entry_date,
            entry_type=new_type,
            party_type=new_party,
            amount=new_amt,
            manual_override=eff_override,
            description=existing.description if description is UNSET or description is None else str(description).strip(),
            notes=existing.notes if notes is UNSET else clean_optional_text(notes),
        ),
        organization_id=org_id,
    )
    if updated is None:
        raise SiloAccessDeniedError("Target not found.")
    if existing.oil_tank_settlement_id is not None and force_manual_override:
        parent = building_repo.get_oil_tank_settlement_by_id(existing.oil_tank_settlement_id, organization_id=org_id)
        if parent is not None and not parent.manual_override:
            building_repo.update_oil_tank_settlement(replace(parent, manual_override=True), organization_id=org_id)
    audit_fn(
        org_id=org_id,
        user_id=user_id,
        action="reserve_fund_entry.update",
        entity_type="reserve_fund_entry",
        entity_uuid=updated.public_uuid,
        ip=ip_address,
        old_val=reserve_entry_audit_snapshot(existing, building_uuid=bld.public_uuid),
        new_val=reserve_entry_audit_snapshot(updated, building_uuid=bld.public_uuid),
    )
    return project_reserve_entries(building_repo=building_repo, org_id=org_id, bld=bld, entries=[updated])[0]


def delete_manual_reserve_entry(
    *,
    building_repo: BuildingRepositoryPort,
    audit_fn: Callable[..., None],
    org_id: int,
    user_id: int,
    bld: BuildingRecord,
    entry_uuid: str,
    force_manual_override: bool = False,
    ip_address: str | None = None,
) -> None:
    assert bld.id is not None
    existing = building_repo.get_reserve_fund_entry_by_uuid(
        normalize_uuid_or_404(entry_uuid), organization_id=org_id
    )
    if existing is None or existing.building_id != bld.id:
        raise SiloAccessDeniedError("Target not found.")
    if existing.payment_id is not None:
        raise OilConflictError("Reserve fund entry linked to a payment cannot be deleted directly.")
    if existing.oil_tank_settlement_id is not None and not force_manual_override:
        raise OilConflictError(
            "Reserve fund entry is coupled to an oil tank settlement; edit the settlement or enable manual override."
        )
    if not building_repo.delete_reserve_fund_entry(existing.public_uuid, organization_id=org_id):
        raise SiloAccessDeniedError("Target not found.")
    if existing.oil_tank_settlement_id is not None and force_manual_override:
        parent = building_repo.get_oil_tank_settlement_by_id(existing.oil_tank_settlement_id, organization_id=org_id)
        if parent is not None and not parent.manual_override:
            building_repo.update_oil_tank_settlement(replace(parent, manual_override=True), organization_id=org_id)
    audit_fn(
        org_id=org_id,
        user_id=user_id,
        action="reserve_fund_entry.delete",
        entity_type="reserve_fund_entry",
        entity_uuid=existing.public_uuid,
        ip=ip_address,
        old_val=reserve_entry_audit_snapshot(existing, building_uuid=bld.public_uuid),
    )
