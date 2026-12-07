from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from pydantic import BaseModel

from app.database import get_db
from app.models.models import (
    Apartment, Building, Lease, MonthlySetting, OilPayment,
    OilPurchase, OilPurchaseAllocation, OilTankBalance,
    Receipt, SharedSupply, SharedSupplyBill, TenantPayment,
)
from app.schemas import (
    ApartmentCreate, ApartmentResponse, ApartmentUpdate,
    BuildingCreate, BuildingResponse, BuildingUpdate,
)
from app.i18n_loader import (
    get_system_currency,
    list_available_locales,
    set_system_currency,
    SUPPORTED_CURRENCIES
)

router = APIRouter()


def _building_has_links(db: Session, building_id: int) -> bool:
    return bool(
        db.query(Apartment.id).filter(Apartment.building_id == building_id).first()
        or db.query(SharedSupply.id).filter(SharedSupply.building_id == building_id).first()
        or db.query(SharedSupplyBill.id).filter(SharedSupplyBill.building_id == building_id).first()
        or db.query(OilPurchase.id).filter(OilPurchase.building_id == building_id).first()
        or db.query(MonthlySetting.id).filter(MonthlySetting.building_id == building_id).first()
    )


def _apartment_has_links(db: Session, apartment_id: int) -> bool:
    return bool(
        db.query(Lease.id).filter(Lease.apartment_id == apartment_id).first()
        or db.query(TenantPayment.id).filter(TenantPayment.apartment_id == apartment_id).first()
        or db.query(Receipt.id).filter(Receipt.apartment_id == apartment_id).first()
        or db.query(OilPurchaseAllocation.id).filter(OilPurchaseAllocation.apartment_id == apartment_id).first()
        or db.query(OilPayment.id).filter(OilPayment.apartment_id == apartment_id).first()
        or db.query(OilTankBalance.id).filter(OilTankBalance.apartment_id == apartment_id).first()
    )


@router.get("/api/buildings", response_model=list[BuildingResponse])
def list_buildings(db: Session = Depends(get_db)):
    items = db.query(Building).order_by(Building.id).all()
    for b in items:
        b.can_delete = not _building_has_links(db, b.id)
    return items


@router.post("/api/buildings", response_model=BuildingResponse, status_code=201)
def create_building(payload: BuildingCreate, db: Session = Depends(get_db)):
    building = Building(**payload.model_dump())
    db.add(building)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Υπάρχει ήδη κτήριο με αυτό το όνομα.")
    db.refresh(building)
    return building


@router.put("/api/buildings/{building_id}", response_model=BuildingResponse)
def update_building(building_id: int, payload: BuildingUpdate, db: Session = Depends(get_db)):
    building = db.get(Building, building_id)
    if not building:
        raise HTTPException(status_code=404, detail="Το κτήριο δεν βρέθηκε.")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(building, field, value)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Υπάρχει ήδη κτήριο με αυτό το όνομα.")
    db.refresh(building)
    return building

@router.delete("/api/buildings/{building_id}", status_code=204)
def delete_building(building_id: int, db: Session = Depends(get_db)):
    building = db.get(Building, building_id)
    if not building:
        raise HTTPException(status_code=404, detail="Το κτήριο δεν βρέθηκε.")
    if _building_has_links(db, building_id):
        raise HTTPException(
            status_code=409,
            detail="Απαγορεύεται η διαγραφή: υπάρχουν συνδεδεμένα διαμερίσματα, λογαριασμοί ή αγορές πετρελαίου.",
        )
    db.delete(building)
    db.commit()


@router.get("/api/apartments", response_model=list[ApartmentResponse])
def list_apartments(building_id: int | None = Query(default=None), db: Session = Depends(get_db)):
    q = db.query(Apartment)
    if building_id is not None:
        q = q.filter(Apartment.building_id == building_id)
    items = q.order_by(Apartment.building_id, Apartment.sort_order, Apartment.id).all()
    for a in items:
        a.can_delete = not _apartment_has_links(db, a.id)
    return items


@router.post("/api/apartments", response_model=ApartmentResponse, status_code=201)
def create_apartment(payload: ApartmentCreate, db: Session = Depends(get_db)):
    if not db.get(Building, payload.building_id):
        raise HTTPException(status_code=404, detail="Το επιλεγμένο κτήριο δεν βρέθηκε.")
    apt = Apartment(**payload.model_dump())
    db.add(apt)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Υπάρχει ήδη διαμέρισμα με αυτό το όνομα στο κτήριο.")
    db.refresh(apt)
    return apt


@router.put("/api/apartments/{apartment_id}", response_model=ApartmentResponse)
def update_apartment(apartment_id: int, payload: ApartmentUpdate, db: Session = Depends(get_db)):
    apt = db.get(Apartment, apartment_id)
    if not apt:
        raise HTTPException(status_code=404, detail="Το διαμέρισμα δεν βρέθηκε.")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(apt, field, value)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Υπάρχει ήδη διαμέρισμα με αυτό το όνομα στο κτήριο.")
    db.refresh(apt)
    return apt

@router.delete("/api/apartments/{apartment_id}", status_code=204)
def delete_apartment(apartment_id: int, db: Session = Depends(get_db)):
    apt = db.get(Apartment, apartment_id)
    if not apt:
        raise HTTPException(status_code=404, detail="Το διαμέρισμα δεν βρέθηκε.")
    if _apartment_has_links(db, apartment_id):
        raise HTTPException(
            status_code=409,
            detail="Απαγορεύεται η διαγραφή: υπάρχουν συνδεδεμένες μισθώσεις, πληρωμές, αποδείξεις ή εγγραφές πετρελαίου.",
        )
    db.delete(apt)
    db.commit()


class CurrencyUpdate(BaseModel):
    currency: str


@router.get("/api/locales")
def api_list_locales():
    return list_available_locales()


@router.get("/api/settings/currency")
def api_get_currency(db: Session = Depends(get_db)):
    current = get_system_currency(db)
    return {
        "current": current,
        "supported": list(SUPPORTED_CURRENCIES.values()),
    }


@router.put("/api/settings/currency")
def api_update_currency(payload: CurrencyUpdate, db: Session = Depends(get_db)):
    try:
        updated = set_system_currency(db, payload.currency)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"current": updated}
