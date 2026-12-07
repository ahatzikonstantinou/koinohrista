from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.models import (
    Apartment,
    Building,
    Lease,
    MonthlySetting,
    OilPayment,
    OilPurchase,
    OilPurchaseAllocation,
    OilTankBalance,
    SharedSupply,
    SharedSupplyBill,
    SharedSupplyBillAllocation,
)
from app.schemas import (
    LeaseResponse,
    OilDepartureRefundRequest,
    OilNewTenantParticipationRequest,
    OilNewTenantParticipationResponse,
    OilPaymentCreate,
    OilPaymentResponse,
    OilPaymentUpdate,
    OilPurchaseAllocationResponse,
    OilPurchaseCreate,
    OilPurchaseResponse,
    OilPurchaseUpdate,
    OilTankBalanceCreate,
    OilTankBalanceResponse,
    OilTankBalanceUpdate,
    OilTankSharePreviewResponse,
)
from app.calculator import (
    calculate_closed_redistribution,
    get_active_lease,
    recalculate_apartment_allocations,
)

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


def _get_oil_supply(db: Session, building_id: int) -> SharedSupply | None:
    """Εντοπίζει την ενιαία παροχή Πετρελαίου (is_oil=True) για το συγκεκριμένο κτήριο."""
    supply = (
        db.query(SharedSupply)
        .filter(SharedSupply.building_id == building_id, SharedSupply.is_oil.is_(True))
        .order_by(SharedSupply.id)
        .first()
    )
    if supply is None:
        supply = (
            db.query(SharedSupply)
            .filter(SharedSupply.building_id == building_id, SharedSupply.name == "Πετρέλαιο")
            .order_by(SharedSupply.id)
            .first()
        )
    return supply


def _sync_oil_purchase_to_supply_bill(db: Session, purchase: OilPurchase) -> None:
    """Συγχρονίζει μια αγορά πετρελαίου και τις χρεώσεις της με SharedSupplyBill + snapshots."""
    supply = _get_oil_supply(db, purchase.building_id)
    if supply is None:
        return

    s_bill = (
        db.query(SharedSupplyBill)
        .filter(
            SharedSupplyBill.legacy_source == "oil_purchases",
            SharedSupplyBill.legacy_id == purchase.id,
        )
        .first()
    )
    desc = f"Αγορά Πετρελαίου ({purchase.liters} lt)"
    if s_bill is None:
        s_bill = SharedSupplyBill(
            building_id=purchase.building_id,
            shared_supply_id=supply.id,
            bill_type="Πετρέλαιο",
            bill_date=purchase.purchase_date,
            billing_year=purchase.purchase_date.year,
            billing_month=purchase.purchase_date.month,
            description=desc,
            profile_id_snapshot=supply.allocation_profile_id,
            amount=purchase.total_cost,
            liters=purchase.liters,
            price_per_liter=purchase.price_per_liter,
            level_before_cm=purchase.level_before_cm,
            level_after_cm=purchase.level_after_cm,
            legacy_source="oil_purchases",
            legacy_id=purchase.id,
        )
        db.add(s_bill)
        db.flush()
    else:
        s_bill.shared_supply_id = supply.id
        s_bill.bill_date = purchase.purchase_date
        s_bill.billing_year = purchase.purchase_date.year
        s_bill.billing_month = purchase.purchase_date.month
        s_bill.description = desc
        s_bill.profile_id_snapshot = supply.allocation_profile_id
        s_bill.amount = purchase.total_cost
        s_bill.liters = purchase.liters
        s_bill.price_per_liter = purchase.price_per_liter
        s_bill.level_before_cm = purchase.level_before_cm
        s_bill.level_after_cm = purchase.level_after_cm
        db.flush()

    db.query(SharedSupplyBillAllocation).filter(
        SharedSupplyBillAllocation.bill_id == s_bill.id
    ).delete(synchronize_session=False)
    db.flush()

    oil_allocs = (
        db.query(OilPurchaseAllocation)
        .filter(OilPurchaseAllocation.oil_purchase_id == purchase.id)
        .order_by(OilPurchaseAllocation.id)
        .all()
    )
    for oa in oil_allocs:
        db.add(
            SharedSupplyBillAllocation(
                bill_id=s_bill.id,
                apartment_id=oa.apartment_id,
                tenant_or_owner_name=oa.tenant_or_owner_name,
                percentage=oa.percentage,
                amount=oa.amount,
                owner_amount=ZERO,
                notes=oa.notes,
            )
        )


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
    db.flush()
    _sync_oil_purchase_to_supply_bill(db, purchase)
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
    db.flush()
    _sync_oil_purchase_to_supply_bill(db, purchase)
    db.commit()
    db.refresh(purchase)
    return purchase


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
    linked = (
        db.query(SharedSupplyBill)
        .filter(
            SharedSupplyBill.legacy_source == "oil_purchases",
            SharedSupplyBill.legacy_id == purchase_id,
        )
        .first()
    )
    if linked is not None:
        db.delete(linked)
    db.delete(purchase)
    db.commit()


@router.get("/api/oil/purchases/{purchase_id}/allocations", response_model=list[OilPurchaseAllocationResponse])
def list_oil_purchase_allocations(purchase_id: int, db: Session = Depends(get_db)):
    if not db.get(OilPurchase, purchase_id):
        raise HTTPException(status_code=404, detail="Η αγορά πετρελαίου δεν βρέθηκε.")
    return db.query(OilPurchaseAllocation).filter(OilPurchaseAllocation.oil_purchase_id == purchase_id).order_by(OilPurchaseAllocation.id).all()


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


def _compute_tank_share_preview(
    db: Session,
    building_id: int,
    apartment_id: int,
    remaining_liters: Decimal | None = None,
    price_per_liter: Decimal | None = None,
    ref_date: date | None = None,
) -> OilTankSharePreviewResponse:
    building = db.get(Building, building_id)
    if building is None:
        raise HTTPException(status_code=404, detail="Το κτήριο δεν βρέθηκε.")
    apartment = db.get(Apartment, apartment_id)
    if apartment is None or apartment.building_id != building_id:
        raise HTTPException(status_code=404, detail="Το διαμέρισμα δεν βρέθηκε στο επιλεγμένο κτήριο.")

    if remaining_liters is not None and _decimal(remaining_liters) < ZERO:
        raise HTTPException(status_code=400, detail="Τα εναπομείναντα λίτρα δεν μπορούν να είναι αρνητικά.")
    if price_per_liter is not None and _decimal(price_per_liter) < ZERO:
        raise HTTPException(status_code=400, detail="Η τιμή ανά λίτρο δεν μπορεί να είναι αρνητική.")

    last_purchase = (
        db.query(OilPurchase)
        .filter(OilPurchase.building_id == building_id)
        .order_by(OilPurchase.purchase_date.desc(), OilPurchase.id.desc())
        .first()
    )
    latest_balance = (
        db.query(OilTankBalance)
        .join(OilPurchase, OilTankBalance.oil_purchase_id == OilPurchase.id)
        .filter(OilPurchase.building_id == building_id)
        .order_by(OilTankBalance.measurement_date.desc(), OilTankBalance.id.desc())
        .first()
    )

    eff_price = (
        _decimal(price_per_liter).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        if price_per_liter is not None
        else (_decimal(last_purchase.price_per_liter) if last_purchase is not None else Decimal("0.0000"))
    )
    eff_liters = (
        _decimal(remaining_liters).quantize(CENT, rounding=ROUND_HALF_UP)
        if remaining_liters is not None
        else (_decimal(latest_balance.remaining_liters) if latest_balance is not None else ZERO)
    )

    building_apts = (
        db.query(Apartment)
        .filter(
            Apartment.building_id == building_id,
            Apartment.includes_utilities.is_(True),
            Apartment.heating_shares > ZERO,
        )
        .all()
    )
    total_heating_shares = sum((_decimal(a.heating_shares) for a in building_apts), ZERO)
    apt_heating_shares = _decimal(apartment.heating_shares)
    share_ratio = (apt_heating_shares / total_heating_shares) if total_heating_shares > ZERO else ZERO
    percentage = (share_ratio * Decimal("100")).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    remaining_value = (eff_liters * eff_price).quantize(CENT, rounding=ROUND_HALF_UP)
    share_amount = (eff_liters * eff_price * share_ratio).quantize(CENT, rounding=ROUND_HALF_UP)

    check_date = ref_date or date.today()
    _, _, active_lease = get_active_lease(db, apartment.id, check_date.year, check_date.month)
    tenant_name = active_lease.tenant_name if active_lease is not None else apartment.owner_name

    return OilTankSharePreviewResponse(
        building_id=building_id,
        apartment_id=apartment.id,
        apartment_name=apartment.name,
        active_lease_id=active_lease.id if active_lease is not None else None,
        tenant_name=tenant_name,
        heating_shares=apt_heating_shares,
        total_heating_shares=total_heating_shares,
        percentage=percentage,
        remaining_liters=eff_liters,
        price_per_liter=eff_price,
        remaining_value=remaining_value,
        share_amount=share_amount,
        last_purchase_id=last_purchase.id if last_purchase is not None else None,
        last_purchase_date=last_purchase.purchase_date if last_purchase is not None else None,
        last_measurement_date=latest_balance.measurement_date if latest_balance is not None else None,
    )


@router.get("/api/oil/tank-share-preview", response_model=OilTankSharePreviewResponse)
def get_oil_tank_share_preview(
    building_id: int = Query(...),
    apartment_id: int = Query(...),
    remaining_liters: Decimal | None = Query(default=None),
    price_per_liter: Decimal | None = Query(default=None),
    db: Session = Depends(get_db),
):
    return _compute_tank_share_preview(
        db,
        building_id=building_id,
        apartment_id=apartment_id,
        remaining_liters=remaining_liters,
        price_per_liter=price_per_liter,
    )


@router.post(
    "/api/oil/new-tenant-participation",
    response_model=OilNewTenantParticipationResponse,
    status_code=201,
)
def create_new_tenant_oil_participation(
    payload: OilNewTenantParticipationRequest,
    db: Session = Depends(get_db),
):
    preview = _compute_tank_share_preview(
        db,
        building_id=payload.building_id,
        apartment_id=payload.apartment_id,
        remaining_liters=payload.remaining_liters,
        price_per_liter=payload.price_per_liter,
        ref_date=payload.bill_date,
    )
    charge_amount = (
        _decimal(payload.amount).quantize(CENT, rounding=ROUND_HALF_UP)
        if payload.amount is not None
        else preview.share_amount
    )
    if charge_amount <= ZERO:
        raise HTTPException(
            status_code=400,
            detail="Το ποσό συμμετοχής στο υπόλοιπο δεξαμενής πρέπει να είναι μεγαλύτερο από 0.",
        )

    b_year = payload.billing_year or payload.bill_date.year
    b_month = payload.billing_month or payload.bill_date.month
    if not (1 <= b_month <= 12):
        raise HTTPException(status_code=400, detail="Ο μήνας χρέωσης πρέπει να είναι μεταξύ 1 και 12.")

    oil_supply = _get_oil_supply(db, payload.building_id)
    description = (payload.description or "").strip() or (
        f"Συμμετοχή Υπολοίπου Δεξαμενής Πετρελαίου — {preview.apartment_name}"
    )

    bill = SharedSupplyBill(
        building_id=payload.building_id,
        shared_supply_id=oil_supply.id if oil_supply is not None else None,
        allocation_target="apartments",
        apartment_split_mode="custom",
        include_in_monthly_sheet=payload.include_in_monthly_sheet,
        track_settlement=True,
        bill_type="Πετρέλαιο",
        bill_date=payload.bill_date,
        billing_year=b_year,
        billing_month=b_month,
        description=description,
        amount=charge_amount,
        liters=preview.remaining_liters if preview.remaining_liters > ZERO else None,
        price_per_liter=preview.price_per_liter if preview.price_per_liter > ZERO else None,
    )
    db.add(bill)
    db.flush()

    db.add(
        SharedSupplyBillAllocation(
            bill_id=bill.id,
            apartment_id=payload.apartment_id,
            tenant_or_owner_name=preview.tenant_name,
            percentage=Decimal("100.0000"),
            amount=charge_amount,
            owner_amount=ZERO,
            notes=payload.notes,
        )
    )
    db.flush()
    recalculate_apartment_allocations(db, payload.apartment_id)
    db.commit()
    db.refresh(bill)

    return OilNewTenantParticipationResponse(
        bill_id=bill.id,
        building_id=bill.building_id,
        apartment_id=payload.apartment_id,
        shared_supply_id=bill.shared_supply_id,
        billing_year=b_year,
        billing_month=b_month,
        description=description,
        amount=charge_amount,
        track_settlement=True,
        allocation_target="apartments",
        preview=preview,
    )


@router.post("/api/oil/departure-refund", response_model=LeaseResponse, status_code=200)
def record_oil_departure_refund(
    payload: OilDepartureRefundRequest,
    db: Session = Depends(get_db),
):
    lease = db.get(Lease, payload.lease_id)
    if lease is None:
        raise HTTPException(status_code=404, detail="Το μισθωτήριο δεν βρέθηκε.")

    lease.oil_refund_amount = _decimal(payload.refund_amount).quantize(CENT, rounding=ROUND_HALF_UP)
    lease.oil_refund_date = payload.refund_date
    if payload.notes and payload.notes.strip():
        clean_note = payload.notes.strip()
        if lease.notes and lease.notes.strip():
            if clean_note not in lease.notes:
                lease.notes = f"{lease.notes.strip()}\n{clean_note}"
        else:
            lease.notes = clean_note

    db.commit()
    db.refresh(lease)
    return lease
