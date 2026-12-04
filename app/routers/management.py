from datetime import date
from decimal import Decimal
from typing import Any
import inspect
import base64
from pathlib import Path
from fastapi import File, UploadFile
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session
from html import escape

from app.models.models import MonthlySetting, OilPayment, OilPurchase, OilPurchaseAllocation, OilTankBalance, Receipt, TenantPayment, UtilityBill
from app.pdf_generator import DEFAULT_NOTICE_HTML, DEFAULT_RECEIPT_HTML, format_date, format_money, greek_euros_words, render_custom_html_pdf
from app.database import get_db
from app.models.models import (
    Apartment,
    Building,
    DocumentTemplate,
    Lease,
    NaturalGasBill,
    OilPurchase,
    OilPurchaseAllocation,
    SharedSupply, 
    SharedSupplyApartment, 
    SharedSupplyBill,
)
from app.schemas import (
    ApartmentResponse,
    LeaseCreate,
    LeaseResponse,
    LeaseUpdate,
    NaturalGasBillCreate,
    NaturalGasBillResponse,
    NaturalGasBillUpdate,
)
from app.calculator import (
    calculate_gas_distribution, 
    calculate_monthly_utilities, 
    get_active_lease,
    calculate_shared_supply_distribution,
)
from app.pdf_generator import (
    DEFAULT_NOTICE_HTML,
    DEFAULT_RECEIPT_HTML,
    format_date,
    format_money,
    greek_euros_words,
    render_custom_html_pdf,
    replace_custom_placeholders,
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
    return query.order_by(Lease.apartment_id, Lease.start_date.desc()).all()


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
    lease = Lease(**payload.model_dump())
    db.add(lease)
    db.commit()
    db.refresh(lease)
    return lease


@router.put("/api/leases/{lease_id}", response_model=LeaseResponse)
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
    return lease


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


def _template(doc_type: str, db: Session) -> DocumentTemplate:
    if doc_type not in ("receipt", "notice"):
        raise HTTPException(status_code=400, detail="doc_type must be receipt or notice")
    template = db.query(DocumentTemplate).filter(DocumentTemplate.doc_type == doc_type).first()
    if template is None:
        _not_found("Document template not found")
    return template


@router.get("/api/templates/{doc_type}")
def get_template(doc_type: str, db: Session = Depends(get_db)):
    return _template(doc_type, db)


@router.put("/api/templates/{doc_type}")
def update_template(doc_type: str, payload: TemplateUpdate, db: Session = Depends(get_db)):
    template = _template(doc_type, db)
    if payload.title is not None:
        template.title = payload.title
    template.template_body = payload.template_body
    db.commit()
    db.refresh(template)
    return template


@router.post("/api/templates/{doc_type}/reset")
def reset_template(doc_type: str, db: Session = Depends(get_db)):
    template = _template(doc_type, db)
    default_html = DEFAULT_RECEIPT_HTML if doc_type == "receipt" else DEFAULT_NOTICE_HTML
    template.default_body = default_html
    template.template_body = default_html
    db.commit()
    db.refresh(template)
    return template


@router.post("/api/templates/{doc_type}/preview-html")
def preview_template_html(doc_type: str, payload: TemplatePreview, db: Session = Depends(get_db)):
    if doc_type not in ("receipt", "notice"):
        raise HTTPException(status_code=400, detail="doc_type must be receipt or notice")
    apt_id = payload.context.get("apartment_id")
    year = int(payload.context.get("year") or date.today().year)
    month = int(payload.context.get("month") or date.today().month)
    ctx = _build_document_context(db, int(apt_id), year, month) if apt_id else payload.context
    html = replace_custom_placeholders(payload.template_body, ctx)
    return Response(content=html, media_type="text/html; charset=utf-8")


@router.post("/api/templates/{doc_type}/preview")
def preview_template(doc_type: str, payload: TemplatePreview, db: Session = Depends(get_db)):
    if doc_type not in ("receipt", "notice"):
        raise HTTPException(status_code=400, detail="doc_type must be receipt or notice")
    apt_id = payload.context.get("apartment_id")
    year = int(payload.context.get("year") or date.today().year)
    month = int(payload.context.get("month") or date.today().month)
    ctx = _build_document_context(db, int(apt_id), year, month) if apt_id else payload.context
    pdf_bytes = render_custom_html_pdf(payload.template_body, ctx)
    return Response(content=pdf_bytes, media_type="application/pdf")


@router.get("/api/pdf/receipt/{apartment_id}")
def pdf_receipt(apartment_id: int, year: int = Query(default=None), month: int = Query(default=None), db: Session = Depends(get_db)):
    today = date.today()
    y, m = year or today.year, month or today.month
    ctx = _build_document_context(db, apartment_id, y, m)
    tpl = db.query(DocumentTemplate).filter(DocumentTemplate.doc_type == "receipt").first()
    body = tpl.template_body if (tpl and "<html" in (tpl.template_body or "").lower()) else DEFAULT_RECEIPT_HTML
    return Response(content=render_custom_html_pdf(body, ctx), media_type="application/pdf")


@router.get("/api/pdf/notice/{apartment_id}")
def pdf_notice(apartment_id: int, year: int = Query(default=None), month: int = Query(default=None), db: Session = Depends(get_db)):
    today = date.today()
    y, m = year or today.year, month or today.month
    ctx = _build_document_context(db, apartment_id, y, m)
    tpl = db.query(DocumentTemplate).filter(DocumentTemplate.doc_type == "notice").first()
    body = tpl.template_body if (tpl and "<html" in (tpl.template_body or "").lower()) else DEFAULT_NOTICE_HTML
    return Response(content=render_custom_html_pdf(body, ctx), media_type="application/pdf")


@router.get("/api/pdf/utilities-table")
def pdf_utilities_table(building_id: int | None = Query(default=None), year: int | None = Query(default=None), month: int | None = Query(default=None), db: Session = Depends(get_db)):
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


GREEK_MONTHS_NOM = ["", "Ιανουάριος", "Φεβρουάριος", "Μάρτιος", "Απρίλιος", "Μάιος", "Ιούνιος", "Ιούλιος", "Αύγουστος", "Σεπτέμβριος", "Οκτώβριος", "Νοέμβριος", "Δεκέμβριος"]
GREEK_MONTHS_ACC = ["", "Ιανουάριο", "Φεβρουάριο", "Μάρτιο", "Απρίλιο", "Μάιο", "Ιούνιο", "Ιούλιο", "Αύγουστο", "Σεπτέμβριο", "Οκτώβριο", "Νοέμβριο", "Δεκέμβριο"]
GREEK_MONTHS_GEN = ["", "Ιανουαρίου", "Φεβρουαρίου", "Μαρτίου", "Απριλίου", "Μαΐου", "Ιουνίου", "Ιουλίου", "Αυγούστου", "Σεπτεμβρίου", "Οκτωβρίου", "Νοεμβρίου", "Δεκεμβρίου"]


def _salutation_acc(name: str, gender: str | None) -> str:
    clean = (name or "").strip()
    if gender == "κυρία":
        return f"την κυρία {clean}"
    if gender == "κύριος":
        parts = clean.split()
        if parts and parts[0].endswith("ς"):
            parts[0] = parts[0][:-1]
        if len(parts) > 1 and parts[1].endswith("ς"):
            parts[1] = parts[1][:-1]
        return f"τον κύριο {' '.join(parts)}"
    return clean


def _signature_img_tag() -> str:
    if not SIGNATURE_PATH.exists():
        return ""
    b64 = base64.b64encode(SIGNATURE_PATH.read_bytes()).decode("ascii")
    return f'<img class="sig-img" src="data:image/png;base64,{b64}" alt="Υπογραφή">'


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


def _build_shared_supplies_html(db: Session, apartment_id: int, target_year: int, target_month: int) -> str:
    shared_blocks_html: list[str] = []
    apt_supplies = (
        db.query(SharedSupply)
        .join(SharedSupplyApartment, SharedSupplyApartment.shared_supply_id == SharedSupply.id)
        .filter(SharedSupplyApartment.apartment_id == apartment_id)
        .all()
    )

    for sup in apt_supplies:
        bills_sup = (
            db.query(SharedSupplyBill)
            .filter(SharedSupplyBill.shared_supply_id == sup.id)
            .order_by(SharedSupplyBill.bill_date.asc(), SharedSupplyBill.id.asc())
            .all()
        )
        apt_names = {m.apartment_id: (m.apartment.name if m.apartment else str(m.apartment_id)) for m in sup.members}
        unit = (sup.meter_type.unit_name if sup.meter_type else "") or ""
        uses_r = bool(sup.meter_type.uses_readings) if sup.meter_type else True
        s_type = (sup.supply_type.name if sup.supply_type else "").strip()
        sup_name = (sup.name or "").strip()
        full_title = sup_name if (not s_type or sup_name.lower().startswith(s_type.lower())) else f"{s_type} — {sup_name}"

        dist_list = calculate_shared_supply_distribution(sup, bills_sup)

        for idx, (b, d) in enumerate(zip(bills_sup, dist_list)):
            if (b.bill_date.year, b.bill_date.month) != (target_year, target_month) or b.amount <= Decimal("0.00"):
                continue
            my_item = next((x for x in d["breakdown"] if x["apartment_id"] == apartment_id), None)
            if not my_item or my_item["amount"] <= Decimal("0.00"):
                continue

            prev_breakdown_map = {}
            if idx > 0:
                prev_d = dist_list[idx - 1]
                prev_breakdown_map = {px["apartment_id"]: px for px in prev_d["breakdown"]}

            if uses_r:
                thead = (
                    "<thead>"
                    '<tr class="ss-group-head">'
                    "<th></th>"
                    '<th colspan="3" style="text-align:left;">Προηγούμενη Περίοδος</th>'
                    '<th colspan="4" style="text-align:left;">Τρέχουσα Περίοδος</th>'
                    "</tr>"
                    '<tr class="ss-sub-head">'
                    '<th style="text-align:left;">Διαμέρισμα</th>'
                    '<th style="text-align:left;">Ένδειξη</th>'
                    '<th style="text-align:left;">Κατανάλωση</th>'
                    '<th style="text-align:left;">Ποσοστό</th>'
                    '<th style="text-align:left;">Ένδειξη</th>'
                    '<th style="text-align:left;">Κατανάλωση</th>'
                    '<th style="text-align:left;">Ποσοστό</th>'
                    '<th class="num">Ποσό</th>'
                    "</tr>"
                    "</thead>"
                )
            else:
                thead = (
                    "<thead>"
                    '<tr class="ss-sub-head">'
                    '<th style="text-align:left;">Διαμέρισμα</th>'
                    '<th class="num">Ποσοστό</th>'
                    '<th class="num">Ποσό</th>'
                    "</tr>"
                    "</thead>"
                )

            sub_rows: list[str] = []
            unit_lbl = f" {escape(unit)}" if unit else ""

            for x in d["breakdown"]:
                aid = x["apartment_id"]
                is_me = aid == apartment_id
                tr_cls = ' class="ss-me"' if is_me else ""
                apt_lbl = escape(apt_names.get(aid, ""))

                curr_v = Decimal(str(x["meter_reading"]))
                cons_v = Decimal(str(x["consumption"]))
                pct_v = Decimal(str(x["percentage"]))
                amt_v = Decimal(str(x["amount"]))

                if uses_r:
                    px = prev_breakdown_map.get(aid)
                    if px is not None:
                        prev_reading_str = _fmt_gr_num(Decimal(str(px["meter_reading"])))
                        prev_cons_str = f"{_fmt_gr_num(Decimal(str(px['consumption'])))}{unit_lbl}"
                        prev_pct_str = f"{_fmt_gr_num(Decimal(str(px['percentage'])))}%"
                    else:
                        init_v = max(Decimal("0.00"), curr_v - cons_v)
                        prev_reading_str = _fmt_gr_num(init_v)
                        prev_cons_str = "—"
                        prev_pct_str = "—"

                    sub_rows.append(
                        f"<tr{tr_cls}>"
                        f"<td>{apt_lbl}</td>"
                        f"<td>{prev_reading_str}</td>"
                        f"<td>{prev_cons_str}</td>"
                        f"<td>{prev_pct_str}</td>"
                        f"<td>{_fmt_gr_num(curr_v)}</td>"
                        f"<td>{_fmt_gr_num(cons_v)}{unit_lbl}</td>"
                        f"<td>{_fmt_gr_num(pct_v)}%</td>"
                        f'<td class="num">{format_money(amt_v)}</td>'
                        f"</tr>"
                    )
                else:
                    sub_rows.append(
                        f"<tr{tr_cls}>"
                        f"<td>{apt_lbl}</td>"
                        f'<td class="num">{_fmt_gr_num(pct_v)}%</td>'
                        f'<td class="num">{format_money(amt_v)}</td>'
                        f"</tr>"
                    )

            paid_part = f" • Πληρωμή: {format_date(b.payment_date)}" if getattr(b, "payment_date", None) else ""
            header_html = (
                f'<div class="ss-block">'
                f'<div class="ss-title">{escape(full_title)} '
                f'<span class="ss-meta">({escape(b.bill_type)} {format_date(b.bill_date)}{paid_part} • Σύνολο: {format_money(b.amount)})</span>'
                f"</div>"
            )
            shared_blocks_html.append(
                f'{header_html}<table class="ss-tbl">{thead}<tbody>{"".join(sub_rows)}</tbody></table></div>'
            )

    return "".join(shared_blocks_html)


def _build_document_context(db: Session, apartment_id: int, year: int, month: int) -> dict[str, Any]:
    apt = db.get(Apartment, apartment_id)
    if not apt:
        _not_found("Apartment not found")
    bld = apt.building
    _, _, lease = get_active_lease(db, apartment_id, year, month)
    tenant_name = lease.tenant_name if lease else (apt.owner_name or "")
    salutation = _salutation_acc(tenant_name, lease.salutation_gender if lease else None)

    all_pays = db.query(TenantPayment).filter(TenantPayment.apartment_id == apartment_id, TenantPayment.billing_year == year, TenantPayment.billing_month == month).order_by(TenantPayment.id.asc()).all()
    pay = all_pays[-1] if all_pays else None
    rec = db.query(Receipt).filter(Receipt.apartment_id == apartment_id, Receipt.billing_year == year, Receipt.billing_month == month).order_by(Receipt.id.desc()).first()

    monthly_rent = Decimal(str(lease.monthly_rent)) if lease else Decimal("0.00")
    rent_paid = Decimal(str(pay.rent_amount_paid)) if pay else monthly_rent
    issue_dt = (rec.issue_date if rec else None) or (pay.rent_payment_date if pay else None) or (pay.utilities_payment_date if pay else None) or date(year, month, 1)

    prev_rent_paid = sum((Decimal(str(p.rent_amount_paid)) for p in all_pays[:-1]), Decimal("0.00")) if len(all_pays) > 1 else Decimal("0.00")
    rent_balance = max(Decimal("0.00"), monthly_rent - prev_rent_paid - rent_paid)

    if prev_rent_paid <= Decimal("0.005"):
        purpose = "για εξόφληση ενοικίου" if rent_balance <= Decimal("0.005") else "ως 1η δόση έναντι ενοικίου"
    else:
        purpose = "για τελική εξόφληση υπόλοιπου ενοικίου" if rent_balance <= Decimal("0.005") else "ως επιπλέον δόση έναντι ενοικίου"

    rent_prev_line = f'<div class="rent-line"><span>(-) Προηγούμενες Πληρωμές:</span><span>{format_money(prev_rent_paid)}</span></div>' if prev_rent_paid > Decimal("0.005") else ""
    rent_current_label = "(-) Τρέχουσα Πληρωμή:" if rent_balance > Decimal("0.005") else "Πληρωμή:"
    rent_balance_line = f'<div class="rent-line"><span>(=) Υπόλοιπο Ενοικίου:</span><span>{format_money(rent_balance)}</span></div>' if rent_balance > Decimal("0.005") else ""

    if getattr(apt, "rent_period_type", "calendar_month") == "mid_month":
        prev_m = 12 if month == 1 else month - 1
        rent_period_text = f"το διάστημα 15 {GREEK_MONTHS_GEN[prev_m]} - 15 {GREEK_MONTHS_GEN[month]} {year}"
    else:
        rent_period_text = f"τον μήνα {GREEK_MONTHS_ACC[month]} {year}"

    clean_amt = f"{int(rent_paid)}" if rent_paid == int(rent_paid) else f"{rent_paid:.2f}".replace(".", ",")
    includes_utils = bool(apt.includes_utilities and bld.includes_utilities)

    ctx: dict[str, Any] = {
        "owner_name": apt.owner_name or "",
        "salutation_accusative": salutation,
        "issue_date": format_date(issue_dt),
        "monthly_rent": format_money(monthly_rent),
        "rent_paid_amount": format_money(rent_paid),
        "rent_paid_amount_clean": clean_amt,
        "rent_paid_amount_words": greek_euros_words(rent_paid),
        "rent_payment_purpose": "για εξόφληση ενοικίου" if rent_paid >= monthly_rent else "ως 1η δόση έναντι ενοικίου",
        "rent_prev_line": "",
        "rent_balance_line": f'<div class="rent-line"><span>(=) Υπόλοιπο Ενοικίου:</span><span>{format_money(monthly_rent - rent_paid)}</span></div>' if monthly_rent > rent_paid else "",
        "apartment_name": apt.name,
        "building_name": bld.name,
        "building_city": bld.city or "Αθήνα",
        "rent_period_text": rent_period_text,
        "signature_html": "",
        "utilities_summary": "",
        "utilities_payment_status": "",
        "utilities_next_balance_line": "",
        "utilities_bills_table": "",
        "oil_payments_table": "",
        "oil_settlement_table": "",
        "oil_notice_block": "",
        "utilities_section": "",
        "rent_payment_purpose": purpose,
        "rent_prev_line": rent_prev_line,
        "rent_current_label": rent_current_label,
        "rent_balance_line": rent_balance_line,
        "signature_html": _signature_img_tag(),
    }
    
    prev_y = year - 1 if month == 1 else year
    prev_m = 12 if month == 1 else month - 1
    ctx["shared_supplies_section"] = _build_shared_supplies_html(db, apartment_id, prev_y, prev_m)

    if not includes_utils:
        return ctx

    monthly = calculate_monthly_utilities(db, bld.id, year, month)
    row = next((r for r in monthly["apartments"] if r["apartment_id"] == apartment_id), {})
    prev_m = 12 if month == 1 else month - 1
    prev_bal = Decimal(str(row.get("previous_balance", 0)))
    curr_util = Decimal(str(row.get("general_tenant_charge", 0))) + Decimal(str(row.get("heating_tenant_charge", 0)))
    tot_util = curr_util + prev_bal

    if abs(prev_bal) > Decimal("0.005"):
        sign_p = "+ " if prev_bal > 0 else ""
        ctx["utilities_summary"] = f"Κοινόχρηστα {GREEK_MONTHS_GEN[prev_m]}: {format_money(curr_util)} {sign_p}{format_money(prev_bal)} από προηγούμενο μήνα = {format_money(tot_util)}"
    else:
        ctx["utilities_summary"] = f"Κοινόχρηστα {GREEK_MONTHS_GEN[prev_m]}: {format_money(curr_util)}"

    util_paid = Decimal(str(row.get("paid_amount", 0)))
    later_dt = row.get("find_later_utilities_payment_date")
    if util_paid <= Decimal("0.005") and later_dt:
        ctx["utilities_payment_status"] = f"Τα κοινόχρηστα του μήνα εξοφλήθηκαν μεταγενέστερα στις {format_date(later_dt)}."
    else:
        oil_month_pays = db.query(OilPayment).filter(OilPayment.apartment_id == apartment_id).all()
        oil_paid_m = sum((Decimal(str(p.amount)) for p in oil_month_pays if p.payment_date.year == year and p.payment_date.month == month), Decimal("0.00"))
        oil_part = f" και {int(oil_paid_m) if oil_paid_m == int(oil_paid_m) else format_money(oil_paid_m)} € πετρέλαιο" if oil_paid_m > 0 else ""
        u_clean = f"{int(util_paid)}" if util_paid == int(util_paid) else f"{util_paid:.2f}".replace(".", ",")
        ctx["utilities_payment_status"] = f"Πλήρωσε: {u_clean} € κοινόχρηστα{oil_part}"
        next_b = Decimal(str(row.get("next_month_balance", 0)))
        if abs(next_b) > Decimal("0.005"):
            ctx["utilities_next_balance_line"] = f'<div class="util-line">Υπόλοιπο για επόμενο μήνα: {format_money(next_b)}</div>'


    bills = db.query(UtilityBill).filter(UtilityBill.building_id == bld.id, UtilityBill.billing_year == year, UtilityBill.billing_month == month).order_by(UtilityBill.sort_order, UtilityBill.id).all()
    if bills:
        b_rows = "".join(
            f'<tr><td class="desc-col">{escape(b.description)}</td>'
            f'<td class="date-col">{format_date(b.bill_date)}</td>'
            f'<td class="amt-col">{format_money(b.amount)}</td></tr>'
            for b in bills
        )
        ctx["utilities_bills_table"] = (
            '<table class="bills-tbl">'
            '<colgroup><col style="width:64%"><col style="width:18%"><col style="width:18%"></colgroup>'
            '<thead><tr><th>Λογαριασμοί</th><th colspan="2">Πληρωμές</th></tr></thead>'
            f'<tbody>{b_rows}</tbody></table>'
        )

    inc_pur = monthly.get("included_oil_purchase")
    if inc_pur:
        all_apt_oil_pays = (
            db.query(OilPayment)
            .filter(OilPayment.apartment_id == apartment_id)
            .order_by(OilPayment.payment_date.asc(), OilPayment.id.asc())
            .all()
        )
        # Όλες οι προκαταβολές και πληρωμές που αφορούν την επιλεγμένη αγορά (ή είναι ασύνδετες)
        curr_oil_pays = [
            p for p in all_apt_oil_pays
            if p.oil_purchase_id == inc_pur.id or p.oil_purchase_id is None
        ]
        if curr_oil_pays:
            op_rows = "".join(
                f'<tr><td style="text-align:center">{format_date(p.payment_date)}</td><td class="num">{format_money(p.amount)}</td></tr>'
                for p in curr_oil_pays
            )
            ctx["oil_payments_table"] = (
                '<table class="oil-pay-tbl"><thead><tr><th colspan="2">Πληρωμές πετρελαίου</th></tr></thead>'
                f'<tbody>{op_rows}</tbody></table>'
            )

        o_charge = Decimal(str(row.get("oil_purchase_charge", 0)))
        if o_charge > Decimal("0.005"):
            # (+) Μεταφορά υπολοίπου από προηγούμενες αγορές (E30 του Excel)
            prev_allocs = (
                db.query(OilPurchaseAllocation)
                .join(OilPurchase, OilPurchase.id == OilPurchaseAllocation.oil_purchase_id)
                .filter(
                    OilPurchaseAllocation.apartment_id == apartment_id,
                    OilPurchase.building_id == bld.id,
                    OilPurchase.purchase_date < inc_pur.purchase_date,
                )
                .all()
            )
            prev_pur_ids = {a.oil_purchase_id for a in prev_allocs}
            prev_charges = sum((Decimal(str(a.amount)) for a in prev_allocs), Decimal("0.00"))
            prev_payments = sum(
                (Decimal(str(p.amount)) for p in all_apt_oil_pays if p.oil_purchase_id in prev_pur_ids),
                Decimal("0.00"),
            )
            carryover_oil = prev_charges - prev_payments
            total_oil_debt = o_charge + carryover_oil
            # (-) Σύνολο προηγούμενων πληρωμών/προκαταβολών πριν την τρέχουσα πληρωμή (E32 του Excel)
            settled_oil_paid = sum(
                (
                    Decimal(str(p.amount))
                    for p in curr_oil_pays
                    if p.payment_type == "Προκαταβολή" or p.payment_date < issue_dt
                ),
                Decimal("0.00"),
            )
            final_oil_bal = total_oil_debt - settled_oil_paid

            ctx["oil_settlement_table"] = f"""<table class="oil-settle-tbl">
              <thead><tr><th style="text-align:left">Στοιχεία Εκκαθάρισης Πετρελαίου</th><th class="num">Ποσό</th></tr></thead>
              <tbody>
                <tr><td>Αξία Νέου Πετρελαίου<br><small>(Τρέχουσα χρέωση ενοίκου)</small></td><td class="num">{format_money(o_charge)}</td></tr>
                <tr><td>(+) Μεταφορά Υπολοίπου<br><small>(Παλιά χρέη προηγούμενων αγορών)</small></td><td class="num">{format_money(carryover_oil)}</td></tr>
                <tr><td><strong>(=) Συνολική Οφειλή Πετρελαίου</strong></td><td class="num"><strong>{format_money(total_oil_debt)}</strong></td></tr>
                <tr><td>(-) Σύνολο πληρωμών<br><small>(προκαταβολές &amp; δόσεις)</small></td><td class="num">{format_money(settled_oil_paid)}</td></tr>
                <tr><td><strong>(=) Τελικό Υπόλοιπο για επόμενο μήνα</strong></td><td class="num"><strong>{format_money(final_oil_bal)}</strong></td></tr>
              </tbody>
            </table>"""

    bottom_html = (
        f'<div class="bottom-flex">{ctx["oil_payments_table"]}{ctx["oil_settlement_table"]}</div>'
        if (ctx["oil_payments_table"] or ctx["oil_settlement_table"])
        else ""
    )

    ctx["utilities_section"] = f"""<div class="util-box">
      <div class="util-summary">{ctx["utilities_summary"]}</div>
      <div class="util-status">{ctx["utilities_payment_status"]}</div>
      {ctx["utilities_next_balance_line"]}
      {ctx["utilities_bills_table"]}
      {ctx["shared_supplies_section"]}
      {bottom_html}
    </div>"""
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
