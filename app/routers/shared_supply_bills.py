from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.calculator import (
    ZERO,
    _decimal,
    build_leases_by_apartment,
    calculate_bill_distribution,
    calculate_shared_supply_distribution,
    get_active_lease,
)
from app.database import get_db
from app.models.models import (
    AllocationProfile,
    Apartment,
    Building,
    MonthlySetting,
    OilPayment,
    OilPurchase,
    OilPurchaseAllocation,
    OilTankBalance,
    SharedSupply,
    SharedSupplyBill,
    SharedSupplyBillAllocation,
    SharedSupplyReading,
)
from app.schemas import (
    SharedSupplyBillCreate,
    SharedSupplyBillUpdate,
)

router = APIRouter()

VALID_ALLOCATION_TARGETS = ("profile", "apartments", "owner_only")


def _resolve_tenant_or_owner(db: Session, apartment_id: int, year: int, month: int) -> str:
    status, _, lease = get_active_lease(db, apartment_id, year, month)
    if status == "Α" and lease and lease.tenant_name:
        return lease.tenant_name
    apt = db.get(Apartment, apartment_id)
    if apt and apt.owner_name:
        return apt.owner_name
    return apt.name if apt else "Ιδιοκτήτης"


def _serialize_bill(b: SharedSupplyBill, breakdown: list[dict], supply: SharedSupply | None = None) -> dict:
    sup = supply if supply is not None else b.shared_supply
    prof = b.allocation_profile or (sup.allocation_profile if sup else None)
    if b.allocation_target == "owner_only":
        eff_mode = "owner_only"
    elif b.allocation_target == "apartments":
        eff_mode = b.apartment_split_mode or "equal"
    elif prof is not None:
        eff_mode = prof.allocation_mode
    elif sup is not None:
        eff_mode = sup.allocation_mode
    else:
        eff_mode = "fixed_pct"

    return {
        "id": b.id,
        "building_id": b.building_id,
        "shared_supply_id": b.shared_supply_id,
        "supply_name": sup.name if sup else "",
        "allocation_target": b.allocation_target,
        "allocation_profile_id": b.allocation_profile_id,
        "allocation_profile_name": prof.name if prof else None,
        "apartment_split_mode": b.apartment_split_mode,
        "owner_apartment_id": b.owner_apartment_id,
        "owner_apartment_name": b.owner_apartment.name if b.owner_apartment else None,
        "include_in_monthly_sheet": bool(b.include_in_monthly_sheet),
        "track_settlement": bool(b.track_settlement),
        "recurring_rule_id": b.recurring_rule_id,
        "allocation_mode": eff_mode,
        "is_oil": bool(sup.is_oil) if sup else (b.bill_type == "Πετρέλαιο"),
        "bill_type": b.bill_type,
        "bill_date": b.bill_date,
        "billing_year": b.billing_year or b.bill_date.year,
        "billing_month": b.billing_month or b.bill_date.month,
        "description": b.description,
        "period_from": b.period_from,
        "period_to": b.period_to,
        "issue_date": b.issue_date,
        "due_date": b.due_date,
        "amount": b.amount,
        "liters": b.liters,
        "level_before_cm": b.level_before_cm,
        "level_after_cm": b.level_after_cm,
        "price_per_liter": b.price_per_liter,
        "payment_date": b.payment_date,
        "breakdown": breakdown,
        "allocations": [
            {
                "id": a.id,
                "bill_id": a.bill_id,
                "apartment_id": a.apartment_id,
                "apartment_name": a.apartment.name if a.apartment else "",
                "tenant_or_owner_name": a.tenant_or_owner_name,
                "percentage": a.percentage,
                "amount": a.amount,
                "owner_amount": a.owner_amount,
                "paid_date": a.paid_date,
                "notes": a.notes,
            }
            for a in b.allocations
        ],
    }


def _save_bill_snapshot(
    db: Session,
    supply: SharedSupply | None,
    bill: SharedSupplyBill,
    explicit_allocations: list[dict] | None = None,
    prev_paid_map: dict[int, object] | None = None,
    target_apartment_ids: list[int] | None = None,
) -> None:
    b_year = bill.billing_year or bill.bill_date.year
    b_month = bill.billing_month or bill.bill_date.month

    db.query(SharedSupplyBillAllocation).filter(SharedSupplyBillAllocation.bill_id == bill.id).delete()
    db.flush()
    db.expire(bill, ["allocations"])

    if explicit_allocations is not None:
        for item in explicit_allocations:
            aid = item["apartment_id"]
            name = item.get("tenant_or_owner_name") or _resolve_tenant_or_owner(db, aid, b_year, b_month)
            amt = _decimal(item.get("amount", ZERO))
            owner_amt = _decimal(item.get("owner_amount", ZERO))
            if bill.allocation_target == "owner_only":
                owner_amt = owner_amt if owner_amt > ZERO else amt
                amt = ZERO
            db.add(
                SharedSupplyBillAllocation(
                    bill_id=bill.id,
                    apartment_id=aid,
                    tenant_or_owner_name=name,
                    percentage=item.get("percentage", Decimal("0.0000")),
                    amount=amt,
                    owner_amount=owner_amt,
                    paid_date=item.get("paid_date"),
                    notes=item.get("notes"),
                )
            )
        db.flush()
        db.expire(bill, ["allocations"])
        return

    use_supply_series = (
        supply is not None
        and bill.allocation_target == "profile"
        and (bill.allocation_profile_id is None or bill.allocation_profile_id == supply.allocation_profile_id)
    )
    if use_supply_series:
        all_bills = (
            db.query(SharedSupplyBill)
            .filter(SharedSupplyBill.shared_supply_id == supply.id)
            .order_by(SharedSupplyBill.bill_date.asc(), SharedSupplyBill.id.asc())
            .all()
        )
        calc_map = {item["bill_id"]: item for item in calculate_shared_supply_distribution(supply, all_bills, db=db)}
        breakdown = calc_map.get(bill.id, {}).get("breakdown", [])
    else:
        calc = calculate_bill_distribution(
            bill,
            db=db,
            supply=supply,
            target_apartment_ids=target_apartment_ids,
        )
        breakdown = calc.get("breakdown", [])

    for item in breakdown:
        aid = item["apartment_id"]
        name = _resolve_tenant_or_owner(db, aid, b_year, b_month)
        paid_date = item.get("paid_date") or (prev_paid_map or {}).get(aid)
        db.add(
            SharedSupplyBillAllocation(
                bill_id=bill.id,
                apartment_id=aid,
                tenant_or_owner_name=name,
                percentage=item["percentage"],
                amount=item["tenant_charge"],
                owner_amount=item["owner_charge"],
                paid_date=paid_date,
            )
        )
    db.flush()
    db.expire(bill, ["allocations"])


def _sync_oil_tank_from_bill(db: Session, supply: SharedSupply | None, bill: SharedSupplyBill) -> None:
    """Ενημερώνει/συγχρονίζει το απόθεμα δεξαμενής (OilPurchase & OilPurchaseAllocation) όταν καταχωρείται πετρέλαιο με λίτρα."""
    is_oil_bill = bool(supply and supply.is_oil) or bill.bill_type == "Πετρέλαιο"
    liters = _decimal(bill.liters)
    if not is_oil_bill or liters <= ZERO:
        return

    price_per_liter = _decimal(bill.price_per_liter)
    if price_per_liter <= ZERO and _decimal(bill.amount) > ZERO:
        price_per_liter = (_decimal(bill.amount) / liters).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        bill.price_per_liter = price_per_liter

    purchase: OilPurchase | None = None
    if bill.legacy_source == "oil_purchases" and bill.legacy_id:
        purchase = db.get(OilPurchase, bill.legacy_id)

    if purchase is None:
        purchase = OilPurchase(
            building_id=bill.building_id,
            purchase_date=bill.bill_date,
            liters=liters,
            level_before_cm=bill.level_before_cm,
            level_after_cm=bill.level_after_cm,
            price_per_liter=price_per_liter,
            total_cost=_decimal(bill.amount),
        )
        db.add(purchase)
        db.flush()
        bill.legacy_source = "oil_purchases"
        bill.legacy_id = purchase.id
    else:
        purchase.building_id = bill.building_id
        purchase.purchase_date = bill.bill_date
        purchase.liters = liters
        purchase.level_before_cm = bill.level_before_cm
        purchase.level_after_cm = bill.level_after_cm
        purchase.price_per_liter = price_per_liter
        purchase.total_cost = _decimal(bill.amount)
        db.flush()

    db.query(OilPurchaseAllocation).filter(
        OilPurchaseAllocation.oil_purchase_id == purchase.id
    ).delete(synchronize_session=False)
    db.flush()

    for alloc in bill.allocations:
        total_amt = _decimal(alloc.amount) + _decimal(alloc.owner_amount)
        if total_amt <= ZERO:
            continue
        db.add(
            OilPurchaseAllocation(
                oil_purchase_id=purchase.id,
                apartment_id=alloc.apartment_id,
                tenant_or_owner_name=alloc.tenant_or_owner_name,
                percentage=alloc.percentage,
                amount=total_amt,
                notes=alloc.notes,
            )
        )


def _validate_bill_targets(
    db: Session,
    building_id: int,
    supply: SharedSupply | None,
    allocation_target: str,
    allocation_profile_id: int | None,
    owner_apartment_id: int | None,
    target_apartment_ids: list[int],
    has_explicit_allocations: bool,
) -> int | None:
    """Επικυρώνει τα πεδία ανά mode και επιστρέφει το τελικό allocation_profile_id."""
    if allocation_target == "owner_only":
        if owner_apartment_id is not None:
            apt = db.get(Apartment, owner_apartment_id)
            if not apt or apt.building_id != building_id:
                raise HTTPException(status_code=400, detail="Το επιλεγμένο διαμέρισμα ιδιοκτήτη δεν ανήκει στο κτήριο.")
        return None

    if allocation_target == "apartments":
        if not has_explicit_allocations:
            if not target_apartment_ids:
                raise HTTPException(status_code=400, detail="Επιλέξτε τουλάχιστον ένα διαμέρισμα για κατανομή.")
            apts = db.query(Apartment).filter(Apartment.id.in_(set(target_apartment_ids))).all()
            if len(apts) != len(set(target_apartment_ids)) or any(a.building_id != building_id for a in apts):
                raise HTTPException(status_code=400, detail="Ένα ή περισσότερα διαμερίσματα δεν ανήκουν στο κτήριο.")
        return None

    # Mode 'profile'
    eff_profile_id = allocation_profile_id if allocation_profile_id is not None else (
        supply.allocation_profile_id if supply is not None else None
    )
    if eff_profile_id is not None:
        prof = db.get(AllocationProfile, eff_profile_id)
        if not prof or prof.building_id != building_id:
            raise HTTPException(status_code=400, detail="Το προφίλ κατανομής δεν βρέθηκε στο κτήριο.")
    elif supply is None and not has_explicit_allocations:
        raise HTTPException(
            status_code=400,
            detail="Απαιτείται επιλογή Προφίλ Κατανομής ή Παροχής για κατανομή με προφίλ.",
        )
    return eff_profile_id


def _create_bill_impl(
    db: Session,
    payload: SharedSupplyBillCreate,
    supply_id_override: int | None = None,
) -> SharedSupplyBill:
    eff_supply_id = supply_id_override if supply_id_override is not None else payload.shared_supply_id
    supply: SharedSupply | None = None
    if eff_supply_id is not None:
        supply = db.get(SharedSupply, eff_supply_id)
        if not supply:
            raise HTTPException(status_code=404, detail="Η παροχή δεν βρέθηκε.")
        building_id = supply.building_id
        if payload.building_id is not None and payload.building_id != building_id:
            raise HTTPException(status_code=400, detail="Το κτήριο δεν συμφωνεί με την επιλεγμένη παροχή.")
    else:
        if payload.building_id is None:
            raise HTTPException(status_code=400, detail="Απαιτείται building_id για αυτόνομη δαπάνη.")
        if not db.get(Building, payload.building_id):
            raise HTTPException(status_code=404, detail="Το κτήριο δεν βρέθηκε.")
        building_id = payload.building_id

    explicit_allocs = [a.model_dump() for a in payload.allocations] if payload.allocations is not None else None
    target = payload.allocation_target
    eff_profile_id = _validate_bill_targets(
        db=db,
        building_id=building_id,
        supply=supply,
        allocation_target=target,
        allocation_profile_id=payload.allocation_profile_id,
        owner_apartment_id=payload.owner_apartment_id,
        target_apartment_ids=payload.target_apartment_ids,
        has_explicit_allocations=explicit_allocs is not None,
    )

    data = payload.model_dump(exclude={"readings", "allocations", "target_apartment_ids"})
    data["building_id"] = building_id
    data["shared_supply_id"] = eff_supply_id
    data["allocation_profile_id"] = eff_profile_id
    data["profile_id_snapshot"] = eff_profile_id
    if target == "owner_only":
        data["include_in_monthly_sheet"] = False
        data["apartment_split_mode"] = None
    else:
        if target == "apartments" and not data.get("apartment_split_mode"):
            data["apartment_split_mode"] = "custom" if explicit_allocs is not None else "equal"
        if data.get("include_in_monthly_sheet") is None:
            data["include_in_monthly_sheet"] = bool(supply.include_in_monthly_sheet) if supply is not None else True

    if data.get("billing_year") is None:
        data["billing_year"] = payload.bill_date.year
    if data.get("billing_month") is None:
        data["billing_month"] = payload.bill_date.month

    liters = _decimal(data.get("liters"))
    if liters > ZERO and _decimal(data.get("price_per_liter")) <= ZERO and _decimal(data.get("amount")) > ZERO:
        data["price_per_liter"] = (_decimal(data["amount"]) / liters).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    bill = SharedSupplyBill(**data)
    db.add(bill)
    db.flush()

    for r in payload.readings:
        db.add(
            SharedSupplyReading(
                bill_id=bill.id,
                apartment_id=r.apartment_id,
                meter_reading=r.meter_reading,
                paid_date=r.paid_date,
            )
        )
    db.flush()

    _save_bill_snapshot(
        db,
        supply,
        bill,
        explicit_allocations=explicit_allocs,
        target_apartment_ids=payload.target_apartment_ids,
    )
    _sync_oil_tank_from_bill(db, supply, bill)
    db.commit()
    return bill


def _supply_load_options() -> list:
    return [
        selectinload(SharedSupply.members),
        selectinload(SharedSupply.meter_type),
        selectinload(SharedSupply.allocation_profile).selectinload(AllocationProfile.members),
    ]


def _bill_load_options(include_supply: bool = True) -> list:
    opts = [
        selectinload(SharedSupplyBill.allocations).selectinload(SharedSupplyBillAllocation.apartment),
        selectinload(SharedSupplyBill.readings),
        selectinload(SharedSupplyBill.owner_apartment),
        selectinload(SharedSupplyBill.allocation_profile).selectinload(AllocationProfile.members),
    ]
    if include_supply:
        supply_opt = selectinload(SharedSupplyBill.shared_supply)
        opts.extend([
            supply_opt.selectinload(SharedSupply.members),
            supply_opt.selectinload(SharedSupply.meter_type),
            supply_opt.selectinload(SharedSupply.allocation_profile).selectinload(AllocationProfile.members),
        ])
    return opts


def _sup_bill_history_load_options() -> list:
    return [
        selectinload(SharedSupplyBill.allocations),
        selectinload(SharedSupplyBill.readings),
        selectinload(SharedSupplyBill.allocation_profile).selectinload(AllocationProfile.members),
    ]


def _preload_building_context(db: Session, building_ids: set[int]) -> tuple[dict[int, list], dict[int, str]]:
    if not building_ids:
        return {}, {}
    apt_rows = db.execute(
        select(Apartment.id, Apartment.name).where(Apartment.building_id.in_(building_ids))
    ).all()
    apt_names_cache = {row[0]: row[1] for row in apt_rows}
    leases_by_apt = build_leases_by_apartment(db, list(apt_names_cache)) if apt_names_cache else {}
    return leases_by_apt, apt_names_cache


@router.get("/api/shared-supply-bills")
def list_all_shared_supply_bills(
    building_id: int | None = Query(default=None),
    year: int | None = Query(default=None),
    month: int | None = Query(default=None, ge=1, le=12),
    supply_id: int | None = Query(default=None),
    shared_supply_id: int | None = Query(default=None),
    supply_ids: str | None = Query(default=None),
    from_year: int | None = Query(default=None),
    from_month: int | None = Query(default=None, ge=1, le=12),
    to_year: int | None = Query(default=None),
    to_month: int | None = Query(default=None, ge=1, le=12),
    allocation_target: str | None = Query(default=None),
    track_settlement: bool | None = Query(default=None),
    owner_only: bool | None = Query(default=None),
    db: Session = Depends(get_db),
):
    parsed_ids: list[int] = []
    if supply_ids is not None and supply_ids.strip():
        for part in supply_ids.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                parsed_ids.append(int(part))
            except ValueError:
                raise HTTPException(status_code=400, detail=f"Μη έγκυρο supply_ids: '{part}'.")
    if supply_id is not None:
        parsed_ids.append(supply_id)
    if shared_supply_id is not None:
        parsed_ids.append(shared_supply_id)

    if allocation_target is not None and allocation_target not in VALID_ALLOCATION_TARGETS:
        raise HTTPException(status_code=400, detail=f"Μη έγκυρο allocation_target: '{allocation_target}'.")

    q = db.query(SharedSupplyBill).options(*_bill_load_options())
    if building_id is not None:
        q = q.filter(SharedSupplyBill.building_id == building_id)
    if parsed_ids:
        q = q.filter(SharedSupplyBill.shared_supply_id.in_(set(parsed_ids)))
    if allocation_target is not None:
        q = q.filter(SharedSupplyBill.allocation_target == allocation_target)
    if track_settlement is not None:
        q = q.filter(SharedSupplyBill.track_settlement.is_(track_settlement))
    if owner_only is True:
        q = q.filter(SharedSupplyBill.allocation_target == "owner_only")
    elif owner_only is False:
        q = q.filter(SharedSupplyBill.allocation_target != "owner_only")

    matched_bills = q.order_by(SharedSupplyBill.bill_date.asc(), SharedSupplyBill.id.asc()).all()

    start_ym = (from_year, from_month or 1) if from_year is not None else None
    end_ym = (to_year, to_month or 12) if to_year is not None else None

    filtered_bills: list[SharedSupplyBill] = []
    for b in matched_bills:
        b_year = b.billing_year or b.bill_date.year
        b_month = b.billing_month or b.bill_date.month
        if year is not None and b_year != year:
            continue
        if month is not None and b_month != month:
            continue
        if start_ym is not None and (b_year, b_month) < start_ym:
            continue
        if end_ym is not None and (b_year, b_month) > end_ym:
            continue
        filtered_bills.append(b)

    if not filtered_bills:
        return []

    leases_by_apt, apt_names_cache = _preload_building_context(
        db, {b.building_id for b in filtered_bills}
    )

    # Ομαδοποίηση ανά παροχή ώστε να διατηρείται το ιστορικό μετρητών χωρίς N+1 queries
    supply_calc_cache: dict[int, dict[int, dict]] = {}
    supply_objs: dict[int, SharedSupply] = {}
    needed_supply_ids = {b.shared_supply_id for b in filtered_bills if b.shared_supply_id is not None}

    if needed_supply_ids:
        supply_objs = {
            b.shared_supply_id: b.shared_supply
            for b in filtered_bills
            if b.shared_supply_id is not None and b.shared_supply is not None
        }
        bills_by_supply: dict[int, list[SharedSupplyBill]] = defaultdict(list)
        has_subset_filter = (
            allocation_target is not None or track_settlement is not None or owner_only is not None
        )
        if not has_subset_filter:
            for sb in matched_bills:
                if sb.shared_supply_id in needed_supply_ids:
                    bills_by_supply[sb.shared_supply_id].append(sb)
        else:
            all_sup_bills = (
                db.query(SharedSupplyBill)
                .options(*_sup_bill_history_load_options())
                .filter(SharedSupplyBill.shared_supply_id.in_(needed_supply_ids))
                .order_by(SharedSupplyBill.bill_date.asc(), SharedSupplyBill.id.asc())
                .all()
            )
            for sb in all_sup_bills:
                bills_by_supply[sb.shared_supply_id].append(sb)

        for sid, sup in supply_objs.items():
            supply_calc_cache[sid] = {
                item["bill_id"]: item
                for item in calculate_shared_supply_distribution(
                    sup,
                    bills_by_supply.get(sid, []),
                    db=db,
                    leases_by_apt=leases_by_apt,
                    apt_names_cache=apt_names_cache,
                )
            }

    results = []
    for b in filtered_bills:
        if b.shared_supply_id is not None and b.shared_supply_id in supply_calc_cache:
            sup = supply_objs[b.shared_supply_id]
            breakdown = supply_calc_cache[b.shared_supply_id].get(b.id, {}).get("breakdown", [])
            results.append(_serialize_bill(b, breakdown, supply=sup))
        else:
            calc = calculate_bill_distribution(
                b,
                db=db,
                leases_by_apt=leases_by_apt,
                apt_names_cache=apt_names_cache,
            )
            results.append(_serialize_bill(b, calc.get("breakdown", []), supply=None))

    results.sort(key=lambda x: (x["bill_date"], x["id"]), reverse=True)
    return results


@router.get("/api/shared-supplies/{supply_id}/bills")
def list_shared_supply_bills(
    supply_id: int,
    year: int | None = Query(default=None),
    month: int | None = Query(default=None, ge=1, le=12),
    db: Session = Depends(get_db),
):
    supply = (
        db.query(SharedSupply)
        .options(*_supply_load_options())
        .filter(SharedSupply.id == supply_id)
        .first()
    )
    if not supply:
        raise HTTPException(status_code=404, detail="Η παροχή δεν βρέθηκε.")
    bills = (
        db.query(SharedSupplyBill)
        .options(*_bill_load_options(include_supply=False))
        .filter(SharedSupplyBill.shared_supply_id == supply_id)
        .order_by(SharedSupplyBill.bill_date.asc(), SharedSupplyBill.id.asc())
        .all()
    )
    if bills:
        leases_by_apt, apt_names_cache = _preload_building_context(db, {supply.building_id})
        calc_map = {
            item["bill_id"]: item
            for item in calculate_shared_supply_distribution(
                supply,
                bills,
                db=db,
                leases_by_apt=leases_by_apt,
                apt_names_cache=apt_names_cache,
            )
        }
    else:
        calc_map = {}
    out = []
    for b in reversed(bills):
        b_year = b.billing_year or b.bill_date.year
        b_month = b.billing_month or b.bill_date.month
        if year is not None and b_year != year:
            continue
        if month is not None and b_month != month:
            continue
        out.append(_serialize_bill(b, calc_map.get(b.id, {}).get("breakdown", []), supply=supply))
    return out


@router.post("/api/shared-supply-bills", status_code=201)
def create_unified_shared_supply_bill(payload: SharedSupplyBillCreate, db: Session = Depends(get_db)):
    bill = _create_bill_impl(db, payload)
    return {"id": bill.id}


@router.post("/api/shared-supplies/{supply_id}/bills", status_code=201)
def create_shared_supply_bill(supply_id: int, payload: SharedSupplyBillCreate, db: Session = Depends(get_db)):
    bill = _create_bill_impl(db, payload, supply_id_override=supply_id)
    return {"id": bill.id}


@router.put("/api/shared-supply-bills/{bill_id}")
def update_shared_supply_bill(bill_id: int, payload: SharedSupplyBillUpdate, db: Session = Depends(get_db)):
    bill = db.get(SharedSupplyBill, bill_id)
    if not bill:
        raise HTTPException(status_code=404, detail="Ο λογαριασμός δεν βρέθηκε.")

    prev_paid_map = {a.apartment_id: a.paid_date for a in bill.allocations if a.paid_date is not None}
    prev_apt_ids = [a.apartment_id for a in bill.allocations]

    values = payload.model_dump(exclude_unset=True)
    readings_data = values.pop("readings", None)
    allocs_data = values.pop("allocations", None)
    target_apt_ids = values.pop("target_apartment_ids", None)

    for k, v in values.items():
        setattr(bill, k, v)

    supply = db.get(SharedSupply, bill.shared_supply_id) if bill.shared_supply_id is not None else None
    if supply is not None:
        bill.building_id = supply.building_id

    eff_target_apts = target_apt_ids if target_apt_ids is not None else prev_apt_ids
    eff_profile_id = _validate_bill_targets(
        db=db,
        building_id=bill.building_id,
        supply=supply,
        allocation_target=bill.allocation_target,
        allocation_profile_id=bill.allocation_profile_id,
        owner_apartment_id=bill.owner_apartment_id,
        target_apartment_ids=eff_target_apts,
        has_explicit_allocations=allocs_data is not None,
    )
    bill.allocation_profile_id = eff_profile_id
    bill.profile_id_snapshot = eff_profile_id

    if bill.allocation_target == "owner_only":
        bill.include_in_monthly_sheet = False
        bill.apartment_split_mode = None
    elif bill.allocation_target == "apartments" and not bill.apartment_split_mode:
        bill.apartment_split_mode = "custom" if allocs_data is not None else "equal"

    if bill.billing_year is None:
        bill.billing_year = bill.bill_date.year
    if bill.billing_month is None:
        bill.billing_month = bill.bill_date.month

    liters = _decimal(bill.liters)
    if liters > ZERO and "price_per_liter" not in values and _decimal(bill.amount) > ZERO:
        bill.price_per_liter = (_decimal(bill.amount) / liters).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    if readings_data is not None:
        db.query(SharedSupplyReading).filter(SharedSupplyReading.bill_id == bill.id).delete()
        db.flush()
        for r in readings_data:
            db.add(
                SharedSupplyReading(
                    bill_id=bill.id,
                    apartment_id=r["apartment_id"],
                    meter_reading=r.get("meter_reading", Decimal("0.00")),
                    paid_date=r.get("paid_date"),
                )
            )
    db.flush()

    _save_bill_snapshot(
        db,
        supply,
        bill,
        explicit_allocations=allocs_data,
        prev_paid_map=prev_paid_map,
        target_apartment_ids=eff_target_apts,
    )
    _sync_oil_tank_from_bill(db, supply, bill)
    db.commit()
    return {"id": bill.id}


@router.delete("/api/shared-supply-bills/{bill_id}", status_code=204)
def delete_shared_supply_bill(bill_id: int, db: Session = Depends(get_db)):
    bill = db.get(SharedSupplyBill, bill_id)
    if not bill:
        raise HTTPException(status_code=404, detail="Ο λογαριασμός δεν βρέθηκε.")
    linked_purchase_id = bill.legacy_id if bill.legacy_source == "oil_purchases" else None
    db.delete(bill)
    db.flush()
    if linked_purchase_id is not None:
        has_links = bool(
            db.query(OilPayment.id).filter(OilPayment.oil_purchase_id == linked_purchase_id).first()
            or db.query(OilTankBalance.id).filter(OilTankBalance.oil_purchase_id == linked_purchase_id).first()
            or db.query(MonthlySetting.id).filter(MonthlySetting.included_oil_purchase_id == linked_purchase_id).first()
        )
        if not has_links:
            purchase = db.get(OilPurchase, linked_purchase_id)
            if purchase is not None:
                db.delete(purchase)
    db.commit()
