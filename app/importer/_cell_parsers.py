"""Cell value normalization and Greek/English type parsers for spreadsheet imports.

Zero database or web-framework dependencies.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

SPREADSHEET_ERROR_TOKENS: frozenset[str] = frozenset(
    {
        "#DIV/0!",
        "#VALUE!",
        "#REF!",
        "#N/A",
        "#NA",
        "#NAME?",
        "#NUM!",
        "#NULL!",
        "#GETTING_DATA",
        "#CALC!",
        "#SPILL!",
    }
)

_CURRENCY_OR_SPACE_RE = re.compile(r"[\s\u00a0€$£%]|(?:EUR|USD|GBP)", re.IGNORECASE)
_BOOL_TRUE_TOKENS = frozenset({"true", "yes", "y", "1", "ναι", "on"})
_BOOL_FALSE_TOKENS = frozenset({"false", "no", "n", "0", "όχι", "οχι", "off"})

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d/%m/%y",
    "%d-%m-%y",
    "%Y/%m/%d",
)


def is_spreadsheet_error(value: Any) -> bool:
    """Return True if a cell value represents a spreadsheet formula error token."""
    if not isinstance(value, str):
        return False
    token = value.strip()
    if not token:
        return False
    upper = token.upper()
    return upper in SPREADSHEET_ERROR_TOKENS or upper.startswith("ERR:")


def clean_cell_value(value: Any) -> Any:
    """Normalize raw cell values, converting empty strings and formula errors to None."""
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or is_spreadsheet_error(stripped):
            return None
        return stripped
    return value


def parse_decimal_cell(value: Any, *, default: Decimal | None = None) -> Decimal | None:
    """Parse Greek/English numeric cells into Decimal, ignoring spreadsheet errors.

    Handles `1.234,56 €`, `1,234.56`, `-45,20`, `14,00%`, ints, floats, and Decimals.
    Rejects booleans and unparseable strings with ValueError.
    """
    cleaned = clean_cell_value(value)
    if cleaned is None:
        return default
    if isinstance(cleaned, bool):
        raise ValueError(f"Expected numeric value, got bool: {cleaned!r}")
    if isinstance(cleaned, Decimal):
        if not cleaned.is_finite():
            raise ValueError(f"Non-finite Decimal value: {cleaned!r}")
        return cleaned
    if isinstance(cleaned, int):
        return Decimal(cleaned)
    if isinstance(cleaned, float):
        dec = Decimal(str(cleaned))
        if not dec.is_finite():
            raise ValueError(f"Non-finite float value: {cleaned!r}")
        return dec
    if not isinstance(cleaned, str):
        raise ValueError(f"Unsupported numeric cell type: {type(cleaned).__name__}")

    normalized = _CURRENCY_OR_SPACE_RE.sub("", cleaned)
    if not normalized:
        return default

    if normalized.startswith("(") and normalized.endswith(")") and len(normalized) > 2:
        normalized = "-" + normalized[1:-1]

    has_comma = "," in normalized
    has_dot = "." in normalized

    if has_comma and has_dot:
        if normalized.rfind(",") > normalized.rfind("."):
            normalized = normalized.replace(".", "").replace(",", ".")
        else:
            normalized = normalized.replace(",", "")
    elif has_comma:
        if normalized.count(",") > 1:
            normalized = normalized.replace(",", "")
        else:
            normalized = normalized.replace(",", ".")
    elif has_dot:
        if normalized.count(".") > 1:
            normalized = normalized.replace(".", "")

    try:
        result = Decimal(normalized)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal cell value: {value!r}") from exc

    if not result.is_finite():
        raise ValueError(f"Non-finite decimal cell value: {value!r}")
    return result


def parse_date_cell(value: Any, *, default: date | None = None) -> date | None:
    """Parse date/datetime or Greek/ISO string cells into `datetime.date`."""
    cleaned = clean_cell_value(value)
    if cleaned is None:
        return default
    if isinstance(cleaned, datetime):
        return cleaned.date()
    if isinstance(cleaned, date):
        return cleaned
    if isinstance(cleaned, bool):
        raise ValueError(f"Expected date value, got bool: {cleaned!r}")
    if isinstance(cleaned, (int, float, Decimal)):
        serial = float(cleaned)
        if 1 <= serial <= 2958465:
            base = date(1899, 12, 30)
            return base + timedelta(days=int(serial))
        raise ValueError(f"Numeric value out of Excel date serial range: {value!r}")
    if not isinstance(cleaned, str):
        raise ValueError(f"Unsupported date cell type: {type(cleaned).__name__}")

    text = cleaned.strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass

    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue

    raise ValueError(f"Invalid date cell value: {value!r}")


def parse_bool_cell(value: Any, *, default: bool | None = None) -> bool | None:
    """Parse Greek/English boolean cells (`Ναι`/`Όχι`, `True`/`False`, `1`/`0`)."""
    cleaned = clean_cell_value(value)
    if cleaned is None:
        return default
    if isinstance(cleaned, bool):
        return cleaned
    if isinstance(cleaned, (int, float, Decimal)):
        if cleaned == 1:
            return True
        if cleaned == 0:
            return False
        raise ValueError(f"Numeric boolean cell must be 0 or 1, got {value!r}")
    if not isinstance(cleaned, str):
        raise ValueError(f"Unsupported bool cell type: {type(cleaned).__name__}")

    token = cleaned.strip().lower()
    if token in _BOOL_TRUE_TOKENS:
        return True
    if token in _BOOL_FALSE_TOKENS:
        return False
    raise ValueError(f"Invalid boolean cell value: {value!r}")
