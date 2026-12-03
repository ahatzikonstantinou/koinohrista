from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from datetime import date
from pydantic import BaseModel

from app.database import get_db
from app.models.models import Receipt, TenantPayment
from app.schemas import (
    ReceiptCreate,
    ReceiptResponse,
    ReceiptUpdate,
    TenantPaymentCreate,
    TenantPaymentResponse,
    TenantPaymentUpdate,
)
from app.calculator import calculate_monthly_utilities, get_active_lease

router = APIRouter()


@router.get("/api/payments", response_model=list[TenantPaymentResponse])
def list_payments(
    apartment_id: int | None = Query(default=None),
    year: int | None = Query(default=None),
    month: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    query = db.query(TenantPayment)
    if apartment_id is not None:
        query = query.filter(TenantPayment.apartment_id == apartment_id)
    if year is not None:
        query = query.filter(TenantPayment.billing_year == year)
    if month is not None:
        query = query.filter(TenantPayment.billing_month == month)
    return query.order_by(TenantPayment.billing_year.desc(), TenantPayment.billing_month.desc(), TenantPayment.id.desc()).all()


@router.post("/api/payments", response_model=TenantPaymentResponse, status_code=201)
def create_payment(payload: TenantPaymentCreate, db: Session = Depends(get_db)):
    payment = TenantPayment(**payload.model_dump())
    db.add(payment)
    db.commit()
    db.refresh(payment)
    return payment


@router.put("/api/payments/{payment_id}", response_model=TenantPaymentResponse)
def update_payment(payment_id: int, payload: TenantPaymentUpdate, db: Session = Depends(get_db)):
    payment = db.get(TenantPayment, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(payment, field, value)
    db.commit()
    db.refresh(payment)
    return payment


@router.delete("/api/payments/{payment_id}", status_code=204)
def delete_payment(payment_id: int, db: Session = Depends(get_db)):
    payment = db.get(TenantPayment, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment not found")
    existing_receipt = db.query(Receipt).filter(Receipt.tenant_payment_id == payment_id).first()
    if existing_receipt:
        db.delete(existing_receipt)
    db.delete(payment)
    db.commit()
    return None


class ReceiptFromPaymentCreate(BaseModel):
    carryover_balance: float | None = None
    issue_date: date | None = None
    notes: str | None = None

@router.post("/api/payments/{payment_id}/create-receipt", response_model=ReceiptResponse, status_code=201)
def create_receipt_for_payment(
    payment_id: int,
    payload: ReceiptFromPaymentCreate | None = None,
    db: Session = Depends(get_db),
):
    payment = db.get(TenantPayment, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment not found")

    dates = [d for d in (payment.rent_payment_date, payment.utilities_payment_date) if d is not None]
    if not dates:
        raise HTTPException(status_code=400, detail="Δεν βρέθηκε ημερομηνία πληρωμής ενοικίου ή κοινοχρήστων στη γραμμή.")
    max_date = max(dates)

    duplicate = db.query(Receipt).filter(
        (Receipt.apartment_id == payment.apartment_id)
        & (Receipt.billing_year == payment.billing_year)
        & (Receipt.billing_month == payment.billing_month)
        & (Receipt.issue_date == max_date)
    ).first()
    if duplicate:
        raise HTTPException(status_code=409, detail=f"DUPLICATE:{duplicate.id}")

    status, is_first_month, lease = get_active_lease(db, payment.apartment_id, payment.billing_year, payment.billing_month)
    tenant_name = lease.tenant_name if lease else payment.apartment.owner_name

    apt_has_utils = bool(payment.apartment.includes_utilities and payment.apartment.building.includes_utilities)
    if not apt_has_utils:
            carryover_balance = 0
    elif payload and payload.carryover_balance is not None:
        carryover_balance = payload.carryover_balance
    else:
        monthly = calculate_monthly_utilities(db, payment.apartment.building_id, payment.billing_year, payment.billing_month)
        row = next((item for item in monthly["apartments"] if item["apartment_id"] == payment.apartment_id), None)
        carryover_balance = row["next_month_balance"] if row else 0

    receipt = Receipt(
        apartment_id=payment.apartment_id,
        tenant_payment_id=payment.id,
        billing_year=payment.billing_year,
        billing_month=payment.billing_month,
        tenant_name=tenant_name,
        issue_date=max_date,
        carryover_balance=carryover_balance,
        notes=payload.notes if payload else None,
    )
    payment.receipt_printed = True
    db.add(receipt)
    db.commit()
    db.refresh(receipt)
    return receipt

@router.get("/api/receipts", response_model=list[ReceiptResponse])
def list_receipts(
    apartment_id: int | None = Query(default=None),
    year: int | None = Query(default=None),
    month: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    query = db.query(Receipt)
    if apartment_id is not None:
        query = query.filter(Receipt.apartment_id == apartment_id)
    if year is not None:
        query = query.filter(Receipt.billing_year == year)
    if month is not None:
        query = query.filter(Receipt.billing_month == month)
    return query.order_by(Receipt.billing_year.desc(), Receipt.billing_month.desc(), Receipt.id.desc()).all()


@router.post("/api/receipts", response_model=ReceiptResponse, status_code=201)
def create_receipt(payload: ReceiptCreate, db: Session = Depends(get_db)):
    duplicate = db.query(Receipt).filter(
        (Receipt.apartment_id == payload.apartment_id)
        & (Receipt.billing_year == payload.billing_year)
        & (Receipt.billing_month == payload.billing_month)
    ).first()
    if duplicate:
        raise HTTPException(status_code=409, detail="Receipt already exists for this apartment and period")

    receipt = Receipt(**payload.model_dump())
    db.add(receipt)
    if payload.tenant_payment_id:
        payment = db.get(TenantPayment, payload.tenant_payment_id)
        if payment:
            payment.receipt_printed = True
    db.commit()
    db.refresh(receipt)
    return receipt


@router.put("/api/receipts/{receipt_id}", response_model=ReceiptResponse)
def update_receipt(receipt_id: int, payload: ReceiptUpdate, db: Session = Depends(get_db)):
    receipt = db.get(Receipt, receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Receipt not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(receipt, field, value)
    db.commit()
    db.refresh(receipt)
    return receipt


@router.delete("/api/receipts/{receipt_id}", status_code=204)
def delete_receipt(receipt_id: int, db: Session = Depends(get_db)):
    receipt = db.get(Receipt, receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Receipt not found")
    if receipt.tenant_payment_id:
        payment = db.get(TenantPayment, receipt.tenant_payment_id)
        if payment:
            payment.receipt_printed = False
    db.delete(receipt)
    db.commit()
    return None
