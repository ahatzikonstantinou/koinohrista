"""Pure IMAP S-expression BODYSTRUCTURE, RFC822.SIZE, and MIME attachment helpers.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import email
import email.policy
import re
from typing import Any

from app.plugins.bill_connectors._portal_helpers import (
    detect_binary_document,
    sanitize_attachment_filename,
)
from app.plugins.bill_connectors.base import ConnectorAttachment

_ALLOWED_EXTENSIONS: tuple[str, ...] = (".pdf", ".jpg", ".jpeg", ".png")
_ALLOWED_MIME_TYPES: frozenset[str] = frozenset(
    {"application/pdf", "image/jpeg", "image/jpg", "image/png"}
)
_RFC822_SIZE_RE = re.compile(rb"RFC822\.SIZE\s+(\d+)", re.IGNORECASE)
_BODYSTRUCTURE_TOKEN_RE = re.compile(rb"BODYSTRUCTURE\s+(.*)$", re.IGNORECASE | re.DOTALL)


def tokenize_imap_sexpr(data: bytes) -> list[str]:
    """Tokenize an IMAP S-expression starting at the outer opening parenthesis."""
    tokens: list[str] = []
    i = 0
    n = len(data)
    depth = 0
    while i < n:
        ch = data[i:i + 1]
        if ch in b" \t\r\n":
            i += 1
        elif ch == b"(":
            tokens.append("(")
            depth += 1
            i += 1
        elif ch == b")":
            tokens.append(")")
            depth -= 1
            i += 1
            if depth <= 0 and tokens:
                break
        elif ch == b'"':
            i += 1
            buf = bytearray()
            while i < n:
                c = data[i:i + 1]
                if c == b"\\" and i + 1 < n:
                    buf.extend(data[i + 1:i + 2])
                    i += 2
                elif c == b'"':
                    i += 1
                    break
                else:
                    buf.extend(c)
                    i += 1
            tokens.append(bytes(buf).decode("utf-8", errors="ignore"))
        elif ch == b"{":
            end_brace = data.find(b"}", i + 1)
            if end_brace != -1 and data[i + 1:end_brace].isdigit():
                lit_len = int(data[i + 1:end_brace])
                start = end_brace + 1
                if data[start:start + 2] == b"\r\n":
                    start += 2
                elif data[start:start + 1] == b"\n":
                    start += 1
                tokens.append(data[start:start + lit_len].decode("utf-8", errors="ignore"))
                i = start + lit_len
                continue
            tokens.append("{")
            i += 1
        else:
            j = i
            while j < n and data[j:j + 1] not in b" \t\r\n()\"":
                j += 1
            tokens.append(data[i:j].decode("ascii", errors="ignore"))
            i = j
    return tokens


def parse_sexpr_list(tokens: list[str], idx: int = 0) -> tuple[Any, int]:
    """Parse a tokenized IMAP S-expression into nested Python lists."""
    if idx >= len(tokens) or tokens[idx] != "(":
        return None, idx
    idx += 1
    items: list[Any] = []
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == ")":
            return items, idx + 1
        if tok == "(":
            sub, idx = parse_sexpr_list(tokens, idx)
            items.append(sub)
        else:
            items.append(None if tok.upper() == "NIL" else tok)
            idx += 1
    return items, idx


def _extract_plist_filename(plist: Any) -> str | None:
    if not isinstance(plist, list):
        return None
    for idx in range(0, len(plist) - 1, 2):
        key = str(plist[idx] or "").strip().lower()
        if key in ("filename", "name") and plist[idx + 1] is not None:
            return str(plist[idx + 1]).strip()
    return None


def collect_bodystructure_parts(node: Any, out: list[tuple[str, str, int, str | None]]) -> None:
    """Recursively flatten leaf MIME parts ``(media_type, encoding, octets, filename)``."""
    if not isinstance(node, list) or not node:
        return
    if isinstance(node[0], list):
        for child in node:
            if isinstance(child, list):
                collect_bodystructure_parts(child, out)
        return
    if len(node) < 7 or not isinstance(node[0], str) or not isinstance(node[1], str):
        return
    media_type = f"{node[0].strip()}/{node[1].strip()}".lower()
    if media_type == "message/rfc822" and len(node) > 8 and isinstance(node[8], list):
        collect_bodystructure_parts(node[8], out)
        return
    encoding = str(node[5] or "").strip().lower()
    try:
        octets = int(str(node[6]))
    except (TypeError, ValueError):
        return
    filename = _extract_plist_filename(node[2])
    if not filename and len(node) >= 9 and isinstance(node[8], list):
        disp = node[8]
        if len(disp) >= 2 and isinstance(disp[1], list):
            filename = _extract_plist_filename(disp[1])
    out.append((media_type, encoding, max(0, octets), filename))


def _is_candidate_bill_part(media_type: str, filename: str | None) -> bool:
    if media_type in _ALLOWED_MIME_TYPES:
        return True
    if media_type == "application/octet-stream" and filename:
        return filename.lower().endswith(_ALLOWED_EXTENSIONS)
    return False


def _estimate_decoded_size(octets: int, encoding: str) -> int:
    return (octets * 3) // 4 if encoding == "base64" else octets


def extract_fetch_blobs(fetch_data: Any) -> tuple[bytes, list[bytes]]:
    """Separate IMAP response metadata descriptors from literal byte payloads."""
    meta_chunks: list[bytes] = []
    literal_blobs: list[bytes] = []
    if not isinstance(fetch_data, list):
        return b"", literal_blobs
    for item in fetch_data:
        if isinstance(item, tuple) and len(item) >= 2:
            if isinstance(item[0], (bytes, bytearray)):
                meta_chunks.append(bytes(item[0]))
            for extra in item[1:]:
                if isinstance(extra, (bytes, bytearray)):
                    literal_blobs.append(bytes(extra))
        elif isinstance(item, (bytes, bytearray)):
            meta_chunks.append(bytes(item))
    return b" ".join(meta_chunks), literal_blobs


def inspect_preflight_metadata(
    fetch_data: Any,
    *,
    max_bytes: int,
    sender_filter: str | None,
    subject_filter: str | None,
) -> tuple[bool, bool]:
    """Evaluate pre-download ``RFC822.SIZE``, ``BODYSTRUCTURE``, and header filters.

    Returns ``(should_download_body, oversized_detected)``.
    """
    meta_bytes, literal_blobs = extract_fetch_blobs(fetch_data)

    if sender_filter or subject_filter:
        header_blob = b"\r\n".join(blob for blob in literal_blobs if b":" in blob)
        if header_blob:
            hdr_msg = email.message_from_bytes(header_blob, policy=email.policy.default)
            if sender_filter and sender_filter.lower() not in str(hdr_msg.get("From") or "").lower():
                return False, False
            if subject_filter and subject_filter.lower() not in str(hdr_msg.get("Subject") or "").lower():
                return False, False

    size_match = _RFC822_SIZE_RE.search(meta_bytes)
    rfc822_size = int(size_match.group(1)) if size_match else None
    hard_message_ceiling = ((max_bytes * 4) // 3) + 1_048_576

    bs_match = _BODYSTRUCTURE_TOKEN_RE.search(meta_bytes)
    parts: list[tuple[str, str, int, str | None]] = []
    if bs_match:
        bs_start = bs_match.group(1).lstrip()
        if bs_start.startswith(b"("):
            parsed_tree, _ = parse_sexpr_list(tokenize_imap_sexpr(bs_start), 0)
            collect_bodystructure_parts(parsed_tree, parts)

    if parts:
        candidates = [p for p in parts if _is_candidate_bill_part(p[0], p[3])]
        if not candidates:
            return False, False
        if rfc822_size is not None and rfc822_size > hard_message_ceiling:
            return False, True
        within_cap = [
            p for p in candidates
            if _estimate_decoded_size(p[2], p[1]) <= max_bytes
            and p[2] <= ((max_bytes * 4) // 3) + 4096
        ]
        if not within_cap:
            return False, True
        return True, False

    if rfc822_size is not None and rfc822_size > max_bytes:
        return False, True
    return True, False


def extract_email_attachments(
    raw_email: bytes,
    *,
    uid: int,
    bill_id: str,
    max_bytes: int,
    sender_filter: str | None,
    subject_filter: str | None,
) -> tuple[list[ConnectorAttachment], bool]:
    """Parse raw RFC822 bytes and extract validated PDF/JPEG/PNG attachments <= ``max_bytes``."""
    msg = email.message_from_bytes(raw_email, policy=email.policy.default)
    if sender_filter and sender_filter.lower() not in str(msg.get("From") or "").lower():
        return [], False
    if subject_filter and subject_filter.lower() not in str(msg.get("Subject") or "").lower():
        return [], False

    found: list[ConnectorAttachment] = []
    oversized = False
    for part in msg.walk():
        if part.is_multipart():
            continue
        mime = (part.get_content_type() or "").lower()
        raw_filename = part.get_filename()
        is_text_body = mime in ("text/plain", "text/html", "text/calendar")
        if is_text_body and not (raw_filename and raw_filename.lower().endswith(_ALLOWED_EXTENSIONS)):
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, (bytes, bytearray)):
            continue
        body = bytes(payload)
        if len(body) > max_bytes:
            oversized = True
            continue
        detected = detect_binary_document(body)
        if detected is None:
            continue
        content_type, ext = detected
        safe_name = sanitize_attachment_filename(
            raw_filename, fallback_prefix=f"email_{uid}", extension=ext
        )
        found.append(
            ConnectorAttachment(
                filename=safe_name,
                content=body,
                content_type=content_type,
                external_bill_id=bill_id,
            )
        )
    if len(found) > 1:
        found = [
            ConnectorAttachment(
                filename=att.filename,
                content=att.content,
                content_type=att.content_type,
                external_bill_id=f"{bill_id}#{idx}",
            )
            for idx, att in enumerate(found, start=1)
        ]
    return found, oversized
