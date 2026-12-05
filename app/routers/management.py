from sqlalchemy import text
from sqlalchemy.orm import Session
from datetime import date
from decimal import Decimal
from html import escape
import base64
import inspect
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.calculator import (
    calculate_gas_distribution,
    calculate_monthly_utilities,
    calculate_shared_supply_distribution,
    get_active_lease,
)
from app.database import get_db
from app.i18n_loader import amount_in_words, get_system_currency, load_locale
from app.models.models import (
    Apartment,
    Building,
    DocumentTemplate,
    Lease,
    MonthlySetting,
    NaturalGasBill,
    OilPayment,
    OilPurchase,
    OilPurchaseAllocation,
    OilTankBalance,
    Receipt,
    SharedSupply,
    SharedSupplyApartment,
    SharedSupplyBill,
    TenantPayment,
    UtilityBill,
)
from app.pdf_generator import (
    DEFAULT_NOTICE_HTML,
    DEFAULT_RECEIPT_HTML,
    format_date,
    format_money,
    generate_doorbells_pdf,
    generate_utilities_table_pdf,
    render_custom_html_pdf,
    replace_custom_placeholders,
)
from app.schemas import (
    LeaseCreate,
    LeaseResponse,
    LeaseUpdate,
    NaturalGasBillCreate,
    NaturalGasBillResponse,
    NaturalGasBillUpdate,
)

router = APIRouter()

SIGNATURE_PATH = Path(__file__).resolve().parent.parent / "frontend" / "assets" / "signature.png"

class DoorbellUpdate(BaseModel):
    extra_doorbell_name: str | None = None


class TemplateUpdate(BaseModel):
    title: str | None = None
    template_body: str


class TemplatePreview(BaseModel):
    template_body: str
    context: dict[str, Any] = {}


def _not_found(detail: str):
    raise HTTPException(status_code=404, detail=detail)


def _attach_rent_codes(db: Session, leases: list[Lease]) -> list[dict[str, Any]]:
    if not leases:
        return []
    serialized = [LeaseResponse.model_validate(item).model_dump() for item in leases]
    cols = [r[1] for r in db.execute(text("PRAGMA table_info(leases)")).fetchall()]
    if "rent_reference_code" not in cols:
        for d in serialized:
            d["rent_reference_code"] = f"RENT-B0-A{d['apartment_id']}-{100 + d['id']}"
        return serialized

    db.execute(text("""
        UPDATE leases
        SET rent_reference_code = 'RENT-B' || COALESCE((SELECT building_id FROM apartments WHERE id = leases.apartment_id), 0)
            || '-A' || apartment_id || '-' || (100 + id)
        WHERE rent_reference_code IS NULL OR rent_reference_code = ''
    """))
    db.commit()
    code_map = dict(db.execute(text("SELECT id, rent_reference_code FROM leases")).fetchall())
    for d in serialized:
        d["rent_reference_code"] = code_map.get(d["id"], "")
    return serialized


@router.get("/api/leases/current")
def list_current_leases(as_of: date | None = Query(default=None), db: Session = Depends(get_db)):
    reference_date = as_of or date.today()
    rows = (
        db.query(Lease)
        .filter(Lease.start_date <= reference_date)
        .filter((Lease.end_date.is_(None)) | (Lease.end_date >= reference_date))
        .order_by(Lease.apartment_id, Lease.start_date)
        .all()
    )
    return _attach_rent_codes(db, rows)


@router.get("/api/leases/history")
def list_lease_history(apartment_id: int | None = Query(default=None), db: Session = Depends(get_db)):
    query = db.query(Lease)
    if apartment_id is not None:
        query = query.filter(Lease.apartment_id == apartment_id)
    rows = query.order_by(Lease.apartment_id, Lease.start_date.desc()).all()
    return _attach_rent_codes(db, rows)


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


@router.post("/api/leases", status_code=201)
def create_lease(payload: LeaseCreate, db: Session = Depends(get_db)):
    if db.get(Apartment, payload.apartment_id) is None:
        _not_found("Apartment not found")
    _validate_lease_dates(db, payload.apartment_id, payload.start_date, payload.end_date)
    lease = Lease(**payload.model_dump())
    db.add(lease)
    db.commit()
    db.refresh(lease)
    return _attach_rent_codes(db, [lease])[0]


@router.put("/api/leases/{lease_id}", status_code=200)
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
    for field, value in values.items():
        setattr(lease, field, value)
    db.commit()
    db.refresh(lease)
    return _attach_rent_codes(db, [lease])[0]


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


def _gas_distribution(db: Session, bill_id: int | None = None, year: int | None = None, month: int | None = None):
    candidates = {
        "db": db,
        "bill_id": bill_id,
        "gas_bill_id": bill_id,
        "billing_year": year,
        "billing_month": month,
        "year": year,
        "month": month,
    }
    try:
        parameters = inspect.signature(calculate_gas_distribution).parameters
    except (TypeError, ValueError):
        parameters = {}

    kwargs = {name: candidates[name] for name in parameters if name in candidates and candidates[name] is not None}
    args: list[Any] = []
    if "db" not in parameters:
        positional = [name for name in parameters if name not in ("billing_year", "billing_month", "year", "month", "bill_id", "gas_bill_id")]
        if positional:
            args.append(db)
    try:
        return calculate_gas_distribution(*args, **kwargs)
    except TypeError:
        if bill_id is not None:
            return calculate_gas_distribution(db, bill_id)
        return calculate_gas_distribution(db)


@router.get("/api/gas")
def list_gas_bills(db: Session = Depends(get_db)):
    bills = db.query(NaturalGasBill).order_by(NaturalGasBill.bill_date.asc(), NaturalGasBill.id.asc()).all()
    calc_map = {item["bill_id"]: item for item in calculate_gas_distribution(bills)}
    out = []
    for b in reversed(bills):
        row = NaturalGasBillResponse.model_validate(b).model_dump()
        row.update(calc_map.get(b.id, {}))
        out.append(row)
    return out


@router.post("/api/gas", response_model=NaturalGasBillResponse, status_code=201)
def create_gas_bill(payload: NaturalGasBillCreate, db: Session = Depends(get_db)):
    bill = NaturalGasBill(**payload.model_dump())
    db.add(bill)
    db.commit()
    db.refresh(bill)
    return bill


@router.put("/api/gas/{bill_id}", response_model=NaturalGasBillResponse)
def update_gas_bill(bill_id: int, payload: NaturalGasBillUpdate, db: Session = Depends(get_db)):
    bill = db.get(NaturalGasBill, bill_id)
    if bill is None:
        _not_found("Gas bill not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(bill, field, value)
    db.commit()
    db.refresh(bill)
    return bill


@router.delete("/api/gas/{bill_id}", status_code=204)
def delete_gas_bill(bill_id: int, db: Session = Depends(get_db)):
    bill = db.get(NaturalGasBill, bill_id)
    if bill is None:
        _not_found("Gas bill not found")
    db.delete(bill)
    db.commit()
    return None


def _template(doc_type: str, lang: str, db: Session) -> DocumentTemplate:
    if doc_type not in ("receipt", "notice"):
        raise HTTPException(status_code=400, detail="doc_type must be receipt or notice")
    safe_lang = (lang or "el").strip().lower() or "el"
    template = (
        db.query(DocumentTemplate)
        .filter(DocumentTemplate.doc_type == doc_type, DocumentTemplate.lang == safe_lang)
        .first()
    )
    if template is None:
        base_tpl = (
            db.query(DocumentTemplate)
            .filter(DocumentTemplate.doc_type == doc_type, DocumentTemplate.lang == "el")
            .first()
        )
        default_html = (
            base_tpl.default_body
            if base_tpl
            else (DEFAULT_RECEIPT_HTML if doc_type == "receipt" else DEFAULT_NOTICE_HTML)
        )
        title = (
            ("Απόδειξη Είσπραξης" if doc_type == "receipt" else "Ειδοποίηση Κοινοχρήστων")
            if safe_lang == "el"
            else ("Rent & Utilities Receipt" if doc_type == "receipt" else "Utilities Notice")
        )
        template = DocumentTemplate(
            doc_type=doc_type,
            lang=safe_lang,
            title=title,
            template_body=default_html,
            default_body=default_html,
        )
        db.add(template)
        db.commit()
        db.refresh(template)
    return template


@router.get("/api/templates/{doc_type}")
def get_template(doc_type: str, request: Request, lang: str | None = Query(default=None), db: Session = Depends(get_db)):
    active_lang = lang or request.cookies.get("koinohrista_lang", "el")
    return _template(doc_type, active_lang, db)


@router.put("/api/templates/{doc_type}")
def update_template(
    doc_type: str,
    payload: TemplateUpdate,
    request: Request,
    lang: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    active_lang = lang or request.cookies.get("koinohrista_lang", "el")
    template = _template(doc_type, active_lang, db)
    if payload.title is not None:
        template.title = payload.title
    template.template_body = payload.template_body
    db.commit()
    db.refresh(template)
    return template


@router.post("/api/templates/{doc_type}/reset")
def reset_template(doc_type: str, request: Request, lang: str | None = Query(default=None), db: Session = Depends(get_db)):
    active_lang = lang or request.cookies.get("koinohrista_lang", "el")
    template = _template(doc_type, active_lang, db)
    default_html = DEFAULT_RECEIPT_HTML if doc_type == "receipt" else DEFAULT_NOTICE_HTML
    template.default_body = default_html
    template.template_body = default_html
    db.commit()
    db.refresh(template)
    return template


@router.post("/api/templates/{doc_type}/preview-html")
def preview_template_html(
    doc_type: str,
    payload: TemplatePreview,
    request: Request,
    lang: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    if doc_type not in ("receipt", "notice"):
        raise HTTPException(status_code=400, detail="doc_type must be receipt or notice")
    active_lang = lang or request.cookies.get("koinohrista_lang", "el")
    apt_id = payload.context.get("apartment_id")
    year = int(payload.context.get("year") or date.today().year)
    month = int(payload.context.get("month") or date.today().month)
    ctx = _build_document_context(db, int(apt_id), year, month, lang=active_lang) if apt_id else payload.context
    html = replace_custom_placeholders(payload.template_body, ctx)
    return Response(content=html, media_type="text/html; charset=utf-8")


@router.post("/api/templates/{doc_type}/preview")
def preview_template(
    doc_type: str,
    payload: TemplatePreview,
    request: Request,
    lang: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    if doc_type not in ("receipt", "notice"):
        raise HTTPException(status_code=400, detail="doc_type must be receipt or notice")
    active_lang = lang or request.cookies.get("koinohrista_lang", "el")
    apt_id = payload.context.get("apartment_id")
    year = int(payload.context.get("year") or date.today().year)
    month = int(payload.context.get("month") or date.today().month)
    ctx = _build_document_context(db, int(apt_id), year, month, lang=active_lang) if apt_id else payload.context
    pdf_bytes = render_custom_html_pdf(payload.template_body, ctx)
    return Response(content=pdf_bytes, media_type="application/pdf")


@router.get("/api/pdf/receipt/{apartment_id}")
def pdf_receipt(
    apartment_id: int,
    request: Request,
    year: int = Query(default=None),
    month: int = Query(default=None),
    lang: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    today = date.today()
    y, m = year or today.year, month or today.month
    active_lang = lang or request.cookies.get("koinohrista_lang", "el")
    ctx = _build_document_context(db, apartment_id, y, m, lang=active_lang)
    tpl = _template("receipt", active_lang, db)
    body = tpl.template_body if (tpl and "<html" in (tpl.template_body or "").lower()) else DEFAULT_RECEIPT_HTML
    return Response(content=render_custom_html_pdf(body, ctx), media_type="application/pdf")


@router.get("/api/pdf/notice/{apartment_id}")
def pdf_notice(
    apartment_id: int,
    request: Request,
    year: int = Query(default=None),
    month: int = Query(default=None),
    lang: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    today = date.today()
    y, m = year or today.year, month or today.month
    active_lang = lang or request.cookies.get("koinohrista_lang", "el")
    ctx = _build_document_context(db, apartment_id, y, m, lang=active_lang)
    tpl = _template("notice", active_lang, db)
    body = tpl.template_body if (tpl and "<html" in (tpl.template_body or "").lower()) else DEFAULT_NOTICE_HTML
    return Response(content=render_custom_html_pdf(body, ctx), media_type="application/pdf")


@router.get("/api/pdf/utilities-table")
def pdf_utilities_table(
    building_id: int | None = Query(default=None),
    year: int | None = Query(default=None),
    month: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    if year is None or month is None:
        today = date.today()
        year = today.year
        month = today.month
    if building_id is None:
        building = db.query(Building).order_by(Building.id).first()
        if building is None:
            _not_found("Building not found")
        building_id = building.id
    monthly = calculate_monthly_utilities(db, building_id, year, month)
    monthly["currency_symbol"] = get_system_currency(db)["symbol"]
    pdf_bytes = generate_utilities_table_pdf(monthly)
    return Response(content=pdf_bytes, media_type="application/pdf")


class DoorbellPrintItem(BaseModel):
    label_text: str
    font_family: str = "DejaVu Sans"
    font_pt: float = 9.0
    font_bold: bool = False


class DoorbellPrintRequest(BaseModel):
    width_mm: float = 58.0
    height_mm: float = 22.0
    items: list[DoorbellPrintItem]


@router.post("/api/pdf/doorbells")
def pdf_doorbells(payload: DoorbellPrintRequest):
    pdf_bytes = generate_doorbells_pdf(
        items=[item.model_dump() for item in payload.items],
        width_mm=payload.width_mm,
        height_mm=payload.height_mm,
    )
    return Response(content=pdf_bytes, media_type="application/pdf")


def _salutation_acc(name: str, gender: str | None, lang: str, p_txt: dict[str, Any]) -> str:
    clean = (name or "").strip()
    if gender == "κυρία":
        prefix = p_txt.get("salutation_female", "την κυρία")
        return f"{prefix} {clean}".strip()
    if gender == "κύριος":
        prefix = p_txt.get("salutation_male", "τον κύριο")
        if lang == "el":
            parts = clean.split()
            if parts and parts[0].endswith("ς"):
                parts[0] = parts[0][:-1]
            if len(parts) > 1 and parts[1].endswith("ς"):
                parts[1] = parts[1][:-1]
            clean = " ".join(parts)
        return f"{prefix} {clean}".strip()
    return clean


def _signature_img_tag() -> str:
    if not SIGNATURE_PATH.exists():
        return ""
    b64 = base64.b64encode(SIGNATURE_PATH.read_bytes()).decode("ascii")
    return f'<img class="sig-img" src="data:image/png;base64,{b64}" alt="Signature">'


def _fmt_gr_num(val: Decimal | float | int | None, decimals: int = 2) -> str:
    if val is None:
        return "—"
    d = Decimal(str(val)).quantize(Decimal("1." + "0" * decimals))
    sign = "-" if d < 0 else ""
    whole, frac = f"{abs(d):.{decimals}f}".split(".")
    whole_sep = ""
    for i, ch in enumerate(reversed(whole)):
        if i and i % 3 == 0:
            whole_sep = "." + whole_sep
        whole_sep = ch + whole_sep
    return f"{sign}{whole_sep},{frac}"


def _build_shared_supplies_html(
    db: Session, apartment_id: int, target_year: int, target_month: int, p_txt: dict[str, Any], sym: str
) -> str:
    shared_blocks_html: list[str] = []
    apt_supplies = (
        db.query(SharedSupply)
        .join(SharedSupplyApartment, SharedSupplyApartment.shared_supply_id == SharedSupply.id)
        .filter(SharedSupplyApartment.apartment_id == apartment_id)
        .all()
    )
    lbl_apt = escape(p_txt.get("ss_apt", "Διαμέρισμα"))
    lbl_prev = escape(p_txt.get("ss_prev_read", "Προηγούμενη Ένδειξη"))
    lbl_curr = escape(p_txt.get("ss_curr_read", "Τρέχουσα Ένδειξη"))
    lbl_cons = escape(p_txt.get("ss_cons", "Κατανάλωση"))
    lbl_pct = escape(p_txt.get("ss_pct", "Ποσοστό"))
    lbl_amt = escape(p_txt.get("amount_col", "Ποσό"))
    lbl_tot = escape(p_txt.get("ss_total", "Σύνολο"))
    lbl_pay = escape(p_txt.get("ss_pay_date", "Πληρωμή:"))

    for sup in apt_supplies:
        bills_sup = db.query(SharedSupplyBill).filter(SharedSupplyBill.shared_supply_id == sup.id).order_by(SharedSupplyBill.bill_date.asc(), SharedSupplyBill.id.asc()).all()
        apt_names = {m.apartment_id: (m.apartment.name if m.apartment else str(m.apartment_id)) for m in sup.members}
        unit = (sup.meter_type.unit_name if sup.meter_type else "") or ""
        uses_r = bool(sup.meter_type.uses_readings) if sup.meter_type else True
        s_type = (sup.supply_type.name if sup.supply_type else "").strip()
        sup_name = (sup.name or "").strip()
        full_title = sup_name if (not s_type or sup_name.lower().startswith(s_type.lower())) else f"{s_type} — {sup_name}"

        for b, d in zip(bills_sup, calculate_shared_supply_distribution(sup, bills_sup)):
            if (b.bill_date.year, b.bill_date.month) != (target_year, target_month) or b.amount <= Decimal("0.00"):
                continue
            my_item = next((x for x in d["breakdown"] if x["apartment_id"] == apartment_id), None)
            if not my_item or my_item["amount"] <= Decimal("0.00"):
                continue

            thead = (
                f'<thead><tr class="ss-sub-head"><th style="text-align:left;">{lbl_apt}</th><th class="num">{lbl_prev}</th><th class="num">{lbl_curr}</th><th class="num">{lbl_cons}</th><th class="num">{lbl_pct}</th><th class="num">{lbl_amt}</th></tr></thead>'
                if uses_r
                else f'<thead><tr class="ss-sub-head"><th style="text-align:left;">{lbl_apt}</th><th class="num">{lbl_pct}</th><th class="num">{lbl_amt}</th></tr></thead>'
            )
            sub_rows: list[str] = []
            unit_lbl = f" {escape(unit)}" if unit else ""
            for x in d["breakdown"]:
                aid = x["apartment_id"]
                tr_cls = ' class="ss-me"' if aid == apartment_id else ""
                apt_lbl = escape(apt_names.get(aid, ""))
                curr_v, cons_v = Decimal(str(x["meter_reading"])), Decimal(str(x["consumption"]))
                prev_v = max(Decimal("0.00"), curr_v - cons_v)
                pct_v, amt_v = Decimal(str(x["percentage"])), Decimal(str(x["amount"]))
                if uses_r:
                    sub_rows.append(f'<tr{tr_cls}><td>{apt_lbl}</td><td class="num">{_fmt_gr_num(prev_v)}</td><td class="num">{_fmt_gr_num(curr_v)}</td><td class="num">{_fmt_gr_num(cons_v)}{unit_lbl}</td><td class="num">{_fmt_gr_num(pct_v)}%</td><td class="num">{format_money(amt_v, sym)}</td></tr>')
                else:
                    sub_rows.append(f'<tr{tr_cls}><td>{apt_lbl}</td><td class="num">{_fmt_gr_num(pct_v)}%</td><td class="num">{format_money(amt_v, sym)}</td></tr>')

            paid_part = f" • {lbl_pay} {format_date(b.payment_date)}" if getattr(b, "payment_date", None) else ""
            header_html = f'<div class="ss-block"><div class="ss-title">{escape(full_title)} <span class="ss-meta">({escape(b.bill_type)} {format_date(b.bill_date)}{paid_part} • {lbl_tot}: {format_money(b.amount, sym)})</span></div>'
            shared_blocks_html.append(f'{header_html}<table class="ss-tbl">{thead}<tbody>{"".join(sub_rows)}</tbody></table></div>')

    return "".join(shared_blocks_html)


def _build_document_context(db: Session, apartment_id: int, year: int, month: int, lang: str = "el") -> dict[str, Any]:
    apt = db.get(Apartment, apartment_id)
    if not apt:
        _not_found("Apartment not found")
    bld = apt.building

    loc = load_locale(lang)
    p_txt = loc.get("pdf") or {}
    curr = get_system_currency(db)
    sym, c_code = curr["symbol"], curr["code"]
    currency_word_plural = ((loc.get("currencies") or {}).get(c_code) or {}).get("plural") or sym
    months_gen = p_txt.get("months_gen") or [""] * 13
    months_acc = p_txt.get("months_acc") or [""] * 13

    _, _, lease = get_active_lease(db, apartment_id, year, month)
    tenant_name = lease.tenant_name if lease else (apt.owner_name or "")
    salutation = _salutation_acc(tenant_name, lease.salutation_gender if lease else None, lang, p_txt)

    all_pays = db.query(TenantPayment).filter(TenantPayment.apartment_id == apartment_id, TenantPayment.billing_year == year, TenantPayment.billing_month == month).order_by(TenantPayment.id.asc()).all()
    pay = all_pays[-1] if all_pays else None
    rec = db.query(Receipt).filter(Receipt.apartment_id == apartment_id, Receipt.billing_year == year, Receipt.billing_month == month).order_by(Receipt.id.desc()).first()
    notice_ref_code = f"KOIN-B{bld.id}-A{apt.id}-{year % 100:02d}{month:02d}"
    if rec:
        db.execute(
            text("UPDATE receipts SET notice_reference_code = :code WHERE id = :rid AND (notice_reference_code IS NULL OR notice_reference_code = '')"),
            {"code": notice_ref_code, "rid": rec.id},
        )
        db.commit()

    rent_ref_code = ""
    if lease:
        rent_ref_code = db.execute(text("SELECT rent_reference_code FROM leases WHERE id = :lid"), {"lid": lease.id}).scalar() or ""
        if not rent_ref_code:
            rent_ref_code = f"RENT-B{bld.id}-A{apt.id}-{100 + lease.id}"
            db.execute(text("UPDATE leases SET rent_reference_code = :code WHERE id = :lid"), {"code": rent_ref_code, "lid": lease.id})
            db.commit()

    monthly_rent = Decimal(str(lease.monthly_rent)) if lease else Decimal("0.00")
    rent_paid = Decimal(str(pay.rent_amount_paid)) if pay else monthly_rent
    issue_dt = (rec.issue_date if rec else None) or (pay.rent_payment_date if pay else None) or (pay.utilities_payment_date if pay else None) or date(year, month, 1)

    prev_rent_paid = sum((Decimal(str(p.rent_amount_paid)) for p in all_pays[:-1]), Decimal("0.00")) if len(all_pays) > 1 else Decimal("0.00")
    rent_balance = max(Decimal("0.00"), monthly_rent - prev_rent_paid - rent_paid)

    if prev_rent_paid <= Decimal("0.005"):
        purpose = p_txt.get("purpose_full", "για εξόφληση ενοικίου") if rent_balance <= Decimal("0.005") else p_txt.get("purpose_first", "ως 1η δόση έναντι ενοικίου")
    else:
        purpose = p_txt.get("purpose_final", "για τελική εξόφληση υπόλοιπου ενοικίου") if rent_balance <= Decimal("0.005") else p_txt.get("purpose_extra", "ως επιπλέον δόση έναντι ενοικίου")

    rent_prev_line = f'<div class="rent-line"><span>{escape(p_txt.get("rent_prev_label", "(-) Προηγούμενες Πληρωμές:"))}</span><span>{format_money(prev_rent_paid, sym)}</span></div>' if prev_rent_paid > Decimal("0.005") else ""
    rent_current_label = p_txt.get("rent_curr_partial", "(-) Τρέχουσα Πληρωμή:") if rent_balance > Decimal("0.005") else p_txt.get("rent_curr_full", "Πληρωμή:")
    rent_balance_line = f'<div class="rent-line"><span>{escape(p_txt.get("rent_bal_label", "(=) Υπόλοιπο Ενοικίου:"))}</span><span>{format_money(rent_balance, sym)}</span></div>' if rent_balance > Decimal("0.005") else ""

    prev_m = 12 if month == 1 else month - 1
    if getattr(apt, "rent_period_type", "calendar_month") == "mid_month":
        rent_period_text = p_txt.get("period_mid_fmt", "το διάστημα 15 {prev_m} - 15 {curr_m} {year}").format(prev_m=months_gen[prev_m], curr_m=months_gen[month], year=year)
    else:
        rent_period_text = p_txt.get("period_cal_fmt", "τον μήνα {curr_m} {year}").format(curr_m=months_acc[month], year=year)

    clean_amt = f"{int(rent_paid)}" if rent_paid == int(rent_paid) else f"{rent_paid:.2f}".replace(".", ",")
    includes_utils = bool(apt.includes_utilities and bld.includes_utilities)

    ctx: dict[str, Any] = {
        "currency_symbol": sym, "currency_name": currency_word_plural, "owner_name": apt.owner_name or "",
        "salutation_accusative": salutation, "issue_date": format_date(issue_dt), "monthly_rent": format_money(monthly_rent, sym),
        "rent_paid_amount": format_money(rent_paid, sym), "rent_paid_amount_clean": clean_amt,
        "rent_paid_amount_words": amount_in_words(rent_paid, lang, c_code, loc), "rent_payment_purpose": purpose,
        "rent_prev_line": rent_prev_line, "rent_current_label": rent_current_label, "rent_balance_line": rent_balance_line,
        "apartment_name": apt.name, "building_name": bld.name, "building_city": bld.city or "Αθήνα",
        "rent_period_text": rent_period_text, "signature_html": _signature_img_tag(),
        "utilities_summary": "", "utilities_payment_status": "", "utilities_next_balance_line": "",
        "utilities_bills_table": "", "oil_payments_table": "", "oil_settlement_table": "", "oil_notice_block": "", "utilities_section": "",
        "notice_reference_code": notice_ref_code,
        "rent_reference_code": rent_ref_code,
        "notice_ref_block": "",
    }
    prev_y = year - 1 if month == 1 else year
    ctx["shared_supplies_section"] = _build_shared_supplies_html(db, apartment_id, prev_y, prev_m, p_txt, sym)
    if not includes_utils:
        return ctx

    monthly = calculate_monthly_utilities(db, bld.id, year, month)
    row = next((r for r in monthly["apartments"] if r["apartment_id"] == apartment_id), {})
    prev_bal = Decimal(str(row.get("previous_balance", 0)))
    curr_util = Decimal(str(row.get("general_tenant_charge", 0))) + Decimal(str(row.get("heating_tenant_charge", 0)))
    tot_util = curr_util + prev_bal

    if abs(prev_bal) > Decimal("0.005"):
        sign_p = "+ " if prev_bal > 0 else ""
        ctx["utilities_summary"] = p_txt.get("util_sum_prev_fmt", "Κοινόχρηστα {month}: {curr} {sign}{prev} από προηγούμενο μήνα = {tot}").format(
            month=months_gen[prev_m], curr=format_money(curr_util, sym), sign=sign_p, prev=format_money(prev_bal, sym), tot=format_money(tot_util, sym)
        )
    else:
        ctx["utilities_summary"] = p_txt.get("util_sum_fmt", "Κοινόχρηστα {month}: {curr}").format(month=months_gen[prev_m], curr=format_money(curr_util, sym))

    util_paid = Decimal(str(row.get("paid_amount", 0)))
    later_dt = row.get("find_later_utilities_payment_date")
    if util_paid <= Decimal("0.005") and later_dt:
        ctx["utilities_payment_status"] = p_txt.get("util_paid_later_fmt", "Τα κοινόχρηστα του μήνα εξοφλήθηκαν μεταγενέστερα στις {date}.").format(date=format_date(later_dt))
    else:
        oil_month_pays = db.query(OilPayment).filter(OilPayment.apartment_id == apartment_id).all()
        oil_paid_m = sum((Decimal(str(p.amount)) for p in oil_month_pays if p.payment_date.year == year and p.payment_date.month == month), Decimal("0.00"))
        oil_part = p_txt.get("util_paid_oil_fmt", " και {oil} πετρέλαιο").format(oil=format_money(oil_paid_m, sym)) if oil_paid_m > 0 else ""
        ctx["utilities_payment_status"] = p_txt.get("util_paid_fmt", "Πλήρωσε: {util} κοινόχρηστα").format(util=format_money(util_paid, sym)) + oil_part
        next_b = Decimal(str(row.get("next_month_balance", 0)))
        if abs(next_b) > Decimal("0.005"):
            next_line_txt = p_txt.get("util_next_bal_fmt", "Υπόλοιπο για επόμενο μήνα: {bal}").format(bal=format_money(next_b, sym))
            ctx["utilities_next_balance_line"] = f'<div class="util-line">{escape(next_line_txt)}</div>'

    bills = db.query(UtilityBill).filter(UtilityBill.building_id == bld.id, UtilityBill.billing_year == year, UtilityBill.billing_month == month).order_by(UtilityBill.sort_order, UtilityBill.id).all()
    if bills:
        b_rows = "".join(f'<tr><td class="desc-col">{escape(b.description)}</td><td class="date-col">{format_date(b.bill_date)}</td><td class="amt-col">{format_money(b.amount, sym)}</td></tr>' for b in bills)
        ctx["utilities_bills_table"] = f'<table class="bills-tbl"><colgroup><col style="width:64%"><col style="width:18%"><col style="width:18%"></colgroup><thead><tr><th>{escape(p_txt.get("bills_col", "Λογαριασμοί"))}</th><th colspan="2">{escape(p_txt.get("payments_col", "Πληρωμές"))}</th></tr></thead><tbody>{b_rows}</tbody></table>'

    inc_pur = monthly.get("included_oil_purchase")
    if inc_pur:
        all_apt_oil_pays = db.query(OilPayment).filter(OilPayment.apartment_id == apartment_id).order_by(OilPayment.payment_date.asc(), OilPayment.id.asc()).all()
        curr_oil_pays = [p for p in all_apt_oil_pays if p.oil_purchase_id == inc_pur.id or p.oil_purchase_id is None]
        if curr_oil_pays:
            op_rows = "".join(f'<tr><td style="text-align:center">{format_date(p.payment_date)}</td><td class="num">{format_money(p.amount, sym)}</td></tr>' for p in curr_oil_pays)
            ctx["oil_payments_table"] = f'<table class="oil-pay-tbl"><thead><tr><th colspan="2">{escape(p_txt.get("oil_pay_title", "Πληρωμές πετρελαίου"))}</th></tr></thead><tbody>{op_rows}</tbody></table>'

        o_charge = Decimal(str(row.get("oil_purchase_charge", 0)))
        if o_charge > Decimal("0.005"):
            prev_allocs = db.query(OilPurchaseAllocation).join(OilPurchase, OilPurchase.id == OilPurchaseAllocation.oil_purchase_id).filter(OilPurchaseAllocation.apartment_id == apartment_id, OilPurchase.building_id == bld.id, OilPurchase.purchase_date < inc_pur.purchase_date).all()
            prev_pur_ids = {a.oil_purchase_id for a in prev_allocs}
            prev_charges = sum((Decimal(str(a.amount)) for a in prev_allocs), Decimal("0.00"))
            prev_payments = sum((Decimal(str(p.amount)) for p in all_apt_oil_pays if p.oil_purchase_id in prev_pur_ids), Decimal("0.00"))
            carryover_oil = prev_charges - prev_payments
            total_oil_debt = o_charge + carryover_oil
            settled_oil_paid = sum((Decimal(str(p.amount)) for p in curr_oil_pays if p.payment_type == "Προκαταβολή" or p.payment_date < issue_dt), Decimal("0.00"))
            final_oil_bal = total_oil_debt - settled_oil_paid

            ctx["oil_settlement_table"] = f"""<table class="oil-settle-tbl">
              <thead><tr><th style="text-align:left">{escape(p_txt.get("oil_settle_title", "Στοιχεία Εκκαθάρισης Πετρελαίου"))}</th><th class="num">{escape(p_txt.get("amount_col", "Ποσό"))}</th></tr></thead>
              <tbody>
                <tr><td>{escape(p_txt.get("oil_new_val", "Αξία Νέου Πετρελαίου"))}<br><small>{escape(p_txt.get("oil_new_sub", "(Τρέχουσα χρέωση ενοίκου)"))}</small></td><td class="num">{format_money(o_charge, sym)}</td></tr>
                <tr><td>{escape(p_txt.get("oil_carry", "(+) Μεταφορά Υπολοίπου"))}<br><small>{escape(p_txt.get("oil_carry_sub", "(Παλιά χρέη προηγούμενων αγορών)"))}</small></td><td class="num">{format_money(carryover_oil, sym)}</td></tr>
                <tr><td><strong>{escape(p_txt.get("oil_total_due", "(=) Συνολική Οφειλή Πετρελαίου"))}</strong></td><td class="num"><strong>{format_money(total_oil_debt, sym)}</strong></td></tr>
                <tr><td>{escape(p_txt.get("oil_total_paid", "(-) Σύνολο πληρωμών"))}<br><small>{escape(p_txt.get("oil_total_paid_sub", "(προκαταβολές & δόσεις)"))}</small></td><td class="num">{format_money(settled_oil_paid, sym)}</td></tr>
                <tr><td><strong>{escape(p_txt.get("oil_final_bal", "(=) Τελικό Υπόλοιπο για επόμενο μήνα"))}</strong></td><td class="num"><strong>{format_money(final_oil_bal, sym)}</strong></td></tr>
              </tbody>
            </table>"""

    bottom_html = f'<div class="bottom-flex">{ctx["oil_payments_table"]}{ctx["oil_settlement_table"]}</div>' if (ctx["oil_payments_table"] or ctx["oil_settlement_table"]) else ""
    if notice_ref_code:
        koin_lbl = escape(p_txt.get("payment_ref_label", "Κωδικός Αιτιολογίας Κοινοχρήστων:"))
        rent_lbl = escape(p_txt.get("rent_ref_label", "Κωδικός Αιτιολογίας Ενοικίου:"))
        ref_hint = escape(p_txt.get("payment_ref_hint", "(Αναγράψτε τον αντίστοιχο κωδικό στην αιτιολογία κατάθεσης για αυτόματη εξόφληση)"))
        rent_line = (
            f'<div style="margin-top:3px;"><strong>{rent_lbl}</strong> '
            f'<span style="font-family:monospace;font-size:10.5pt;font-weight:700;">{escape(rent_ref_code)}</span></div>'
            if rent_ref_code else ""
        )
        ref_banner = (
            f'<div class="payment-ref-note">'
            f'<div><strong>{koin_lbl}</strong> <span style="font-family:monospace;font-size:10.5pt;font-weight:700;">{escape(notice_ref_code)}</span></div>'
            f'{rent_line}'
            f'<div style="color:#475569;font-size:8.6pt;margin-top:3px;">{ref_hint}</div></div>'
        )
    else:
        ref_banner = ""

    ctx["notice_ref_block"] = ref_banner
    ctx["utilities_section"] = (
        f'<div class="util-box"><div class="util-summary">{ctx["utilities_summary"]}</div>'
        f'<div class="util-status">{ctx["utilities_payment_status"]}</div>'
        f'{ctx["utilities_next_balance_line"]}{ctx["utilities_bills_table"]}'
        f'{ctx["shared_supplies_section"]}{bottom_html}{ref_banner}</div>'
    )

    return ctx


@router.get("/api/templates/signature/status")
def get_signature_status():
    return {"exists": SIGNATURE_PATH.exists()}


@router.post("/api/templates/signature")
async def upload_signature(file: UploadFile = File(...)):
    SIGNATURE_PATH.parent.mkdir(parents=True, exist_ok=True)
    data = await file.read()
    if len(data) > 2 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Το αρχείο εικόνας πρέπει να είναι έως 2MB.")
    SIGNATURE_PATH.write_bytes(data)
    return {"ok": True}


@router.delete("/api/templates/signature", status_code=204)
def delete_signature():
    if SIGNATURE_PATH.exists():
        SIGNATURE_PATH.unlink()
