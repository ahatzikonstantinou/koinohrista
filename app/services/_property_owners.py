"""Unit owner CRUD mixin for PropertyService."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.domain.building import PREFERRED_DELIVERY_METHODS, ApartmentRecord, BuildingRecord, UnitOwnerRecord
from app.domain.iam import IamOrganizationRecord, IamUserRecord
from app.engines._common import quantize_money
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget
from app.services import _property_auth as _a
from app.services import _property_helpers as _h
from app.services._property_helpers import UNSET, UnitOwnerView


class _PropertyUnitOwnersMixin:
    def _authorize_ownership_op(
        self,
        actor: ActorContext,
        building_uuid: str,
        apartment_uuid: str,
        *,
        mode: AccessMode,
        ip_address: str | None = None,
    ) -> tuple[IamOrganizationRecord, IamUserRecord, BuildingRecord, ApartmentRecord, datetime]:
        org, user, role = _h.resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        building = _a.require_building(self._building_repo, org.id, building_uuid)
        apartment = _a.require_apartment(self._building_repo, org.id, building, apartment_uuid)
        _h.authorize_silo(
            actor=actor,
            org=org,
            user=user,
            normalized_role=role,
            silo=DataSilo.OWNERSHIP_SILO,
            target=PolicyTarget(
                building_uuid=building.public_uuid,
                apartment_uuid=apartment.public_uuid,
            ),
            mode=mode,
            iam_repo=self._iam_repo,
            policy_engine=self._policy_engine,
            now=now,
            ip_address=ip_address,
        )
        return org, user, building, apartment, now

    def _to_unit_owner_view(self, owner: UnitOwnerRecord, *, apartment_uuid: str) -> UnitOwnerView:
        email, phone = None, None
        if owner.user_id is not None:
            u = self._iam_repo.get_user_by_id(owner.user_id)
            if u is not None and u.is_active:
                email, phone = u.email, u.phone_e164
        iban_masked, has_iban = _h.mask_encrypted_iban(owner.payout_iban_encrypted, get_crypto_fn=self._get_crypto)
        return UnitOwnerView(
            owner=owner, apartment_uuid=apartment_uuid, email=email, phone=phone,
            payout_iban_masked=iban_masked, has_payout_iban=has_iban,
        )

    def _resolve_linked_user_id(self, *, org_id: int, email: str | None) -> int | None:
        cleaned = _h.clean_optional_text(email, field_name="email", max_length=254)
        if cleaned is None:
            return None
        candidate = self._iam_repo.get_user_by_email(cleaned.lower())
        if candidate is None or candidate.id is None or not candidate.is_active:
            return None
        return candidate.id if self._iam_repo.list_active_user_roles(candidate.id, organization_id=org_id, as_of=self._now()) else None

    # --- Buildings ---


    def list_unit_owners(self, actor: ActorContext, building_uuid: str, apartment_uuid: str) -> list[UnitOwnerView]:
        """List owners for an apartment (`OWNERSHIP_SILO` READ — 404 for ``building_admin``)."""
        org, _, _, apt, _ = self._authorize_ownership_op(actor, building_uuid, apartment_uuid, mode=AccessMode.READ)
        assert org.id is not None and apt.id is not None
        return [
            self._to_unit_owner_view(o, apartment_uuid=apt.public_uuid)
            for o in self._building_repo.list_unit_owners_for_apartment(apt.id, organization_id=org.id, active_only=True)
        ]

    def create_unit_owner(
        self, actor: ActorContext, building_uuid: str, apartment_uuid: str, *, full_name: str,
        email: str | None = None, phone: str | None = None, ownership_type: str = "full_ownership",
        ownership_pct: Decimal = Decimal("100"), valid_from: date | None = None, valid_to: date | None = None,
        contact_email: str | None = None, contact_phone: str | None = None,
        postal_address: str | None = None, preferred_delivery: str = "print",
        payout_iban: str | None = None, totp_code: str | None = None, current_password: str | None = None,
        ip_address: str | None = None,
    ) -> UnitOwnerView:
        """Create a unit owner/co-owner (`OWNERSHIP_SILO` WRITE, percentage/type check & IBAN step-up)."""
        org, user, _, apt, now = self._authorize_ownership_op(actor, building_uuid, apartment_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None and apt.id is not None
        clean_delivery = (preferred_delivery or "print").strip().lower()
        if clean_delivery not in PREFERRED_DELIVERY_METHODS:
            raise _h.PropertyValidationError(
                f"Unsupported preferred_delivery {preferred_delivery!r}; expected one of {sorted(PREFERRED_DELIVERY_METHODS)}."
            )
        candidate = UnitOwnerRecord(
            organization_id=org.id, apartment_id=apt.id,
            owner_name=_h.clean_required_text(full_name, field_name="full_name", max_length=200),
            user_id=self._resolve_linked_user_id(org_id=org.id, email=email),
            ownership_share_pct=quantize_money(_h.to_dec(ownership_pct, field_name="ownership_pct"), decimals=4),
            ownership_type=ownership_type, valid_from=valid_from, valid_to=valid_to,
            contact_email=_h.clean_optional_text(contact_email, field_name="contact_email", max_length=254),
            contact_phone=_h.clean_optional_text(contact_phone, field_name="contact_phone", max_length=64),
            postal_address=_h.clean_optional_text(postal_address, field_name="postal_address", max_length=500),
            preferred_delivery=clean_delivery,
        )
        _h.validate_owner_shares_and_dates(
            existing_owners=self._building_repo.list_unit_owners_for_apartment(apt.id, organization_id=org.id, active_only=True),
            candidate=candidate,
        )
        iban_enc, iban_hmac, iban_changed = _h.resolve_iban_mutation(
            user=user, incoming_iban=payout_iban, clear_iban=False, existing_encrypted=None, existing_hmac=None,
            totp_code=totp_code, current_password=current_password,
            get_crypto_fn=self._get_crypto, password_service=self._password_service, now=now,
        )
        created = self._building_repo.create_unit_owner(replace(candidate, payout_iban_encrypted=iban_enc, payout_iban_hmac=iban_hmac))
        view = self._to_unit_owner_view(created, apartment_uuid=apt.public_uuid)
        self._audit(
            org_id=org.id, user_id=user.id, action="unit_owner_created", entity_type="unit_owner",
            entity_uuid=created.public_uuid, ip=ip_address,
            new_val={"apartment_uuid": apt.public_uuid, "owner_name": created.owner_name, "ownership_type": created.ownership_type, "ownership_pct": str(created.ownership_share_pct), "payout_iban_changed": iban_changed, "payout_iban_masked": view.payout_iban_masked},
        )
        return view

    def update_unit_owner(
        self, actor: ActorContext, building_uuid: str, apartment_uuid: str, owner_uuid: str, *,
        full_name: Any = UNSET, email: Any = UNSET, phone: Any = UNSET, ownership_type: Any = UNSET,
        ownership_pct: Any = UNSET, valid_from: Any = UNSET, valid_to: Any = UNSET,
        contact_email: Any = UNSET, contact_phone: Any = UNSET,
        postal_address: Any = UNSET, preferred_delivery: Any = UNSET,
        payout_iban: str | None = None, clear_payout_iban: bool = False, totp_code: str | None = None,
        current_password: str | None = None, ip_address: str | None = None,
    ) -> UnitOwnerView:
        """Update a unit owner/co-owner (`OWNERSHIP_SILO` WRITE, percentage/type check & IBAN step-up)."""
        org, user, _, apt, now = self._authorize_ownership_op(actor, building_uuid, apartment_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None and apt.id is not None
        existing = self._building_repo.get_unit_owner_by_uuid(_h.normalize_uuid_or_404(owner_uuid), organization_id=org.id)
        if existing is None or existing.apartment_id != apt.id or not existing.is_active:
            raise SiloAccessDeniedError("Target not found.")
        new_delivery = existing.preferred_delivery
        if preferred_delivery is not UNSET and preferred_delivery is not None:
            cleaned_delivery = str(preferred_delivery).strip().lower()
            if cleaned_delivery not in PREFERRED_DELIVERY_METHODS:
                raise _h.PropertyValidationError(
                    f"Unsupported preferred_delivery {preferred_delivery!r}; expected one of {sorted(PREFERRED_DELIVERY_METHODS)}."
                )
            new_delivery = cleaned_delivery
        candidate = replace(
            existing,
            owner_name=existing.owner_name if full_name is UNSET or full_name is None else _h.clean_required_text(full_name, field_name="full_name", max_length=200),
            user_id=existing.user_id if email is UNSET else self._resolve_linked_user_id(org_id=org.id, email=email),
            ownership_type=existing.ownership_type if ownership_type is UNSET or ownership_type is None else ownership_type,
            ownership_share_pct=existing.ownership_share_pct if ownership_pct is UNSET or ownership_pct is None else quantize_money(_h.to_dec(ownership_pct, field_name="ownership_pct"), decimals=4),
            valid_from=existing.valid_from if valid_from is UNSET else valid_from,
            valid_to=existing.valid_to if valid_to is UNSET else valid_to,
            contact_email=existing.contact_email if contact_email is UNSET else _h.clean_optional_text(contact_email, field_name="contact_email", max_length=254),
            contact_phone=existing.contact_phone if contact_phone is UNSET else _h.clean_optional_text(contact_phone, field_name="contact_phone", max_length=64),
            postal_address=existing.postal_address if postal_address is UNSET else _h.clean_optional_text(postal_address, field_name="postal_address", max_length=500),
            preferred_delivery=new_delivery,
        )
        _h.validate_owner_shares_and_dates(
            existing_owners=self._building_repo.list_unit_owners_for_apartment(apt.id, organization_id=org.id, active_only=True),
            candidate=candidate, exclude_owner_uuid=existing.public_uuid,
        )
        iban_enc, iban_hmac, iban_changed = _h.resolve_iban_mutation(
            user=user, incoming_iban=payout_iban, clear_iban=clear_payout_iban,
            existing_encrypted=existing.payout_iban_encrypted, existing_hmac=existing.payout_iban_hmac,
            totp_code=totp_code, current_password=current_password,
            get_crypto_fn=self._get_crypto, password_service=self._password_service, now=now,
        )
        updated = self._building_repo.update_unit_owner(
            replace(candidate, payout_iban_encrypted=iban_enc, payout_iban_hmac=iban_hmac), organization_id=org.id
        )
        if updated is None:
            raise SiloAccessDeniedError("Target not found.")
        view = self._to_unit_owner_view(updated, apartment_uuid=apt.public_uuid)
        self._audit(
            org_id=org.id, user_id=user.id, action="unit_owner_updated", entity_type="unit_owner",
            entity_uuid=updated.public_uuid, ip=ip_address,
            old_val={"ownership_type": existing.ownership_type, "ownership_pct": str(existing.ownership_share_pct)},
            new_val={"ownership_type": updated.ownership_type, "ownership_pct": str(updated.ownership_share_pct), "payout_iban_changed": iban_changed, "payout_iban_masked": view.payout_iban_masked},
        )
        return view

    def delete_unit_owner(
        self, actor: ActorContext, building_uuid: str, apartment_uuid: str, owner_uuid: str, *, ip_address: str | None = None
    ) -> bool:
        """Delete a unit owner (`OWNERSHIP_SILO` WRITE)."""
        org, user, _, apt, _ = self._authorize_ownership_op(actor, building_uuid, apartment_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None
        existing = self._building_repo.get_unit_owner_by_uuid(_h.normalize_uuid_or_404(owner_uuid), organization_id=org.id)
        if existing is None or existing.apartment_id != apt.id or not self._building_repo.delete_unit_owner(existing.public_uuid, organization_id=org.id):
            raise SiloAccessDeniedError("Target not found.")
        self._audit(
            org_id=org.id, user_id=user.id, action="unit_owner_deleted", entity_type="unit_owner",
            entity_uuid=existing.public_uuid, ip=ip_address, old_val={"apartment_uuid": apt.public_uuid, "owner_name": existing.owner_name},
        )
        return True


__all__ = [
    "AllocationProfileShareView",
    "AllocationProfileView",
    "ApartmentView",
    "BuildingView",
    "PER_MILL_TARGET",
    "PropertyConflictError",
    "PropertyCryptoError",
    "PropertyError",
    "PropertyNotFoundError",
    "PropertyService",
    "PropertyStepUpRequiredError",
    "PropertyValidationError",
    "UnitOwnerView",
]
