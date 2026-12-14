from __future__ import annotations

import subprocess
import sys
from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from app.countries import (
    CountryPackValidationError,
    CountryRegistry,
    ModuleDisabledError,
    UnknownCountryPackError,
    require_module_enabled,
    validate_property_identifiers,
)


def test_countries_package_has_zero_framework_dependencies() -> None:
    """Importing app.countries in a fresh interpreter must not load SQLAlchemy, FastAPI, Pydantic, or DB/IAM."""
    code = (
        "import sys, app.countries; "
        "forbidden = [m for m in ('sqlalchemy', 'fastapi', 'pydantic', 'app.db', 'app.iam', 'app.repositories') "
        "if m in sys.modules]; "
        "assert not forbidden, f'Forbidden imports loaded: {forbidden}'; "
        "print('CLEAN_COUNTRIES_IMPORTS')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CLEAN_COUNTRIES_IMPORTS" in result.stdout


def test_load_gr_country_pack_defaults_and_metadata() -> None:
    assert "GR" in CountryRegistry.list_available()

    pack = CountryRegistry.load("gr")
    assert pack.country_code == "GR"
    assert pack.base_currency == "EUR"
    assert pack.billing_model == "monthly_actual"
    assert pack.default_locale == "el"
    assert pack.measurement_system == "metric"
    assert pack.heating_oil_tank is True
    assert pack.has_oil_tank is True
    assert pack.closed_unit_owner_pct == Decimal("30.00")
    assert pack.digital_stamp_duty_pct == Decimal("3.60")
    assert pack.default_allocation_method == "per_mill"
    assert "per_mill" in pack.allocation_methods
    assert "per_occupant" in pack.allocation_methods
    assert "per_sqm" in pack.allocation_methods
    assert "equal" in pack.allocation_methods

    # Property identifiers metadata (ΚΑΕΚ, ΑΤΑΚ, Αρ. Ιδιοκτησίας)
    assert set(pack.property_identifiers.keys()) >= {"kaek", "atak", "property_number"}
    assert pack.property_identifiers["kaek"]["label_el"] == "ΚΑΕΚ"
    assert pack.property_identifiers["atak"]["label_el"] == "ΑΤΑΚ"
    assert pack.property_identifiers["property_number"]["label_el"] == "Αρ. Ιδιοκτησίας"

    # Utility meters metadata (ΔΕΗ, ΕΥΔΑΠ, Φ.Α., Ίντερνετ)
    assert set(pack.utility_meters.keys()) >= {"electricity", "water", "natural_gas", "internet"}
    assert "ΔΕΗ" in pack.utility_meters["electricity"]["label_el"]
    assert "ΕΥΔΑΠ" in pack.utility_meters["water"]["label_el"]
    assert "Φυσικό Αέριο" in pack.utility_meters["natural_gas"]["label_el"]
    assert "Ίντερνετ" in pack.utility_meters["internet"]["label_el"]

    # Insurance rules metadata (ΕΝΦΙΑ natural disaster reduction & coverage types)
    assert pack.insurance_rules["tax_incentive_eligible"] is True
    assert set(pack.insurance_rules["tax_incentive_required_perils"]) == {
        "fire",
        "earthquake",
        "flood",
    }
    assert set(pack.insurance_rules["coverage_types"]) == {
        "building_fire_quake",
        "landlord_content",
        "tenant_liability",
        "other",
    }
    assert pack.insurance_rules["silo_mapping"]["building_fire_quake"] == "BUILDING_SILO"


def test_country_pack_and_effective_config_are_immutable() -> None:
    pack = CountryRegistry.load("GR")
    config = CountryRegistry.resolve("GR")

    with pytest.raises(FrozenInstanceError):
        pack.base_currency = "USD"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        config.base_currency = "USD"  # type: ignore[misc]
    with pytest.raises(TypeError):
        pack.modules["has_oil_tank"] = False  # type: ignore[index]
    with pytest.raises(TypeError):
        config.modules["has_oil_tank"] = False  # type: ignore[index]


def test_resolve_cascade_building_unit_and_user_locale() -> None:
    # Building override disables oil tank; unit override refines unit_mode & str_night_cap; user locale sets en/GBP
    config = CountryRegistry.resolve(
        "GR",
        building_overrides={
            "has_oil_tank": False,
            "closed_unit_owner_pct": "25.00",
        },
        unit_overrides={
            "unit_mode": "short_term",
            "str_night_cap": 90,
            "closed_unit_owner_pct": "20.00",
        },
        user_locale={
            "ui_language": "en",
            "reporting_currency": "GBP",
            "tax_residence_country": "UK",
        },
    )

    assert config.country_code == "GR"
    assert config.base_currency == "EUR"
    assert config.reporting_currency == "GBP"
    assert config.ui_language == "en"
    assert config.tax_residence_country == "UK"
    assert config.use_greek_declension is False
    assert config.has_oil_tank is False
    assert config.is_module_enabled("has_oil_tank") is False
    assert config.is_module_enabled("heating_oil_tank") is False
    assert config.closed_unit_owner_pct == Decimal("20.00")
    assert config.unit_mode == "short_term"
    assert config.str_night_cap == 90

    # CountryPack itself remains unaltered
    assert CountryRegistry.load("GR").has_oil_tank is True


def test_resolve_includes_utilities_false_disables_oil_tank_fallback() -> None:
    config = CountryRegistry.resolve(
        "GR",
        building_overrides={"includes_utilities": False},
        user_locale="el",
    )
    assert config.has_oil_tank is False
    assert config.use_greek_declension is True


def test_require_module_enabled_raises_http_400_when_disabled() -> None:
    enabled_cfg = CountryRegistry.resolve("GR")
    require_module_enabled(enabled_cfg, "has_oil_tank")
    require_module_enabled(enabled_cfg, "heating_oil_tank")

    disabled_cfg = CountryRegistry.resolve("GR", building_overrides={"has_oil_tank": False})
    with pytest.raises(ModuleDisabledError) as exc_info:
        require_module_enabled(disabled_cfg, "has_oil_tank")

    assert exc_info.value.http_status == 400
    assert exc_info.value.module_name == "has_oil_tank"
    assert exc_info.value.country_code == "GR"

    with pytest.raises(ModuleDisabledError) as alias_exc:
        require_module_enabled(disabled_cfg, "heating_oil_tank")
    assert alias_exc.value.http_status == 400


def test_validate_property_identifiers_metadata_rules() -> None:
    pack = CountryRegistry.load("GR")

    valid = validate_property_identifiers(
        pack,
        {
            "kaek": "050091234567",
            "atak": "12345678901",
            "property_number": "Β-12",
            "custom_note": "ground floor",
        },
    )
    assert valid == {
        "kaek": "050091234567",
        "atak": "12345678901",
        "property_number": "Β-12",
        "custom_note": "ground floor",
    }

    with pytest.raises(CountryPackValidationError, match="kaek"):
        validate_property_identifiers(pack, {"kaek": "12345"})

    with pytest.raises(CountryPackValidationError, match="atak"):
        validate_property_identifiers(pack, {"atak": "NOT_DIGITS"})

    with pytest.raises(CountryPackValidationError, match="Unknown property identifier"):
        validate_property_identifiers(
            pack,
            {"referencia_catastral": "12345"},
            reject_unknown_keys=True,
        )


def test_unknown_or_unsafe_country_code_raises() -> None:
    with pytest.raises(UnknownCountryPackError):
        CountryRegistry.load("XX")

    with pytest.raises(UnknownCountryPackError):
        CountryRegistry.load("../gr")
