from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.models import (
    AllocationProfile,
    AllocationProfileApartment,
    MeterType,
    SharedSupply,
    SharedSupplyApartment,
    SharedSupplyBill,
)
from app.routers.shared_supply_bills import _save_bill_snapshot, _serialize_bill  # noqa: F401
from app.schemas import (
    AllocationProfileCreate,
    AllocationProfileUpdate,
    MeterTypeCreate,
    MeterTypeResponse,
    MeterTypeUpdate,
    SharedSupplyCreate,
    SharedSupplyUpdate,
)

router = APIRouter()

VALID_ALLOCATION_MODES = {"fixed_pct", "closed_30_70", "meter_readings"}


def _validate_mode(mode: str) -> str:
    if mode not in VALID_ALLOCATION_MODES:
        raise HTTPException(
            status_code=400,
            detail=f"Μη έγκυρος τρόπος κατανομής '{mode}'. Επιτρέπονται: fixed_pct, closed_30_70, meter_readings.",
        )
    return mode


# ---------------------------------------------------------------------------
# Meter Types
# ---------------------------------------------------------------------------


@router.get("/api/meter-types", response_model=list[MeterTypeResponse])
def list_meter_types(db: Session = Depends(get_db)):
    items = db.query(MeterType).order_by(MeterType.id).all()
    for it in items:
        it.can_delete = not bool(db.query(SharedSupply.id).filter(SharedSupply.meter_type_id == it.id).first())
    return items


@router.post("/api/meter-types", response_model=MeterTypeResponse, status_code=201)
def create_meter_type(payload: MeterTypeCreate, db: Session = Depends(get_db)):
    obj = MeterType(name=payload.name.strip(), unit_name=payload.unit_name.strip(), uses_readings=payload.uses_readings)
    db.add(obj)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Υπάρχει ήδη τύπος μετρητή με αυτό το όνομα.")
    db.refresh(obj)
    return obj


@router.put("/api/meter-types/{meter_id}", response_model=MeterTypeResponse)
def update_meter_type(meter_id: int, payload: MeterTypeUpdate, db: Session = Depends(get_db)):
    obj = db.get(MeterType, meter_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Ο τύπος μετρητή δεν βρέθηκε.")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(obj, k, v.strip() if isinstance(v, str) else v)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Υπάρχει ήδη τύπος μετρητή με αυτό το όνομα.")
    db.refresh(obj)
    obj.can_delete = not bool(db.query(SharedSupply.id).filter(SharedSupply.meter_type_id == obj.id).first())
    return obj


@router.delete("/api/meter-types/{meter_id}", status_code=204)
def delete_meter_type(meter_id: int, db: Session = Depends(get_db)):
    obj = db.get(MeterType, meter_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Ο τύπος μετρητή δεν βρέθηκε.")
    if db.query(SharedSupply.id).filter(SharedSupply.meter_type_id == meter_id).first():
        raise HTTPException(status_code=409, detail="Απαγορεύεται η διαγραφή: χρησιμοποιείται σε κοινή παροχή.")
    db.delete(obj)
    db.commit()


# ---------------------------------------------------------------------------
# Allocation Profiles CRUD
# ---------------------------------------------------------------------------


def _serialize_profile(db: Session, p: AllocationProfile) -> dict:
    in_use = bool(db.query(SharedSupply.id).filter(SharedSupply.allocation_profile_id == p.id).first())
    return {
        "id": p.id,
        "building_id": p.building_id,
        "name": p.name,
        "allocation_mode": p.allocation_mode,
        "closed_owner_pct": p.closed_owner_pct if p.closed_owner_pct is not None else Decimal("30.00"),
        "notes": p.notes,
        "can_delete": not in_use,
        "members": [
            {
                "id": m.id,
                "apartment_id": m.apartment_id,
                "apartment_name": m.apartment.name if m.apartment else "",
                "share_value": m.share_value,
                "sort_order": m.sort_order,
            }
            for m in sorted(p.members, key=lambda x: (x.sort_order, x.id))
        ],
    }


def _sync_profile_to_supplies(db: Session, profile: AllocationProfile) -> None:
    """Συγχρονίζει τα μέλη και το allocation_mode των συνδεδεμένων παροχών χωρίς αλλοίωση παλιών bill snapshots."""
    linked_supplies = (
        db.query(SharedSupply)
        .filter(SharedSupply.allocation_profile_id == profile.id)
        .all()
    )
    profile_members = sorted(profile.members, key=lambda x: (x.sort_order, x.id))
    for supply in linked_supplies:
        supply.allocation_mode = profile.allocation_mode
        if profile.allocation_mode != "meter_readings":
            supply.meter_type_id = None
        db.query(SharedSupplyApartment).filter(SharedSupplyApartment.shared_supply_id == supply.id).delete()
        for idx, pm in enumerate(profile_members, start=1):
            db.add(
                SharedSupplyApartment(
                    shared_supply_id=supply.id,
                    apartment_id=pm.apartment_id,
                    fixed_percentage=pm.share_value,
                    sort_order=pm.sort_order or idx,
                )
            )


@router.get("/api/allocation-profiles")
def list_allocation_profiles(building_id: int | None = Query(default=None), db: Session = Depends(get_db)):
    q = db.query(AllocationProfile)
    if building_id is not None:
        q = q.filter(AllocationProfile.building_id == building_id)
    return [_serialize_profile(db, p) for p in q.order_by(AllocationProfile.building_id, AllocationProfile.id).all()]


@router.post("/api/allocation-profiles", status_code=201)
def create_allocation_profile(payload: AllocationProfileCreate, db: Session = Depends(get_db)):
    _validate_mode(payload.allocation_mode)
    profile = AllocationProfile(
        building_id=payload.building_id,
        name=payload.name.strip(),
        allocation_mode=payload.allocation_mode,
        closed_owner_pct=payload.closed_owner_pct,
        notes=payload.notes,
    )
    db.add(profile)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Υπάρχει ήδη προφίλ κατανομής με αυτό το όνομα στο κτήριο.")

    for idx, m in enumerate(payload.members, start=1):
        db.add(
            AllocationProfileApartment(
                profile_id=profile.id,
                apartment_id=m.apartment_id,
                share_value=m.share_value,
                sort_order=m.sort_order or idx,
            )
        )
    db.commit()
    db.refresh(profile)
    return _serialize_profile(db, profile)


@router.put("/api/allocation-profiles/{profile_id}")
def update_allocation_profile(profile_id: int, payload: AllocationProfileUpdate, db: Session = Depends(get_db)):
    profile = db.get(AllocationProfile, profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Το προφίλ κατανομής δεν βρέθηκε.")

    values = payload.model_dump(exclude_unset=True)
    members_data = values.pop("members", None)
    if "closed_owner_pct" in values and values["closed_owner_pct"] is None:
        values.pop("closed_owner_pct")
    if "allocation_mode" in values and values["allocation_mode"] is not None:
        _validate_mode(values["allocation_mode"])
    for k, v in values.items():
        setattr(profile, k, v.strip() if isinstance(v, str) else v)

    if members_data is not None:
        db.query(AllocationProfileApartment).filter(AllocationProfileApartment.profile_id == profile.id).delete()
        db.flush()
        for idx, m in enumerate(members_data, start=1):
            db.add(
                AllocationProfileApartment(
                    profile_id=profile.id,
                    apartment_id=m["apartment_id"],
                    share_value=m.get("share_value", Decimal("0.0000")),
                    sort_order=m.get("sort_order") or idx,
                )
            )
        db.flush()
        db.refresh(profile)

    try:
        _sync_profile_to_supplies(db, profile)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Υπάρχει ήδη προφίλ κατανομής με αυτό το όνομα στο κτήριο.")

    db.refresh(profile)
    return _serialize_profile(db, profile)


@router.delete("/api/allocation-profiles/{profile_id}", status_code=204)
def delete_allocation_profile(profile_id: int, db: Session = Depends(get_db)):
    profile = db.get(AllocationProfile, profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Το προφίλ κατανομής δεν βρέθηκε.")
    if db.query(SharedSupply.id).filter(SharedSupply.allocation_profile_id == profile_id).first():
        raise HTTPException(status_code=409, detail="Απαγορεύεται η διαγραφή: χρησιμοποιείται από ενεργή παροχή.")
    db.delete(profile)
    db.commit()


# ---------------------------------------------------------------------------
# Shared Supplies CRUD
# ---------------------------------------------------------------------------


def _serialize_supply(db: Session, s: SharedSupply) -> dict:
    has_bills = bool(db.query(SharedSupplyBill.id).filter(SharedSupplyBill.shared_supply_id == s.id).first())
    profile = s.allocation_profile
    eff_mode = profile.allocation_mode if profile else s.allocation_mode
    eff_closed_pct = (
        profile.closed_owner_pct
        if profile and profile.closed_owner_pct is not None
        else Decimal("30.00")
    )
    if profile and profile.members:
        serialized_members = [
            {
                "id": m.id,
                "apartment_id": m.apartment_id,
                "apartment_name": m.apartment.name if m.apartment else "",
                "fixed_percentage": m.share_value,
                "sort_order": m.sort_order,
            }
            for m in sorted(profile.members, key=lambda x: (x.sort_order, x.id))
        ]
    else:
        serialized_members = [
            {
                "id": m.id,
                "apartment_id": m.apartment_id,
                "apartment_name": m.apartment.name if m.apartment else "",
                "fixed_percentage": m.fixed_percentage,
                "sort_order": m.sort_order,
            }
            for m in sorted(s.members, key=lambda x: (x.sort_order, x.id))
        ]
    return {
        "id": s.id,
        "building_id": s.building_id,
        "supply_type_id": s.supply_type_id,
        "supply_type_name": s.supply_type.name if s.supply_type else "",
        "meter_type_id": s.meter_type_id,
        "meter_type_name": s.meter_type.name if s.meter_type else "",
        "unit_name": s.meter_type.unit_name if s.meter_type else "",
        "uses_readings": eff_mode == "meter_readings",
        "allocation_profile_id": s.allocation_profile_id,
        "allocation_profile_name": profile.name if profile else None,
        "allocation_mode": eff_mode,
        "closed_owner_pct": eff_closed_pct,
        "include_in_monthly_sheet": bool(s.include_in_monthly_sheet),
        "is_oil": bool(s.is_oil),
        "is_active": bool(s.is_active),
        "sort_order": s.sort_order,
        "name": s.name,
        "notes": s.notes,
        "can_delete": not has_bills,
        "members": serialized_members,
    }


@router.get("/api/shared-supplies")
def list_shared_supplies(building_id: int | None = Query(default=None), db: Session = Depends(get_db)):
    q = db.query(SharedSupply)
    if building_id is not None:
        q = q.filter(SharedSupply.building_id == building_id)
    return [
        _serialize_supply(db, s)
        for s in q.order_by(SharedSupply.building_id, SharedSupply.sort_order, SharedSupply.id).all()
    ]


@router.post("/api/shared-supplies", status_code=201)
def create_shared_supply(payload: SharedSupplyCreate, db: Session = Depends(get_db)):
    mode = _validate_mode(payload.allocation_mode)
    profile = None
    if payload.allocation_profile_id is not None:
        profile = db.get(AllocationProfile, payload.allocation_profile_id)
        if not profile:
            raise HTTPException(status_code=404, detail="Το προφίλ κατανομής δεν βρέθηκε.")
        mode = profile.allocation_mode

    if profile is not None and profile.members:
        members_to_add = [
            (pm.apartment_id, pm.share_value, pm.sort_order or idx)
            for idx, pm in enumerate(sorted(profile.members, key=lambda x: (x.sort_order, x.id)), start=1)
        ]
    else:
        members_to_add = [
            (m.apartment_id, m.fixed_percentage, m.sort_order or idx)
            for idx, m in enumerate(payload.members, start=1)
        ]

    if len(members_to_add) < 1:
        raise HTTPException(status_code=400, detail="Απαιτείται τουλάχιστον 1 διαμέρισμα.")

    meter_type_id = payload.meter_type_id if mode == "meter_readings" else None

    supply = SharedSupply(
        building_id=payload.building_id,
        supply_type_id=payload.supply_type_id,
        meter_type_id=meter_type_id,
        allocation_profile_id=payload.allocation_profile_id,
        name=payload.name.strip(),
        allocation_mode=mode,
        include_in_monthly_sheet=payload.include_in_monthly_sheet,
        is_oil=payload.is_oil,
        is_active=payload.is_active,
        sort_order=payload.sort_order,
        notes=payload.notes,
    )
    db.add(supply)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Υπάρχει ήδη παροχή με αυτό το όνομα στο κτήριο.")

    for apt_id, pct, s_ord in members_to_add:
        db.add(
            SharedSupplyApartment(
                shared_supply_id=supply.id,
                apartment_id=apt_id,
                fixed_percentage=pct,
                sort_order=s_ord,
            )
        )
    db.commit()
    db.refresh(supply)
    return _serialize_supply(db, supply)


@router.put("/api/shared-supplies/{supply_id}")
def update_shared_supply(supply_id: int, payload: SharedSupplyUpdate, db: Session = Depends(get_db)):
    supply = db.get(SharedSupply, supply_id)
    if not supply:
        raise HTTPException(status_code=404, detail="Η παροχή δεν βρέθηκε.")
    values = payload.model_dump(exclude_unset=True)
    members_data = values.pop("members", None)
    if "closed_owner_pct" in values and values["closed_owner_pct"] is None:
        values.pop("closed_owner_pct")
    if "allocation_mode" in values and values["allocation_mode"] is not None:
        _validate_mode(values["allocation_mode"])

    for k, v in values.items():
        setattr(supply, k, v.strip() if isinstance(v, str) else v)

    if supply.allocation_profile_id is not None:
        profile = db.get(AllocationProfile, supply.allocation_profile_id)
        if not profile:
            raise HTTPException(status_code=404, detail="Το προφίλ κατανομής δεν βρέθηκε.")
        supply.allocation_mode = profile.allocation_mode
        if profile.members:
            db.query(SharedSupplyApartment).filter(SharedSupplyApartment.shared_supply_id == supply.id).delete()
            for idx, pm in enumerate(sorted(profile.members, key=lambda x: (x.sort_order, x.id)), start=1):
                db.add(
                    SharedSupplyApartment(
                        shared_supply_id=supply.id,
                        apartment_id=pm.apartment_id,
                        fixed_percentage=pm.share_value,
                        sort_order=pm.sort_order or idx,
                    )
                )
    elif members_data is not None:
        if len(members_data) < 1:
            raise HTTPException(status_code=400, detail="Απαιτείται τουλάχιστον 1 διαμέρισμα.")
        db.query(SharedSupplyApartment).filter(SharedSupplyApartment.shared_supply_id == supply.id).delete()
        for idx, m in enumerate(members_data, start=1):
            db.add(
                SharedSupplyApartment(
                    shared_supply_id=supply.id,
                    apartment_id=m["apartment_id"],
                    fixed_percentage=m.get("fixed_percentage", Decimal("0.0000")),
                    sort_order=m.get("sort_order") or idx,
                )
            )

    if supply.allocation_mode != "meter_readings":
        supply.meter_type_id = None

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Υπάρχει ήδη παροχή με αυτό το όνομα στο κτήριο.")
    db.refresh(supply)
    return _serialize_supply(db, supply)


@router.delete("/api/shared-supplies/{supply_id}", status_code=204)
def delete_shared_supply(supply_id: int, db: Session = Depends(get_db)):
    supply = db.get(SharedSupply, supply_id)
    if not supply:
        raise HTTPException(status_code=404, detail="Η παροχή δεν βρέθηκε.")
    if db.query(SharedSupplyBill.id).filter(SharedSupplyBill.shared_supply_id == supply_id).first():
        raise HTTPException(status_code=409, detail="Απαγορεύεται η διαγραφή: υπάρχουν λογαριασμοί.")
    db.delete(supply)
    db.commit()
