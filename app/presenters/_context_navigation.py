"""Navigation specs, module eligibility and building authorization/listing helpers.

Part of the UIContext package split: no SQLAlchemy / FastAPI imports.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from app.countries import EffectiveConfig
from app.domain.building import BuildingRecord
from app.domain.iam import IamUserRecord
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.presenters._context_types import MANAGEMENT_ROLES, NavItemViewModel, SiloName
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort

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
    ("building", "#building", "BUILDING_SILO", None, False, False),
    ("tasks", "#tasks", "BUILDING_SILO", None, False, False),
    ("units", "#units", "BUILDING_SILO", None, False, True),
    ("leases", "#leases", "TENANCY_SILO", None, False, False),
    ("ingestion", "#ingestion", "BUILDING_SILO", None, False, False),
    ("common_charges", "#common-charges", "BUILDING_SILO", "common_charges", False, True),
    ("reports", "#reports", "BUILDING_SILO", None, True, False),
    ("import_export", "#import-export", "BUILDING_SILO", None, False, False),
    ("settings", "#settings", "BUILDING_SILO", None, False, False),
)

_OWNER_NAV_SPECS: tuple[_NavSpec, ...] = (
    ("dashboard", "#dashboard", "OWNERSHIP_SILO", None, False, True),
    ("building", "#building", "BUILDING_SILO", None, True, False),
    ("tasks", "#tasks", "BUILDING_SILO", None, True, False),
    ("units", "#units", "OWNERSHIP_SILO", None, False, True),
    ("leases", "#leases", "TENANCY_SILO", None, False, True),
    ("ingestion", "#ingestion", "OWNERSHIP_SILO", None, False, False),
    ("common_charges", "#common-charges", "BUILDING_SILO", "common_charges", True, False),
    ("reports", "#reports", "OWNERSHIP_SILO", None, True, False),
    ("import_export", "#import-export", "OWNERSHIP_SILO", None, False, False),
    ("settings", "#settings", "OWNERSHIP_SILO", None, False, False),
)

_TENANT_NAV_SPECS: tuple[_NavSpec, ...] = (
    ("portal_home", "/portal/tenant", "TENANCY_SILO", None, False, True),
    ("common_charges", "#common-charges", "TENANCY_SILO", "common_charges", True, True),
)

_NAV_ITEM_ORDER: tuple[str, ...] = (
    "portal_home",
    "field_tasks",
    "agent_showcase",
    "dashboard",
    "building",
    "tasks",
    "units",
    "leases",
    "ingestion",
    "common_charges",
    "reports",
    "import_export",
    "settings",
)
_NAV_ORDER_INDEX: dict[str, int] = {item_id: idx for idx, item_id in enumerate(_NAV_ITEM_ORDER)}

_NAV_SPECS_BY_ROLE: dict[str, tuple[_NavSpec, ...]] = {
    "org_admin": _ADMIN_NAV_SPECS,
    "building_admin": _ADMIN_NAV_SPECS,
    "unit_owner": _OWNER_NAV_SPECS,
    "co_owner": _OWNER_NAV_SPECS,
    "property_manager": (
        ("dashboard", "#dashboard", "OWNERSHIP_SILO", None, False, True),
        ("building", "#building", "BUILDING_SILO", None, True, False),
        ("units", "#units", "OWNERSHIP_SILO", None, False, True),
        ("leases", "#leases", "TENANCY_SILO", None, True, True),
        ("ingestion", "#ingestion", "OWNERSHIP_SILO", None, False, False),
        ("common_charges", "#common-charges", "BUILDING_SILO", "common_charges", True, False),
        ("import_export", "#import-export", "OWNERSHIP_SILO", None, False, False),
    ),
    "accountant": (
        ("dashboard", "#dashboard", "BUILDING_SILO", None, True, True),
        ("building", "#building", "BUILDING_SILO", None, True, False),
        ("common_charges", "#common-charges", "BUILDING_SILO", "common_charges", True, False),
        ("reports", "#reports", "BUILDING_SILO", None, True, True),
        ("import_export", "#import-export", "BUILDING_SILO", None, True, True),
    ),
    "emergency_delegate": (
        ("dashboard", "#dashboard", "BUILDING_SILO", None, True, True),
        ("building", "#building", "BUILDING_SILO", None, True, False),
        ("units", "#units", "OWNERSHIP_SILO", None, True, True),
        ("common_charges", "#common-charges", "BUILDING_SILO", "common_charges", True, False),
    ),
    "field_staff": (("field_tasks", "/portal/field", "BUILDING_SILO", None, False, True),),
    "agent": (("agent_showcase", "/portal/agent", "OWNERSHIP_SILO", None, True, True),),
    "tenant": _TENANT_NAV_SPECS,
    "co_tenant": _TENANT_NAV_SPECS,
    "magic_link": _TENANT_NAV_SPECS,
}


def _normalize_roles(role: str | None = None, roles: Sequence[str] | None = None) -> tuple[str, ...]:
    raw_items: Sequence[str] = roles if roles is not None else ((role,) if role else ())
    normalized: list[str] = []
    for item in raw_items:
        key = item.strip().lower()
        if key and key not in normalized:
            normalized.append(key)
    return tuple(normalized)


def resolve_enabled_modules(
    *,
    role: str | None = None,
    roles: Sequence[str] | None = None,
    effective_config: EffectiveConfig,
) -> tuple[str, ...]:
    normalized_roles = set(_normalize_roles(role=role, roles=roles))
    return tuple(
        ui_module
        for ui_module, pack_module, allowed_roles in _MODULE_ROLE_ELIGIBILITY
        if (normalized_roles & allowed_roles) and effective_config.is_module_enabled(pack_module)
    )


def build_navigation_items(
    *,
    role: str | None = None,
    roles: Sequence[str] | None = None,
    enabled_modules: tuple[str, ...],
) -> tuple[NavItemViewModel, ...]:
    normalized_roles = _normalize_roles(role=role, roles=roles)
    module_set = set(enabled_modules)
    merged: dict[str, NavItemViewModel] = {}

    for norm_role in normalized_roles:
        specs = _NAV_SPECS_BY_ROLE.get(norm_role, _TENANT_NAV_SPECS)
        for item_id, route, silo, required_module, is_read_only, mobile_primary in specs:
            if required_module is not None and required_module not in module_set:
                continue
            if norm_role == "building_admin" and item_id == "leases":
                continue
            candidate = NavItemViewModel(
                id=item_id,
                label_key=f"nav.{item_id}",
                route=route,
                silo=silo,
                guide_id=f"nav-{item_id.replace('_', '-')}",
                is_read_only=is_read_only,
                mobile_primary=mobile_primary,
            )
            existing = merged.get(item_id)
            if existing is None:
                merged[item_id] = candidate
            else:
                merged[item_id] = NavItemViewModel(
                    id=item_id,
                    label_key=existing.label_key,
                    route=existing.route,
                    silo=candidate.silo if (existing.is_read_only and not candidate.is_read_only) else existing.silo,
                    guide_id=existing.guide_id,
                    is_read_only=(existing.is_read_only and candidate.is_read_only),
                    mobile_primary=(existing.mobile_primary or candidate.mobile_primary),
                )

    ordered = sorted(
        merged.values(),
        key=lambda item: (_NAV_ORDER_INDEX.get(item.id, len(_NAV_ITEM_ORDER)), item.id),
    )
    return tuple(ordered)


def authorize_building(
    *,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    actor: ActorContext,
    org_id: int,
    building: BuildingRecord,
    as_of: datetime,
) -> None:
    if actor.has_role("org_admin") and actor.user_uuid:
        user = iam_repo.get_user_by_uuid(actor.user_uuid)
        if user is not None and user.id is not None:
            roles = iam_repo.list_active_user_roles(
                user.id, organization_id=org_id, as_of=as_of
            )
            if any(
                r.role in {"org_admin", "building_admin"} and r.scope_type == "organization"
                for r in roles
            ):
                return

    try:
        policy_engine.evaluate(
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
    for apt in building_repo.list_apartments_for_building(
        building.id,
        organization_id=org_id,
        active_only=True,
    ):
        if apt.id is None:
            continue
        for silo in (DataSilo.OWNERSHIP_SILO, DataSilo.BUILDING_SILO):
            try:
                policy_engine.evaluate(
                    actor,
                    silo,
                    PolicyTarget(apartment_uuid=apt.public_uuid),
                    AccessMode.READ,
                    as_of=as_of,
                )
                return
            except SiloAccessDeniedError:
                continue

        for lease in building_repo.list_leases_for_apartment(
            apt.id, organization_id=org_id
        ):
            if not lease.is_active:
                continue
            try:
                policy_engine.evaluate(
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


def list_visible_buildings(
    *,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    actor: ActorContext,
    user: IamUserRecord | None,
    org_id: int,
    as_of: datetime,
) -> list[BuildingRecord]:
    """Active org buildings the actor may open (org-scope roles see all of them)."""
    if actor.is_magic_link or not any(
        r in MANAGEMENT_ROLES or r == "emergency_delegate" for r in actor.active_roles
    ):
        return []
    org_wide = (
        user is not None
        and user.id is not None
        and any(
            r.role in actor.active_roles and r.scope_type == "organization"
            for r in iam_repo.list_active_user_roles(user.id, organization_id=org_id, as_of=as_of)
        )
    )
    visible: list[BuildingRecord] = []
    for cand in building_repo.list_buildings(organization_id=org_id, active_only=True):
        if cand.id is None:
            continue
        if not org_wide:
            try:
                authorize_building(
                    iam_repo=iam_repo,
                    building_repo=building_repo,
                    policy_engine=policy_engine,
                    actor=actor,
                    org_id=org_id,
                    building=cand,
                    as_of=as_of,
                )
            except SiloAccessDeniedError:
                continue
        visible.append(cand)
    return visible


def can_create_building(
    *,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    actor: ActorContext,
    user: IamUserRecord | None,
    org_id: int,
    as_of: datetime,
) -> bool:
    if actor.is_magic_link or user is None or user.id is None:
        return False
    normalized_roles = {r.strip().lower() for r in actor.active_roles}
    if not (normalized_roles & {"org_admin", "building_admin", "unit_owner"}):
        return False
    roles = iam_repo.list_active_user_roles(user.id, organization_id=org_id, as_of=as_of)
    if "org_admin" in normalized_roles and any(
        r.role in {"org_admin", "building_admin"} and r.scope_type == "organization" and not r.is_read_only
        for r in roles
    ):
        return True
    if "building_admin" in normalized_roles and any(
        r.role == "building_admin" and r.scope_type == "organization" and not r.is_read_only
        for r in roles
    ):
        return True
    if "unit_owner" in normalized_roles:
        has_org_owner = any(
            r.role == "unit_owner" and r.scope_type == "organization" and not r.is_read_only
            for r in roles
        )
        if has_org_owner and not building_repo.list_buildings(organization_id=org_id, active_only=False):
            return True
    return False
