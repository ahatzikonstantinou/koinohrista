"""Declarative Country Pack loader and cascade configuration resolver.

Zero framework or database dependencies (pure stdlib only).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

from .rental_policy import (
    IndicatorSourceProfile,
    PropertyAddressRule,
    RentalPolicy,
    RentalRule,
    _setting,
    parse_indicator_source_profiles,
    parse_property_address_rules,
    parse_rental_policies,
)

COUNTRIES_DIR = Path(__file__).resolve().parent

_COUNTRY_CODE_RE = re.compile(r"^[A-Za-z]{2,4}$")
_MODULE_ALIASES: dict[str, str] = {
    "heating_oil_tank": "has_oil_tank",
    "has_oil_tank": "has_oil_tank",
}


class CountryPackError(Exception):
    """Base error for country pack loading, validation, or module guards."""


class UnknownCountryPackError(CountryPackError, LookupError):
    """Raised when a requested country pack code does not exist or is invalid."""


class CountryPackValidationError(CountryPackError, ValueError):
    """Raised when a country pack file or metadata value fails structural validation."""


class ModuleDisabledError(CountryPackError):
    """Raised when an operation targets a module disabled for the resolved property config."""

    http_status: int = 400

    def __init__(
        self,
        module_name: str,
        *,
        country_code: str | None = None,
        message: str | None = None,
    ) -> None:
        self.module_name = module_name
        self.country_code = country_code
        detail = message or (
            f"Module '{module_name}' is disabled for building/country configuration"
            + (f" ({country_code})" if country_code else "")
        )
        super().__init__(detail)


def _freeze_value(value: Any) -> Any:
    """Recursively convert nested dicts/lists into read-only MappingProxyType/tuples."""
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _freeze_value(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_value(item) for item in value)
    if isinstance(value, tuple):
        return tuple(_freeze_value(item) for item in value)
    return value


def _validate_lease_filing(value: Any) -> Mapping[str, Any] | None:
    if value is None:
        return None
    fields = {"authority", "version", "categories", "source", "rules"}
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("Invalid lease_filing profile fields")
    if any(not isinstance(value[key], str) or not value[key].strip() for key in ("authority", "version", "source")):
        raise ValueError("Invalid lease_filing profile metadata")
    source = urlsplit(value["source"])
    if source.scheme != "https" or not source.hostname or source.username or source.password:
        raise ValueError("lease_filing source must be an HTTPS URL")
    if not isinstance(value["categories"], list) or not value["categories"] or any(
        not isinstance(category, str) or not category for category in value["categories"]
    ):
        raise ValueError("Invalid lease_filing categories")
    actions = {"none", "amendment_filing", "new_filing", "initial_filing", "end_filing", "review_required"}
    intents = {"amendment", "correction", "extension", "new_lease", "termination"}
    matching = {"any_fields", "only_fields", "lease_started_from"}
    changed = {"monthly_rent", "end_date", "currency", "proration_strategy", "due_day",
               "deposit_amount", "tenant_names", "start_date"}
    if not isinstance(value["rules"], list) or not value["rules"]:
        raise ValueError("Invalid lease_filing rules")
    for rule in value["rules"]:
        if not isinstance(rule, dict) or set(rule) - matching - {"intent", "action"}:
            raise ValueError("Invalid lease_filing rule fields")
        if not isinstance(rule.get("intent"), str) or rule["intent"] not in intents:
            raise ValueError("Invalid lease_filing intent")
        if not isinstance(rule.get("action"), str) or rule["action"] not in actions:
            raise ValueError("Invalid lease_filing action")
        for key in ("any_fields", "only_fields"):
            if key in rule and (not isinstance(rule[key], list) or not rule[key] or any(
                not isinstance(item, str) or item not in changed for item in rule[key]
            )):
                raise ValueError(f"Invalid lease_filing {key}")
        if "lease_started_from" in rule:
            if not isinstance(rule["lease_started_from"], str):
                raise ValueError("Invalid lease_filing lease_started_from")
            date.fromisoformat(rule["lease_started_from"])
    return _freeze_value(value)


def _to_decimal(value: Any, *, field_name: str) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise CountryPackValidationError(
            f"Invalid decimal value for '{field_name}': {value!r}"
        ) from exc


def _normalize_country_code(country_code: str) -> str:
    if not isinstance(country_code, str) or not _COUNTRY_CODE_RE.match(country_code.strip()):
        raise UnknownCountryPackError(f"Invalid country code: {country_code!r}")
    return country_code.strip().upper()


def _canonical_module_name(module_name: str) -> str:
    cleaned = module_name.strip()
    return _MODULE_ALIASES.get(cleaned, cleaned)


def _normalize_modules(raw_modules: Mapping[str, Any]) -> dict[str, bool]:
    modules: dict[str, bool] = {}
    for key, val in raw_modules.items():
        canonical = _canonical_module_name(str(key))
        modules[canonical] = bool(val)
    if "has_oil_tank" not in modules:
        modules["has_oil_tank"] = False
    return modules


@dataclass(frozen=True, slots=True)
class CountryPack:
    """Immutable declarative country rules loaded from app/countries/<cc>.json."""

    country_code: str
    country_name: str
    base_currency: str
    currency_symbol: str
    default_locale: str
    measurement_system: str
    billing_model: str
    supported_billing_models: tuple[str, ...]
    default_rent_period_type: str
    supported_rent_period_types: tuple[str, ...]
    tax_year: Mapping[str, int]
    modules: Mapping[str, bool]
    closed_unit_owner_pct: Decimal
    digital_stamp_duty_pct: Decimal
    default_allocation_method: str
    allocation_methods: tuple[str, ...]
    property_identifiers: Mapping[str, Mapping[str, Any]]
    insurance_rules: Mapping[str, Any]
    localization: Mapping[str, Any]
    raw_defaults: Mapping[str, Any]
    rental_policies: tuple[RentalPolicy, ...] = ()
    property_address_rules: tuple[PropertyAddressRule, ...] = ()
    indicator_source_profiles: tuple[IndicatorSourceProfile, ...] = ()
    lease_filing: Mapping[str, Any] | None = None

    @property
    def heating_oil_tank(self) -> bool:
        """Whether heating-oil tank tracking is enabled by default for this country."""
        return bool(self.modules.get("has_oil_tank", False))

    @property
    def has_oil_tank(self) -> bool:
        """Canonical alias for `heating_oil_tank`."""
        return self.heating_oil_tank


@dataclass(frozen=True, slots=True)
class EffectiveConfig:
    """Immutable effective property+user configuration resolved via cascade."""

    country_code: str
    base_currency: str
    reporting_currency: str
    ui_language: str
    tax_residence_country: str
    measurement_system: str
    billing_model: str
    rent_period_type: str
    modules: Mapping[str, bool]
    closed_unit_owner_pct: Decimal
    digital_stamp_duty_pct: Decimal
    default_allocation_method: str
    allocation_methods: tuple[str, ...]
    property_identifiers: Mapping[str, Mapping[str, Any]]
    insurance_rules: Mapping[str, Any]
    localization: Mapping[str, Any]
    unit_mode: str = "long_term"
    str_night_cap: int | None = None
    rental_policies: tuple[RentalPolicy, ...] = ()
    applied_rental_policies: tuple[RentalPolicy, ...] = ()
    rental_settings: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    @property
    def has_oil_tank(self) -> bool:
        """Whether the heating-oil tank module is enabled after building overrides."""
        return bool(self.modules.get("has_oil_tank", False))

    @property
    def use_greek_declension(self) -> bool:
        """Whether Greek accusative declension applies to salutations."""
        declension_lang = str(self.localization.get("salutation_declension_lang") or "el")
        return self.ui_language == declension_lang

    def is_module_enabled(self, module_name: str) -> bool:
        """Check whether a module (supporting aliases like heating_oil_tank) is enabled."""
        canonical = _canonical_module_name(module_name)
        return bool(self.modules.get(canonical, False))


def require_module_enabled(config: EffectiveConfig, module_name: str) -> None:
    """Guard that raises ModuleDisabledError (HTTP 400) if a module is disabled."""
    canonical = _canonical_module_name(module_name)
    if not config.is_module_enabled(canonical):
        raise ModuleDisabledError(canonical, country_code=config.country_code)


def validate_property_identifiers(
    pack_or_config: CountryPack | EffectiveConfig,
    identifiers: Mapping[str, Any] | None,
    *,
    reject_unknown_keys: bool = False,
) -> dict[str, str]:
    """Validate and normalize unit property_identifiers against country pack metadata."""
    if not identifiers:
        return {}

    definitions = pack_or_config.property_identifiers
    normalized: dict[str, str] = {}

    for raw_key, raw_value in identifiers.items():
        key = str(raw_key).strip()
        if not key:
            raise CountryPackValidationError("Property identifier key must not be empty")

        spec = definitions.get(key)
        if spec is None:
            if reject_unknown_keys:
                raise CountryPackValidationError(
                    f"Unknown property identifier '{key}' for country {pack_or_config.country_code}"
                )
            if raw_value is not None:
                normalized[key] = str(raw_value).strip()
            continue

        if raw_value is None or str(raw_value).strip() == "":
            if spec.get("required"):
                raise CountryPackValidationError(f"Required property identifier '{key}' is missing")
            continue

        value_str = str(raw_value).strip()
        pattern = spec.get("pattern")
        if pattern and not re.match(str(pattern), value_str):
            raise CountryPackValidationError(
                f"Property identifier '{key}' value {value_str!r} does not match pattern {pattern!r}"
            )
        normalized[key] = value_str

    return normalized


def _validate_pack_payload(data: dict[str, Any], expected_code: str) -> CountryPack:
    required_top_keys = (
        "country_code",
        "country_name",
        "base_currency",
        "default_locale",
        "measurement_system",
        "billing_model",
        "modules",
        "defaults",
        "property_identifiers",
        "insurance_rules",
    )
    missing = [key for key in required_top_keys if key not in data]
    if missing:
        raise CountryPackValidationError(
            f"Country pack '{expected_code}' is missing required keys: {', '.join(missing)}"
        )

    code = _normalize_country_code(str(data["country_code"]))
    if code != expected_code:
        raise CountryPackValidationError(
            f"Country pack code mismatch: expected {expected_code!r}, got {code!r}"
        )

    defaults = data["defaults"]
    if not isinstance(defaults, Mapping):
        raise CountryPackValidationError("'defaults' must be an object")

    closed_pct = _to_decimal(defaults.get("closed_unit_owner_pct"), field_name="closed_unit_owner_pct")
    if closed_pct < Decimal("0") or closed_pct > Decimal("100"):
        raise CountryPackValidationError("closed_unit_owner_pct must be between 0 and 100")

    stamp_pct = _to_decimal(defaults.get("digital_stamp_duty_pct", "0"), field_name="digital_stamp_duty_pct")
    if stamp_pct < Decimal("0"):
        raise CountryPackValidationError("digital_stamp_duty_pct must be >= 0")

    alloc_methods_raw = defaults.get("allocation_methods")
    if not isinstance(alloc_methods_raw, list) or not alloc_methods_raw:
        raise CountryPackValidationError("'defaults.allocation_methods' must be a non-empty list")
    alloc_methods = tuple(str(m) for m in alloc_methods_raw)
    default_alloc = str(defaults.get("default_allocation_method") or alloc_methods[0])
    if default_alloc not in alloc_methods:
        raise CountryPackValidationError(
            f"default_allocation_method {default_alloc!r} is not in allocation_methods"
        )

    raw_modules = data["modules"]
    if not isinstance(raw_modules, Mapping):
        raise CountryPackValidationError("'modules' must be an object")

    for section_name in ("property_identifiers", "insurance_rules"):
        if not isinstance(data[section_name], Mapping):
            raise CountryPackValidationError(f"'{section_name}' must be an object")

    insurance_rules = data["insurance_rules"]
    coverage_types = insurance_rules.get("coverage_types")
    if not isinstance(coverage_types, list) or not coverage_types:
        raise CountryPackValidationError("'insurance_rules.coverage_types' must be a non-empty list")

    supported_billing = tuple(str(x) for x in data.get("supported_billing_models", [data["billing_model"]]))
    if data["billing_model"] not in supported_billing:
        raise CountryPackValidationError("billing_model must be listed in supported_billing_models")

    supported_rent_periods = tuple(
        str(x)
        for x in data.get(
            "supported_rent_period_types",
            [data.get("default_rent_period_type", "calendar_month")],
        )
    )

    try:
        rental_policies = parse_rental_policies(data.get("rental_policies", []))
        address_rules = parse_property_address_rules(data.get("property_address_rules", []), rental_policies)
        indicator_source_profiles = parse_indicator_source_profiles(data.get("indicator_source_profiles", []))
        lease_filing = _validate_lease_filing(data.get("lease_filing"))
    except ValueError as exc:
        raise CountryPackValidationError(f"Country pack '{code}': {exc}") from exc

    return CountryPack(
        country_code=code,
        country_name=str(data["country_name"]),
        base_currency=str(data["base_currency"]).upper(),
        currency_symbol=str(data.get("currency_symbol") or data["base_currency"]),
        default_locale=str(data["default_locale"]).lower(),
        measurement_system=str(data["measurement_system"]),
        billing_model=str(data["billing_model"]),
        supported_billing_models=supported_billing,
        default_rent_period_type=str(data.get("default_rent_period_type", "calendar_month")),
        supported_rent_period_types=supported_rent_periods,
        tax_year=_freeze_value(data.get("tax_year") or {"start_month": 1, "start_day": 1, "end_month": 12, "end_day": 31}),
        modules=MappingProxyType(_normalize_modules(raw_modules)),
        closed_unit_owner_pct=closed_pct,
        digital_stamp_duty_pct=stamp_pct,
        default_allocation_method=default_alloc,
        allocation_methods=alloc_methods,
        property_identifiers=_freeze_value(data["property_identifiers"]),
        insurance_rules=_freeze_value(insurance_rules),
        localization=_freeze_value(data.get("localization") or {}),
        raw_defaults=_freeze_value(defaults),
        rental_policies=rental_policies,
        property_address_rules=address_rules,
        indicator_source_profiles=indicator_source_profiles,
        lease_filing=lease_filing,
    )


def _select_rental_policies(
    pack: CountryPack,
    category: str,
    reference_date: date,
    subdivision: str | None,
    locality: str | None,
) -> tuple[RentalPolicy, ...]:
    policies = tuple(p for p in pack.rental_policies if p.contract_category == category)
    if not policies:
        raise CountryPackValidationError(f"No rental policy for {pack.country_code}/{category}")

    locality_scope = None
    if locality is not None:
        parents = {
            p.subdivision for p in pack.rental_policies
            if p.locality == locality and (subdivision is None or p.subdivision in (None, subdivision))
        }
        if not parents:
            raise CountryPackValidationError(f"Unknown locality {locality!r} in subdivision {subdivision!r}")
        if subdivision is None:
            if len(parents) > 1:
                raise CountryPackValidationError(f"Ambiguous locality {locality!r}; specify a subdivision")
            subdivision = next(iter(parents))
        locality_scope = (subdivision if subdivision in parents else None, locality)

    if subdivision is not None and not any(p.subdivision == subdivision for p in pack.rental_policies):
        raise CountryPackValidationError(f"Unknown subdivision {subdivision!r} for {pack.country_code}")

    scopes = [(None, None)]
    if subdivision is not None:
        scopes.append((subdivision, None))
    if locality_scope is not None:
        scopes.append(locality_scope)
    selected = []
    for region, place in scopes:
        versions = [p for p in policies if (p.subdivision, p.locality) == (region, place)]
        if not versions:
            continue
        active = next((
            p for p in versions
            if p.effective_from <= reference_date and (p.effective_to is None or reference_date < p.effective_to)
        ), None)
        if active is None:
            raise CountryPackValidationError(
                f"No active rental policy for {pack.country_code}/{category} at scope "
                f"{(region, place)!r} on {reference_date}"
            )
        selected.append(active)
    if not selected:
        raise CountryPackValidationError(f"No applicable rental policy for {pack.country_code}/{category}")
    return tuple(selected)


def _check_rental_value(rule: RentalRule, value: Any, path: str) -> None:
    if rule.mode == "mandatory" and value != rule.default:
        raise CountryPackValidationError(f"{path} conflicts with a mandatory rental rule")
    if rule.allowed and value not in rule.allowed:
        raise CountryPackValidationError(f"{path} is not an allowed rental value")
    if (rule.minimum is not None and value < rule.minimum) or (
        rule.maximum is not None and value > rule.maximum
    ):
        raise CountryPackValidationError(f"{path} is outside rental policy bounds")


def _resolve_rental_settings(
    policies: tuple[RentalPolicy, ...],
    layers: Mapping[str, Mapping[str, Any] | None],
) -> Mapping[str, Any]:
    rules: dict[str, list[RentalRule]] = {}
    settings: dict[str, Any] = {}
    for policy in policies:
        for name, rule in policy.rent.items():
            inherited = rules.setdefault(name, [])
            for constraint in inherited:
                _check_rental_value(constraint, rule.default, f"{policy.policy_version}.{name}")
            inherited.append(rule)
            settings[name] = rule.default

    for level, layer in layers.items():
        if layer is None or "rental_overrides" not in layer:
            continue
        overrides = layer["rental_overrides"]
        if not isinstance(overrides, Mapping):
            raise CountryPackValidationError(f"{level}.rental_overrides must be an object")
        for name, raw_value in overrides.items():
            path = f"{level}.rental_overrides.{name}"
            constraints = rules.get(name)
            if not constraints:
                raise CountryPackValidationError(f"Unknown rental setting: {path}")
            if any(level not in rule.override_at for rule in constraints):
                raise CountryPackValidationError(f"Rental override not permitted at {path}")
            try:
                value = _setting(name, raw_value, path)
            except ValueError as exc:
                raise CountryPackValidationError(str(exc)) from exc
            for constraint in constraints:
                _check_rental_value(constraint, value, path)
            settings[name] = value
    return MappingProxyType(settings)


class CountryRegistry:
    """Loader and cascade configuration merger for declarative Country Packs."""

    @staticmethod
    @lru_cache(maxsize=32)
    def load(country_code: str) -> CountryPack:
        """Load and validate a CountryPack from app/countries/<code.lower()>.json."""
        normalized_code = _normalize_country_code(country_code)
        pack_path = COUNTRIES_DIR / f"{normalized_code.lower()}.json"
        if not pack_path.is_file():
            raise UnknownCountryPackError(f"Country pack not found for '{normalized_code}'")

        try:
            payload = json.loads(pack_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CountryPackValidationError(
                f"Invalid JSON in country pack '{normalized_code}': {exc}"
            ) from exc

        if not isinstance(payload, dict):
            raise CountryPackValidationError(
                f"Country pack '{normalized_code}' root must be a JSON object"
            )
        return _validate_pack_payload(payload, normalized_code)

    @staticmethod
    def list_available() -> tuple[str, ...]:
        """Return sorted country codes for all JSON packs in app/countries/."""
        if not COUNTRIES_DIR.is_dir():
            return ()
        codes = [
            path.stem.upper()
            for path in sorted(COUNTRIES_DIR.glob("*.json"))
            if _COUNTRY_CODE_RE.match(path.stem)
        ]
        return tuple(codes)

    @classmethod
    def resolve(
        cls,
        country_code: str,
        building_overrides: Mapping[str, Any] | None = None,
        unit_overrides: Mapping[str, Any] | None = None,
        user_locale: Mapping[str, Any] | str | None = None,
        *,
        subdivision: str | None = None,
        locality: str | None = None,
        contract_category: str | None = None,
        reference_date: date | None = None,
        organization_overrides: Mapping[str, Any] | None = None,
        lease_overrides: Mapping[str, Any] | None = None,
    ) -> EffectiveConfig:
        """Resolve property defaults and, with a category and date, versioned rental rules.

        Rental inputs are nested under rental_overrides at each business level.
        User locale is applied only to the presentation fields.
        """
        pack = cls.load(country_code)
        rental_layers = {
            "organization": organization_overrides,
            "building": building_overrides,
            "unit": unit_overrides,
            "lease": lease_overrides,
        }
        applied_policies = ()
        if (
            any(value is not None for value in (subdivision, locality, contract_category, reference_date))
            or any(layer is not None and "rental_overrides" in layer for layer in rental_layers.values())
        ):
            if not contract_category or type(reference_date) is not date:
                raise CountryPackValidationError("Rental resolution requires a contract category and reference date")
            applied_policies = _select_rental_policies(pack, contract_category, reference_date, subdivision, locality)
        rental_settings = _resolve_rental_settings(applied_policies, rental_layers)

        base_currency = pack.base_currency
        measurement_system = pack.measurement_system
        billing_model = pack.billing_model
        rent_period_type = pack.default_rent_period_type
        closed_unit_owner_pct = pack.closed_unit_owner_pct
        digital_stamp_duty_pct = pack.digital_stamp_duty_pct
        default_allocation_method = pack.default_allocation_method
        modules: dict[str, bool] = dict(pack.modules)
        unit_mode = "long_term"
        str_night_cap: int | None = None

        def _apply_layer(layer: Mapping[str, Any] | None, *, is_building: bool) -> None:
            nonlocal base_currency, measurement_system, billing_model, rent_period_type
            nonlocal closed_unit_owner_pct, digital_stamp_duty_pct, default_allocation_method
            nonlocal unit_mode, str_night_cap

            if not layer:
                return

            if layer.get("base_currency"):
                base_currency = str(layer["base_currency"]).upper()
            if layer.get("measurement_system"):
                measurement_system = str(layer["measurement_system"])
            if layer.get("billing_model"):
                candidate_model = str(layer["billing_model"])
                if candidate_model not in ("monthly_actual", "annual_budget_advance"):
                    raise CountryPackValidationError(f"Unsupported billing_model: {candidate_model!r}")
                billing_model = candidate_model
            if layer.get("rent_period_type"):
                rent_period_type = str(layer["rent_period_type"])
            if layer.get("closed_unit_owner_pct") is not None:
                pct = _to_decimal(layer["closed_unit_owner_pct"], field_name="closed_unit_owner_pct")
                if pct < Decimal("0") or pct > Decimal("100"):
                    raise CountryPackValidationError("closed_unit_owner_pct must be between 0 and 100")
                closed_unit_owner_pct = pct
            if layer.get("digital_stamp_duty_pct") is not None:
                stamp = _to_decimal(layer["digital_stamp_duty_pct"], field_name="digital_stamp_duty_pct")
                if stamp < Decimal("0"):
                    raise CountryPackValidationError("digital_stamp_duty_pct must be >= 0")
                digital_stamp_duty_pct = stamp
            if layer.get("default_allocation_method"):
                default_allocation_method = str(layer["default_allocation_method"])
            if layer.get("unit_mode"):
                unit_mode = str(layer["unit_mode"])
            if "str_night_cap" in layer and layer["str_night_cap"] is not None:
                cap = int(layer["str_night_cap"])
                if cap <= 0:
                    raise CountryPackValidationError("str_night_cap must be > 0")
                str_night_cap = cap

            nested_modules = layer.get("modules")
            if isinstance(nested_modules, Mapping):
                for key, val in nested_modules.items():
                    modules[_canonical_module_name(str(key))] = bool(val)

            # Building.module_overrides_json stores flags directly at top level (e.g. {"has_oil_tank": false}).
            for key, val in layer.items():
                if key in modules or key in _MODULE_ALIASES:
                    modules[_canonical_module_name(key)] = bool(val)

            if (
                is_building
                and "has_oil_tank" not in layer
                and "heating_oil_tank" not in layer
                and not (isinstance(nested_modules, Mapping) and ("has_oil_tank" in nested_modules or "heating_oil_tank" in nested_modules))
                and "includes_utilities" in layer
                and layer["includes_utilities"] is False
            ):
                modules["has_oil_tank"] = False

        _apply_layer(building_overrides, is_building=True)
        _apply_layer(unit_overrides, is_building=False)

        ui_language = pack.default_locale
        reporting_currency = base_currency
        tax_residence_country = pack.country_code

        if isinstance(user_locale, str) and user_locale.strip():
            ui_language = user_locale.strip().lower()
        elif isinstance(user_locale, Mapping):
            if user_locale.get("ui_language"):
                ui_language = str(user_locale["ui_language"]).strip().lower()
            elif user_locale.get("language"):
                ui_language = str(user_locale["language"]).strip().lower()
            if user_locale.get("reporting_currency"):
                reporting_currency = str(user_locale["reporting_currency"]).strip().upper()
            if user_locale.get("tax_residence_country"):
                tax_residence_country = str(user_locale["tax_residence_country"]).strip().upper()

        return EffectiveConfig(
            country_code=pack.country_code,
            base_currency=base_currency,
            reporting_currency=reporting_currency,
            ui_language=ui_language,
            tax_residence_country=tax_residence_country,
            measurement_system=measurement_system,
            billing_model=billing_model,
            rent_period_type=rent_period_type,
            modules=MappingProxyType(modules),
            closed_unit_owner_pct=closed_unit_owner_pct,
            digital_stamp_duty_pct=digital_stamp_duty_pct,
            default_allocation_method=default_allocation_method,
            allocation_methods=pack.allocation_methods,
            property_identifiers=pack.property_identifiers,
            insurance_rules=pack.insurance_rules,
            localization=pack.localization,
            rental_policies=pack.rental_policies,
            applied_rental_policies=applied_policies,
            rental_settings=rental_settings,
            unit_mode=unit_mode,
            str_night_cap=str_night_cap,
        )
