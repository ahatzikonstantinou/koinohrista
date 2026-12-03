from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.models import MonthlySetting, UtilityBill
from app.schemas import (
    MonthlySettingCreate,
    MonthlySettingResponse,
    UtilityBillCreate,
    UtilityBillResponse,
    UtilityBillUpdate,
)
from app.calculator import calculate_dashboard, calculate_monthly_utilities

router = APIRouter()


@router.get("/api/dashboard")
def get_dashboard(
    year: int = Query(..., ge=1),
    month: int = Query(..., ge=1, le=12),
    db: Session = Depends(get_db),
):
    return calculate_dashboard(db, year, month)


@router.get("/api/utilities/sheet")
def get_utilities_sheet(
    building_id: int = Query(...),
    year: int = Query(..., ge=1),
    month: int = Query(..., ge=1, le=12),
    db: Session = Depends(get_db),
):
    return calculate_monthly_utilities(db, building_id, year, month)


@router.put("/api/utilities/settings", response_model=MonthlySettingResponse)
def put_utilities_settings(payload: MonthlySettingCreate, db: Session = Depends(get_db)):
    setting = db.query(MonthlySetting).filter(
        MonthlySetting.building_id == payload.building_id,
        MonthlySetting.billing_year == payload.billing_year,
        MonthlySetting.billing_month == payload.billing_month,
    ).first()

    if setting is None:
        setting = MonthlySetting(**payload.model_dump())
        db.add(setting)
    else:
        setting.included_oil_purchase_id = payload.included_oil_purchase_id

    db.commit()
    db.refresh(setting)
    return setting


@router.get("/api/bills", response_model=list[UtilityBillResponse])
def list_bills(
    building_id: int | None = Query(default=None),
    year: int | None = Query(default=None),
    month: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    query = db.query(UtilityBill)
    if building_id is not None:
        query = query.filter(UtilityBill.building_id == building_id)
    if year is not None:
        query = query.filter(UtilityBill.billing_year == year)
    if month is not None:
        query = query.filter(UtilityBill.billing_month == month)
    return query.order_by(UtilityBill.sort_order, UtilityBill.id).all()


@router.post("/api/bills", response_model=UtilityBillResponse, status_code=201)
def create_bill(payload: UtilityBillCreate, db: Session = Depends(get_db)):
    bill = UtilityBill(**payload.model_dump())
    db.add(bill)
    db.commit()
    db.refresh(bill)
    return bill


@router.put("/api/bills/{bill_id}", response_model=UtilityBillResponse)
def update_bill(bill_id: int, payload: UtilityBillUpdate, db: Session = Depends(get_db)):
    bill = db.get(UtilityBill, bill_id)
    if bill is None:
        raise HTTPException(status_code=404, detail="Bill not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(bill, field, value)
    db.commit()
    db.refresh(bill)
    return bill


@router.delete("/api/bills/{bill_id}", status_code=204)
def delete_bill(bill_id: int, db: Session = Depends(get_db)):
    bill = db.get(UtilityBill, bill_id)
    if bill is None:
        raise HTTPException(status_code=404, detail="Bill not found")
    db.delete(bill)
    db.commit()
    return None
