from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.calculator import calculate_dashboard, calculate_monthly_utilities
from app.database import get_db
from app.models.models import MonthlySetting
from app.schemas import MonthlySettingCreate, MonthlySettingResponse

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
