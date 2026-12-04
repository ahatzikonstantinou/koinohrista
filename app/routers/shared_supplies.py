from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.models import (
    Apartment, Building, MeterType, SharedSupply,
    SharedSupplyApartment, SharedSupplyBill, SharedSupplyReading, UtilitySupplyType,
)
from app.schemas import (
    MeterTypeCreate, MeterTypeResponse, MeterTypeUpdate,
    SharedSupplyBillCreate, SharedSupplyBillUpdate,
    SharedSupplyCreate, SharedSupplyUpdate,
    UtilitySupplyTypeCreate, UtilitySupplyTypeResponse,
)
from app.calculator import calculate_shared_supply_distribution

router = APIRouter()


@router.get("/api/supply-types", response_model=list[UtilitySupplyTypeResponse])
def list_supply_types(db: Session = Depends(get_db)):
    items = db.query(UtilitySupplyType).order_by(UtilitySupplyType.id).all()
    for it in items:
        it.can_delete = not bool(db.query(SharedSupply.id).filter(SharedSupply.supply_type_id == it.id).first())
    return items


@router.post("/api/supply-types", response_model=UtilitySupplyTypeResponse, status_code=201)
def create_supply_type(payload: UtilitySupplyTypeCreate, db: Session = Depends(get_db)):
    obj = UtilitySupplyType(name=payload.name.strip())
    db.add(obj)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Υπάρχει ήδη τύπος παροχής με αυτό το όνομα.")
    db.refresh(obj)
    return obj


@router.put("/api/supply-types/{type_id}", response_model=UtilitySupplyTypeResponse)
def update_supply_type(type_id: int, payload: UtilitySupplyTypeCreate, db: Session = Depends(get_db)):
    obj = db.get(UtilitySupplyType, type_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Ο τύπος παροχής δεν βρέθηκε.")
    obj.name = payload.name.strip()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Υπάρχει ήδη τύπος παροχής με αυτό το όνομα.")
    db.refresh(obj)
    obj.can_delete = not bool(db.query(SharedSupply.id).filter(SharedSupply.supply_type_id == obj.id).first())
    return obj


@router.delete("/api/supply-types/{type_id}", status_code=204)
def delete_supply_type(type_id: int, db: Session = Depends(get_db)):
    obj = db.get(UtilitySupplyType, type_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Ο τύπος παροχής δεν βρέθηκε.")
    if db.query(SharedSupply.id).filter(SharedSupply.supply_type_id == type_id).first():
        raise HTTPException(status_code=409, detail="Απαγορεύεται η διαγραφή: χρησιμοποιείται σε κοινή παροχή.")
    db.delete(obj)
    db.commit()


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


def _serialize_supply(db: Session, s: SharedSupply) -> dict:
    has_bills = bool(db.query(SharedSupplyBill.id).filter(SharedSupplyBill.shared_supply_id == s.id).first())
    return {
        "id": s.id, "building_id": s.building_id, "supply_type_id": s.supply_type_id,
        "supply_type_name": s.supply_type.name if s.supply_type else "",
        "meter_type_id": s.meter_type_id, "meter_type_name": s.meter_type.name if s.meter_type else "",
        "unit_name": s.meter_type.unit_name if s.meter_type else "",
        "uses_readings": bool(s.meter_type.uses_readings) if s.meter_type else True,
        "name": s.name, "notes": s.notes, "can_delete": not has_bills,
        "members": [
            {"id": m.id, "apartment_id": m.apartment_id, "apartment_name": m.apartment.name if m.apartment else "",
             "fixed_percentage": m.fixed_percentage, "sort_order": m.sort_order}
            for m in sorted(s.members, key=lambda x: (x.sort_order, x.id))
        ],
    }


@router.get("/api/shared-supplies")
def list_shared_supplies(building_id: int | None = Query(default=None), db: Session = Depends(get_db)):
    q = db.query(SharedSupply)
    if building_id is not None:
        q = q.filter(SharedSupply.building_id == building_id)
    return [_serialize_supply(db, s) for s in q.order_by(SharedSupply.building_id, SharedSupply.id).all()]


@router.post("/api/shared-supplies", status_code=201)
def create_shared_supply(payload: SharedSupplyCreate, db: Session = Depends(get_db)):
    if len(payload.members) < 2:
        raise HTTPException(status_code=400, detail="Απαιτούνται τουλάχιστον 2 διαμερίσματα.")
    supply = SharedSupply(
        building_id=payload.building_id, supply_type_id=payload.supply_type_id,
        meter_type_id=payload.meter_type_id, name=payload.name.strip(), notes=payload.notes,
    )
    db.add(supply)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Υπάρχει ήδη παροχή με αυτό το όνομα στο κτήριο.")
    for idx, m in enumerate(payload.members, start=1):
        db.add(SharedSupplyApartment(
            shared_supply_id=supply.id, apartment_id=m.apartment_id,
            fixed_percentage=m.fixed_percentage, sort_order=m.sort_order or idx,
        ))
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
    for k, v in values.items():
        setattr(supply, k, v.strip() if isinstance(v, str) else v)
    if members_data is not None:
        if len(members_data) < 2:
            raise HTTPException(status_code=400, detail="Απαιτούνται τουλάχιστον 2 διαμερίσματα.")
        db.query(SharedSupplyApartment).filter(SharedSupplyApartment.shared_supply_id == supply.id).delete()
        for idx, m in enumerate(members_data, start=1):
            db.add(SharedSupplyApartment(
                shared_supply_id=supply.id, apartment_id=m["apartment_id"],
                fixed_percentage=m.get("fixed_percentage", 0), sort_order=m.get("sort_order") or idx,
            ))
    db.commit()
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


@router.get("/api/shared-supplies/{supply_id}/bills")
def list_shared_supply_bills(supply_id: int, db: Session = Depends(get_db)):
    supply = db.get(SharedSupply, supply_id)
    if not supply:
        raise HTTPException(status_code=404, detail="Η παροχή δεν βρέθηκε.")
    bills = db.query(SharedSupplyBill).filter(SharedSupplyBill.shared_supply_id == supply_id).order_by(SharedSupplyBill.bill_date.asc(), SharedSupplyBill.id.asc()).all()
    calc_map = {item["bill_id"]: item for item in calculate_shared_supply_distribution(supply, bills)}
    return [
        {
            "id": b.id, "shared_supply_id": b.shared_supply_id, "bill_type": b.bill_type,
            "bill_date": b.bill_date, "period_from": b.period_from, "period_to": b.period_to,
            "issue_date": b.issue_date, "due_date": b.due_date, "amount": b.amount,
            "payment_date": b.payment_date, "breakdown": calc_map.get(b.id, {}).get("breakdown", []),
        }
        for b in reversed(bills)
    ]


@router.post("/api/shared-supplies/{supply_id}/bills", status_code=201)
def create_shared_supply_bill(supply_id: int, payload: SharedSupplyBillCreate, db: Session = Depends(get_db)):
    if not db.get(SharedSupply, supply_id):
        raise HTTPException(status_code=404, detail="Η παροχή δεν βρέθηκε.")
    bill = SharedSupplyBill(shared_supply_id=supply_id, **payload.model_dump(exclude={"readings"}))
    db.add(bill)
    db.flush()
    for r in payload.readings:
        db.add(SharedSupplyReading(bill_id=bill.id, apartment_id=r.apartment_id, meter_reading=r.meter_reading, paid_date=r.paid_date))
    db.commit()
    return {"id": bill.id}


@router.put("/api/shared-supply-bills/{bill_id}")
def update_shared_supply_bill(bill_id: int, payload: SharedSupplyBillUpdate, db: Session = Depends(get_db)):
    bill = db.get(SharedSupplyBill, bill_id)
    if not bill:
        raise HTTPException(status_code=404, detail="Ο λογαριασμός δεν βρέθηκε.")
    values = payload.model_dump(exclude_unset=True)
    readings_data = values.pop("readings", None)
    for k, v in values.items():
        setattr(bill, k, v)
    if readings_data is not None:
        db.query(SharedSupplyReading).filter(SharedSupplyReading.bill_id == bill.id).delete()
        for r in readings_data:
            db.add(SharedSupplyReading(
                bill_id=bill.id, apartment_id=r["apartment_id"],
                meter_reading=r.get("meter_reading", 0), paid_date=r.get("paid_date"),
            ))
    db.commit()
    return {"id": bill.id}


@router.delete("/api/shared-supply-bills/{bill_id}", status_code=204)
def delete_shared_supply_bill(bill_id: int, db: Session = Depends(get_db)):
    bill = db.get(SharedSupplyBill, bill_id)
    if not bill:
        raise HTTPException(status_code=404, detail="Ο λογαριασμός δεν βρέθηκε.")
    db.delete(bill)
    db.commit()
