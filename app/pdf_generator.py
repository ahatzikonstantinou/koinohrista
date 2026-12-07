"""Jinja2/WeasyPrint PDF generation for the application's four print layouts."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import re
from typing import Any, Mapping

from jinja2 import Environment, FileSystemLoader, select_autoescape


PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = PROJECT_ROOT / "templates" / "pdf"

jinja_env = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
)

_PLACEHOLDER_RE = re.compile(r"{{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*}}")


def _decimal(value: Any) -> Decimal:
    if value is None:
        return Decimal("0.00")
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value).replace(" ", "").replace(".", "").replace(",", "."))
    except Exception:
        return Decimal("0.00")


def format_money(value: Any, symbol: str = "€") -> str:
    """Format a numeric value with the configured currency symbol (1.234,56 €)."""
    amount = _decimal(value).quantize(Decimal("0.01"))
    sign = "-" if amount < 0 else ""
    amount = abs(amount)
    whole, cents = f"{amount:.2f}".split(".")
    whole_with_separators = ""
    for index, digit in enumerate(reversed(whole)):
        if index and index % 3 == 0:
            whole_with_separators = "." + whole_with_separators
        whole_with_separators = digit + whole_with_separators
    return f"{sign}{whole_with_separators},{cents} {symbol}"


def format_date(value: Any) -> str:
    if isinstance(value, (date, datetime)):
        return value.strftime("%d/%m/%Y")
    return "" if value is None else str(value)


def _lookup(context: Mapping[str, Any], dotted_name: str) -> Any:
    current: Any = context
    for part in dotted_name.split("."):
        if isinstance(current, Mapping):
            current = current.get(part)
        else:
            current = getattr(current, part, None)
        if current is None:
            return None
    return current


def replace_custom_placeholders(html: str, context: Mapping[str, Any]) -> str:
    """Replace {{placeholder}} tokens, while retaining unknown placeholders for a template preview."""
    sym = str(context.get("currency_symbol") or "€")

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        value = _lookup(context, name)
        if value is None:
            return match.group(0)
        if isinstance(value, (Decimal, int, float)):
            return format_money(value, sym) if isinstance(value, (Decimal, float)) else str(value)
        if isinstance(value, (date, datetime)):
            return format_date(value)
        return str(value)

    return _PLACEHOLDER_RE.sub(replace, html)


def _has_utilities(data: Mapping[str, Any]) -> bool:
    if "includes_utilities" in data and data["includes_utilities"] is not None:
        return bool(data["includes_utilities"])
    apt = data.get("apartment")
    if apt is not None:
        apt_flag = apt.get("includes_utilities") if isinstance(apt, Mapping) else getattr(apt, "includes_utilities", True)
        bld = apt.get("building") if isinstance(apt, Mapping) else getattr(apt, "building", None)
        bld_flag = (bld.get("includes_utilities") if isinstance(bld, Mapping) else getattr(bld, "includes_utilities", True)) if bld is not None else True
        return bool(apt_flag and bld_flag)
    return True


def prepare_context(context: Mapping[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
    data = dict(context or {})
    data.update(kwargs)

    includes_utils = _has_utilities(data)
    data["includes_utilities"] = includes_utils
    sym = data.get("currency_symbol", "€")

    if not includes_utils:
        data["row"] = None
        data["utility_rows"] = []
        data["utility_bills"] = []
        data["supply_charges"] = []
        data["special_tracking"] = {
            "charged": Decimal("0.00"),
            "collected": Decimal("0.00"),
            "balance": Decimal("0.00"),
            "advances": Decimal("0.00"),
            "items": [],
            "advance_items": [],
        }
        data["special_tracking_items"] = []
        for zero_key in (
            "utilities_amount", "oil_amount", "carryover_balance",
            "previous_balance", "monthly_charge", "next_month_balance",
            "general_tenant_charge", "heating_tenant_charge", "oil_purchase_charge",
        ):
            if zero_key in data:
                data[zero_key] = Decimal("0.00")
        if "amount" not in data:
            lease = data.get("lease")
            rent = data.get("rent_amount") or (lease.get("monthly_rent") if isinstance(lease, Mapping) else getattr(lease, "monthly_rent", None))
            if rent is not None:
                data["amount"] = rent
    else:
        row_obj = data.get("row")
        if row_obj is not None:
            row_map = row_obj if isinstance(row_obj, Mapping) else vars(row_obj)
            if "supply_charges" not in data and "supply_charges" in row_map:
                data["supply_charges"] = list(row_map.get("supply_charges") or [])
            if "special_tracking" not in data and "special_tracking" in row_map:
                data["special_tracking"] = row_map.get("special_tracking")
            for compat_key in (
                "general_tenant_charge",
                "heating_tenant_charge",
                "previous_balance",
                "monthly_charge",
                "paid_amount",
                "next_month_balance",
            ):
                if compat_key not in data and compat_key in row_map:
                    data[compat_key] = row_map[compat_key]

    for key in ("issue_date", "payment_date", "period_from", "period_to"):
        if key in data:
            data[key] = format_date(data[key])

    if "amount" in data:
        data["amount"] = format_money(data["amount"], sym)
    if "amount_text" not in data and "amount" in data:
        data["amount_text"] = data["amount"]


    if "rows" in data:
        formatted_rows = []
        for row in data["rows"]:
            formatted = dict(row) if isinstance(row, Mapping) else vars(row)
            for money_key in (
                "general_tenant_charge", "general_owner_charge",
                "heating_tenant_charge", "heating_owner_charge",
                "oil_purchase_charge", "oil_purchase_payments", "oil_purchase_balance",
                "previous_balance", "monthly_charge", "paid_amount", "next_month_balance",
            ):
                if money_key in formatted:
                    formatted[money_key] = format_money(formatted[money_key], sym)
            formatted_rows.append(formatted)
        data["rows"] = formatted_rows

    for list_key in ("utility_rows", "utility_bills", "accounts"):
        if list_key in data:
            formatted_items = []
            for item in data[list_key]:
                formatted = dict(item) if isinstance(item, Mapping) else vars(item)
                if "amount" in formatted:
                    formatted["amount"] = format_money(formatted["amount"], sym)
                formatted_items.append(formatted)
            data[list_key] = formatted_items

    if "supply_charges" in data:
        formatted_charges = []
        for item in data["supply_charges"]:
            formatted = dict(item) if isinstance(item, Mapping) else vars(item)
            for money_key in ("tenant_charge", "owner_charge", "amount"):
                if money_key in formatted and formatted[money_key] is not None:
                    formatted[money_key] = format_money(formatted[money_key], sym)
            if "amount" not in formatted and "tenant_charge" in formatted:
                formatted["amount"] = formatted["tenant_charge"]
            formatted_charges.append(formatted)
        data["supply_charges"] = formatted_charges

    if isinstance(data.get("special_tracking"), Mapping):
        st_raw = data["special_tracking"]
        st_items = []
        for item in st_raw.get("items") or []:
            f_item = dict(item) if isinstance(item, Mapping) else vars(item)
            for mk in ("charged", "collected", "balance"):
                if mk in f_item and f_item[mk] is not None:
                    f_item[mk] = format_money(f_item[mk], sym)
            st_items.append(f_item)
        st_advs = []
        for adv in st_raw.get("advance_items") or []:
            f_adv = dict(adv) if isinstance(adv, Mapping) else vars(adv)
            for mk in ("total_paid", "absorbed", "available"):
                if mk in f_adv and f_adv[mk] is not None:
                    f_adv[mk] = format_money(f_adv[mk], sym)
            st_advs.append(f_adv)
        data["special_tracking"] = {
            "charged": format_money(st_raw.get("charged", Decimal("0.00")), sym),
            "collected": format_money(st_raw.get("collected", Decimal("0.00")), sym),
            "balance": format_money(st_raw.get("balance", Decimal("0.00")), sym),
            "advances": format_money(st_raw.get("advances", Decimal("0.00")), sym),
            "items": st_items,
            "advance_items": st_advs,
        }
        data["special_tracking_items"] = st_items

    if "labels" in data:
        normalized_labels = []
        for label in data["labels"]:
            if isinstance(label, Mapping):
                normalized_labels.append(dict(label))
            else:
                normalized_labels.append({"text": str(label), "closed": False})
        data["labels"] = normalized_labels

    return data


def render_pdf(template_name: str, context: Mapping[str, Any] | None = None, **kwargs: Any) -> bytes:
    """Render a named Jinja2 template and return PDF bytes."""
    from weasyprint import HTML

    data = prepare_context(context, **kwargs)
    template = jinja_env.get_template(template_name)
    html = template.render(**data)
    html = replace_custom_placeholders(html, data)
    return HTML(string=html, base_url=str(PROJECT_ROOT)).write_pdf()


def generate_pdf(template_name: str, context: Mapping[str, Any] | None = None, **kwargs: Any) -> bytes:
    if not template_name.endswith(".html"):
        template_name += ".html"
    return render_pdf(template_name, context, **kwargs)


def generate_receipt_pdf(context: Mapping[str, Any] | None = None, template_body: str | None = None, **kwargs: Any) -> bytes:
    data = dict(context or {})
    data.update(kwargs)
    if template_body is not None:
        data["template_body"] = template_body
    return render_pdf("receipt.html", data)


def generate_notice_pdf(context: Mapping[str, Any] | None = None, template_body: str | None = None, **kwargs: Any) -> bytes:
    data = dict(context or {})
    data.update(kwargs)
    if template_body is not None:
        data["template_body"] = template_body
    return render_pdf("notice.html", data)


def generate_utilities_table_pdf(context: Mapping[str, Any] | None = None, **kwargs: Any) -> bytes:
    data = dict(context or {})
    data.update(kwargs)
    if "apartments" in data and "rows" not in data:
        data["rows"] = data["apartments"]
    return render_pdf("utilities_table.html", data)


def generate_doorbells_pdf(
    items: list[dict] | None = None,
    width_mm: float = 58.0,
    height_mm: float = 22.0,
    labels: list[str] | None = None,
) -> bytes:
    from html import escape
    from weasyprint import HTML

    if items is None:
        items = [{"label_text": lbl, "font_family": "DejaVu Sans", "font_pt": 9.0, "font_bold": False} for lbl in (labels or [])]

    cells = []
    for it in items:
        ff = escape(str(it.get("font_family") or "DejaVu Sans"))
        pt = float(it.get("font_pt") or 9.0)
        wt = "700" if it.get("font_bold") else "400"
        txt = escape(str(it.get("label_text") or "")).replace("\n", "<br>")
        cells.append(f'<div class="bell-cell" style="font-family:\'{ff}\',\'DejaVu Sans\',sans-serif;font-size:{pt}pt;font-weight:{wt};">{txt}</div>')

    html = f"""<!doctype html>
<html lang="el"><head><meta charset="utf-8"><style>
  @page {{ size: A4 portrait; margin: 12mm; }}
  body {{ margin: 0; }}
  .sheet {{ display: flex; flex-wrap: wrap; gap: 0; }}
  .bell-cell {{
    box-sizing: border-box; width: {width_mm}mm; height: {height_mm}mm;
    border: 0.35mm solid #111; display: flex; align-items: center; justify-content: center;
    text-align: center; line-height: 1.22; padding: 1mm 1.5mm; overflow: hidden; page-break-inside: avoid;
  }}
</style></head><body><div class="sheet">{"".join(cells)}</div></body></html>"""
    return HTML(string=html).write_pdf()


class PDFGenerator:
    """Convenience class exposing all four print operations."""

    def receipt(self, context: Mapping[str, Any] | None = None, template_body: str | None = None, **kwargs: Any) -> bytes:
        return generate_receipt_pdf(context, template_body, **kwargs)

    def notice(self, context: Mapping[str, Any] | None = None, template_body: str | None = None, **kwargs: Any) -> bytes:
        return generate_notice_pdf(context, template_body, **kwargs)

    def utilities_table(self, context: Mapping[str, Any] | None = None, **kwargs: Any) -> bytes:
        return generate_utilities_table_pdf(context, **kwargs)

    def doorbells(self, context: Mapping[str, Any] | None = None, **kwargs: Any) -> bytes:
        return generate_doorbells_pdf(context, **kwargs)


__all__ = [
    "PDFGenerator",
    "format_money",
    "generate_pdf",
    "generate_receipt_pdf",
    "generate_notice_pdf",
    "generate_utilities_table_pdf",
    "generate_doorbells_pdf",
    "render_pdf",
]


DEFAULT_RECEIPT_HTML = """<!doctype html>
<html lang="el"><head><meta charset="utf-8"><style>
  @page { size: A4 portrait; margin: 14mm 16mm; }
  body { font-family: "Calibri", "Segoe UI", "DejaVu Sans", sans-serif; font-size: 10pt; color: #1e293b; margin: 0; }
  .outer-box { border: 1.2pt solid #334155; padding: 14px 16px; min-height: 245mm; box-sizing: border-box; }
  .top-grid { display: flex; justify-content: space-between; align-items: stretch; gap: 14px; margin-bottom: 18px; }
  .owner-box { width: 39%; border: 1.4pt solid #64748b; border-radius: 12px; display: flex; align-items: center; justify-content: center; text-align: center; padding: 12px; color: #1d4ed8; font-family: "Georgia", "DejaVu Serif", serif; font-style: italic; font-size: 13.5pt; }
  .meta-col { width: 59%; display: flex; flex-direction: column; gap: 9px; }
  .pill-row { border: 1.4pt solid #64748b; border-radius: 10px; padding: 7px 14px; display: flex; justify-content: space-between; align-items: center; }
  .red-title { color: #b91c1c; font-weight: 700; font-size: 11.2pt; }
  .received-line { text-align: right; padding: 5px 6px 0 0; font-size: 10pt; }
  .dashed-name { display: inline-block; min-width: 220px; border-bottom: 1px dashed #64748b; text-align: center; font-style: italic; font-weight: 600; margin-left: 8px; padding-bottom: 2px; }
  .amount-section { width: 340px; margin: 16px auto 14px; }
  .line-wrap { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
  .line-wrap .seg { flex: 1; height: 1px; background: #334155; }
  .amount-val { font-size: 10.5pt; font-weight: 700; white-space: nowrap; }
  .words-val { font-size: 9.6pt; color: #334155; white-space: nowrap; }
  .purpose-text { line-height: 1.55; margin: 14px 0 18px; text-align: justify; }
  .two-boxes { display: flex; justify-content: space-between; align-items: stretch; gap: 14px; margin-bottom: 18px; }
  .rent-box { width: 42%; border: 1.4pt solid #64748b; border-radius: 12px; padding: 11px 14px; display: flex; flex-direction: column; justify-content: center; gap: 7px; }
  .rent-line { display: flex; justify-content: space-between; font-size: 9.6pt; }
  .sig-box { width: 55%; border: 1.4pt solid #64748b; border-radius: 12px; padding: 11px 16px; display: flex; justify-content: space-between; font-size: 9pt; color: #475569; }
  .sig-left { text-align: left; }
  .sig-right { text-align: right; }
  .sig-img { max-height: 54px; max-width: 145px; margin-top: 6px; display: block; }
  .util-box { border-top: 1.2pt solid #334155; padding-top: 14px; margin-top: 6px; }
  .util-summary { font-size: 11pt; font-weight: 600; margin-bottom: 8px; color: #0f172a; }
  .util-status { font-size: 9.5pt; font-style: italic; margin-bottom: 10px; color: #334155; }
  .util-line { font-size: 9.6pt; margin-bottom: 10px; }
  .bills-tbl { width: 100%; border-collapse: collapse; margin: 16px 0 22px; }
  .bills-tbl th { text-decoration: underline; font-weight: 600; padding-bottom: 8px; font-size: 10.5pt; text-align: center; color: #0f172a; }
  .bills-tbl td { padding: 4.5px 4px; font-size: 9pt; }
  .num { text-align: right; font-variant-numeric: tabular-nums; }
  .bottom-flex { display: flex; justify-content: space-between; align-items: flex-start; gap: 18px; margin-top: 18px; }
  .oil-pay-tbl { width: 35%; border-collapse: collapse; }
  .oil-pay-tbl th { text-decoration: underline; font-weight: 600; padding-bottom: 6px; text-align: center; font-size: 9.8pt; }
  .oil-pay-tbl td { padding: 3.5px 4px; font-size: 9pt; }
  .oil-settle-tbl { width: 42%; margin-left: auto; border-collapse: collapse; }
  .oil-settle-tbl th { text-decoration: underline; font-weight: 600; padding-bottom: 6px; font-size: 9.4pt; }
  .oil-settle-tbl td { padding: 4.5px 4px; font-size: 8.8pt; vertical-align: middle; }
  .oil-settle-tbl small { font-size: 7.8pt; color: #475569; }
  .num { text-align: right; font-variant-numeric: tabular-nums; }
  .ss-block {
    margin-top: 26px;
    padding-top: 14px;
    border-top: 1px dashed #cbd5e1;
    page-break-inside: avoid;
  }
  .ss-title { font-size: 9.6pt; font-weight: 700; color: #0f172a; margin-bottom: 8px; }
  .ss-meta { font-weight: 400; font-size: 8.5pt; color: #475569; }
  .ss-tbl { width: 100%; border-collapse: collapse; font-size: 8.3pt; }
  .ss-tbl th {
    font-weight: 700;
    color: #0f172a;
    padding: 4px 4px 7px;
    border-bottom: 1.5pt solid #cbd5e1;
    text-decoration: none;
  }
  .ss-tbl td { padding: 6px 4px; border-bottom: 1px solid #e2e8f0; color: #1e293b; }
  .ss-tbl tr.ss-me td { font-weight: 700; color: #0f172a; }
</style></head><body><div class="outer-box">
  <div class="top-grid">
    <div class="owner-box">{{owner_name}}</div>
    <div class="meta-col">
      <div class="pill-row"><span>Ημερομηνία</span><span>{{issue_date}}</span></div>
      <div class="pill-row"><span class="red-title">Απόδειξη Είσπραξης Ενοικίου €υρώ</span><strong>{{rent_paid_amount}}</strong></div>
      <div class="received-line">Έλαβα από <span class="dashed-name">{{salutation_accusative}}</span></div>
    </div>
  </div>
  <div class="amount-section">
    <div class="line-wrap"><span class="seg"></span><span class="amount-val">{{rent_paid_amount_clean}} {{currency_name}}</span><span class="seg"></span></div>
    <div class="line-wrap"><span class="seg"></span><span class="words-val">{{rent_paid_amount_words}}</span><span class="seg"></span></div>
  </div>
  <div class="purpose-text">{{rent_payment_purpose}} του διαμερίσματος {{apartment_name}} που βρίσκεται στην οδό {{building_name}}, {{building_city}} για {{rent_period_text}} με την επιφύλαξη κάθε δικαιώματός μου.</div>
  <div class="two-boxes">
    <div class="rent-box">
      <div class="rent-line"><span>Ενοίκιο</span><span>{{monthly_rent}}</span></div>
      {{rent_prev_line}}
      <div class="rent-line"><span>{{rent_current_label}}</span><span>{{rent_paid_amount}}</span></div>
      {{rent_balance_line}}
    </div>
    <div class="sig-box">
      <div class="sig-left">ΕΛΑΒΕ Ο<br>{{signature_html}}</div>
      <div class="sig-right">ΠΛΗΡΩΣΕ Ο</div>
    </div>
  </div>
  {{utilities_section}}
</div></body></html>"""


DEFAULT_NOTICE_HTML = """<!doctype html>
<html lang="el"><head><meta charset="utf-8"><style>
  @page { size: A4 portrait; margin: 16mm 18mm; }
  body { font-family: "Calibri", "Segoe UI", "DejaVu Sans", sans-serif; font-size: 10pt; color: #1e293b; margin: 0; }
  .notice-box { border: 1.2pt solid #334155; border-radius: 10px; padding: 18px 22px 28px; }
  .notice-head { display: flex; justify-content: space-between; align-items: baseline; border-bottom: 1px solid #cbd5e1; padding-bottom: 10px; margin-bottom: 18px; }
  .red-title { color: #b91c1c; font-weight: 700; font-size: 12.5pt; }
  .tenant-for { font-size: 10.5pt; color: #0f172a; }
  .summary-line { font-size: 11pt; font-weight: 600; color: #0f172a; margin-bottom: 22px; }
  .bills-tbl { width: 100%; border-collapse: collapse; table-layout: fixed; margin-top: 8px; }
  .bills-tbl th { text-decoration: underline; font-weight: 600; padding: 0 8px 10px; font-size: 10.5pt; text-align: center; color: #0f172a; }
  .bills-tbl td { padding: 5.5px 8px; font-size: 9.5pt; vertical-align: middle; }
  .bills-tbl td.desc-col { width: 64%; text-align: left; }
  .bills-tbl td.date-col { width: 18%; text-align: center; color: #334155; }
  .bills-tbl td.amt-col { width: 18%; text-align: right; font-variant-numeric: tabular-nums; font-weight: 600; }
  .oil-note { margin-top: 20px; padding-top: 12px; border-top: 1px dashed #cbd5e1; font-size: 9.5pt; color: #334155; }
  .num { text-align: right; font-variant-numeric: tabular-nums; }
  .ss-block {
    margin-top: 26px;
    padding-top: 14px;
    border-top: 1px dashed #cbd5e1;
    page-break-inside: avoid;
  }
  .ss-title { font-size: 9.6pt; font-weight: 700; color: #0f172a; margin-bottom: 8px; }
  .ss-meta { font-weight: 400; font-size: 8.5pt; color: #475569; }
  .ss-tbl { width: 100%; border-collapse: collapse; font-size: 8.3pt; }
  .ss-tbl th {
    font-weight: 700;
    color: #0f172a;
    padding: 4px 4px 7px;
    border-bottom: 1.5pt solid #cbd5e1;
    text-decoration: none;
  }
  .ss-tbl td { padding: 6px 4px; border-bottom: 1px solid #e2e8f0; color: #1e293b; }
  .ss-tbl tr.ss-me td { font-weight: 700; color: #0f172a; }
</style></head><body><div class="notice-box">
  <div class="notice-head"><span class="red-title">Ειδοποίηση κοινοχρήστων</span><span class="tenant-for">για <strong>{{salutation_accusative}}</strong></span></div>
  <div class="summary-line">{{utilities_summary}}</div>
  {{utilities_bills_table}}
  {{shared_supplies_section}}
  {{oil_notice_block}}
</div></body></html>"""


def greek_euros_words(amount: Decimal) -> str:
    val = int(abs(amount).quantize(Decimal("1"), rounding="ROUND_HALF_UP"))
    if val == 0:
        return "μηδέν ευρώ"
    ones = ["", "ένα", "δύο", "τρία", "τέσσερα", "πέντε", "έξι", "επτά", "οκτώ", "εννέα"]
    teens = ["δέκα", "έντεκα", "δώδεκα", "δεκατρία", "δεκατέσσερα", "δεκαπέντε", "δεκαέξι", "δεκαεπτά", "δεκαοκτώ", "δεκαεννέα"]
    tens = ["", "", "είκοσι", "τριάντα", "σαράντα", "πενήντα", "εξήντα", "εβδομήντα", "ογδόντα", "ενενήντα"]
    hundreds = ["", "εκατό", "διακόσια", "τριακόσια", "τετρακόσια", "πεντακόσια", "εξακόσια", "επτακόσια", "οκτακόσια", "εννιακόσια"]

    def under_1000(n: int) -> str:
        parts = []
        h, rem = divmod(n, 100)
        if h:
            parts.append("εκατόν" if (h == 1 and rem > 0) else hundreds[h])
        if 10 <= rem <= 19:
            parts.append(teens[rem - 10])
        else:
            t, u = divmod(rem, 10)
            if t:
                parts.append(tens[t])
            if u:
                parts.append(ones[u])
        return " ".join(parts)

    k, rem = divmod(val, 1000)
    words = []
    if k == 1:
        words.append("χίλια")
    elif k > 1:
        words.append(f"{under_1000(k)} χιλιάδες")
    if rem:
        words.append(under_1000(rem))
    return f"{' '.join(words)} ευρώ"



def render_custom_html_pdf(template_body: str, context: Mapping[str, Any]) -> bytes:
    from weasyprint import HTML

    html = replace_custom_placeholders(template_body, context)
    return HTML(string=html, base_url=str(PROJECT_ROOT)).write_pdf()
