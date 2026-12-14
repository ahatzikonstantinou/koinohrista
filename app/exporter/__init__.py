"""Human-readable roundtrip Excel (.xlsx) exporter package with configurable themes."""

from __future__ import annotations

from app.exporter._styles import (
    BUILTIN_THEMES,
    HEX_COLOR_RE,
    ExcelTheme,
    ThemeValidationError,
    WorkbookStyles,
    build_workbook_styles,
    clone_theme,
    hex_to_openpyxl_argb,
    hex_to_openpyxl_rgb,
    resolve_theme,
    validate_hex_color,
)
from app.exporter._worksheet_writer import (
    FORMULA_INJECTION_PREFIXES,
    SHEET_COLUMNS,
    ColSpec,
    sanitize_formula_cell,
)
from app.exporter._scope import (
    ExportScope,
    IbanCryptoPort,
    filter_bundle_by_scope,
    mask_tax_id,
    sanitize_iban_value,
)
from app.exporter.excel_exporter import (
    ExcelExporter,
    export_bundle_to_xlsx,
    export_organization_to_xlsx,
)

__all__ = [
    "BUILTIN_THEMES",
    "HEX_COLOR_RE",
    "FORMULA_INJECTION_PREFIXES",
    "SHEET_COLUMNS",
    "ColSpec",
    "ExcelTheme",
    "ThemeValidationError",
    "WorkbookStyles",
    "validate_hex_color",
    "hex_to_openpyxl_rgb",
    "hex_to_openpyxl_argb",
    "resolve_theme",
    "clone_theme",
    "build_workbook_styles",
    "IbanCryptoPort",
    "ExportScope",
    "ExcelExporter",
    "sanitize_formula_cell",
    "mask_tax_id",
    "sanitize_iban_value",
    "filter_bundle_by_scope",
    "export_bundle_to_xlsx",
    "export_organization_to_xlsx",
]
