from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.calculator import (
    ZERO,
    _decimal,
    _money,
    get_active_lease,
    get_lease_final_balance,
    recalculate_apartment_allocations,
)
from app.database import get_db
from app.models.models import Apartment, Lease
from app.schemas import (
    LeaseCreate,
    LeaseRenewRequest,
    LeaseRenewResponse,
    LeaseResponse,
    LeaseUpdate,
)

router = APIRouter()


class DoorbellUpdate(BaseModel):
    extra_doorbell_name: str | None = None


def _not_found(detail: str):
    raise HTTPException(status_code=404, detail=detail)


@router.get("/api/leases/current", response_model=list[LeaseResponse])
def list_current_leases(as_of: date | None = Query(default=None), db: Session = Depends(get_db)):
    reference_date = as_of or date.today()
    return (
        db.query(Lease)
        .filter(Lease.start_date <= reference_date)
        .filter((Lease.end_date.is_(None)) | (Lease.end_date >= reference_date))
        .order_by(Lease.apartment_id, Lease.start_date)
        .all()
    )


@router.get("/api/leases/history", response_model=list[LeaseResponse])
def list_lease_history(apartment_id: int | None = Query(default=None), db: Session = Depends(get_db)):
    query = db.query(Lease)
    if apartment_id is not None:
        query = query.filter(Lease.apartment_id == apartment_id)
    leases = query.order_by(Lease.apartment_id, Lease.start_date.desc()).all()
    results: list[LeaseResponse] = []
    for lease in leases:
        item = LeaseResponse.model_validate(lease)
        item.final_end_balance = get_lease_final_balance(db, lease.id)
        results.append(item)
    return results


def _validate_deposit_fields(
    deposit_amount: Decimal,
    deposit_deducted_amount: Decimal,
    deposit_returned_amount: Decimal,
) -> None:
    if _decimal(deposit_amount) < ZERO:
        raise HTTPException(status_code=400, detail="Το ποσό εγγύησης δεν μπορεί να είναι αρνητικό.")
    if _decimal(deposit_deducted_amount) < ZERO:
        raise HTTPException(status_code=400, detail="Το ποσό παρακράτησης εγγύησης δεν μπορεί να είναι αρνητικό.")
    if _decimal(deposit_returned_amount) < ZERO:
        raise HTTPException(status_code=400, detail="Το ποσό επιστροφής εγγύησης δεν μπορεί να είναι αρνητικό.")


def _validate_lease_dates(
    db: Session,
    apartment_id: int,
    start_date: date,
    end_date: date | None,
    exclude_lease_id: int | None = None,
) -> None:
    if end_date is not None and end_date < start_date:
        raise HTTPException(
            status_code=400,
            detail="Η ημερομηνία λήξης δεν μπορεί να είναι προγενέστερη της έναρξης.",
        )
    query = db.query(Lease).filter(Lease.apartment_id == apartment_id)
    if exclude_lease_id is not None:
        query = query.filter(Lease.id != exclude_lease_id)

    for existing in query.all():
        # Αν και τα δύο είναι ανοιχτά (end_date is None) -> απαγορεύεται
        if end_date is None and existing.end_date is None:
            raise HTTPException(
                status_code=409,
                detail=f"Υπάρχει ήδη ανοιχτό μισθωτήριο για το διαμέρισμα ({existing.tenant_name}, από {existing.start_date.strftime('%d/%m/%Y')}).",
            )
        # Έλεγχος επικάλυψης διαστημάτων: start_a <= end_b και start_b <= end_a
        starts_before_existing_ends = existing.end_date is None or start_date <= existing.end_date
        existing_starts_before_new_ends = end_date is None or existing.start_date <= end_date
        if starts_before_existing_ends and existing_starts_before_new_ends:
            existing_end_txt = existing.end_date.strftime("%d/%m/%Y") if existing.end_date else "Ανοιχτό"
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Οι ημερομηνίες επικαλύπτονται με υπάρχον μισθωτήριο "
                    f"({existing.tenant_name}: {existing.start_date.strftime('%d/%m/%Y')} – {existing_end_txt})."
                ),
            )


@router.post("/api/leases", response_model=LeaseResponse, status_code=201)
def create_lease(payload: LeaseCreate, db: Session = Depends(get_db)):
    if db.get(Apartment, payload.apartment_id) is None:
        _not_found("Apartment not found")
    _validate_lease_dates(db, payload.apartment_id, payload.start_date, payload.end_date)
    _validate_deposit_fields(
        payload.deposit_amount,
        payload.deposit_deducted_amount,
        payload.deposit_returned_amount,
    )
    lease = Lease(**payload.model_dump())
    db.add(lease)
    db.flush()
    recalculate_apartment_allocations(db, lease.apartment_id)
    db.commit()
    db.refresh(lease)
    return lease


@router.put("/api/leases/{lease_id}", response_model=LeaseResponse, status_code=200)
def update_lease(lease_id: int, payload: LeaseUpdate, db: Session = Depends(get_db)):
    lease = db.get(Lease, lease_id)
    if lease is None:
        _not_found("Lease not found")
    values = payload.model_dump(exclude_unset=True)
    target_apt_id = values.get("apartment_id", lease.apartment_id)
    if db.get(Apartment, target_apt_id) is None:
        _not_found("Apartment not found")
    target_start = values.get("start_date", lease.start_date)
    target_end = values.get("end_date", lease.end_date)
    _validate_lease_dates(db, target_apt_id, target_start, target_end, exclude_lease_id=lease.id)
    _validate_deposit_fields(
        values.get("deposit_amount", lease.deposit_amount),
        values.get("deposit_deducted_amount", lease.deposit_deducted_amount),
        values.get("deposit_returned_amount", lease.deposit_returned_amount),
    )
    old_apt_id = lease.apartment_id
    for field, value in values.items():
        setattr(lease, field, value)
    db.flush()
    recalculate_apartment_allocations(db, lease.apartment_id)
    if old_apt_id != lease.apartment_id:
        recalculate_apartment_allocations(db, old_apt_id)
    db.commit()
    db.refresh(lease)
    return lease


@router.post("/api/leases/{lease_id}/renew", response_model=LeaseRenewResponse, status_code=201)
def renew_lease(lease_id: int, payload: LeaseRenewRequest, db: Session = Depends(get_db)):
    old_lease = db.get(Lease, lease_id)
    if old_lease is None:
        _not_found("Lease not found")

    additional_deposit = _money(payload.additional_deposit)
    if additional_deposit < ZERO:
        raise HTTPException(
            status_code=400,
            detail="Το συμπλήρωμα εγγύησης δεν μπορεί να είναι αρνητικό.",
        )

    if payload.old_end_date is not None:
        old_end_date = payload.old_end_date
    elif old_lease.end_date is not None and old_lease.end_date < payload.new_start_date:
        old_end_date = old_lease.end_date
    else:
        old_end_date = payload.new_start_date - timedelta(days=1)

    if old_end_date < old_lease.start_date:
        raise HTTPException(
            status_code=400,
            detail="Η ημερομηνία λήξης του παλιού μισθωτηρίου δεν μπορεί να είναι προγενέστερη της έναρξής του.",
        )
    if payload.new_start_date <= old_end_date:
        raise HTTPException(
            status_code=400,
            detail="Η ημερομηνία έναρξης του νέου μισθωτηρίου πρέπει να είναι μεταγενέστερη της λήξης του παλιού.",
        )
    if payload.new_end_date is not None and payload.new_end_date < payload.new_start_date:
        raise HTTPException(
            status_code=400,
            detail="Η ημερομηνία λήξης του νέου μισθωτηρίου δεν μπορεί να είναι προγενέστερη της έναρξης.",
        )

    _validate_lease_dates(
        db,
        old_lease.apartment_id,
        payload.new_start_date,
        payload.new_end_date,
        exclude_lease_id=old_lease.id,
    )

    # Κλείνουμε πρώτα το παλιό μισθωτήριο ώστε ο υπολογισμός υπολοίπου να περιλαμβάνει ακριβώς τη διάρκειά του
    old_lease.end_date = old_end_date
    old_lease.deposit_status = "transferred"
    db.flush()

    carried_balance = get_lease_final_balance(db, old_lease.id) if payload.carry_balance else ZERO
    remaining_deposit = max(
        ZERO,
        _money(
            _decimal(old_lease.deposit_amount)
            - _decimal(old_lease.deposit_deducted_amount)
            - _decimal(old_lease.deposit_returned_amount)
        ),
    )
    transferred_deposit = _money(remaining_deposit + additional_deposit)

    new_lease = Lease(
        apartment_id=old_lease.apartment_id,
        tenant_name=old_lease.tenant_name,
        salutation_gender=old_lease.salutation_gender,
        start_date=payload.new_start_date,
        end_date=payload.new_end_date,
        monthly_rent=payload.monthly_rent if payload.monthly_rent is not None else old_lease.monthly_rent,
        is_owner_occupied=old_lease.is_owner_occupied,
        opening_balance=carried_balance,
        deposit_amount=transferred_deposit,
        deposit_deducted_amount=ZERO,
        deposit_returned_amount=ZERO,
        deposit_status="held",
        oil_refund_amount=ZERO,
        notes=payload.notes if payload.notes is not None else old_lease.notes,
    )
    db.add(new_lease)
    db.flush()
    recalculate_apartment_allocations(db, old_lease.apartment_id)
    db.commit()
    db.refresh(old_lease)
    db.refresh(new_lease)

    old_resp = LeaseResponse.model_validate(old_lease)
    old_resp.final_end_balance = get_lease_final_balance(db, old_lease.id)
    new_resp = LeaseResponse.model_validate(new_lease)
    return LeaseRenewResponse(
        old_lease=old_resp,
        new_lease=new_resp,
        carried_balance=carried_balance,
        transferred_deposit=transferred_deposit,
    )


@router.delete("/api/leases/{lease_id}", status_code=204)
def delete_lease(lease_id: int, db: Session = Depends(get_db)):
    lease = db.get(Lease, lease_id)
    if lease is None:
        _not_found("Lease not found")
    db.delete(lease)
    db.commit()
    return None


def _build_doorbell_label(full_name: str, apt_name: str, is_closed: bool) -> str:
    if is_closed or not full_name.strip():
        return ""
    sep = " " if len(full_name) > 15 else "\n"
    floor_txt = apt_name[:6] if len(apt_name) > 12 else apt_name
    return f"{full_name}{sep}{floor_txt}"


@router.get("/api/doorbells")
def list_doorbells(
    building_id: int | None = Query(default=None),
    year: int | None = Query(default=None),
    month: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    if year is None or month is None:
        today = date.today()
        year, month = today.year, today.month
    q = db.query(Apartment)
    if building_id is not None:
        q = q.filter(Apartment.building_id == building_id)
    apartments = q.order_by(Apartment.building_id, Apartment.sort_order, Apartment.id).all()

    out = []
    for apt in apartments:
        status, _, lease = get_active_lease(db, apt.id, year, month)
        is_closed = status == "Κ"
        primary_name = "" if is_closed else (lease.tenant_name if lease else (apt.owner_name or ""))
        extra = (apt.extra_doorbell_name or "").strip()
        full_name = f"{primary_name}\n{extra}".strip() if (primary_name and extra) else (primary_name or extra)
        out.append({
            "id": apt.id,
            "building_id": apt.building_id,
            "apartment_name": apt.name,
            "status": status,
            "primary_name": primary_name,
            "extra_doorbell_name": extra,
            "full_name": "" if is_closed else full_name,
            "label_text": _build_doorbell_label(full_name, apt.name, is_closed),
        })
    return out


@router.put("/api/doorbells/{apartment_id}")
def update_doorbell(apartment_id: int, payload: DoorbellUpdate, db: Session = Depends(get_db)):
    apartment = db.get(Apartment, apartment_id)
    if apartment is None:
        _not_found("Apartment not found")
    apartment.extra_doorbell_name = (payload.extra_doorbell_name or "").strip() or None
    db.commit()
    db.refresh(apartment)
    return {"id": apartment.id, "extra_doorbell_name": apartment.extra_doorbell_name}
