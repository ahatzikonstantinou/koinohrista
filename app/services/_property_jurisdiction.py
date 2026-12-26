"""Resolve building jurisdiction snapshots and compare effective changes."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime

from app.countries import CountryPack, CountryPackError, CountryRegistry
from app.domain.building import BuildingRecord
from app.domain.iam import IamOrganizationRecord
from app.engines._billing_rules import property_local_date, resolve_property_time_zone
from app.engines._common import EngineValidationError
from app.services._property_helpers import PropertyValidationError, clean_optional_text


class JurisdictionSelectionRequired(PropertyValidationError):
    def __init__(self, message: str, choices: set[tuple[str | None, str | None]]) -> None:
        super().__init__(message)
        self.choices = tuple(sorted(choices, key=lambda pair: (pair[0] or "", pair[1] or "")))


@dataclass(frozen=True, slots=True)
class BuildingJurisdiction:
    country_code: str
    subdivision: str | None
    locality: str | None
    time_zone: str
    jurisdiction_source: str
    jurisdiction_effective_from: date
    policy_version: str
    base_currency: str
    billing_model: str
    rent_period_type: str

    @classmethod
    def from_building(cls, building: BuildingRecord) -> BuildingJurisdiction:
        return cls(**{name: getattr(building, name) for name in cls.__dataclass_fields__})

    def audit_values(self) -> dict[str, object]:
        return {**asdict(self), "jurisdiction_effective_from": self.jurisdiction_effective_from.isoformat()}


@dataclass(frozen=True, slots=True)
class JurisdictionChangeRequest:
    effective_from: date
    country_code: str | None = None
    subdivision: str | None = None
    locality: str | None = None
    time_zone: str | None = None
    city: str | None = None
    postal_code: str | None = None


@dataclass(frozen=True, slots=True)
class JurisdictionChangePreview:
    building_uuid: str
    building_updated_at: datetime | None
    request: JurisdictionChangeRequest
    current: BuildingJurisdiction
    proposed: BuildingJurisdiction
    city: str
    postal_code: str | None

    @property
    def differences(self) -> dict[str, tuple[object, object]]:
        current = self.current.audit_values()
        return {name: (current[name], value) for name, value in self.proposed.audit_values().items()
                if current[name] != value}


def local_date(now: datetime, time_zone: str) -> date:
    try:
        return property_local_date(now, resolve_property_time_zone({"time_zone": time_zone}))
    except EngineValidationError as exc:
        raise PropertyValidationError(str(exc)) from exc


def _address_matches(pack: CountryPack, city: str, postal_code: str | None) -> set[tuple[str | None, str | None]]:
    city_key = " ".join(city.casefold().split())
    postal_key = "".join(char for char in (postal_code or "").casefold() if char.isalnum())
    city_matches: set[tuple[str | None, str | None]] = set()
    postal_matches: set[tuple[str | None, str | None]] = set()
    for rule in pack.property_address_rules:
        matches_city = rule.city is not None and city_key == " ".join(rule.city.casefold().split())
        matches_postal = rule.postal_code_prefix is not None and postal_key.startswith(rule.postal_code_prefix.casefold())
        if matches_city and (rule.postal_code_prefix is None or matches_postal):
            city_matches.add((rule.subdivision, rule.locality))
        if matches_postal and (rule.city is None or matches_city):
            postal_matches.add((rule.subdivision, rule.locality))
    if not city_matches or not postal_matches:
        return city_matches or postal_matches
    compatible = {
        (region, city_locality or postal_locality)
        for region, city_locality in city_matches
        for postal_region, postal_locality in postal_matches
        if region == postal_region and (not city_locality or not postal_locality or city_locality == postal_locality)
    }
    if not compatible:
        raise PropertyValidationError("The city and postal code point to different property jurisdictions.")
    return compatible


def validate_address_matches_snapshot(pack: CountryPack, building: BuildingRecord) -> None:
    matches = _address_matches(pack, building.city, building.module_overrides.get("postal_code"))
    if matches and not any(
        region == building.subdivision and (place is None or place == building.locality)
        for region, place in matches
    ):
        raise PropertyValidationError("The new address requires a jurisdiction change preview.")


def resolve_building_jurisdiction(
    pack: CountryPack,
    org: IamOrganizationRecord,
    request: JurisdictionChangeRequest,
    *,
    city: str,
    postal_code: str | None,
    existing: BuildingRecord | None = None,
) -> BuildingJurisdiction:
    country = pack.country_code
    day = request.effective_from
    active = tuple(policy for policy in pack.rental_policies if policy.effective_from <= day
                   and (policy.effective_to is None or day < policy.effective_to))
    regions = {policy.subdivision for policy in active if policy.subdivision is not None}
    region = clean_optional_text(request.subdivision, field_name="subdivision", max_length=64)
    region = region.upper() if region else None
    place = clean_optional_text(request.locality, field_name="locality", max_length=128)
    matches = _address_matches(pack, city, postal_code)
    from_address = bool(matches)
    if matches:
        matches = {(r, p) for r, p in matches if region in (None, r) and (place is None or p in (None, place))}
        if not matches:
            raise PropertyValidationError("The selected jurisdiction conflicts with the address.")
        specific_regions = {r for r, p in matches if p is not None}
        matches = {(r, p) for r, p in matches if p is not None or r not in specific_regions}
        if len(matches) != 1:
            raise JurisdictionSelectionRequired(
                "The address is ambiguous. Select the property subdivision or locality.", matches,
            )
        region, matched_place = next(iter(matches))
        place = place or matched_place
    elif place is not None:
        parents = {policy.subdivision for policy in active if policy.locality == place
                   and (region is None or region == policy.subdivision)}
        if len(parents) != 1:
            raise PropertyValidationError("Select a supported locality and subdivision.")
        region = next(iter(parents))
    elif region is None:
        if existing is not None and existing.country_code == country:
            region, place = existing.subdivision, existing.locality
        elif country == org.property_country_code:
            region = org.property_subdivision

    if region is None and place is None:
        if len(regions) > 1:
            raise JurisdictionSelectionRequired("Select the property subdivision.", {(r, None) for r in regions})
        region = next(iter(regions), None)
    if region is not None and region not in regions:
        raise PropertyValidationError("Select an active property subdivision for the effective date.")
    if place is not None and not any(p.subdivision == region and p.locality == place for p in active):
        raise PropertyValidationError("Select an active property locality for the effective date.")

    categories = {p.contract_category for p in active if p.subdivision in (None, region) and p.locality in (None, place)}
    if "residential" in categories:
        category = "residential"
    elif len(categories) == 1:
        category = next(iter(categories))
    else:
        raise PropertyValidationError("No unambiguous building reference policy is active for this jurisdiction.")

    options = dict(subdivision=region, locality=place, contract_category=category, reference_date=day)
    try:
        config = CountryRegistry.resolve(country, **options)
        time_zone = config.rental_settings.get("time_zone")
        if not isinstance(time_zone, str):
            raise PropertyValidationError("The property jurisdiction must define a time zone.")
        same_existing_scope = existing is not None and (country, region, place) == (
            existing.country_code, existing.subdivision, existing.locality,
        )
        same_org_scope = (country, region, place) == (org.property_country_code, org.property_subdivision, None)
        requested_zone = clean_optional_text(request.time_zone, field_name="time_zone", max_length=64)
        inherited_zone = org.property_time_zone if same_org_scope else time_zone
        if same_existing_scope:
            inherited_zone = existing.time_zone
        zone_override = requested_zone is not None and requested_zone != inherited_zone
        selected_zone = requested_zone or inherited_zone
        if selected_zone != time_zone:
            building_zone = zone_override or (same_existing_scope and existing.jurisdiction_source == "override")
            level = "building_overrides" if building_zone else "organization_overrides"
            CountryRegistry.resolve(country, **{level: {"rental_overrides": {"time_zone": selected_zone}}}, **options)
            time_zone = selected_zone
    except CountryPackError as exc:
        raise PropertyValidationError(str(exc)) from exc

    explicit_override = (
        country != org.property_country_code
        or (not from_address and (request.subdivision is not None or request.locality is not None) and not same_org_scope)
        or zone_override
    )
    source = "override" if explicit_override else "address" if from_address else "organization"
    if same_existing_scope and not explicit_override and not from_address:
        source = existing.jurisdiction_source
    return BuildingJurisdiction(
        country, region, place, time_zone, source, day, config.applied_rental_policies[-1].policy_version,
        existing.base_currency if existing is not None and existing.country_code == country else pack.base_currency,
        existing.billing_model if existing is not None and existing.billing_model in pack.supported_billing_models else pack.billing_model,
        existing.rent_period_type if existing is not None and existing.rent_period_type in pack.supported_rent_period_types else pack.default_rent_period_type,
    )
