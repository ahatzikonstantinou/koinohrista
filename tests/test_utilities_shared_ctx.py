"""Tests για το request-scoped preloading (`build_shared_context`) στα utilities/dashboard (Βήμα 3)."""

from datetime import date
from decimal import Decimal

from sqlalchemy import event

from app.calculator import calculate_dashboard, calculate_monthly_utilities
from app.calculator.utilities import build_shared_context
from app.models.models import TenantPayment

from test_settlement import _add_bill, _seed_basic_building, db_session  # noqa: F401


def _seed_period_data(db):
    bld, apt1, apt2, _, sup_clean, _, lease1, _ = _seed_basic_building(db)
    for month in (1, 2):
        _add_bill(
            db, bld.id, 2026, month, "100.00",
            {apt1.id: Decimal("50.00"), apt2.id: Decimal("50.00")},
            shared_supply_id=sup_clean.id, description=f"Καθαριότητα {month}",
        )
    _add_bill(
        db, bld.id, 2026, 2, "60.00",
        {apt1.id: Decimal("30.00"), apt2.id: Decimal("30.00")},
        description="Έκτακτη", track_settlement=True,
    )
    db.add(TenantPayment(
        apartment_id=apt1.id, billing_year=2026, billing_month=1,
        rent_amount_paid=Decimal("400.00"), utilities_amount_paid=Decimal("50.00"),
        utilities_payment_date=date(2026, 1, 20),
    ))
    db.commit()
    return bld, apt1, apt2


def test_monthly_utilities_with_shared_ctx_matches_standalone(db_session):
    bld, apt1, apt2 = _seed_period_data(db_session)

    plain = calculate_monthly_utilities(db_session, bld.id, 2026, 2)
    ctx = build_shared_context(db_session, [bld.id])
    shared = calculate_monthly_utilities(db_session, bld.id, 2026, 2, shared_ctx=ctx)

    def strip(res):
        return [{k: v for k, v in row.items() if k != "lease"} for row in res["apartments"]]

    assert strip(plain) == strip(shared)
    assert plain["general_total"] == shared["general_total"] == Decimal("160.00")
    row1 = next(r for r in shared["apartments"] if r["apartment_id"] == apt1.id)
    assert row1["previous_balance"] == Decimal("50.00") - Decimal("50.00")
    assert row1["monthly_charge"] == Decimal("80.00")
    assert row1["special_tracking"]["charged"] == Decimal("30.00")


def test_dashboard_reuses_special_tracking_and_has_bounded_queries(db_session):
    bld, apt1, apt2 = _seed_period_data(db_session)

    statements = []
    engine = db_session.get_bind()

    def _count(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _count)
    try:
        data = calculate_dashboard(db_session, 2026, 2)
    finally:
        event.remove(engine, "before_cursor_execute", _count)

    assert len(data["apartments"]) == 2
    row1 = next(r for r in data["apartments"] if r["apartment_id"] == apt1.id)
    assert row1["special_tracking"]["charged"] == Decimal("30.00")
    assert data["special_tracking_unpaid"] == Decimal("60.00")
    # Σταθερός αριθμός queries (ανεξάρτητος των διαμερισμάτων/δαπανών)· προηγουμένως ~εκατοντάδες.
    assert len(statements) < 60, len(statements)
