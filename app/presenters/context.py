"""UIContextPresenter — Shell routing, Multi-Role Workspace Switcher & Zero Dead UI.

Resolves the UI shell, navigation items, enabled modules, adaptive density, and
accessibility preferences by intersecting:
    ActorContext (Role & Silos) ∩ EffectiveConfig (CountryRegistry) ∩ Density

Depends exclusively on repository ports, pure domain records, ``SiloPolicyEngine``,
``CountryRegistry``, and Pydantic v2 — zero SQLAlchemy or FastAPI imports.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.countries import CountryRegistry, EffectiveConfig
from app.domain.building import BuildingRecord
from app.domain.iam import IamUserRecord
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort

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

_MANAGEMENT_ROLES: frozenset[str] = frozenset(
    {
        "org_admin",
        "building_admin",
        "unit_owner",
        "co_owner",
        "property_manager",
        "accountant",
        "emergency_delegate",
    }
)
_BUILDING_WIDE_ROLES: frozenset[str] = frozenset(
    {"org_admin", "building_admin", "accountant", "emergency_delegate"}
)
_RTL_LANG_PREFIXES: frozenset[str] = frozenset({"ar", "he", "iw", "fa", "ur"})

_ROLE_DISPLAY_ORDER: tuple[str, ...] = (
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

_MODULE_ROLE_ELIGIBILITY: tuple[tuple[str, str, frozenset[str]], ...] = (
    (
        "common_charges",
        "common_charges",
        frozenset(
            {
                "org_admin",
                "building_admin",
                "unit_owner",
                "co_owner",
                "property_manager",
                "accountant",
                "emergency_delegate",
                "tenant",
                "co_tenant",
                "magic_link",
            }
        ),
    ),
    (
        "heating_oil",
        "has_oil_tank",
        frozenset(
            {
                "org_admin",
                "building_admin",
                "unit_owner",
                "co_owner",
                "property_manager",
                "accountant",
                "emergency_delegate",
                "tenant",
                "co_tenant",
                "magic_link",
            }
        ),
    ),
    (
        "reserve_fund",
        "reserve_fund",
        frozenset(
            {
                "org_admin",
                "building_admin",
                "unit_owner",
                "co_owner",
                "accountant",
                "emergency_delegate",
            }
        ),
    ),
    (
        "short_term_rental",
        "short_term_rental",
        frozenset(
            {
                "org_admin",
                "unit_owner",
                "co_owner",
                "property_manager",
                "emergency_delegate",
            }
        ),
    ),
    (
        "management_handover",
        "management_handover",
        frozenset(
            {
                "org_admin",
                "building_admin",
                "unit_owner",
                "co_owner",
                "emergency_delegate",
            }
        ),
    ),
)

# Tuple fields: (id, route, silo, required_module, is_read_only, mobile_primary)
_NavSpec = tuple[str, str, SiloName, str | None, bool, bool]

_ADMIN_NAV_SPECS: tuple[_NavSpec, ...] = (
    ("dashboard", "#dashboard", "BUILDING_SILO", None, False, True),
    ("units", "#units", "BUILDING_SILO", None, False, True),
    ("expenses", "#expenses", "BUILDING_SILO", None, False, True),
    ("ingestion", "#ingestion", "BUILDING_SILO", None, False, False),
    ("common_charges", "#common-charges", "BUILDING_SILO", "common_charges", False, True),
    ("heating_oil", "#heating-oil", "BUILDING_SILO", "heating_oil", False, False),
    ("payments", "#payments", "BUILDING_SILO", None, False, False),
    ("import_export", "#import-export", "BUILDING_SILO", None, False, False),
    ("settings", "#settings", "BUILDING_SILO", None, False, False),
)

_OWNER_NAV_SPECS: tuple[_NavSpec, ...] = (
    ("dashboard", "#dashboard", "OWNERSHIP_SILO", None, False, True),
    ("units", "#units", "OWNERSHIP_SILO", None, False, True),
    ("leases", "#leases", "TENANCY_SILO", None, False, True),
    ("payments", "#payments", "OWNERSHIP_SILO", None, False, True),
    ("expenses", "#expenses", "OWNERSHIP_SILO", None, False, False),
    ("ingestion", "#ingestion", "OWNERSHIP_SILO", None, False, False),
    ("common_charges", "#common-charges", "BUILDING_SILO", "common_charges", True, False),
    ("heating_oil", "#heating-oil", "BUILDING_SILO", "heating_oil", True, False),
    ("import_export", "#import-export", "OWNERSHIP_SILO", None, False, False),
    ("settings", "#settings", "OWNERSHIP_SILO", None, False, False),
)

_TENANT_NAV_SPECS: tuple[_NavSpec, ...] = (
    ("portal_home", "/portal/tenant", "TENANCY_SILO", None, False, True),
    ("common_charges", "#common-charges", "TENANCY_SILO", "common_charges", True, True),
    ("heating_oil", "#heating-oil", "TENANCY_SILO", "heating_oil", True, False),
)

_NAV_SPECS_BY_ROLE: dict[str, tuple[_NavSpec, ...]] = {
    "org_admin": _ADMIN_NAV_SPECS,
    "building_admin": _ADMIN_NAV_SPECS,
    "unit_owner": _OWNER_NAV_SPECS,
    "co_owner": _OWNER_NAV_SPECS,
    "property_manager": (
        ("dashboard", "#dashboard", "OWNERSHIP_SILO", None, False, True),
        ("units", "#units", "OWNERSHIP_SILO", None, False, True),
        ("leases", "#leases", "TENANCY_SILO", None, True, True),
        ("payments", "#payments", "OWNERSHIP_SILO", None, False, True),
        ("expenses", "#expenses", "OWNERSHIP_SILO", None, False, False),
        ("ingestion", "#ingestion", "OWNERSHIP_SILO", None, False, False),
        ("common_charges", "#common-charges", "BUILDING_SILO", "common_charges", True, False),
        ("heating_oil", "#heating-oil", "BUILDING_SILO", "heating_oil", True, False),
        ("import_export", "#import-export", "OWNERSHIP_SILO", None, False, False),
    ),
    "accountant": (
        ("dashboard", "#dashboard", "BUILDING_SILO", None, True, True),
        ("common_charges", "#common-charges", "BUILDING_SILO", "common_charges", True, False),
        ("heating_oil", "#heating-oil", "BUILDING_SILO", "heating_oil", True, False),
        ("reports", "#reports", "BUILDING_SILO", None, True, True),
        ("import_export", "#import-export", "BUILDING_SILO", None, True, True),
    ),
    "emergency_delegate": (
        ("dashboard", "#dashboard", "BUILDING_SILO", None, True, True),
        ("units", "#units", "OWNERSHIP_SILO", None, True, True),
        ("payments", "#payments", "OWNERSHIP_SILO", None, True, True),
        ("common_charges", "#common-charges", "BUILDING_SILO", "common_charges", True, False),
        ("heating_oil", "#heating-oil", "BUILDING_SILO", "heating_oil", True, False),
    ),
    "field_staff": (("field_tasks", "/portal/field", "BUILDING_SILO", None, False, True),),
    "agent": (("agent_showcase", "/portal/agent", "OWNERSHIP_SILO", None, True, True),),
    "tenant": _TENANT_NAV_SPECS,
    "co_tenant": _TENANT_NAV_SPECS,
    "magic_link": _TENANT_NAV_SPECS,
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
    """Multi-role switcher visibility, distinct role options, and portal return link."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    show: bool
    active_role: str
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


class UIContextViewModel(BaseModel):
    """Top-level resolved UI shell, navigation, density, and preference contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    user_uuid: str | None = None
    active_role: str
    is_magic_link: bool = False
    shell_type: ShellType
    shell_url: ShellUrl
    building_uuid: str | None = None
    building_name: str | None = None
    screen: str = "units"
    density: DensityMode = "bento_cards"
    apartment_count: int = 0
    country_code: str = "GR"
    base_currency: str = "EUR"
    reporting_currency: str = "EUR"
    measurement_system: str = "metric"
    billing_model: str = "monthly_actual"
    has_oil_tank: bool = False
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
        return (_ROLE_DISPLAY_ORDER.index(role), role)
    except ValueError:
        return (len(_ROLE_DISPLAY_ORDER), role)


def _resolve_text_direction(ui_language: str, effective_config: EffectiveConfig) -> TextDirection:
    configured = effective_config.localization.get("text_direction")
    if configured in ("ltr", "rtl"):
        return configured
    base_lang = ui_language.strip().lower().split("-")[0].split("_")[0]
    if base_lang in _RTL_LANG_PREFIXES:
        return "rtl"
    return "ltr"


def _normalize_hex(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if HEX_COLOR_RE.fullmatch(cleaned):
        return cleaned.upper()
    return None


class UIContextPresenter:
    """Pure hexagonal presenter assembling the user's UI shell and navigation context."""

    def __init__(
        self,
        *,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        policy_engine: SiloPolicyEngine,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._policy_engine = policy_engine

    def present(
        self,
        actor: ActorContext,
        *,
        building_uuid: str | None = None,
        screen: str = "units",
        as_of: datetime | None = None,
    ) -> UIContextViewModel:
        """Build a Silo-safe, Zero-Dead-UI `UIContextViewModel` for the current actor."""
        now = as_of or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        org = self._iam_repo.get_organization_by_uuid(actor.organization_uuid)
        if org is None or org.id is None or not org.is_active:
            raise SiloAccessDeniedError("Target not found.")

        user: IamUserRecord | None = None
        if actor.user_uuid is not None:
            user = self._iam_repo.get_user_by_uuid(actor.user_uuid)
            if user is None or not user.is_active:
                raise SiloAccessDeniedError("Target not found.")

        building: BuildingRecord | None = None
        if building_uuid is not None:
            try:
                normalized_building_uuid = str(uuid.UUID(building_uuid.strip()))
            except (ValueError, AttributeError) as exc:
                raise SiloAccessDeniedError("Target not found.") from exc
            building = self._building_repo.get_building_by_uuid(
                normalized_building_uuid,
                organization_id=org.id,
            )
            if building is None or building.id is None or not building.is_active:
                raise SiloAccessDeniedError("Target not found.")
            self._authorize_building(actor=actor, org_id=org.id, building=building, as_of=now)

        accessibility, ui_prefs, user_locale_input = self._resolve_accessibility_inputs(
            actor=actor,
            user=user,
        )
        effective_config = self._resolve_effective_config(
            building=building,
            user=user,
            user_locale_input=user_locale_input,
        )
        accessibility = AccessibilityPreferencesViewModel(
            theme_mode=accessibility.theme_mode,
            accent_preset=accessibility.accent_preset,
            accent_custom_hex=accessibility.accent_custom_hex,
            font_scale_pct=accessibility.font_scale_pct,
            ui_language=effective_config.ui_language,
            text_direction=_resolve_text_direction(
                effective_config.ui_language, effective_config
            ),
        )

        shell_type, shell_url = resolve_shell_for_role(
            actor.active_role,
            magic_link_scope=actor.magic_link_scope,
        )
        switcher = self._build_workspace_switcher(
            actor=actor,
            user=user,
            org_id=org.id,
            current_shell_type=shell_type,
            as_of=now,
        )

        enabled_modules = self._resolve_enabled_modules(
            role=actor.active_role,
            effective_config=effective_config,
        )
        nav_items = self._build_navigation_items(
            role=actor.active_role,
            enabled_modules=enabled_modules,
        )

        normalized_screen = screen.strip() or "units"
        apartment_count = (
            self._count_visible_apartments(
                actor=actor,
                org_id=org.id,
                building=building,
                as_of=now,
            )
            if building is not None
            else 0
        )
        density = self._resolve_density(
            apartment_count=apartment_count,
            ui_prefs=ui_prefs,
            screen=normalized_screen,
            building_uuid=building.public_uuid if building is not None else None,
        )

        return UIContextViewModel(
            organization_uuid=org.public_uuid,
            user_uuid=user.public_uuid if user is not None else actor.user_uuid,
            active_role=actor.active_role,
            is_magic_link=actor.is_magic_link,
            shell_type=shell_type,
            shell_url=shell_url,
            building_uuid=building.public_uuid if building is not None else None,
            building_name=building.name if building is not None else None,
            screen=normalized_screen,
            density=density,
            apartment_count=apartment_count,
            country_code=effective_config.country_code,
            base_currency=effective_config.base_currency,
            reporting_currency=effective_config.reporting_currency,
            measurement_system=effective_config.measurement_system,
            billing_model=effective_config.billing_model,
            has_oil_tank="heating_oil" in enabled_modules,
            enabled_modules=enabled_modules,
            navigation_items=nav_items,
            workspace_switcher=switcher,
            accessibility=accessibility,
        )

    def _authorize_building(
        self,
        *,
        actor: ActorContext,
        org_id: int,
        building: BuildingRecord,
        as_of: datetime,
    ) -> None:
        if actor.active_role == "org_admin" and actor.user_uuid:
            user = self._iam_repo.get_user_by_uuid(actor.user_uuid)
            if user is not None and user.id is not None:
                roles = self._iam_repo.list_active_user_roles(
                    user.id, organization_id=org_id, as_of=as_of
                )
                if any(r.role == "org_admin" and r.scope_type == "organization" for r in roles):
                    return

        try:
            self._policy_engine.evaluate(
                actor,
                DataSilo.BUILDING_SILO,
                PolicyTarget(building_uuid=building.public_uuid),
                AccessMode.READ,
                as_of=as_of,
            )
            return
        except SiloAccessDeniedError:
            pass

        assert building.id is not None
        for apt in self._building_repo.list_apartments_for_building(
            building.id,
            organization_id=org_id,
            active_only=True,
        ):
            if apt.id is None:
                continue
            for silo in (DataSilo.OWNERSHIP_SILO, DataSilo.BUILDING_SILO):
                try:
                    self._policy_engine.evaluate(
                        actor,
                        silo,
                        PolicyTarget(apartment_uuid=apt.public_uuid),
                        AccessMode.READ,
                        as_of=as_of,
                    )
                    return
                except SiloAccessDeniedError:
                    continue

            for lease in self._building_repo.list_leases_for_apartment(
                apt.id, organization_id=org_id
            ):
                if not lease.is_active:
                    continue
                try:
                    self._policy_engine.evaluate(
                        actor,
                        DataSilo.TENANCY_SILO,
                        PolicyTarget(lease_uuid=lease.public_uuid),
                        AccessMode.READ,
                        as_of=as_of,
                    )
                    return
                except SiloAccessDeniedError:
                    continue

        raise SiloAccessDeniedError("Target not found.")

    def _resolve_accessibility_inputs(
        self,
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

    @staticmethod
    def _resolve_effective_config(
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

    def _build_workspace_switcher(
        self,
        *,
        actor: ActorContext,
        user: IamUserRecord | None,
        org_id: int,
        current_shell_type: ShellType,
        as_of: datetime,
    ) -> WorkspaceSwitcherViewModel:
        if actor.is_magic_link or user is None or user.id is None:
            return WorkspaceSwitcherViewModel(
                show=False,
                active_role=actor.active_role,
                options=(),
                return_to_management_url=None,
                return_to_management_role=None,
            )

        active_role_records = self._iam_repo.list_active_user_roles(
            user.id,
            organization_id=org_id,
            as_of=as_of,
        )
        distinct_roles: set[str] = {r.role for r in active_role_records}
        delegations = self._iam_repo.list_emergency_delegations_by_delegate(
            organization_id=org_id,
            delegate_user_id=user.id,
        )
        if any(d.status == "active" for d in delegations):
            distinct_roles.add("emergency_delegate")
        if actor.active_role:
            distinct_roles.add(actor.active_role)

        sorted_roles = sorted(distinct_roles, key=_role_sort_key)
        options = tuple(
            self._make_workspace_option(role=role, active_role=actor.active_role)
            for role in sorted_roles
        )
        show = len(options) >= 2

        return_url: str | None = None
        return_role: str | None = None
        if current_shell_type != "main_workspace":
            mgmt_options = [opt for opt in options if opt.is_management]
            if mgmt_options:
                return_url = "/"
                return_role = mgmt_options[0].role

        return WorkspaceSwitcherViewModel(
            show=show,
            active_role=actor.active_role,
            options=options,
            return_to_management_url=return_url,
            return_to_management_role=return_role,
        )

    @staticmethod
    def _make_workspace_option(*, role: str, active_role: str) -> WorkspaceOption:
        shell_type, shell_url = resolve_shell_for_role(role)
        return WorkspaceOption(
            role=role,
            shell_type=shell_type,
            shell_url=shell_url,
            label_key=f"roles.{role}",
            is_active=(role == active_role),
            is_management=(role in _MANAGEMENT_ROLES),
        )

    @staticmethod
    def _resolve_enabled_modules(
        *,
        role: str,
        effective_config: EffectiveConfig,
    ) -> tuple[str, ...]:
        normalized_role = role.strip().lower()
        return tuple(
            ui_module
            for ui_module, pack_module, allowed_roles in _MODULE_ROLE_ELIGIBILITY
            if normalized_role in allowed_roles and effective_config.is_module_enabled(pack_module)
        )

    @staticmethod
    def _build_navigation_items(
        *,
        role: str,
        enabled_modules: tuple[str, ...],
    ) -> tuple[NavItemViewModel, ...]:
        normalized_role = role.strip().lower()
        module_set = set(enabled_modules)
        specs = _NAV_SPECS_BY_ROLE.get(normalized_role, _TENANT_NAV_SPECS)
        return tuple(
            NavItemViewModel(
                id=item_id,
                label_key=f"nav.{item_id}",
                route=route,
                silo=silo,
                guide_id=f"nav-{item_id.replace('_', '-')}",
                is_read_only=is_read_only,
                mobile_primary=mobile_primary,
            )
            for item_id, route, silo, required_module, is_read_only, mobile_primary in specs
            if required_module is None or required_module in module_set
        )

    def _count_visible_apartments(
        self,
        *,
        actor: ActorContext,
        org_id: int,
        building: BuildingRecord,
        as_of: datetime,
    ) -> int:
        assert building.id is not None
        apartments = self._building_repo.list_apartments_for_building(
            building.id,
            organization_id=org_id,
            active_only=True,
        )
        normalized_role = actor.active_role.strip().lower()
        if not actor.is_magic_link and normalized_role in _BUILDING_WIDE_ROLES:
            return len(apartments)

        if normalized_role in {"tenant", "co_tenant", "magic_link"}:
            return self._count_accessible_tenant_apartments(
                actor=actor,
                org_id=org_id,
                apartments=apartments,
                as_of=as_of,
            )

        target_silo = (
            DataSilo.BUILDING_SILO if normalized_role == "field_staff" else DataSilo.OWNERSHIP_SILO
        )
        count = 0
        for apt in apartments:
            try:
                self._policy_engine.evaluate(
                    actor,
                    target_silo,
                    PolicyTarget(apartment_uuid=apt.public_uuid),
                    AccessMode.READ,
                    as_of=as_of,
                )
                count += 1
            except SiloAccessDeniedError:
                continue
        return count

    def _count_accessible_tenant_apartments(
        self,
        *,
        actor: ActorContext,
        org_id: int,
        apartments: list[Any],
        as_of: datetime,
    ) -> int:
        count = 0
        for apt in apartments:
            if apt.id is None:
                continue
            for lease in self._building_repo.list_leases_for_apartment(
                apt.id, organization_id=org_id
            ):
                if not lease.is_active:
                    continue
                try:
                    self._policy_engine.evaluate(
                        actor,
                        DataSilo.TENANCY_SILO,
                        PolicyTarget(lease_uuid=lease.public_uuid),
                        AccessMode.READ,
                        as_of=as_of,
                    )
                    count += 1
                    break
                except SiloAccessDeniedError:
                    continue
        return count

    @staticmethod
    def _resolve_density(
        *,
        apartment_count: int,
        ui_prefs: Mapping[str, Any],
        screen: str,
        building_uuid: str | None,
    ) -> DensityMode:
        density_map = ui_prefs.get("density")
        if isinstance(density_map, Mapping) and building_uuid is not None:
            screen_map = density_map.get(screen)
            if isinstance(screen_map, Mapping):
                override = screen_map.get(building_uuid)
                if override in ("bento_cards", "compact_grid"):
                    return override
        if apartment_count >= COMPACT_DENSITY_THRESHOLD:
            return "compact_grid"
        return "bento_cards"
