"""Building-scoped occupancy history and occupancy contact validation."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Any

from app.domain.building import (
    OCCUPANCY_PERIOD_STATUSES,
    PREFERRED_DELIVERY_METHODS,
    ApartmentOccupancyPeriodRecord,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode
from app.services import _property_auth as _a
from app.services import _property_helpers as _h
from app.services._property_helpers import UNSET, PropertyConflictError, PropertyValidationError


def _dates_overlap_inclusive(
    a_from: date,
    a_to: date | None,
    b_from: date,
    b_to: date | None,
) -> bool:
    if a_to is not None and b_from > a_to:
        return False
    if b_to is not None and a_from > b_to:
        return False
    return True


def _validate_occupancy_status(status: str) -> str:
    cleaned = status.strip().lower() if isinstance(status, str) else ""
    if cleaned not in OCCUPANCY_PERIOD_STATUSES:
        raise PropertyValidationError(
            f"Unsupported occupancy status {status!r}; expected one of {sorted(OCCUPANCY_PERIOD_STATUSES)}."
        )
    return cleaned


def _validate_preferred_delivery(value: str | None) -> str:
    if value is None:
        return "print"
    cleaned = value.strip().lower() if isinstance(value, str) else ""
    if cleaned not in PREFERRED_DELIVERY_METHODS:
        raise PropertyValidationError(
            f"Unsupported preferred_delivery {value!r}; expected one of {sorted(PREFERRED_DELIVERY_METHODS)}."
        )
    return cleaned


class _PropertyOccupancyMixin:
    # ------------------------------------------------------------------
    # Apartment Occupancy Periods (BUILDING_SILO)
    # ------------------------------------------------------------------

    def _validate_occupancy_overlap(
        self,
        *,
        org_id: int,
        bld_id: int,
        apt_id: int,
        valid_from: date,
        valid_to: date | None,
        exclude_uuid: str | None = None,
    ) -> None:
        if valid_to is not None and valid_to < valid_from:
            raise PropertyValidationError("valid_to must be on or after valid_from.")
        existing = self._building_repo.list_occupancy_periods_for_apartment(
            apt_id,
            organization_id=org_id,
            building_id=bld_id,
        )
        for period in existing:
            if exclude_uuid is not None and period.public_uuid == exclude_uuid:
                continue
            if _dates_overlap_inclusive(valid_from, valid_to, period.valid_from, period.valid_to):
                raise PropertyConflictError(
                    "Occupancy period overlaps with an existing occupancy period for this apartment."
                )

    def list_occupancy_periods(
        self,
        actor: ActorContext,
        building_uuid: str,
        apartment_uuid: str,
    ) -> list[ApartmentOccupancyPeriodRecord]:
        """List all occupancy periods for an apartment (`BUILDING_SILO` READ)."""
        org, _, _, bld, _ = self._authorize_building_op(actor, building_uuid, mode=AccessMode.READ)
        assert org.id is not None and bld.id is not None
        apt = _a.require_apartment(self._building_repo, org.id, bld, apartment_uuid)
        assert apt.id is not None
        return self._building_repo.list_occupancy_periods_for_apartment(
            apt.id,
            organization_id=org.id,
            building_id=bld.id,
        )

    def create_occupancy_period(
        self,
        actor: ActorContext,
        building_uuid: str,
        apartment_uuid: str,
        *,
        status: str = "occupied",
        valid_from: date,
        valid_to: date | None = None,
        occupant_display_name: str | None = None,
        contact_email: str | None = None,
        contact_phone: str | None = None,
        postal_address: str | None = None,
        preferred_delivery: str = "print",
        notes: str | None = None,
        ip_address: str | None = None,
    ) -> ApartmentOccupancyPeriodRecord:
        """Create a non-overlapping apartment occupancy period (`BUILDING_SILO` WRITE)."""
        org, user, _, bld, _ = self._authorize_building_op(
            actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert org.id is not None and user.id is not None and bld.id is not None
        apt = _a.require_apartment(self._building_repo, org.id, bld, apartment_uuid)
        assert apt.id is not None

        clean_status = _validate_occupancy_status(status)
        clean_delivery = _validate_preferred_delivery(preferred_delivery)
        self._validate_occupancy_overlap(
            org_id=org.id,
            bld_id=bld.id,
            apt_id=apt.id,
            valid_from=valid_from,
            valid_to=valid_to,
        )
        created = self._building_repo.create_occupancy_period(
            ApartmentOccupancyPeriodRecord(
                organization_id=org.id,
                building_id=bld.id,
                apartment_id=apt.id,
                status=clean_status,
                valid_from=valid_from,
                valid_to=valid_to,
                occupant_display_name=_h.clean_optional_text(
                    occupant_display_name, field_name="occupant_display_name", max_length=200
                ),
                contact_email=_h.clean_optional_text(contact_email, field_name="contact_email", max_length=254),
                contact_phone=_h.clean_optional_text(contact_phone, field_name="contact_phone", max_length=64),
                postal_address=_h.clean_optional_text(postal_address, field_name="postal_address", max_length=500),
                preferred_delivery=clean_delivery,
                notes=_h.clean_optional_text(notes, field_name="notes", max_length=1000),
            )
        )
        self._audit(
            org_id=org.id,
            user_id=user.id,
            action="occupancy_period_created",
            entity_type="apartment_occupancy_period",
            entity_uuid=created.public_uuid,
            ip=ip_address,
            new_val={
                "apartment_uuid": apt.public_uuid,
                "status": created.status,
                "valid_from": created.valid_from.isoformat(),
                "valid_to": created.valid_to.isoformat() if created.valid_to else None,
            },
        )
        return created

    def update_occupancy_period(
        self,
        actor: ActorContext,
        building_uuid: str,
        apartment_uuid: str,
        period_uuid: str,
        *,
        status: Any = UNSET,
        valid_from: Any = UNSET,
        valid_to: Any = UNSET,
        occupant_display_name: Any = UNSET,
        contact_email: Any = UNSET,
        contact_phone: Any = UNSET,
        postal_address: Any = UNSET,
        preferred_delivery: Any = UNSET,
        notes: Any = UNSET,
        ip_address: str | None = None,
    ) -> ApartmentOccupancyPeriodRecord:
        """Update an apartment occupancy period (`BUILDING_SILO` WRITE) with overlap guard."""
        org, user, _, bld, _ = self._authorize_building_op(
            actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert org.id is not None and user.id is not None and bld.id is not None
        apt = _a.require_apartment(self._building_repo, org.id, bld, apartment_uuid)
        assert apt.id is not None
        existing = self._building_repo.get_occupancy_period_by_uuid(
            _h.normalize_uuid_or_404(period_uuid),
            organization_id=org.id,
            building_id=bld.id,
            apartment_id=apt.id,
        )
        if existing is None:
            raise SiloAccessDeniedError("Target not found.")

        new_status = existing.status if status is UNSET or status is None else _validate_occupancy_status(status)
        new_from = existing.valid_from if valid_from is UNSET or valid_from is None else valid_from
        new_to = existing.valid_to if valid_to is UNSET else valid_to
        new_delivery = (
            existing.preferred_delivery
            if preferred_delivery is UNSET or preferred_delivery is None
            else _validate_preferred_delivery(preferred_delivery)
        )
        self._validate_occupancy_overlap(
            org_id=org.id,
            bld_id=bld.id,
            apt_id=apt.id,
            valid_from=new_from,
            valid_to=new_to,
            exclude_uuid=existing.public_uuid,
        )
        candidate = replace(
            existing,
            status=new_status,
            valid_from=new_from,
            valid_to=new_to,
            occupant_display_name=(
                existing.occupant_display_name
                if occupant_display_name is UNSET
                else _h.clean_optional_text(occupant_display_name, field_name="occupant_display_name", max_length=200)
            ),
            contact_email=(
                existing.contact_email
                if contact_email is UNSET
                else _h.clean_optional_text(contact_email, field_name="contact_email", max_length=254)
            ),
            contact_phone=(
                existing.contact_phone
                if contact_phone is UNSET
                else _h.clean_optional_text(contact_phone, field_name="contact_phone", max_length=64)
            ),
            postal_address=(
                existing.postal_address
                if postal_address is UNSET
                else _h.clean_optional_text(postal_address, field_name="postal_address", max_length=500)
            ),
            preferred_delivery=new_delivery,
            notes=(
                existing.notes
                if notes is UNSET
                else _h.clean_optional_text(notes, field_name="notes", max_length=1000)
            ),
        )
        updated = self._building_repo.update_occupancy_period(candidate, organization_id=org.id)
        if updated is None:
            raise SiloAccessDeniedError("Target not found.")
        self._audit(
            org_id=org.id,
            user_id=user.id,
            action="occupancy_period_updated",
            entity_type="apartment_occupancy_period",
            entity_uuid=updated.public_uuid,
            ip=ip_address,
            old_val={
                "status": existing.status,
                "valid_from": existing.valid_from.isoformat(),
                "valid_to": existing.valid_to.isoformat() if existing.valid_to else None,
            },
            new_val={
                "status": updated.status,
                "valid_from": updated.valid_from.isoformat(),
                "valid_to": updated.valid_to.isoformat() if updated.valid_to else None,
            },
        )
        return updated

    def delete_occupancy_period(
        self,
        actor: ActorContext,
        building_uuid: str,
        apartment_uuid: str,
        period_uuid: str,
        *,
        ip_address: str | None = None,
    ) -> bool:
        """Delete an apartment occupancy period (`BUILDING_SILO` WRITE)."""
        org, user, _, bld, _ = self._authorize_building_op(
            actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert org.id is not None and user.id is not None and bld.id is not None
        apt = _a.require_apartment(self._building_repo, org.id, bld, apartment_uuid)
        assert apt.id is not None
        existing = self._building_repo.get_occupancy_period_by_uuid(
            _h.normalize_uuid_or_404(period_uuid),
            organization_id=org.id,
            building_id=bld.id,
            apartment_id=apt.id,
        )
        if existing is None or not self._building_repo.delete_occupancy_period(
            existing.public_uuid, organization_id=org.id
        ):
            raise SiloAccessDeniedError("Target not found.")
        self._audit(
            org_id=org.id,
            user_id=user.id,
            action="occupancy_period_deleted",
            entity_type="apartment_occupancy_period",
            entity_uuid=existing.public_uuid,
            ip=ip_address,
            old_val={
                "apartment_uuid": apt.public_uuid,
                "status": existing.status,
                "valid_from": existing.valid_from.isoformat(),
            },
        )
        return True
