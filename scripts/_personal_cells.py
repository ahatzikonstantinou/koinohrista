"""Cell, title and header parsing shared by the personal ODS readers."""
from __future__ import annotations

import unicodedata
from datetime import date
from decimal import Decimal
from typing import Any

from app.importer._cell_parsers import (
    clean_cell_value,
    parse_bool_cell,
    parse_date_cell,
    parse_decimal_cell,
)

_ZERO = Decimal("0.0000")
_ONE_FX = Decimal("1.000000")
_OIL_CM_TO_LITERS_DEFAULT = Decimal("20.0000")


_GREEK_MONTHS: dict[str, int] = {
    "ιανουαριος": 1,
    "ιανουαριου": 1,
    "ιανουαριο": 1,
    "φεβρουαριος": 2,
    "φεβρουαριου": 2,
    "φεβρουαριο": 2,
    "μαρτιος": 3,
    "μαρτιου": 3,
    "μαρτιο": 3,
    "απριλιος": 4,
    "απριλιου": 4,
    "απριλιο": 4,
    "μαιος": 5,
    "μαιου": 5,
    "μαιο": 5,
    "ιουνιος": 6,
    "ιουνιου": 6,
    "ιουνιο": 6,
    "ιουλιος": 7,
    "ιουλιου": 7,
    "ιουλιο": 7,
    "αυγουστος": 8,
    "αυγουστου": 8,
    "αυγουστο": 8,
    "σεπτεμβριος": 9,
    "σεπτεμβριου": 9,
    "σεπτεμβριο": 9,
    "οκτωβριος": 10,
    "οκτωβριου": 10,
    "οκτωβριο": 10,
    "νοεμβριος": 11,
    "νοεμβριου": 11,
    "νοεμβριο": 11,
    "δεκεμβριος": 12,
    "δεκεμβριου": 12,
    "δεκεμβριο": 12,
}



def _norm(value: Any) -> str:
    """Lowercase, strip Greek tonos/diacritics, and collapse whitespace."""
    cleaned = clean_cell_value(value)
    if cleaned is None:
        return ""
    text = unicodedata.normalize("NFD", str(cleaned).strip().lower())
    stripped = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return " ".join(stripped.split())


def _clean_apt_name(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    normed = _norm(cleaned)
    for suffix in (" (κλειστο)", "(κλειστο)"):
        if normed.endswith(suffix):
            idx = cleaned.lower().rfind("(")
            cleaned = cleaned[:idx].strip() if idx > 0 else cleaned
            break
    return cleaned or None


def _extract_leading_date(raw: str | None) -> date | None:
    if not raw:
        return None
    first_token = raw.strip().split()[0]
    try:
        return parse_date_cell(first_token, default=None)
    except ValueError:
        return None


def _text(row: tuple[Any, ...], idx: int | None) -> str | None:
    if idx is None or idx < 0 or idx >= len(row):
        return None
    val = clean_cell_value(row[idx])
    if val is None:
        return None
    s = str(val).strip()
    return s if s else None


def _dec(row: tuple[Any, ...], idx: int | None, default: Decimal | None = None) -> Decimal | None:
    if idx is None or idx < 0 or idx >= len(row):
        return default
    try:
        return parse_decimal_cell(row[idx], default=default)
    except ValueError:
        return default


def _dt(row: tuple[Any, ...], idx: int | None) -> date | None:
    if idx is None or idx < 0 or idx >= len(row):
        return None
    try:
        return parse_date_cell(row[idx], default=None)
    except ValueError:
        return None


def _flag(row: tuple[Any, ...], idx: int | None, default: bool = False) -> bool:
    if idx is None or idx < 0 or idx >= len(row):
        return default
    try:
        val = parse_bool_cell(row[idx], default=default)
        return default if val is None else val
    except ValueError:
        return default


def _parse_int(row: tuple[Any, ...], idx: int | None) -> int | None:
    d = _dec(row, idx)
    if d is None:
        return None
    return int(d)


def _parse_month(row: tuple[Any, ...], idx: int | None) -> int | None:
    num = _parse_int(row, idx)
    if num is not None and 1 <= num <= 12:
        return num
    t = _norm(_text(row, idx))
    return _GREEK_MONTHS.get(t)



def _is_helper_header(header_norm: str) -> bool:
    return (
        "helper" in header_norm
        or "λεκτικο" in header_norm
        or header_norm in ("1η του μηνα", "συμβατικο ενοικιο", "υπολοιπο (παλιο)")
    )


def _is_summary_row(row: tuple[Any, ...]) -> bool:
    for cell in row[:4]:
        n = _norm(cell)
        if n in ("συνολο", "συνολα", "total", "totals", "μερικο συνολο"):
            return True
    return False


def _find_header_row(
    rows: tuple[tuple[Any, ...], ...],
    required_keywords: tuple[str, ...],
    *,
    start_idx: int = 0,
    max_scan: int = 40,
) -> int | None:
    end = min(len(rows), start_idx + max_scan)
    for r_idx in range(start_idx, end):
        norms = [_norm(c) for c in rows[r_idx]]
        if all(any(kw in cell for cell in norms) for kw in required_keywords):
            return r_idx
    return None


def _col_map(header_row: tuple[Any, ...]) -> dict[str, int]:
    """Map normalized non-helper header strings to column indices."""
    mapping: dict[str, int] = {}
    for idx, cell in enumerate(header_row):
        n = _norm(cell)
        if not n or _is_helper_header(n):
            continue
        if n not in mapping:
            mapping[n] = idx
    return mapping


def _find_col(col_map: dict[str, int], *candidates: str) -> int | None:
    for cand in candidates:
        if cand in col_map:
            return col_map[cand]
    for cand in candidates:
        for key, idx in col_map.items():
            if cand in key:
                return idx
    return None
