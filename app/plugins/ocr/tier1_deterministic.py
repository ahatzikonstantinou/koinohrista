"""Tier 1 deterministic bill parser (0 AI quota): JSON, XML, and text-based PDFs via pypdf.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import io
import re
from decimal import Decimal

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.ingestion.file_guards import (
    MAX_INGESTION_FILE_BYTES,
    MAX_PDF_TEXT_SCAN_PAGES,
    FileGuardResult,
)
from app.ingestion.validators import validate_rf_reference
from app.plugins.ocr._tier1_structured import (
    AMOUNT_VAL_RE,
    CURRENCY_SYMBOL_MAP,
    DATE_RE,
    build_validated_result,
    extract_from_json,
    extract_from_xml,
    infer_provider,
    parse_amount_number,
    parse_date_token,
    strip_accents_upper,
)
from app.plugins.ocr.interfaces import (
    ExtractedBillData,
    OcrExtractionFailedError,
    OcrExtractionResult,
    OcrValidationWarning,
)

_PDF_MAGIC = b"%PDF-"
_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_WHITESPACE_RE = re.compile(r"\s+")

_FILE_TYPE_ALIASES: dict[str, str] = {
    "pdf": "pdf",
    "application/pdf": "pdf",
    "json": "json",
    "application/json": "json",
    "xml": "xml",
    "application/xml": "xml",
    "text/xml": "xml",
    "jpeg": "jpeg",
    "jpg": "jpeg",
    "image/jpeg": "jpeg",
    "png": "png",
    "image/png": "png",
}

_PERIOD_MMYYYY_RE = re.compile(r"\b(0?[1-9]|1[0-2])[/-]((?:19|20)\d{2})\b")
_ID_TOKEN_RE = re.compile(r"\d{2,4}(?: \d{2,4}){1,5}|[A-Z0-9][A-Z0-9/-]{2,30}")

_RF_STOP_WORDS = frozenset({"EUR", "EURO", "USD", "GBP", "DUE", "PAID", "TOTAL", "DATE", "IBAN", "AMOUNT"})
_RF_NUMERIC_GROUPED_RE = re.compile(r"\bRF\s*\d{2}(?:[ \t-]?[0-9]{2,6})+\b")
_RF_UNSPACED_RE = re.compile(r"\bRF\d{2}[A-Z0-9]{1,21}\b")
_RF_LABELED_RE = re.compile(
    r"(?:ΚΩΔΙΚΟΣ\s+ΠΛΗΡΩΜΗΣ(?:\s+RF)?|ΚΩΔ\.?\s*ΠΛΗΡΩΜΗΣ|ΚΩΔΙΚΟΣ\s+ΔΙΑΣ|PAYMENT\s+REFERENCE(?:\s+CODE)?|RF\s*CODE|\bRF\b)\s*[:\-]?\s*(RF\s*\d{2}[A-Z0-9 -]{1,32})"
)

_CONTRACT_LABELS = (
    r"(?:ΑΡ\.?|ΑΡΙΘΜΟΣ)\s*ΣΥΜΒΟΛΑΙΟΥ",
    r"CONTRACT\s*(?:NO\.?|NUMBER|ID)",
    r"Α\.?\s*Μ\.?(?:\s*\([^)]*\))?",
    r"(?:ΑΡ\.?|ΑΡΙΘΜΟΣ)\s*ΜΗΤΡΩΟΥ",
    r"(?:ΚΩΔΙΚΟΣ|ΑΡ\.?)\s*(?:ΠΕΛΑΤΗ|ΚΑΤΑΝΑΛΩΤΗ)",
    r"ACCOUNT\s*(?:NO\.?|NUMBER)",
)
_SUPPLY_LABELS = (
    r"(?:ΑΡ\.?|ΑΡΙΘΜΟΣ)\s*ΠΑΡΟΧΗΣ",
    r"SUPPLY\s*(?:NO\.?|NUMBER)",
    r"(?:ΑΡ\.?|ΑΡΙΘΜΟΣ)\s*(?:ΥΔΡΟΜΕΤΡΟΥ|ΜΕΤΡΗΤΗ)",
    r"METER\s*(?:NO\.?|NUMBER)",
)
_BILL_ID_LABELS = (
    r"(?:ΑΡ\.?|ΑΡΙΘΜΟΣ)\s*(?:ΛΟΓΑΡΙΑΣΜΟΥ|ΠΑΡΑΣΤΑΤΙΚΟΥ|ΤΙΜΟΛΟΓΙΟΥ)",
    r"(?:INVOICE|BILL|DOCUMENT)\s*(?:NO\.?|NUMBER|ID)",
)
_ISSUE_DATE_LABELS = (
    r"ΗΜΕΡΟΜΗΝΙΑ\s+ΕΚΔΟΣΗΣ",
    r"ΗΜ/ΝΙΑ\s+ΕΚΔΟΣΗΣ",
    r"ΗΜ\.?\s+ΕΚΔΟΣΗΣ",
    r"ΕΚΔΟΣΗ",
    r"ISSUE\s+DATE",
    r"ISSUED\s+ON",
    r"BILL\s+DATE",
    r"INVOICE\s+DATE",
)
_DUE_DATE_LABELS = (
    r"ΗΜΕΡΟΜΗΝΙΑ\s+ΛΗΞΗΣ",
    r"ΗΜ/ΝΙΑ\s+ΛΗΞΗΣ",
    r"ΗΜ\.?\s+ΛΗΞΗΣ",
    r"ΛΗΞΗ\s+ΠΛΗΡΩΜΗΣ",
    r"ΠΡΟΘΕΣΜΙΑ\s+(?:ΛΗΞΗΣ|ΠΛΗΡΩΜΗΣ)",
    r"ΠΛΗΡΩΤΕΟ\s+ΕΩΣ",
    r"DUE\s+DATE",
    r"PAYMENT\s+DUE",
    r"PAY\s+BY",
    r"EXPIRY\s+DATE",
)
_AMOUNT_HIGH_LABELS = (
    r"ΠΛΗΡΩΤΕΟ\s+ΠΟΣΟ",
    r"ΣΥΝΟΛΙΚΟ\s+ΠΟΣΟ\s+ΠΛΗΡΩΜΗΣ",
    r"ΤΕΛΙΚΟ\s+ΠΟΣΟ\s+ΠΛΗΡΩΜΗΣ",
    r"ΠΟΣΟ\s+ΠΛΗΡΩΜΗΣ",
    r"ΣΥΝΟΛΟ\s+ΠΛΗΡΩΜΗΣ",
    r"ΣΥΝΟΛΟ\s+ΛΟΓΑΡΙΑΣΜΟΥ",
    r"ΓΕΝΙΚΟ\s+ΣΥΝΟΛΟ",
    r"TOTAL\s+AMOUNT\s+DUE",
    r"AMOUNT\s+DUE",
    r"TOTAL\s+PAYABLE",
    r"PAYABLE\s+AMOUNT",
    r"GRAND\s+TOTAL",
    r"BALANCE\s+DUE",
    r"TOTAL\s+DUE",
)
_AMOUNT_MED_LABELS = (
    r"ΠΛΗΡΩΤΕΟ(?!\s+ΕΩΣ)",
    r"TOTAL\s+AMOUNT",
    r"AMOUNT\s+PAYABLE",
    r"ΣΥΝΟΛΟ",
    r"TOTAL",
)


def _detect_source_format(raw: bytes, *, file_type: str | None, filename: str | None) -> str:
    if file_type is not None:
        normalized = file_type.strip().lower().split(";", 1)[0]
        if normalized in _FILE_TYPE_ALIASES:
            return _FILE_TYPE_ALIASES[normalized]
        raise OcrExtractionFailedError(f"Unsupported file_type for Tier 1 parser: {file_type!r}")
    if raw.startswith(_PDF_MAGIC):
        return "pdf"
    if raw.startswith(_JPEG_MAGIC):
        return "jpeg"
    if raw.startswith(_PNG_MAGIC):
        return "png"
    head = raw.lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith((b"{", b"[")):
        return "json"
    if head.startswith(b"<"):
        return "xml"
    if filename:
        lower = filename.strip().lower()
        if lower.endswith(".json"):
            return "json"
        if lower.endswith(".xml"):
            return "xml"
    return "unknown"


def _extract_rf_from_text(norm_lines: list[str], *, country_code: str) -> str | None:
    candidates: list[tuple[tuple[bool, bool, bool, int], str]] = []
    for line in norm_lines:
        for pat, is_labeled in (
            (_RF_LABELED_RE, True),
            (_RF_NUMERIC_GROUPED_RE, False),
            (_RF_UNSPACED_RE, False),
        ):
            for match in pat.finditer(line):
                raw_cand = match.group(1) if match.lastindex else match.group(0)
                tokens = raw_cand.split()
                collected: list[str] = []
                for idx, tok in enumerate(tokens):
                    clean_tok = tok.replace("-", "")
                    if idx > 0 and clean_tok in _RF_STOP_WORDS:
                        break
                    joined = "".join(collected) + clean_tok
                    if len(joined) > 25:
                        break
                    collected.append(clean_tok)
                    cleaned = joined.upper()
                    if 5 <= len(cleaned) <= 25 and cleaned.startswith("RF"):
                        res = validate_rf_reference(cleaned, country_code=country_code)
                        score = (res.is_valid, res.is_country_standard, is_labeled, len(cleaned))
                        candidates.append((score, cleaned))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _extract_labeled_value(
    norm_lines: list[str],
    labels: tuple[str, ...],
    value_pattern: re.Pattern[str],
) -> str | None:
    for label in labels:
        label_re = re.compile(rf"(?:^|\s){label}\s*[:\-]?\s*(.*)$")
        for idx, line in enumerate(norm_lines):
            m = label_re.search(line)
            if not m:
                continue
            tail = m.group(1).strip()
            if tail:
                first_chunk = re.split(r"\s{2,}|\t", tail, maxsplit=1)[0]
                val_m = value_pattern.search(first_chunk)
                if val_m:
                    return val_m.group(0)
            elif idx + 1 < len(norm_lines):
                val_m = value_pattern.search(norm_lines[idx + 1].strip())
                if val_m:
                    return val_m.group(0)
    return None


def _extract_amount_from_text(norm_lines: list[str]) -> tuple[Decimal | None, str, bool]:
    for priority_labels in (_AMOUNT_HIGH_LABELS, _AMOUNT_MED_LABELS):
        for label in priority_labels:
            label_re = re.compile(rf"(?:^|\s){label}\s*[:\-]?\s*(.*)$")
            for idx, line in enumerate(norm_lines):
                m = label_re.search(line)
                if not m:
                    continue
                tail = m.group(1).strip()
                search_target = tail if tail else (norm_lines[idx + 1].strip() if idx + 1 < len(norm_lines) else "")
                if not search_target:
                    continue
                sanitized_target = DATE_RE.sub(" ", search_target)
                for amt_m in AMOUNT_VAL_RE.finditer(sanitized_target):
                    dec = parse_amount_number(amt_m.group(2))
                    if dec is None:
                        continue
                    curr_tok = (amt_m.group(1) or amt_m.group(3) or "EUR").upper()
                    return dec, CURRENCY_SYMBOL_MAP.get(curr_tok, "EUR"), True

    for line in reversed(norm_lines):
        sanitized = DATE_RE.sub(" ", line)
        for amt_m in AMOUNT_VAL_RE.finditer(sanitized):
            if amt_m.group(1) or amt_m.group(3):
                dec = parse_amount_number(amt_m.group(2))
                if dec is not None and dec > Decimal("0"):
                    curr_tok = (amt_m.group(1) or amt_m.group(3) or "EUR").upper()
                    return dec, CURRENCY_SYMBOL_MAP.get(curr_tok, "EUR"), False
    return None, "EUR", False


def parse_bill_text(
    full_text: str,
    *,
    country_code: str = "GR",
) -> tuple[ExtractedBillData, float, str]:
    """Deterministically extract bill fields, confidence, and excerpt from raw text."""
    raw_lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]
    norm_lines = [strip_accents_upper(ln) for ln in raw_lines]

    provider_name, provider_code, supply_category = infer_provider(full_text)
    rf_code = _extract_rf_from_text(norm_lines, country_code=country_code)

    contract_raw = _extract_labeled_value(norm_lines, _CONTRACT_LABELS, _ID_TOKEN_RE)
    supply_raw = _extract_labeled_value(norm_lines, _SUPPLY_LABELS, _ID_TOKEN_RE)
    bill_id_raw = _extract_labeled_value(norm_lines, _BILL_ID_LABELS, _ID_TOKEN_RE)

    compact = lambda val: re.sub(r"\s+", "", val) if val else None  # noqa: E731
    contract_number = compact(contract_raw) or compact(supply_raw)
    meter_number = compact(supply_raw) if contract_raw and supply_raw else None
    ext_bill_id = compact(bill_id_raw)

    issue_tok = _extract_labeled_value(norm_lines, _ISSUE_DATE_LABELS, DATE_RE)
    due_tok = _extract_labeled_value(norm_lines, _DUE_DATE_LABELS, DATE_RE)
    issue_date = parse_date_token(issue_tok) if issue_tok else None
    due_date = parse_date_token(due_tok) if due_tok else None

    billing_year = issue_date.year if issue_date else None
    billing_month = issue_date.month if issue_date else None
    if billing_year is None:
        for ln in norm_lines:
            if "ΠΕΡΙΟΔ" in ln or "PERIOD" in ln:
                pm = _PERIOD_MMYYYY_RE.search(ln)
                if pm:
                    billing_month, billing_year = int(pm.group(1)), int(pm.group(2))
                    break

    amount, currency, amount_labeled = _extract_amount_from_text(norm_lines)

    extracted = ExtractedBillData(
        title=f"{provider_name} Λογαριασμός" if provider_name else None,
        provider_name=provider_name,
        provider_code=provider_code,
        supply_category=supply_category,
        contract_number=contract_number[:64] if contract_number else None,
        meter_number=meter_number[:64] if meter_number else None,
        payment_reference_code=rf_code,
        amount=amount,
        currency=currency,
        issue_date=issue_date,
        due_date=due_date,
        billing_year=billing_year,
        billing_month=billing_month,
        external_bill_id=ext_bill_id[:120] if ext_bill_id else None,
    )

    confidence = 0.0
    if extracted.amount is not None and extracted.amount > Decimal("0"):
        confidence += 0.40 if amount_labeled else 0.20
    if extracted.provider_name:
        confidence += 0.15
    if extracted.payment_reference_code:
        rf_res = validate_rf_reference(extracted.payment_reference_code, country_code=country_code)
        confidence += 0.25 if rf_res.is_valid else 0.10
    if extracted.contract_number:
        confidence += 0.10
    if extracted.issue_date:
        confidence += 0.05
    if extracted.due_date:
        confidence += 0.05

    excerpt = _WHITESPACE_RE.sub(" ", full_text)[:500]
    return extracted, confidence, excerpt


def _extract_from_pdf(
    raw: bytes,
    *,
    country_code: str,
    file_guard_result: FileGuardResult | None,
) -> OcrExtractionResult:
    if not raw.startswith(_PDF_MAGIC):
        raise OcrExtractionFailedError("Input does not start with %PDF- magic header.")
    try:
        reader = PdfReader(io.BytesIO(raw), strict=False)
        if reader.is_encrypted and reader.decrypt("") == 0:
            raise OcrExtractionFailedError("Encrypted PDF cannot be parsed by Tier 1.")
        if len(reader.pages) == 0:
            raise OcrExtractionFailedError("PDF contains zero pages.")
        pages_text = [page.extract_text() or "" for page in reader.pages[:MAX_PDF_TEXT_SCAN_PAGES]]
    except OcrExtractionFailedError:
        raise
    except (PdfReadError, Exception) as exc:
        raise OcrExtractionFailedError(f"Corrupted or unreadable PDF: {exc}") from exc

    full_text = "\n".join(pages_text).strip()
    if not full_text:
        no_text_warn = OcrValidationWarning(
            code="tier1_no_extractable_text",
            severity="info",
            message_key="ingestion.warnings.tier1_no_extractable_text",
            message="PDF contains no extractable text layer; AI OCR fallback is recommended.",
        )
        return build_validated_result(
            extracted=ExtractedBillData(),
            confidence=0.0,
            source_format="pdf_image",
            country_code=country_code,
            file_guard_result=file_guard_result,
            extra_warnings=(no_text_warn,),
        )

    extracted, confidence, excerpt = parse_bill_text(full_text, country_code=country_code)
    return build_validated_result(
        extracted=extracted,
        confidence=confidence,
        source_format="pdf_text",
        country_code=country_code,
        file_guard_result=file_guard_result,
        raw_text_excerpt=excerpt,
    )


class Tier1DeterministicParser:
    """Zero-quota deterministic extractor for JSON, XML, and text-layer PDF utility bills."""

    @property
    def provider_name(self) -> str:
        return "tier1_deterministic"

    @property
    def ai_ocr_enabled(self) -> bool:
        return False

    def extract(
        self,
        file_bytes: bytes,
        *,
        file_type: str | None = None,
        country_code: str = "GR",
        filename: str | None = None,
        file_guard_result: FileGuardResult | None = None,
    ) -> OcrExtractionResult:
        if not isinstance(file_bytes, (bytes, bytearray, memoryview)):
            raise TypeError("file_bytes must be a bytes-like object.")
        raw = bytes(file_bytes)
        if not raw:
            raise OcrExtractionFailedError("Input file bytes are empty.")
        if len(raw) > MAX_INGESTION_FILE_BYTES:
            raise OcrExtractionFailedError(
                f"Input file exceeds {MAX_INGESTION_FILE_BYTES} bytes limit."
            )

        fmt = _detect_source_format(raw, file_type=file_type, filename=filename)
        if fmt == "json":
            return extract_from_json(raw, country_code=country_code, file_guard_result=file_guard_result)
        if fmt == "xml":
            return extract_from_xml(raw, country_code=country_code, file_guard_result=file_guard_result)
        if fmt == "pdf":
            return _extract_from_pdf(raw, country_code=country_code, file_guard_result=file_guard_result)

        binary_warn = OcrValidationWarning(
            code="tier1_unsupported_binary_format",
            severity="info",
            message_key="ingestion.warnings.tier1_unsupported_binary_format",
            message=f"Tier 1 deterministic parser cannot extract raster '{fmt}' content; Tier 2 OCR required.",
        )
        return build_validated_result(
            extracted=ExtractedBillData(),
            confidence=0.0,
            source_format=fmt,
            country_code=country_code,
            file_guard_result=file_guard_result,
            extra_warnings=(binary_warn,),
        )
