"""Building CRUD and jurisdiction changes for PropertyService."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.countries import CountryPackError, CountryRegistry
from app.domain.building import BuildingRecord
from app.domain.iam import IamOrganizationRecord, IamUserRecord
from app.engines._common import quantize_money
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget
from app.services import _property_auth as _a
from app.services import _property_helpers as _h
from app.services._property_helpers import UNSET, BuildingView, PropertyConflictError, PropertyValidationError
from app.services._property_linking import normalize_address_key
from app.domain.building import POST_ISSUE_CORRECTION_MODES
from app.services._property_jurisdiction import (
    BuildingJurisdiction,
    JurisdictionChangePreview,
    JurisdictionChangeRequest,
    JurisdictionSelectionRequired,
    local_date,
    resolve_building_jurisdiction,
    validate_address_matches_snapshot,
)

_ZERO = Decimal("0.0000")


class _PropertyBuildingsMixin:
    def _authorize_building_op(
        self, actor: ActorContext, building_uuid: str, *, mode: AccessMode, ip_address: str | None = None
    ) -> tuple[IamOrganizationRecord, IamUserRecord, str, BuildingRecord, datetime]:
        org, user, role = _h.resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        bld = _a.require_building(self._building_repo, org.id, building_uuid)
        _h.authorize_silo(
            actor=actor, org=org, user=user, normalized_role=role, silo=DataSilo.BUILDING_SILO,
            target=PolicyTarget(building_uuid=bld.public_uuid), mode=mode,
            iam_repo=self._iam_repo, policy_engine=self._policy_engine, now=now, ip_address=ip_address,
        )
        return org, user, role, bld, now

    def _authorize_creation(
        self, actor: ActorContext, ip_address: str | None = None,
    ) -> tuple[IamOrganizationRecord, IamUserRecord, str, datetime]:
        org, user, role = _h.resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        now = self._now()
        _h.authorize_building_creation(
            actor=actor, org=org, user=user, normalized_role=role, iam_repo=self._iam_repo,
            building_repo=self._building_repo, policy_engine=self._policy_engine, now=now, ip_address=ip_address,
        )
        return org, user, role, now

    def preview_building_creation(
        self, actor: ActorContext, *, city: str | None, postal_code: str | None, country_code: str | None,
        subdivision: str | None, locality: str | None, time_zone: str | None,
    ) -> tuple[BuildingJurisdiction | None, tuple[tuple[str | None, str | None], ...], tuple[str, ...]]:
        org, user, role, now = self._authorize_creation(actor)
        countries = []
        if org.allow_multi_country and self._is_jurisdiction_admin(org, user, role, now):
            for code in CountryRegistry.list_available():
                if code == org.property_country_code:
                    continue
                try:
                    pack = CountryRegistry.load(code)
                except CountryPackError:
                    continue
                if any(
                    policy.effective_from <= now.date()
                    and (policy.effective_to is None or now.date() < policy.effective_to)
                    for policy in pack.rental_policies
                ):
                    countries.append(code)
        clean_city = _h.clean_optional_text(city, field_name="city", max_length=120) or ""
        clean_postal = _h.clean_optional_text(postal_code, field_name="postal_code", max_length=32)
        try:
            jurisdiction = self._resolve_new_jurisdiction(
                org, user, role, now, clean_city, clean_postal, country_code, subdivision, locality, time_zone,
            )
        except JurisdictionSelectionRequired as exc:
            return None, exc.choices, tuple(countries)
        return jurisdiction, (), tuple(countries)

    def _resolve_new_jurisdiction(
        self, org: IamOrganizationRecord, user: IamUserRecord, role: str, now: datetime,
        city: str, postal_code: str | None, country_code: str | None, subdivision: str | None,
        locality: str | None, time_zone: str | None,
    ) -> BuildingJurisdiction:
        pack = _h.load_country_pack(org.property_country_code if country_code is None else country_code)
        if pack.country_code != org.property_country_code:
            if not org.allow_multi_country:
                raise SiloAccessDeniedError("Target not found.")
            self._require_jurisdiction_admin(org, user, role, now)
        reference_date = local_date(now, org.property_time_zone) if pack.country_code == org.property_country_code else now.date()
        request = JurisdictionChangeRequest(reference_date, country_code, subdivision, locality, time_zone)
        jurisdiction = resolve_building_jurisdiction(pack, org, request, city=city, postal_code=postal_code)
        effective_from = local_date(now, jurisdiction.time_zone)
        if effective_from != reference_date:
            jurisdiction = resolve_building_jurisdiction(
                pack, org, replace(request, effective_from=effective_from), city=city, postal_code=postal_code,
            )
            if local_date(now, jurisdiction.time_zone) != effective_from:
                raise PropertyValidationError("The property time zone and local effective date are ambiguous.")
        if jurisdiction.jurisdiction_source == "override" and pack.country_code == org.property_country_code:
            self._require_jurisdiction_admin(org, user, role, now)
        return jurisdiction

    def create_building(
        self, actor: ActorContext, *, name: str, address: str | None = None, city: str | None = None,
        postal_code: str | None = None, country_code: str | None = None, subdivision: str | None = None,
        locality: str | None = None, time_zone: str | None = None, has_oil_tank: bool = False,
        expected_jurisdiction: dict[str, Any] | None = None,
        reserve_fund_target: Decimal | None = None, oil_tank_length_cm: Decimal | None = None,
        oil_tank_width_cm: Decimal | None = None, oil_tank_capacity_liters: Decimal | None = None,
        oil_tank_height_cm: Decimal | None = None, iban: str | None = None,
        post_issue_correction_mode: str = "reissue",
        totp_code: str | None = None, current_password: str | None = None, ip_address: str | None = None,
    ) -> BuildingView:
        """Create a building (1st-building bootstrap allowed for ``org_admin`` & org-level ``unit_owner``)."""
        org, user, role, now = self._authorize_creation(actor, ip_address)
        assert org.id is not None and user.id is not None
        current_building_count = len(
            self._building_repo.list_buildings(organization_id=org.id, active_only=True)
        )
        self._subscription_guard.check_resource_quota(
            org,
            kind="building",
            current_count=current_building_count,
            as_of=now,
        )
        clean_city = _h.clean_optional_text(city, field_name="city", max_length=120) or ""
        clean_postal = _h.clean_optional_text(postal_code, field_name="postal_code", max_length=32)
        jurisdiction = self._resolve_new_jurisdiction(
            org, user, role, now, clean_city, clean_postal, country_code, subdivision, locality, time_zone,
        )
        if expected_jurisdiction and any(
            getattr(jurisdiction, field) != value for field, value in expected_jurisdiction.items()
        ):
            raise PropertyConflictError("The property jurisdiction changed after the preview.")
        reserve = _ZERO if reserve_fund_target is None else quantize_money(_h.to_dec(reserve_fund_target, field_name="reserve_fund_target"), decimals=4)
        if reserve < _ZERO:
            raise PropertyValidationError("reserve_fund_target must not be negative.")
        overrides: dict[str, Any] = {"has_oil_tank": bool(has_oil_tank)}
        if clean_postal is not None:
            overrides["postal_code"] = clean_postal
        len_dec = None if oil_tank_length_cm is None else _h.to_dec(oil_tank_length_cm, field_name="oil_tank_length_cm")
        wid_dec = None if oil_tank_width_cm is None else _h.to_dec(oil_tank_width_cm, field_name="oil_tank_width_cm")
        cap_dec = None if oil_tank_capacity_liters is None else _h.to_dec(oil_tank_capacity_liters, field_name="oil_tank_capacity_liters")
        h_dec = None if oil_tank_height_cm is None else _h.to_dec(oil_tank_height_cm, field_name="oil_tank_height_cm")
        length_cm, width_cm, height_cm, cm_to_liters, overrides = _h.compute_tank_geometry(
            length_cm=len_dec, width_cm=wid_dec, capacity_liters=cap_dec, height_cm=h_dec,
            existing_cm_to_liters=None, module_overrides=overrides,
        )
        iban_enc, iban_hmac, iban_changed = _h.resolve_iban_mutation(
            user=user, incoming_iban=iban, clear_iban=False, existing_encrypted=None, existing_hmac=None,
            totp_code=totp_code, current_password=current_password,
            get_crypto_fn=self._get_crypto, password_service=self._password_service, now=now,
        )
        clean_mode = (post_issue_correction_mode or "reissue").strip().lower()
        if clean_mode not in POST_ISSUE_CORRECTION_MODES:
            raise PropertyValidationError(
                f"Unsupported post_issue_correction_mode {post_issue_correction_mode!r}; expected one of {sorted(POST_ISSUE_CORRECTION_MODES)}."
            )
        clean_addr = _h.clean_optional_text(address, field_name="address", max_length=300) or ""
        created = self._building_repo.create_building(
            BuildingRecord(
                organization_id=org.id, name=_h.clean_required_text(name, field_name="name", max_length=200),
                city=clean_city,
                address=clean_addr,
                includes_utilities=True, module_overrides=overrides,
                initial_reserve_fund=reserve, oil_tank_length_cm=length_cm, oil_tank_width_cm=width_cm,
                oil_tank_height_cm=height_cm, oil_cm_to_liters=cm_to_liters,
                iban_encrypted=iban_enc, iban_hmac=iban_hmac,
                post_issue_correction_mode=clean_mode,
                normalized_address_key=normalize_address_key(clean_addr, clean_postal, clean_city),
                **asdict(jurisdiction),
            )
        )
        view = _h.to_building_view(created, get_crypto_fn=self._get_crypto)
        self._audit(
            org_id=org.id, user_id=user.id, action="building_created", entity_type="building",
            entity_uuid=created.public_uuid, ip=ip_address,
            new_val={"name": created.name, "has_oil_tank": created.has_oil_tank, "iban_changed": iban_changed,
                     "iban_masked": view.iban_masked, **jurisdiction.audit_values()},
        )
        return view

    def get_building(self, actor: ActorContext, building_uuid: str) -> BuildingView:
        """Fetch a single active building in ``BUILDING_SILO`` READ scope."""
        _, _, _, bld, _ = self._authorize_building_op(actor, building_uuid, mode=AccessMode.READ)
        return _h.to_building_view(bld, get_crypto_fn=self._get_crypto)

    def update_building(
        self, actor: ActorContext, building_uuid: str, *, name: Any = UNSET, address: Any = UNSET,
        city: Any = UNSET, postal_code: Any = UNSET, country_code: Any = UNSET, has_oil_tank: Any = UNSET,
        reserve_fund_target: Any = UNSET, oil_tank_length_cm: Any = UNSET, oil_tank_width_cm: Any = UNSET,
        oil_tank_capacity_liters: Any = UNSET, oil_tank_height_cm: Any = UNSET,
        post_issue_correction_mode: Any = UNSET,
        iban: str | None = None, clear_iban: bool = False, totp_code: str | None = None,
        current_password: str | None = None, ip_address: str | None = None,
    ) -> BuildingView:
        """Update building configuration, ``has_oil_tank``, tank geometry, or step-up IBAN."""
        org, user, role, existing, now = self._authorize_building_op(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None
        if country_code is not UNSET and country_code is not None and _h.load_country_pack(country_code).country_code != existing.country_code:
            self._require_jurisdiction_admin(org, user, role, now)
            raise PropertyValidationError("A country change requires a jurisdiction change preview.")
        candidate, iban_changed = _h.build_updated_building_record(
            existing, user=user, name=name, address=address, city=city, postal_code=postal_code,
            has_oil_tank=has_oil_tank, reserve_fund_target=reserve_fund_target,
            oil_tank_length_cm=oil_tank_length_cm, oil_tank_width_cm=oil_tank_width_cm,
            oil_tank_capacity_liters=oil_tank_capacity_liters, oil_tank_height_cm=oil_tank_height_cm,
            post_issue_correction_mode=post_issue_correction_mode,
            iban=iban, clear_iban=clear_iban, totp_code=totp_code, current_password=current_password,
            get_crypto_fn=self._get_crypto, password_service=self._password_service, now=now,
        )
        if candidate.city != existing.city or candidate.module_overrides.get("postal_code") != existing.module_overrides.get("postal_code"):
            validate_address_matches_snapshot(_h.load_country_pack(existing.country_code), candidate)
        updated = self._building_repo.update_building(
            candidate, organization_id=org.id, expected_updated_at=existing.updated_at,
        )
        if updated is None:
            raise PropertyConflictError("The building changed while it was being updated.")
        view = _h.to_building_view(updated, get_crypto_fn=self._get_crypto)
        self._audit(
            org_id=org.id, user_id=user.id, action="building_updated", entity_type="building",
            entity_uuid=updated.public_uuid, ip=ip_address,
            old_val={"name": existing.name, "country_code": existing.country_code, "has_oil_tank": existing.has_oil_tank},
            new_val={"name": updated.name, "country_code": updated.country_code, "has_oil_tank": updated.has_oil_tank, "iban_changed": iban_changed, "iban_masked": view.iban_masked},
        )
        return view

    def _is_jurisdiction_admin(
        self, org: IamOrganizationRecord, user: IamUserRecord, role: str, now: datetime,
    ) -> bool:
        assert org.id is not None and user.id is not None
        return role == "org_admin" and any(
            grant.role == "org_admin" and grant.scope_type == "organization" and not grant.is_read_only
            for grant in self._iam_repo.list_active_user_roles(user.id, organization_id=org.id, as_of=now)
        )

    def _require_jurisdiction_admin(
        self, org: IamOrganizationRecord, user: IamUserRecord, role: str, now: datetime,
    ) -> None:
        if not self._is_jurisdiction_admin(org, user, role, now):
            raise SiloAccessDeniedError("Target not found.")

    def _jurisdiction_preview(
        self, org: IamOrganizationRecord, building: BuildingRecord, request: JurisdictionChangeRequest, now: datetime,
    ) -> JurisdictionChangePreview:
        day = request.effective_from
        if type(day) is not date or day < building.jurisdiction_effective_from:
            raise PropertyValidationError("Select an effective date on or after the current jurisdiction's start.")
        pack = _h.load_country_pack(building.country_code if request.country_code is None else request.country_code)
        if pack.country_code not in (building.country_code, org.property_country_code) and not org.allow_multi_country:
            raise SiloAccessDeniedError("Target not found.")
        city = building.city if request.city is None else _h.clean_optional_text(request.city, field_name="city", max_length=120) or ""
        postal_code = building.module_overrides.get("postal_code") if request.postal_code is None else _h.clean_optional_text(
            request.postal_code, field_name="postal_code", max_length=32,
        )
        current = BuildingJurisdiction.from_building(building)
        proposed = resolve_building_jurisdiction(pack, org, request, city=city, postal_code=postal_code, existing=building)
        if day < local_date(now, proposed.time_zone):
            raise PropertyValidationError("Jurisdiction changes cannot be backdated.")
        preview = JurisdictionChangePreview(building.public_uuid, building.updated_at, request, current, proposed, city, postal_code)
        if preview.differences.keys() <= {"jurisdiction_effective_from"}:
            raise PropertyValidationError("The proposed jurisdiction has no changes.")
        return preview

    def preview_building_jurisdiction_change(
        self, actor: ActorContext, building_uuid: str, request: JurisdictionChangeRequest,
    ) -> JurisdictionChangePreview:
        org, user, role, building, now = self._authorize_building_op(actor, building_uuid, mode=AccessMode.WRITE)
        self._require_jurisdiction_admin(org, user, role, now)
        return self._jurisdiction_preview(org, building, request, now)

    def confirm_building_jurisdiction_change(
        self, actor: ActorContext, building_uuid: str, preview: JurisdictionChangePreview, *, ip_address: str | None = None,
    ) -> BuildingView:
        org, user, role, building, now = self._authorize_building_op(actor, building_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        self._require_jurisdiction_admin(org, user, role, now)
        assert org.id is not None and user.id is not None and building.updated_at is not None
        if preview.building_uuid != building.public_uuid or preview.building_updated_at != building.updated_at:
            raise PropertyConflictError("The building changed after the jurisdiction preview.")
        current_preview = self._jurisdiction_preview(org, building, preview.request, now)
        if preview != current_preview:
            raise PropertyConflictError("The jurisdiction changed after the preview.")
        proposed = current_preview.proposed
        if proposed.jurisdiction_effective_from != local_date(now, proposed.time_zone):
            raise PropertyValidationError("Confirm the change on its local effective date.")
        overrides = dict(building.module_overrides)
        if current_preview.postal_code is None:
            overrides.pop("postal_code", None)
        else:
            overrides["postal_code"] = current_preview.postal_code
        candidate = replace(building, city=current_preview.city, module_overrides=overrides, **asdict(proposed))
        updated = self._building_repo.update_building(
            candidate, organization_id=org.id, expected_updated_at=building.updated_at,
        )
        if updated is None:
            raise PropertyConflictError("The building changed after the jurisdiction preview.")
        self._audit(
            org_id=org.id, user_id=user.id, action="building_jurisdiction_changed", entity_type="building",
            entity_uuid=building.public_uuid, ip=ip_address, old_val=current_preview.current.audit_values(),
            new_val=proposed.audit_values(),
        )
        return _h.to_building_view(updated, get_crypto_fn=self._get_crypto)
