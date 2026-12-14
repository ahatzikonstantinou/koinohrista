"""Shared pure-httpx portal polling, size-capped streaming, and CAPTCHA/WAF detection helpers.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import unquote

import httpx

from app.plugins.bill_connectors.base import (
    ConnectorAttachment,
    ConnectorResult,
    mask_secret_value,
)
from app.plugins.bill_connectors.ssrf import (
    DEFAULT_CONNECTOR_TIMEOUT_SECONDS,
    SsrfBlockedError,
    create_safe_httpx_client,
)

MAX_CONNECTOR_ATTACHMENT_BYTES: int = 5 * 1024 * 1024  # 5 MB RPi4 memory cap
MAX_PORTAL_BATCH_ATTACHMENTS: int = 5
_TEXT_INSPECTION_CAP_BYTES: int = 64 * 1024

_PDF_MAGIC = b"%PDF-"
_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_CD_UTF8_RE = re.compile(r"filename\*\s*=\s*UTF-8''([^;\r\n]+)", re.IGNORECASE)
_CD_PLAIN_RE = re.compile(r'filename\s*=\s*"?([^";\r\n]+)"?', re.IGNORECASE)

_CAPTCHA_BODY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("cloudflare_turnstile", re.compile(r"cf-turnstile|challenges\.cloudflare\.com", re.IGNORECASE)),
    ("cloudflare_challenge", re.compile(r"cf_chl_opt|__cf_chl_|cf-chl-bypass|attention\s+required!\s*\|\s*cloudflare", re.IGNORECASE)),
    ("recaptcha", re.compile(r"g-recaptcha|recaptcha/api\.js|grecaptcha", re.IGNORECASE)),
    ("hcaptcha", re.compile(r"h-captcha|hcaptcha\.com", re.IGNORECASE)),
    ("altcha_or_friendly", re.compile(r"altcha-widget|friendly-captcha", re.IGNORECASE)),
    ("enterprise_waf", re.compile(r"px-captcha|perimeterx|_incapsula_resource|incapsula\s+incident|datadome", re.IGNORECASE)),
    ("human_challenge", re.compile(r"(?:verify|confirm)\s+you\s+are\s+(?:a\s+)?human|are\s+you\s+a\s+human|human\s+verification|bot\s+detection", re.IGNORECASE)),
    ("generic_captcha", re.compile(r"\bcaptcha(?:_required|_challenge)?\b", re.IGNORECASE)),
)

_HTML_NO_BILL_RE = re.compile(
    r"data-bill-status\s*=\s*['\"]empty['\"]|"
    r"δεν\s+βρέθηκ(?:ε|αν)\s+λογαριασμ|"
    r"δεν\s+υπάρχ(?:ει|ουν)\s+(?:νέος\s+)?λογαριασμ|"
    r"no\s+(?:new\s+)?bills?\s+(?:found|available)",
    re.IGNORECASE,
)

_DEFAULT_HEADERS: dict[str, str] = {
    "Accept": "application/pdf, application/json;q=0.9, text/html;q=0.8",
    "Cache-Control": "no-cache",
}


class _PayloadTooLargeError(Exception):
    """Internal signal raised when an outbound response exceeds the 5 MB RPi4 cap."""


@dataclass(frozen=True, slots=True)
class _FetchedPayload:
    status_code: int
    url: httpx.URL
    headers: httpx.Headers
    body: bytes


def detect_binary_document(content: bytes) -> tuple[str, str] | None:
    """Inspect magic bytes and return ``(content_type, extension)`` for PDF/JPEG/PNG."""
    if content.startswith(_PDF_MAGIC):
        return ("application/pdf", ".pdf")
    if content.startswith(_JPEG_MAGIC):
        return ("image/jpeg", ".jpg")
    if content.startswith(_PNG_MAGIC):
        return ("image/png", ".png")
    return None


def redact_sensitive_text(message: str, sensitive_values: Sequence[str] = ()) -> str:
    """Redact any accidental echo of raw identifiers from transport error strings."""
    cleaned = message
    for secret in sensitive_values:
        if secret and secret in cleaned:
            cleaned = cleaned.replace(secret, mask_secret_value(secret, visible_prefix=3))
    return cleaned


def sanitize_attachment_filename(raw_filename: str | None, *, fallback_prefix: str, extension: str) -> str:
    """Sanitize untrusted portal filenames against traversal and enforce magic-byte extension."""
    ext = extension if extension.startswith(".") else f".{extension}"
    candidate = ""
    if isinstance(raw_filename, str) and raw_filename.strip():
        base_name = PurePosixPath(raw_filename.strip().replace("\\", "/")).name
        candidate = _SAFE_FILENAME_RE.sub("_", PurePosixPath(base_name).stem).strip("._-")
    if not candidate:
        candidate = _SAFE_FILENAME_RE.sub("_", fallback_prefix).strip("._-") or "bill"
    return f"{candidate[:80]}{ext}"


def _filename_from_headers(headers: httpx.Headers) -> str | None:
    disposition = headers.get("content-disposition")
    if not disposition:
        return None
    utf8_match = _CD_UTF8_RE.search(disposition)
    if utf8_match:
        return unquote(utf8_match.group(1)).strip()
    plain_match = _CD_PLAIN_RE.search(disposition)
    return plain_match.group(1).strip() if plain_match else None


def _bill_id_from_headers(headers: httpx.Headers) -> str | None:
    for header_name in ("x-bill-id", "x-external-bill-id", "x-document-id"):
        raw = headers.get(header_name)
        if raw and raw.strip():
            return raw.strip()
    etag = headers.get("etag")
    if etag:
        cleaned_etag = etag.strip().removeprefix("W/").strip().strip('"').strip()
        if cleaned_etag:
            return cleaned_etag
    return None


def detect_captcha_or_waf(payload: _FetchedPayload) -> str | None:
    """Return a diagnostic message if ``payload`` indicates CAPTCHA, WAF, or anti-bot blocking."""
    cf_mitigated = (payload.headers.get("cf-mitigated") or "").lower()
    if "challenge" in cf_mitigated or "captcha" in cf_mitigated:
        return "Cloudflare challenge header (cf-mitigated) detected."

    amzn_waf = (payload.headers.get("x-amzn-waf-action") or "").lower()
    if any(token in amzn_waf for token in ("challenge", "captcha", "block")):
        return f"AWS WAF challenge header ({amzn_waf}) detected."

    if payload.status_code == 200 and detect_binary_document(payload.body) is not None:
        return None

    if (payload.headers.get("x-datadome") or "").lower() == "protected" and payload.status_code in (401, 403, 429, 503):
        return "DataDome anti-bot protection detected."

    if payload.status_code in (403, 429):
        return f"Portal blocked request with HTTP {payload.status_code} (WAF/rate-limit protection)."

    ct = (payload.headers.get("content-type") or "").lower()
    if (not ct or any(tok in ct for tok in ("text/", "json", "xml", "html"))) and payload.body:
        snippet = payload.body[:_TEXT_INSPECTION_CAP_BYTES].decode("utf-8", errors="ignore")
        lowered = snippet.lower()
        if "just a moment" in lowered and ("cloudflare" in lowered or "_cf_chl" in lowered):
            return "Cloudflare interstitial challenge page detected."
        for label, pattern in _CAPTCHA_BODY_PATTERNS:
            if pattern.search(snippet):
                return f"Portal anti-bot/CAPTCHA challenge detected ({label})."
    return None


def _stream_get(
    client: httpx.Client, url: str | httpx.URL, *, params: Mapping[str, str] | None = None, max_bytes: int = MAX_CONNECTOR_ATTACHMENT_BYTES,
) -> _FetchedPayload:
    """Execute a streaming GET capped at ``max_bytes`` while enforcing SSRF/redirect hooks."""
    with client.stream("GET", url, params=params) as response:
        raw_len = response.headers.get("content-length")
        if raw_len is not None:
            try:
                declared_len = int(raw_len.strip())
            except ValueError:
                declared_len = -1
            if declared_len > max_bytes:
                raise _PayloadTooLargeError(f"Portal response Content-Length ({declared_len} bytes) exceeds {max_bytes} bytes.")
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_bytes():
            total += len(chunk)
            if total > max_bytes:
                raise _PayloadTooLargeError(f"Portal response stream exceeded maximum allowed size ({max_bytes} bytes).")
            chunks.append(chunk)
        return _FetchedPayload(response.status_code, response.url, response.headers, b"".join(chunks))


class _HtmlBillLinkParser(HTMLParser):
    """Minimal pure-stdlib HTML parser extracting bill metadata and PDF link candidates."""

    def __init__(self) -> None:
        super().__init__()
        self.bill_id: str | None = None
        self.pdf_urls: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs if k}
        if not self.bill_id:
            for key in ("data-bill-id", "data-external-bill-id", "data-document-id"):
                if attr_map.get(key):
                    self.bill_id = attr_map[key]
                    break
        for key in ("data-pdf-url", "data-download-url"):
            val = attr_map.get(key)
            if val and val not in self.pdf_urls:
                self.pdf_urls.append(val)
        if tag.lower() == "a":
            href = attr_map.get("href", "")
            is_pdf_hint = (
                attr_map.get("type", "").lower() == "application/pdf"
                or ".pdf" in href.lower()
                or "download" in attr_map
                or attr_map.get("data-bill-download") in ("1", "true", "pdf")
            )
            if href and is_pdf_hint and href not in self.pdf_urls:
                self.pdf_urls.append(href)


def _build_binary_attachment(
    *, body: bytes, raw_filename: str | None, fallback_prefix: str, external_bill_id: str | None,
) -> tuple[ConnectorAttachment | None, str | None]:
    detected = detect_binary_document(body)
    if detected is None:
        return None, "Downloaded bill document is not a valid PDF, JPEG, or PNG file."
    content_type, ext = detected
    bill_id = external_bill_id or f"sha256:{hashlib.sha256(body).hexdigest()[:24]}"
    safe_prefix = f"{fallback_prefix}_{_SAFE_FILENAME_RE.sub('_', bill_id).strip('._-')}"
    filename = sanitize_attachment_filename(raw_filename, fallback_prefix=safe_prefix, extension=ext)
    return ConnectorAttachment(filename=filename, content=body, content_type=content_type, external_bill_id=bill_id), None


def _finalize_single_document(
    *, body: bytes, raw_filename: str | None, fallback_prefix: str, external_bill_id: str | None, cleaned_last_id: str | None,
) -> ConnectorResult:
    attachment, err = _build_binary_attachment(
        body=body, raw_filename=raw_filename, fallback_prefix=fallback_prefix, external_bill_id=external_bill_id,
    )
    if err or attachment is None:
        return ConnectorResult(status="parse_error", error_message=err)
    if cleaned_last_id and attachment.external_bill_id == cleaned_last_id:
        return ConnectorResult(status="no_new_bill", external_bill_id=cleaned_last_id)
    return ConnectorResult(status="ok", external_bill_id=attachment.external_bill_id, attachments=(attachment,))


def _download_linked_document(
    client: httpx.Client, target_url: httpx.URL, *, max_bytes: int,
) -> tuple[_FetchedPayload | None, ConnectorResult | None]:
    dl_payload = _stream_get(client, target_url, max_bytes=max_bytes)
    captcha_reason = detect_captcha_or_waf(dl_payload)
    if captcha_reason is not None:
        return None, ConnectorResult(status="blocked_captcha", error_message=captcha_reason)
    if dl_payload.status_code != 200:
        return None, ConnectorResult(status="parse_error", error_message=f"Bill document download failed with HTTP {dl_payload.status_code}.")
    return dl_payload, None


def _extract_json_bill_entries(data: Mapping[str, Any]) -> tuple[str | None, list[Mapping[str, Any]]]:
    status_val = str(data.get("status") or "").strip().lower()
    if status_val in ("no_new_bill", "no_bill", "empty") or data.get("has_bill") is False:
        return "no_new_bill", []
    if "bills" in data:
        bills_raw = data.get("bills")
        if bills_raw is None or bills_raw == []:
            return "no_new_bill", []
        if not isinstance(bills_raw, list) or not all(isinstance(x, Mapping) for x in bills_raw):
            return "invalid", []
        return None, list(bills_raw)
    if "bill" in data:
        bill_raw = data.get("bill")
        if bill_raw is None:
            return "no_new_bill", []
        return (None, [bill_raw]) if isinstance(bill_raw, Mapping) else ("invalid", [])
    known_keys = ("pdf_url", "download_url", "document_url", "pdf_base64", "content_base64", "bill_id", "external_bill_id", "document_id", "invoice_number")
    return (None, [data]) if any(k in data for k in known_keys) else ("invalid", [])


def _resolve_entry_bill_id(entry: Mapping[str, Any]) -> str | None:
    for key in ("external_bill_id", "bill_id", "document_id", "invoice_number"):
        val = entry.get(key)
        if isinstance(val, (str, int)) and not isinstance(val, bool) and str(val).strip():
            return str(val).strip()
    return None


def _handle_json_payload(
    client: httpx.Client, payload: _FetchedPayload, *, default_filename_prefix: str, cleaned_last_id: str | None, max_bytes: int,
) -> ConnectorResult:
    try:
        parsed = json.loads(payload.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ConnectorResult(status="parse_error", error_message="Portal returned malformed JSON payload.")
    if not isinstance(parsed, Mapping):
        return ConnectorResult(status="parse_error", error_message="Portal JSON payload must be an object.")
    if parsed.get("captcha") is True or parsed.get("captcha_required") is True:
        return ConnectorResult(status="blocked_captcha", error_message="Portal JSON indicated CAPTCHA verification is required.")

    state, entries = _extract_json_bill_entries(parsed)
    if state == "no_new_bill":
        return ConnectorResult(status="no_new_bill")
    if state == "invalid" or not entries:
        return ConnectorResult(status="parse_error", error_message="Portal JSON did not contain recognizable bill fields.")

    attachments: list[ConnectorAttachment] = []
    newest_bill_id: str | None = None
    saw_matching_last_id = False

    for entry in entries[:MAX_PORTAL_BATCH_ATTACHMENTS]:
        entry_id = _resolve_entry_bill_id(entry)
        if cleaned_last_id and entry_id == cleaned_last_id:
            saw_matching_last_id = True
            continue

        raw_filename = entry.get("filename") if isinstance(entry.get("filename"), str) else None
        raw_b64 = entry.get("pdf_base64") or entry.get("content_base64")
        raw_url = entry.get("pdf_url") or entry.get("download_url") or entry.get("document_url")
        resolved_id = entry_id

        if isinstance(raw_b64, str) and raw_b64.strip():
            compact_b64 = raw_b64.strip()
            if len(compact_b64) > ((max_bytes * 4) // 3) + 64:
                return ConnectorResult(status="parse_error", error_message="Embedded base64 bill exceeds maximum allowed size (5 MB).")
            try:
                doc_bytes = base64.b64decode(compact_b64, validate=True)
            except (binascii.Error, ValueError):
                return ConnectorResult(status="parse_error", error_message="Portal JSON contained invalid base64 document payload.")
            if len(doc_bytes) > max_bytes:
                return ConnectorResult(status="parse_error", error_message="Decoded bill exceeds maximum allowed size (5 MB).")
        elif isinstance(raw_url, str) and raw_url.strip():
            dl_payload, dl_err = _download_linked_document(client, payload.url.join(raw_url.strip()), max_bytes=max_bytes)
            if dl_err is not None or dl_payload is None:
                return dl_err  # type: ignore[return-value]
            doc_bytes = dl_payload.body
            raw_filename = raw_filename or _filename_from_headers(dl_payload.headers)
            resolved_id = resolved_id or _bill_id_from_headers(dl_payload.headers)
        else:
            return ConnectorResult(status="parse_error", error_message="Portal JSON bill entry is missing download URL or document content.")

        attachment, err = _build_binary_attachment(
            body=doc_bytes, raw_filename=raw_filename, fallback_prefix=default_filename_prefix, external_bill_id=resolved_id,
        )
        if err or attachment is None:
            return ConnectorResult(status="parse_error", error_message=err)
        if cleaned_last_id and attachment.external_bill_id == cleaned_last_id:
            saw_matching_last_id = True
            continue
        newest_bill_id = newest_bill_id or attachment.external_bill_id
        attachments.append(attachment)

    if not attachments:
        return ConnectorResult(status="no_new_bill", external_bill_id=cleaned_last_id if saw_matching_last_id else None)
    return ConnectorResult(status="ok", external_bill_id=newest_bill_id, attachments=tuple(attachments))


def _handle_html_payload(
    client: httpx.Client, payload: _FetchedPayload, *, default_filename_prefix: str, cleaned_last_id: str | None, max_bytes: int,
) -> ConnectorResult:
    html_text = payload.body.decode("utf-8", errors="ignore")
    parser = _HtmlBillLinkParser()
    parser.feed(html_text)

    if not parser.pdf_urls:
        if _HTML_NO_BILL_RE.search(html_text):
            return ConnectorResult(status="no_new_bill")
        return ConnectorResult(status="parse_error", error_message="Unable to locate bill PDF download link in portal HTML response.")

    if cleaned_last_id and parser.bill_id == cleaned_last_id:
        return ConnectorResult(status="no_new_bill", external_bill_id=cleaned_last_id)

    dl_payload, dl_err = _download_linked_document(client, payload.url.join(parser.pdf_urls[0]), max_bytes=max_bytes)
    if dl_err is not None or dl_payload is None:
        return dl_err  # type: ignore[return-value]

    return _finalize_single_document(
        body=dl_payload.body,
        raw_filename=_filename_from_headers(dl_payload.headers),
        fallback_prefix=default_filename_prefix,
        external_bill_id=parser.bill_id or _bill_id_from_headers(dl_payload.headers),
        cleaned_last_id=cleaned_last_id,
    )


def poll_public_bill_portal(
    *, endpoint_url: str, query_params: Mapping[str, str], default_filename_prefix: str,
    last_external_bill_id: str | None = None, transport: httpx.BaseTransport | None = None,
    timeout: float = DEFAULT_CONNECTOR_TIMEOUT_SECONDS, max_bytes: int = MAX_CONNECTOR_ATTACHMENT_BYTES,
    sensitive_values: Sequence[str] = (),
) -> ConnectorResult:
    """Poll a public utility portal via SSRF-guarded ``httpx`` without bypassing CAPTCHA/WAF."""
    cleaned_last_id = last_external_bill_id.strip() if isinstance(last_external_bill_id, str) and last_external_bill_id.strip() else None
    try:
        with create_safe_httpx_client(timeout=timeout, transport=transport, headers=_DEFAULT_HEADERS) as client:
            initial = _stream_get(client, endpoint_url, params=query_params, max_bytes=max_bytes)

            captcha_reason = detect_captcha_or_waf(initial)
            if captcha_reason is not None:
                return ConnectorResult(status="blocked_captcha", error_message=captcha_reason)
            if initial.status_code == 204:
                return ConnectorResult(status="no_new_bill")
            if initial.status_code == 404:
                if "json" in (initial.headers.get("content-type") or "").lower() and initial.body:
                    res_404 = _handle_json_payload(
                        client, initial, default_filename_prefix=default_filename_prefix,
                        cleaned_last_id=cleaned_last_id, max_bytes=max_bytes,
                    )
                    if res_404.status == "no_new_bill":
                        return res_404
                return ConnectorResult(status="parse_error", error_message="Portal endpoint returned HTTP 404.")
            if initial.status_code != 200:
                return ConnectorResult(status="parse_error", error_message=f"Portal returned unexpected HTTP {initial.status_code}.")
            if not initial.body:
                return ConnectorResult(status="no_new_bill")

            if detect_binary_document(initial.body) is not None:
                return _finalize_single_document(
                    body=initial.body, raw_filename=_filename_from_headers(initial.headers),
                    fallback_prefix=default_filename_prefix, external_bill_id=_bill_id_from_headers(initial.headers),
                    cleaned_last_id=cleaned_last_id,
                )

            content_type = (initial.headers.get("content-type") or "").lower()
            stripped_body = initial.body.lstrip()
            if "json" in content_type or stripped_body.startswith(b"{"):
                return _handle_json_payload(
                    client, initial, default_filename_prefix=default_filename_prefix,
                    cleaned_last_id=cleaned_last_id, max_bytes=max_bytes,
                )
            if "html" in content_type or stripped_body[:15].lower().startswith((b"<!doctype", b"<html", b"<")):
                return _handle_html_payload(
                    client, initial, default_filename_prefix=default_filename_prefix,
                    cleaned_last_id=cleaned_last_id, max_bytes=max_bytes,
                )
            return ConnectorResult(status="parse_error", error_message="Unsupported portal response format.")
    except SsrfBlockedError:
        raise
    except _PayloadTooLargeError as exc:
        return ConnectorResult(status="parse_error", error_message=redact_sensitive_text(str(exc), sensitive_values))
    except httpx.HTTPError as exc:
        safe_msg = redact_sensitive_text(str(exc), sensitive_values)
        return ConnectorResult(status="parse_error", error_message=f"Portal transport error ({type(exc).__name__}): {safe_msg}")
