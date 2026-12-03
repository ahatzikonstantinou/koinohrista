from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.models import (
    Apartment,
    MonthlySetting,
    OilPayment,
    OilPurchase,
    OilPurchaseAllocation,
    OilTankBalance,
)
from app.schemas import (
    OilPaymentCreate,
    OilPaymentResponse,
    OilPaymentUpdate,
    OilPurchaseAllocationResponse,
    OilPurchaseAllocationCreate,
    OilPurchaseAllocationUpdate,
    OilPurchaseCreate,
    OilPurchaseResponse,
    OilPurchaseUpdate,
    OilTankBalanceCreate,
    OilTankBalanceResponse,
    OilTankBalanceUpdate,
)
from app.calculator import calculate_closed_redistribution, get_active_lease

router = APIRouter()
ZERO = Decimal("0.00")
CENT = Decimal("0.01")


def _decimal(value) -> Decimal:
    return ZERO if value is None else value if isinstance(value, Decimal) else Decimal(str(value))


def _purchase_has_links(db: Session, purchase_id: int) -> bool:
    return bool(
        db.query(OilPayment.id).filter(OilPayment.oil_purchase_id == purchase_id).first()
        or db.query(OilTankBalance.id).filter(OilTankBalance.oil_purchase_id == purchase_id).first()
        or db.query(MonthlySetting.id).filter(MonthlySetting.included_oil_purchase_id == purchase_id).first()
    )


def _allocate_oil_purchase(db: Session, purchase: OilPurchase) -> None:
    db.query(OilPurchaseAllocation).filter(
        OilPurchaseAllocation.oil_purchase_id == purchase.id
    ).delete(synchronize_session=False)

    apartments = (
        db.query(Apartment)
        .filter(
            Apartment.building_id == purchase.building_id,
            Apartment.includes_utilities.is_(True),
            Apartment.heating_shares > ZERO,
        )
        .order_by(Apartment.sort_order, Apartment.id)
        .all()
    )
    statuses = []
    for apt in apartments:
        status, is_first_month, lease = get_active_lease(db, apt.id, purchase.purchase_date.year, purchase.purchase_date.month)
        statuses.append({"apartment": apt, "status": status, "lease": lease, "is_first_month": is_first_month})

    adjusted = calculate_closed_redistribution(statuses, "heating_shares")
    total_nominal = sum((_decimal(a.heating_shares) for a in apartments), ZERO)
    total_cost = _decimal(purchase.total_cost)

    for item in statuses:
        apt = item["apartment"]
        share = adjusted[apt.id]
        if share <= ZERO:
            continue
        pct = (share / total_nominal * Decimal("100")).quantize(CENT, rounding=ROUND_HALF_UP) if total_nominal else ZERO
        amt = (total_cost * share / total_nominal).quantize(CENT, rounding=ROUND_HALF_UP) if total_nominal else ZERO
        lease = item["lease"]
        name = lease.tenant_name if lease else apt.owner_name
        db.add(OilPurchaseAllocation(
            oil_purchase_id=purchase.id,
            apartment_id=apt.id,
            tenant_or_owner_name=name,
            percentage=pct,
            amount=amt,
        ))


@router.get("/api/oil/purchases")
def list_oil_purchases(building_id: int | None = Query(default=None), db: Session = Depends(get_db)):
    q = db.query(OilPurchase)
    if building_id is not None:
        q = q.filter(OilPurchase.building_id == building_id)
    purchases = q.order_by(OilPurchase.purchase_date.desc(), OilPurchase.id.desc()).all()
    out = []
    for p in purchases:
        paid = sum((_decimal(x.amount) for x in p.payments), ZERO)
        data = OilPurchaseResponse.model_validate(p).model_dump()
        data["paid_amount"] = paid
        data["can_delete"] = not _purchase_has_links(db, p.id)
        out.append(data)
    return out


@router.post("/api/oil/purchases", response_model=OilPurchaseResponse, status_code=201)
def create_oil_purchase(payload: OilPurchaseCreate, db: Session = Depends(get_db)):
    data = payload.model_dump()
    if (not data.get("price_per_liter") or _decimal(data["price_per_liter"]) == ZERO) and _decimal(data["liters"]) > ZERO:
        data["price_per_liter"] = (_decimal(data["total_cost"]) / _decimal(data["liters"])).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    purchase = OilPurchase(**data)
    db.add(purchase)
    db.flush()
    _allocate_oil_purchase(db, purchase)
    db.commit()
    db.refresh(purchase)
    return purchase


@router.put("/api/oil/purchases/{purchase_id}", response_model=OilPurchaseResponse)
def update_oil_purchase(purchase_id: int, payload: OilPurchaseUpdate, db: Session = Depends(get_db)):
    purchase = db.get(OilPurchase, purchase_id)
    if not purchase:
        raise HTTPException(status_code=404, detail="Η αγορά πετρελαίου δεν βρέθηκε.")
    values = payload.model_dump(exclude_unset=True)
    for field, value in values.items():
        setattr(purchase, field, value)
    if "price_per_liter" not in values and _decimal(purchase.liters) > ZERO:
        purchase.price_per_liter = (_decimal(purchase.total_cost) / _decimal(purchase.liters)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    # Δεν διαγράφουμε τα αποθηκευμένα στιγμιότυπα χρεώσεων στην απλή επεξεργασία
    db.commit()
    db.refresh(purchase)
    return purchase


@router.post("/api/oil/purchases/{purchase_id}/recalculate", response_model=list[OilPurchaseAllocationResponse])
def recalculate_oil_purchase_allocations(purchase_id: int, db: Session = Depends(get_db)):
    purchase = db.get(OilPurchase, purchase_id)
    if not purchase:
        raise HTTPException(status_code=404, detail="Η αγορά πετρελαίου δεν βρέθηκε.")
    _allocate_oil_purchase(db, purchase)
    db.commit()
    return db.query(OilPurchaseAllocation).filter(OilPurchaseAllocation.oil_purchase_id == purchase_id).order_by(OilPurchaseAllocation.id).all()


@router.delete("/api/oil/purchases/{purchase_id}", status_code=204)
def delete_oil_purchase(purchase_id: int, db: Session = Depends(get_db)):
    purchase = db.get(OilPurchase, purchase_id)
    if not purchase:
        raise HTTPException(status_code=404, detail="Η αγορά πετρελαίου δεν βρέθηκε.")
    if _purchase_has_links(db, purchase_id):
        raise HTTPException(
            status_code=409,
            detail="Απαγορεύεται η διαγραφή: υπάρχουν συνδεδεμένες πληρωμές, προκαταβολές, υπόλοιπο δεξαμενής ή μήνας κοινοχρήστων.",
        )
    db.delete(purchase)
    db.commit()


@router.get("/api/oil/purchases/{purchase_id}/allocations", response_model=list[OilPurchaseAllocationResponse])
def list_oil_purchase_allocations(purchase_id: int, db: Session = Depends(get_db)):
    if not db.get(OilPurchase, purchase_id):
        raise HTTPException(status_code=404, detail="Η αγορά πετρελαίου δεν βρέθηκε.")
    return db.query(OilPurchaseAllocation).filter(OilPurchaseAllocation.oil_purchase_id == purchase_id).order_by(OilPurchaseAllocation.id).all()


@router.put("/api/oil/allocations/{allocation_id}", response_model=OilPurchaseAllocationResponse)
def update_oil_allocation(allocation_id: int, payload: OilPurchaseAllocationUpdate, db: Session = Depends(get_db)):
    alloc = db.get(OilPurchaseAllocation, allocation_id)
    if not alloc:
        raise HTTPException(status_code=404, detail="Η χρέωση δεν βρέθηκε.")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(alloc, field, value)
    db.commit()
    db.refresh(alloc)
    return alloc


@router.get("/api/oil/payments", response_model=list[OilPaymentResponse])
def list_oil_payments(apartment_id: int | None = Query(default=None), purchase_id: int | None = Query(default=None), db: Session = Depends(get_db)):
    q = db.query(OilPayment)
    if apartment_id is not None:
        q = q.filter(OilPayment.apartment_id == apartment_id)
    if purchase_id is not None:
        q = q.filter(OilPayment.oil_purchase_id == purchase_id)
    return q.order_by(OilPayment.payment_date.desc(), OilPayment.id.desc()).all()


@router.post("/api/oil/payments", response_model=OilPaymentResponse, status_code=201)
def create_oil_payment(payload: OilPaymentCreate, db: Session = Depends(get_db)):
    payment = OilPayment(**payload.model_dump())
    db.add(payment)
    db.commit()
    db.refresh(payment)
    return payment


@router.put("/api/oil/payments/{payment_id}", response_model=OilPaymentResponse)
def update_oil_payment(payment_id: int, payload: OilPaymentUpdate, db: Session = Depends(get_db)):
    payment = db.get(OilPayment, payment_id)
    if not payment:
        raise HTTPException(status_code=404, detail="Η πληρωμή δεν βρέθηκε.")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(payment, field, value)
    db.commit()
    db.refresh(payment)
    return payment


@router.delete("/api/oil/payments/{payment_id}", status_code=204)
def delete_oil_payment(payment_id: int, db: Session = Depends(get_db)):
    payment = db.get(OilPayment, payment_id)
    if not payment:
        raise HTTPException(status_code=404, detail="Η πληρωμή δεν βρέθηκε.")
    db.delete(payment)
    db.commit()


@router.get("/api/oil/tank-balances", response_model=list[OilTankBalanceResponse])
def list_oil_tank_balances(apartment_id: int | None = Query(default=None), db: Session = Depends(get_db)):
    q = db.query(OilTankBalance)
    if apartment_id is not None:
        q = q.filter(OilTankBalance.apartment_id == apartment_id)
    return q.order_by(OilTankBalance.measurement_date.desc(), OilTankBalance.id.desc()).all()


@router.post("/api/oil/tank-balances", response_model=OilTankBalanceResponse, status_code=201)
def create_oil_tank_balance(payload: OilTankBalanceCreate, db: Session = Depends(get_db)):
    bal = OilTankBalance(**payload.model_dump())
    db.add(bal)
    db.commit()
    db.refresh(bal)
    return bal


@router.put("/api/oil/tank-balances/{balance_id}", response_model=OilTankBalanceResponse)
def update_oil_tank_balance(balance_id: int, payload: OilTankBalanceUpdate, db: Session = Depends(get_db)):
    bal = db.get(OilTankBalance, balance_id)
    if not bal:
        raise HTTPException(status_code=404, detail="Η εγγραφή δεν βρέθηκε.")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(bal, field, value)
    db.commit()
    db.refresh(bal)
    return bal


@router.delete("/api/oil/tank-balances/{balance_id}", status_code=204)
def delete_oil_tank_balance(balance_id: int, db: Session = Depends(get_db)):
    bal = db.get(OilTankBalance, balance_id)
    if not bal:
        raise HTTPException(status_code=404, detail="Η εγγραφή δεν βρέθηκε.")
    db.delete(bal)
    db.commit()


@router.post("/api/oil/allocations", response_model=OilPurchaseAllocationResponse, status_code=201)
def create_oil_allocation(payload: OilPurchaseAllocationCreate, db: Session = Depends(get_db)):
    if not db.get(OilPurchase, payload.oil_purchase_id):
        raise HTTPException(status_code=404, detail="Η αγορά πετρελαίου δεν βρέθηκε.")
    alloc = OilPurchaseAllocation(**payload.model_dump())
    db.add(alloc)
    db.commit()
    db.refresh(alloc)
    return alloc


@router.put("/api/oil/allocations/{allocation_id}", response_model=OilPurchaseAllocationResponse)
def update_oil_allocation(allocation_id: int, payload: OilPurchaseAllocationUpdate, db: Session = Depends(get_db)):
    alloc = db.get(OilPurchaseAllocation, allocation_id)
    if not alloc:
        raise HTTPException(status_code=404, detail="Η χρέωση δεν βρέθηκε.")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(alloc, field, value)
    db.commit()
    db.refresh(alloc)
    return alloc


@router.delete("/api/oil/allocations/{allocation_id}", status_code=204)
def delete_oil_allocation(allocation_id: int, db: Session = Depends(get_db)):
    alloc = db.get(OilPurchaseAllocation, allocation_id)
    if not alloc:
        raise HTTPException(status_code=404, detail="Η χρέωση δεν βρέθηκε.")
    db.delete(alloc)
    db.commit()
