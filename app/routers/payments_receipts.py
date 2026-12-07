from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session, selectinload

from app.calculator import (
    _bill_period,
    _decimal,
    _money,
    calculate_monthly_utilities,
    get_active_lease,
    get_lease_final_balance,
    get_unsettled_expenses,
    lock_payment_allocations,
    recalculate_apartment_allocations,
    unlock_payment_allocations,
)
from app.database import get_db
from app.models.models import (
    Apartment,
    Lease,
    PaymentBillAllocation,
    Receipt,
    SharedSupply,
    SharedSupplyBill,
    TenantPayment,
)
from app.schemas import (
    DepartedDebtSettlementRequest,
    PaymentPinInput,
    ReceiptCreate,
    ReceiptResponse,
    ReceiptUpdate,
    TenantPaymentCreate,
    TenantPaymentResponse,
    TenantPaymentUpdate,
)

router = APIRouter()


def _has_locked_allocations(db: Session, payment_id: int) -> bool:
    return (
        db.query(PaymentBillAllocation)
        .filter(
            PaymentBillAllocation.tenant_payment_id == payment_id,
            PaymentBillAllocation.is_locked.is_(True),
        )
        .first()
        is not None
    )


def _validate_pins_and_supply(
    db: Session,
    utilities_amount_paid: Decimal,
    pins: list[PaymentPinInput] | None,
    reserved_supply_id: int | None,
) -> None:
    if reserved_supply_id is not None:
        if db.get(SharedSupply, reserved_supply_id) is None:
            raise HTTPException(status_code=404, detail="Shared supply not found")

    if pins:
        util_amt = _money(utilities_amount_paid)
        pins_total = _money(sum((_decimal(p.amount) for p in pins), Decimal("0.00")))
        if pins_total > util_amt:
            raise HTTPException(
                status_code=400,
                detail="Το άθροισμα των κλειδωμένων ποσών (pins) υπερβαίνει το ποσό κοινοχρήστων.",
            )
        for pin in pins:
            if db.get(SharedSupplyBill, pin.bill_id) is None:
                raise HTTPException(status_code=404, detail=f"Bill #{pin.bill_id} not found")


def _load_payment_with_allocs(db: Session, payment_id: int) -> TenantPayment:
    return (
        db.query(TenantPayment)
        .options(selectinload(TenantPayment.bill_allocations))
        .filter(TenantPayment.id == payment_id)
        .first()
    )


@router.get("/api/payments", response_model=list[TenantPaymentResponse])
def list_payments(
    apartment_id: int | None = Query(default=None),
    year: int | None = Query(default=None),
    month: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    query = db.query(TenantPayment).options(selectinload(TenantPayment.bill_allocations))
    if apartment_id is not None:
        query = query.filter(TenantPayment.apartment_id == apartment_id)
    if year is not None:
        query = query.filter(TenantPayment.billing_year == year)
    if month is not None:
        query = query.filter(TenantPayment.billing_month == month)
    return query.order_by(
        TenantPayment.billing_year.desc(),
        TenantPayment.billing_month.desc(),
        TenantPayment.id.desc(),
    ).all()


@router.post("/api/payments", response_model=TenantPaymentResponse, status_code=201)
def create_payment(payload: TenantPaymentCreate, db: Session = Depends(get_db)):
    pins = payload.pins or []
    _validate_pins_and_supply(
        db,
        payload.utilities_amount_paid,
        pins,
        payload.reserved_supply_id,
    )

    payment_data = payload.model_dump(exclude={"pins"})
    payment = TenantPayment(**payment_data)
    db.add(payment)
    db.flush()

    for pin in pins:
        db.add(
            PaymentBillAllocation(
                tenant_payment_id=payment.id,
                bill_id=pin.bill_id,
                amount=_money(pin.amount),
                allocation_type="pin",
                is_locked=False,
                notes=pin.notes,
            )
        )
    db.flush()
    db.expire(payment, ["bill_allocations"])

    recalculate_apartment_allocations(db, payment.apartment_id)
    db.commit()
    db.expire(payment, ["bill_allocations"])
    return _load_payment_with_allocs(db, payment.id)


@router.put("/api/payments/{payment_id}", response_model=TenantPaymentResponse)
def update_payment(payment_id: int, payload: TenantPaymentUpdate, db: Session = Depends(get_db)):
    payment = _load_payment_with_allocs(db, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment not found")

    if _has_locked_allocations(db, payment_id):
        raise HTTPException(
            status_code=409,
            detail="Η πληρωμή είναι κλειδωμένη λόγω έκδοσης απόδειξης. Ακυρώστε πρώτα την απόδειξη.",
        )

    updates = payload.model_dump(exclude_unset=True)
    pins_provided = "pins" in updates
    pins = payload.pins if pins_provided else None
    updates.pop("pins", None)

    effective_util_amt = (
        _decimal(updates["utilities_amount_paid"])
        if "utilities_amount_paid" in updates and updates["utilities_amount_paid"] is not None
        else _decimal(payment.utilities_amount_paid)
    )
    effective_reserved_supply = (
        updates["reserved_supply_id"]
        if "reserved_supply_id" in updates
        else payment.reserved_supply_id
    )

    if pins_provided:
        _validate_pins_and_supply(db, effective_util_amt, pins or [], effective_reserved_supply)
    else:
        if "reserved_supply_id" in updates and effective_reserved_supply is not None:
            if db.get(SharedSupply, effective_reserved_supply) is None:
                raise HTTPException(status_code=404, detail="Shared supply not found")
        existing_pins_sum = _money(
            sum(
                (_decimal(a.amount) for a in payment.bill_allocations if a.allocation_type == "pin"),
                Decimal("0.00"),
            )
        )
        if existing_pins_sum > _money(effective_util_amt):
            raise HTTPException(
                status_code=400,
                detail="Το άθροισμα των κλειδωμένων ποσών (pins) υπερβαίνει το ποσό κοινοχρήστων.",
            )

    old_apt_id = payment.apartment_id
    for field, value in updates.items():
        setattr(payment, field, value)

    if pins_provided:
        for alloc in list(payment.bill_allocations):
            if alloc.allocation_type == "pin" and not alloc.is_locked:
                db.delete(alloc)
        db.flush()
        for pin in pins or []:
            db.add(
                PaymentBillAllocation(
                    tenant_payment_id=payment.id,
                    bill_id=pin.bill_id,
                    amount=_money(pin.amount),
                    allocation_type="pin",
                    is_locked=False,
                    notes=pin.notes,
                )
            )
    db.flush()
    db.expire(payment, ["bill_allocations"])

    recalculate_apartment_allocations(db, payment.apartment_id)
    if old_apt_id != payment.apartment_id:
        recalculate_apartment_allocations(db, old_apt_id)

    db.commit()
    db.expire(payment, ["bill_allocations"])
    return _load_payment_with_allocs(db, payment.id)


@router.delete("/api/payments/{payment_id}", status_code=204)
def delete_payment(payment_id: int, db: Session = Depends(get_db)):
    payment = db.get(TenantPayment, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment not found")

    if _has_locked_allocations(db, payment_id):
        raise HTTPException(
            status_code=409,
            detail="Δεν επιτρέπεται η διαγραφή πληρωμής με κλειδωμένες αντιστοιχίσεις (εκδοθείσα απόδειξη). Ακυρώστε πρώτα την απόδειξη.",
        )

    apt_id = payment.apartment_id
    existing_receipt = db.query(Receipt).filter(Receipt.tenant_payment_id == payment_id).first()
    if existing_receipt:
        db.delete(existing_receipt)
    db.delete(payment)
    db.flush()
    recalculate_apartment_allocations(db, apt_id)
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
    max_date = payload.issue_date if (payload and payload.issue_date) else max(dates)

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
    db.flush()
    lock_payment_allocations(db, payment.id)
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
            db.flush()
            lock_payment_allocations(db, payment.id)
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
    linked_payment_id = receipt.tenant_payment_id
    if linked_payment_id:
        payment = db.get(TenantPayment, linked_payment_id)
        if payment:
            payment.receipt_printed = False
    db.delete(receipt)
    db.flush()
    if linked_payment_id:
        unlock_payment_allocations(db, linked_payment_id, recalculate=True)
    db.commit()
    return None


@router.get("/api/expenses/unsettled")
def list_unsettled_expenses(
    building_id: int | None = Query(default=None),
    include_settled: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    return get_unsettled_expenses(
        db,
        building_id=building_id,
        include_settled=include_settled,
    )


@router.post("/api/expenses/departed-debts/settle", status_code=201)
def settle_departed_debt(
    payload: DepartedDebtSettlementRequest,
    db: Session = Depends(get_db),
):
    lease = db.get(Lease, payload.lease_id)
    if lease is None:
        raise HTTPException(status_code=404, detail="Lease not found")
    apartment = db.get(Apartment, lease.apartment_id)
    if apartment is None:
        raise HTTPException(status_code=404, detail="Apartment not found")

    bill = None
    if payload.bill_id is not None:
        bill = db.get(SharedSupplyBill, payload.bill_id)
        if bill is None:
            raise HTTPException(status_code=404, detail="Bill not found")

    amount = _money(payload.amount)
    settle_date = payload.settlement_date or lease.end_date or date.today()

    if bill is not None:
        b_year, b_month = _bill_period(bill)
    elif lease.end_date is not None:
        b_year, b_month = lease.end_date.year, lease.end_date.month
    else:
        b_year, b_month = settle_date.year, settle_date.month

    if payload.settlement_source == "deposit_offset":
        dep_total = _money(lease.deposit_amount)
        dep_used = _money(lease.deposit_deducted_amount) + _money(lease.deposit_returned_amount)
        dep_available = _money(dep_total - dep_used)
        if dep_total > Decimal("0.00") and amount > dep_available:
            raise HTTPException(
                status_code=400,
                detail="Το ποσό συμψηφισμού υπερβαίνει το διαθέσιμο υπόλοιπο εγγύησης.",
            )
        lease.deposit_deducted_amount = _money(_decimal(lease.deposit_deducted_amount) + amount)
        if payload.notes:
            prev_notes = (lease.deposit_deduction_notes or "").strip()
            lease.deposit_deduction_notes = f"{prev_notes}\n{payload.notes}".strip() if prev_notes else payload.notes
        if dep_total > Decimal("0.00") and (
            _money(lease.deposit_deducted_amount) + _money(lease.deposit_returned_amount) >= dep_total
        ):
            lease.deposit_status = "settled"

    payment = TenantPayment(
        apartment_id=lease.apartment_id,
        billing_year=b_year,
        billing_month=b_month,
        utilities_payment_date=settle_date,
        utilities_amount_paid=amount,
        settlement_source=payload.settlement_source,
        notes=payload.notes,
        source="manual",
    )
    db.add(payment)
    db.flush()

    if bill is not None:
        db.add(
            PaymentBillAllocation(
                tenant_payment_id=payment.id,
                bill_id=bill.id,
                amount=amount,
                allocation_type="pin",
                is_locked=False,
                notes=payload.notes,
            )
        )
        db.flush()

    recalculate_apartment_allocations(db, lease.apartment_id)
    db.commit()

    return {
        "status": "settled",
        "payment_id": payment.id,
        "lease_id": lease.id,
        "apartment_id": lease.apartment_id,
        "settlement_source": payload.settlement_source,
        "amount": amount,
        "remaining_balance": get_lease_final_balance(db, lease.id),
    }
