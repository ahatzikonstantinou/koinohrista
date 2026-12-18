"""Navigation specs, module eligibility and building authorization/listing helpers.

Part of the UIContext package split: no SQLAlchemy / FastAPI imports.
"""

from __future__ import annotations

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
    ("expenses", "#expenses", "BUILDING_SILO", None, False, True),
    ("ingestion", "#ingestion", "BUILDING_SILO", None, False, False),
    ("common_charges", "#common-charges", "BUILDING_SILO", "common_charges", False, True),
    ("payments", "#payments", "BUILDING_SILO", None, False, False),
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
    ("payments", "#payments", "OWNERSHIP_SILO", None, False, True),
    ("expenses", "#expenses", "OWNERSHIP_SILO", None, False, False),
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
        ("payments", "#payments", "OWNERSHIP_SILO", None, False, True),
        ("expenses", "#expenses", "OWNERSHIP_SILO", None, False, False),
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
        ("payments", "#payments", "OWNERSHIP_SILO", None, True, True),
        ("common_charges", "#common-charges", "BUILDING_SILO", "common_charges", True, False),
    ),
    "field_staff": (("field_tasks", "/portal/field", "BUILDING_SILO", None, False, True),),
    "agent": (("agent_showcase", "/portal/agent", "OWNERSHIP_SILO", None, True, True),),
    "tenant": _TENANT_NAV_SPECS,
    "co_tenant": _TENANT_NAV_SPECS,
    "magic_link": _TENANT_NAV_SPECS,
}


def resolve_enabled_modules(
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


def build_navigation_items(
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
        if (required_module is None or required_module in module_set)
        and not (normalized_role == "building_admin" and item_id == "leases")
    )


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
    if actor.active_role == "org_admin" and actor.user_uuid:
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
    if actor.is_magic_link or actor.active_role not in MANAGEMENT_ROLES:
        return []
    org_wide = (
        user is not None
        and user.id is not None
        and any(
            r.role == actor.active_role and r.scope_type == "organization"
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
    normalized_role = actor.active_role.strip().lower()
    if normalized_role not in {"org_admin", "building_admin", "unit_owner"}:
        return False
    roles = iam_repo.list_active_user_roles(user.id, organization_id=org_id, as_of=as_of)
    if normalized_role == "org_admin":
        return any(
            r.role in {"org_admin", "building_admin"} and r.scope_type == "organization" and not r.is_read_only
            for r in roles
        )
    if normalized_role == "building_admin":
        return any(
            r.role == "building_admin" and r.scope_type == "organization" and not r.is_read_only
            for r in roles
        )
    has_org_owner = any(
        r.role == "unit_owner" and r.scope_type == "organization" and not r.is_read_only
        for r in roles
    )
    if not has_org_owner:
        return False
    return not building_repo.list_buildings(organization_id=org_id, active_only=False)
