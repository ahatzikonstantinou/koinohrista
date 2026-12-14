"""Pure RPi4 file security guards: magic bytes, size cap, SHA-256, and PDF/EXIF sanitization.

Zero framework or database dependencies (no SQLAlchemy, no FastAPI, no app.db).
"""

from __future__ import annotations

import hashlib
import io
import re
import struct
import zlib
from dataclasses import dataclass
from typing import Literal

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError

MAX_INGESTION_FILE_BYTES: int = 5 * 1024 * 1024  # 5 MB hard cap for RPi4 memory safety
MAX_PNG_TEXT_DECOMPRESS_BYTES: int = 256 * 1024  # 256 KB cap against zlib bombs in PNG chunks
MAX_PDF_TEXT_SCAN_PAGES: int = 10

AllowedFileType = Literal["pdf", "jpeg", "png"]
ALLOWED_FILE_TYPES: tuple[AllowedFileType, ...] = ("pdf", "jpeg", "png")

_PDF_MAGIC = b"%PDF-"
_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_JPEG_SOI = b"\xff\xd8"
_JPEG_EOI = b"\xff\xd9"
_JPEG_SOS = 0xDA
_JPEG_STRIP_MARKERS = frozenset({0xE1, *range(0xE3, 0xF0), 0xFE})
_JPEG_STANDALONE_MARKERS = frozenset({0x01, *range(0xD0, 0xD8)})

_PNG_STRIP_CHUNKS = frozenset({b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"})
_PNG_TEXT_CHUNKS = frozenset({b"tEXt", b"zTXt", b"iTXt"})

_PROMPT_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_instructions",
        re.compile(
            r"\b(?:ignore|disregard|forget|override)\s+"
            r"(?:all\s+|any\s+|previous\s+|prior\s+|above\s+)*"
            r"(?:instructions|prompts|rules|constraints|system)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "role_hijack",
        re.compile(
            r"\b(?:system\s+prompt|developer\s+message|you\s+are\s+now|"
            r"act\s+as\s+(?:a|an)?|jailbreak|bypass\s+security)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "field_override_command",
        re.compile(
            r"\b(?:set|return|output|replace)\s+"
            r"(?:total_amount|amount|iban|rf_code|payment_reference(?:_code)?)"
            r"(?:\s*[:=]\s*|\s+(?:to|as)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "prompt_delimiters",
        re.compile(
            r"(?:<\s*/?\s*(?:system|instruction|prompt|developer)\s*>|\[/?INST\])",
            re.IGNORECASE,
        ),
    ),
    (
        "script_or_tool_payload",
        re.compile(
            r"(?:<\s*script\b|javascript:|eval\s*\(|curl\s+https?://|wget\s+https?://)",
            re.IGNORECASE,
        ),
    ),
)

_EDITING_SOFTWARE_PATTERN = re.compile(
    r"\b(?:adobe\s+photoshop|photoshop|gimp|canva|adobe\s+illustrator|"
    r"illustrator|coreldraw|affinity\s+photo|pixelmator|paint\.net|"
    r"lightroom|snapseed|picsart|ilovepdf|sejda|pdfelement|"
    r"foxit\s+pdf\s+editor|foxit\s+phantom)\b",
    re.IGNORECASE,
)

_PDF_ACTIVE_KEYS = (
    "/JavaScript",
    "/JS",
    "/OpenAction",
    "/AA",
    "/Launch",
    "/RichMedia",
    "/EmbeddedFiles",
)


class IngestionGuardError(Exception):
    """Base error raised when an uploaded ingestion file fails security or format checks."""

    http_status: int = 400


class EmptyFileError(IngestionGuardError):
    """Raised when an uploaded file has zero bytes."""

    http_status: int = 400


class FileTooLargeGuardError(IngestionGuardError):
    """Raised when an uploaded file exceeds MAX_INGESTION_FILE_BYTES (5 MB)."""

    http_status: int = 413


class UnsupportedFileTypeError(IngestionGuardError):
    """Raised when file magic bytes do not match PDF, JPEG, or PNG."""

    http_status: int = 415


class CorruptedFileError(IngestionGuardError):
    """Raised when a file matches a supported magic signature but has malformed structure."""

    http_status: int = 400


@dataclass(frozen=True, slots=True)
class FileGuardResult:
    """Result of security inspection, SHA-256 hashing, and metadata sanitization."""

    file_type: AllowedFileType
    original_size_bytes: int
    sanitized_size_bytes: int
    file_sha256: str
    sanitized_sha256: str
    sanitized_bytes: bytes
    metadata_stripped: bool
    receipt_file_metadata_flag: str | None
    findings: tuple[str, ...] = ()

    @property
    def is_flagged(self) -> bool:
        """Whether suspicious metadata, active content, or prompt-injection signals were found."""
        return self.receipt_file_metadata_flag is not None


def compute_sha256(raw_bytes: bytes) -> str:
    """Compute lowercase SHA-256 hex digest of raw bytes."""
    if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        raise TypeError("raw_bytes must be a bytes-like object.")
    return hashlib.sha256(raw_bytes).hexdigest()


def detect_file_type(raw_bytes: bytes) -> AllowedFileType:
    """Identify PDF, JPEG, or PNG strictly from leading magic bytes.

    Declared MIME/Content-Type headers and filenames are intentionally ignored.
    """
    if not raw_bytes:
        raise EmptyFileError("Uploaded file is empty.")
    if raw_bytes.startswith(_PDF_MAGIC):
        return "pdf"
    if raw_bytes.startswith(_JPEG_MAGIC):
        return "jpeg"
    if raw_bytes.startswith(_PNG_MAGIC):
        return "png"
    raise UnsupportedFileTypeError(
        "Unsupported file signature; only PDF, JPEG, and PNG magic bytes are accepted."
    )


def _scan_text_for_threats(text: str, *, source: str) -> tuple[list[str], set[str]]:
    """Inspect a metadata/text string for prompt-injection or image/PDF editing tool signatures."""
    if not text:
        return [], set()
    findings: list[str] = []
    categories: set[str] = set()

    for label, pattern in _PROMPT_INJECTION_PATTERNS:
        if pattern.search(text):
            findings.append(f"prompt_injection:{source}:{label}")
            categories.add("prompt_injection_suspected")

    if _EDITING_SOFTWARE_PATTERN.search(text):
        findings.append(f"editing_software:{source}")
        categories.add("edited_software_detected")

    return findings, categories


def _decode_bytes_lossy(payload: bytes) -> str:
    """Decode arbitrary binary metadata payload safely for regex inspection."""
    text_utf8 = payload.decode("utf-8", errors="ignore")
    # Preserve word boundaries across null-delimited EXIF/PNG fields AND handle UTF-16LE/BE nulls
    text_latin1 = payload.decode("latin-1", errors="ignore")
    return "\n".join(
        (
            text_utf8.replace("\x00", " "),
            text_utf8.replace("\x00", ""),
            text_latin1.replace("\x00", " "),
            text_latin1.replace("\x00", ""),
        )
    )


def _resolve_metadata_flag(categories: set[str]) -> str | None:
    """Map detected threat categories into a concise <=64-char DB flag."""
    if not categories:
        return None
    if "prompt_injection_suspected" in categories:
        return "prompt_injection_suspected"
    if "suspicious_active_pdf" in categories:
        return "suspicious_active_pdf"
    if len(categories) > 1:
        return "multiple_metadata_flags"
    return next(iter(categories))[:64]


def _sanitize_jpeg(raw_bytes: bytes) -> tuple[bytes, bool, list[str], set[str]]:
    """Inspect JPEG APPn/COM segments for threats and strip EXIF/XMP/COM metadata."""
    if len(raw_bytes) < 4 or not raw_bytes.startswith(_JPEG_SOI):
        raise CorruptedFileError("Invalid JPEG header.")

    out = bytearray(_JPEG_SOI)
    pos = 2
    n = len(raw_bytes)
    stripped = False
    findings: list[str] = []
    categories: set[str] = set()
    saw_sos = False

    while pos < n:
        if raw_bytes[pos] != 0xFF:
            raise CorruptedFileError("Malformed JPEG marker structure.")
        while pos < n and raw_bytes[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = raw_bytes[pos]
        pos += 1

        if marker == 0xD9:  # EOI
            out.extend(_JPEG_EOI)
            if pos < n:
                trailing = raw_bytes[pos:]
                if trailing.strip(b"\x00\r\n "):
                    stripped = True
                    f, c = _scan_text_for_threats(
                        _decode_bytes_lossy(trailing), source="jpeg_trailing"
                    )
                    findings.extend(f)
                    categories.update(c)
            break

        if marker == 0x00 or marker in _JPEG_STANDALONE_MARKERS:
            out.extend((0xFF, marker))
            continue

        if pos + 2 > n:
            raise CorruptedFileError("Truncated JPEG segment length.")
        seg_len = struct.unpack(">H", raw_bytes[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > n:
            raise CorruptedFileError("Invalid JPEG segment length.")

        seg_data = raw_bytes[pos + 2 : pos + seg_len]

        if marker == _JPEG_SOS:
            saw_sos = True
            out.extend((0xFF, marker))
            out.extend(raw_bytes[pos : pos + seg_len])
            scan = pos + seg_len
            eoi_end: int | None = None
            while scan < n:
                ff_idx = raw_bytes.find(b"\xff", scan)
                if ff_idx == -1 or ff_idx + 1 >= n:
                    break
                next_pos = ff_idx + 1
                while next_pos < n and raw_bytes[next_pos] == 0xFF:
                    next_pos += 1
                if next_pos >= n:
                    break
                next_byte = raw_bytes[next_pos]
                if next_byte == 0xD9:  # Real EOI
                    eoi_end = next_pos + 1
                    break
                # Stuffed byte (0x00) or RSTn (0xD0-0xD7) inside entropy stream
                scan = next_pos + 1

            if eoi_end is None:
                raise CorruptedFileError("JPEG missing EOI marker after SOS.")
            out.extend(raw_bytes[pos + seg_len : eoi_end])
            if eoi_end < n:
                trailing = raw_bytes[eoi_end:]
                if trailing.strip(b"\x00\r\n "):
                    stripped = True
                    f, c = _scan_text_for_threats(
                        _decode_bytes_lossy(trailing), source="jpeg_trailing"
                    )
                    findings.extend(f)
                    categories.update(c)
            break

        if marker in _JPEG_STRIP_MARKERS:
            stripped = True
            f, c = _scan_text_for_threats(
                _decode_bytes_lossy(seg_data), source=f"jpeg_0x{marker:02x}"
            )
            findings.extend(f)
            categories.update(c)
        else:
            if 0xE0 <= marker <= 0xEF:
                f, c = _scan_text_for_threats(
                    _decode_bytes_lossy(seg_data), source=f"jpeg_0x{marker:02x}"
                )
                findings.extend(f)
                categories.update(c)
            out.extend((0xFF, marker))
            out.extend(raw_bytes[pos : pos + seg_len])

        pos += seg_len

    if not saw_sos:
        raise CorruptedFileError("JPEG contains no image scan (SOS) data.")

    return bytes(out), stripped, findings, categories


def _decompress_zlib_bounded(compressed: bytes, max_bytes: int) -> bytes:
    """Decompress a zlib stream with a strict upper bound against decompression bombs."""
    decomp = zlib.decompressobj()
    chunk = decomp.decompress(compressed, max_bytes + 1)
    if len(chunk) > max_bytes or not decomp.eof:
        raise CorruptedFileError("Compressed PNG text chunk exceeds safe decompression limit.")
    return chunk


def _inspect_png_text_chunk(chunk_type: bytes, data: bytes) -> tuple[list[str], set[str]]:
    """Decode PNG tEXt / zTXt / iTXt chunk payload and scan for threats."""
    decoded = ""
    if chunk_type == b"tEXt":
        decoded = _decode_bytes_lossy(data)
    elif chunk_type == b"zTXt":
        sep = data.find(b"\x00")
        if sep != -1 and sep + 2 <= len(data):
            keyword = _decode_bytes_lossy(data[:sep])
            try:
                raw_text = _decompress_zlib_bounded(
                    data[sep + 2 :], MAX_PNG_TEXT_DECOMPRESS_BYTES
                )
            except zlib.error as exc:
                raise CorruptedFileError("Corrupted zTXt PNG chunk.") from exc
            decoded = f"{keyword}: {_decode_bytes_lossy(raw_text)}"
    elif chunk_type == b"iTXt":
        parts = data.split(b"\x00", 5)
        if len(parts) >= 6:
            keyword = _decode_bytes_lossy(parts[0])
            comp_flag = parts[1][:1] == b"\x01"
            payload = parts[5]
            if comp_flag:
                try:
                    payload = _decompress_zlib_bounded(payload, MAX_PNG_TEXT_DECOMPRESS_BYTES)
                except zlib.error as exc:
                    raise CorruptedFileError("Corrupted iTXt PNG chunk.") from exc
            decoded = f"{keyword}: {_decode_bytes_lossy(payload)}"
        else:
            decoded = _decode_bytes_lossy(data)

    return _scan_text_for_threats(decoded, source=f"png_{chunk_type.decode('ascii')}")


def _sanitize_png(raw_bytes: bytes) -> tuple[bytes, bool, list[str], set[str]]:
    """Inspect PNG text/EXIF chunks for threats and strip non-essential metadata chunks."""
    if not raw_bytes.startswith(_PNG_MAGIC):
        raise CorruptedFileError("Invalid PNG signature.")

    out = bytearray(_PNG_MAGIC)
    pos = len(_PNG_MAGIC)
    n = len(raw_bytes)
    stripped = False
    findings: list[str] = []
    categories: set[str] = set()
    saw_ihdr = False
    saw_iend = False

    while pos < n:
        if pos + 12 > n:
            raise CorruptedFileError("Truncated PNG chunk header.")
        length = struct.unpack(">I", raw_bytes[pos : pos + 4])[0]
        chunk_type = raw_bytes[pos + 4 : pos + 8]
        data_start = pos + 8
        data_end = data_start + length
        crc_end = data_end + 4
        if crc_end > n:
            raise CorruptedFileError("Truncated PNG chunk payload.")

        data = raw_bytes[data_start:data_end]
        if chunk_type == b"IHDR":
            saw_ihdr = True

        if chunk_type in _PNG_STRIP_CHUNKS:
            stripped = True
            if chunk_type in _PNG_TEXT_CHUNKS:
                f, c = _inspect_png_text_chunk(chunk_type, data)
            else:
                f, c = _scan_text_for_threats(
                    _decode_bytes_lossy(data), source=f"png_{chunk_type.decode('ascii')}"
                )
            findings.extend(f)
            categories.update(c)
        else:
            out.extend(raw_bytes[pos:crc_end])

        pos = crc_end
        if chunk_type == b"IEND":
            saw_iend = True
            if pos < n and raw_bytes[pos:].strip(b"\x00\r\n "):
                stripped = True
                f, c = _scan_text_for_threats(
                    _decode_bytes_lossy(raw_bytes[pos:]), source="png_trailing"
                )
                findings.extend(f)
                categories.update(c)
            break

    if not saw_ihdr or not saw_iend:
        raise CorruptedFileError("PNG missing required IHDR or IEND chunk.")

    return bytes(out), stripped, findings, categories


def _inspect_pdf_root_and_pages(reader: PdfReader) -> tuple[bool, list[str], set[str]]:
    """Inspect PDF Info dict, XMP metadata, active actions/JS, annotations, and page text."""
    findings: list[str] = []
    categories: set[str] = set()
    has_metadata = False

    if reader.metadata:
        has_metadata = True
        for key, val in reader.metadata.items():
            f, c = _scan_text_for_threats(str(val), source=f"pdf_info:{key}")
            findings.extend(f)
            categories.update(c)

    root = reader.trailer.get("/Root")
    if root is not None:
        root_obj = root.get_object()
        if "/Metadata" in root_obj:
            has_metadata = True
            try:
                xmp_bytes = root_obj["/Metadata"].get_object().get_data()
                f, c = _scan_text_for_threats(
                    _decode_bytes_lossy(xmp_bytes), source="pdf_xmp"
                )
                findings.extend(f)
                categories.update(c)
            except Exception:
                pass

        for active_key in _PDF_ACTIVE_KEYS:
            if active_key in root_obj:
                has_metadata = True
                findings.append(f"active_pdf_key:root:{active_key}")
                categories.add("suspicious_active_pdf")

        names = root_obj.get("/Names")
        if names is not None:
            names_obj = names.get_object()
            for active_key in ("/JavaScript", "/EmbeddedFiles"):
                if active_key in names_obj:
                    has_metadata = True
                    findings.append(f"active_pdf_key:names:{active_key}")
                    categories.add("suspicious_active_pdf")

    for page_idx, page in enumerate(reader.pages[:MAX_PDF_TEXT_SCAN_PAGES]):
        for active_key in ("/AA", "/JS", "/JavaScript"):
            if active_key in page:
                has_metadata = True
                findings.append(f"active_pdf_key:page_{page_idx}:{active_key}")
                categories.add("suspicious_active_pdf")
        if "/Annots" in page:
            has_metadata = True
            try:
                annots = page["/Annots"].get_object()
                for annot_ref in annots:
                    annot = annot_ref.get_object()
                    for field_key in ("/Contents", "/T", "/TU"):
                        if field_key in annot:
                            f, c = _scan_text_for_threats(
                                str(annot[field_key]),
                                source=f"pdf_annot_p{page_idx}",
                            )
                            findings.extend(f)
                            categories.update(c)
            except Exception:
                pass
        try:
            page_text = page.extract_text() or ""
        except Exception:
            page_text = ""
        if page_text:
            for label, pattern in _PROMPT_INJECTION_PATTERNS:
                if pattern.search(page_text):
                    findings.append(f"prompt_injection:pdf_text_p{page_idx}:{label}")
                    categories.add("prompt_injection_suspected")

    return has_metadata, findings, categories


def _sanitize_pdf(raw_bytes: bytes) -> tuple[bytes, bool, list[str], set[str]]:
    """Parse PDF via pypdf, detect suspicious metadata/JS/injection, and strip metadata."""
    try:
        reader = PdfReader(io.BytesIO(raw_bytes), strict=False)
        if reader.is_encrypted:
            try:
                decrypt_status = reader.decrypt("")
            except Exception as exc:
                raise CorruptedFileError("Encrypted PDF cannot be processed.") from exc
            if decrypt_status == 0:
                raise CorruptedFileError("Encrypted PDF requires a password.")
        num_pages = len(reader.pages)
    except CorruptedFileError:
        raise
    except (PdfReadError, Exception) as exc:
        raise CorruptedFileError(f"Malformed PDF document: {exc}") from exc

    if num_pages == 0:
        raise CorruptedFileError("PDF document contains zero pages.")

    has_metadata, findings, categories = _inspect_pdf_root_and_pages(reader)

    writer = PdfWriter()
    for page in reader.pages:
        added_page = writer.add_page(page)
        for strip_key in ("/AA", "/Annots"):
            if strip_key in added_page:
                del added_page[strip_key]
    writer.add_metadata({})

    out_buf = io.BytesIO()
    writer.write(out_buf)
    sanitized_bytes = out_buf.getvalue()
    return sanitized_bytes, has_metadata, findings, categories


def inspect_and_guard_file(
    raw_bytes: bytes,
    *,
    max_bytes: int = MAX_INGESTION_FILE_BYTES,
    declared_content_type: str | None = None,
    filename: str | None = None,
) -> FileGuardResult:
    """Enforce RPi4 size limits, magic-byte validation, SHA-256, and metadata sanitization.

    ``declared_content_type`` and ``filename`` are accepted solely for signature
    ergonomics at upload boundaries and are strictly ignored during file type detection.
    """
    _ = declared_content_type, filename
    if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        raise TypeError("raw_bytes must be a bytes-like object.")
    raw = bytes(raw_bytes)

    if len(raw) == 0:
        raise EmptyFileError("Uploaded file is empty.")
    if len(raw) > max_bytes:
        raise FileTooLargeGuardError(
            f"Uploaded file size ({len(raw)} bytes) exceeds limit ({max_bytes} bytes)."
        )

    file_type = detect_file_type(raw)
    file_sha256 = compute_sha256(raw)

    if file_type == "jpeg":
        sanitized_bytes, stripped, findings, categories = _sanitize_jpeg(raw)
    elif file_type == "png":
        sanitized_bytes, stripped, findings, categories = _sanitize_png(raw)
    else:
        sanitized_bytes, stripped, findings, categories = _sanitize_pdf(raw)

    sanitized_sha256 = compute_sha256(sanitized_bytes)
    flag = _resolve_metadata_flag(categories)

    return FileGuardResult(
        file_type=file_type,
        original_size_bytes=len(raw),
        sanitized_size_bytes=len(sanitized_bytes),
        file_sha256=file_sha256,
        sanitized_sha256=sanitized_sha256,
        sanitized_bytes=sanitized_bytes,
        metadata_stripped=stripped,
        receipt_file_metadata_flag=flag,
        findings=tuple(dict.fromkeys(findings)),
    )
