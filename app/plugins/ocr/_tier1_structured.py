"""Shared Tier 1 normalization, provider inference, and JSON/XML bill extractors.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import json
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from app.ingestion.file_guards import FileGuardResult
from app.ingestion.validators import validate_extracted_bill, validate_rf_reference
from app.plugins.ocr.interfaces import (
    ExtractedBillData,
    OcrExtractionFailedError,
    OcrExtractionResult,
    OcrValidationWarning,
    ParserTier,
)

XML_FORBIDDEN_DECL_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2}|\d{1,2}[./-]\d{1,2}[./-]\d{4})\b")
AMOUNT_VAL_RE = re.compile(
    r"(?:(€|EUR|USD|GBP|\$|£)\s*)?"
    r"(-?\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{1,2})|-?\d+(?:[.,]\d{1,2})?)"
    r"(?:\s*(€|EUR|EURO|USD|GBP|\$|£))?",
    re.IGNORECASE,
)

CURRENCY_SYMBOL_MAP: dict[str, str] = {
    "€": "EUR",
    "EUR": "EUR",
    "EURO": "EUR",
    "$": "USD",
    "USD": "USD",
    "£": "GBP",
    "GBP": "GBP",
}

_PROVIDER_RULES: tuple[tuple[re.Pattern[str], str, str, str], ...] = (
    (re.compile(r"(?:\bΔΕΗ\b|Δ\.Ε\.Η\.|ΔΗΜΟΣΙΑ\s+ΕΠΙΧΕΙΡΗΣΗ\s+ΗΛΕΚΤΡΙΣΜΟΥ|DEI\.GR|MYDEI|\bDEI\b|\bPPC\b)"), "ΔΕΗ", "gr_dei", "electricity"),
    (re.compile(r"(?:\bΕΥΔΑΠ\b|Ε\.Υ\.Δ\.Α\.Π\.|ΕΤΑΙΡΕΙΑ\s+ΥΔΡΕΥΣΗΣ|EYDAP)"), "ΕΥΔΑΠ", "gr_eydap", "water"),
    (re.compile(r"(?:\bΕΥΑΘ\b|Ε\.Υ\.Α\.Θ\.|EYATH)"), "ΕΥΑΘ", "gr_eyath", "water"),
    (re.compile(r"(?:ΦΥΣΙΚΟ\s+ΑΕΡΙΟ|FYSIKOAERIO|NATURAL\s+GAS)"), "Φυσικό Αέριο", "gr_gas", "natural_gas"),
    (re.compile(r"(?:\bPROTERGIA\b|ΠΡΟΤΕΡΓΙΑ)"), "Protergia", "gr_protergia", "electricity"),
    (re.compile(r"(?:\bΗΡΩΝ\b|\bHERON\b)"), "ΗΡΩΝ", "gr_heron", "electricity"),
    (re.compile(r"(?:\bELPEDISON\b)"), "Elpedison", "gr_elpedison", "electricity"),
    (re.compile(r"(?:\bZENITH\b|ΖΕΝΙΘ)"), "Zenith", "gr_zenith", "electricity"),
    (re.compile(r"(?:\bCOSMOTE\b|\bΟΤΕ\b|\bOTE\b)"), "Cosmote", "gr_cosmote", "internet"),
    (re.compile(r"(?:\bVODAFONE\b)"), "Vodafone", "gr_vodafone", "internet"),
)

_CATEGORY_HINTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:ΗΛΕΚΤΡΙΚ|ΡΕΥΜΑ|ELECTRIC|KWH)"), "electricity"),
    (re.compile(r"(?:ΥΔΡΕΥΣ|ΑΠΟΧΕΤΕΥΣ|ΥΔΡΟΜΕΤΡ|WATER)"), "water"),
    (re.compile(r"(?:ΦΥΣΙΚΟ\s+ΑΕΡΙΟ|GAS\s+BILL|NATURAL\s+GAS)"), "natural_gas"),
    (re.compile(r"(?:ΙΝΤΕΡΝΕΤ|ΤΗΛΕΦΩΝ|INTERNET|FIBER|TELECOM)"), "internet"),
    (re.compile(r"(?:ΚΑΘΑΡΙΟΤ|CLEANING)"), "cleaning"),
    (re.compile(r"(?:ΑΝΕΛΚΥΣΤΗΡ|ΑΣΑΝΣΕΡ|ELEVATOR|LIFT)"), "elevator"),
)

_STRUCTURED_ALIASES: dict[str, tuple[str, ...]] = {
    "title": ("title", "description", "subject", "bill_title", "τιτλος", "περιγραφη"),
    "provider_name": ("provider_name", "issuer_name", "supplier_name", "vendor", "supplier", "company", "issuer_company", "παροχος", "εκδοτης"),
    "provider_code": ("provider_code", "vendor_code", "supplier_code"),
    "supply_category": ("supply_category", "category", "service_type", "utility_type", "κατηγορια"),
    "contract_number": ("contract_number", "contract_no", "supply_number", "account_number", "contract_id", "subscriber_number", "am", "αρ_συμβολαιου", "αριθμος_συμβολαιου", "αριθμος_παροχης", "αριθμος_μητρωου"),
    "meter_number": ("meter_number", "meter_no", "meter_id", "υδρομετρο", "αριθμος_μετρητη"),
    "payment_reference_code": ("payment_reference_code", "rf_code", "rf", "payment_reference", "creditor_reference", "dias_code", "paymentid", "κωδικος_πληρωμης", "κωδικος_rf"),
    "amount": ("amount", "total_amount", "amount_due", "payable_amount", "payableamount", "grand_total", "totalgrossvalue", "total_gross_value", "taxinclusiveamount", "total", "payable", "πληρωτεο_ποσο", "συνολικο_ποσο", "ποσο"),
    "currency": ("currency", "currency_code", "base_currency", "currency_original", "currencyid", "νομισμα"),
    "issue_date": ("issue_date", "bill_date", "invoice_date", "issuedate", "issued_at", "ημερομηνια_εκδοσης"),
    "due_date": ("due_date", "payment_due_date", "paymentduedate", "duedate", "expiry_date", "ημερομηνια_ληξης", "ληξη_πληρωμης", "προθεσμια_πληρωμης"),
    "billing_year": ("billing_year", "period_year", "year"),
    "billing_month": ("billing_month", "period_month", "month"),
    "external_bill_id": ("external_bill_id", "bill_number", "invoice_number", "document_number", "invoice_id", "aa", "αριθμος_λογαριασμου", "αρ_παραστατικου"),
    "raw_notes": ("raw_notes", "notes", "period_label", "σημειωσεις"),
}


def strip_accents_upper(text: str) -> str:
    """Strip Unicode combining accents and uppercase text for resilient Greek/Latin matching."""
    nfd = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn").upper()


def normalize_key(key: str) -> str:
    """Normalize structured JSON/XML key names to accent-free lowercase snake_case."""
    cleaned = strip_accents_upper(key).lower()
    return re.sub(r"[^a-z0-9α-ω_]+", "_", cleaned).strip("_")


def parse_date_token(raw_token: str) -> date | None:
    """Parse ISO ``YYYY-MM-DD`` or EU ``DD/MM/YYYY`` / ``DD.MM.YYYY`` / ``DD-MM-YYYY`` dates."""
    cleaned = raw_token.strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", cleaned):
        try:
            return date.fromisoformat(cleaned)
        except ValueError:
            return None
    m = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$", cleaned)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return date(year, month, day)
        except ValueError:
            return None
    return None


def coerce_structured_date(value: Any) -> date | None:
    """Coerce structured JSON/XML date strings or objects into ``datetime.date``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        parsed = parse_date_token(stripped[:10] if "T" in stripped else stripped)
        if parsed is not None:
            return parsed
        try:
            return datetime.fromisoformat(stripped.replace("Z", "+00:00")).date()
        except ValueError:
            return None
    return None


def parse_amount_number(raw_num: str) -> Decimal | None:
    """Parse EU or US formatted decimal string into a finite ``Decimal``."""
    token = raw_num.strip().replace(" ", "")
    if not token:
        return None
    if "," in token and "." in token:
        token = token.replace(".", "").replace(",", ".") if token.rfind(",") > token.rfind(".") else token.replace(",", "")
    elif "," in token:
        token = token.replace(",", ".")
    try:
        dec = Decimal(token)
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def infer_provider(text: str) -> tuple[str | None, str | None, str | None]:
    """Infer ``(provider_name, provider_code, supply_category)`` from bill text or hints."""
    norm = strip_accents_upper(text)
    for pattern, name, code, category in _PROVIDER_RULES:
        if pattern.search(norm):
            return name, code, category
    for pattern, category in _CATEGORY_HINTS:
        if pattern.search(norm):
            return None, None, category
    return None, None, None


def build_validated_result(
    *,
    extracted: ExtractedBillData,
    confidence: float,
    source_format: str,
    country_code: str,
    file_guard_result: FileGuardResult | None,
    raw_text_excerpt: str | None = None,
    extra_warnings: tuple[OcrValidationWarning, ...] = (),
    parser_tier: ParserTier = "deterministic",
    provider_name: str = "tier1_deterministic",
    quota_consumed: bool = False,
    needs_manual_review: bool = True,
) -> OcrExtractionResult:
    """Run ``validate_extracted_bill`` and build the final ``OcrExtractionResult``."""
    report = validate_extracted_bill(
        amount=extracted.amount,
        issue_date=extracted.issue_date,
        due_date=extracted.due_date,
        payment_reference_code=extracted.payment_reference_code,
        country_code=country_code,
        file_guard_result=file_guard_result,
    )
    final_data = extracted.model_copy(
        update={
            "amount": report.normalized_amount if report.normalized_amount is not None else extracted.amount,
            "payment_reference_code": report.normalized_rf if report.normalized_rf is not None else extracted.payment_reference_code,
        }
    )
    warnings = tuple(OcrValidationWarning(**item) for item in report.to_warning_dicts()) + extra_warnings
    final_conf = round(max(0.0, min(1.0, confidence)), 4)
    if report.receipt_file_metadata_flag == "prompt_injection_suspected":
        final_conf = min(final_conf, 0.49)
    return OcrExtractionResult(
        extracted=final_data,
        parser_tier=parser_tier,
        provider_name=provider_name,
        confidence=final_conf,
        quota_consumed=quota_consumed,
        needs_manual_review=needs_manual_review,
        source_format=source_format,
        rf_is_valid=report.rf_is_valid,
        receipt_file_metadata_flag=report.receipt_file_metadata_flag,
        validation_warnings=warnings,
        raw_text_excerpt=raw_text_excerpt[:2000] if raw_text_excerpt else None,
    )


def _collect_json_scalars(obj: Any, out: dict[str, Any], *, prefix: str = "") -> None:
    if isinstance(obj, list):
        if len(obj) == 1:
            _collect_json_scalars(obj[0], out, prefix=prefix)
        return
    if not isinstance(obj, Mapping):
        return
    for raw_k, val in obj.items():
        k_norm = normalize_key(str(raw_k))
        full_key = f"{prefix}_{k_norm}" if prefix else k_norm
        if isinstance(val, (Mapping, list)):
            _collect_json_scalars(val, out, prefix=k_norm)
        elif val is not None and str(val).strip():
            out.setdefault(full_key, val)
            out.setdefault(k_norm, val)


def _lookup_alias(flat: Mapping[str, Any], field_name: str) -> Any:
    for alias in _STRUCTURED_ALIASES[field_name]:
        val = flat.get(alias)
        if val is not None and str(val).strip():
            return val
    return None


def _finalize_structured_map(
    flat: Mapping[str, Any],
    *,
    source_format: str,
    country_code: str,
    file_guard_result: FileGuardResult | None,
) -> OcrExtractionResult:
    raw_amount = _lookup_alias(flat, "amount")
    if isinstance(raw_amount, Decimal):
        amount: Decimal | None = raw_amount
    elif isinstance(raw_amount, bool):
        amount = None
    elif raw_amount is not None:
        amount = parse_amount_number(str(raw_amount))
    else:
        amount = None

    currency_val = _lookup_alias(flat, "currency")
    currency = CURRENCY_SYMBOL_MAP.get(str(currency_val).strip().upper(), str(currency_val).strip().upper()) if currency_val else "EUR"
    if len(currency) != 3 or not currency.isalpha():
        currency = "EUR"

    issue_date = coerce_structured_date(_lookup_alias(flat, "issue_date"))
    due_date = coerce_structured_date(_lookup_alias(flat, "due_date"))
    year_raw = _lookup_alias(flat, "billing_year")
    month_raw = _lookup_alias(flat, "billing_month")
    billing_year = int(year_raw) if year_raw is not None and not isinstance(year_raw, bool) and str(year_raw).strip().isdigit() else (issue_date.year if issue_date else None)
    billing_month = int(month_raw) if month_raw is not None and not isinstance(month_raw, bool) and str(month_raw).strip().isdigit() else (issue_date.month if issue_date else None)
    if billing_year is not None and not (1900 <= billing_year <= 2200):
        billing_year = None
    if billing_month is not None and not (1 <= billing_month <= 12):
        billing_month = None

    provider_name = _lookup_alias(flat, "provider_name")
    provider_code = _lookup_alias(flat, "provider_code")
    supply_category = _lookup_alias(flat, "supply_category")
    title = _lookup_alias(flat, "title")
    hint_text = " ".join(str(x) for x in (provider_name, title, supply_category) if x)
    inf_name, inf_code, inf_cat = infer_provider(hint_text)
    provider_name_str = str(provider_name).strip()[:200] if provider_name else inf_name
    provider_code_str = str(provider_code).strip()[:64] if provider_code else inf_code
    category_str = str(supply_category).strip()[:40] if supply_category else inf_cat

    rf_raw = _lookup_alias(flat, "payment_reference_code")
    rf_str = re.sub(r"\s+", "", str(rf_raw)).upper() if rf_raw is not None else None
    contract_raw = _lookup_alias(flat, "contract_number")
    meter_raw = _lookup_alias(flat, "meter_number")
    bill_id_raw = _lookup_alias(flat, "external_bill_id")
    notes_raw = _lookup_alias(flat, "raw_notes")

    extracted = ExtractedBillData(
        title=str(title).strip()[:200] if title else (f"{provider_name_str} Bill" if provider_name_str else None),
        provider_name=provider_name_str,
        provider_code=provider_code_str,
        supply_category=category_str,
        contract_number=str(contract_raw).strip()[:64] if contract_raw else None,
        meter_number=str(meter_raw).strip()[:64] if meter_raw else None,
        payment_reference_code=rf_str[:64] if rf_str else None,
        amount=amount,
        currency=currency,
        issue_date=issue_date,
        due_date=due_date,
        billing_year=billing_year,
        billing_month=billing_month,
        external_bill_id=str(bill_id_raw).strip()[:120] if bill_id_raw else None,
        raw_notes=str(notes_raw).strip()[:500] if notes_raw else None,
    )

    if extracted.amount is not None and extracted.amount > Decimal("0"):
        conf = 0.90
        if extracted.payment_reference_code:
            rf_check = validate_rf_reference(extracted.payment_reference_code, country_code=country_code)
            conf += 0.05 if rf_check.is_valid else 0.0
        if extracted.contract_number:
            conf += 0.03
        if extracted.issue_date or extracted.due_date:
            conf += 0.02
    else:
        conf = 0.25 if any((extracted.provider_name, extracted.payment_reference_code, extracted.contract_number)) else 0.0

    return build_validated_result(
        extracted=extracted,
        confidence=conf,
        source_format=source_format,
        country_code=country_code,
        file_guard_result=file_guard_result,
    )


def extract_from_json(
    raw: bytes,
    *,
    country_code: str,
    file_guard_result: FileGuardResult | None,
) -> OcrExtractionResult:
    """Parse structured JSON bill payloads into a validated ``OcrExtractionResult``."""
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OcrExtractionFailedError(f"Invalid JSON bill payload: {exc}") from exc
    if not isinstance(payload, (Mapping, list)):
        raise OcrExtractionFailedError("JSON bill payload must be an object or single-item array.")
    flat: dict[str, Any] = {}
    _collect_json_scalars(payload, flat)
    return _finalize_structured_map(
        flat,
        source_format="json",
        country_code=country_code,
        file_guard_result=file_guard_result,
    )


def extract_from_xml(
    raw: bytes,
    *,
    country_code: str,
    file_guard_result: FileGuardResult | None,
) -> OcrExtractionResult:
    """Parse UBL/myDATA/utility XML payloads safely (blocking DOCTYPE/ENTITY XXE)."""
    try:
        xml_text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise OcrExtractionFailedError(f"XML bill payload is not valid UTF-8: {exc}") from exc
    if XML_FORBIDDEN_DECL_RE.search(xml_text):
        raise OcrExtractionFailedError("Forbidden XML DOCTYPE/ENTITY declaration detected.")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise OcrExtractionFailedError(f"Invalid XML bill payload: {exc}") from exc

    flat: dict[str, Any] = {}
    for elem in root.iter():
        tag = normalize_key(elem.tag.rsplit("}", 1)[-1])
        text = elem.text.strip() if elem.text else ""
        if text:
            flat.setdefault(tag, text)
        for attr_k, attr_v in elem.attrib.items():
            attr_norm = normalize_key(attr_k.rsplit("}", 1)[-1])
            if attr_v.strip():
                flat.setdefault(attr_norm, attr_v.strip())

    for parent in root.iter():
        p_tag = normalize_key(parent.tag.rsplit("}", 1)[-1])
        if p_tag in ("accountingsupplierparty", "issuer"):
            for child in parent.iter():
                c_tag = normalize_key(child.tag.rsplit("}", 1)[-1])
                if c_tag in ("name", "registrationname") and child.text and child.text.strip():
                    flat["provider_name"] = child.text.strip()
                    break
        elif p_tag == "contractdocumentreference":
            for child in parent:
                if normalize_key(child.tag.rsplit("}", 1)[-1]) == "id" and child.text and child.text.strip():
                    flat["contract_number"] = child.text.strip()
        elif p_tag in ("invoice", "bill", "utility_bill"):
            for child in parent:
                c_tag = normalize_key(child.tag.rsplit("}", 1)[-1])
                if c_tag == "id" and child.text and child.text.strip():
                    flat.setdefault("external_bill_id", child.text.strip())

    return _finalize_structured_map(
        flat,
        source_format="xml",
        country_code=country_code,
        file_guard_result=file_guard_result,
    )
