"""UIContextPresenter — Shell routing, Multi-Role Workspace Switcher & Zero Dead UI.

Resolves the UI shell, navigation items, enabled modules, adaptive density, and
accessibility preferences by intersecting:
    ActorContext (Role & Silos) ∩ EffectiveConfig (CountryRegistry) ∩ Density

Models/constants live in ``_context_types``; navigation and building
authorization helpers live in ``_context_navigation``. Every symbol is
re-exported here so ``app.presenters.context`` stays the single public entry.
Depends only on repository ports and pure domain records (no SQLAlchemy/FastAPI).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from app.domain.building import BuildingRecord
from app.domain.iam import IamUserRecord
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.presenters._context_navigation import (  # noqa: F401  (public re-exports)
    _ADMIN_NAV_SPECS,
    _MODULE_ROLE_ELIGIBILITY,
    _NAV_SPECS_BY_ROLE,
    _NavSpec,
    _OWNER_NAV_SPECS,
    _TENANT_NAV_SPECS,
    authorize_building,
    build_navigation_items,
    can_create_building,
    list_visible_buildings,
    resolve_enabled_modules,
)
from app.presenters._context_types import (  # noqa: F401  (public re-exports)
    BUILDING_WIDE_ROLES,
    COMPACT_DENSITY_THRESHOLD,
    HEX_COLOR_RE,
    MANAGEMENT_ROLES,
    RTL_LANG_PREFIXES,
    ROLE_DISPLAY_ORDER,
    _ROLE_SHELL_MAP,
    AccentPreset,
    AccessibilityPreferencesViewModel,
    BuildingOptionViewModel,
    DensityMode,
    FontScalePct,
    NavItemViewModel,
    ShellType,
    ShellUrl,
    SiloName,
    TextDirection,
    ThemeMode,
    UIContextViewModel,
    WorkspaceOption,
    WorkspaceSwitcherViewModel,
    _normalize_hex,
    _resolve_text_direction,
    _role_sort_key,
    resolve_accessibility_inputs,
    resolve_effective_config,
    resolve_shell_for_role,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort

__all__ = ["UIContextPresenter"]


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

        buildings = list_visible_buildings(
            iam_repo=self._iam_repo,
            building_repo=self._building_repo,
            policy_engine=self._policy_engine,
            actor=actor,
            user=user,
            org_id=org.id,
            as_of=now,
        )
        if building is None and buildings:
            building = buildings[0]

        accessibility, ui_prefs, user_locale_input = resolve_accessibility_inputs(
            actor=actor,
            user=user,
        )
        effective_config = resolve_effective_config(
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

        enabled_modules = resolve_enabled_modules(
            roles=actor.active_roles,
            effective_config=effective_config,
        )
        nav_items = build_navigation_items(
            roles=actor.active_roles,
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
        can_create_building = self._can_create(
            actor=actor,
            user=user,
            org_id=org.id,
            as_of=now,
        )

        return UIContextViewModel(
            organization_uuid=org.public_uuid,
            user_uuid=user.public_uuid if user is not None else actor.user_uuid,
            active_role=actor.active_role,
            active_roles=actor.active_roles,
            is_magic_link=actor.is_magic_link,
            shell_type=shell_type,
            shell_url=shell_url,
            building_uuid=building.public_uuid if building is not None else None,
            building_name=building.name if building is not None else None,
            buildings=tuple(
                BuildingOptionViewModel(public_uuid=b.public_uuid, name=b.name) for b in buildings
            ),
            screen=normalized_screen,
            density=density,
            apartment_count=apartment_count,
            country_code=effective_config.country_code,
            base_currency=effective_config.base_currency,
            reporting_currency=effective_config.reporting_currency,
            measurement_system=effective_config.measurement_system,
            billing_model=effective_config.billing_model,
            has_oil_tank="heating_oil" in enabled_modules,
            can_create_building=can_create_building,
            enabled_modules=enabled_modules,
            navigation_items=nav_items,
            workspace_switcher=switcher,
            accessibility=accessibility,
        )

    def _can_create(
        self, *, actor: ActorContext, user: IamUserRecord | None, org_id: int, as_of: datetime
    ) -> bool:
        return can_create_building(
            iam_repo=self._iam_repo,
            building_repo=self._building_repo,
            actor=actor,
            user=user,
            org_id=org_id,
            as_of=as_of,
        )

    def _authorize_building(
        self, *, actor: ActorContext, org_id: int, building: BuildingRecord, as_of: datetime
    ) -> None:
        authorize_building(
            iam_repo=self._iam_repo,
            building_repo=self._building_repo,
            policy_engine=self._policy_engine,
            actor=actor,
            org_id=org_id,
            building=building,
            as_of=as_of,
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
                active_roles=actor.active_roles,
                management_role_options=(),
                portal_options=(),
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
        for role in actor.active_roles:
            if role:
                distinct_roles.add(role)

        active_roles_set = frozenset(actor.active_roles)
        sorted_roles = sorted(distinct_roles, key=_role_sort_key)
        options = tuple(
            self._make_workspace_option(role=role, active_roles=active_roles_set)
            for role in sorted_roles
        )
        mgmt_options = tuple(opt for opt in options if opt.is_management)
        portal_options = tuple(opt for opt in options if not opt.is_management)
        show = len(options) >= 2

        return_url: str | None = None
        return_role: str | None = None
        if current_shell_type != "main_workspace" and mgmt_options:
            return_url = "/"
            return_role = mgmt_options[0].role

        return WorkspaceSwitcherViewModel(
            show=show,
            active_role=actor.active_role,
            active_roles=actor.active_roles,
            management_role_options=mgmt_options,
            portal_options=portal_options,
            options=options,
            return_to_management_url=return_url,
            return_to_management_role=return_role,
        )

    @staticmethod
    def _make_workspace_option(
        *,
        role: str,
        active_roles: frozenset[str],
    ) -> WorkspaceOption:
        shell_type, shell_url = resolve_shell_for_role(role)
        return WorkspaceOption(
            role=role,
            shell_type=shell_type,
            shell_url=shell_url,
            label_key=f"roles.{role}",
            is_active=(role in active_roles),
            is_management=(role in MANAGEMENT_ROLES),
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
        normalized_roles = {r.strip().lower() for r in actor.active_roles}
        if not actor.is_magic_link and (normalized_roles & BUILDING_WIDE_ROLES):
            return len(apartments)

        if normalized_roles & {"tenant", "co_tenant", "magic_link"}:
            return self._count_accessible_tenant_apartments(
                actor=actor,
                org_id=org_id,
                apartments=apartments,
                as_of=as_of,
            )

        silos_to_check = (
            (DataSilo.BUILDING_SILO,)
            if normalized_roles == {"field_staff"}
            else (
                (DataSilo.OWNERSHIP_SILO,)
                if normalized_roles == {"agent"}
                else (DataSilo.BUILDING_SILO, DataSilo.OWNERSHIP_SILO)
            )
        )
        count = 0
        for apt in apartments:
            allowed = False
            for target_silo in silos_to_check:
                try:
                    self._policy_engine.evaluate(
                        actor,
                        target_silo,
                        PolicyTarget(apartment_uuid=apt.public_uuid),
                        AccessMode.READ,
                        as_of=as_of,
                    )
                    allowed = True
                    break
                except SiloAccessDeniedError:
                    continue
            if allowed:
                count += 1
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
