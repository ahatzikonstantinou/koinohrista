"""Bilingual labels, formatters, and safe placeholder helpers for v2 PDF documents.

Zero SQLAlchemy, FastAPI, or v1 dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
import re
from typing import Any

from markupsafe import Markup, escape

from app import greek_utils, i18n_loader
from app.engines._common import currency_minor_units, quantize_money

_PLACEHOLDER_RE = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_JINJA_BLOCK_RE = re.compile(r"\{%.*?%\}", re.DOTALL)
_DANGEROUS_TAG_RE = re.compile(
    r"<\s*(script|iframe|object|embed|form)\b[^>]*>.*?<\s*/\s*\1\s*>|<\s*(script|iframe|object|embed)\b[^>]*/?\s*>",
    re.IGNORECASE | re.DOTALL,
)
_DANGEROUS_ATTR_RE = re.compile(
    r"\s+on[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)",
    re.IGNORECASE,
)
_JS_URI_RE = re.compile(r"javascript\s*:", re.IGNORECASE)
_CSS_DANGEROUS_RE = re.compile(
    r"</\s*style|@import\b|expression\s*\(|javascript\s*:",
    re.IGNORECASE,
)

EN_MONTHS: tuple[str, ...] = (
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

PDF_LABELS: dict[str, dict[str, str]] = {
    "el": {
        "receipt_doc_title": "Απόδειξη Είσπραξης",
        "receipt_heading": "ΑΠΟΔΕΙΞΗ ΕΙΣΠΡΑΞΗΣ ΕΝΟΙΚΙΟΥ & ΚΟΙΝΟΧΡΗΣΤΩΝ",
        "notice_doc_title": "Ειδοποίηση Κοινοχρήστων",
        "notice_heading": "ΕΙΔΟΠΟΙΗΣΗ ΚΟΙΝΟΧΡΗΣΤΩΝ",
        "building": "Κτήριο",
        "apartment": "Διαμέρισμα",
        "owner": "Ιδιοκτήτης",
        "recipient": "Υπόχρεος / Ένοικος",
        "payer_role": "Ιδιότητα υπόχρεου",
        "issue_date": "Ημερομηνία έκδοσης",
        "due_date": "Προθεσμία πληρωμής",
        "period": "Περίοδος",
        "closed_suffix": "κλειστό",
        "payable_amount": "Πληρωτέο / Εισπραχθέν ποσό",
        "total_due": "Σύνολο προς πληρωμή",
        "signature_received": "ΕΛΑΒΕ Ο",
        "signature_paid": "ΠΛΗΡΩΣΕ Ο",
        "issuer": "Ο Εκδότης",
        "category_general": "Γενικό",
        "category_heating": "Θέρμανση / Πετρέλαιο",
        "description": "Περιγραφή Δαπάνης",
        "category": "Κατηγορία",
        "share_pct": "Ποσοστό (%)",
        "amount": "Ποσό",
        "utilities_breakdown": "Ανάλυση Κοινοχρήστων Περιόδου",
        "previous_carryover": "Από προηγούμενο μήνα",
        "current_charges": "Χρέωση περιόδου",
        "period_total": "Σύνολο οφειλής περιόδου",
        "verified_paid": "Επιβεβαιωμένες πληρωμές",
        "pending_review": "Πληρωμές υπό έλεγχο",
        "next_carryover": "Υπόλοιπο μεταφοράς",
        "payer_share": "Μερίδιο υπόχρεου",
        "rent_breakdown": "Ανάλυση Ενοικίου",
        "rent_amount_due": "Οφειλή πληρωτή",
        "rent_installment_label": "Χαρακτηρισμός δόσης",
        "rent_receipt_heading": "ΑΠΟΔΕΙΞΗ ΕΙΣΠΡΑΞΗΣ ΕΝΟΙΚΙΟΥ",
        "monthly_rent": "Συμβατικό ενοίκιο",
        "previous_rent_paid": "Προηγούμενες καταβολές",
        "current_rent_paid": "Τρέχουσα καταβολή",
        "remaining_rent": "Υπόλοιπο ενοικίου",
        "oil_settlement": "Εκκαθάριση Αγοράς Πετρελαίου",
        "oil_tank_balance": "Συμμετοχή Υπολοίπου Δεξαμενής",
        "liters": "Λίτρα",
        "unit_price": "Τιμή / λίτρο",
        "paid": "Εξοφλήθηκε",
        "balance": "Υπόλοιπο",
        "measurement_date": "Ημ/νία μέτρησης",
        "level_cm": "Στάθμη (cm)",
        "status_paid": "Εξοφλημένο",
        "status_partially_paid": "Μερικώς εξοφλημένο",
        "status_unpaid": "Ανεξόφλητο",
        "role_primary_tenant": "Κύριος ενοικιαστής",
        "role_co_tenant": "Συγκάτοικος",
        "role_third_party_subsidy": "Τρίτος φορέας / Επιδότηση",
        "role_owner_occupied": "Ιδιοκατοίκηση",
        "role_full_ownership": "Πλήρης κυριότητα",
        "role_usufruct": "Επικαρπία",
        "role_owner": "Ιδιοκτήτης",
        "from_prev_phrase": "από προηγούμενο μήνα",
        "utilities_table_doc_title": "Πίνακας Κοινοχρήστων",
        "utilities_table_heading": "ΠΙΝΑΚΑΣ ΚΟΙΝΟΧΡΗΣΤΩΝ",
        "doorbells_doc_title": "Ετικέτες Κουδουνιών",
        "col_apartment": "Διαμ.",
        "col_payer": "Ένοικος / Υπόχρεος",
        "col_status": "Κατ.",
        "col_general": "Γενικό",
        "col_heating": "Πετρέλαιο / Θέρμ.",
        "col_oil_purchase": "Αγορά πετρελαίου",
        "col_prev_balance": "Προηγ. υπόλοιπο",
        "col_payable": "Πληρωτέο",
        "col_paid": "Πληρωμές",
        "col_next_balance": "Νέο υπόλοιπο",
        "monthly_bills_heading": "Λογαριασμοί μήνα",
        "totals_label": "ΣΥΝΟΛΟ",
        "status_open_short": "Α",
        "status_closed_short": "Κ",
        "no_monthly_bills": "Δεν υπάρχουν λογαριασμοί κοινοχρήστων για την περίοδο.",
        "credit_applied": "Εφαρμοσμένη πίστωση / συμψηφισμός",
        "surplus_credit": "Πλεόνασμα σε πίστωση",
        "payment_targets_heading": "Εξοφλούμενοι στόχοι",
        "target_type": "Είδος",
        "target_description": "Στόχος / Περιγραφή",
        "target_common_charges": "Κοινόχρηστα",
        "target_standalone": "Αυτοτελής δαπάνη",
        "target_rent": "Ενοίκιο",
        "target_advance": "Προκαταβολή",
        "payment_amount_received": "Καταβληθέν ποσό",
        "net_payable_after_credit": "Τελικό πληρωτέο",
        "cost_breakdown_heading": "Ανάλυση κόστους",
        "surplus_credit_note": "Το πλεόνασμα πιστώθηκε στο ελεύθερο υπόλοιπο του πληρωτή.",
    },
    "en": {
        "receipt_doc_title": "Payment Receipt",
        "receipt_heading": "RENT & COMMON CHARGES RECEIPT",
        "notice_doc_title": "Common Charges Notice",
        "notice_heading": "COMMON CHARGES NOTICE",
        "building": "Building",
        "apartment": "Unit / Apartment",
        "owner": "Owner",
        "recipient": "Payer / Tenant",
        "payer_role": "Payer role",
        "issue_date": "Issue date",
        "due_date": "Due date",
        "period": "Period",
        "closed_suffix": "vacant",
        "payable_amount": "Payable / Received amount",
        "total_due": "Total amount due",
        "signature_received": "RECEIVED BY",
        "signature_paid": "PAID BY",
        "issuer": "Issued By",
        "category_general": "General",
        "category_heating": "Heating / Fuel",
        "description": "Expense Description",
        "category": "Category",
        "share_pct": "Share (%)",
        "amount": "Amount",
        "utilities_breakdown": "Period Common Charges Breakdown",
        "previous_carryover": "Previous carryover",
        "current_charges": "Current period charges",
        "period_total": "Total period due",
        "verified_paid": "Verified payments",
        "pending_review": "Payments pending review",
        "next_carryover": "Carryover balance",
        "payer_share": "Payer share",
        "rent_breakdown": "Rent Breakdown",
        "rent_amount_due": "Payer's amount due",
        "rent_installment_label": "Installment",
        "rent_receipt_heading": "RENT RECEIPT",
        "monthly_rent": "Contract monthly rent",
        "previous_rent_paid": "Previous rent payments",
        "current_rent_paid": "Current payment",
        "remaining_rent": "Remaining rent balance",
        "oil_settlement": "Heating Oil Settlement",
        "oil_tank_balance": "Oil Tank Balance Participation",
        "liters": "Liters",
        "unit_price": "Price / liter",
        "paid": "Paid",
        "balance": "Balance",
        "measurement_date": "Measurement date",
        "level_cm": "Level (cm)",
        "status_paid": "Paid",
        "status_partially_paid": "Partially paid",
        "status_unpaid": "Unpaid",
        "role_primary_tenant": "Primary tenant",
        "role_co_tenant": "Co-tenant",
        "role_third_party_subsidy": "Third-party subsidy",
        "role_owner_occupied": "Owner-occupied",
        "role_full_ownership": "Full ownership",
        "role_usufruct": "Usufruct",
        "role_owner": "Owner",
        "from_prev_phrase": "from previous period",
        "utilities_table_doc_title": "Common Charges Table",
        "utilities_table_heading": "COMMON CHARGES TABLE",
        "doorbells_doc_title": "Doorbell Labels",
        "col_apartment": "Unit",
        "col_payer": "Tenant / Payer",
        "col_status": "St.",
        "col_general": "General",
        "col_heating": "Heating",
        "col_oil_purchase": "Oil Purchase",
        "col_prev_balance": "Prev. Balance",
        "col_payable": "Total Due",
        "col_paid": "Paid",
        "col_next_balance": "New Balance",
        "monthly_bills_heading": "Period Expense Bills",
        "totals_label": "TOTAL",
        "status_open_short": "O",
        "status_closed_short": "C",
        "no_monthly_bills": "No common charge bills recorded for this period.",
        "credit_applied": "Applied credit / offset",
        "surplus_credit": "Surplus to credit",
        "payment_targets_heading": "Applied payment targets",
        "target_type": "Type",
        "target_description": "Target / Description",
        "target_common_charges": "Common charges",
        "target_standalone": "Standalone expense",
        "target_rent": "Rent",
        "target_advance": "Advance",
        "payment_amount_received": "Amount received",
        "net_payable_after_credit": "Net payable",
        "cost_breakdown_heading": "Cost breakdown",
        "surplus_credit_note": "Overpayment surplus was credited to the payer's free balance.",
    },
}

PLACEHOLDER_CATALOG: tuple[dict[str, str], ...] = (
    # Canonical rent placeholders from RENT_MANAGEMENT §8.  Keep these
    # explicit in the catalog even where the renderer already exposes a
    # semantically equivalent v2 field, so editors can rely on the documented
    # receipt contract.
    {"key": "contractual_rent", "group": "rent", "label_el": "Συμβατικό ενοίκιο", "label_en": "Contractual rent"},
    {"key": "rent_amount_due", "group": "rent", "label_el": "Οφειλή ενοικίου", "label_en": "Rent amount due"},
    {"key": "rent_previous_paid", "group": "rent", "label_el": "Προηγούμενες καταβολές", "label_en": "Previous rent paid"},
    {"key": "rent_current_payment", "group": "rent", "label_el": "Τρέχουσα καταβολή", "label_en": "Current rent payment"},
    {"key": "rent_installment_label", "group": "rent", "label_el": "Χαρακτηρισμός δόσης", "label_en": "Rent installment label"},
    {"key": "rent_payer_name", "group": "recipient", "label_el": "Ονοματεπώνυμο πληρωτή", "label_en": "Payer name"},
    {"key": "rent_beneficiary_name", "group": "property", "label_el": "Δικαιούχος", "label_en": "Beneficiary name"},
    {"key": "owner_name", "group": "property"},
    {"key": "building_name", "group": "property"},
    {"key": "building_street", "group": "property"},
    {"key": "building_city", "group": "property"},
    {"key": "apartment_name", "group": "property"},
    {"key": "apartment_floor", "group": "property"},
    {"key": "tenant_name", "group": "recipient"},
    {"key": "payer_name", "group": "recipient"},
    {"key": "payer_role", "group": "recipient"},
    {"key": "payer_share_pct", "group": "recipient"},
    {"key": "salutation_accusative", "group": "recipient"},
    {"key": "issue_date", "group": "period"},
    {"key": "due_date", "group": "period"},
    {"key": "period_text", "group": "period"},
    {"key": "rent_period_text", "group": "period"},
    {"key": "utilities_month_genitive", "group": "period"},
    {"key": "year", "group": "period"},
    {"key": "rent_monthly_amount", "group": "rent"},
    {"key": "rent_paid_amount", "group": "rent"},
    {"key": "rent_paid_amount_words", "group": "rent"},
    {"key": "rent_paid_amount_words_nom", "group": "rent"},
    {"key": "rent_payment_kind_text", "group": "rent"},
    {"key": "rent_previous_payments", "group": "rent"},
    {"key": "rent_remaining_balance", "group": "rent"},
    {"key": "utilities_current_charges", "group": "utilities"},
    {"key": "utilities_previous_carryover", "group": "utilities"},
    {"key": "utilities_total_due", "group": "utilities"},
    {"key": "utilities_paid_amount", "group": "utilities"},
    {"key": "utilities_pending_review", "group": "utilities"},
    {"key": "utilities_carryover_balance", "group": "utilities"},
    {"key": "utilities_summary_line", "group": "utilities"},
    {"key": "utilities_paid_status_text", "group": "utilities"},
    {"key": "credit_applied_amount", "group": "credits"},
    {"key": "surplus_credit_amount", "group": "credits"},
    {"key": "payment_amount_received", "group": "receipt"},
    {"key": "total_payable_amount", "group": "totals"},
    {"key": "payer_share_block", "group": "blocks"},
    {"key": "rent_breakdown_table", "group": "blocks"},
    {"key": "utilities_bills_table", "group": "blocks"},
    {"key": "payment_targets_table", "group": "blocks"},
    {"key": "credit_applied_block", "group": "blocks"},
    {"key": "surplus_credit_block", "group": "blocks"},
    {"key": "oil_settlement_table", "group": "blocks"},
    {"key": "oil_tank_balance_table", "group": "blocks"},
    {"key": "signatures_block", "group": "blocks"},
)

_NOTICE_GROUPS: frozenset[str] = frozenset({"property", "recipient", "period", "utilities", "credits", "totals"})
_NOTICE_EXTRA_KEYS: frozenset[str] = frozenset({
    "payer_share_block",
    "utilities_bills_table",
    "credit_applied_block",
    "oil_settlement_table",
    "oil_tank_balance_table",
})
_RECEIPT_EXCLUDED_KEYS: frozenset[str] = frozenset({"due_date"})

NOTICE_PLACEHOLDER_CATALOG: tuple[dict[str, str], ...] = tuple(
    item for item in PLACEHOLDER_CATALOG
    if (item["group"] in _NOTICE_GROUPS and item["key"] != "surplus_credit_amount")
    or item["key"] in _NOTICE_EXTRA_KEYS
)
RECEIPT_PLACEHOLDER_CATALOG: tuple[dict[str, str], ...] = tuple(
    item for item in PLACEHOLDER_CATALOG
    if item["key"] not in _RECEIPT_EXCLUDED_KEYS
)
STATEMENT_PLACEHOLDER_CATALOG: tuple[dict[str, str], ...] = tuple(
    item for item in PLACEHOLDER_CATALOG
    if item["group"] in {"property", "period", "utilities", "credits", "totals"}
    or item["key"] in {"utilities_bills_table", "credit_applied_block"}
)

NOTICE_ALLOWED_KEYS: frozenset[str] = frozenset(item["key"] for item in NOTICE_PLACEHOLDER_CATALOG)
RECEIPT_ALLOWED_KEYS: frozenset[str] = frozenset(item["key"] for item in RECEIPT_PLACEHOLDER_CATALOG)
RECEIPT_UTILITY_KEYS: frozenset[str] = frozenset(
    item["key"] for item in PLACEHOLDER_CATALOG
    if item["group"] == "utilities"
    or item["key"] in {"utilities_bills_table", "oil_settlement_table", "oil_tank_balance_table"}
)


def base_lang(lang: str | None) -> str:
    """Resolve normalized base language supported by PDF labels (``el`` or ``en``)."""
    safe = i18n_loader.re_sanitize_code(lang)
    base = safe.split("-")[0].split("_")[0]
    return base if base in PDF_LABELS else "en"


def currency_symbol(currency: str) -> str:
    """Return display symbol for an ISO currency code."""
    info = i18n_loader.SUPPORTED_CURRENCIES.get(currency.upper())
    return info["symbol"] if info else currency.upper()


def format_decimal(value: Decimal, lang: str, decimals: int = 2) -> str:
    """Format a Decimal according to locale thousands/decimal conventions."""
    q = quantize_money(value, decimals=decimals)
    formatted = f"{q:,.{decimals}f}"
    if base_lang(lang) == "el":
        return formatted.replace(",", "_").replace(".", ",").replace("_", ".")
    return formatted


def format_money(value: Decimal, currency: str, lang: str) -> str:
    """Format a monetary amount with its currency symbol."""
    return f"{format_decimal(value, lang, currency_minor_units(currency))} {currency_symbol(currency)}"


def format_date(value: date | None, lang: str) -> str:
    """Format a date for Greek (DD/MM/YYYY) or English (YYYY-MM-DD) documents."""
    if value is None:
        return ""
    if base_lang(lang) == "el":
        return value.strftime("%d/%m/%Y")
    return value.strftime("%Y-%m-%d")


def format_period_text(year: int, month: int, rent_period_type: str, lang: str) -> str:
    """Format rent/common-charge period text in ``el`` or ``en``."""
    if base_lang(lang) == "el":
        return greek_utils.format_rent_period_text(year, month, rent_period_type)
    if rent_period_type == "mid_month_15":
        prev_month = 12 if month == 1 else month - 1
        return f"15 {EN_MONTHS[prev_month]} - 15 {EN_MONTHS[month]} {year}"
    return f"{EN_MONTHS[month]} {year}"


def format_amount_words(amount: Decimal, currency: str, lang: str, case: str = "genitive") -> str:
    """Format an amount in words using ``greek_utils`` (``el``+``EUR``) or ``i18n_loader``."""
    base = base_lang(lang)
    curr = currency.upper()
    if base == "el" and curr == "EUR":
        q = quantize_money(amount, decimals=2)
        words = greek_utils.amount_to_greek_words(q, case=case)
        if q == int(q):
            return f"{words} ευρώ"
        return words
    locale_data = i18n_loader.load_locale(base)
    decimals = currency_minor_units(curr)
    rounded = quantize_money(amount, decimals=decimals)
    whole = int(rounded)
    words = i18n_loader.amount_in_words(Decimal(whole), base, curr, locale_data)
    fraction = int(abs(rounded - whole).scaleb(decimals))
    return f"{words} {fraction:0{decimals}d}/{10 ** decimals}" if fraction else words


def sanitize_css(css_text: str | None) -> str:
    """Strip dangerous style-escape or script directives from user CSS."""
    if not css_text:
        return ""
    return _CSS_DANGEROUS_RE.sub("", css_text)


def render_placeholder_template(template_text: str, context: Mapping[str, Any]) -> Markup:
    """Safely substitute ``{{key}}`` placeholders without Jinja template code execution."""
    cleaned = _DANGEROUS_TAG_RE.sub("", template_text)
    cleaned = _DANGEROUS_ATTR_RE.sub("", cleaned)
    cleaned = _JS_URI_RE.sub("", cleaned)
    cleaned = _JINJA_BLOCK_RE.sub("", cleaned)

    def _replace(match: re.Match[str]) -> str:
        raw_expr = match.group(1).strip()
        if not raw_expr.isidentifier() or raw_expr not in context:
            return ""
        val = context[raw_expr]
        if val is None:
            return ""
        if isinstance(val, Markup):
            return str(val)
        return str(escape(str(val)))

    return Markup(_PLACEHOLDER_RE.sub(_replace, cleaned))


def get_placeholder_catalog(template_key: str | None = None) -> tuple[dict[str, str], ...]:
    """Return supported ``{{...}}`` placeholder descriptors, optionally scoped by template key."""
    if template_key == "notice":
        return NOTICE_PLACEHOLDER_CATALOG
    if template_key == "receipt":
        return RECEIPT_PLACEHOLDER_CATALOG
    if template_key == "statement":
        return STATEMENT_PLACEHOLDER_CATALOG
    return PLACEHOLDER_CATALOG


def get_default_template_body(template_key: str, lang: str = "el") -> str:
    """Return the default custom-editable ``{{...}}`` body for ``receipt`` or ``notice``."""
    base = base_lang(lang)
    if template_key == "receipt":
        if base == "el":
            return (
                "<p>Έλαβα από <strong>{{salutation_accusative}}</strong> το ποσό των "
                "<strong>{{rent_paid_amount_words}}</strong> (<strong>{{rent_paid_amount}}</strong>) "
                "{{rent_payment_kind_text}} του διαμερίσματος <strong>{{apartment_name}}</strong> "
                "που βρίσκεται στην οδό <strong>{{building_street}}</strong>, {{building_city}} "
                "για <strong>{{rent_period_text}}</strong> με την επιφύλαξη κάθε δικαιώματός μου.</p>"
                "{{payer_share_block}}{{rent_breakdown_table}}{{utilities_bills_table}}"
                "{{oil_settlement_table}}{{oil_tank_balance_table}}{{signatures_block}}"
            )
        return (
            "<p>Received from <strong>{{salutation_accusative}}</strong> the sum of "
            "<strong>{{rent_paid_amount_words}}</strong> (<strong>{{rent_paid_amount}}</strong>) "
            "{{rent_payment_kind_text}} for unit <strong>{{apartment_name}}</strong> at "
            "<strong>{{building_street}}</strong>, {{building_city}} for "
            "<strong>{{rent_period_text}}</strong>, with all rights reserved.</p>"
            "{{payer_share_block}}{{rent_breakdown_table}}{{utilities_bills_table}}"
            "{{oil_settlement_table}}{{oil_tank_balance_table}}{{signatures_block}}"
        )
    if template_key == "notice":
        if base == "el":
            return (
                "<p>Αξιότιμε/η <strong>{{salutation_accusative}}</strong>, σας κοινοποιούμε "
                "τα κοινόχρηστα περιόδου <strong>{{utilities_month_genitive}} {{year}}</strong> "
                "για το διαμέρισμα <strong>{{apartment_name}}</strong> "
                "(<strong>{{building_street}}</strong>):</p>"
                "<p><strong>Σύνοψη περιόδου:</strong> {{utilities_summary_line}}</p>"
                "{{payer_share_block}}{{utilities_bills_table}}"
                "{{oil_settlement_table}}{{oil_tank_balance_table}}"
            )
        return (
            "<p>Dear <strong>{{salutation_accusative}}</strong>, please find your common charges "
            "notice for <strong>{{utilities_month_genitive}} {{year}}</strong> for unit "
            "<strong>{{apartment_name}}</strong> (<strong>{{building_street}}</strong>):</p>"
            "<p><strong>Period summary:</strong> {{utilities_summary_line}}</p>"
            "{{payer_share_block}}{{utilities_bills_table}}"
            "{{oil_settlement_table}}{{oil_tank_balance_table}}"
        )
    raise ValueError(f"Unknown template_key {template_key!r}; expected 'receipt' or 'notice'")
