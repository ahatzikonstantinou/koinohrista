"""Bilingual (Greek/English) synonyms, text normalization, and value-pattern profiling.

Zero database, SQLAlchemy, FastAPI, or Pydantic dependencies.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Any

from app.importer._cell_parsers import clean_cell_value, parse_bool_cell, parse_date_cell, parse_decimal_cell
from app.importer.schema import IGNORED_LEGACY_SHEETS, META_SHEET_NAME

_SEPARATOR_RE = re.compile(r"[/\-_.,:;()\[\]&+]+")
_WHITESPACE_RE = re.compile(r"\s+")

_GENERIC_HEADER_RE = re.compile(
    r"^(?:col(?:umn)?\s*\d+|field\s*\d+|στήλη\s*\d+|στηλη\s*\d+|[a-zα-ω]|\d+)$",
    re.IGNORECASE,
)

_HELPER_EXACT_OR_SUBSTRINGS: tuple[str, ...] = (
    "helper",
    "βοηθητικ",
    "λεκτικο μηνα",
    "μηνας κειμενο",
    "1η του μηνα",
    "1η μηνος",
    "συμβατικο ενοικιο",
    "πρωτος μηνας ενοικιαστη",
    "κωδικος πληρωμης helper",
    "computed",
    "unnamed",
)

_SUMMARY_ROW_TOKENS: frozenset[str] = frozenset(
    {"συνολο", "σύνολο", "αθροισμα", "άθροισμα", "total", "grand total", "subtotal", "sum"}
)

_IGNORED_SHEET_SYNONYMS: frozenset[str] = frozenset(
    {
        *(s.lower() for s in IGNORED_LEGACY_SHEETS),
        META_SHEET_NAME.lower(),
        "sheet1",
        "sheet2",
        "helper",
        "helpers",
        "βοηθητικο",
        "βοηθητικα",
        "επισκοπηση",
        "οδηγιες χρησης",
        "οδηγιες",
        "αποδειξη",
        "πινακας κοινοχρηστων ευδοξου",
        "κουδουνια",
        "overview",
        "instructions",
        "readme",
        "help",
        "dashboard",
        "summary",
    }
)

_TOKEN_EXPANSIONS: dict[str, str] = {
    "ημνια": "ημερομηνια",
    "ημ": "ημερομηνια",
    "νια": "",
    "τμ": "τετραγωνικα",
    "αρ": "αριθμος",
    "αριθμ": "αριθμος",
    "χιλ": "χιλιοστα",
    "οδ": "οδος",
    "διαμ": "διαμερισμα",
    "dt": "date",
    "amt": "amount",
    "qty": "quantity",
    "desc": "description",
    "apt": "apartment",
    "bldg": "building",
    "yr": "year",
    "mo": "month",
    "pct": "percentage",
    "ref": "reference",
    "curr": "currency",
}


def normalize_text(value: Any) -> str:
    """Strip Greek accents, lowercase, normalize punctuation, and expand common abbreviations."""
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFD", text)
    no_marks = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    lowered = no_marks.lower().replace("€", " eur ").replace("%", " pct ")
    cleaned = _SEPARATOR_RE.sub(" ", lowered)
    tokens = [t for t in _WHITESPACE_RE.sub(" ", cleaned).strip().split(" ") if t]
    expanded: list[str] = []
    for i, tok in enumerate(tokens):
        if tok == "ημ" and i + 1 < len(tokens) and tokens[i + 1] == "νια":
            expanded.append("ημερομηνια")
            continue
        if tok == "νια" and i > 0 and tokens[i - 1] == "ημ":
            continue
        rep = _TOKEN_EXPANSIONS.get(tok, tok)
        if rep:
            expanded.append(rep)
    return " ".join(expanded)


def is_ignored_sheet_name(name: str) -> bool:
    """Return True if a sheet name matches legacy helper, instruction, or metadata sheets."""
    norm = normalize_text(name)
    if not norm:
        return True
    if name.strip().lower() == META_SHEET_NAME.lower():
        return True
    if norm in _IGNORED_SHEET_SYNONYMS:
        return True
    if norm.startswith(("sheet1", "sheet2", "helper", "βοηθητικ", "επισκοπηση", "οδηγιες", "πινακας κοινοχρηστων")):
        return True
    return False


def is_helper_header(header: str) -> bool:
    """Return True if a column header explicitly denotes a legacy Helper/derived column."""
    norm = normalize_text(header)
    if not norm:
        return False
    if norm in ("α α", "a a", "aa", "row", "#"):
        return True
    return any(tok in norm for tok in _HELPER_EXACT_OR_SUBSTRINGS)


def is_generic_header(header: str) -> bool:
    """Return True if a column header is blank or generic (`Col1`, `A`, `Στήλη 1`)."""
    stripped = header.strip()
    if not stripped:
        return True
    return bool(_GENERIC_HEADER_RE.match(stripped))


def is_summary_row_label(value: Any) -> bool:
    """Return True if a leading text cell indicates a spreadsheet totals/summary footer row."""
    norm = normalize_text(value)
    return norm in _SUMMARY_ROW_TOKENS


def score_label_similarity(candidate_raw: str, synonyms: Sequence[str]) -> float:
    """Compute a deterministic similarity score in [0.0, 1.0] against a list of synonyms."""
    cand_norm = normalize_text(candidate_raw)
    if not cand_norm:
        return 0.0
    cand_tokens = set(cand_norm.split())

    best = 0.0
    for syn in synonyms:
        syn_norm = normalize_text(syn)
        if not syn_norm:
            continue
        if cand_norm == syn_norm:
            return 1.0
        syn_tokens = set(syn_norm.split())
        if cand_tokens and cand_tokens == syn_tokens:
            best = max(best, 0.96)
            continue

        if len(syn_norm) >= 4 and syn_norm in cand_norm:
            cov = len(syn_norm) / max(len(cand_norm), 1)
            best = max(best, 0.78 + 0.16 * cov)
        elif len(cand_norm) >= 4 and cand_norm in syn_norm:
            cov = len(cand_norm) / max(len(syn_norm), 1)
            best = max(best, 0.74 + 0.16 * cov)

        if cand_tokens and syn_tokens:
            inter = len(cand_tokens & syn_tokens)
            if inter > 0:
                jaccard = inter / len(cand_tokens | syn_tokens)
                recall = inter / len(syn_tokens)
                best = max(best, 0.45 * jaccard + 0.42 * recall)

        seq_ratio = SequenceMatcher(None, cand_norm, syn_norm).ratio()
        if seq_ratio >= 0.72:
            best = max(best, 0.85 * seq_ratio)

    return min(1.0, round(best, 4))


# ---------------------------------------------------------------------------
# Bilingual (el / en) Sheet & Field Synonym Dictionaries
# ---------------------------------------------------------------------------

SHEET_SYNONYMS: dict[str, tuple[str, ...]] = {
    "buildings": (
        "κτήρια", "κτίρια", "κτήριο", "κτίριο", "πολυκατοικίες", "ακίνητα",
        "buildings", "building", "properties", "property", "portfolio",
    ),
    "apartments_owners": (
        "διαμερίσματα & ιδιοκτήτες", "διαμερίσματα", "ιδιοκτήτες", "οριζόντιες ιδιοκτησίες",
        "ιδιοκτησίες", "μονάδες", "apartments", "apartments owners",
        "units", "units owners", "owners", "flats",
    ),
    "allocation_shares": (
        "προφίλ κατανομής", "προφιλ κατανομης", "κατανομή", "μερίδια", "ποσοστά κατανομής",
        "allocation profiles", "allocation shares", "profiles", "shares", "weights",
    ),
    "leases": (
        "μισθωτήρια", "ενοικιαστές", "μισθώσεις", "συμβόλαια", "ιστορικό μισθωτηρίων",
        "leases", "tenants", "tenancies", "renters", "contracts",
    ),
    "expense_bills": (
        "λογαριασμοί", "λογαριασμοί κοινοχρήστων", "δαπάνες", "έξοδα", "κοινόχρηστα έξοδα",
        "τιμολόγια", "expenses", "expense bills", "bills", "utilities", "invoices",
        "common charges", "utility bills",
    ),
    "payments": (
        "πληρωμές", "πληρωμές ενοικιαστών", "πληρωμές πετρελαίου", "εισπράξεις",
        "καταβολές", "payments", "tenant payments", "oil payments", "collections",
        "transactions", "income", "payments received",
    ),
    "carryovers": (
        "μεταφορές υπολοίπων", "αποδείξεις", "υπόλοιπα", "μεταφορά υπολοίπου",
        "carryovers", "carryover", "balances", "receipt history", "brought forward",
    ),
    "oil": (
        "πετρέλαιο", "αγορές πετρελαίου", "υπόλοιπο πετρελαίου", "δεξαμενή",
        "θέρμανση πετρελαίου", "oil", "heating oil", "oil purchases", "oil tank",
        "oil balance", "fuel",
    ),
}

FIELD_SYNONYMS: dict[str, dict[str, tuple[str, ...]]] = {
    "buildings": {
        "name": ("όνομα κτηρίου", "όνομα", "κτήριο", "κτίριο", "building name", "name", "building", "property name"),
        "address": ("οδός", "διεύθυνση", "οδός κτηρίου", "address", "street", "street address"),
        "city": ("πόλη", "περιοχή", "city", "town"),
        "country_code": ("χώρα", "κωδικός χώρας", "country", "country code"),
        "base_currency": ("βασικό νόμισμα", "νόμισμα", "currency", "base currency"),
        "billing_model": ("μοντέλο χρέωσης", "σύστημα χρέωσης", "billing model"),
        "rent_period_type": ("τύπος περιόδου ενοικίου", "περίοδος ενοικίου", "rent period", "rent period type"),
        "includes_utilities": ("περιλαμβάνει κοινόχρηστα", "κοινόχρηστα", "includes utilities"),
        "has_oil_tank": ("δεξαμενή πετρελαίου", "έχει δεξαμενή", "has oil tank", "oil tank"),
        "initial_reserve_fund": ("αρχικό αποθεματικό", "αποθεματικό", "reserve fund", "initial reserve fund"),
        "oil_tank_length_cm": ("μήκος δεξαμενής", "μήκος", "tank length", "length cm"),
        "oil_tank_width_cm": ("πλάτος δεξαμενής", "πλάτος", "tank width", "width cm"),
        "oil_tank_height_cm": ("ύψος δεξαμενής", "ύψος", "tank height", "height cm"),
        "oil_cm_to_liters": ("συντελεστής", "λίτρα ανά cm", "cm to liters", "liters per cm"),
        "beneficiary_name": ("δικαιούχος", "διαχειριστής", "beneficiary", "beneficiary name"),
        "iban_masked": ("iban", "iban masked", "τραπεζικός λογαριασμός"),
        "is_active": ("ενεργό", "κατάσταση", "active", "is active"),
        "public_uuid": ("uuid κτηρίου", "uuid", "building uuid"),
    },
    "apartments_owners": {
        "building_address": ("οδός κτηρίου", "οδός", "κτήριο", "διεύθυνση", "building", "building address", "street"),
        "name": ("διαμέρισμα", "ιδιοκτησία", "μονάδα", "apartment", "unit", "flat", "apartment name"),
        "floor": ("όροφος", "floor", "level"),
        "sqm": ("τ.μ.", "τετραγωνικά", "εμβαδόν", "sqm", "area", "sq m", "size"),
        "unit_mode": ("τύπος μονάδας", "χρήση", "unit mode", "usage mode"),
        "occupant_count": ("ένοικοι", "άτομα", "ένοικοι άτομα", "occupants", "occupant count", "residents"),
        "str_night_cap": ("όριο διανυκτερεύσεων", "όριο str", "str night cap", "night cap"),
        "str_license_number": ("αριθμός μητρώου αμα", "αμα", "str license", "license number"),
        "ical_import_url": ("ical url", "ical", "calendar url"),
        "property_identifiers": ("κωδικοί ακινήτου", "καεκ", "ατακ", "property identifiers"),
        "is_active": ("ενεργό διαμέρισμα", "διαμέρισμα ενεργό", "apartment active", "unit active"),
        "public_uuid": ("uuid διαμερίσματος", "unit uuid", "apartment uuid"),
        "owner_name": ("ιδιοκτήτης", "όνομα ιδιοκτήτη", "owner", "owner name", "landlord"),
        "ownership_share_pct": ("ποσοστό κυριότητας", "ποσοστό ιδιοκτησίας", "ownership share", "share pct", "ownership pct"),
        "ownership_type": ("τύπος κυριότητας", "κυριότητα", "ownership type"),
        "valid_from": ("ισχύς από", "από", "valid from"),
        "valid_to": ("ισχύς έως", "έως", "valid to"),
        "acquisition_reason": ("αιτία κτήσης", "acquisition reason"),
        "deed_reference": ("αρ συμβολαίου", "συμβόλαιο", "deed", "deed reference"),
        "preferred_currency": ("προτιμώμενο νόμισμα", "νόμισμα ιδιοκτήτη", "preferred currency"),
        "payout_iban_masked": ("iban πληρωμής", "iban ιδιοκτήτη", "iban", "payout iban"),
        "owner_is_active": ("ενεργός ιδιοκτήτης", "owner active"),
        "owner_public_uuid": ("uuid ιδιοκτήτη", "owner uuid"),
    },
    "allocation_shares": {
        "building_address": ("οδός κτηρίου", "οδός", "κτήριο", "building", "building address", "street"),
        "profile_name": ("όνομα προφίλ", "προφίλ", "προφίλ κατανομής", "profile", "profile name"),
        "profile_code": ("κωδικός προφίλ", "κωδικός", "profile code", "code"),
        "allocation_method": ("μέθοδος κατανομής", "μέθοδος", "allocation method", "method"),
        "closed_unit_owner_pct": ("κλειστών διαμερισμάτων", "ποσοστό κλειστών", "closed unit pct", "closed pct"),
        "is_default": ("προεπιλογή", "default", "is default"),
        "apartment_name": ("διαμέρισμα", "μονάδα", "apartment", "unit", "flat"),
        "share_value": ("τιμή μεριδίου", "μερίδιο", "ποσοστό", "ώρες", "share", "share value", "weight"),
        "profile_public_uuid": ("uuid προφίλ", "profile uuid"),
        "default_collection_mode": ("προεπιλεγμένος τρόπος είσπραξης", "τρόπος είσπραξης", "default collection mode", "collection mode"),
        "submeter_uuid": ("uuid υπομετρητή", "submeter uuid", "meter uuid"),
        "submeter_label": ("ετικέτα υπομετρητή", "κωδικός μετρητή", "submeter label", "meter label"),
        "initial_reading": ("αρχική ένδειξη", "initial reading", "baseline reading"),
    },
    "leases": {
        "building_address": ("οδός κτηρίου", "οδός", "κτήριο", "building", "building address", "street"),
        "apartment_name": ("διαμέρισμα", "μονάδα", "ιδιοκτησία", "apartment", "unit", "flat"),
        "tenant_name": ("ένοικος", "ενοικιαστής", "μισθωτής", "ονοματεπώνυμο", "tenant", "tenant name", "renter", "lessee"),
        "start_date": ("ημερομηνία έναρξης", "έναρξη", "από", "ημ νία έναρξης", "start date", "move in", "lease start", "from"),
        "end_date": ("ημερομηνία λήξης", "λήξη", "έως", "αποχώρηση", "end date", "move out", "lease end", "until"),
        "monthly_rent": ("μηνιαίο ενοίκιο", "ενοίκιο", "μίσθωμα", "rent", "monthly rent"),
        "currency": ("νόμισμα", "currency"),
        "opening_balance": ("αρχικό υπόλοιπο", "προηγούμενο υπόλοιπο", "opening balance"),
        "deposit_amount": ("εγγύηση", "deposit", "security deposit"),
        "salutation_gender": ("προσφώνηση", "φύλο", "γένος", "gender", "salutation"),
        "extra_doorbell_name": ("επιπλέον κουδούνι", "δεύτερο κουδούνι", "κουδούνι", "doorbell", "extra doorbell"),
        "is_owner_occupied": ("ιδιοκατοίκηση", "ιδιόχρηση", "owner occupied"),
        "is_active": ("ενεργό", "κατάσταση", "active", "status", "is active"),
        "notes": ("σημειώσεις", "παρατηρήσεις", "notes", "comments"),
        "public_uuid": ("uuid μισθωτηρίου", "uuid", "lease uuid"),
    },
    "expense_bills": {
        "building_address": ("οδός κτηρίου", "οδός", "κτήριο", "διεύθυνση", "building", "building address", "street"),
        "apartment_name": ("διαμέρισμα ειδική", "διαμέρισμα", "ειδική χρέωση", "apartment", "unit"),
        "title": ("τίτλος δαπάνης", "περιγραφή", "τίτλος", "αιτιολογία", "δαπάνη", "έξοδο", "title", "description", "expense", "item", "bill"),
        "category": ("κατηγορία", "τύπος", "είδος", "category", "type", "bill type"),
        "billing_year": ("έτος χρέωσης", "έτος", "χρονιά", "billing year", "year"),
        "billing_month": ("μήνας χρέωσης", "μήνας", "billing month", "month"),
        "allocation_profile_name": ("προφίλ κατανομής", "προφίλ", "allocation profile", "profile"),
        "payer_responsibility": ("υπόχρεος", "βαρύνει", "payer responsibility", "responsible"),
        "include_in_monthly_sheet": ("στον μηνιαίο πίνακα", "συμπερίληψη", "include in sheet"),
        "track_settlement": ("παρακολούθηση εξόφλησης", "εξόφληση", "track settlement"),
        "bill_date": ("ημερομηνία λογαριασμού", "ημερομηνία", "ημ νία", "bill date", "invoice date", "date"),
        "due_date": ("λήξη πληρωμής", "ημερομηνία λήξης", "due date"),
        "reminder_start_date": ("έναρξη υπενθύμισης", "υπενθύμιση", "reminder date"),
        "provider_name": ("πάροχος", "προμηθευτής", "εταιρεία", "provider", "vendor", "supplier"),
        "provider_paid_date": ("ημερομηνία πληρωμής παρόχου", "εξοφλήθηκε στις", "paid date"),
        "currency_original": ("νόμισμα πρωτότυπο", "νόμισμα", "currency", "original currency"),
        "amount_original": ("ποσό πρωτότυπο", "original amount"),
        "exchange_rate_to_base": ("ισοτιμία", "exchange rate", "fx rate"),
        "base_currency": ("βασικό νόμισμα", "base currency"),
        "amount_base": ("ποσό βάσης", "ποσό", "αξία", "κόστος", "σύνολο", "amount", "total", "cost", "value"),
        "notes": ("σημειώσεις", "παρατηρήσεις", "notes", "comments"),
        "public_uuid": ("uuid λογαριασμού", "uuid", "bill uuid"),
        "collection_mode": ("τρόπος είσπραξης", "καθεστώς είσπραξης", "collection mode", "billing mode"),
        "origin_type": ("προέλευση δαπάνης", "προέλευση", "πηγή", "origin type", "origin", "source"),
        "status": ("κατάσταση δαπάνης", "κατάσταση", "expense status", "status"),
        "silo": ("τομέας", "silo"),
        "beneficiary_type": ("τύπος δικαιούχου", "beneficiary type"),
        "beneficiary_unit_owner_uuid": ("uuid δικαιούχου ιδιοκτήτη", "beneficiary owner uuid"),
        "allocation_profile_uuid": ("uuid προφίλ", "profile uuid"),
        "apartment_uuid": ("uuid διαμερίσματος", "apartment uuid", "unit uuid"),
    },
    "payments": {
        "building_address": ("οδός κτηρίου", "οδός", "κτήριο", "διεύθυνση", "building", "building address", "street"),
        "apartment_name": ("διαμέρισμα", "μονάδα", "apartment", "unit", "flat"),
        "payment_date": ("ημερομηνία πληρωμής", "ημερομηνία είσπραξης", "ημερομηνία", "payment date", "paid date", "date"),
        "amount_base": ("ποσό βάσης", "ποσό πληρωμής", "ποσό", "είσπραξη", "amount", "paid amount", "payment amount", "total"),
        "rent_payment_date": ("ενοίκιο ημερομηνία", "ημερομηνία ενοικίου", "ημερομηνία πληρωμής ενοικίου", "rent date", "rent payment date", "rent paid date"),
        "rent_amount": ("ενοίκιο ποσό", "ποσό ενοικίου", "πληρωμή ενοικίου", "rent amount", "rent paid", "rent payment"),
        "utilities_payment_date": ("κοινόχρηστα ημερομηνία", "ημερομηνία κοινοχρήστων", "ημερομηνία πληρωμής κοινοχρήστων", "utilities date", "common charges date", "utilities payment date"),
        "utilities_amount": ("κοινόχρηστα ποσό", "ποσό κοινοχρήστων", "πληρωμή κοινοχρήστων", "utilities amount", "common charges amount", "utilities paid"),
        "payer_name": ("πληρωτής", "ένοικος", "ονοματεπώνυμο", "payer", "payer name", "tenant"),
        "payer_type": ("τύπος πληρωτή", "payer type"),
        "payment_method": ("τρόπος πληρωμής", "μέθοδος", "payment method", "method"),
        "target_type": ("στόχος κατανομής", "τύπος πληρωμής", "τύπος", "αιτιολογία", "target", "target type", "allocation target"),
        "billing_year": ("έτος χρέωσης", "έτος", "billing year", "year"),
        "billing_month": ("μήνας χρέωσης", "μήνας", "billing month", "month"),
        "reference_purchase_date": ("ημερομηνία αναφοράς αγοράς", "ημερομηνία αγοράς", "αγορά που αφορά", "purchase date", "reference purchase date"),
        "currency_original": ("νόμισμα πρωτότυπο", "νόμισμα", "currency", "original currency"),
        "amount_original": ("ποσό πρωτότυπο", "original amount"),
        "exchange_rate_to_base": ("ισοτιμία", "exchange rate"),
        "base_currency": ("βασικό νόμισμα", "base currency"),
        "withholding_tax_amount": ("παρακράτηση φόρου", "φόρος", "withholding tax"),
        "verification_status": ("κατάσταση επαλήθευσης", "επαλήθευση", "verification status"),
        "reference_code": ("κωδικός αναφοράς", "αριθμός συναλλαγής", "reference code", "reference"),
        "receipt_printed": ("εκτυπώθηκε απόδειξη", "απόδειξη", "receipt printed"),
        "notes": ("σημειώσεις", "παρατηρήσεις", "notes", "comments"),
        "public_uuid": ("uuid πληρωμής", "uuid", "payment uuid"),
        "allocation_target_uuid": ("uuid στόχου", "target uuid"),
        "expense_allocation_uuid": ("uuid επιμερισμού δαπάνης", "expense allocation uuid"),
        "beneficiary_type": ("τύπος δικαιούχου", "beneficiary type"),
        "beneficiary_unit_owner_uuid": ("uuid δικαιούχου ιδιοκτήτη", "beneficiary owner uuid"),
    },
    "carryovers": {
        "building_address": ("οδός κτηρίου", "οδός", "κτήριο", "building", "building address", "street"),
        "apartment_name": ("διαμέρισμα", "μονάδα", "apartment", "unit", "flat"),
        "billing_year": ("έτος χρέωσης", "έτος ενοικίου", "έτος", "billing year", "year"),
        "billing_month": ("μήνας χρέωσης", "μήνας ενοικίου", "μήνας", "billing month", "month"),
        "tenant_name": ("ένοικος", "ενοικιαστής", "tenant", "tenant name"),
        "carryover_balance": ("μεταφερόμενο υπόλοιπο", "υπόλοιπο μεταφοράς", "υπόλοιπο", "carryover", "carryover balance", "balance"),
        "issued_date": ("ημερομηνία έκδοσης", "ημερομηνία", "issued date", "date"),
        "notes": ("σημειώσεις", "παρατηρήσεις", "notes"),
        "public_uuid": ("uuid μεταφοράς", "uuid", "carryover uuid"),
    },
    "oil": {
        "record_type": ("τύπος εγγραφής", "είδος", "record type"),
        "building_address": ("οδός κτηρίου", "οδός", "κτήριο", "building", "building address", "street"),
        "measured_at": ("ημερομηνία ώρα", "ημερομηνία μέτρησης", "ημερομηνία αγοράς", "ημερομηνία", "date", "datetime", "measured at", "purchase date"),
        "liters": ("λίτρα", "ποσότητα", "liters", "litres", "volume", "qty"),
        "price_per_liter": ("τιμή λίτρο", "τιμή ανά λίτρο", "τιμή μονάδας", "price per liter", "unit price"),
        "total_cost": ("συνολικό κόστος αξία", "συνολικό κόστος", "αξία", "κόστος", "ποσό", "total cost", "estimated value", "amount", "value"),
        "level_cm": ("στάθμη cm", "στάθμη", "εκατοστά", "ύψος", "level cm", "level", "height cm"),
        "measurement_type": ("τύπος μέτρησης", "measurement type"),
        "supplier_name": ("προμηθευτής", "εταιρεία", "supplier", "vendor"),
        "invoice_number": ("αρ παραστατικού", "παραστατικό", "τιμολόγιο", "invoice", "invoice number"),
        "billing_year": ("έτος χρέωσης", "έτος", "year", "billing year"),
        "billing_month": ("μήνας χρέωσης", "μήνας", "month", "billing month"),
        "remaining_liters": ("υπόλοιπο λίτρα", "remaining liters"),
        "provider_paid_date": ("ημερομηνία πληρωμής παρόχου", "ημερομηνία εξόφλησης παρόχου", "provider paid date"),
        "apartment_name": ("διαμέρισμα", "μονάδα", "apartment", "unit"),
        "tenant_name": ("ένοικος", "ενοικιαστής", "tenant", "tenant name"),
        "reference_purchase_date": ("ημερομηνία αναφοράς αγοράς", "αγορά αναφοράς", "αγορά", "reference purchase date"),
        "settled_date": ("ημερομηνία εξόφλησης", "settled date", "paid date"),
        "notes": ("σημειώσεις", "notes"),
        "public_uuid": ("uuid εγγραφής", "uuid"),
    },
}

# Generic subheaders that naturally inherit a grouped parent header above them
GENERIC_SUBHEADERS: frozenset[str] = frozenset(
    {
        "ημερομηνια", "ημ", "ποσο", "αξια", "ονομα", "iban", "ποσοστο", "τιμη",
        "κατάσταση", "κατασταση", "ενεργο", "date", "amount", "value", "name",
        "pct", "percentage", "price", "status", "active", "from", "to", "απο", "εως",
    }
)


# ---------------------------------------------------------------------------
# Value-Pattern & Type Inference Profiler
# ---------------------------------------------------------------------------

_DATE_STR_RE = re.compile(r"^\s*(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4})\s*$")
_CURRENCY_HINT_RE = re.compile(r"[€$£]|(?:EUR|USD|GBP)", re.IGNORECASE)
_COMMA_DEC_RE = re.compile(r"^-?\s*\d{1,3}(?:\.\d{3})*,\d{1,4}\s*[€$£%]?\s*$")
_ISO_CURRENCY_RE = re.compile(r"^(EUR|USD|GBP|CHF|PLN|RON|BGN|TRY)$", re.IGNORECASE)
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
_IBAN_RE = re.compile(r"^[A-Z]{2}\d{2}[\s*A-Z0-9]{8,}$", re.IGNORECASE)
_APARTMENT_RE = re.compile(
    r"^(?:ισογειο|ημιοροφος|υπογειο|δωμα|ρετιρε|γκαρσονιερα|γκαραζ(?:\s*\d+)?|"
    r"καταστημα(?:\s*\d+)?|αποθηκη(?:\s*\d+)?|"
    r"[1-9]\d*(?:ος|ο|η)(?:\s+(?:εσωτερικο|εξωτερικο|δεξια|αριστερα|α|β|γ|δ))?|"
    r"(?:apt|apartment|unit|flat|suite)\s*[-#]?\s*[a-z0-9]+|[a-zα-ω]\s*\d+|"
    r"\d+(?:st|nd|rd|th)(?:\s*(?:floor|front|back))?)(?:\s*\((?:κλειστο|closed)\))?$",
    re.IGNORECASE,
)
_ADDRESS_RE = re.compile(r"^.{3,40}\s+\d{1,4}[a-zα-ω]?$", re.IGNORECASE)

_MONTH_NAME_TOKENS: frozenset[str] = frozenset(
    {
        "ιανουαριος", "ιανουαριου", "ιανουαριο", "ιαν",
        "φεβρουαριος", "φεβρουαριου", "φεβρουαριο", "φεβ",
        "μαρτιος", "μαρτιου", "μαρτιο", "μαρ",
        "απριλιος", "απριλιου", "απριλιο", "απρ",
        "μαιος", "μαιου", "μαιο", "μαι",
        "ιουνιος", "ιουνιου", "ιουνιο", "ιουν",
        "ιουλιος", "ιουλιου", "ιουλιο", "ιουλ",
        "αυγουστος", "αυγουστου", "αυγουστο", "αυγ",
        "σεπτεμβριος", "σεπτεμβριου", "σεπτεμβριο", "σεπ",
        "οκτωβριος", "οκτωβριου", "οκτωβριο", "οκτ",
        "νοεμβριος", "νοεμβριου", "νοεμβριο", "νοε",
        "δεκεμβριος", "δεκεμβριου", "δεκεμβριο", "δεκ",
        "january", "jan", "february", "feb", "march", "mar", "april", "apr",
        "may", "june", "jun", "july", "jul", "august", "aug",
        "september", "sep", "sept", "october", "oct", "november", "nov", "december", "dec",
    }
)

_OCCUPANCY_AK_TOKENS: frozenset[str] = frozenset(
    {"α", "κ", "ανοιχτο", "κλειστο", "open", "closed"}
)
_BILL_CATEGORY_TOKENS: frozenset[str] = frozenset(
    {"γενικο", "πετρελαιου", "πετρελαιο", "θερμανση", "θερμανσης", "ανελκυστηρας", "ασανσερ", "general", "heating", "oil", "elevator"}
)
_OIL_TYPE_TOKENS: frozenset[str] = frozenset({"αγορα", "μετρηση", "purchase", "measurement"})
_PAYMENT_TARGET_TOKENS: frozenset[str] = frozenset(
    {"ενοικιο", "κοινοχρηστα", "πετρελαιο", "προκαταβολη", "πληρωμη", "rent", "utilities", "common_charge_assessment", "oil", "oil_buy_in", "reserve_fund", "specific_bill"}
)
_PAYMENT_METHOD_TOKENS: frozenset[str] = frozenset(
    {"bank_transfer", "cash", "card", "iris", "check", "μετρητα", "τραπεζα", "καταθεση", "καρτα"}
)
_PAYER_TYPE_TOKENS: frozenset[str] = frozenset({"tenant", "co_tenant", "owner", "third_party", "ενοικιαστης", "ιδιοκτητης"})
_EXPENSE_KEYWORD_TOKENS: frozenset[str] = frozenset(
    {"δεη", "ευδαπ", "καθαριοτητα", "συντηρηση", "καυστηρα", "ασανσερ", "ανελκυστηρας", "εναντι", "εκκαθαριστικος", "κοινοχρηστα", "electricity", "water", "cleaning", "maintenance", "repair", "insurance", "heating", "gas", "elevator"}
)


@dataclass(frozen=True, slots=True)
class ColumnProfile:
    """Empirical type and pattern distribution observed in a worksheet column."""

    non_empty_count: int
    date_ratio: float
    year_ratio: float
    month_ratio: float
    currency_money_ratio: float
    decimal_ratio: float
    int_ratio: float
    bool_ratio: float
    occupancy_ak_ratio: float
    bill_category_ratio: float
    oil_type_ratio: float
    payment_target_ratio: float
    payment_method_ratio: float
    payer_type_ratio: float
    apartment_name_ratio: float
    address_ratio: float
    iban_ratio: float
    currency_code_ratio: float
    uuid_ratio: float
    expense_text_ratio: float
    free_text_ratio: float


def infer_column_profile(values: Sequence[Any]) -> ColumnProfile:
    """Analyze up to 50 non-empty cell values to infer column semantic type."""
    samples = [clean_cell_value(v) for v in values]
    non_empty = [v for v in samples if v is not None][:50]
    n = len(non_empty)
    if n == 0:
        return ColumnProfile(0, *(0.0,) * 20)

    counts = {
        "date": 0, "year": 0, "month": 0, "money": 0, "dec": 0, "int": 0,
        "bool": 0, "ak": 0, "bill_cat": 0, "oil_type": 0, "pmt_target": 0,
        "pmt_method": 0, "payer_type": 0, "apt": 0, "addr": 0, "iban": 0,
        "curr": 0, "uuid": 0, "exp_txt": 0, "text": 0,
    }

    for val in non_empty:
        if isinstance(val, bool):
            counts["bool"] += 1
            continue
        if isinstance(val, (date, datetime)):
            counts["date"] += 1
            continue
        if isinstance(val, (int, float, Decimal)):
            dec = Decimal(str(val))
            counts["dec"] += 1
            if dec == dec.to_integral_value():
                iv = int(dec)
                counts["int"] += 1
                if 1990 <= iv <= 2100:
                    counts["year"] += 1
                if 1 <= iv <= 12:
                    counts["month"] += 1
            else:
                counts["money"] += 1
            continue

        s = str(val).strip()
        norm = normalize_text(s)

        if _DATE_STR_RE.match(s):
            try:
                parse_date_cell(s)
                counts["date"] += 1
                continue
            except ValueError:
                pass

        if _UUID_RE.match(s):
            counts["uuid"] += 1
            continue
        if _IBAN_RE.match(s):
            counts["iban"] += 1
            continue
        if _ISO_CURRENCY_RE.match(s):
            counts["curr"] += 1
            continue

        if _CURRENCY_HINT_RE.search(s) or _COMMA_DEC_RE.match(s):
            try:
                parse_decimal_cell(s)
                counts["money"] += 1
                counts["dec"] += 1
                continue
            except ValueError:
                pass

        # Numeric string without currency hint
        try:
            dec = parse_decimal_cell(s)
            if dec is not None:
                counts["dec"] += 1
                if dec == dec.to_integral_value():
                    iv = int(dec)
                    counts["int"] += 1
                    if 1990 <= iv <= 2100:
                        counts["year"] += 1
                    if 1 <= iv <= 12:
                        counts["month"] += 1
                else:
                    counts["money"] += 1
                continue
        except ValueError:
            pass

        # Explicit text tokens
        if norm in _OCCUPANCY_AK_TOKENS:
            counts["ak"] += 1
        if norm in _BILL_CATEGORY_TOKENS:
            counts["bill_cat"] += 1
        if norm in _OIL_TYPE_TOKENS:
            counts["oil_type"] += 1
        if norm in _PAYMENT_TARGET_TOKENS:
            counts["pmt_target"] += 1
        if norm in _PAYMENT_METHOD_TOKENS:
            counts["pmt_method"] += 1
        if norm in _PAYER_TYPE_TOKENS:
            counts["payer_type"] += 1
        if norm in _MONTH_NAME_TOKENS:
            counts["month"] += 1
        if _APARTMENT_RE.match(norm):
            counts["apt"] += 1
        if _ADDRESS_RE.match(norm):
            counts["addr"] += 1
        if any(tok in _EXPENSE_KEYWORD_TOKENS for tok in norm.split()):
            counts["exp_txt"] += 1

        try:
            b_val = parse_bool_cell(s)
            if b_val is not None and s not in ("0", "1"):
                counts["bool"] += 1
                continue
        except ValueError:
            pass

        counts["text"] += 1

    return ColumnProfile(
        non_empty_count=n,
        date_ratio=counts["date"] / n,
        year_ratio=counts["year"] / n,
        month_ratio=counts["month"] / n,
        currency_money_ratio=counts["money"] / n,
        decimal_ratio=counts["dec"] / n,
        int_ratio=counts["int"] / n,
        bool_ratio=counts["bool"] / n,
        occupancy_ak_ratio=counts["ak"] / n,
        bill_category_ratio=counts["bill_cat"] / n,
        oil_type_ratio=counts["oil_type"] / n,
        payment_target_ratio=counts["pmt_target"] / n,
        payment_method_ratio=counts["pmt_method"] / n,
        payer_type_ratio=counts["payer_type"] / n,
        apartment_name_ratio=counts["apt"] / n,
        address_ratio=counts["addr"] / n,
        iban_ratio=counts["iban"] / n,
        currency_code_ratio=counts["curr"] / n,
        uuid_ratio=counts["uuid"] / n,
        expense_text_ratio=counts["exp_txt"] / n,
        free_text_ratio=counts["text"] / n,
    )


def score_profile_compatibility(target_field: str, prof: ColumnProfile) -> float:
    """Return compatibility score in [0.0, 1.0] between a canonical field and observed column values."""
    if prof.non_empty_count == 0:
        return 0.1

    if target_field in (
        "bill_date", "due_date", "reminder_start_date", "provider_paid_date",
        "payment_date", "rent_payment_date", "utilities_payment_date",
        "reference_purchase_date", "start_date", "end_date", "valid_from",
        "valid_to", "issued_date", "settled_date", "measured_at",
    ):
        if prof.date_ratio >= 0.5:
            return 0.75 + 0.25 * prof.date_ratio
        return 0.05 if (prof.decimal_ratio > 0.5 or prof.free_text_ratio > 0.7) else 0.25

    if target_field == "billing_year":
        if prof.year_ratio >= 0.6:
            return 0.8 + 0.2 * prof.year_ratio
        return 0.05 if (prof.date_ratio > 0.3 or prof.currency_money_ratio > 0.3) else 0.15

    if target_field == "billing_month":
        if prof.month_ratio >= 0.6 and prof.year_ratio < 0.2:
            return 0.8 + 0.2 * prof.month_ratio
        return 0.05 if (prof.year_ratio > 0.5 or prof.currency_money_ratio > 0.3) else 0.15

    if target_field in (
        "amount_base", "amount_original", "rent_amount", "utilities_amount",
        "monthly_rent", "opening_balance", "deposit_amount", "carryover_balance",
        "total_cost", "initial_reserve_fund", "withholding_tax_amount",
    ):
        if prof.currency_money_ratio >= 0.5:
            return 0.8 + 0.2 * prof.currency_money_ratio
        if prof.decimal_ratio >= 0.6 and prof.year_ratio < 0.4 and prof.month_ratio < 0.5:
            return 0.65 + 0.2 * prof.decimal_ratio
        return 0.05 if (prof.date_ratio > 0.4 or prof.free_text_ratio > 0.7) else 0.2

    if target_field in (
        "sqm", "share_value",
        "ownership_share_pct", "closed_unit_owner_pct", "liters", "price_per_liter",
        "level_cm", "remaining_liters", "oil_tank_length_cm", "oil_tank_width_cm",
        "oil_tank_height_cm", "oil_cm_to_liters", "exchange_rate_to_base",
    ):
        if prof.decimal_ratio >= 0.6 and prof.year_ratio < 0.3:
            return 0.7 + 0.25 * prof.decimal_ratio
        return 0.1

    if target_field in ("occupant_count", "str_night_cap"):
        return 0.75 if prof.int_ratio >= 0.7 else 0.1

    if target_field in (
        "includes_utilities", "has_oil_tank", "is_default", "is_owner_occupied",
        "include_in_monthly_sheet", "track_settlement", "receipt_printed", "owner_is_active",
    ):
        return 0.85 if prof.bool_ratio >= 0.5 else 0.15

    if target_field == "is_active":
        if prof.occupancy_ak_ratio >= 0.5:
            return 0.90
        return 0.85 if prof.bool_ratio >= 0.5 else 0.2

    if target_field == "category":
        if prof.bill_category_ratio >= 0.4:
            return 0.95
        return 0.45 if prof.free_text_ratio >= 0.6 else 0.1

    if target_field == "record_type":
        return 0.95 if prof.oil_type_ratio >= 0.4 else 0.15

    if target_field == "target_type":
        return 0.95 if prof.payment_target_ratio >= 0.4 else 0.25

    if target_field == "payment_method":
        return 0.95 if prof.payment_method_ratio >= 0.4 else 0.25

    if target_field == "payer_type":
        return 0.95 if prof.payer_type_ratio >= 0.4 else 0.25

    if target_field in ("apartment_name", "name"):
        if prof.apartment_name_ratio >= 0.4:
            return 0.8 + 0.2 * prof.apartment_name_ratio
        return 0.45 if prof.free_text_ratio >= 0.6 else 0.1

    if target_field in ("building_address", "address"):
        if prof.address_ratio >= 0.4:
            return 0.8 + 0.2 * prof.address_ratio
        return 0.4 if prof.free_text_ratio >= 0.6 else 0.1

    if target_field in ("iban_masked", "payout_iban_masked"):
        return 0.95 if prof.iban_ratio >= 0.4 else 0.1

    if target_field in ("base_currency", "currency_original", "currency", "preferred_currency"):
        return 0.95 if prof.currency_code_ratio >= 0.5 else 0.15

    if target_field in (
        "public_uuid", "owner_public_uuid", "profile_public_uuid",
        "allocation_target_uuid", "expense_allocation_uuid",
        "beneficiary_unit_owner_uuid", "allocation_profile_uuid",
        "apartment_uuid", "submeter_uuid",
    ):
        return 0.98 if prof.uuid_ratio >= 0.5 else 0.1

    if target_field in ("collection_mode", "default_collection_mode", "origin_type", "beneficiary_type", "silo", "status"):
        return 0.65 if (prof.free_text_ratio >= 0.6 and prof.decimal_ratio < 0.3) else 0.15

    if target_field == "title":
        if prof.expense_text_ratio >= 0.2:
            return 0.88
        return 0.65 if (prof.free_text_ratio >= 0.7 and prof.apartment_name_ratio < 0.4 and prof.bill_category_ratio < 0.4) else 0.15

    if target_field in ("tenant_name", "owner_name", "payer_name", "provider_name", "supplier_name", "beneficiary_name"):
        if prof.free_text_ratio >= 0.7 and prof.apartment_name_ratio < 0.4 and prof.bill_category_ratio < 0.4:
            return 0.65
        return 0.15

    return 0.45 if prof.free_text_ratio >= 0.5 else 0.2
