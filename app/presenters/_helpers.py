"""Shared pure Silo resolution, CountryRegistry, and density helpers for Presenters.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import uuid
from calendar import monthrange
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from app.countries import CountryRegistry, EffectiveConfig
from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord
from app.domain.iam import IamOrganizationRecord, IamUserRecord
from app.engines import EngineValidationError
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyDecision, PolicyTarget, SiloPolicyEngine
from app.presenters.context import COMPACT_DENSITY_THRESHOLD, DensityMode, SiloName
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort

_OWNER_OR_PM_ROLES: frozenset[str] = frozenset({"unit_owner", "co_owner", "property_manager"})
_TENANT_ROLES: frozenset[str] = frozenset({"tenant", "co_tenant", "magic_link"})


@dataclass(frozen=True, slots=True)
class BuildingSiloScope:
    """Resolved Silo permissions and accessible building resources for an actor."""

    effective_role: str
    allowed_silos: frozenset[SiloName]
    visible_apartments: tuple[ApartmentRecord, ...]
    visible_apartment_ids: frozenset[int]
    writable_apartment_ids: frozenset[int]
    building_silo_write: bool
    accessible_leases: tuple[LeaseRecord, ...]
    accessible_lease_ids: frozenset[int]
    is_read_only: bool


def normalize_utc_datetime(as_of: datetime | None) -> datetime:
    """Return a timezone-aware UTC datetime for deterministic policy evaluation."""
    now = as_of or datetime.now(timezone.utc)
    return now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)


def resolve_period_bounds(
    *, year: int | None, month: int | None, reference_date: date
) -> tuple[int, int, date, date]:
    """Resolve and validate ``(year, month)`` plus inclusive period start/end dates."""
    target_year = reference_date.year if year is None else year
    target_month = reference_date.month if month is None else month
    if isinstance(target_year, bool) or not isinstance(target_year, int) or not (1900 <= target_year <= 2200):
        raise EngineValidationError(f"billing_year must be an integer between 1900 and 2200, got {target_year!r}")
    if isinstance(target_month, bool) or not isinstance(target_month, int) or not (1 <= target_month <= 12):
        raise EngineValidationError(f"billing_month must be an integer between 1 and 12, got {target_month!r}")
    return target_year, target_month, date(target_year, target_month, 1), date(
        target_year, target_month, monthrange(target_year, target_month)[1]
    )


def resolve_org_and_user(
    *, iam_repo: IAMRepositoryPort, actor: ActorContext
) -> tuple[IamOrganizationRecord, IamUserRecord | None]:
    """Validate active organization and optional non-magic-link user."""
    org = iam_repo.get_organization_by_uuid(actor.organization_uuid)
    if org is None or org.id is None or not org.is_active:
        raise SiloAccessDeniedError("Target not found.")
    user: IamUserRecord | None = None
    if actor.user_uuid is not None:
        user = iam_repo.get_user_by_uuid(actor.user_uuid)
        if user is None or user.id is None or not user.is_active:
            raise SiloAccessDeniedError("Target not found.")
    return org, user


def resolve_building_in_org(
    *, building_repo: BuildingRepositoryPort, org_id: int, building_uuid: str
) -> BuildingRecord:
    """Normalize UUID and load active building inside ``org_id`` or raise Zero Enumeration."""
    try:
        normalized_uuid = str(uuid.UUID(building_uuid.strip()))
    except (ValueError, AttributeError, TypeError) as exc:
        raise SiloAccessDeniedError("Target not found.") from exc
    building = building_repo.get_building_by_uuid(normalized_uuid, organization_id=org_id)
    if building is None or building.id is None or not building.is_active:
        raise SiloAccessDeniedError("Target not found.")
    return building


def resolve_user_locale_inputs(
    *, actor: ActorContext, user: IamUserRecord | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract UI preferences dict and CountryRegistry user_locale mapping."""
    if user is not None:
        return dict(user.ui_preferences_json), {
            "ui_language": user.ui_language,
            "reporting_currency": user.reporting_currency,
            "tax_residence_country": user.tax_residence_country,
            "locale_country_code": user.locale_country_code,
        }
    pack = dict(actor.user_locale_pack)
    raw_prefs = pack.get("ui_preferences")
    return (dict(raw_prefs) if isinstance(raw_prefs, Mapping) else {}), pack


def resolve_building_effective_config(
    *, building: BuildingRecord, user_locale_input: Mapping[str, Any]
) -> EffectiveConfig:
    """Resolve CountryRegistry cascade config for a building and user locale."""
    building_overrides: dict[str, Any] = {
        "base_currency": building.base_currency,
        "billing_model": building.billing_model,
        "rent_period_type": building.rent_period_type,
        "includes_utilities": building.includes_utilities,
        **building.module_overrides,
    }
    return CountryRegistry.resolve(
        building.country_code,
        building_overrides=building_overrides,
        user_locale=user_locale_input,
    )


def resolve_screen_density(
    *, apartment_count: int, ui_prefs: Mapping[str, Any], screen: str, building_uuid: str
) -> DensityMode:
    """Resolve adaptive density mode (``bento_cards`` vs ``compact_grid``)."""
    density_map = ui_prefs.get("density")
    if isinstance(density_map, Mapping):
        screen_map = density_map.get(screen)
        if isinstance(screen_map, Mapping):
            override = screen_map.get(building_uuid)
            if override in ("bento_cards", "compact_grid"):
                return override
    return "compact_grid" if apartment_count >= COMPACT_DENSITY_THRESHOLD else "bento_cards"


def _evaluate_optional(
    policy_engine: SiloPolicyEngine,
    actor: ActorContext,
    silo: DataSilo,
    target: PolicyTarget,
    as_of: datetime,
) -> PolicyDecision | None:
    try:
        return policy_engine.evaluate(actor, silo, target, AccessMode.READ, as_of=as_of)
    except SiloAccessDeniedError:
        return None


def _collect_leases_for_apartments(
    building_repo: BuildingRepositoryPort, apartments: list[ApartmentRecord], *, org_id: int
) -> tuple[LeaseRecord, ...]:
    leases: list[LeaseRecord] = []
    for apt in apartments:
        if apt.id is not None:
            leases.extend(building_repo.list_leases_for_apartment(apt.id, organization_id=org_id))
    return tuple(leases)


def _build_building_only_scope(
    *,
    effective_role: str,
    apartments: list[ApartmentRecord],
    writable_ids: frozenset[int] | None = None,
    is_read_only: bool,
) -> BuildingSiloScope:
    apt_ids = frozenset(a.id for a in apartments if a.id is not None)
    eff_writable = (frozenset() if is_read_only else apt_ids) if writable_ids is None else writable_ids
    return BuildingSiloScope(
        effective_role=effective_role,
        allowed_silos=frozenset({"BUILDING_SILO"}),
        visible_apartments=tuple(apartments),
        visible_apartment_ids=apt_ids,
        writable_apartment_ids=eff_writable,
        building_silo_write=not is_read_only and bool(eff_writable or apartments),
        accessible_leases=(),
        accessible_lease_ids=frozenset(),
        is_read_only=is_read_only,
    )


def resolve_building_silo_scope(
    *,
    actor: ActorContext,
    org_id: int,
    user: IamUserRecord | None,
    building: BuildingRecord,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    as_of: datetime,
) -> BuildingSiloScope:
    """Authorize actor on ``building`` and compute exact Silo, unit, and lease boundaries."""
    assert building.id is not None
    all_apts = [
        apt
        for apt in building_repo.list_apartments_for_building(building.id, organization_id=org_id, active_only=True)
        if apt.id is not None
    ]
    normalized_roles = {r.strip().lower() for r in actor.active_roles}
    normalized_role = actor.active_role.strip().lower()

    has_org_admin_role = bool(normalized_roles & {"org_admin", "building_admin"})
    if not actor.is_magic_link and has_org_admin_role:
        if user is None or user.id is None:
            raise SiloAccessDeniedError("Target not found.")
        org_roles = [
            r
            for r in iam_repo.list_active_user_roles(user.id, organization_id=org_id, as_of=as_of)
            if r.role in {"org_admin", "building_admin"} and r.scope_type == "organization"
        ]
        if org_roles:
            return _build_building_only_scope(
                effective_role="org_admin",
                apartments=all_apts,
                is_read_only=all(r.is_read_only for r in org_roles),
            )
        if normalized_role == "org_admin" and len(normalized_roles) == 1:
            raise SiloAccessDeniedError("Target not found.")

    if normalized_role == "emergency_delegate":
        return _resolve_emergency_delegate_scope(
            actor=actor, org_id=org_id, building=building, all_apts=all_apts,
            building_repo=building_repo, policy_engine=policy_engine, as_of=as_of,
        )

    if "building_admin" in normalized_roles or ("org_admin" in normalized_roles and not actor.is_magic_link):
        dec_bld = _evaluate_optional(
            policy_engine, actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=building.public_uuid), as_of
        )
        if dec_bld is not None:
            silos: set[SiloName] = {"BUILDING_SILO"}
            leases: tuple[LeaseRecord, ...] = ()
            if normalized_roles & _OWNER_OR_PM_ROLES:
                _, owner_apts, _ = _collect_ownership_apartments(
                    actor=actor, all_apts=all_apts, policy_engine=policy_engine, as_of=as_of, default_role=dec_bld.effective_role
                )
                if owner_apts:
                    silos.add("OWNERSHIP_SILO")
                    silos.add("TENANCY_SILO")
                    leases = _collect_leases_for_apartments(building_repo, owner_apts, org_id=org_id)
            apt_ids = frozenset(a.id for a in all_apts if a.id is not None)
            eff_writable = frozenset() if dec_bld.is_read_only else apt_ids
            return BuildingSiloScope(
                effective_role=dec_bld.effective_role,
                allowed_silos=frozenset(silos),
                visible_apartments=tuple(all_apts),
                visible_apartment_ids=apt_ids,
                writable_apartment_ids=eff_writable,
                building_silo_write=not dec_bld.is_read_only and bool(eff_writable or all_apts),
                accessible_leases=leases,
                accessible_lease_ids=frozenset(ls.id for ls in leases if ls.id is not None),
                is_read_only=dec_bld.is_read_only,
            )
        if not (normalized_roles & (_OWNER_OR_PM_ROLES | {"accountant"})):
            raise SiloAccessDeniedError("Target not found.")

    if normalized_role == "field_staff":
        dec_bld = _evaluate_optional(
            policy_engine, actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=building.public_uuid), as_of
        )
        if dec_bld is not None:
            return _build_building_only_scope(
                effective_role="field_staff", apartments=all_apts, is_read_only=dec_bld.is_read_only
            )
        unit_apts, writable_ids = _filter_unit_building_silo(actor, all_apts, policy_engine, as_of)
        if not unit_apts:
            raise SiloAccessDeniedError("Target not found.")
        return _build_building_only_scope(
            effective_role="field_staff", apartments=unit_apts,
            writable_ids=frozenset(writable_ids), is_read_only=not bool(writable_ids),
        )

    if normalized_role == "accountant":
        return _resolve_accountant_scope(
            actor=actor, org_id=org_id, building=building, all_apts=all_apts,
            building_repo=building_repo, policy_engine=policy_engine, as_of=as_of,
        )

    if normalized_role in _OWNER_OR_PM_ROLES or normalized_role == "agent":
        return _resolve_owner_or_agent_scope(
            actor=actor, org_id=org_id, normalized_role=normalized_role, all_apts=all_apts,
            building_repo=building_repo, policy_engine=policy_engine, as_of=as_of,
        )

    if normalized_role in _TENANT_ROLES:
        return _resolve_tenant_or_magic_scope(
            actor=actor, org_id=org_id, normalized_role=normalized_role, building=building,
            all_apts=all_apts, building_repo=building_repo, policy_engine=policy_engine, as_of=as_of,
        )

    raise SiloAccessDeniedError("Target not found.")


def _filter_unit_building_silo(
    actor: ActorContext,
    all_apts: list[ApartmentRecord],
    policy_engine: SiloPolicyEngine,
    as_of: datetime,
) -> tuple[list[ApartmentRecord], set[int]]:
    unit_apts: list[ApartmentRecord] = []
    writable_ids: set[int] = set()
    for apt in all_apts:
        dec = _evaluate_optional(
            policy_engine, actor, DataSilo.BUILDING_SILO, PolicyTarget(apartment_uuid=apt.public_uuid), as_of
        )
        if dec is not None and apt.id is not None:
            unit_apts.append(apt)
            if not dec.is_read_only:
                writable_ids.add(apt.id)
    return unit_apts, writable_ids


def _resolve_accountant_scope(
    *,
    actor: ActorContext,
    org_id: int,
    building: BuildingRecord,
    all_apts: list[ApartmentRecord],
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    as_of: datetime,
) -> BuildingSiloScope:
    dec_bld = _evaluate_optional(
        policy_engine, actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=building.public_uuid), as_of
    )
    ownership_apts: list[ApartmentRecord] = []
    bld_unit_apts: list[ApartmentRecord] = []
    for apt in all_apts:
        if _evaluate_optional(
            policy_engine, actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt.public_uuid), as_of
        ):
            ownership_apts.append(apt)
        elif dec_bld is None and _evaluate_optional(
            policy_engine, actor, DataSilo.BUILDING_SILO, PolicyTarget(apartment_uuid=apt.public_uuid), as_of
        ):
            bld_unit_apts.append(apt)

    if dec_bld is None and not ownership_apts and not bld_unit_apts:
        raise SiloAccessDeniedError("Target not found.")

    silos: set[SiloName] = set()
    if dec_bld is not None or bld_unit_apts or ownership_apts:
        silos.add("BUILDING_SILO")
    if ownership_apts:
        silos.add("OWNERSHIP_SILO")

    if dec_bld is not None:
        visible_apts = tuple(all_apts)
    else:
        seen = {apt.id: apt for apt in (*ownership_apts, *bld_unit_apts) if apt.id is not None}
        visible_apts = tuple(seen.values())

    leases = _collect_leases_for_apartments(building_repo, ownership_apts, org_id=org_id) if ownership_apts else ()
    return BuildingSiloScope(
        effective_role="accountant",
        allowed_silos=frozenset(silos),
        visible_apartments=visible_apts,
        visible_apartment_ids=frozenset(a.id for a in visible_apts if a.id is not None),
        writable_apartment_ids=frozenset(),
        building_silo_write=False,
        accessible_leases=leases,
        accessible_lease_ids=frozenset(ls.id for ls in leases if ls.id is not None),
        is_read_only=True,
    )


def _collect_ownership_apartments(
    *,
    actor: ActorContext,
    all_apts: list[ApartmentRecord],
    policy_engine: SiloPolicyEngine,
    as_of: datetime,
    default_role: str,
) -> tuple[str, list[ApartmentRecord], set[int]]:
    visible: list[ApartmentRecord] = []
    writable_ids: set[int] = set()
    resolved_role = default_role
    for apt in all_apts:
        dec = _evaluate_optional(
            policy_engine, actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt.public_uuid), as_of
        )
        if dec is not None and apt.id is not None:
            resolved_role = dec.effective_role
            visible.append(apt)
            if not dec.is_read_only:
                writable_ids.add(apt.id)
    return resolved_role, visible, writable_ids


def _make_ownership_scope(
    *,
    effective_role: str,
    visible: list[ApartmentRecord],
    writable_ids: set[int],
    building_repo: BuildingRepositoryPort,
    org_id: int,
) -> BuildingSiloScope:
    leases = _collect_leases_for_apartments(building_repo, visible, org_id=org_id)
    return BuildingSiloScope(
        effective_role=effective_role,
        allowed_silos=frozenset({"OWNERSHIP_SILO", "BUILDING_SILO", "TENANCY_SILO"}),
        visible_apartments=tuple(visible),
        visible_apartment_ids=frozenset(a.id for a in visible if a.id is not None),
        writable_apartment_ids=frozenset(writable_ids),
        building_silo_write=False,
        accessible_leases=leases,
        accessible_lease_ids=frozenset(ls.id for ls in leases if ls.id is not None),
        is_read_only=not bool(writable_ids),
    )


def resolve_lease_scope(
    *,
    actor: ActorContext,
    org_id: int,
    building: BuildingRecord,
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    as_of: datetime,
) -> BuildingSiloScope:
    """Resolve lease and apartment access exclusively through the ownership silo."""
    blocked_roles = {"building_admin", "field_staff", "agent", "tenant", "co_tenant", "magic_link"}
    active_roles = tuple(role for role in actor.active_roles if role not in blocked_roles)
    if actor.is_magic_link or not active_roles:
        raise SiloAccessDeniedError("Target not found.")
    ownership_actor = actor.model_copy(update={"active_roles": active_roles})
    assert building.id is not None
    apartments = building_repo.list_apartments_for_building(
        building.id, organization_id=org_id, active_only=True,
    )
    effective_role, visible, writable_ids = _collect_ownership_apartments(
        actor=ownership_actor, all_apts=list(apartments), policy_engine=policy_engine,
        as_of=as_of, default_role=ownership_actor.active_role,
    )
    if not visible:
        decision = _evaluate_optional(
            policy_engine, ownership_actor, DataSilo.OWNERSHIP_SILO,
            PolicyTarget(building_uuid=building.public_uuid), as_of,
        )
        if decision is None:
            raise SiloAccessDeniedError("Target not found.")
        effective_role = decision.effective_role
    return _make_ownership_scope(
        effective_role=effective_role, visible=visible, writable_ids=writable_ids,
        building_repo=building_repo, org_id=org_id,
    )


def _resolve_owner_or_agent_scope(
    *,
    actor: ActorContext,
    org_id: int,
    normalized_role: str,
    all_apts: list[ApartmentRecord],
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    as_of: datetime,
) -> BuildingSiloScope:
    resolved_role, visible, writable_ids = _collect_ownership_apartments(
        actor=actor, all_apts=all_apts, policy_engine=policy_engine, as_of=as_of, default_role=normalized_role
    )
    if not visible:
        raise SiloAccessDeniedError("Target not found.")
    if normalized_role == "agent":
        return BuildingSiloScope(
            effective_role="agent",
            allowed_silos=frozenset({"OWNERSHIP_SILO"}),
            visible_apartments=tuple(visible),
            visible_apartment_ids=frozenset(a.id for a in visible if a.id is not None),
            writable_apartment_ids=frozenset(),
            building_silo_write=False,
            accessible_leases=(),
            accessible_lease_ids=frozenset(),
            is_read_only=True,
        )
    return _make_ownership_scope(
        effective_role=resolved_role,
        visible=visible,
        writable_ids=writable_ids,
        building_repo=building_repo,
        org_id=org_id,
    )


def _resolve_tenant_or_magic_scope(
    *,
    actor: ActorContext,
    org_id: int,
    normalized_role: str,
    building: BuildingRecord,
    all_apts: list[ApartmentRecord],
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    as_of: datetime,
) -> BuildingSiloScope:
    apt_by_id = {apt.id: apt for apt in all_apts if apt.id is not None}
    accessible_leases: list[LeaseRecord] = []
    accessible_apt_ids: set[int] = set()
    any_writable = False

    for apt in all_apts:
        if apt.id is None:
            continue
        for lease in building_repo.list_leases_for_apartment(apt.id, organization_id=org_id):
            if not lease.is_active or lease.id is None:
                continue
            dec = _evaluate_optional(
                policy_engine, actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease.public_uuid), as_of
            )
            if dec is not None:
                accessible_leases.append(lease)
                accessible_apt_ids.add(apt.id)
                if not dec.is_read_only:
                    any_writable = True

    if accessible_leases:
        visible = tuple(apt_by_id[aid] for aid in apt_by_id if aid in accessible_apt_ids)
        return BuildingSiloScope(
            effective_role="tenant",
            allowed_silos=frozenset({"TENANCY_SILO"}),
            visible_apartments=visible,
            visible_apartment_ids=frozenset(accessible_apt_ids),
            writable_apartment_ids=frozenset(accessible_apt_ids) if any_writable else frozenset(),
            building_silo_write=False,
            accessible_leases=tuple(accessible_leases),
            accessible_lease_ids=frozenset(ls.id for ls in accessible_leases if ls.id is not None),
            is_read_only=not any_writable,
        )

    if actor.is_magic_link and normalized_role == "magic_link":
        dec_bld = _evaluate_optional(
            policy_engine, actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=building.public_uuid), as_of
        )
        if dec_bld is not None:
            return _build_building_only_scope(
                effective_role="magic_link", apartments=all_apts, is_read_only=dec_bld.is_read_only
            )

    raise SiloAccessDeniedError("Target not found.")


def _resolve_emergency_delegate_scope(
    *,
    actor: ActorContext,
    org_id: int,
    building: BuildingRecord,
    all_apts: list[ApartmentRecord],
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    as_of: datetime,
) -> BuildingSiloScope:
    dec_bld = _evaluate_optional(
        policy_engine, actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=building.public_uuid), as_of
    )
    if dec_bld is not None and dec_bld.effective_role == "building_admin":
        return _build_building_only_scope(
            effective_role=dec_bld.effective_role, apartments=all_apts, is_read_only=dec_bld.is_read_only
        )

    eff_role, owner_apts, writable_ids = _collect_ownership_apartments(
        actor=actor, all_apts=all_apts, policy_engine=policy_engine, as_of=as_of, default_role="unit_owner"
    )
    if owner_apts:
        return _make_ownership_scope(
            effective_role=eff_role,
            visible=owner_apts,
            writable_ids=writable_ids,
            building_repo=building_repo,
            org_id=org_id,
        )

    if dec_bld is not None:
        return _build_building_only_scope(
            effective_role=dec_bld.effective_role, apartments=all_apts, is_read_only=dec_bld.is_read_only
        )

    return _resolve_tenant_or_magic_scope(
        actor=actor,
        org_id=org_id,
        normalized_role="tenant",
        building=building,
        all_apts=all_apts,
        building_repo=building_repo,
        policy_engine=policy_engine,
        as_of=as_of,
    )
