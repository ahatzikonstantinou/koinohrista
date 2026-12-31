"""Context view models, role/shell constants and pure preference resolvers.

Part of the UIContext package split: no SQLAlchemy / FastAPI imports.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.countries import CountryRegistry, EffectiveConfig
from app.domain.building import BuildingRecord
from app.domain.iam import IamUserRecord
from app.iam.interfaces import (
    MANAGEMENT_ROLES as _IAM_MANAGEMENT_ROLES,
    PORTAL_ROLES,
    ActorContext,
)

ShellType = Literal["main_workspace", "tenant_portal", "field_portal", "agent_portal"]
ShellUrl = Literal["/", "/portal/tenant", "/portal/field", "/portal/agent"]
DensityMode = Literal["bento_cards", "compact_grid"]
ThemeMode = Literal["light", "dark", "high_contrast"]
AccentPreset = Literal["warm", "calm", "custom"]
FontScalePct = Literal[100, 120, 140]
TextDirection = Literal["ltr", "rtl"]
SiloName = Literal["BUILDING_SILO", "OWNERSHIP_SILO", "TENANCY_SILO"]

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
COMPACT_DENSITY_THRESHOLD = 5

MANAGEMENT_ROLES: frozenset[str] = _IAM_MANAGEMENT_ROLES
BUILDING_WIDE_ROLES: frozenset[str] = frozenset(
    {"org_admin", "building_admin", "accountant"}
)
RTL_LANG_PREFIXES: frozenset[str] = frozenset({"ar", "he", "iw", "fa", "ur"})

ROLE_DISPLAY_ORDER: tuple[str, ...] = (
    "org_admin",
    "building_admin",
    "unit_owner",
    "co_owner",
    "property_manager",
    "accountant",
    "emergency_delegate",
    "tenant",
    "co_tenant",
    "field_staff",
    "agent",
)

_ROLE_SHELL_MAP: dict[str, tuple[ShellType, ShellUrl]] = {
    "org_admin": ("main_workspace", "/"),
    "building_admin": ("main_workspace", "/"),
    "unit_owner": ("main_workspace", "/"),
    "co_owner": ("main_workspace", "/"),
    "property_manager": ("main_workspace", "/"),
    "accountant": ("main_workspace", "/"),
    "emergency_delegate": ("main_workspace", "/"),
    "tenant": ("tenant_portal", "/portal/tenant"),
    "co_tenant": ("tenant_portal", "/portal/tenant"),
    "magic_link": ("tenant_portal", "/portal/tenant"),
    "field_staff": ("field_portal", "/portal/field"),
    "agent": ("agent_portal", "/portal/agent"),
}


class WorkspaceOption(BaseModel):
    """Single switchable workspace entry for a distinct active role."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: str
    shell_type: ShellType
    shell_url: ShellUrl
    label_key: str
    is_active: bool
    is_management: bool


class WorkspaceSwitcherViewModel(BaseModel):
    """Multi-role switcher visibility, management checkboxes, and exclusive portal switches."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    show: bool
    active_role: str
    active_roles: tuple[str, ...] = ()
    management_role_options: tuple[WorkspaceOption, ...] = ()
    portal_options: tuple[WorkspaceOption, ...] = ()
    options: tuple[WorkspaceOption, ...] = ()
    return_to_management_url: str | None = None
    return_to_management_role: str | None = None


class NavItemViewModel(BaseModel):
    """Role-, Silo-, and module-filtered navigation entry (Zero Dead UI)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    label_key: str
    route: str
    silo: SiloName
    guide_id: str | None = None
    is_read_only: bool = False
    mobile_primary: bool = False


class AccessibilityPreferencesViewModel(BaseModel):
    """2-axis visual theme, typography scaling, and locale/RTL preferences."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    theme_mode: ThemeMode = "light"
    accent_preset: AccentPreset = "warm"
    accent_custom_hex: str | None = None
    font_scale_pct: FontScalePct = 100
    ui_language: str = "el"
    text_direction: TextDirection = "ltr"

    @field_validator("accent_custom_hex")
    @classmethod
    def _validate_custom_hex(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not HEX_COLOR_RE.fullmatch(cleaned):
            raise ValueError("accent_custom_hex must match ^#[0-9A-Fa-f]{6}$")
        return cleaned.upper()


class BuildingOptionViewModel(BaseModel):
    """Building entry for the shell building selector."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    name: str


class UIContextViewModel(BaseModel):
    """Top-level resolved UI shell, navigation, density, and preference contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    user_uuid: str | None = None
    active_role: str
    active_roles: tuple[str, ...] = ()
    is_magic_link: bool = False
    shell_type: ShellType
    shell_url: ShellUrl
    building_uuid: str | None = None
    building_name: str | None = None
    buildings: tuple[BuildingOptionViewModel, ...] = ()
    screen: str = "units"
    density: DensityMode = "bento_cards"
    apartment_count: int = 0
    country_code: str = "GR"
    base_currency: str = "EUR"
    reporting_currency: str = "EUR"
    measurement_system: str = "metric"
    billing_model: str = "monthly_actual"
    has_oil_tank: bool = False
    can_create_building: bool = False
    enabled_modules: tuple[str, ...] = ()
    navigation_items: tuple[NavItemViewModel, ...] = ()
    workspace_switcher: WorkspaceSwitcherViewModel
    accessibility: AccessibilityPreferencesViewModel = Field(
        default_factory=AccessibilityPreferencesViewModel
    )


def resolve_shell_for_role(
    role: str,
    *,
    magic_link_scope: Mapping[str, Any] | None = None,
) -> tuple[ShellType, ShellUrl]:
    """Map an IAM role (or magic-link scope) to its Workspace/Portal shell."""
    normalized = role.strip().lower()
    if normalized in _ROLE_SHELL_MAP:
        if normalized == "magic_link" and isinstance(magic_link_scope, Mapping):
            perms = magic_link_scope.get("permissions")
            if isinstance(perms, Mapping):
                declared = str(perms.get("role") or "").strip().lower()
                if declared in _ROLE_SHELL_MAP:
                    return _ROLE_SHELL_MAP[declared]
        return _ROLE_SHELL_MAP[normalized]
    return ("main_workspace", "/")


def _role_sort_key(role: str) -> tuple[int, str]:
    try:
        return (ROLE_DISPLAY_ORDER.index(role), role)
    except ValueError:
        return (len(ROLE_DISPLAY_ORDER), role)


def _resolve_text_direction(ui_language: str, effective_config: EffectiveConfig) -> TextDirection:
    configured = effective_config.localization.get("text_direction")
    if configured in ("ltr", "rtl"):
        return configured
    base_lang = ui_language.strip().lower().split("-")[0].split("_")[0]
    if base_lang in RTL_LANG_PREFIXES:
        return "rtl"
    return "ltr"


def _normalize_hex(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if HEX_COLOR_RE.fullmatch(cleaned):
        return cleaned.upper()
    return None


def resolve_accessibility_inputs(
    *,
    actor: ActorContext,
    user: IamUserRecord | None,
) -> tuple[AccessibilityPreferencesViewModel, dict[str, Any], dict[str, Any]]:
    pack = dict(actor.user_locale_pack)
    if user is not None:
        theme_raw = user.theme_mode
        font_raw = user.font_scale_pct
        lang_raw = user.ui_language
        ui_prefs = dict(user.ui_preferences_json)
        locale_input: dict[str, Any] = {
            "ui_language": user.ui_language,
            "reporting_currency": user.reporting_currency,
            "tax_residence_country": user.tax_residence_country,
            "locale_country_code": user.locale_country_code,
        }
    else:
        theme_raw = pack.get("theme_mode", "light")
        font_raw = pack.get("font_scale_pct", 100)
        lang_raw = pack.get("ui_language", "el")
        raw_prefs = pack.get("ui_preferences")
        ui_prefs = dict(raw_prefs) if isinstance(raw_prefs, Mapping) else {}
        locale_input = dict(pack)

    theme_mode: ThemeMode = (
        theme_raw if theme_raw in ("light", "dark", "high_contrast") else "light"
    )
    font_scale_pct: FontScalePct = font_raw if font_raw in (100, 120, 140) else 100

    raw_preset = ui_prefs.get("accent_preset", "warm")
    accent_preset: AccentPreset = (
        raw_preset if raw_preset in ("warm", "calm", "custom") else "warm"
    )
    accent_custom_hex = _normalize_hex(ui_prefs.get("accent_custom_hex"))
    if accent_preset == "custom" and accent_custom_hex is None:
        accent_preset = "warm"

    ui_language = str(lang_raw or "el").strip().lower() or "el"
    prefs_vm = AccessibilityPreferencesViewModel(
        theme_mode=theme_mode,
        accent_preset=accent_preset,
        accent_custom_hex=accent_custom_hex,
        font_scale_pct=font_scale_pct,
        ui_language=ui_language,
        text_direction="ltr",
    )
    return prefs_vm, ui_prefs, locale_input


def resolve_effective_config(
    *,
    building: BuildingRecord | None,
    user: IamUserRecord | None,
    user_locale_input: Mapping[str, Any],
) -> EffectiveConfig:
    country_code = (
        building.country_code
        if building is not None
        else (
            user.locale_country_code
            if user is not None
            else str(user_locale_input.get("locale_country_code") or "GR")
        )
    )
    building_overrides: dict[str, Any] | None = None
    if building is not None:
        building_overrides = {
            "base_currency": building.base_currency,
            "billing_model": building.billing_model,
            "rent_period_type": building.rent_period_type,
            "includes_utilities": building.includes_utilities,
            **building.module_overrides,
        }
    return CountryRegistry.resolve(
        country_code,
        building_overrides=building_overrides,
        user_locale=user_locale_input,
    )
