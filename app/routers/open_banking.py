from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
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

from app.calculator import (
    _decimal,
    _money,
    calculate_monthly_utilities,
    recalculate_apartment_allocations,
)
from app.database import get_db
from app.models.models import (
    PaymentBillAllocation,
    SharedSupply,
    SharedSupplyBill,
    TenantPayment,
)
from app.schemas import PaymentPinInput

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


_UTILITY_KEYWORDS = (
    "ΚΟΙΝ", "KOIN", "UTILITIES", "ΠΕΤΡΕΛ", "OIL", "ΘΕΡΜΑΝ",
    "ΑΕΡΙΟ", "ΦΥΣΙΚΟ", "GAS", "ΝΕΡΟ", "WATER", "ΡΕΥΜΑ", "ΔΕΗ", "ΕΥΔΑΠ", "ΠΑΡΟΧ",
)
_RENT_KEYWORDS = ("ΕΝΟΙΚ", "ENOIK", "ΜΙΣΘΩ", "RENT")


def _name_matches(full_name: str | None, text_norm: str) -> bool:
    norm = _normalize_text(full_name)
    if not norm or not text_norm:
        return False
    tokens = [tok for tok in re.split(r"[\s\-_/.,]+", norm) if len(tok) > 2]
    return any(tok in text_norm for tok in tokens)


def _apt_matches(apt_name: str | None, rem_norm: str) -> bool:
    norm = _normalize_text(apt_name)
    if not norm or not rem_norm:
        return False
    pattern = rf"(?<![A-ZΑ-Ω0-9]){re.escape(norm)}(?![A-ZΑ-Ω0-9])"
    return bool(re.search(pattern, rem_norm))


def match_incoming_transaction(db: Session, amount: float, remittance: str, debtor: str, booking_date: str) -> dict[str, Any]:
    """Αντιστοιχίζει εισερχόμενο έμβασμα με Ενοίκιο ή Κοινόχρηστα χωρίς κωδικούς RENT-/KOIN-."""
    rem_norm = _normalize_text(remittance)
    deb_norm = _normalize_text(debtor)
    combined_norm = f"{deb_norm} {rem_norm}".strip()
    dt = datetime.strptime(booking_date[:10], "%Y-%m-%d")

    has_util_kw = any(kw in rem_norm for kw in _UTILITY_KEYWORDS)
    has_rent_kw = any(kw in rem_norm for kw in _RENT_KEYWORDS)

    apartments = db.execute(text("SELECT id, building_id, name, owner_name FROM apartments")).fetchall()
    leases = db.execute(text(
        "SELECT apartment_id, tenant_name, monthly_rent FROM leases WHERE end_date IS NULL OR end_date >= :bd ORDER BY start_date DESC"
    ), {"bd": booking_date[:10]}).fetchall()

    lease_by_apt: dict[int, tuple[str, float]] = {}
    for apt_id, tenant_name, m_rent in leases:
        if int(apt_id) not in lease_by_apt:
            lease_by_apt[int(apt_id)] = (tenant_name or "", float(m_rent or 0))

    # Προϋπολογισμός υπολοίπων κοινοχρήστων ανά κτήριο για τον μήνα της συναλλαγής
    util_balances_by_apt: dict[int, list[float]] = {}
    building_ids = {int(row[1]) for row in apartments if row[1] is not None}
    for bid in building_ids:
        try:
            sheet = calculate_monthly_utilities(db, bid, dt.year, dt.month)
            for r in sheet.get("apartments", []):
                aid = int(r["apartment_id"])
                vals: list[float] = []
                next_bal = float(r.get("next_month_balance", 0) or 0)
                total_due = (
                    float(r.get("general_tenant_charge", 0) or 0)
                    + float(r.get("heating_tenant_charge", 0) or 0)
                    + float(r.get("previous_balance", 0) or 0)
                )
                if next_bal > 0.01:
                    vals.append(next_bal)
                if total_due > 0.01:
                    vals.append(total_due)
                util_balances_by_apt[aid] = vals
        except Exception:
            continue

    # Ανεξόφλητο πετρέλαιο ανά διαμέρισμα
    oil_alloc_map = {
        int(r[0]): float(r[1] or 0)
        for r in db.execute(text("SELECT apartment_id, COALESCE(SUM(amount), 0) FROM oil_purchase_allocations GROUP BY apartment_id")).fetchall()
    }
    oil_paid_map = {
        int(r[0]): float(r[1] or 0)
        for r in db.execute(text("SELECT apartment_id, COALESCE(SUM(amount), 0) FROM oil_payments GROUP BY apartment_id")).fetchall()
    }

    # Χρεώσεις κοινών παροχών (snapshots) του τρέχοντος & προηγούμενου μήνα
    prev_y, prev_m = (dt.year - 1, 12) if dt.month == 1 else (dt.year, dt.month - 1)
    ss_allocs_by_apt: dict[int, list[float]] = {}
    try:
        ss_rows = db.execute(text("""
            SELECT a.apartment_id, a.amount
            FROM shared_supply_bill_allocations a
            JOIN shared_supply_bills b ON b.id = a.bill_id
            WHERE (b.billing_year = :y1 AND b.billing_month = :m1)
               OR (b.billing_year = :y2 AND b.billing_month = :m2)
        """), {"y1": dt.year, "m1": dt.month, "y2": prev_y, "m2": prev_m}).fetchall()
        for aid, amt_val in ss_rows:
            v = float(amt_val or 0)
            if v > 0.01:
                ss_allocs_by_apt.setdefault(int(aid), []).append(v)
    except Exception:
        pass

    best = {"type": None, "apartment_id": None, "year": dt.year, "month": dt.month, "score": 0}

    for apt_id, _bld_id, apt_name, owner_name in apartments:
        aid = int(apt_id)
        tenant_name, m_rent = lease_by_apt.get(aid, ("", 0.0))

        name_hit = _name_matches(tenant_name, combined_norm) or _name_matches(owner_name, combined_norm)
        apt_hit = _apt_matches(apt_name, rem_norm)
        if not name_hit and not apt_hit:
            continue

        rent_hit = m_rent > 0.01 and abs(m_rent - amount) < 0.05

        util_candidates = list(util_balances_by_apt.get(aid, []))
        oil_unpaid = max(0.0, oil_alloc_map.get(aid, 0.0) - oil_paid_map.get(aid, 0.0))
        if oil_unpaid > 0.01:
            util_candidates.append(oil_unpaid)
        ss_list = ss_allocs_by_apt.get(aid, [])
        if ss_list:
            util_candidates.extend(ss_list)
            util_candidates.append(sum(ss_list))

        util_amount_hit = any(abs(val - amount) < 0.05 for val in util_candidates)

        if rent_hit and not has_util_kw:
            score = 95 if (name_hit and apt_hit) else (90 if has_rent_kw else 85)
            cand = {"type": "rent", "apartment_id": aid, "year": dt.year, "month": dt.month, "score": score}
        elif util_amount_hit:
            score = 95 if (name_hit and apt_hit) else (90 if has_util_kw else 85)
            cand = {"type": "utilities", "apartment_id": aid, "year": dt.year, "month": dt.month, "score": score}
        else:
            m_type = "utilities" if has_util_kw else "rent"
            score = 75 if (name_hit and apt_hit) else (70 if (has_util_kw or has_rent_kw) else 65)
            cand = {"type": m_type, "apartment_id": aid, "year": dt.year, "month": dt.month, "score": score}

        if cand["score"] > best["score"]:
            best = cand

    return best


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
    reserved_supply_id: int | None = None
    pins: list[PaymentPinInput] = []


@router.post("/transactions/{tx_id}/confirm")
def confirm_bank_transaction(tx_id: int, body: ConfirmTxPayload, db: Session = Depends(get_db)):
    tx = db.execute(text("SELECT * FROM bank_transactions WHERE id = :id"), {"id": tx_id}).mappings().first()
    if not tx:
        raise HTTPException(status_code=404, detail="Η συναλλαγή δεν βρέθηκε.")

    tx_amount = _money(tx["amount"])
    is_utilities = body.matched_type == "utilities"

    if is_utilities:
        if body.reserved_supply_id is not None and db.get(SharedSupply, body.reserved_supply_id) is None:
            raise HTTPException(status_code=404, detail="Shared supply not found")
        if body.pins:
            pins_total = _money(sum((_decimal(p.amount) for p in body.pins), Decimal("0.00")))
            if pins_total > tx_amount:
                raise HTTPException(
                    status_code=400,
                    detail="Το άθροισμα των κλειδωμένων ποσών (pins) υπερβαίνει το ποσό του εμβάσματος.",
                )
            for pin in body.pins:
                if db.get(SharedSupplyBill, pin.bill_id) is None:
                    raise HTTPException(status_code=404, detail=f"Bill #{pin.bill_id} not found")

    blank_row = db.execute(text("""
        SELECT id FROM tenant_payments
        WHERE apartment_id = :aid AND billing_year = :yr AND billing_month = :mo
          AND COALESCE(rent_amount_paid, 0) = 0 AND COALESCE(utilities_amount_paid, 0) = 0
          AND rent_payment_date IS NULL AND utilities_payment_date IS NULL
        ORDER BY id ASC LIMIT 1
    """), {"aid": body.apartment_id, "yr": body.year, "mo": body.month}).first()

    clean_note = (tx["remittance_info"] or "").strip()
    tx_date = date.fromisoformat(str(tx["booking_date"])[:10])

    if blank_row:
        payment = db.get(TenantPayment, int(blank_row[0]))
        if body.matched_type == "rent":
            payment.rent_amount_paid = tx_amount
            payment.rent_payment_date = tx_date
        else:
            payment.utilities_amount_paid = tx_amount
            payment.utilities_payment_date = tx_date
            payment.reserved_supply_id = body.reserved_supply_id
        payment.source = "open_banking"
        payment.bank_transaction_id = tx_id
        if clean_note:
            payment.notes = clean_note
        db.flush()
    else:
        payment = TenantPayment(
            apartment_id=body.apartment_id,
            billing_year=body.year,
            billing_month=body.month,
            rent_payment_date=tx_date if body.matched_type == "rent" else None,
            rent_amount_paid=tx_amount if body.matched_type == "rent" else Decimal("0.00"),
            utilities_payment_date=tx_date if is_utilities else None,
            utilities_amount_paid=tx_amount if is_utilities else Decimal("0.00"),
            reserved_supply_id=body.reserved_supply_id if is_utilities else None,
            receipt_printed=False,
            notes=clean_note or None,
            source="open_banking",
            bank_transaction_id=tx_id,
        )
        db.add(payment)
        db.flush()

    if is_utilities and body.pins:
        for pin in body.pins:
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

    if is_utilities:
        db.expire(payment, ["bill_allocations"])
        recalculate_apartment_allocations(db, body.apartment_id)

    db.execute(text("""
        UPDATE bank_transactions
        SET status = 'matched', matched_apartment_id = :aid, matched_type = :mt, matched_year = :yr, matched_month = :mo
        WHERE id = :id
    """), {"id": tx_id, "aid": body.apartment_id, "mt": body.matched_type, "yr": body.year, "mo": body.month})
    db.commit()
    return {"status": "matched", "payment_id": payment.id}


@router.post("/transactions/{tx_id}/ignore")
def ignore_bank_transaction(tx_id: int, db: Session = Depends(get_db)):
    res = db.execute(text("UPDATE bank_transactions SET status = 'ignored' WHERE id = :id"), {"id": tx_id})
    if not res.rowcount:
        raise HTTPException(status_code=404, detail="Η συναλλαγή δεν βρέθηκε.")
    db.commit()
    return {"status": "ignored"}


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

    if pay:
        locked_alloc = (
            db.query(PaymentBillAllocation)
            .filter(
                PaymentBillAllocation.tenant_payment_id == pay["id"],
                PaymentBillAllocation.is_locked.is_(True),
            )
            .first()
        )
        if locked_alloc is not None:
            raise HTTPException(
                status_code=409,
                detail="Δεν επιτρέπεται η ανάκληση: η πληρωμή έχει κλειδωμένες αντιστοιχίσεις.",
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
                    reserved_supply_id = NULL,
                    source = 'manual', bank_transaction_id = NULL
                WHERE id = :pid
            """), {"pid": pay["id"]})
        if tx["matched_apartment_id"] is not None:
            db.flush()
            recalculate_apartment_allocations(db, int(tx["matched_apartment_id"]))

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

