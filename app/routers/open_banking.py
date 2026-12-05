from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import time
from typing import Any
import uuid
import unicodedata

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse
import httpx
import jwt
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.database import get_db

router = APIRouter(prefix="/api/banking", tags=["open-banking"])

ENABLE_MOCK_BANKING = os.getenv("ENABLE_MOCK_BANKING", "true").lower() in {"1", "true", "yes"}
EB_API_BASE = "https://enablebanking.com"
EB_APP_ID = os.getenv("ENABLE_BANKING_APP_ID", "")
EB_KEY_PATH = Path(os.getenv("ENABLE_BANKING_PRIVATE_KEY_PATH", "enable_banking_private.pem"))
EB_REDIRECT_URI = os.getenv("ENABLE_BANKING_REDIRECT_URI", "http://localhost:8000/api/banking/callback")


def _eb_headers() -> dict[str, str]:
    if not EB_APP_ID or not EB_KEY_PATH.exists():
        raise HTTPException(status_code=500, detail="Λείπουν οι ρυθμίσεις Enable Banking (APP_ID ή Private Key).")
    now = int(time.time())
    token = jwt.encode(
        {"iss": "enablebanking.com", "aud": "https://enablebanking.com", "iat": now, "exp": now + 3600},
        EB_KEY_PATH.read_text(encoding="utf-8"),
        algorithm="RS256",
        headers={"typ": "JWT", "alg": "RS256", "kid": EB_APP_ID},
    )
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


@router.get("/config")
def get_banking_config() -> dict[str, bool]:
    return {"mock_enabled": ENABLE_MOCK_BANKING}


def _normalize_text(val: str | None) -> str:
    if not val:
        return ""
    decomposed = unicodedata.normalize("NFKD", val.strip())
    no_accents = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", no_accents.upper())


def match_incoming_transaction(db: Session, amount: float, remittance: str, debtor: str, booking_date: str) -> dict[str, Any]:
    """Αντιστοιχίζει εισερχόμενο έμβασμα με Ενοίκιο ή Κοινόχρηστα."""
    rem_norm = _normalize_text(remittance)
    deb_norm = _normalize_text(debtor)
    dt = datetime.strptime(booking_date[:10], "%Y-%m-%d")

    rent_match = re.search(r"RENT-B\d+-A(\d+)-\d+", rem_norm)
    if rent_match:
        return {"type": "rent", "apartment_id": int(rent_match.group(1)), "year": dt.year, "month": dt.month, "score": 100}

    koin_match = re.search(r"KOIN-B\d+-A(\d+)-(\d{2})(\d{2})", rem_norm)
    if koin_match:
        return {
            "type": "utilities",
            "apartment_id": int(koin_match.group(1)),
            "year": 2000 + int(koin_match.group(2)),
            "month": int(koin_match.group(3)),
            "score": 100,
        }

    leases = db.execute(text(
        "SELECT apartment_id, tenant_name, monthly_rent FROM leases WHERE end_date IS NULL OR end_date >= :bd"
    ), {"bd": booking_date[:10]}).fetchall()

    for apt_id, tenant_name, m_rent in leases:
        t_last = _normalize_text(tenant_name).split(" ")[0]
        name_hit = bool(t_last and len(t_last) > 2 and (t_last in deb_norm or t_last in rem_norm))
        rent_hit = abs(float(m_rent or 0) - amount) < 0.05
        if name_hit and rent_hit:
            return {"type": "rent", "apartment_id": apt_id, "year": dt.year, "month": dt.month, "score": 85}
        if name_hit:
            m_type = "utilities" if ("ΚΟΙΝ" in rem_norm or "KOIN" in rem_norm) else "rent"
            return {"type": m_type, "apartment_id": apt_id, "year": dt.year, "month": dt.month, "score": 65}

    return {"type": None, "apartment_id": None, "year": dt.year, "month": dt.month, "score": 0}


class ConnectRequest(BaseModel):
    aspsp_name: str
    aspsp_country: str = "GR"


@router.get("/connections")
def list_connections(db: Session = Depends(get_db)):
    rows = db.execute(text("SELECT * FROM bank_connections WHERE is_active = 1 ORDER BY id DESC")).mappings().all()
    return [dict(r) for r in rows]


@router.post("/connect")
async def start_bank_connection(payload: ConnectRequest):
    valid_until = (datetime.now(timezone.utc) + timedelta(days=90)).isoformat()
    body = {
        "access": {"valid_until": valid_until},
        "aspsp": {"name": payload.aspsp_name, "country": payload.aspsp_country},
        "state": uuid.uuid4().hex,
        "redirect_url": EB_REDIRECT_URI,
        "psu_type": "personal",
    }
    async with httpx.AsyncClient(timeout=20.0) as client:
        res = await client.post(f"{EB_API_BASE}/auth", json=body, headers=_eb_headers())
        if res.status_code >= 400:
            raise HTTPException(status_code=res.status_code, detail=res.text)
        return res.json()


@router.get("/callback")
async def bank_oauth_callback(code: str = Query(...), db: Session = Depends(get_db)):
    async with httpx.AsyncClient(timeout=20.0) as client:
        res = await client.post(f"{EB_API_BASE}/sessions", json={"code": code}, headers=_eb_headers())
        if res.status_code >= 400:
            raise HTTPException(status_code=res.status_code, detail=res.text)
        data = res.json()

    accounts = data.get("accounts") or []
    if not accounts:
        raise HTTPException(status_code=400, detail="Δεν βρέθηκαν τραπεζικοί λογαριασμοί.")

    acc = accounts[0]
    expires_at = (datetime.now(timezone.utc) + timedelta(days=90)).strftime("%Y-%m-%d %H:%M:%S")
    db.execute(text("""
        INSERT INTO bank_connections (session_id, account_uid, iban, aspsp_name, aspsp_country, consent_expires_at)
        VALUES (:sid, :uid, :iban, :bank, :country, :exp)
    """), {
        "sid": data.get("session_id"),
        "uid": acc.get("uid"),
        "iban": (acc.get("account_id") or {}).get("iban", ""),
        "bank": (data.get("aspsp") or {}).get("name", "Bank"),
        "country": (data.get("aspsp") or {}).get("country", "GR"),
        "exp": expires_at,
    })
    db.commit()
    return RedirectResponse(url="/#/pliromes", status_code=302)


@router.post("/sync")
async def sync_bank_transactions(db: Session = Depends(get_db)):
    conns = db.execute(text("SELECT * FROM bank_connections WHERE is_active = 1")).mappings().all()
    inserted = 0
    date_from = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")

    async with httpx.AsyncClient(timeout=25.0) as client:
        for c in conns:
            if str(c["session_id"]).startswith("mock-"):
                continue
            url = f"{EB_API_BASE}/accounts/{c['account_uid']}/transactions?date_from={date_from}"
            res = await client.get(url, headers=_eb_headers())
            if res.status_code >= 400:
                continue
            for tx in res.json().get("transactions", []):
                if tx.get("credit_debit_indicator") != "CRDT":
                    continue
                tx_id = tx.get("transaction_id") or tx.get("entry_reference")
                amt = float((tx.get("transaction_amount") or {}).get("amount", 0))
                rem = " ".join(tx.get("remittance_information") or [])
                debtor = (tx.get("debtor") or {}).get("name", "")
                b_date = tx.get("booking_date") or date_from
                m = match_incoming_transaction(db, amt, rem, debtor, b_date)
                res_ins = db.execute(text("""
                    INSERT OR IGNORE INTO bank_transactions
                    (connection_id, transaction_id, booking_date, amount, remittance_info, debtor_name,
                     matched_type, matched_apartment_id, matched_year, matched_month, confidence_score)
                    VALUES (:cid, :tid, :bd, :amt, :rem, :deb, :mt, :aid, :yr, :mo, :sc)
                """), {
                    "cid": c["id"], "tid": tx_id, "bd": b_date, "amt": amt, "rem": rem, "deb": debtor,
                    "mt": m["type"], "aid": m["apartment_id"], "yr": m["year"], "mo": m["month"], "sc": m["score"],
                })
                if res_ins.rowcount:
                    inserted += 1
            db.execute(text("UPDATE bank_connections SET last_synced_at = CURRENT_TIMESTAMP WHERE id = :id"), {"id": c["id"]})
    db.commit()
    return {"synced_new": inserted}


@router.get("/transactions")
def list_bank_transactions(status: str = "pending_review", db: Session = Depends(get_db)):
    rows = db.execute(text("""
        SELECT bt.*, a.name AS apartment_name, b.name AS building_name,
               COALESCE(tp.receipt_printed, 0) AS receipt_printed
        FROM bank_transactions bt
        LEFT JOIN apartments a ON a.id = bt.matched_apartment_id
        LEFT JOIN buildings b ON b.id = a.building_id
        LEFT JOIN tenant_payments tp ON tp.bank_transaction_id = bt.id
        WHERE bt.status = :st ORDER BY bt.booking_date DESC, bt.id DESC
    """), {"st": status}).mappings().all()
    return [dict(r) for r in rows]


class ConfirmTxPayload(BaseModel):
    apartment_id: int
    matched_type: str
    year: int
    month: int


@router.post("/transactions/{tx_id}/confirm")
def confirm_bank_transaction(tx_id: int, body: ConfirmTxPayload, db: Session = Depends(get_db)):
    tx = db.execute(text("SELECT * FROM bank_transactions WHERE id = :id"), {"id": tx_id}).mappings().first()
    if not tx:
        raise HTTPException(status_code=404, detail="Η συναλλαγή δεν βρέθηκε.")

    blank_row = db.execute(text("""
        SELECT id FROM tenant_payments
        WHERE apartment_id = :aid AND billing_year = :yr AND billing_month = :mo
          AND COALESCE(rent_amount_paid, 0) = 0 AND COALESCE(utilities_amount_paid, 0) = 0
          AND rent_payment_date IS NULL AND utilities_payment_date IS NULL
        ORDER BY id ASC LIMIT 1
    """), {"aid": body.apartment_id, "yr": body.year, "mo": body.month}).first()

    clean_note = (tx["remittance_info"] or "").strip()

    if blank_row:
        if body.matched_type == "rent":
            db.execute(text("""
                UPDATE tenant_payments
                SET rent_amount_paid = :amt, rent_payment_date = :bd, source = 'open_banking',
                    bank_transaction_id = :tid, notes = COALESCE(NULLIF(:nt, ''), notes)
                WHERE id = :pid
            """), {"amt": tx["amount"], "bd": tx["booking_date"], "tid": tx_id, "nt": clean_note, "pid": blank_row[0]})
        else:
            db.execute(text("""
                UPDATE tenant_payments
                SET utilities_amount_paid = :amt, utilities_payment_date = :bd, source = 'open_banking',
                    bank_transaction_id = :tid, notes = COALESCE(NULLIF(:nt, ''), notes)
                WHERE id = :pid
            """), {"amt": tx["amount"], "bd": tx["booking_date"], "tid": tx_id, "nt": clean_note, "pid": blank_row[0]})
    else:
        db.execute(text("""
            INSERT INTO tenant_payments
            (apartment_id, billing_year, billing_month, rent_payment_date, rent_amount_paid,
             utilities_payment_date, utilities_amount_paid, receipt_printed, notes, source, bank_transaction_id)
            VALUES (:aid, :yr, :mo, :rdate, :ramt, :udate, :uamt, 0, :notes, 'open_banking', :tid)
        """), {
            "aid": body.apartment_id, "yr": body.year, "mo": body.month,
            "rdate": tx["booking_date"] if body.matched_type == "rent" else None,
            "ramt": tx["amount"] if body.matched_type == "rent" else 0,
            "udate": tx["booking_date"] if body.matched_type == "utilities" else None,
            "uamt": tx["amount"] if body.matched_type == "utilities" else 0,
            "notes": clean_note or None,
            "tid": tx_id,
        })

    db.execute(text("""
        UPDATE bank_transactions
        SET status = 'matched', matched_apartment_id = :aid, matched_type = :mt, matched_year = :yr, matched_month = :mo
        WHERE id = :id
    """), {"id": tx_id, "aid": body.apartment_id, "mt": body.matched_type, "yr": body.year, "mo": body.month})
    db.commit()
    return {"status": "matched"}


@router.post("/transactions/{tx_id}/ignore")
def ignore_bank_transaction(tx_id: int, db: Session = Depends(get_db)):
    res = db.execute(text("UPDATE bank_transactions SET status = 'ignored' WHERE id = :id"), {"id": tx_id})
    if not res.rowcount:
        raise HTTPException(status_code=404, detail="Η συναλλαγή δεν βρέθηκε.")
    db.commit()
    return {"status": "ignored"}


@router.get("/reference-codes")
def get_apartment_reference_codes(
    year: int = Query(...),
    month: int = Query(...),
    db: Session = Depends(get_db),
) -> dict[int, dict[str, str]]:
    """Επιστρέφει {apartment_id: {rent_code, koin_code}} για προβολή στον πίνακα πληρωμών."""
    apts = db.execute(text("SELECT id, building_id FROM apartments")).fetchall()
    leases = db.execute(text(
        "SELECT apartment_id, rent_reference_code FROM leases WHERE rent_reference_code IS NOT NULL ORDER BY id DESC"
    )).fetchall()
    rent_by_apt = {}
    for aid, rcode in leases:
        if aid not in rent_by_apt:
            rent_by_apt[int(aid)] = str(rcode)

    ym = f"{year % 100:02d}{month:02d}"
    return {
        int(aid): {
            "rent_code": rent_by_apt.get(int(aid), ""),
            "koin_code": f"KOIN-B{bid}-A{aid}-{ym}",
        }
        for aid, bid in apts
    }


@router.post("/transactions/{tx_id}/restore")
def restore_bank_transaction(tx_id: int, db: Session = Depends(get_db)):
    res = db.execute(
        text("UPDATE bank_transactions SET status = 'pending_review' WHERE id = :id AND status = 'ignored'"),
        {"id": tx_id},
    )
    if not res.rowcount:
        raise HTTPException(status_code=404, detail="Η συναλλαγή δεν βρέθηκε ή δεν είναι αγνοημένη.")
    db.commit()
    return {"status": "pending_review"}


@router.post("/transactions/{tx_id}/unconfirm")
def unconfirm_bank_transaction(tx_id: int, db: Session = Depends(get_db)):
    tx = db.execute(text("SELECT * FROM bank_transactions WHERE id = :id"), {"id": tx_id}).mappings().first()
    if not tx or tx["status"] != "matched":
        raise HTTPException(status_code=404, detail="Η επιβεβαιωμένη συναλλαγή δεν βρέθηκε.")

    pay = db.execute(
        text("SELECT id, utilities_initial_amount, receipt_printed FROM tenant_payments WHERE bank_transaction_id = :tid ORDER BY id DESC LIMIT 1"),
        {"tid": tx_id},
    ).mappings().first()

    if pay and pay["receipt_printed"]:
        raise HTTPException(
            status_code=409,
            detail="Δεν επιτρέπεται η ανάκληση: έχει ήδη εκδοθεί απόδειξη για αυτή την πληρωμή.",
        )

    if not pay:
        amt_col = "utilities_amount_paid" if tx["matched_type"] == "utilities" else "rent_amount_paid"
        dt_col = "utilities_payment_date" if tx["matched_type"] == "utilities" else "rent_payment_date"
        pay = db.execute(text(f"""
            SELECT id, utilities_initial_amount FROM tenant_payments
            WHERE apartment_id = :aid AND billing_year = :yr AND billing_month = :mo
              AND source = 'open_banking' AND ABS({amt_col} - :amt) < 0.01 AND {dt_col} = :bd
            ORDER BY id DESC LIMIT 1
        """), {
            "aid": tx["matched_apartment_id"], "yr": tx["matched_year"],
            "mo": tx["matched_month"], "amt": tx["amount"], "bd": tx["booking_date"],
        }).mappings().first()

    if pay:
        if pay["utilities_initial_amount"] is None:
            db.execute(text("DELETE FROM tenant_payments WHERE id = :pid"), {"pid": pay["id"]})
        else:
            db.execute(text("""
                UPDATE tenant_payments
                SET rent_amount_paid = 0, rent_payment_date = NULL,
                    utilities_amount_paid = 0, utilities_payment_date = NULL,
                    source = 'manual', bank_transaction_id = NULL
                WHERE id = :pid
            """), {"pid": pay["id"]})

    db.execute(text("UPDATE bank_transactions SET status = 'pending_review' WHERE id = :id"), {"id": tx_id})
    db.commit()
    return {"status": "pending_review"}


@router.get("/payment-sources")
def get_payment_sources(year: int = Query(...), month: int = Query(...), db: Session = Depends(get_db)) -> dict[int, str]:
    rows = db.execute(
        text("SELECT id, source FROM tenant_payments WHERE billing_year = :yr AND billing_month = :mo"),
        {"yr": year, "mo": month},
    ).fetchall()
    return {int(r[0]): str(r[1] or "manual") for r in rows}

