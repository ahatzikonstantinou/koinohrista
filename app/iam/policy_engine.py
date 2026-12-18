"""Pure SiloPolicyEngine enforcing 3-Silo authorization, Zero Enumeration, and Insurance XOR.

This module depends exclusively on ``IAMRepositoryPort``, ``BuildingRepositoryPort``,
and ``app.domain`` dataclasses — zero SQLAlchemy or FastAPI imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Any, TypeVar

from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord, UnitOwnerRecord
from app.domain.iam import IamOrganizationRecord, IamUserRecord, IamUserRoleRecord
from app.iam._auth_helpers import ensure_utc, utcnow
from app.iam._policy_break_glass import evaluate_break_glass_policy
from app.iam._policy_magic_links import evaluate_magic_link_policy
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort

_T = TypeVar("_T")
_E = TypeVar("_E", bound=Enum)
_OWNER_ROLES = frozenset({"unit_owner", "co_owner"})
_ACTIVE_OWNERSHIP_TYPES = frozenset({"full_ownership", "usufruct"})


class DataSilo(str, Enum):
    """Strict 3-Silo data boundaries separating building, ownership, and tenancy data."""

    BUILDING_SILO = "BUILDING_SILO"
    OWNERSHIP_SILO = "OWNERSHIP_SILO"
    TENANCY_SILO = "TENANCY_SILO"


class AccessMode(str, Enum):
    """Requested operation mode within a data silo."""

    READ = "read"
    WRITE = "write"


@dataclass(frozen=True, slots=True)
class PolicyTarget:
    """Resource UUIDs identifying the target entity hierarchy for a policy check."""

    building_uuid: str | None = None
    apartment_uuid: str | None = None
    lease_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class InsuranceScopeTarget:
    """XOR foreign-key target for 3-Silo isolated insurance policies."""

    building_id: int | None = None
    apartment_id: int | None = None
    lease_id: int | None = None


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    """Result of an authorized SiloPolicyEngine evaluation."""

    silo: DataSilo
    mode: AccessMode
    effective_role: str
    is_read_only: bool
    via_break_glass: bool = False
    delegation_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class _ResolvedTarget:
    building: BuildingRecord | None = None
    apartment: ApartmentRecord | None = None
    lease: LeaseRecord | None = None

    @property
    def is_empty(self) -> bool:
        return self.building is None and self.apartment is None and self.lease is None


# (role, silo) -> (allowed_scopes, require_delegation_on_unit, force_read_only)
_SCOPED_ROLE_MATRIX: dict[tuple[str, DataSilo], tuple[tuple[str, ...], bool, bool]] = {
    ("building_admin", DataSilo.BUILDING_SILO): (("organization", "building"), False, False),
    ("field_staff", DataSilo.BUILDING_SILO): (("organization", "building", "unit"), False, False),
    ("accountant", DataSilo.BUILDING_SILO): (("organization", "building", "unit"), False, True),
    ("accountant", DataSilo.OWNERSHIP_SILO): (("unit",), True, True),
    ("agent", DataSilo.OWNERSHIP_SILO): (("unit",), True, True),
}


def _require_found(value: _T | None, message: str = "Target not found.") -> _T:
    if value is None:
        raise SiloAccessDeniedError(message)
    return value


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _parse_enum(value: _E | str, enum_cls: type[_E], *, uppercase: bool) -> _E:
    if isinstance(value, enum_cls):
        return value
    if isinstance(value, str):
        normalized = value.strip().upper() if uppercase else value.strip().lower()
        try:
            return enum_cls(normalized)
        except ValueError as exc:
            raise SiloAccessDeniedError(f"Unknown {enum_cls.__name__}: {value!r}") from exc
    raise SiloAccessDeniedError(f"Invalid {enum_cls.__name__}.")


def resolve_insurance_silo(
    building_id: int | None = None,
    apartment_id: int | None = None,
    lease_id: int | None = None,
) -> DataSilo:
    """Enforce exact XOR over ``(building_id, apartment_id, lease_id)`` and return its DataSilo."""
    candidates = (
        (DataSilo.BUILDING_SILO, building_id),
        (DataSilo.OWNERSHIP_SILO, apartment_id),
        (DataSilo.TENANCY_SILO, lease_id),
    )
    active = [(silo, fk) for silo, fk in candidates if fk is not None]
    if len(active) != 1:
        raise SiloAccessDeniedError("Insurance scope requires exactly one target foreign key.")
    silo, fk_value = active[0]
    if not _is_positive_int(fk_value):
        raise SiloAccessDeniedError("Insurance target foreign key must be a positive integer.")
    return silo


class SiloPolicyEngine:
    """Central pure policy engine enforcing 3 Data Silos, role scopes, and magic-link bounds."""

    def __init__(self, iam_repo: IAMRepositoryPort, building_repo: BuildingRepositoryPort) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo

    def evaluate(
        self,
        actor: ActorContext,
        silo: DataSilo | str,
        target: PolicyTarget | None = None,
        mode: AccessMode | str = AccessMode.READ,
        *,
        as_of: datetime | None = None,
        ip_address: str | None = None,
        required_action: str | None = None,
    ) -> PolicyDecision:
        """Authorize an actor for ``silo``/``target``/``mode`` or raise ``SiloAccessDeniedError``."""
        parsed_silo = _parse_enum(silo, DataSilo, uppercase=True)
        parsed_mode = _parse_enum(mode, AccessMode, uppercase=False)
        now = ensure_utc(as_of or utcnow())
        org = self._require_active_org(actor.organization_uuid)
        assert org.id is not None

        resolved = self._resolve_target(org.id, target or PolicyTarget())
        if not resolved.is_empty and parsed_silo in {DataSilo.OWNERSHIP_SILO, DataSilo.TENANCY_SILO}:
            if resolved.apartment is None and actor.active_role != "org_admin":
                raise SiloAccessDeniedError("Target not found.")

        if actor.is_magic_link:
            if actor.active_role == "emergency_delegate":
                raise SiloAccessDeniedError("Magic links cannot use Break-Glass emergency role.")
            is_ro = evaluate_magic_link_policy(
                iam_repo=self._iam_repo,
                building_repo=self._building_repo,
                actor=actor,
                org=org,
                silo_name=parsed_silo.value,
                building=resolved.building,
                apartment=resolved.apartment,
                lease=resolved.lease,
                now=now,
                required_action=required_action,
                eval_linked_org_roles=lambda user, roles: self._evaluate_user_roles(
                    org_id=org.id, user=user, active_role=actor.active_role, roles=roles,
                    silo=parsed_silo, resolved=resolved, mode=AccessMode.READ, on_date=now.date(),
                ).is_read_only,
            )
            return self._finalize_decision(parsed_silo, parsed_mode, actor.active_role, is_ro)

        if actor.active_role == "emergency_delegate":
            delegate_user = self._require_active_user(actor.user_uuid)
            effective_role, is_ro, delegation_uuid = evaluate_break_glass_policy(
                iam_repo=self._iam_repo, building_repo=self._building_repo,
                delegate_user=delegate_user, org=org,
                silo_name=parsed_silo.value, mode_name=parsed_mode.value,
                building=resolved.building, apartment=resolved.apartment, lease=resolved.lease,
                now=now, ip_address=ip_address,
                eval_grantor_role=lambda g, r_name, r_list, bld, apt, ls, m_name: self._eval_grantor(
                    org.id, g, r_name, r_list, parsed_silo, _ResolvedTarget(bld, apt, ls), m_name, now.date()
                ),
            )
            return self._finalize_decision(
                parsed_silo, parsed_mode, effective_role, is_ro,
                via_break_glass=True, delegation_uuid=delegation_uuid,
            )

        user = self._require_active_user(actor.user_uuid)
        assert user.id is not None
        active_roles = [
            r for r in self._iam_repo.list_active_user_roles(user.id, organization_id=org.id, as_of=now)
            if r.role == actor.active_role
        ]
        if not active_roles:
            raise SiloAccessDeniedError("Actor holds no active role matching active_role.")

        return self._evaluate_user_roles(
            org_id=org.id, user=user, active_role=actor.active_role, roles=active_roles,
            silo=parsed_silo, resolved=resolved, mode=parsed_mode, on_date=now.date(),
        )

    def evaluate_insurance(
        self,
        actor: ActorContext,
        scope: InsuranceScopeTarget,
        mode: AccessMode | str = AccessMode.READ,
        *,
        expected_silo: DataSilo | str | None = None,
        as_of: datetime | None = None,
        ip_address: str | None = None,
        required_action: str | None = None,
    ) -> PolicyDecision:
        """Resolve an insurance policy's XOR scope FK to its DataSilo and authorize the actor."""
        silo = resolve_insurance_silo(scope.building_id, scope.apartment_id, scope.lease_id)
        if expected_silo is not None and _parse_enum(expected_silo, DataSilo, uppercase=True) != silo:
            raise SiloAccessDeniedError("Insurance policy silo does not match expected silo.")

        org = self._require_active_org(actor.organization_uuid)
        assert org.id is not None
        target = self._resolve_insurance_policy_target(org.id, silo, scope)
        return self.evaluate(
            actor, silo=silo, target=target, mode=mode,
            as_of=as_of, ip_address=ip_address, required_action=required_action,
        )

    # --- Target & Identity Resolution ---

    def _require_active_org(self, organization_uuid: str) -> IamOrganizationRecord:
        org = self._iam_repo.get_organization_by_uuid(organization_uuid)
        if org is None or org.id is None or not org.is_active:
            raise SiloAccessDeniedError("Target not found.")
        return org

    def _require_active_user(self, user_uuid: str | None) -> IamUserRecord:
        if user_uuid is None or not user_uuid.strip():
            raise SiloAccessDeniedError("Target not found.")
        user = self._iam_repo.get_user_by_uuid(user_uuid)
        if user is None or user.id is None or not user.is_active:
            raise SiloAccessDeniedError("Target not found.")
        return user

    def _resolve_target(self, org_id: int, target: PolicyTarget) -> _ResolvedTarget:
        if target.lease_uuid is not None:
            lease = _require_found(self._building_repo.get_lease_by_uuid(target.lease_uuid, organization_id=org_id))
            apt, bld = self._load_apartment_and_building(org_id, lease.apartment_id, target)
            return _ResolvedTarget(building=bld, apartment=apt, lease=lease)
        if target.apartment_uuid is not None:
            apt = _require_found(self._building_repo.get_apartment_by_uuid(target.apartment_uuid, organization_id=org_id))
            assert apt.id is not None
            _, bld = self._load_apartment_and_building(org_id, apt.id, target, loaded_apartment=apt)
            return _ResolvedTarget(building=bld, apartment=apt)
        if target.building_uuid is not None:
            bld = _require_found(self._building_repo.get_building_by_uuid(target.building_uuid, organization_id=org_id))
            return _ResolvedTarget(building=bld)
        return _ResolvedTarget()

    def _load_apartment_and_building(
        self, org_id: int, apartment_id: int, target: PolicyTarget, *, loaded_apartment: ApartmentRecord | None = None
    ) -> tuple[ApartmentRecord, BuildingRecord]:
        apt = loaded_apartment or _require_found(self._building_repo.get_apartment_by_id(apartment_id, organization_id=org_id))
        if target.apartment_uuid is not None and apt.public_uuid != target.apartment_uuid:
            raise SiloAccessDeniedError("Target not found.")
        bld = _require_found(self._building_repo.get_building_by_id(apt.building_id, organization_id=org_id))
        if target.building_uuid is not None and bld.public_uuid != target.building_uuid:
            raise SiloAccessDeniedError("Target not found.")
        return apt, bld

    def _resolve_insurance_policy_target(self, org_id: int, silo: DataSilo, scope: InsuranceScopeTarget) -> PolicyTarget:
        if silo == DataSilo.BUILDING_SILO:
            assert scope.building_id is not None
            return PolicyTarget(building_uuid=_require_found(self._building_repo.get_building_by_id(scope.building_id, organization_id=org_id)).public_uuid)
        if silo == DataSilo.OWNERSHIP_SILO:
            assert scope.apartment_id is not None
            return PolicyTarget(apartment_uuid=_require_found(self._building_repo.get_apartment_by_id(scope.apartment_id, organization_id=org_id)).public_uuid)
        assert scope.lease_id is not None
        return PolicyTarget(lease_uuid=_require_found(self._building_repo.get_lease_by_id(scope.lease_id, organization_id=org_id)).public_uuid)

    # --- Standard RBAC User Role Evaluation ---

    def _evaluate_user_roles(
        self,
        *,
        org_id: int,
        user: IamUserRecord,
        active_role: str,
        roles: list[IamUserRoleRecord],
        silo: DataSilo,
        resolved: _ResolvedTarget,
        mode: AccessMode,
        on_date: date,
    ) -> PolicyDecision:
        if active_role == "org_admin":
            org_roles = [r for r in roles if r.scope_type == "organization"]
            if not org_roles:
                raise SiloAccessDeniedError("Target not found.")
            return self._finalize_decision(silo, mode, active_role, all(r.is_read_only for r in org_roles))

        if resolved.is_empty:
            is_ro = self._evaluate_empty_target_roles(active_role, roles, silo, mode)
            return self._finalize_decision(silo, mode, active_role, is_ro)

        assert user.id is not None
        if active_role in _OWNER_ROLES:
            is_ro = self._evaluate_owner_roles(org_id, user.id, roles, silo, resolved, on_date)
            return self._finalize_decision(silo, mode, active_role, is_ro)
        if active_role == "property_manager":
            return self._finalize_decision(silo, mode, active_role, self._evaluate_property_manager_roles(org_id, roles, silo, resolved))
        if active_role == "tenant":
            return self._finalize_decision(silo, mode, active_role, self._evaluate_tenant_roles(org_id, user.id, roles, silo, resolved))

        rule = _SCOPED_ROLE_MATRIX.get((active_role, silo))
        if rule is None:
            raise SiloAccessDeniedError("Cross-silo access denied.")
        allowed_scopes, require_delegation, force_ro = rule
        covering = self._covering_roles(roles, resolved, allowed_scopes=allowed_scopes, require_delegation_on_unit=require_delegation)
        return self._finalize_decision(silo, mode, active_role, force_ro or all(r.is_read_only for r in covering))

    def _evaluate_empty_target_roles(
        self, active_role: str, roles: list[IamUserRoleRecord], silo: DataSilo, mode: AccessMode
    ) -> bool:
        delegated_unit = self._delegated_unit_roles(roles)
        if silo == DataSilo.BUILDING_SILO:
            if active_role in {"building_admin", "field_staff"}:
                allowed = _SCOPED_ROLE_MATRIX[(active_role, silo)][0]
                valid = [r for r in roles if r.scope_type in allowed]
                if not valid:
                    raise SiloAccessDeniedError("Target not found.")
                if mode == AccessMode.WRITE and not any(r.scope_type == "organization" and not r.is_read_only for r in valid):
                    raise SiloAccessDeniedError("Target required for write access.")
                return all(r.is_read_only for r in valid)
            if active_role in _OWNER_ROLES or active_role == "accountant" or (active_role == "property_manager" and delegated_unit):
                return True
            raise SiloAccessDeniedError("Cross-silo access denied.")

        if mode == AccessMode.WRITE:
            raise SiloAccessDeniedError("Specific target required for write.")
        if silo == DataSilo.OWNERSHIP_SILO:
            if active_role in _OWNER_ROLES:
                return all(r.is_read_only for r in roles)
            if active_role == "property_manager" and delegated_unit:
                return all(r.is_read_only for r in delegated_unit)
            if active_role in {"accountant", "agent"} and delegated_unit:
                return True
            raise SiloAccessDeniedError("Cross-silo access denied.")

        if active_role == "tenant":
            return all(r.is_read_only for r in roles)
        if active_role in _OWNER_ROLES or (active_role == "property_manager" and delegated_unit):
            return True
        raise SiloAccessDeniedError("Cross-silo access denied.")

    def _evaluate_owner_roles(
        self, org_id: int, user_id: int, roles: list[IamUserRoleRecord], silo: DataSilo, resolved: _ResolvedTarget, on_date: date
    ) -> bool:
        assert resolved.building is not None and resolved.building.id is not None
        if resolved.apartment is not None and resolved.apartment.id is not None:
            covering = self._covering_roles(roles, resolved, allowed_scopes=("organization", "building", "unit"))
            my_owners = self._user_ownerships(org_id, resolved.apartment.id, user_id, on_date)
            if not my_owners:
                raise SiloAccessDeniedError("Target not found.")
            if silo in {DataSilo.BUILDING_SILO, DataSilo.TENANCY_SILO}:
                return True
            has_active_right = any(o.ownership_type in _ACTIVE_OWNERSHIP_TYPES for o in my_owners)
            return all(r.is_read_only for r in covering) or not has_active_right

        for apt in self._building_repo.list_apartments_for_building(resolved.building.id, organization_id=org_id, active_only=True):
            if apt.id is None:
                continue
            apt_target = _ResolvedTarget(building=resolved.building, apartment=apt)
            if any(self._role_matches_target(r, apt_target, ("organization", "building", "unit")) for r in roles):
                if self._user_ownerships(org_id, apt.id, user_id, on_date):
                    return True
        raise SiloAccessDeniedError("Target not found.")

    def _evaluate_property_manager_roles(
        self, org_id: int, roles: list[IamUserRoleRecord], silo: DataSilo, resolved: _ResolvedTarget
    ) -> bool:
        pm_roles = self._delegated_unit_roles(roles)
        if not pm_roles:
            raise SiloAccessDeniedError("Target not found.")
        assert resolved.building is not None and resolved.building.id is not None

        if resolved.apartment is not None and resolved.apartment.id is not None:
            covering = [r for r in pm_roles if r.scope_id == resolved.apartment.id]
            if not covering:
                raise SiloAccessDeniedError("Target not found.")
            return all(r.is_read_only for r in covering) if silo == DataSilo.OWNERSHIP_SILO else True

        apt_ids = {
            apt.id for apt in self._building_repo.list_apartments_for_building(resolved.building.id, organization_id=org_id, active_only=True)
            if apt.id is not None
        }
        if not any(r.scope_id in apt_ids for r in pm_roles):
            raise SiloAccessDeniedError("Target not found.")
        return True

    def _evaluate_tenant_roles(
        self, org_id: int, user_id: int, roles: list[IamUserRoleRecord], silo: DataSilo, resolved: _ResolvedTarget
    ) -> bool:
        if silo != DataSilo.TENANCY_SILO or resolved.lease is None or resolved.lease.id is None:
            raise SiloAccessDeniedError("Cross-silo access denied.")
        covering = self._covering_roles(roles, resolved, allowed_scopes=("organization", "building", "unit", "lease"))
        payers = self._building_repo.list_lease_payers(resolved.lease.id, organization_id=org_id, active_only=True)
        is_payer = any(p.user_id == user_id for p in payers)
        explicit_lease = any(r.scope_type == "lease" and r.scope_id == resolved.lease.id for r in covering)
        if not is_payer and not (explicit_lease and all(p.user_id is None for p in payers)):
            raise SiloAccessDeniedError("Target not found.")
        return all(r.is_read_only for r in covering)

    # --- Shared Helpers ---

    @staticmethod
    def _delegated_unit_roles(roles: list[IamUserRoleRecord]) -> list[IamUserRoleRecord]:
        return [r for r in roles if r.scope_type == "unit" and _is_positive_int(r.scope_id) and r.granted_by_user_id is not None]

    def _covering_roles(
        self, roles: list[IamUserRoleRecord], resolved: _ResolvedTarget, *, allowed_scopes: tuple[str, ...], require_delegation_on_unit: bool = False
    ) -> list[IamUserRoleRecord]:
        matched = [
            r for r in roles
            if self._role_matches_target(r, resolved, allowed_scopes, require_delegation_on_unit=require_delegation_on_unit)
        ]
        if not matched:
            raise SiloAccessDeniedError("Target not found.")
        return matched

    @staticmethod
    def _role_matches_target(
        role: IamUserRoleRecord, resolved: _ResolvedTarget, allowed_scopes: tuple[str, ...], *, require_delegation_on_unit: bool = False
    ) -> bool:
        if role.scope_type not in allowed_scopes:
            return False
        if role.scope_type == "organization":
            return True
        if role.scope_type == "building":
            return resolved.building is not None and role.scope_id == resolved.building.id
        if role.scope_type == "unit":
            if resolved.apartment is None or role.scope_id != resolved.apartment.id:
                return False
            return not require_delegation_on_unit or role.granted_by_user_id is not None
        return role.scope_type == "lease" and resolved.lease is not None and role.scope_id == resolved.lease.id

    def _user_ownerships(self, org_id: int, apartment_id: int, user_id: int, on_date: date) -> list[UnitOwnerRecord]:
        owners = self._building_repo.list_unit_owners_for_apartment(
            apartment_id, organization_id=org_id, active_only=True, on_date=on_date
        )
        return [owner for owner in owners if owner.user_id == user_id]

    def _eval_grantor(
        self, org_id: int, grantor: IamUserRecord, role_name: str, roles: list[IamUserRoleRecord],
        silo: DataSilo, resolved: _ResolvedTarget, eval_mode: str, on_date: date,
    ) -> tuple[str, bool]:
        decision = self._evaluate_user_roles(
            org_id=org_id, user=grantor, active_role=role_name, roles=roles,
            silo=silo, resolved=resolved, mode=_parse_enum(eval_mode, AccessMode, uppercase=False), on_date=on_date,
        )
        return decision.effective_role, decision.is_read_only

    @staticmethod
    def _finalize_decision(
        silo: DataSilo, mode: AccessMode, effective_role: str, is_read_only: bool,
        *, via_break_glass: bool = False, delegation_uuid: str | None = None,
    ) -> PolicyDecision:
        if mode == AccessMode.WRITE and is_read_only:
            raise SiloAccessDeniedError("Read-only access cannot perform write operations.")
        return PolicyDecision(
            silo=silo, mode=mode, effective_role=effective_role, is_read_only=is_read_only,
            via_break_glass=via_break_glass, delegation_uuid=delegation_uuid,
        )
