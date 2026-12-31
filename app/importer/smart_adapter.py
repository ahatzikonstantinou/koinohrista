"""Deterministic, 100% FOSS/offline Smart Import Heuristic Mapper and Dry-Run Preview builder.

Supports:
- Automatic header row detection (scanning first ~15 rows + 2-row merged header resolution)
- Ignoring legacy Helper columns and non-data sheets (`Sheet1`, `Sheet2`, `Επισκόπηση`, `Οδηγίες χρήσης`)
- Bilingual (`el`/`en`) synonym + fuzzy token scoring
- Value-pattern & type inference (`dd/mm/yyyy`, `€`/comma decimals, `Α`/`Κ`, apartment names)
- Dry-run `ImportPreview` generation with per-sheet/per-column confidence scores & `mapping_overrides`

Zero SQLAlchemy, FastAPI, Pydantic, or external AI dependencies.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, BinaryIO

from app.importer._cell_parsers import clean_cell_value, parse_date_cell, parse_decimal_cell
from app.importer._smart_extractors import (
    derive_occupancy_from_leases,
    extract_allocation_shares,
    extract_apartments_and_owners,
    extract_buildings,
    extract_carryovers,
    extract_expense_bills,
    extract_leases,
    extract_oil,
    extract_payments,
)
from app.importer._smart_synonyms import (
    FIELD_SYNONYMS,
    GENERIC_SUBHEADERS,
    SHEET_SYNONYMS,
    ColumnProfile,
    infer_column_profile,
    is_generic_header,
    is_helper_header,
    is_ignored_sheet_name,
    normalize_text,
    score_label_similarity,
    score_profile_compatibility,
)
from app.importer.readers import ImporterError, RawSheet, RawWorkbook, read_spreadsheet
from app.importer.schema import (
    SCHEMA_VERSION,
    ColumnMappingSuggestion,
    ImportPreview,
    ImportWarning,
    SheetMappingPreview,
    WorkbookBundle,
)

MAX_HEADER_SCAN_ROWS = 15
_IGNORE_TOKENS: frozenset[str] = frozenset({"", "ignore", "__ignore__", "none", "null"})

_DISTINCTIVE_FIELDS: dict[str, frozenset[str]] = {
    "buildings": frozenset({"has_oil_tank", "billing_model", "rent_period_type", "includes_utilities", "city", "initial_reserve_fund"}),
    "apartments_owners": frozenset({"owner_name", "ownership_share_pct", "sqm"}),
    "allocation_shares": frozenset({"profile_name", "share_value", "allocation_method", "closed_unit_owner_pct"}),
    "leases": frozenset({"tenant_name", "start_date", "end_date", "monthly_rent", "deposit_amount", "salutation_gender"}),
    "expense_bills": frozenset({"title", "category", "bill_date", "due_date", "provider_name", "payer_responsibility"}),
    "payments": frozenset({"payment_date", "rent_payment_date", "rent_amount", "utilities_payment_date", "utilities_amount", "payment_method", "receipt_printed"}),
    "carryovers": frozenset({"carryover_balance", "issued_date"}),
    "oil": frozenset({"liters", "price_per_liter", "level_cm", "measurement_type", "record_type", "supplier_name"}),
}

_CORE_FIELDS: dict[str, frozenset[str]] = {
    "buildings": frozenset({"name", "address", "city"}),
    "apartments_owners": frozenset({"building_address", "name", "owner_name"}),
    "allocation_shares": frozenset({"building_address", "profile_name", "apartment_name", "share_value"}),
    "leases": frozenset({"building_address", "apartment_name", "tenant_name", "start_date", "monthly_rent"}),
    "expense_bills": frozenset({"building_address", "title", "category", "billing_year", "billing_month", "amount_base", "bill_date"}),
    "payments": frozenset({"building_address", "apartment_name", "payment_date", "amount_base", "rent_payment_date", "rent_amount", "utilities_payment_date", "utilities_amount", "billing_year", "billing_month"}),
    "carryovers": frozenset({"building_address", "apartment_name", "billing_year", "billing_month", "carryover_balance"}),
    "oil": frozenset({"building_address", "measured_at", "liters", "price_per_liter", "total_cost", "level_cm"}),
}


class SmartMappingError(ImporterError):
    """Raised when user-supplied `mapping_overrides` are structurally invalid."""

    http_status: int = 400


@dataclass(frozen=True, slots=True)
class SheetMappingOverride:
    """User-supplied override for a single worksheet in Smart Import."""

    target_entity: str | None = None
    is_ignored: bool = False
    header_row_index: int | None = None
    default_building_address: str | None = None
    columns: dict[str, str | None] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SmartMappingOverrides:
    """Normalized set of sheet/column overrides applied during Smart Import."""

    default_building_address: str | None = None
    sheets: dict[str, SheetMappingOverride] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SmartParseResult:
    """Output of heuristic workbook analysis, mapping preview, and `WorkbookBundle` extraction."""

    bundle: WorkbookBundle
    sheet_previews: tuple[SheetMappingPreview, ...] = ()
    warnings: tuple[ImportWarning, ...] = ()
    source_filename: str = ""
    source_format: str = ""

    @property
    def can_commit(self) -> bool:
        return not any(w.severity == "error" for w in self.warnings)

    @property
    def counts(self) -> dict[str, int]:
        return {
            "buildings": len(self.bundle.buildings),
            "apartments": len(self.bundle.apartments),
            "owners": len(self.bundle.owners),
            "allocation_shares": len(self.bundle.allocation_shares),
            "leases": len(self.bundle.leases),
            "expense_bills": len(self.bundle.expense_bills),
            "payments": len(self.bundle.payments),
            "oil_purchases": len(self.bundle.oil_purchases),
            "oil_tank_balances": len(self.bundle.oil_tank_balances),
            "carryovers": len(self.bundle.carryovers),
        }

    def to_import_preview(
        self,
        *,
        import_strategy: str = "append_upsert",
        preview_token: str = "",
        state_hash: str = "",
        expires_at: datetime | None = None,
    ) -> ImportPreview:
        """Convert this parse result into a dry-run `ImportPreview` DTO."""
        return ImportPreview(
            preview_token=preview_token,
            state_hash=state_hash,
            expires_at=expires_at or datetime.now(timezone.utc),
            mode="smart",
            import_strategy=import_strategy,
            source_filename=self.source_filename,
            source_format=self.source_format,
            sheet_previews=self.sheet_previews,
            warnings=self.warnings,
            counts=self.counts,
            can_commit=self.can_commit,
            bundle=self.bundle,
        )


def _normalize_overrides(
    raw: Mapping[str, Any] | SmartMappingOverrides | None,
) -> SmartMappingOverrides:
    if raw is None:
        return SmartMappingOverrides()
    if isinstance(raw, SmartMappingOverrides):
        return raw
    if not isinstance(raw, Mapping):
        raise SmartMappingError("Το mapping_overrides πρέπει να είναι JSON object / dict.")

    global_bld = raw.get("default_building_address")
    sheets_raw = raw.get("sheets") if "sheets" in raw else {
        k: v for k, v in raw.items() if k != "default_building_address"
    }
    if not isinstance(sheets_raw, Mapping):
        raise SmartMappingError("Το πεδίο 'sheets' στο mapping_overrides πρέπει να είναι dictionary.")

    parsed_sheets: dict[str, SheetMappingOverride] = {}
    for sheet_name, spec in sheets_raw.items():
        if not isinstance(spec, Mapping):
            raise SmartMappingError(f"Μη έγκυρη δομή override για το φύλλο '{sheet_name}'.")
        raw_target = spec.get("target_entity")
        is_ignored = bool(spec.get("is_ignored", spec.get("ignore", False)))
        target_entity: str | None = None
        if raw_target is not None:
            t_str = str(raw_target).strip()
            if t_str.lower() in _IGNORE_TOKENS:
                is_ignored = True
            elif t_str not in FIELD_SYNONYMS:
                raise SmartMappingError(f"Άγνωστη οντότητα στόχος '{t_str}' στο override του φύλλου '{sheet_name}'.")
            else:
                target_entity = t_str
        elif "target_entity" in spec and spec["target_entity"] is None:
            is_ignored = True

        hdr_idx = spec.get("header_row_index")
        if hdr_idx is not None and not isinstance(hdr_idx, int):
            raise SmartMappingError(f"Μη έγκυρο header_row_index για το φύλλο '{sheet_name}'.")

        cols_raw = spec.get("columns", spec.get("column_mappings", {}))
        if cols_raw is None:
            cols_raw = {}
        if not isinstance(cols_raw, Mapping):
            raise SmartMappingError(f"Μη έγκυρο 'columns' mapping για το φύλλο '{sheet_name}'.")

        cols_clean: dict[str, str | None] = {}
        for col_key, field_val in cols_raw.items():
            f_str = None if field_val is None else str(field_val).strip()
            if f_str is not None and f_str.lower() in _IGNORE_TOKENS:
                f_str = None
            cols_clean[str(col_key)] = f_str

        parsed_sheets[str(sheet_name)] = SheetMappingOverride(
            target_entity=target_entity,
            is_ignored=is_ignored,
            header_row_index=hdr_idx,
            default_building_address=(
                str(spec["default_building_address"]).strip()
                if spec.get("default_building_address")
                else None
            ),
            columns=cols_clean,
        )

    return SmartMappingOverrides(
        default_building_address=str(global_bld).strip() if global_bld else None,
        sheets=parsed_sheets,
    )


def _is_header_like_cell(value: Any) -> bool:
    cleaned = clean_cell_value(value)
    if cleaned is None or isinstance(cleaned, (bool, int, float, Decimal, date, datetime)):
        return False
    text = str(cleaned).strip()
    if not text or len(text) > 70:
        return False
    if not any(ch.isalpha() for ch in text):
        return False
    try:
        parse_date_cell(text)
        return False
    except ValueError:
        pass
    try:
        parse_decimal_cell(text)
        return False
    except ValueError:
        pass
    return True


def _row_synonym_hits(cells: Sequence[Any]) -> tuple[int, float]:
    hits = 0
    total = 0.0
    all_syns = [syns for entity_map in FIELD_SYNONYMS.values() for syns in entity_map.values()]
    for cell in cells:
        if not _is_header_like_cell(cell):
            continue
        txt = str(cell).strip()
        if is_helper_header(txt):
            hits += 1
            total += 0.85
            continue
        best = max((score_label_similarity(txt, syns) for syns in all_syns), default=0.0)
        if best >= 0.65:
            hits += 1
            total += best
    return hits, total


def _merge_two_header_rows(
    parent_row: tuple[Any, ...],
    child_row: tuple[Any, ...],
    data_rows: Sequence[tuple[Any, ...]],
    max_cols: int,
) -> tuple[str, ...]:
    child_texts = [
        str(clean_cell_value(child_row[c])).strip()
        if c < len(child_row) and _is_header_like_cell(child_row[c])
        else ""
        for c in range(max_cols)
    ]
    child_counts = Counter(normalize_text(t) for t in child_texts if t)
    active_cols = {
        c
        for c in range(max_cols)
        if any(c < len(r) and clean_cell_value(r[c]) is not None for r in data_rows[:25])
    }

    merged: list[str] = []
    active_group: str | None = None
    for c in range(max_cols):
        p_txt = (
            str(clean_cell_value(parent_row[c])).strip()
            if c < len(parent_row) and _is_header_like_cell(parent_row[c])
            else ""
        )
        c_txt = child_texts[c]
        if p_txt:
            active_group = p_txt
        elif not c_txt and c not in active_cols:
            active_group = None

        if p_txt and c_txt:
            if normalize_text(p_txt) == normalize_text(c_txt):
                merged.append(c_txt)
            else:
                merged.append(f"{p_txt} {c_txt}")
        elif c_txt:
            c_norm = normalize_text(c_txt)
            if active_group and (c_norm in GENERIC_SUBHEADERS or child_counts[c_norm] > 1):
                merged.append(f"{active_group} {c_txt}")
            else:
                merged.append(c_txt)
                active_group = None
        elif p_txt and (c in active_cols or active_group):
            merged.append(p_txt)
        else:
            merged.append("")
    return tuple(merged)


def _should_merge_parent(
    parent_row: tuple[Any, ...],
    child_row: tuple[Any, ...],
    data_rows: Sequence[tuple[Any, ...]],
    max_cols: int,
) -> bool:
    p_non_empty = [c for c in range(max_cols) if c < len(parent_row) and clean_cell_value(parent_row[c]) is not None]
    c_non_empty = [c for c in range(max_cols) if c < len(child_row) and clean_cell_value(child_row[c]) is not None]
    if not p_non_empty or not c_non_empty:
        return False
    # Both rows in a 2-row header must consist strictly of header-like labels (no dates/amounts/numbers)
    if not all(_is_header_like_cell(parent_row[c]) for c in p_non_empty):
        return False
    if not all(_is_header_like_cell(child_row[c]) for c in c_non_empty):
        return False

    p_headers = p_non_empty
    c_headers = [normalize_text(child_row[c]) for c in c_non_empty]
    has_dup_subheaders = len(c_headers) != len(set(c_headers))
    # Single title cell at col 0 (e.g. sheet title banner) is NOT a parent group unless subheaders duplicate
    if len(p_headers) == 1 and p_headers[0] == 0 and not has_dup_subheaders:
        return False
    active_cols = {
        c
        for c in range(max_cols)
        if any(c < len(r) and clean_cell_value(r[c]) is not None for r in data_rows[:25])
    }
    has_vertical_merge = any(
        c in active_cols and (c >= len(child_row) or not _is_header_like_cell(child_row[c]))
        for c in p_headers
    )
    return has_dup_subheaders or has_vertical_merge or (2 <= len(p_headers) < len(c_headers))


@dataclass(frozen=True, slots=True)
class _DetectedHeader:
    header_row_index: int | None
    data_start_row: int
    headers: tuple[str, ...]
    max_cols: int


def _detect_headers(sheet: RawSheet, override_row: int | None = None) -> _DetectedHeader:
    rows = sheet.rows
    if not rows:
        return _DetectedHeader(None, 0, (), 0)
    max_cols = max((len(r) for r in rows), default=0)
    if max_cols == 0:
        return _DetectedHeader(None, 0, (), 0)

    def _build_from_row(idx: int) -> _DetectedHeader:
        data_rows = rows[idx + 1 :]
        if idx > 0 and _should_merge_parent(rows[idx - 1], rows[idx], data_rows, max_cols):
            hdrs = _merge_two_header_rows(rows[idx - 1], rows[idx], data_rows, max_cols)
        else:
            hdrs = tuple(
                str(clean_cell_value(rows[idx][c])).strip()
                if c < len(rows[idx]) and clean_cell_value(rows[idx][c]) is not None
                else ""
                for c in range(max_cols)
            )
        return _DetectedHeader(idx, idx + 1, hdrs, max_cols)

    if override_row is not None and 0 <= override_row < len(rows):
        return _build_from_row(override_row)

    scan_limit = min(MAX_HEADER_SCAN_ROWS, len(rows))
    best_idx: int | None = None
    best_score = -999.0

    for idx in range(scan_limit):
        row = rows[idx]
        non_empty = sum(1 for c in row if clean_cell_value(c) is not None)
        if non_empty == 0:
            continue
        hdr_like = sum(1 for c in row if _is_header_like_cell(c))
        text_ratio = hdr_like / non_empty
        if text_ratio < 0.80:
            continue

        _, syn_sum = _row_synonym_hits(row)
        data_below = [r for r in rows[idx + 1 : idx + 6] if any(clean_cell_value(c) is not None for c in r)]
        below_bonus = 0.6 if data_below else -0.4
        if data_below and any(
            isinstance(clean_cell_value(c), (int, float, Decimal, date, datetime))
            for r in data_below
            for c in r
        ):
            below_bonus += 0.6

        banner_penalty = -2.5 if (non_empty <= 1 and max_cols >= 3) else 0.0
        merged_hdrs: tuple[str, ...] | None = None
        if idx > 0 and _should_merge_parent(rows[idx - 1], row, rows[idx + 1 :], max_cols):
            merged_hdrs = _merge_two_header_rows(rows[idx - 1], row, rows[idx + 1 :], max_cols)
            eff_hdr_like = sum(1 for h in merged_hdrs if h)
            _, eff_syn_sum = _row_synonym_hits(merged_hdrs)
            merged_bonus = 0.50 if eff_syn_sum >= syn_sum else 0.0
        else:
            eff_hdr_like = hdr_like
            eff_syn_sum = syn_sum
            merged_bonus = 0.0

        score = (
            1.4 * text_ratio
            + 0.35 * min(eff_hdr_like, 10)
            + 0.9 * eff_syn_sum
            + below_bonus
            + banner_penalty
            + merged_bonus
            - 0.03 * idx
        )
        if score > best_score:
            best_score = score
            best_idx = idx

    if best_idx is None or best_score < 0.8:
        synthetic = tuple(f"Col {c + 1}" for c in range(max_cols))
        return _DetectedHeader(None, 0, synthetic, max_cols)

    return _build_from_row(best_idx)


def _build_column_profiles(
    rows: tuple[tuple[Any, ...], ...],
    data_start_row: int,
    max_cols: int,
) -> tuple[ColumnProfile, ...]:
    data_rows = rows[data_start_row : data_start_row + 60]
    profiles: list[ColumnProfile] = []
    for c in range(max_cols):
        col_vals = [r[c] if c < len(r) else None for r in data_rows]
        profiles.append(infer_column_profile(col_vals))
    return tuple(profiles)


def _score_sheet_for_entity(
    sheet_name: str,
    headers: Sequence[str],
    profiles: Sequence[ColumnProfile],
    entity: str,
) -> float:
    name_score = score_label_similarity(sheet_name, SHEET_SYNONYMS[entity])
    field_syns = FIELD_SYNONYMS[entity]
    distinctive = _DISTINCTIVE_FIELDS[entity]

    col_scores: list[float] = []
    distinct_hits = 0
    matched_fields: set[str] = set()
    for idx, hdr in enumerate(headers):
        if is_helper_header(hdr) or (not hdr and profiles[idx].non_empty_count == 0):
            continue
        prof = profiles[idx]
        best_f: str | None = None
        best_s = 0.0
        for field_name, syns in field_syns.items():
            h_s = score_label_similarity(hdr, syns)
            v_s = score_profile_compatibility(field_name, prof)
            comb = (0.15 * h_s + 0.85 * v_s) if is_generic_header(hdr) else (0.72 * h_s + 0.28 * v_s)
            if comb > best_s:
                best_s = comb
                best_f = field_name
        if best_f is not None and best_s >= 0.48:
            col_scores.append(best_s)
            if best_f not in matched_fields:
                matched_fields.add(best_f)
                if best_f in distinctive:
                    distinct_hits += 1

    top_scores = sorted(col_scores, reverse=True)[:5]
    col_avg = (sum(top_scores) / max(len(top_scores), 1)) if top_scores else 0.0
    distinct_bonus = min(1.0, distinct_hits / 2.5)

    pattern_boost = 0.0
    if entity == "expense_bills" and any(p.bill_category_ratio >= 0.4 for p in profiles):
        pattern_boost += 0.16
    elif entity == "oil" and any(p.oil_type_ratio >= 0.4 for p in profiles):
        pattern_boost += 0.20
    elif entity == "leases" and any(p.occupancy_ak_ratio >= 0.4 for p in profiles) and any(p.date_ratio >= 0.4 for p in profiles):
        pattern_boost += 0.14

    raw = 0.42 * name_score + 0.38 * col_avg + 0.20 * distinct_bonus + pattern_boost
    return min(1.0, round(raw, 4))


def _map_columns_for_entity(
    sheet_name: str,
    headers: Sequence[str],
    profiles: Sequence[ColumnProfile],
    entity: str,
    override: SheetMappingOverride | None,
    warnings: list[ImportWarning],
) -> tuple[dict[str, int], tuple[ColumnMappingSuggestion, ...]]:
    field_syns = FIELD_SYNONYMS[entity]
    core_fields = _CORE_FIELDS[entity]
    field_to_idx: dict[str, int] = {}
    col_assigned: dict[int, tuple[str | None, float, bool]] = {}

    # 1. Apply user column overrides first
    if override and override.columns:
        norm_col_overrides = {normalize_text(k): (k, v) for k, v in override.columns.items()}
        for col_idx, hdr in enumerate(headers):
            override_spec: tuple[bool, str | None] | None = None
            if str(col_idx) in override.columns:
                override_spec = (True, override.columns[str(col_idx)])
            elif hdr in override.columns:
                override_spec = (True, override.columns[hdr])
            elif normalize_text(hdr) in norm_col_overrides:
                override_spec = (True, norm_col_overrides[normalize_text(hdr)][1])

            if override_spec is None:
                continue
            target_field = override_spec[1]
            if target_field is None:
                col_assigned[col_idx] = (None, 1.0, True)
            else:
                if target_field not in field_syns:
                    raise SmartMappingError(
                        f"Άγνωστο πεδίο '{target_field}' για την οντότητα '{entity}' στο φύλλο '{sheet_name}'."
                    )
                field_to_idx[target_field] = col_idx
                col_assigned[col_idx] = (target_field, 1.0, False)

    # 2. Mark Helper / empty columns as ignored
    for col_idx, hdr in enumerate(headers):
        if col_idx in col_assigned:
            continue
        if is_helper_header(hdr):
            col_assigned[col_idx] = (None, 0.95, True)
        elif not hdr.strip() and profiles[col_idx].non_empty_count == 0:
            col_assigned[col_idx] = (None, 1.0, True)

    # 3. Heuristic scoring + greedy 1-to-1 assignment
    candidates: list[tuple[float, int, int, str]] = []
    for col_idx, hdr in enumerate(headers):
        if col_idx in col_assigned:
            continue
        prof = profiles[col_idx]
        generic = is_generic_header(hdr)
        for field_name, syns in field_syns.items():
            if field_name in field_to_idx:
                continue
            h_score = score_label_similarity(hdr, syns) if not generic else 0.0
            v_score = score_profile_compatibility(field_name, prof)
            if generic:
                score = 0.85 * v_score
            elif prof.non_empty_count == 0:
                score = 0.85 * h_score if h_score >= 0.75 else 0.0
            else:
                score = 0.68 * h_score + 0.32 * v_score
                if h_score >= 0.95 and v_score >= 0.45:
                    score = min(1.0, score + 0.08)

            is_core = 1 if field_name in core_fields else 0
            if score >= 0.42:
                candidates.append((round(score + (0.04 if is_core else 0.0), 4), is_core, col_idx, field_name))

    candidates.sort(key=lambda item: (item[0], item[1], -item[2]), reverse=True)
    for boosted_score, is_core, col_idx, field_name in candidates:
        if col_idx in col_assigned or field_name in field_to_idx:
            continue
        reported_conf = round(min(1.0, boosted_score - (0.04 if is_core else 0.0)), 4)
        field_to_idx[field_name] = col_idx
        col_assigned[col_idx] = (field_name, reported_conf, False)
        if reported_conf < 0.72:
            warnings.append(
                ImportWarning(
                    sheet_name=sheet_name,
                    column_name=headers[col_idx] or f"Col {col_idx + 1}",
                    code="low_confidence_mapping",
                    severity="warning",
                    message=(
                        f"Χαμηλή εμπιστοσύνη ({reported_conf:.0%}) αντιστοίχισης στήλης "
                        f"'{headers[col_idx] or f'Col {col_idx + 1}'}' -> '{field_name}'."
                    ),
                )
            )

    return field_to_idx, tuple(
        _build_col_suggestion(col_idx, hdr, col_assigned.get(col_idx))
        for col_idx, hdr in enumerate(headers)
    )


def _build_col_suggestion(
    col_idx: int,
    header: str,
    assigned: tuple[str | None, float, bool] | None,
) -> ColumnMappingSuggestion:
    if assigned is None:
        return ColumnMappingSuggestion(
            source_column_index=col_idx,
            source_header=header,
            target_field=None,
            confidence=0.0,
            is_ignored=True,
        )
    target_field, conf, is_ignored = assigned
    return ColumnMappingSuggestion(
        source_column_index=col_idx,
        source_header=header,
        target_field=target_field,
        confidence=conf,
        is_ignored=is_ignored,
    )


def _attach_samples(
    suggestions: tuple[ColumnMappingSuggestion, ...],
    data_rows: Sequence[tuple[Any, ...]],
) -> tuple[ColumnMappingSuggestion, ...]:
    enriched: list[ColumnMappingSuggestion] = []
    for s in suggestions:
        samples = tuple(
            str(clean_cell_value(r[s.source_column_index]))
            for r in data_rows[:10]
            if s.source_column_index < len(r) and clean_cell_value(r[s.source_column_index]) is not None
        )[:3]
        enriched.append(
            ColumnMappingSuggestion(
                source_column_index=s.source_column_index,
                source_header=s.source_header,
                target_field=s.target_field,
                confidence=s.confidence,
                sample_values=samples,
                is_ignored=s.is_ignored,
            )
        )
    return tuple(enriched)


def _validate_required_columns(
    sheet_name: str,
    entity: str,
    field_to_idx: dict[str, int],
    data_row_count: int,
    warnings: list[ImportWarning],
) -> None:
    if data_row_count == 0:
        return
    missing: list[str] = []
    if entity == "expense_bills":
        if "title" not in field_to_idx:
            missing.append("title")
        if "amount_base" not in field_to_idx and "amount_original" not in field_to_idx:
            missing.append("amount_base")
    elif entity == "payments":
        has_single = "payment_date" in field_to_idx and ("amount_base" in field_to_idx or "amount_original" in field_to_idx)
        has_dual = ("rent_amount" in field_to_idx or "utilities_amount" in field_to_idx) and (
            "rent_payment_date" in field_to_idx or "utilities_payment_date" in field_to_idx or "payment_date" in field_to_idx
        )
        if "apartment_name" not in field_to_idx:
            missing.append("apartment_name")
        if not has_single and not has_dual:
            missing.append("payment_date / amount_base")
    elif entity == "leases":
        for req in ("apartment_name", "tenant_name", "start_date"):
            if req not in field_to_idx:
                missing.append(req)
    elif entity == "apartments_owners":
        if "name" not in field_to_idx:
            missing.append("name")
    elif entity == "carryovers":
        if "apartment_name" not in field_to_idx or "carryover_balance" not in field_to_idx:
            missing.append("apartment_name / carryover_balance")

    if missing:
        warnings.append(
            ImportWarning(
                sheet_name=sheet_name,
                code="missing_required_column",
                severity="error",
                message=f"Δεν αντιστοιχίστηκαν υποχρεωτικά πεδία ({', '.join(missing)}) στο φύλλο '{sheet_name}'.",
            )
        )


@dataclass(slots=True)
class _PlannedSheet:
    sheet: RawSheet
    detected: _DetectedHeader
    target_entity: str | None
    confidence: float
    is_ignored: bool
    ignore_reason: str | None
    field_to_idx: dict[str, int]
    col_suggestions: tuple[ColumnMappingSuggestion, ...]
    override: SheetMappingOverride | None


class SmartHeuristicAdapter:
    """Offline heuristic importer turning arbitrary `.xlsx`/`.ods`/`.xls` files into `WorkbookBundle`."""

    def parse_file(
        self,
        source: bytes | bytearray | Path | str | BinaryIO,
        *,
        filename: str | None = None,
        default_building_address: str | None = None,
        mapping_overrides: Mapping[str, Any] | SmartMappingOverrides | None = None,
        as_of: date | None = None,
    ) -> SmartParseResult:
        """Read a spreadsheet file/bytes and run heuristic mapping & extraction."""
        wb = read_spreadsheet(source, filename=filename)
        return self.parse_workbook(
            wb,
            default_building_address=default_building_address,
            mapping_overrides=mapping_overrides,
            as_of=as_of,
        )

    def preview_file(
        self,
        source: bytes | bytearray | Path | str | BinaryIO,
        *,
        filename: str | None = None,
        default_building_address: str | None = None,
        mapping_overrides: Mapping[str, Any] | SmartMappingOverrides | None = None,
        import_strategy: str = "append_upsert",
        as_of: date | None = None,
    ) -> ImportPreview:
        """Read a spreadsheet and build a standalone dry-run `ImportPreview`."""
        return self.parse_file(
            source,
            filename=filename,
            default_building_address=default_building_address,
            mapping_overrides=mapping_overrides,
            as_of=as_of,
        ).to_import_preview(import_strategy=import_strategy)

    def preview_workbook(
        self,
        workbook: RawWorkbook,
        *,
        default_building_address: str | None = None,
        mapping_overrides: Mapping[str, Any] | SmartMappingOverrides | None = None,
        import_strategy: str = "append_upsert",
        as_of: date | None = None,
    ) -> ImportPreview:
        """Analyze an in-memory `RawWorkbook` and build a standalone dry-run `ImportPreview`."""
        return self.parse_workbook(
            workbook,
            default_building_address=default_building_address,
            mapping_overrides=mapping_overrides,
            as_of=as_of,
        ).to_import_preview(import_strategy=import_strategy)

    def parse_workbook(
        self,
        workbook: RawWorkbook,
        *,
        default_building_address: str | None = None,
        mapping_overrides: Mapping[str, Any] | SmartMappingOverrides | None = None,
        as_of: date | None = None,
    ) -> SmartParseResult:
        """Heuristically classify sheets/columns, apply user overrides, and build `WorkbookBundle`."""
        overrides = _normalize_overrides(mapping_overrides)
        effective_global_bld = default_building_address or overrides.default_building_address
        warnings: list[ImportWarning] = []
        plans: list[_PlannedSheet] = []

        # Pass 1: Detect headers, classify sheets, map columns
        for sheet in workbook.sheets:
            ov = overrides.sheets.get(sheet.name)
            detected = _detect_headers(sheet, ov.header_row_index if ov else None)
            data_rows = sheet.rows[detected.data_start_row :]

            if ov and ov.is_ignored:
                plans.append(_PlannedSheet(sheet, detected, None, 1.0, True, "Αγνοήθηκε από τον χρήστη.", {}, (), ov))
                continue

            if not (ov and ov.target_entity) and is_ignored_sheet_name(sheet.name):
                plans.append(_PlannedSheet(sheet, detected, None, 1.0, True, "Βοηθητικό ή εκτυπώσιμο φύλλο legacy/μεταδεδομένων.", {}, (), ov))
                continue

            if not sheet.rows or not data_rows:
                if ov and ov.target_entity:
                    target_entity, sheet_conf = ov.target_entity, 1.0
                else:
                    plans.append(_PlannedSheet(sheet, detected, None, 0.0, True, "Κενό φύλλο χωρίς δεδομένα.", {}, (), ov))
                    continue
            else:
                profiles = _build_column_profiles(sheet.rows, detected.data_start_row, detected.max_cols)
                if ov and ov.target_entity:
                    target_entity = ov.target_entity
                    sheet_conf = 1.0
                else:
                    scored = sorted(
                        (
                            (_score_sheet_for_entity(sheet.name, detected.headers, profiles, ent), ent)
                            for ent in FIELD_SYNONYMS
                        ),
                        reverse=True,
                    )
                    sheet_conf, target_entity = scored[0]
                    if sheet_conf < 0.32:
                        warnings.append(
                            ImportWarning(
                                sheet_name=sheet.name,
                                code="unmapped_sheet",
                                severity="warning",
                                message=f"Το φύλλο '{sheet.name}' δεν αναγνωρίστηκε αυτόματα (confidence {sheet_conf:.0%}) και αγνοήθηκε.",
                            )
                        )
                        plans.append(_PlannedSheet(sheet, detected, None, sheet_conf, True, "Χαμηλή αξιοπιστία ταξινόμησης φύλλου.", {}, (), ov))
                        continue

            profiles = _build_column_profiles(sheet.rows, detected.data_start_row, detected.max_cols)
            field_to_idx, raw_suggestions = _map_columns_for_entity(
                sheet.name, detected.headers, profiles, target_entity, ov, warnings
            )
            col_suggestions = _attach_samples(raw_suggestions, data_rows)
            _validate_required_columns(sheet.name, target_entity, field_to_idx, len(data_rows), warnings)
            plans.append(
                _PlannedSheet(sheet, detected, target_entity, sheet_conf, False, None, field_to_idx, col_suggestions, ov)
            )

        # Pass 2: Extract buildings first & infer unique building_address fallback if needed
        buildings = []
        observed_bld_addrs: set[str] = set()
        for plan in plans:
            if plan.is_ignored or plan.target_entity is None:
                continue
            if plan.target_entity == "buildings":
                extracted = extract_buildings(
                    plan.sheet.name, plan.sheet.rows, plan.detected.data_start_row,
                    plan.field_to_idx, plan.detected.headers, warnings,
                )
                buildings.extend(extracted)
                observed_bld_addrs.update(b.address for b in extracted if b.address)
            elif "building_address" in plan.field_to_idx:
                idx = plan.field_to_idx["building_address"]
                for r in plan.sheet.rows[plan.detected.data_start_row :]:
                    val = clean_cell_value(r[idx]) if idx < len(r) else None
                    if isinstance(val, str) and val.strip():
                        observed_bld_addrs.add(val.strip())

        inferred_global_bld = effective_global_bld
        if not inferred_global_bld and len(observed_bld_addrs) == 1:
            inferred_global_bld = next(iter(observed_bld_addrs))

        # Pass 3: Extract all remaining entities & build SheetMappingPreviews
        apartments, owners, alloc_shares, leases, bills, payments, carryovers, oil_p, oil_b = (
            [], [], [], [], [], [], [], [], []
        )
        previews: list[SheetMappingPreview] = []
        for plan in plans:
            data_rows = plan.sheet.rows[plan.detected.data_start_row :]
            sample_rows = tuple(
                tuple("" if c is None else str(c) for c in r)
                for r in data_rows[:5]
                if any(clean_cell_value(c) is not None for c in r)
            )
            previews.append(
                SheetMappingPreview(
                    source_sheet_name=plan.sheet.name,
                    target_entity=plan.target_entity,
                    confidence=plan.confidence,
                    header_row_index=plan.detected.header_row_index,
                    data_row_count=len(data_rows),
                    is_ignored=plan.is_ignored,
                    ignore_reason=plan.ignore_reason,
                    column_mappings=plan.col_suggestions,
                    sample_rows=sample_rows,
                )
            )
            if plan.is_ignored or plan.target_entity is None or plan.target_entity == "buildings":
                continue

            sheet_bld = (plan.override.default_building_address if plan.override else None) or inferred_global_bld
            args = (
                plan.sheet.name,
                plan.sheet.rows,
                plan.detected.data_start_row,
                plan.field_to_idx,
                plan.detected.headers,
                sheet_bld,
                warnings,
            )
            ent = plan.target_entity
            if ent == "apartments_owners":
                a_rows, o_rows = extract_apartments_and_owners(*args)
                apartments.extend(a_rows)
                owners.extend(o_rows)
            elif ent == "allocation_shares":
                alloc_shares.extend(extract_allocation_shares(*args))
            elif ent == "leases":
                leases.extend(extract_leases(*args))
            elif ent == "expense_bills":
                bills.extend(extract_expense_bills(*args))
            elif ent == "payments":
                payments.extend(extract_payments(*args))
            elif ent == "carryovers":
                carryovers.extend(extract_carryovers(*args))
            elif ent == "oil":
                op_rows, ob_rows = extract_oil(*args)
                oil_p.extend(op_rows)
                oil_b.extend(ob_rows)

        occupancy_periods = derive_occupancy_from_leases(leases, as_of=as_of)
        bundle = WorkbookBundle(
            schema_version=SCHEMA_VERSION,
            source_format=f"smart_{workbook.source_format}",
            buildings=tuple(buildings),
            apartments=tuple(apartments),
            owners=tuple(owners),
            occupancy_periods=occupancy_periods,
            allocation_shares=tuple(alloc_shares),
            leases=tuple(leases),
            expense_bills=tuple(bills),
            payments=tuple(payments),
            oil_purchases=tuple(oil_p),
            oil_tank_balances=tuple(oil_b),
            carryovers=tuple(carryovers),
        )
        return SmartParseResult(
            bundle=bundle,
            sheet_previews=tuple(previews),
            warnings=tuple(warnings),
            source_filename=workbook.filename,
            source_format=workbook.source_format,
        )


__all__ = [
    "MAX_HEADER_SCAN_ROWS",
    "SheetMappingOverride",
    "SmartHeuristicAdapter",
    "SmartMappingError",
    "SmartMappingOverrides",
    "SmartParseResult",
]
