from datetime import datetime, timedelta, timezone
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.database import get_db
from app.routers.open_banking import match_incoming_transaction

mock_router = APIRouter(prefix="/api/banking/mock", tags=["open-banking-mock"])


class SimulateTxPayload(BaseModel):
    booking_date: str
    amount: float
    debtor_name: str = ""
    remittance_info: str = ""


@mock_router.post("/connect")
def mock_connect_bank(db: Session = Depends(get_db)):
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    expires_at = (datetime.now(timezone.utc) + timedelta(days=90)).strftime("%Y-%m-%d %H:%M:%S")
    db.execute(text("""
        INSERT INTO bank_connections
        (session_id, account_uid, iban, aspsp_name, aspsp_country, consent_expires_at, is_active, created_at)
        VALUES (:sid, :uid, :iban, 'Mock Bank (Local Dev)', 'GR', :exp, 1, :now)
    """), {
        "sid": f"mock-sess-{uuid.uuid4().hex[:8]}",
        "uid": f"mock-acc-{uuid.uuid4().hex[:8]}",
        "iban": "GR1601101250000000012300695",
        "exp": expires_at,
        "now": now_str,
    })
    db.commit()
    return {"status": "connected"}


@mock_router.post("/simulate")
def simulate_incoming_transfer(payload: SimulateTxPayload, db: Session = Depends(get_db)):
    if payload.amount <= 0:
        raise HTTPException(status_code=400, detail="Το ποσό πρέπει να είναι θετικό.")

    conn_id = db.execute(text(
        "SELECT id FROM bank_connections WHERE is_active = 1 AND session_id LIKE 'mock-%' ORDER BY id DESC LIMIT 1"
    )).scalar()
    if not conn_id:
        mock_connect_bank(db)
        conn_id = db.execute(text("SELECT id FROM bank_connections ORDER BY id DESC LIMIT 1")).scalar()

    match = match_incoming_transaction(
        db=db,
        amount=payload.amount,
        remittance=payload.remittance_info,
        debtor=payload.debtor_name,
        booking_date=payload.booking_date,
    )

    db.execute(text("""
        INSERT INTO bank_transactions
        (connection_id, transaction_id, booking_date, amount, currency, remittance_info, debtor_name,
         matched_type, matched_apartment_id, matched_year, matched_month, confidence_score, status)
        VALUES (:cid, :tid, :bd, :amt, 'EUR', :rem, :deb, :mt, :aid, :yr, :mo, :sc, 'pending_review')
    """), {
        "cid": int(conn_id),
        "tid": f"MOCK-SIM-{uuid.uuid4().hex[:10]}",
        "bd": payload.booking_date,
        "amt": payload.amount,
        "rem": payload.remittance_info,
        "deb": payload.debtor_name,
        "mt": match["type"],
        "aid": match["apartment_id"],
        "yr": match["year"],
        "mo": match["month"],
        "sc": match["score"],
    })
    db.commit()
    return {"status": "simulated", "match": match}
