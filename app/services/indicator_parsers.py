"""Normalize public indicator documents using declarative Country Pack mappings."""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from hashlib import sha256
from html.parser import HTMLParser
from io import BytesIO, StringIO
from unicodedata import normalize
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from app.countries.rental_policy import IndicatorMapping, IndicatorMetric, IndicatorSourceProfile
from app.services.indicator_fetcher import IndicatorDocument

_PARSERS = {"json": "json", "csv": "csv", "html": "html", "xlsx": "xlsx", "pdf": "pdf_text"}
_MAX_EXPANDED_XLSX_BYTES = 64 * 1024 * 1024
_ISO_MONTH = re.compile(r"([0-9]{4})-M?([0-9]{2})")
_LOCAL_MONTH = re.compile(r"([0-9]{1,2})/([0-9]{4})")
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_LOCAL_DATE = re.compile(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4})")
# A numeric Excel cell can display a percentage using an unescaped percent sign.
_EXCEL_LITERALS = re.compile(r'"[^"]*"|\\.|_.|\*.|\[[^\]]*\]')
_PDF_TOKEN = re.compile(r"(\{[a-z_]+\})")
_PDF_DASHES = str.maketrans("–—−", "---")
_MONTH_WORD = r"[^\W\d_]+"
_PDF_MONTH = rf"(?:{_MONTH_WORD} [0-9]{{4}}|{_ISO_MONTH.pattern}|{_LOCAL_MONTH.pattern})"
_PDF_DATE = rf"(?:[0-9]{{1,2}} {_MONTH_WORD} [0-9]{{4}}|{_ISO_DATE.pattern}|{_LOCAL_DATE.pattern})"
_GREEK_MONTH_NAMES = (
    "ιανουάριος ιανουαρίου ιανουάριο", "φεβρουάριος φεβρουαρίου φεβρουάριο",
    "μάρτιος μαρτίου μάρτιο", "απρίλιος απριλίου απρίλιο", "μάιος μαΐου μάιο",
    "ιούνιος ιουνίου ιούνιο", "ιούλιος ιουλίου ιούλιο", "αύγουστος αυγούστου αύγουστο",
    "σεπτέμβριος σεπτεμβρίου σεπτέμβριο", "οκτώβριος οκτωβρίου οκτώβριο",
    "νοέμβριος νοεμβρίου νοέμβριο", "δεκέμβριος δεκεμβρίου δεκέμβριο",
)


class IndicatorParseError(ValueError):
    """The document does not provide an unambiguous mapped observation."""


@dataclass(frozen=True, slots=True)
class ParsedIndicatorObservation:
    """Source data ready for validation and versioning by the caller."""

    series_code: str
    value_kind: str
    unit: str
    value: Decimal
    reference_period: date
    published_on: date
    application_period: date
    source_url: str
    retrieved_at: datetime
    document_hash: str
    parser_version: str


@dataclass(frozen=True, slots=True)
class _ExcelNumber:
    value: Decimal
    number_format: str


@dataclass(frozen=True, slots=True)
class _UnsupportedCell:
    reason: str


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise IndicatorParseError(f"Duplicate JSON field {key!r}")
        result[key] = value
    return result


def _json_rows(text: str) -> list[dict[str, object]]:
    data = json.loads(
        text, parse_int=Decimal, parse_float=Decimal, parse_constant=Decimal,
        object_pairs_hook=_unique_json_object,
    )
    rows = data if isinstance(data, list) else [data]
    if not all(isinstance(row, dict) for row in rows):
        raise IndicatorParseError("Expected a JSON object or an array of objects")
    return rows


def _has_content(row: Iterable[object]) -> bool:
    return any(value is not None and (not isinstance(value, str) or value.strip()) for value in row)


def _table_records(
    header: tuple[object, ...], rows: Iterable[tuple[object, ...]], fields: set[str],
) -> list[dict[str, object]]:
    if any(header.count(field) != 1 for field in fields):
        raise IndicatorParseError("Duplicate mapped column")
    columns = {field: header.index(field) for field in fields}
    records = []
    for row in rows:
        if not _has_content(row):
            continue
        if len(row) > len(header) and _has_content(row[len(header):]):
            raise IndicatorParseError("Row has values outside the header columns")
        records.append({
            field: row[index] if index < len(row) else None
            for field, index in columns.items()
        })
    return records


def _csv_rows(text: str, fields: set[str]) -> list[dict[str, object]]:
    candidates = []
    for delimiter in (",", ";", "\t"):
        reader = csv.reader(StringIO(text, newline=""), delimiter=delimiter, strict=True)
        try:
            header = next((tuple(cell.strip() for cell in row) for row in reader if _has_content(row)), ())
        except csv.Error:
            continue
        if fields.issubset(header):
            candidates.append((header, reader))
    if len(candidates) != 1:
        raise IndicatorParseError("Expected one CSV delimiter with all mapped columns")
    header, reader = candidates[0]
    return _table_records(header, (tuple(row) for row in reader), fields)


class _HTMLTables(HTMLParser):
    """Collect flat tables and ignore text outside table cells."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[tuple[list[tuple[str, ...]], bool]] = []
        self._depth = 0
        self._rows: list[tuple[str, ...]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._complex = False

    def _end_cell(self) -> None:
        if self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None

    def _end_row(self) -> None:
        self._end_cell()
        if self._row is not None:
            self._rows.append(tuple(self._row))
            self._row = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._depth += 1
            self._complex |= self._depth > 1
        elif self._depth == 1:
            if tag == "tr":
                self._end_row()
                self._row = []
            elif tag in {"td", "th"} and self._row is not None:
                self._end_cell()
                self._cell = []
                self._complex |= any(name in {"colspan", "rowspan"} and value != "1" for name, value in attrs)
            elif tag == "br" and self._cell is not None:
                self._cell.append(" ")

    def handle_data(self, data: str) -> None:
        if self._depth == 1 and self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "table" and self._depth:
            self._depth -= 1
            if self._depth == 0:
                self._end_row()
                self.tables.append((self._rows, self._complex))
                self._rows = []
                self._complex = False
        elif self._depth == 1:
            if tag in {"th", "td"}:
                self._end_cell()
            elif tag == "tr":
                self._end_row()

    def close(self) -> None:
        super().close()
        if self._depth:
            raise IndicatorParseError("Unclosed HTML table")


def _html_rows(text: str, fields: set[str]) -> list[dict[str, object]]:
    parser = _HTMLTables()
    parser.feed(text)
    parser.close()
    matches = []
    for rows, complex_table in parser.tables:
        nonblank = (row for row in rows if _has_content(row))
        header = next(nonblank, ())
        if fields.issubset(header):
            if complex_table:
                raise IndicatorParseError("Mapped HTML table has nested or merged cells")
            matches.append(_table_records(header, nonblank, fields))
    if len(matches) != 1:
        raise IndicatorParseError("Expected one HTML table with all mapped columns")
    return matches[0]


def _excel_cell(cell) -> object:
    if cell.data_type in {"f", "e"}:
        return _UnsupportedCell("formula or spreadsheet error")
    if type(cell.value) in {int, float}:
        return _ExcelNumber(Decimal(str(cell.value)), cell.number_format)
    return cell.value


def _xlsx_rows(content: bytes, fields: set[str]) -> list[dict[str, object]]:
    with ZipFile(BytesIO(content)) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > _MAX_EXPANDED_XLSX_BYTES:
            raise IndicatorParseError("Expanded XLSX exceeds the size limit")
    workbook = load_workbook(BytesIO(content), read_only=True, keep_links=False)
    try:
        matches = []
        for sheet in workbook.worksheets:
            sheet.reset_dimensions()
            rows = (tuple(_excel_cell(cell) for cell in row) for row in sheet.iter_rows())
            header = next((
                tuple(value.strip() if isinstance(value, str) else value for value in row)
                for row in rows if _has_content(row)
            ), ())
            if fields.issubset(header):
                matches.append(_table_records(header, rows, fields))
        if len(matches) != 1:
            raise IndicatorParseError("Expected one XLSX sheet with all mapped columns")
        return matches[0]
    finally:
        workbook.close()


def _field(row: dict[str, object], name: str) -> object:
    value = row.get(name)
    if not _has_content((value,)):
        raise IndicatorParseError(f"Missing field {name!r}")
    if isinstance(value, _UnsupportedCell):
        raise IndicatorParseError(f"Invalid field {name!r}: {value.reason}")
    return value


def _calendar_date(value: object, locale: str) -> date:
    if isinstance(value, datetime):
        if value.time() == time.min and value.tzinfo is None:
            return value.date()
    elif isinstance(value, date):
        return value
    elif isinstance(value, str):
        value = value.strip()
        if _ISO_DATE.fullmatch(value):
            return date.fromisoformat(value)
        if match := _LOCAL_DATE.fullmatch(value):
            first, second, year = map(int, match.groups())
            if locale == "en-US":
                return date(year, first, second)
            if locale.split("-")[0] == "el" or locale == "en-GB" or first > 12:
                return date(year, second, first)
            if second > 12 or first == second:
                return date(year, first, second)
    raise IndicatorParseError("Expected an unambiguous date")


def _month(value: object, locale: str) -> date:
    if isinstance(value, str):
        value = value.strip()
        if match := _ISO_MONTH.fullmatch(value):
            year, month = map(int, match.groups())
            return date(year, month, 1)
        if match := _LOCAL_MONTH.fullmatch(value):
            month, year = map(int, match.groups())
            return date(year, month, 1)
    period = _calendar_date(value, locale)
    if period.day != 1:
        raise IndicatorParseError("Expected a month or its first day")
    return period


def _metric_value(value: object, metric: IndicatorMetric, mapping: IndicatorMapping) -> Decimal:
    if isinstance(value, _ExcelNumber):
        if not value.value.is_finite():
            raise IndicatorParseError("Expected a finite decimal value")
        number_format = _EXCEL_LITERALS.sub("", value.number_format)
        percent_counts = {section.count("%") for section in number_format.split(";")[:3]}
        if percent_counts == {1} and metric.unit == "percent":
            parts = value.value.as_tuple()
            value = Decimal((parts.sign, parts.digits, parts.exponent + 2))
        elif percent_counts == {0}:
            value = value.value
        else:
            raise IndicatorParseError("Ambiguous or incompatible Excel percent format")
    elif isinstance(value, str):
        value = value.strip()
        if metric.unit == "percent":
            value = value.removesuffix("%").rstrip()
        separator = re.escape(mapping.decimal_separator)
        if not re.fullmatch(rf"[+\-−]?[0-9]+(?:{separator}[0-9]+)?", value):
            raise IndicatorParseError("Expected a number with the declared decimal separator")
        value = Decimal(value.replace("−", "-").replace(mapping.decimal_separator, "."))
    if not isinstance(value, Decimal) or not value.is_finite():
        raise IndicatorParseError("Expected a finite decimal value")
    return value


def _pdf_text(content: bytes) -> str:
    # pypdf can recover an earlier revision when the last revision is truncated.
    if not content.rstrip(b"\x00\t\n\f\r ").endswith((b"\n%%EOF", b"\r%%EOF")):
        raise IndicatorParseError("Invalid PDF indicator document: missing final EOF marker")
    try:
        reader = PdfReader(BytesIO(content), strict=True)
        if reader.is_encrypted:
            raise IndicatorParseError("Encrypted indicator PDF requires review")
        text = "\n".join(page.extract_text() for page in reader.pages)
    except (PyPdfError, ZlibError, KeyError, IndexError, TypeError) as exc:
        raise IndicatorParseError("Invalid PDF indicator document") from exc
    if not text.strip():
        raise IndicatorParseError("Indicator PDF has no extractable text")
    return " ".join(normalize("NFC", text).translate(_PDF_DASHES).split())


def _pdf_field(text: str, template: str, required: str, **tokens: str) -> dict[str, str]:
    """Match one literal template with a fixed vocabulary of typed tokens."""
    parts = _PDF_TOKEN.split(" ".join(normalize("NFC", template).split()))
    names = [token[1:-1] for token in parts[1::2]]
    if required not in names or len(set(names)) != len(names) or set(names) - tokens.keys():
        raise IndicatorParseError(f"Invalid PDF field template {template!r}")
    pattern = "".join(
        re.escape(part) if index % 2 == 0 else f"(?P<{part[1:-1]}>{tokens[part[1:-1]]})"
        for index, part in enumerate(parts)
    )
    matches = list(re.finditer(rf"(?<!\w){pattern}(?![\w%])", text, re.IGNORECASE))
    if len(matches) != 1:
        raise IndicatorParseError(f"Expected one PDF field matching {template!r}")
    return matches[0].groupdict()


def _pdf_date(value: str, locale: str, *, month_only: bool) -> date:
    parts = value.split()
    if len(parts) == 1:
        return _month(value.upper(), locale) if month_only else _calendar_date(value, locale)
    name, year = parts[-2:]
    name = name.casefold()
    if locale.split("-")[0] == "el":
        for month, names in enumerate(_GREEK_MONTH_NAMES, start=1):
            if name in names.casefold().split():
                return date(int(year), month, 1 if month_only else int(parts[0]))
    raise IndicatorParseError(f"Unrecognized PDF month {name!r} for {locale!r}")


def _pdf_rows(content: bytes, mapping: IndicatorMapping) -> list[dict[str, object]]:
    text = _pdf_text(content)
    dates = _pdf_field(text, mapping.reference_period, "month", start_month=_PDF_MONTH, month=_PDF_MONTH)
    reference = _pdf_date(dates["month"], mapping.locale, month_only=True)
    if "start_month" in dates:
        start = _pdf_date(dates["start_month"], mapping.locale, month_only=True)
        if (reference.year - start.year) * 12 + reference.month - start.month != 11:
            raise IndicatorParseError("Expected a twelve-month PDF reference period")
    publication = _pdf_field(text, mapping.published_on, "date", date=_PDF_DATE)
    # Word PDFs may concatenate superscript 1 with the year in a heading.
    application = _pdf_field(text, mapping.application_period, "month", month=_PDF_MONTH, note=r"(?:1|¹)?")
    application_month = _pdf_date(application["month"], mapping.locale, month_only=True)
    row: dict[str, object] = {
        mapping.reference_period: reference,
        mapping.published_on: _pdf_date(publication["date"], mapping.locale, month_only=False),
        mapping.application_period: application_month,
    }
    separator = re.escape(mapping.decimal_separator)
    number = rf"[+-]?[0-9]+(?:{separator}[0-9]+)?"
    for metric in mapping.metrics:
        value = number + r" ?%" if metric.unit == "percent" else number + r"(?![., ]+[0-9])"
        fields = _pdf_field(text, metric.source_field, "value", value=value, month=_PDF_MONTH)
        if "month" in fields and _pdf_date(fields["month"], mapping.locale, month_only=True) != application_month:
            raise IndicatorParseError("PDF metric month differs from the application month")
        row[metric.source_field] = fields["value"]
    return [row]


def parse_indicator_document(
    profile: IndicatorSourceProfile,
    document: IndicatorDocument,
    *,
    reference_period: date | None = None,
) -> tuple[ParsedIndicatorObservation, ...]:
    """Parse observations from a mapped document, optionally for one exact reference month.

    CSV, HTML and XLSX use headers in the first nonblank row. JSON accepts a single
    object or a list of objects. Text values use the declared decimal separator
    without digit grouping. Numeric slash dates follow Greek, British or US
    ordering when declared by the locale. ISO dates work with every locale.
    PDF text uses literal templates with typed date, month and value tokens.
    Percent observations are returned in percentage points.
    """
    if _PARSERS.get(profile.format) != profile.parser:
        raise IndicatorParseError(f"Unsupported indicator parser {profile.parser!r} for {profile.format!r}")
    if reference_period is not None and (
        type(reference_period) is not date or reference_period.day != 1
    ):
        raise IndicatorParseError("Reference period must be the first day of a month")

    mapping = profile.mapping
    fields = {mapping.reference_period, mapping.published_on, mapping.application_period}
    fields.update(metric.source_field for metric in mapping.metrics)
    if len(fields) != 3 + len(mapping.metrics):
        raise IndicatorParseError("Mapped fields must be distinct")
    try:
        if profile.parser == "xlsx":
            rows = _xlsx_rows(document.content, fields)
        elif profile.parser == "pdf_text":
            rows = _pdf_rows(document.content, mapping)
        else:
            text = document.content.decode(document.encoding).removeprefix("\ufeff")
            if profile.parser == "json":
                rows = _json_rows(text)
            elif profile.parser == "csv":
                rows = _csv_rows(text, fields)
            else:
                rows = _html_rows(text, fields)
    except IndicatorParseError:
        raise
    except (
        ValueError, LookupError, RecursionError, csv.Error, BadZipFile,
        InvalidFileException, OSError, EOFError, SyntaxError,
    ) as exc:
        raise IndicatorParseError(f"Invalid {profile.format.upper()} indicator document") from exc

    digest = sha256(document.content).hexdigest()
    observations = []
    seen_periods = set()
    for number, row in enumerate(rows, start=1):
        field = mapping.reference_period
        try:
            period = _month(_field(row, field), mapping.locale)
            if reference_period is not None and period != reference_period:
                continue
            if period in seen_periods:
                raise IndicatorParseError(f"Duplicate reference month {period:%Y-%m}")
            seen_periods.add(period)
            field = mapping.published_on
            published_on = _calendar_date(_field(row, field), mapping.locale)
            field = mapping.application_period
            application_period = _month(_field(row, field), mapping.locale)
            for metric in mapping.metrics:
                field = metric.source_field
                observations.append(ParsedIndicatorObservation(
                    series_code=metric.series_code,
                    value_kind=metric.value_kind,
                    unit=metric.unit,
                    value=_metric_value(_field(row, field), metric, mapping),
                    reference_period=period,
                    published_on=published_on,
                    application_period=application_period,
                    source_url=document.source_url,
                    retrieved_at=document.retrieved_at,
                    document_hash=digest,
                    parser_version=f"{profile.parser}:1",
                ))
        except ValueError as exc:
            raise IndicatorParseError(f"Row {number}, field {field!r}: {exc}") from exc
    if not observations and reference_period is not None:
        raise IndicatorParseError("No observations for the requested reference period")
    if not observations:
        raise IndicatorParseError("No indicator observations in the document")
    return tuple(observations)
