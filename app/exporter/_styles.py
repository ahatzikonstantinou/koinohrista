"""Configurable JSON-serializable Excel themes and openpyxl style builders.

Enforces strict 6-digit HEX color validation (`^#[0-9A-Fa-f]{6}$`) so openpyxl
never raises ValueError on malformed theme overrides. Zero DB/framework dependencies.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from app.importer.schema import (
    SHEET_ALLOCATION_PROFILES,
    SHEET_APARTMENTS_OWNERS,
    SHEET_BUILDINGS,
    SHEET_CARRYOVERS,
    SHEET_EXPENSE_BILLS,
    SHEET_LEASES,
    SHEET_OIL_MEASUREMENTS,
    SHEET_OIL_PURCHASES,
    SHEET_OIL_SETTLEMENTS,
    SHEET_PAYMENTS,
)

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_MIN_FONT_SIZE = 8
_MAX_FONT_SIZE = 24


class ThemeValidationError(ValueError):
    """Raised when an ExcelTheme contains an invalid 6-digit HEX color or property."""


def validate_hex_color(value: Any, field_name: str = "color") -> str:
    """Validate and normalize a strict 6-digit HEX color string (`#RRGGBB`)."""
    if not isinstance(value, str):
        raise ThemeValidationError(
            f"Theme field '{field_name}' must be a 6-digit HEX string (#RRGGBB), got {type(value).__name__}"
        )
    cleaned = value.strip()
    if not HEX_COLOR_RE.fullmatch(cleaned):
        raise ThemeValidationError(
            f"Theme field '{field_name}' must match ^#[0-9A-Fa-f]{{6}}$, got {value!r}"
        )
    return cleaned.upper()


def hex_to_openpyxl_rgb(hex_color: str) -> str:
    """Convert a validated `#RRGGBB` string into openpyxl's `RRGGBB` hex format."""
    normalized = validate_hex_color(hex_color)
    return normalized[1:]


def hex_to_openpyxl_argb(hex_color: str) -> str:
    """Convert a validated `#RRGGBB` string into openpyxl's `FFRRGGBB` aRGB format."""
    return f"FF{hex_to_openpyxl_rgb(hex_color)}"


@dataclass(frozen=True, slots=True)
class ExcelTheme:
    """JSON-serializable visual theme configuration for canonical `.xlsx` exports."""

    name: str = "corporate_navy"
    font_family: str = "Calibri"
    header_font_size: int = 11
    body_font_size: int = 10
    header_bg: str = "#1B365D"
    header_fg: str = "#FFFFFF"
    zebra_even_bg: str = "#F4F7FA"
    zebra_odd_bg: str = "#FFFFFF"
    accent_bg: str = "#E6EEF8"
    border_color: str = "#CBD5E1"
    text_color: str = "#1E293B"
    muted_text_color: str = "#64748B"
    tab_color_structure: str = "#1B365D"
    tab_color_tenancy: str = "#0F766E"
    tab_color_ledger: str = "#1D4ED8"
    tab_color_oil: str = "#B45309"
    sheet_tab_colors: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ThemeValidationError("Theme 'name' must be a non-empty string")
        if not isinstance(self.font_family, str) or not self.font_family.strip():
            raise ThemeValidationError("Theme 'font_family' must be a non-empty string")
        object.__setattr__(self, "name", self.name.strip())
        object.__setattr__(self, "font_family", self.font_family.strip())

        for size_field in ("header_font_size", "body_font_size"):
            size_val = getattr(self, size_field)
            if (
                not isinstance(size_val, int)
                or isinstance(size_val, bool)
                or not (_MIN_FONT_SIZE <= size_val <= _MAX_FONT_SIZE)
            ):
                raise ThemeValidationError(
                    f"Theme '{size_field}' must be an integer between {_MIN_FONT_SIZE} and {_MAX_FONT_SIZE}"
                )

        color_fields = (
            "header_bg",
            "header_fg",
            "zebra_even_bg",
            "zebra_odd_bg",
            "accent_bg",
            "border_color",
            "text_color",
            "muted_text_color",
            "tab_color_structure",
            "tab_color_tenancy",
            "tab_color_ledger",
            "tab_color_oil",
        )
        for col_field in color_fields:
            normalized = validate_hex_color(getattr(self, col_field), col_field)
            object.__setattr__(self, col_field, normalized)

        if not isinstance(self.sheet_tab_colors, Mapping):
            raise ThemeValidationError("Theme 'sheet_tab_colors' must be a mapping")
        normalized_tabs: dict[str, str] = {}
        for sheet_name, color_val in self.sheet_tab_colors.items():
            if not isinstance(sheet_name, str) or not sheet_name.strip():
                raise ThemeValidationError("Keys in 'sheet_tab_colors' must be non-empty strings")
            normalized_tabs[sheet_name] = validate_hex_color(
                color_val, f"sheet_tab_colors[{sheet_name!r}]"
            )
        object.__setattr__(self, "sheet_tab_colors", normalized_tabs)

    def tab_color_for_sheet(self, sheet_name: str) -> str:
        """Resolve the validated `#RRGGBB` worksheet tab color for a canonical sheet."""
        if sheet_name in self.sheet_tab_colors:
            return self.sheet_tab_colors[sheet_name]
        if sheet_name in (SHEET_BUILDINGS, SHEET_APARTMENTS_OWNERS, SHEET_ALLOCATION_PROFILES):
            return self.tab_color_structure
        if sheet_name == SHEET_LEASES:
            return self.tab_color_tenancy
        if sheet_name in (SHEET_EXPENSE_BILLS, SHEET_PAYMENTS, SHEET_CARRYOVERS):
            return self.tab_color_ledger
        if sheet_name in (SHEET_OIL_PURCHASES, SHEET_OIL_MEASUREMENTS, SHEET_OIL_SETTLEMENTS):
            return self.tab_color_oil
        return self.header_bg

    def to_dict(self) -> dict[str, Any]:
        """Serialize this theme into a JSON-compatible dictionary."""
        return {
            "name": self.name,
            "font_family": self.font_family,
            "header_font_size": self.header_font_size,
            "body_font_size": self.body_font_size,
            "header_bg": self.header_bg,
            "header_fg": self.header_fg,
            "zebra_even_bg": self.zebra_even_bg,
            "zebra_odd_bg": self.zebra_odd_bg,
            "accent_bg": self.accent_bg,
            "border_color": self.border_color,
            "text_color": self.text_color,
            "muted_text_color": self.muted_text_color,
            "tab_color_structure": self.tab_color_structure,
            "tab_color_tenancy": self.tab_color_tenancy,
            "tab_color_ledger": self.tab_color_ledger,
            "tab_color_oil": self.tab_color_oil,
            "sheet_tab_colors": dict(self.sheet_tab_colors),
        }

    def to_json(self, *, indent: int | None = None) -> str:
        """Serialize this theme to a JSON string."""
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        base: ExcelTheme | None = None,
    ) -> ExcelTheme:
        """Build and validate an `ExcelTheme` from a JSON mapping (with optional preset merge)."""
        if not isinstance(data, Mapping):
            raise ThemeValidationError("Theme payload must be a mapping")

        preset_name = data.get("preset")
        resolved_base = base
        if preset_name is not None:
            if not isinstance(preset_name, str) or preset_name.strip().lower() not in BUILTIN_THEMES:
                raise ThemeValidationError(f"Unknown base theme preset: {preset_name!r}")
            resolved_base = BUILTIN_THEMES[preset_name.strip().lower()]
        elif resolved_base is None:
            resolved_base = BUILTIN_THEMES["corporate_navy"]

        merged = resolved_base.to_dict()
        allowed_keys = set(merged.keys())
        for key, value in data.items():
            if key == "preset":
                continue
            if key not in allowed_keys:
                raise ThemeValidationError(f"Unknown ExcelTheme property: {key!r}")
            if key == "sheet_tab_colors":
                if not isinstance(value, Mapping):
                    raise ThemeValidationError("Theme 'sheet_tab_colors' must be a mapping")
                combined_tabs = dict(merged["sheet_tab_colors"])
                combined_tabs.update(value)
                merged[key] = combined_tabs
            else:
                merged[key] = value
        return cls(**merged)

    @classmethod
    def from_json(
        cls,
        raw_json: str,
        *,
        base: ExcelTheme | None = None,
    ) -> ExcelTheme:
        """Deserialize and validate an `ExcelTheme` from a JSON string."""
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise ThemeValidationError(f"Invalid theme JSON: {exc}") from exc
        if not isinstance(parsed, Mapping):
            raise ThemeValidationError("Theme JSON must decode to an object")
        return cls.from_dict(parsed, base=base)


BUILTIN_THEMES: dict[str, ExcelTheme] = {
    "corporate_navy": ExcelTheme(
        name="corporate_navy",
        font_family="Calibri",
        header_font_size=11,
        body_font_size=10,
        header_bg="#1B365D",
        header_fg="#FFFFFF",
        zebra_even_bg="#F4F7FA",
        zebra_odd_bg="#FFFFFF",
        accent_bg="#E6EEF8",
        border_color="#CBD5E1",
        text_color="#1E293B",
        muted_text_color="#64748B",
        tab_color_structure="#1B365D",
        tab_color_tenancy="#0F766E",
        tab_color_ledger="#1D4ED8",
        tab_color_oil="#B45309",
    ),
    "emerald_clean": ExcelTheme(
        name="emerald_clean",
        font_family="Calibri",
        header_font_size=11,
        body_font_size=10,
        header_bg="#065F46",
        header_fg="#FFFFFF",
        zebra_even_bg="#ECFDF5",
        zebra_odd_bg="#FFFFFF",
        accent_bg="#D1FAE5",
        border_color="#A7F3D0",
        text_color="#064E3B",
        muted_text_color="#047857",
        tab_color_structure="#065F46",
        tab_color_tenancy="#0D9488",
        tab_color_ledger="#059669",
        tab_color_oil="#D97706",
    ),
    "warm_minimal": ExcelTheme(
        name="warm_minimal",
        font_family="Calibri",
        header_font_size=11,
        body_font_size=10,
        header_bg="#44403C",
        header_fg="#FAF8F5",
        zebra_even_bg="#FAF8F5",
        zebra_odd_bg="#FFFFFF",
        accent_bg="#F5F5F4",
        border_color="#D6D3D1",
        text_color="#292524",
        muted_text_color="#78716C",
        tab_color_structure="#44403C",
        tab_color_tenancy="#78716C",
        tab_color_ledger="#57534E",
        tab_color_oil="#A16207",
    ),
    "high_contrast": ExcelTheme(
        name="high_contrast",
        font_family="Calibri",
        header_font_size=11,
        body_font_size=10,
        header_bg="#000000",
        header_fg="#FFFFFF",
        zebra_even_bg="#E5E7EB",
        zebra_odd_bg="#FFFFFF",
        accent_bg="#D1D5DB",
        border_color="#111827",
        text_color="#000000",
        muted_text_color="#1F2937",
        tab_color_structure="#000000",
        tab_color_tenancy="#1F2937",
        tab_color_ledger="#374151",
        tab_color_oil="#7C2D12",
    ),
}


def resolve_theme(
    theme: ExcelTheme | str | Mapping[str, Any] | None = None,
) -> ExcelTheme:
    """Resolve a theme preset name, JSON mapping, or `ExcelTheme` instance."""
    if theme is None:
        return BUILTIN_THEMES["corporate_navy"]
    if isinstance(theme, ExcelTheme):
        return theme
    if isinstance(theme, str):
        key = theme.strip().lower()
        if key in BUILTIN_THEMES:
            return BUILTIN_THEMES[key]
        if key.startswith("{"):
            return ExcelTheme.from_json(theme)
        raise ThemeValidationError(
            f"Unknown Excel theme preset {theme!r}. Expected one of: {', '.join(BUILTIN_THEMES)}"
        )
    if isinstance(theme, Mapping):
        return ExcelTheme.from_dict(theme)
    raise ThemeValidationError(f"Unsupported theme type: {type(theme).__name__}")


def clone_theme(theme: ExcelTheme, **overrides: Any) -> ExcelTheme:
    """Return a validated copy of `theme` with field overrides applied."""
    return replace(theme, **overrides)


@dataclass(frozen=True, slots=True)
class WorkbookStyles:
    """Pre-constructed openpyxl style objects for a resolved `ExcelTheme`."""

    theme: ExcelTheme
    header_font: Font
    header_fill: PatternFill
    header_border: Border
    header_alignment: Alignment
    body_font: Font
    muted_font: Font
    even_fill: PatternFill
    odd_fill: PatternFill
    cell_border: Border
    align_left: Alignment
    align_center: Alignment
    align_right: Alignment


def build_workbook_styles(theme: ExcelTheme) -> WorkbookStyles:
    """Instantiate reusable openpyxl Font/Fill/Border/Alignment objects for `theme`."""
    header_argb = hex_to_openpyxl_argb(theme.header_bg)
    header_fg_argb = hex_to_openpyxl_argb(theme.header_fg)
    even_argb = hex_to_openpyxl_argb(theme.zebra_even_bg)
    odd_argb = hex_to_openpyxl_argb(theme.zebra_odd_bg)
    border_argb = hex_to_openpyxl_argb(theme.border_color)
    text_argb = hex_to_openpyxl_argb(theme.text_color)
    muted_argb = hex_to_openpyxl_argb(theme.muted_text_color)

    thin_side = Side(border_style="thin", color=border_argb)
    header_bottom = Side(border_style="medium", color=border_argb)

    return WorkbookStyles(
        theme=theme,
        header_font=Font(
            name=theme.font_family,
            size=theme.header_font_size,
            bold=True,
            color=header_fg_argb,
        ),
        header_fill=PatternFill(fill_type="solid", fgColor=header_argb),
        header_border=Border(
            left=thin_side,
            right=thin_side,
            top=thin_side,
            bottom=header_bottom,
        ),
        header_alignment=Alignment(
            horizontal="center",
            vertical="center",
            wrap_text=True,
        ),
        body_font=Font(
            name=theme.font_family,
            size=theme.body_font_size,
            color=text_argb,
        ),
        muted_font=Font(
            name=theme.font_family,
            size=theme.body_font_size,
            color=muted_argb,
        ),
        even_fill=PatternFill(fill_type="solid", fgColor=even_argb),
        odd_fill=PatternFill(fill_type="solid", fgColor=odd_argb),
        cell_border=Border(
            left=thin_side,
            right=thin_side,
            top=thin_side,
            bottom=thin_side,
        ),
        align_left=Alignment(horizontal="left", vertical="center"),
        align_center=Alignment(horizontal="center", vertical="center"),
        align_right=Alignment(horizontal="right", vertical="center"),
    )
