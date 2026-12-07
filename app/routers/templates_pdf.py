import base64
from datetime import date
from decimal import Decimal
from html import escape
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.calculator import (
    _bill_period,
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
    OilPayment,
    OilPurchase,
    OilPurchaseAllocation,
    Receipt,
    SharedSupply,
    SharedSupplyApartment,
    SharedSupplyBill,
    TenantPayment,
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

router = APIRouter()

SIGNATURE_PATH = Path(__file__).resolve().parent.parent / "frontend" / "assets" / "signature.png"


class TemplateUpdate(BaseModel):
    title: str | None = None
    template_body: str


class TemplatePreview(BaseModel):
    template_body: str
    context: dict[str, Any] = {}


class DoorbellPrintItem(BaseModel):
    label_text: str
    font_family: str = "DejaVu Sans"
    font_pt: float = 9.0
    font_bold: bool = False


class DoorbellPrintRequest(BaseModel):
    width_mm: float = 58.0
    height_mm: float = 22.0
    items: list[DoorbellPrintItem]


def _not_found(detail: str):
    raise HTTPException(status_code=404, detail=detail)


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
        "previous_balance": format_money(Decimal("0.00"), sym),
        "special_tracking_section": "",
        "notice_ref_block": "",
    }
    prev_y = year - 1 if month == 1 else year
    ctx["shared_supplies_section"] = _build_shared_supplies_html(db, apartment_id, prev_y, prev_m, p_txt, sym)
    if not includes_utils:
        return ctx

    monthly = calculate_monthly_utilities(db, bld.id, year, month)
    row = next((r for r in monthly["apartments"] if r["apartment_id"] == apartment_id), {})
    prev_bal = Decimal(str(row.get("previous_balance", 0)))
    ctx["previous_balance"] = format_money(prev_bal, sym)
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

    period_bills = [
        b
        for b in (
            db.query(SharedSupplyBill)
            .filter(
                SharedSupplyBill.building_id == bld.id,
                SharedSupplyBill.include_in_monthly_sheet.is_(True),
                SharedSupplyBill.allocation_target != "owner_only",
            )
            .order_by(SharedSupplyBill.sort_order, SharedSupplyBill.id)
            .all()
        )
        if _bill_period(b) == (year, month)
    ]
    if period_bills:
        def _bill_desc(b: SharedSupplyBill) -> str:
            if b.description and b.description.strip():
                return b.description.strip()
            if b.shared_supply is not None and b.shared_supply.name:
                return b.shared_supply.name
            return b.bill_type or f"Δαπάνη #{b.id}"

        b_rows = "".join(
            f'<tr><td class="desc-col">{escape(_bill_desc(b))}</td><td class="date-col">{format_date(b.bill_date)}</td><td class="amt-col">{format_money(b.amount, sym)}</td></tr>'
            for b in period_bills
        )
        ctx["utilities_bills_table"] = f'<table class="bills-tbl"><colgroup><col style="width:64%"><col style="width:18%"><col style="width:18%"></colgroup><thead><tr><th>{escape(p_txt.get("bills_col", "Λογαριασμοί"))}</th><th colspan="2">{escape(p_txt.get("payments_col", "Πληρωμές"))}</th></tr></thead><tbody>{b_rows}</tbody></table>'

    st = row.get("special_tracking") or {}
    st_items = st.get("items") or []
    st_advs = st.get("advance_items") or []
    if st_items or st_advs:
        st_rows = "".join(
            f'<tr><td>{escape(str(it.get("title") or ""))} ({escape(str(it.get("period") or ""))})</td>'
            f'<td class="num">{format_money(it.get("charged", 0), sym)}</td>'
            f'<td class="num">{format_money(it.get("collected", 0), sym)}</td>'
            f'<td class="num">{format_money(it.get("balance", 0), sym)}</td></tr>'
            for it in st_items
        )
        for adv in st_advs:
            st_rows += (
                f'<tr><td>{escape(p_txt.get("advance_label", "Προκαταβολή"))}: {escape(str(adv.get("supply_name") or ""))}</td>'
                f'<td class="num">—</td>'
                f'<td class="num">{format_money(adv.get("total_paid", 0), sym)}</td>'
                f'<td class="num">-{format_money(adv.get("available", 0), sym)}</td></tr>'
            )
        ctx["special_tracking_section"] = (
            f'<div class="ss-block"><div class="ss-title">{escape(p_txt.get("special_tracking_title", "Ανάλυση Ειδικών Δαπανών"))}</div>'
            f'<table class="ss-tbl"><thead><tr>'
            f'<th style="text-align:left;">{escape(p_txt.get("bills_col", "Δαπάνη"))}</th>'
            f'<th class="num">{escape(p_txt.get("charged_col", "Χρεωμένο"))}</th>'
            f'<th class="num">{escape(p_txt.get("paid_col", "Εισπραγμένο"))}</th>'
            f'<th class="num">{escape(p_txt.get("balance_col", "Υπόλοιπο"))}</th>'
            f'</tr></thead><tbody>{st_rows}</tbody></table></div>'
        )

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
    ctx["utilities_section"] = (
        f'<div class="util-box"><div class="util-summary">{ctx["utilities_summary"]}</div>'
        f'<div class="util-status">{ctx["utilities_payment_status"]}</div>'
        f'{ctx["utilities_next_balance_line"]}{ctx["utilities_bills_table"]}'
        f'{ctx["shared_supplies_section"]}{ctx["special_tracking_section"]}{bottom_html}</div>'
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
