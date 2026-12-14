"""Unified FOSS spreadsheet reader (.xlsx, .ods, .xls) and DoS/Zip-Bomb guards.

Zero database or web-framework dependencies.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, BinaryIO

import openpyxl
import xlrd
from odf import teletype
from odf.namespaces import TABLENS
from odf.opendocument import load as load_ods
from odf.table import Table
from odf.text import P

from app.importer._cell_parsers import (
    SPREADSHEET_ERROR_TOKENS,
    clean_cell_value,
    is_spreadsheet_error,
    parse_bool_cell,
    parse_date_cell,
    parse_decimal_cell,
)

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_UNCOMPRESSED_ZIP_BYTES = 50 * 1024 * 1024  # 50 MB
MAX_ROWS_PER_SHEET = 5_000
MAX_COLS_PER_ROW = 256


class ImporterError(Exception):
    """Base exception for importer reading, validation, and commit errors."""

    http_status: int = 400


class SpreadsheetReadError(ImporterError):
    """Base exception for spreadsheet file parsing and security checks."""

    http_status: int = 400


class SpreadsheetFormatError(SpreadsheetReadError):
    """Raised when the uploaded spreadsheet has an unsupported or corrupted format."""

    http_status: int = 400


class SpreadsheetSecurityError(SpreadsheetReadError):
    """Raised when a spreadsheet violates DoS, Zip Bomb, or size limits."""

    http_status: int = 413


class FileTooLargeError(SpreadsheetSecurityError):
    """Raised when the raw uploaded spreadsheet exceeds MAX_UPLOAD_BYTES."""


class ZipBombError(SpreadsheetSecurityError):
    """Raised when an archive exceeds MAX_UNCOMPRESSED_ZIP_BYTES."""


class MaxRowsExceededError(SpreadsheetSecurityError):
    """Raised when a worksheet exceeds MAX_ROWS_PER_SHEET."""


@dataclass(frozen=True, slots=True)
class RawSheet:
    """Normalized 2D cell grid for a single worksheet."""

    name: str
    rows: tuple[tuple[Any, ...], ...]
    is_hidden: bool = False

    @property
    def row_count(self) -> int:
        return len(self.rows)


@dataclass(frozen=True, slots=True)
class RawWorkbook:
    """Normalized workbook containing all worksheets read from a spreadsheet file."""

    source_format: str
    filename: str
    sheets: tuple[RawSheet, ...]

    @property
    def sheet_names(self) -> tuple[str, ...]:
        return tuple(sheet.name for sheet in self.sheets)

    def get_sheet(self, name: str) -> RawSheet | None:
        for sheet in self.sheets:
            if sheet.name == name:
                return sheet
        return None


def _trim_trailing_empty(cells: list[Any]) -> tuple[Any, ...]:
    end = len(cells)
    while end > 0 and cells[end - 1] is None:
        end -= 1
    return tuple(cells[:end])


def _read_raw_bytes(
    source: bytes | bytearray | Path | str | BinaryIO,
    *,
    filename: str | None,
    max_bytes: int,
) -> tuple[bytes, str]:
    if isinstance(source, (bytes, bytearray)):
        raw = bytes(source)
        if len(raw) > max_bytes:
            raise FileTooLargeError(
                f"Spreadsheet file exceeds maximum allowed size of {max_bytes} bytes"
            )
        return raw, filename or "workbook"

    if isinstance(source, (str, Path)):
        path = Path(source)
        if not path.is_file():
            raise SpreadsheetFormatError(f"Spreadsheet file not found: {path}")
        if path.stat().st_size > max_bytes:
            raise FileTooLargeError(
                f"Spreadsheet file exceeds maximum allowed size of {max_bytes} bytes"
            )
        raw = path.read_bytes()
        if len(raw) > max_bytes:
            raise FileTooLargeError(
                f"Spreadsheet file exceeds maximum allowed size of {max_bytes} bytes"
            )
        return raw, filename or path.name

    if hasattr(source, "read"):
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = source.read(65536)
            if not chunk:
                break
            if not isinstance(chunk, (bytes, bytearray)):
                raise SpreadsheetFormatError("Binary stream required to read spreadsheet")
            total += len(chunk)
            if total > max_bytes:
                raise FileTooLargeError(
                    f"Spreadsheet file exceeds maximum allowed size of {max_bytes} bytes"
                )
            chunks.append(bytes(chunk))
        resolved_name = filename or getattr(source, "name", "workbook")
        return b"".join(chunks), str(resolved_name)

    raise SpreadsheetFormatError(f"Unsupported spreadsheet source type: {type(source).__name__}")


def _detect_format(data: bytes, filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext == ".xlsm":
        raise SpreadsheetFormatError("Macro-enabled workbooks (.xlsm) are not supported")
    if ext in (".xlsx", ".ods", ".xls"):
        return ext.lstrip(".")

    if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "xls"

    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            names = set(zf.namelist())
            if "mimetype" in names:
                mime = zf.read("mimetype").decode("utf-8", errors="ignore").strip()
                if "opendocument.spreadsheet" in mime:
                    return "ods"
            if "xl/workbook.xml" in names or "[Content_Types].xml" in names:
                return "xlsx"

    raise SpreadsheetFormatError(
        f"Unsupported or unrecognized spreadsheet format for '{filename}'"
    )


def _validate_zip_limits(data: bytes, *, max_uncompressed_bytes: int) -> None:
    """Guard against ZIP bombs by validating both header and actual streamed decompressed size."""
    bio = io.BytesIO(data)
    if not zipfile.is_zipfile(bio):
        raise SpreadsheetFormatError("Archive is not a valid ZIP-based spreadsheet (.xlsx/.ods)")
    bio.seek(0)

    try:
        with zipfile.ZipFile(bio, "r") as zf:
            declared_total = sum(info.file_size for info in zf.infolist())
            if declared_total > max_uncompressed_bytes:
                raise ZipBombError(
                    f"Uncompressed archive size ({declared_total} bytes) exceeds "
                    f"limit of {max_uncompressed_bytes} bytes"
                )

            actual_total = 0
            for info in zf.infolist():
                if info.is_dir():
                    continue
                with zf.open(info, "r") as member:
                    while True:
                        chunk = member.read(65536)
                        if not chunk:
                            break
                        actual_total += len(chunk)
                        if actual_total > max_uncompressed_bytes:
                            raise ZipBombError(
                                f"Uncompressed archive size exceeds limit of "
                                f"{max_uncompressed_bytes} bytes"
                            )
    except zipfile.BadZipFile as exc:
        raise SpreadsheetFormatError("Corrupted ZIP-based spreadsheet archive") from exc


def _read_xlsx(data: bytes, *, filename: str, max_rows: int) -> RawWorkbook:
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise SpreadsheetFormatError(f"Failed to read .xlsx workbook: {exc}") from exc

    sheets: list[RawSheet] = []
    try:
        for ws in wb.worksheets:
            rows: list[tuple[Any, ...]] = []
            pending_empty_rows = 0
            for row_idx, raw_row in enumerate(ws.iter_rows(values_only=True), start=1):
                cleaned_row = _trim_trailing_empty(
                    [clean_cell_value(cell) for cell in raw_row[:MAX_COLS_PER_ROW]]
                )
                if not cleaned_row:
                    pending_empty_rows += 1
                    continue

                if row_idx > max_rows or (len(rows) + pending_empty_rows + 1) > max_rows:
                    raise MaxRowsExceededError(
                        f"Worksheet '{ws.title}' exceeds maximum of {max_rows} rows"
                    )
                if pending_empty_rows:
                    rows.extend(() for _ in range(pending_empty_rows))
                    pending_empty_rows = 0
                rows.append(cleaned_row)

            sheets.append(
                RawSheet(
                    name=ws.title,
                    rows=tuple(rows),
                    is_hidden=(ws.sheet_state != "visible"),
                )
            )
    finally:
        wb.close()

    return RawWorkbook(source_format="xlsx", filename=filename, sheets=tuple(sheets))


def _iter_ods_rows(node: Any) -> list[Any]:
    result: list[Any] = []
    for child in node.childNodes:
        if child.qname == (TABLENS, "table-row"):
            result.append(child)
        elif child.qname in ((TABLENS, "table-header-rows"), (TABLENS, "table-row-group")):
            result.extend(_iter_ods_rows(child))
    return result


def _extract_ods_cell_value(cell: Any) -> Any:
    val_type = cell.getAttribute("valuetype")
    paragraphs = cell.getElementsByType(P)
    text_value = "\n".join(teletype.extractText(p) for p in paragraphs).strip()

    if text_value and is_spreadsheet_error(text_value):
        return None

    if val_type in ("float", "currency", "percentage"):
        raw_num = cell.getAttribute("value")
        if raw_num is not None:
            try:
                return Decimal(str(raw_num))
            except InvalidOperation:
                return clean_cell_value(text_value)
    elif val_type == "date":
        raw_date = cell.getAttribute("datevalue")
        if raw_date:
            try:
                return parse_date_cell(str(raw_date))
            except ValueError:
                return clean_cell_value(text_value)
    elif val_type == "boolean":
        raw_bool = cell.getAttribute("booleanvalue")
        if raw_bool is not None:
            return str(raw_bool).lower() == "true"

    return clean_cell_value(text_value)


def _read_ods(data: bytes, *, filename: str, max_rows: int) -> RawWorkbook:
    try:
        doc = load_ods(io.BytesIO(data))
    except Exception as exc:
        raise SpreadsheetFormatError(f"Failed to read .ods workbook: {exc}") from exc

    sheets: list[RawSheet] = []
    for table in doc.spreadsheet.getElementsByType(Table):
        sheet_name = str(table.getAttribute("name") or "")
        rows: list[tuple[Any, ...]] = []
        pending_empty_rows = 0

        for row_node in _iter_ods_rows(table):
            row_repeat_raw = row_node.getAttribute("numberrowsrepeated")
            row_repeat = max(1, int(row_repeat_raw)) if row_repeat_raw else 1

            raw_cells: list[Any] = []
            for cell_node in row_node.childNodes:
                if cell_node.qname not in (
                    (TABLENS, "table-cell"),
                    (TABLENS, "covered-table-cell"),
                ):
                    continue
                col_repeat_raw = cell_node.getAttribute("numbercolumnsrepeated")
                col_repeat = max(1, int(col_repeat_raw)) if col_repeat_raw else 1
                cell_val = (
                    _extract_ods_cell_value(cell_node)
                    if cell_node.qname == (TABLENS, "table-cell")
                    else None
                )
                remaining_cap = MAX_COLS_PER_ROW - len(raw_cells)
                if remaining_cap <= 0:
                    break
                if cell_val is None and col_repeat > remaining_cap:
                    raw_cells.extend([None] * remaining_cap)
                    break
                raw_cells.extend([cell_val] * min(col_repeat, remaining_cap))

            cleaned_row = _trim_trailing_empty(raw_cells)
            if not cleaned_row:
                pending_empty_rows += row_repeat
                continue

            if (len(rows) + pending_empty_rows + row_repeat) > max_rows:
                raise MaxRowsExceededError(
                    f"Worksheet '{sheet_name}' exceeds maximum of {max_rows} rows"
                )
            if pending_empty_rows:
                rows.extend(() for _ in range(pending_empty_rows))
                pending_empty_rows = 0
            for _ in range(row_repeat):
                rows.append(cleaned_row)

        sheets.append(RawSheet(name=sheet_name, rows=tuple(rows), is_hidden=False))

    return RawWorkbook(source_format="ods", filename=filename, sheets=tuple(sheets))


def _read_xls(data: bytes, *, filename: str, max_rows: int) -> RawWorkbook:
    try:
        wb = xlrd.open_workbook(file_contents=data)
    except Exception as exc:
        raise SpreadsheetFormatError(f"Failed to read .xls workbook: {exc}") from exc

    sheets: list[RawSheet] = []
    for sheet in wb.sheets():
        rows: list[tuple[Any, ...]] = []
        pending_empty_rows = 0
        for r_idx in range(sheet.nrows):
            row_cells: list[Any] = []
            for c_idx in range(min(sheet.ncols, MAX_COLS_PER_ROW)):
                cell = sheet.cell(r_idx, c_idx)
                if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
                    val: Any = None
                elif cell.ctype == xlrd.XL_CELL_TEXT:
                    val = clean_cell_value(cell.value)
                elif cell.ctype == xlrd.XL_CELL_NUMBER:
                    num = float(cell.value)
                    val = int(num) if num.is_integer() else Decimal(str(num))
                elif cell.ctype == xlrd.XL_CELL_DATE:
                    val = xlrd.xldate_as_datetime(cell.value, wb.datemode)
                elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    val = bool(cell.value)
                else:
                    val = clean_cell_value(cell.value)
                row_cells.append(val)

            cleaned_row = _trim_trailing_empty(row_cells)
            if not cleaned_row:
                pending_empty_rows += 1
                continue

            if (len(rows) + pending_empty_rows + 1) > max_rows:
                raise MaxRowsExceededError(
                    f"Worksheet '{sheet.name}' exceeds maximum of {max_rows} rows"
                )
            if pending_empty_rows:
                rows.extend(() for _ in range(pending_empty_rows))
                pending_empty_rows = 0
            rows.append(cleaned_row)

        sheets.append(
            RawSheet(
                name=sheet.name,
                rows=tuple(rows),
                is_hidden=(sheet.visibility != 0),
            )
        )

    return RawWorkbook(source_format="xls", filename=filename, sheets=tuple(sheets))


def read_spreadsheet(
    source: bytes | bytearray | Path | str | BinaryIO,
    *,
    filename: str | None = None,
    max_bytes: int = MAX_UPLOAD_BYTES,
    max_uncompressed_bytes: int = MAX_UNCOMPRESSED_ZIP_BYTES,
    max_rows: int = MAX_ROWS_PER_SHEET,
) -> RawWorkbook:
    """Read an `.xlsx`, `.ods`, or `.xls` spreadsheet into a normalized `RawWorkbook`.

    Enforces RPi4 RAM protection guards (file size <= 10MB, uncompressed ZIP <= 50MB,
    rows per sheet <= 5,000) before and during parsing.
    """
    raw_bytes, resolved_filename = _read_raw_bytes(source, filename=filename, max_bytes=max_bytes)
    fmt = _detect_format(raw_bytes, resolved_filename)

    if fmt in ("xlsx", "ods"):
        _validate_zip_limits(raw_bytes, max_uncompressed_bytes=max_uncompressed_bytes)

    if fmt == "xlsx":
        return _read_xlsx(raw_bytes, filename=resolved_filename, max_rows=max_rows)
    if fmt == "ods":
        return _read_ods(raw_bytes, filename=resolved_filename, max_rows=max_rows)
    if fmt == "xls":
        return _read_xls(raw_bytes, filename=resolved_filename, max_rows=max_rows)

    raise SpreadsheetFormatError(f"Unsupported spreadsheet format: {fmt}")


__all__ = [
    "MAX_UPLOAD_BYTES",
    "MAX_UNCOMPRESSED_ZIP_BYTES",
    "MAX_ROWS_PER_SHEET",
    "MAX_COLS_PER_ROW",
    "SPREADSHEET_ERROR_TOKENS",
    "ImporterError",
    "SpreadsheetReadError",
    "SpreadsheetFormatError",
    "SpreadsheetSecurityError",
    "FileTooLargeError",
    "ZipBombError",
    "MaxRowsExceededError",
    "RawSheet",
    "RawWorkbook",
    "is_spreadsheet_error",
    "clean_cell_value",
    "parse_decimal_cell",
    "parse_date_cell",
    "parse_bool_cell",
    "read_spreadsheet",
]
