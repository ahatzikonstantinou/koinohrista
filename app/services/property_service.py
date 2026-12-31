"""Hexagonal service for Buildings, Allocation Profiles (1000‰), Apartments, and Unit Owners.

Enforces 3-Silo RBAC + Zero Enumeration, 1st-building empty-DB bootstrap for
``org_admin`` and org-level ``unit_owner``, Country Pack validation, IBAN 2FA/password
step-up with ``FieldCryptoService``, and append-only ``IamAuditLog`` entries.
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import Any

from app.domain.building import AllocationProfileRecord, ApartmentRecord
from app.domain.iam import IamAuditLogRecord
from app.engines._common import quantize_money
from app.iam._auth_helpers import Argon2PasswordService, utcnow
from app.iam.crypto import CryptoError, FieldCryptoService, get_field_crypto_service
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.iam.subscription_guard import SubscriptionPolicyGuard
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.services import _property_auth as _a
from app.services import _property_helpers as _h
from app.services._property_buildings import _PropertyBuildingsMixin
from app.services._property_jurisdiction import JurisdictionChangePreview, JurisdictionChangeRequest
from app.services._property_linking import (
    AddressDiscoveryView,
    BuildingLinkRequestView,
    UnitJoinCodeIssuedView,
    UnitJoinCodeRedeemView,
    _PropertyLinkingMixin,
    normalize_address_key,
)
from app.services._property_occupancy import _PropertyOccupancyMixin
from app.services._property_owners import _PropertyUnitOwnersMixin
from app.services._property_helpers import (
    PER_MILL_TARGET,
    UNSET,
    VALID_ALLOCATION_METHODS,
    AllocationProfileShareView,
    AllocationProfileView,
    ApartmentView,
    BuildingView,
    PropertyConflictError,
    PropertyCryptoError,
    PropertyError,
    PropertyNotFoundError,
    PropertyStepUpRequiredError,
    PropertyValidationError,
    UnitOwnerView,
)

_ZERO = Decimal("0.0000")


class PropertyService(_PropertyBuildingsMixin, _PropertyUnitOwnersMixin, _PropertyOccupancyMixin, _PropertyLinkingMixin):
    """Hexagonal CRUD service for buildings, allocation profiles, apartments, and unit owners."""
    def __init__(
        self,
        *,
        building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort,
        policy_engine: SiloPolicyEngine | None = None,
        crypto_service: FieldCryptoService | None = None,
        password_service: Argon2PasswordService | None = None,
        subscription_guard: SubscriptionPolicyGuard | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._building_repo = building_repo
        self._iam_repo = iam_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
        self._crypto = crypto_service
        self._password_service = password_service or Argon2PasswordService()
        self._subscription_guard = subscription_guard or SubscriptionPolicyGuard()
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utcnow
    def _now(self) -> datetime:
        return _h.ensure_utc(self._now_fn())
    def _get_crypto(self) -> FieldCryptoService:
        if self._crypto is None:
            try:
                self._crypto = get_field_crypto_service()
            except CryptoError as exc:
                raise PropertyCryptoError(str(exc)) from exc
        return self._crypto
    def _audit(
        self, *, org_id: int, user_id: int | None, action: str, entity_type: str, entity_uuid: str,
        ip: str | None = None, old_val: dict[str, Any] | None = None, new_val: dict[str, Any] | None = None,
    ) -> None:
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org_id, actor_user_id=user_id, ip_address=ip, action=action,
                entity_type=entity_type, entity_uuid=entity_uuid, old_value_json=old_val, new_value_json=new_val,
            )
        )

    # --- Allocation Profiles (1000‰) ---

    def list_allocation_profiles(self, actor: ActorContext, building_uuid: str) -> list[AllocationProfileView]:
        """List all allocation profiles for a building in ``BUILDING_SILO`` READ scope."""
        org, _, _, bld, _ = self._authorize_building_op(actor, building_uuid, mode=AccessMode.READ)
        assert org.id is not None and bld.id is not None
        return [
            _a.to_profile_view(
                profile,
                building_id=bld.id,
                org_id=org.id,
                building_repo=self._building_repo,
            )
            for profile in self._building_repo.list_allocation_profiles_for_building(
                bld.id,
                organization_id=org.id,
            )
        ]

    def create_allocation_profile(
        self, actor: ActorContext, building_uuid: str, *, name: str, allocation_method: str = "per_mill",
        default_collection_mode: str = "common_charges",
        closed_unit_owner_pct: Any = UNSET, is_default: bool = False,
        shares: Sequence[Any] = (), participants: Sequence[Any] = (),
        ip_address: str | None = None,
    ) -> AllocationProfileView:
        """Create a building allocation profile, enforcing ``1000.0000‰`` for ``per_mill`` and unique members for ``submeter``."""
        org, user, _, bld, _ = self._authorize_building_op(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None and bld.id is not None
        clean_name = _h.clean_required_text(name, field_name="name", max_length=120)
        pack = _h.load_country_pack(bld.country_code)
        method = _h.validate_allocation_method(pack, allocation_method)
        collection_mode = _h.validate_default_collection_mode(default_collection_mode)
        if method == "submeter":
            if closed_unit_owner_pct is not UNSET and closed_unit_owner_pct is not None:
                raise PropertyValidationError("Submeter profiles do not support closed_unit_owner_pct.")
            if shares:
                raise PropertyValidationError("Submeter profiles use apartment participants, not shares or meter readings.")
            closed_pct = _ZERO
            share_records = []
            participant_records = _h.validate_submeter_participants(
                building=bld, org_id=org.id, participants_input=participants, building_repo=self._building_repo
            )
        else:
            if participants:
                raise PropertyValidationError("Participants are only supported for submeter allocation profiles.")
            raw_closed = Decimal("100.00") if (closed_unit_owner_pct is UNSET or closed_unit_owner_pct is None) else closed_unit_owner_pct
            closed_pct = quantize_money(_h.to_dec(raw_closed, field_name="closed_unit_owner_pct"), decimals=4)
            if closed_pct < _ZERO or closed_pct > Decimal("100.0000"):
                raise PropertyValidationError("closed_unit_owner_pct must be between 0 and 100.")
            share_records = _h.validate_profile_shares(
                building=bld, org_id=org.id, allocation_method=method, shares_input=shares, building_repo=self._building_repo
            )
            participant_records = []
        existing_profiles = self._building_repo.list_allocation_profiles_for_building(bld.id, organization_id=org.id)
        if any(p.name.strip().lower() == clean_name.lower() for p in existing_profiles):
            raise PropertyConflictError(f"Allocation profile named {clean_name!r} already exists in building.")
        if is_default:
            for other in existing_profiles:
                if other.is_default:
                    self._building_repo.update_allocation_profile(replace(other, is_default=False), organization_id=org.id)
        created = self._building_repo.create_allocation_profile(
            AllocationProfileRecord(
                organization_id=org.id, building_id=bld.id, name=clean_name, allocation_method=method,
                default_collection_mode=collection_mode,
                closed_unit_owner_pct=closed_pct, is_default=bool(is_default),
                shares=tuple(share_records), participants=tuple(participant_records),
            )
        )
        self._audit(
            org_id=org.id, user_id=user.id, action="allocation_profile_created", entity_type="allocation_profile",
            entity_uuid=created.public_uuid, ip=ip_address,
            new_val={
                "building_uuid": bld.public_uuid,
                "name": created.name,
                "allocation_method": created.allocation_method,
                "default_collection_mode": created.default_collection_mode,
                "share_count": len(created.shares),
                "participant_count": len(created.participants),
            },
        )
        return _a.to_profile_view(
            created,
            building_id=bld.id,
            org_id=org.id,
            building_repo=self._building_repo,
        )

    def update_allocation_profile(
        self, actor: ActorContext, building_uuid: str, profile_uuid: str, *, name: Any = UNSET,
        allocation_method: Any = UNSET, default_collection_mode: Any = UNSET,
        closed_unit_owner_pct: Any = UNSET, is_default: Any = UNSET,
        shares: Sequence[Any] | None = UNSET, participants: Sequence[Any] | None = UNSET,
        ip_address: str | None = None,
    ) -> AllocationProfileView:
        """Update allocation profile metadata, shares, or submeter participants."""
        org, user, _, bld, _ = self._authorize_building_op(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None and bld.id is not None
        existing = self._building_repo.get_allocation_profile_by_uuid(_h.normalize_uuid_or_404(profile_uuid), organization_id=org.id)
        if existing is None or existing.id is None or existing.building_id != bld.id:
            raise SiloAccessDeniedError("Target not found.")
        new_name = existing.name if name is UNSET or name is None else _h.clean_required_text(name, field_name="name", max_length=120)
        pack = _h.load_country_pack(bld.country_code)
        new_method = existing.allocation_method if allocation_method is UNSET or allocation_method is None else _h.validate_allocation_method(pack, allocation_method)
        new_collection_mode = existing.default_collection_mode if default_collection_mode is UNSET else _h.validate_default_collection_mode(default_collection_mode)
        new_shares = None
        new_participants = None
        if new_method == "submeter":
            if closed_unit_owner_pct is not UNSET and closed_unit_owner_pct is not None:
                raise PropertyValidationError("Submeter profiles do not support closed_unit_owner_pct.")
            if shares is not UNSET and shares:
                raise PropertyValidationError("Submeter profiles use apartment participants, not shares or meter readings.")
            new_closed = _ZERO
            if existing.shares:
                new_shares = []
            if participants is not UNSET and participants is not None:
                new_participants = _h.validate_submeter_participants(
                    building=bld, org_id=org.id, participants_input=participants, building_repo=self._building_repo
                )
        else:
            if participants is not UNSET and participants:
                raise PropertyValidationError("Participants are only supported for submeter allocation profiles.")
            if existing.participants:
                new_participants = []
            new_closed = existing.closed_unit_owner_pct if closed_unit_owner_pct is UNSET or closed_unit_owner_pct is None else quantize_money(_h.to_dec(closed_unit_owner_pct, field_name="closed_unit_owner_pct"), decimals=4)
            if new_closed < _ZERO or new_closed > Decimal("100.0000"):
                raise PropertyValidationError("closed_unit_owner_pct must be between 0 and 100.")
            if shares is not UNSET and shares is not None:
                new_shares = _h.validate_profile_shares(
                    building=bld, org_id=org.id, allocation_method=new_method, shares_input=shares, building_repo=self._building_repo
                )
            elif new_method == "per_mill":
                _h.validate_per_mill_total([s.share_value for s in existing.shares])
        new_default = existing.is_default if is_default is UNSET or is_default is None else bool(is_default)
        others = [p for p in self._building_repo.list_allocation_profiles_for_building(bld.id, organization_id=org.id) if p.public_uuid != existing.public_uuid]
        if any(p.name.strip().lower() == new_name.lower() for p in others):
            raise PropertyConflictError(f"Allocation profile named {new_name!r} already exists in building.")
        if new_default:
            for other in others:
                if other.is_default:
                    self._building_repo.update_allocation_profile(replace(other, is_default=False), organization_id=org.id)
        updated = self._building_repo.update_allocation_profile(
            replace(
                existing,
                name=new_name,
                allocation_method=new_method,
                default_collection_mode=new_collection_mode,
                closed_unit_owner_pct=new_closed,
                is_default=new_default,
            ),
            organization_id=org.id,
        )
        if updated is None:
            raise SiloAccessDeniedError("Target not found.")
        if new_shares is not None:
            updated = self._building_repo.replace_allocation_profile_shares(existing.id, new_shares, organization_id=org.id) or updated
        if new_participants is not None:
            updated = self._building_repo.replace_submeter_participants(
                existing.id, new_participants, organization_id=org.id, building_id=bld.id
            ) or updated
        self._audit(
            org_id=org.id, user_id=user.id, action="allocation_profile_updated", entity_type="allocation_profile",
            entity_uuid=updated.public_uuid, ip=ip_address,
            old_val={
                "name": existing.name,
                "allocation_method": existing.allocation_method,
                "default_collection_mode": existing.default_collection_mode,
            },
            new_val={
                "name": updated.name,
                "allocation_method": updated.allocation_method,
                "default_collection_mode": updated.default_collection_mode,
                "share_count": len(updated.shares),
                "participant_count": len(updated.participants),
            },
        )
        return _a.to_profile_view(
            updated,
            building_id=bld.id,
            org_id=org.id,
            building_repo=self._building_repo,
        )

    def delete_allocation_profile(
        self, actor: ActorContext, building_uuid: str, profile_uuid: str, *, ip_address: str | None = None
    ) -> bool:
        """Delete a building allocation profile and record an immutable audit entry."""
        org, user, _, bld, _ = self._authorize_building_op(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None
        existing = self._building_repo.get_allocation_profile_by_uuid(_h.normalize_uuid_or_404(profile_uuid), organization_id=org.id)
        if existing is None or existing.building_id != bld.id or not self._building_repo.delete_allocation_profile(existing.public_uuid, organization_id=org.id):
            raise SiloAccessDeniedError("Target not found.")
        self._audit(
            org_id=org.id, user_id=user.id, action="allocation_profile_deleted", entity_type="allocation_profile",
            entity_uuid=existing.public_uuid, ip=ip_address, old_val={"building_uuid": bld.public_uuid, "name": existing.name},
        )
        return True

    # --- Apartments ---

    def list_apartments(self, actor: ActorContext, building_uuid: str) -> list[ApartmentView]:
        """List visible apartments for a building according to the actor's Silo scope."""
        org, user, role = _h.resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        bld = _a.require_building(self._building_repo, org.id, building_uuid)
        assert bld.id is not None
        apts = self._building_repo.list_apartments_for_building(bld.id, organization_id=org.id, active_only=True)
        occupied = {ls.apartment_id for ls in self._building_repo.get_active_leases_for_building(bld.id, on_date=now.date(), organization_id=org.id)}
        if role in {"org_admin", "building_admin", "field_staff", "accountant"}:
            _h.authorize_silo(
                actor=actor, org=org, user=user, normalized_role=role, silo=DataSilo.BUILDING_SILO,
                target=PolicyTarget(building_uuid=bld.public_uuid), mode=AccessMode.READ,
                iam_repo=self._iam_repo, policy_engine=self._policy_engine, now=now,
            )
            return [ApartmentView(apartment=a, building_uuid=bld.public_uuid, is_closed=(a.id not in occupied)) for a in apts]
        visible: list[ApartmentView] = []
        for apt in apts:
            try:
                _h.authorize_silo(
                    actor=actor, org=org, user=user, normalized_role=role, silo=DataSilo.OWNERSHIP_SILO,
                    target=PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid),
                    mode=AccessMode.READ, iam_repo=self._iam_repo, policy_engine=self._policy_engine, now=now,
                )
                visible.append(ApartmentView(apartment=apt, building_uuid=bld.public_uuid, is_closed=(apt.id not in occupied)))
            except SiloAccessDeniedError:
                continue
        if not visible:
            raise SiloAccessDeniedError("Target not found.")
        return visible

    def create_apartment(
        self, actor: ActorContext, building_uuid: str, *, name: str, floor: str | None = None,
        sqm: Decimal | None = None, occupant_count: int = 1,
        property_identifiers: Mapping[str, Any] | None = None,
        ip_address: str | None = None,
    ) -> ApartmentView:
        """Create an apartment inside a building (`BUILDING_SILO` WRITE + CountryPack metadata validation)."""
        org, user, _, bld, _ = self._authorize_building_op(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None and bld.id is not None
        current_unit_count = len(
            self._building_repo.list_apartments_for_building(
                bld.id,
                organization_id=org.id,
                active_only=True,
            )
        )
        self._subscription_guard.check_resource_quota(
            org,
            kind="unit",
            current_count=current_unit_count,
            as_of=self._now(),
        )
        clean_name = _h.clean_required_text(name, field_name="name", max_length=120)
        if any(a.name.strip().lower() == clean_name.lower() for a in self._building_repo.list_apartments_for_building(bld.id, organization_id=org.id, active_only=False)):
            raise PropertyConflictError(f"Apartment named {clean_name!r} already exists in building.")
        pack = _h.load_country_pack(bld.country_code)
        sqm_dec = None if sqm is None else quantize_money(_h.to_dec(sqm, field_name="sqm"), decimals=4)
        if sqm_dec is not None and sqm_dec < _ZERO:
            raise PropertyValidationError("sqm must not be negative.")
        if isinstance(occupant_count, bool) or not isinstance(occupant_count, int) or occupant_count < 0:
            raise PropertyValidationError("occupant_count must be a non-negative integer.")
        created = self._building_repo.create_apartment(
            ApartmentRecord(
                organization_id=org.id, building_id=bld.id, name=clean_name,
                floor=_h.clean_optional_text(floor, field_name="floor", max_length=40),
                sqm=sqm_dec, occupant_count=occupant_count,
                property_identifiers=_h.validate_apartment_identifiers(pack, property_identifiers),
            )
        )
        self._audit(
            org_id=org.id, user_id=user.id, action="apartment_created", entity_type="apartment",
            entity_uuid=created.public_uuid, ip=ip_address, new_val={"building_uuid": bld.public_uuid, "name": created.name},
        )
        return ApartmentView(apartment=created, building_uuid=bld.public_uuid, is_closed=True)

    def update_apartment(
        self, actor: ActorContext, building_uuid: str, apartment_uuid: str, *, name: Any = UNSET,
        floor: Any = UNSET, sqm: Any = UNSET, occupant_count: Any = UNSET, property_identifiers: Any = UNSET,
        ip_address: str | None = None,
    ) -> ApartmentView:
        """Authorize apartment updates in the silo responsible for each field."""
        org, user, role = _h.resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        now = self._now()
        bld = _a.require_building(self._building_repo, org.id, building_uuid)
        assert bld.id is not None
        existing = _a.require_apartment(self._building_repo, org.id, bld, apartment_uuid)
        has_bld_write = False
        try:
            _h.authorize_silo(
                actor=actor, org=org, user=user, normalized_role=role, silo=DataSilo.BUILDING_SILO,
                target=PolicyTarget(building_uuid=bld.public_uuid), mode=AccessMode.WRITE,
                iam_repo=self._iam_repo, policy_engine=self._policy_engine, now=now, ip_address=ip_address,
            )
            has_bld_write = True
        except SiloAccessDeniedError:
            if any(val is not UNSET for val in (name, floor, sqm)):
                raise
        ownership_target = PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=existing.public_uuid)
        can_view_ownership_fields = True
        if not has_bld_write or any(val is not UNSET for val in (occupant_count, property_identifiers)):
            _h.authorize_silo(
                actor=actor, org=org, user=user, normalized_role=role, silo=DataSilo.OWNERSHIP_SILO,
                target=ownership_target,
                mode=AccessMode.WRITE, iam_repo=self._iam_repo, policy_engine=self._policy_engine, now=now, ip_address=ip_address,
            )
        else:
            try:
                _h.authorize_silo(
                    actor=actor, org=org, user=user, normalized_role=role, silo=DataSilo.OWNERSHIP_SILO,
                    target=ownership_target, mode=AccessMode.READ, iam_repo=self._iam_repo,
                    policy_engine=self._policy_engine, now=now, ip_address=ip_address,
                )
            except SiloAccessDeniedError:
                can_view_ownership_fields = False
        candidate = _h.build_updated_apartment_record(
            existing, building=bld, org_id=org.id, building_repo=self._building_repo, name=name, floor=floor,
            sqm=sqm, occupant_count=occupant_count, property_identifiers=property_identifiers,
        )
        updated = self._building_repo.update_apartment(candidate, organization_id=org.id)
        if updated is None:
            raise SiloAccessDeniedError("Target not found.")
        self._audit(
            org_id=org.id, user_id=user.id, action="apartment_updated", entity_type="apartment",
            entity_uuid=updated.public_uuid, ip=ip_address, old_val={"name": existing.name}, new_val={"name": updated.name},
        )
        occupied = {ls.apartment_id for ls in self._building_repo.get_active_leases_for_building(bld.id, on_date=now.date(), organization_id=org.id)}
        return ApartmentView(
            apartment=updated, building_uuid=bld.public_uuid, is_closed=(updated.id not in occupied),
            can_view_ownership_fields=can_view_ownership_fields,
        )

    def delete_apartment(
        self, actor: ActorContext, building_uuid: str, apartment_uuid: str, *, ip_address: str | None = None
    ) -> bool:
        """Delete an apartment inside a building (`BUILDING_SILO` WRITE)."""
        org, user, _, bld, _ = self._authorize_building_op(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None
        existing = _a.require_apartment(self._building_repo, org.id, bld, apartment_uuid)
        if not self._building_repo.delete_apartment(existing.public_uuid, organization_id=org.id):
            raise SiloAccessDeniedError("Target not found.")
        self._audit(
            org_id=org.id, user_id=user.id, action="apartment_deleted", entity_type="apartment",
            entity_uuid=existing.public_uuid, ip=ip_address, old_val={"building_uuid": bld.public_uuid, "name": existing.name},
        )
        return True

    # --- Unit Owners (OWNERSHIP_SILO) ---

