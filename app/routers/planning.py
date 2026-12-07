"""Router Προγραμματισμού: Επαναλαμβανόμενες Δαπάνες («Στο Περίπου» / Σταθερού Κύκλου) & To-Do Εργασίες."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.calculator import (
    ZERO,
    _money,
    get_active_reminders,
    recalculate_apartment_allocations,
)
from app.database import get_db
from app.models.models import (
    AllocationProfile,
    Apartment,
    Building,
    MaintenanceTask,
    RecurringExpenseRule,
    RecurringExpenseWindow,
    RecurringOccurrenceLog,
    SharedSupply,
    SharedSupplyBill,
)
from app.routers.shared_supply_bills import (
    _save_bill_snapshot,
    _sync_oil_tank_from_bill,
    _validate_bill_targets,
)
from app.schemas import (
    MaintenanceTaskConvertToExpenseRequest,
    MaintenanceTaskCreate,
    MaintenanceTaskResponse,
    MaintenanceTaskUpdate,
    RecurringExpenseRuleCreate,
    RecurringExpenseRuleResponse,
    RecurringExpenseRuleUpdate,
    RecurringOccurrenceAction,
    RecurringOccurrenceLogResponse,
)

router = APIRouter()


def _validate_rule_links(
    db: Session,
    building_id: int,
    shared_supply_id: int | None,
    allocation_profile_id: int | None,
) -> None:
    if shared_supply_id is not None:
        sup = db.get(SharedSupply, shared_supply_id)
        if sup is None:
            raise HTTPException(status_code=404, detail="Η παροχή δεν βρέθηκε.")
        if sup.building_id != building_id:
            raise HTTPException(status_code=400, detail="Η παροχή δεν ανήκει στο επιλεγμένο κτήριο.")
    if allocation_profile_id is not None:
        prof = db.get(AllocationProfile, allocation_profile_id)
        if prof is None:
            raise HTTPException(status_code=404, detail="Το προφίλ κατανομής δεν βρέθηκε.")
        if prof.building_id != building_id:
            raise HTTPException(status_code=400, detail="Το προφίλ κατανομής δεν ανήκει στο επιλεγμένο κτήριο.")


# ---------------------------------------------------------------------------
# Recurring Expense Rules CRUD & Planning Actions
# ---------------------------------------------------------------------------

@router.get("/api/recurring-rules", response_model=list[RecurringExpenseRuleResponse])
def list_recurring_rules(
    building_id: int | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    db: Session = Depends(get_db),
):
    stmt = (
        select(RecurringExpenseRule)
        .options(selectinload(RecurringExpenseRule.windows))
        .order_by(RecurringExpenseRule.building_id.asc(), RecurringExpenseRule.id.asc())
    )
    if building_id is not None:
        stmt = stmt.where(RecurringExpenseRule.building_id == building_id)
    if is_active is not None:
        stmt = stmt.where(RecurringExpenseRule.is_active.is_(is_active))
    return list(db.scalars(stmt))


@router.post("/api/recurring-rules", response_model=RecurringExpenseRuleResponse, status_code=201)
def create_recurring_rule(payload: RecurringExpenseRuleCreate, db: Session = Depends(get_db)):
    if db.get(Building, payload.building_id) is None:
        raise HTTPException(status_code=404, detail="Το κτήριο δεν βρέθηκε.")

    _validate_rule_links(db, payload.building_id, payload.shared_supply_id, payload.allocation_profile_id)

    if payload.schedule_type == "fixed_cycle" and payload.interval_months is None:
        raise HTTPException(status_code=400, detail="Απαιτείται interval_months για κανόνα σταθερού κύκλου.")

    data = payload.model_dump(exclude={"windows"})
    rule = RecurringExpenseRule(**data)
    db.add(rule)
    db.flush()

    for idx, w in enumerate(payload.windows):
        w_data = w.model_dump()
        if w_data.get("sort_order", 0) == 0 and idx > 0:
            w_data["sort_order"] = idx
        db.add(RecurringExpenseWindow(rule_id=rule.id, **w_data))

    db.commit()
    db.refresh(rule)
    return db.scalars(
        select(RecurringExpenseRule)
        .where(RecurringExpenseRule.id == rule.id)
        .options(selectinload(RecurringExpenseRule.windows))
    ).first()


@router.get("/api/recurring-rules/{rule_id}", response_model=RecurringExpenseRuleResponse)
def get_recurring_rule(rule_id: int, db: Session = Depends(get_db)):
    rule = db.scalars(
        select(RecurringExpenseRule)
        .where(RecurringExpenseRule.id == rule_id)
        .options(selectinload(RecurringExpenseRule.windows))
    ).first()
    if rule is None:
        raise HTTPException(status_code=404, detail="Ο κανόνας επαναλαμβανόμενης δαπάνης δεν βρέθηκε.")
    return rule


@router.put("/api/recurring-rules/{rule_id}", response_model=RecurringExpenseRuleResponse)
def update_recurring_rule(
    rule_id: int,
    payload: RecurringExpenseRuleUpdate,
    db: Session = Depends(get_db),
):
    rule = db.scalars(
        select(RecurringExpenseRule)
        .where(RecurringExpenseRule.id == rule_id)
        .options(selectinload(RecurringExpenseRule.windows))
    ).first()
    if rule is None:
        raise HTTPException(status_code=404, detail="Ο κανόνας επαναλαμβανόμενης δαπάνης δεν βρέθηκε.")

    update_data = payload.model_dump(exclude_unset=True, exclude={"windows"})
    eff_supply = update_data.get("shared_supply_id", rule.shared_supply_id)
    eff_profile = update_data.get("allocation_profile_id", rule.allocation_profile_id)
    _validate_rule_links(db, rule.building_id, eff_supply, eff_profile)

    eff_schedule = update_data.get("schedule_type", rule.schedule_type)
    eff_interval = update_data.get("interval_months", rule.interval_months)
    if eff_schedule == "fixed_cycle" and eff_interval is None:
        raise HTTPException(status_code=400, detail="Απαιτείται interval_months για κανόνα σταθερού κύκλου.")

    for key, value in update_data.items():
        setattr(rule, key, value)

    if payload.windows is not None:
        rule.windows.clear()
        db.flush()
        for idx, w in enumerate(payload.windows):
            w_data = w.model_dump()
            if w_data.get("sort_order", 0) == 0 and idx > 0:
                w_data["sort_order"] = idx
            rule.windows.append(RecurringExpenseWindow(rule_id=rule.id, **w_data))

    db.commit()
    return db.scalars(
        select(RecurringExpenseRule)
        .where(RecurringExpenseRule.id == rule.id)
        .options(selectinload(RecurringExpenseRule.windows))
    ).first()


@router.delete("/api/recurring-rules/{rule_id}")
def delete_recurring_rule(rule_id: int, db: Session = Depends(get_db)):
    rule = db.get(RecurringExpenseRule, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="Ο κανόνας επαναλαμβανόμενης δαπάνης δεν βρέθηκε.")
    db.delete(rule)
    db.commit()
    return {"status": "deleted", "id": rule_id}


@router.get("/api/planning/reminders")
def list_planning_reminders(
    year: int = Query(..., ge=1),
    month: int = Query(..., ge=1, le=12),
    building_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    return get_active_reminders(db, year, month, building_id=building_id)


@router.post(
    "/api/recurring-rules/{rule_id}/action",
    response_model=RecurringOccurrenceLogResponse,
)
def record_recurring_rule_action(
    rule_id: int,
    payload: RecurringOccurrenceAction,
    db: Session = Depends(get_db),
):
    rule = db.get(RecurringExpenseRule, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="Ο κανόνας επαναλαμβανόμενης δαπάνης δεν βρέθηκε.")

    if payload.window_id is not None:
        win = db.get(RecurringExpenseWindow, payload.window_id)
        if win is None or win.rule_id != rule.id:
            raise HTTPException(status_code=400, detail="Το παράθυρο δεν ανήκει στον επιλεγμένο κανόνα.")

    if payload.linked_bill_id is not None:
        if db.get(SharedSupplyBill, payload.linked_bill_id) is None:
            raise HTTPException(status_code=404, detail="Η συνδεδεμένη δαπάνη δεν βρέθηκε.")

    status_val = "completed" if payload.action == "complete" else "skipped"
    eff_date = payload.action_date or date.today()

    # Upsert log για το ίδιο (rule_id, window_id, occurrence_year, [occurrence_month])
    stmt = select(RecurringOccurrenceLog).where(
        RecurringOccurrenceLog.rule_id == rule.id,
        RecurringOccurrenceLog.occurrence_year == payload.occurrence_year,
    )
    if payload.window_id is not None:
        stmt = stmt.where(RecurringOccurrenceLog.window_id == payload.window_id)
    else:
        stmt = stmt.where(
            RecurringOccurrenceLog.window_id.is_(None),
            RecurringOccurrenceLog.occurrence_month == payload.occurrence_month,
        )

    existing = db.scalars(stmt).first()
    if existing is not None:
        existing.status = status_val
        existing.linked_bill_id = payload.linked_bill_id
        existing.action_date = eff_date
        existing.notes = payload.notes
        if payload.occurrence_month is not None:
            existing.occurrence_month = payload.occurrence_month
        db.commit()
        db.refresh(existing)
        return existing

    log = RecurringOccurrenceLog(
        rule_id=rule.id,
        window_id=payload.window_id,
        occurrence_year=payload.occurrence_year,
        occurrence_month=payload.occurrence_month,
        status=status_val,
        linked_bill_id=payload.linked_bill_id,
        action_date=eff_date,
        notes=payload.notes,
    )
    db.add(log)
    db.commit()
    db.refresh(log)
    return log


@router.get("/api/recurring-rules/{rule_id}/copy-template")
def get_recurring_rule_copy_template(
    rule_id: int,
    year: int | None = Query(default=None, ge=1),
    month: int | None = Query(default=None, ge=1, le=12),
    window_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    """1-κλικ αντιγραφή τελευταίας αντίστοιχης δαπάνης για προ-συμπλήρωση φόρμας δαπάνης."""
    rule = db.scalars(
        select(RecurringExpenseRule)
        .where(RecurringExpenseRule.id == rule_id)
        .options(selectinload(RecurringExpenseRule.windows))
    ).first()
    if rule is None:
        raise HTTPException(status_code=404, detail="Ο κανόνας επαναλαμβανόμενης δαπάνης δεν βρέθηκε.")

    win: RecurringExpenseWindow | None = None
    if window_id is not None:
        win = next((w for w in rule.windows if w.id == window_id), None)
        if win is None:
            raise HTTPException(status_code=400, detail="Το παράθυρο δεν ανήκει στον επιλεγμένο κανόνα.")

    last_bill = db.scalars(
        select(SharedSupplyBill)
        .where(SharedSupplyBill.recurring_rule_id == rule.id)
        .options(selectinload(SharedSupplyBill.allocations))
        .order_by(SharedSupplyBill.bill_date.desc(), SharedSupplyBill.id.desc())
    ).first()

    if last_bill is None and rule.shared_supply_id is not None:
        last_bill = db.scalars(
            select(SharedSupplyBill)
            .where(SharedSupplyBill.shared_supply_id == rule.shared_supply_id)
            .options(selectinload(SharedSupplyBill.allocations))
            .order_by(SharedSupplyBill.bill_date.desc(), SharedSupplyBill.id.desc())
        ).first()

    is_prepaid = bool(win.is_prepaid_or_free) if win is not None else False
    if is_prepaid and (win.estimated_amount is None or _money(win.estimated_amount) == ZERO):
        est_amount = ZERO
    elif last_bill is not None:
        est_amount = _money(last_bill.amount)
    elif win is not None and win.estimated_amount is not None:
        est_amount = _money(win.estimated_amount)
    elif rule.estimated_amount is not None:
        est_amount = _money(rule.estimated_amount)
    else:
        est_amount = ZERO

    target_apartment_ids: list[int] = []
    if last_bill is not None and last_bill.allocation_target == "apartments":
        target_apartment_ids = [a.apartment_id for a in last_bill.allocations]

    desc = rule.title
    if last_bill is not None and last_bill.description:
        desc = last_bill.description
    elif win is not None and win.label:
        desc = f"{rule.title} ({win.label})"

    return {
        "rule_id": rule.id,
        "window_id": win.id if win is not None else None,
        "source_bill_id": last_bill.id if last_bill is not None else None,
        "building_id": rule.building_id,
        "shared_supply_id": last_bill.shared_supply_id if last_bill is not None else rule.shared_supply_id,
        "bill_type": last_bill.bill_type if last_bill is not None else "Τακτικός",
        "description": desc,
        "amount": est_amount,
        "allocation_target": last_bill.allocation_target if last_bill is not None else rule.allocation_target,
        "allocation_profile_id": (
            last_bill.allocation_profile_id if last_bill is not None else rule.allocation_profile_id
        ),
        "apartment_split_mode": last_bill.apartment_split_mode if last_bill is not None else None,
        "owner_apartment_id": last_bill.owner_apartment_id if last_bill is not None else None,
        "target_apartment_ids": target_apartment_ids,
        "include_in_monthly_sheet": last_bill.include_in_monthly_sheet if last_bill is not None else True,
        "track_settlement": last_bill.track_settlement if last_bill is not None else bool(rule.track_settlement),
        "recurring_rule_id": rule.id,
        "billing_year": year,
        "billing_month": month,
        "is_prepaid_or_free": is_prepaid,
    }


# ---------------------------------------------------------------------------
# Maintenance Tasks (To-Do) CRUD & Convert-to-Expense
# ---------------------------------------------------------------------------

@router.get("/api/maintenance-tasks", response_model=list[MaintenanceTaskResponse])
def list_maintenance_tasks(
    building_id: int | None = Query(default=None),
    apartment_id: int | None = Query(default=None),
    status: str | None = Query(default=None),
    include_completed: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    stmt = select(MaintenanceTask).order_by(
        MaintenanceTask.due_date.is_(None),
        MaintenanceTask.due_date.asc(),
        MaintenanceTask.id.desc(),
    )
    if building_id is not None:
        stmt = stmt.where(MaintenanceTask.building_id == building_id)
    if apartment_id is not None:
        stmt = stmt.where(MaintenanceTask.apartment_id == apartment_id)
    if status is not None:
        stmt = stmt.where(MaintenanceTask.status == status)
    elif not include_completed:
        stmt = stmt.where(MaintenanceTask.status.in_(("pending", "in_progress")))
    return list(db.scalars(stmt))


@router.post("/api/maintenance-tasks", response_model=MaintenanceTaskResponse, status_code=201)
def create_maintenance_task(payload: MaintenanceTaskCreate, db: Session = Depends(get_db)):
    if db.get(Building, payload.building_id) is None:
        raise HTTPException(status_code=404, detail="Το κτήριο δεν βρέθηκε.")
    if payload.apartment_id is not None:
        apt = db.get(Apartment, payload.apartment_id)
        if apt is None:
            raise HTTPException(status_code=404, detail="Το διαμέρισμα δεν βρέθηκε.")
        if apt.building_id != payload.building_id:
            raise HTTPException(status_code=400, detail="Το διαμέρισμα δεν ανήκει στο επιλεγμένο κτήριο.")

    data = payload.model_dump()
    if data.get("status") == "completed":
        data["completed_at"] = datetime.now()
    task = MaintenanceTask(**data)
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


@router.get("/api/maintenance-tasks/{task_id}", response_model=MaintenanceTaskResponse)
def get_maintenance_task(task_id: int, db: Session = Depends(get_db)):
    task = db.get(MaintenanceTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Η εργασία συντήρησης δεν βρέθηκε.")
    return task


@router.put("/api/maintenance-tasks/{task_id}", response_model=MaintenanceTaskResponse)
def update_maintenance_task(
    task_id: int,
    payload: MaintenanceTaskUpdate,
    db: Session = Depends(get_db),
):
    task = db.get(MaintenanceTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Η εργασία συντήρησης δεν βρέθηκε.")

    update_data = payload.model_dump(exclude_unset=True)
    if "apartment_id" in update_data and update_data["apartment_id"] is not None:
        apt = db.get(Apartment, update_data["apartment_id"])
        if apt is None:
            raise HTTPException(status_code=404, detail="Το διαμέρισμα δεν βρέθηκε.")
        if apt.building_id != task.building_id:
            raise HTTPException(status_code=400, detail="Το διαμέρισμα δεν ανήκει στο κτήριο της εργασίας.")

    if "linked_bill_id" in update_data and update_data["linked_bill_id"] is not None:
        if db.get(SharedSupplyBill, update_data["linked_bill_id"]) is None:
            raise HTTPException(status_code=404, detail="Η συνδεδεμένη δαπάνη δεν βρέθηκε.")

    for key, value in update_data.items():
        setattr(task, key, value)

    if "status" in update_data:
        if update_data["status"] == "completed" and task.completed_at is None:
            task.completed_at = datetime.now()
        elif update_data["status"] in ("pending", "in_progress"):
            task.completed_at = None

    db.commit()
    db.refresh(task)
    return task


@router.delete("/api/maintenance-tasks/{task_id}")
def delete_maintenance_task(task_id: int, db: Session = Depends(get_db)):
    task = db.get(MaintenanceTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Η εργασία συντήρησης δεν βρέθηκε.")
    db.delete(task)
    db.commit()
    return {"status": "deleted", "id": task_id}


@router.post("/api/maintenance-tasks/{task_id}/convert-to-expense")
def convert_task_to_expense(
    task_id: int,
    payload: MaintenanceTaskConvertToExpenseRequest,
    db: Session = Depends(get_db),
):
    """Μετατρέπει μια εκκρεμή εργασία To-Do σε καταχωρημένη δαπάνη SharedSupplyBill και τη σημειώνει completed."""
    task = db.get(MaintenanceTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Η εργασία συντήρησης δεν βρέθηκε.")
    if task.linked_bill_id is not None and db.get(SharedSupplyBill, task.linked_bill_id) is not None:
        raise HTTPException(status_code=400, detail="Η εργασία έχει ήδη μετατραπεί σε δαπάνη.")

    supply: SharedSupply | None = None
    if payload.shared_supply_id is not None:
        supply = db.get(SharedSupply, payload.shared_supply_id)
        if supply is None:
            raise HTTPException(status_code=404, detail="Η παροχή δεν βρέθηκε.")
        if supply.building_id != task.building_id:
            raise HTTPException(status_code=400, detail="Η παροχή δεν ανήκει στο κτήριο της εργασίας.")

    target = payload.allocation_target
    owner_apt_id = payload.owner_apartment_id
    target_apt_ids = list(payload.target_apartment_ids)

    if target == "owner_only" and owner_apt_id is None and task.apartment_id is not None:
        owner_apt_id = task.apartment_id
    if target == "apartments" and not target_apt_ids and task.apartment_id is not None:
        target_apt_ids = [task.apartment_id]

    eff_profile_id = _validate_bill_targets(
        db=db,
        building_id=task.building_id,
        supply=supply,
        allocation_target=target,
        allocation_profile_id=payload.allocation_profile_id,
        owner_apartment_id=owner_apt_id,
        target_apartment_ids=target_apt_ids,
        has_explicit_allocations=False,
    )

    b_year = payload.billing_year if payload.billing_year is not None else payload.bill_date.year
    b_month = payload.billing_month if payload.billing_month is not None else payload.bill_date.month
    if target == "owner_only":
        include_sheet = False
        split_mode = None
    else:
        split_mode = payload.apartment_split_mode or ("equal" if target == "apartments" else None)
        if payload.include_in_monthly_sheet is not None:
            include_sheet = payload.include_in_monthly_sheet
        else:
            include_sheet = bool(supply.include_in_monthly_sheet) if supply is not None else True

    bill = SharedSupplyBill(
        building_id=task.building_id,
        shared_supply_id=payload.shared_supply_id,
        bill_type="Έκτακτος",
        bill_date=payload.bill_date,
        billing_year=b_year,
        billing_month=b_month,
        amount=_money(payload.amount),
        description=payload.description or task.title,
        allocation_target=target,
        allocation_profile_id=eff_profile_id,
        profile_id_snapshot=eff_profile_id,
        apartment_split_mode=split_mode,
        owner_apartment_id=owner_apt_id,
        include_in_monthly_sheet=include_sheet,
        track_settlement=payload.track_settlement,
        payment_date=payload.payment_date,
    )
    db.add(bill)
    db.flush()

    _save_bill_snapshot(
        db,
        supply,
        bill,
        explicit_allocations=None,
        target_apartment_ids=target_apt_ids,
    )
    _sync_oil_tank_from_bill(db, supply, bill)

    task.linked_bill_id = bill.id
    task.status = "completed"
    task.completed_at = datetime.now()
    db.flush()

    if target != "owner_only":
        for alloc in bill.allocations:
            recalculate_apartment_allocations(db, alloc.apartment_id)

    db.commit()
    db.refresh(task)
    db.refresh(bill)

    return {
        "task": MaintenanceTaskResponse.model_validate(task),
        "bill_id": bill.id,
        "bill_amount": _money(bill.amount),
        "building_id": bill.building_id,
        "billing_year": bill.billing_year,
        "billing_month": bill.billing_month,
        "allocation_target": bill.allocation_target,
    }
