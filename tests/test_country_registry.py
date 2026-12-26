from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import FrozenInstanceError
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.countries import (
    CountryPackValidationError,
    CountryRegistry,
    ModuleDisabledError,
    UnknownCountryPackError,
    require_module_enabled,
    validate_property_identifiers,
)
from app.countries import registry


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
    assert pack.rental_policies == CountryRegistry.resolve("GR").rental_policies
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


@pytest.fixture
def synthetic_pack_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    base = json.loads((registry.COUNTRIES_DIR / "gr.json").read_text(encoding="utf-8"))
    base.pop("indicator_source_profiles")
    monkeypatch.setattr(registry, "COUNTRIES_DIR", tmp_path)
    CountryRegistry.load.cache_clear()

    def write(code: str, *policies: dict, **metadata: object) -> None:
        payload = dict(base, country_code=code, rental_policies=policies, **metadata)
        (tmp_path / f"{code.lower()}.json").write_text(json.dumps(payload), encoding="utf-8")

    yield write
    CountryRegistry.load.cache_clear()


def test_elstat_source_profile_maps_two_independent_series() -> None:
    profile, = CountryRegistry.load("GR").indicator_source_profiles
    assert profile.source_code == "ELSTAT"
    assert profile.series_code == "ELSTAT_DKT87"
    assert profile.official_url == "https://www.statistics.gr/el/statistics/-/publication/DKT87"
    assert profile.allowed_hosts == ("www.statistics.gr",)
    assert profile.schedule.time_zone == "Europe/Athens"
    assert profile.schedule.publication_month_offset == 1
    assert profile.schedule.poll_interval_hours == 24
    assert profile.discovery.kind == "monthly_link"
    assert profile.discovery.publication_path_template.format(year="2025", month="07") == (
        "/el/statistics/-/publication/DKT87/2025-M07"
    )
    assert profile.discovery.link_text == "ΔΤΚ - Ανακοίνωση Αναπροσαρμογής Μισθωμάτων"
    assert (profile.format, profile.parser) == ("pdf", "pdf_text")
    assert (profile.mapping.locale, profile.mapping.decimal_separator) == ("el-GR", ",")
    assert [(metric.series_code, metric.value_kind, metric.unit) for metric in profile.mapping.metrics] == [
        ("ELSTAT_DKT87", "index_change", "percent"),
        ("ELSTAT_DKT87_PUBLISHED_RATE", "published_rate", "percent"),
    ]
    with pytest.raises(FrozenInstanceError):
        profile.mapping.metrics[0].unit = "index_points"


@pytest.fixture
def indicator_profile() -> dict:
    return {
        "source_code": "STATISTICS_OFFICE",
        "series_code": "OFFICE_CPI",
        "official_url": "https://stats.example.org/cpi",
        "allowed_hosts": ["stats.example.org"],
        "schedule": {"publication_month_offset": 1, "poll_interval_hours": 12, "time_zone": "UTC"},
        "discovery": {"kind": "direct"},
        "format": "csv",
        "parser": "csv",
        "mapping": {
            "locale": "en",
            "decimal_separator": ".",
            "reference_period": "period",
            "published_on": "released",
            "application_period": "effective_month",
            "metrics": [{
                "series_code": "OFFICE_CPI",
                "value_kind": "index_level",
                "unit": "index_points",
                "source_field": "cpi",
            }],
        },
    }


@pytest.mark.parametrize("document_format", ["json", "csv", "html", "xlsx"])
def test_structured_indicator_formats_load_in_any_pack(
    synthetic_pack_dir, indicator_profile, document_format,
) -> None:
    profile_data = dict(indicator_profile, format=document_format, parser=document_format)
    synthetic_pack_dir("XA", indicator_source_profiles=[profile_data])
    synthetic_pack_dir("XB")
    profile, = CountryRegistry.load("XA").indicator_source_profiles
    assert profile.format == profile.parser == document_format
    assert profile.discovery.kind == "direct"
    assert profile.mapping.metrics[0].source_field == "cpi"
    assert CountryRegistry.load("XB").indicator_source_profiles == ()


@pytest.mark.parametrize(("field", "value", "message"), [
    ("source_code", "local.office", "source_code"),
    ("series_code", "office-cpi", "series_code"),
    ("official_url", "http://stats.example.org/cpi", "HTTPS"),
    ("official_url", "https://external.example.org/cpi", "exact allowed host"),
    ("official_url", "https://user@stats.example.org/cpi", "exact allowed host"),
    ("official_url", "https://stats.example.org:8443/cpi", "exact allowed host"),
    ("official_url", "https://stats.example.org/cpi\n/latest", "invalid URL"),
    ("allowed_hosts", ["*.example.org"], "exact lowercase DNS"),
    ("allowed_hosts", ["127.0.0.1"], "exact lowercase DNS"),
    ("allowed_hosts", [], "exact lowercase DNS"),
    ("allowed_hosts", ["stats.example.org", "stats.example.org"], "duplicate"),
    ("schedule.time_zone", "../Europe/Athens", "IANA time zone"),
    ("schedule.poll_interval_hours", True, "poll_interval_hours"),
    ("schedule.poll_interval_hours", 0, "poll_interval_hours"),
    ("schedule.publication_month_offset", -1, "publication_month_offset"),
    ("discovery.kind", "script", "discovery.kind"),
    ("discovery", {"kind": "monthly_link", "link_text": "CPI"}, "missing"),
    ("discovery", {
        "kind": "monthly_link",
        "link_text": "CPI",
        "publication_path_template": "//other.example.org/{year}/{month}",
    }, "literal absolute path"),
    ("discovery", {
        "kind": "monthly_link",
        "link_text": "CPI",
        "publication_path_template": "/cpi/{year.__class__}/{month}",
    }, "requires one"),
    ("format", "exe", "format"),
    ("parser", "app.parsers.custom", "unknown strategy"),
    ("parser", "pdf_text", "incompatible"),
    ("mapping.locale", "el_GR", "locale"),
    ("mapping.decimal_separator", " ", "decimal_separator"),
    ("mapping.application_period", "", "application_period"),
    ("mapping.metrics", [], "must map the profile series"),
    ("mapping.metrics.0.unit", "percent", "unit does not match"),
    ("mapping.metrics.0.series_code", "OTHER", "must map the profile series"),
    ("script", "handler.py", "unknown fields"),
])
def test_country_registry_rejects_invalid_indicator_profiles(
    synthetic_pack_dir, indicator_profile, field, value, message,
) -> None:
    *parents, key = field.split(".")
    container = indicator_profile
    for parent in parents:
        container = container[int(parent)] if isinstance(container, list) else container[parent]
    container[key] = value
    synthetic_pack_dir("XA", indicator_source_profiles=[indicator_profile])
    with pytest.raises(CountryPackValidationError, match=message):
        CountryRegistry.load("XA")


def test_country_registry_rejects_duplicate_observation_series(synthetic_pack_dir, indicator_profile) -> None:
    another_publisher = dict(indicator_profile, source_code="ANOTHER_OFFICE")
    synthetic_pack_dir("XA", indicator_source_profiles=[indicator_profile, another_publisher])
    with pytest.raises(CountryPackValidationError, match="series codes has duplicate"):
        CountryRegistry.load("XA")


def _policy(version="v1", start="2026-01-01", end=None, category="residential", **rent):
    return {
        "policy_version": version,
        "effective_from": start,
        "effective_to": end,
        "contract_category": category,
        "sources": ["Synthetic policy specification"],
        "rent": rent,
    }


def test_synthetic_packs_expose_versioned_rules_independently_of_locale(synthetic_pack_dir) -> None:
    synthetic_pack_dir(
        "XA",
        _policy(
            end="2027-01-01",
            time_zone={"default": "Europe/Athens", "override_at": ["building"]},
            proration={
                "mode": "restricted",
                "default": "actual_days",
                "allowed": ["actual_days", "full_period"],
                "override_at": ["lease"],
            },
            grace_days={"mode": "restricted", "default": 3, "minimum": 0, "maximum": 5},
        ),
        _policy("v2", "2027-01-01", proration="full_period"),
    )
    commercial = _policy(
        category="commercial",
        cycle={"unit": "week", "interval": 2, "anchor_day": 4},
        review={
            "mode": "proposal",
            "input": "published_rate",
            "source_series": "SYNTHETIC_01",
            "approval": "explicit",
            "minimum_pct": "-1.25",
            "maximum_pct": "3.25",
        },
        payment_methods=["bank_copy"],
    )
    commercial["subdivision"] = "XB-N"
    commercial["locality"] = "north"
    synthetic_pack_dir("XB", commercial)

    first, renewal = CountryRegistry.resolve("XA", user_locale="en").rental_policies
    second, = CountryRegistry.resolve("XB", user_locale="el").rental_policies
    assert (first.policy_version, renewal.policy_version) == ("v1", "v2")
    assert first.effective_to == renewal.effective_from == date(2027, 1, 1)
    assert first.rent["time_zone"].override_at == ("building",)
    assert first.rent["proration"].allowed == ("actual_days", "full_period")
    assert first.rent["proration"].mode == "restricted"
    assert first.rent["grace_days"].maximum == 5
    assert renewal.rent["proration"].mode == "mandatory"
    assert renewal.rent["proration"].default == "full_period"
    assert (second.contract_category, second.subdivision, second.locality) == ("commercial", "XB-N", "north")
    assert second.sources == ("Synthetic policy specification",)
    assert second.rent["review"].default["minimum_pct"] == Decimal("-1.25")
    assert second.rent["cycle"].default["interval"] == 2
    assert second.rent["payment_methods"].default == ("bank_copy",)
    assert CountryRegistry.resolve("XA", user_locale="el").rental_policies == (first, renewal)
    assert CountryRegistry.load("XA").rental_policies == (first, renewal)
    with pytest.raises(TypeError):
        second.rent["cycle"].default["interval"] = 1
    with pytest.raises(TypeError):
        second.rent["proration"] = first.rent["proration"]


@pytest.mark.parametrize(
    ("rent", "error"),
    [
        ({"proration": "execute_expression"}, "unknown strategy"),
        ({"cycle": {"unit": "month", "interval": 1, "anchor_day": 1, "operator": "eval"}}, "operator"),
        ({"cycle": {"unit": "week", "interval": 1, "anchor_day": 15}}, "anchor_day"),
        ({"grace_days": {"default": 4, "minimum": 5, "maximum": 3}}, "contradictory bounds"),
        ({"grace_days": {"default": 4, "maximum": 3}}, "outside its bounds"),
        ({"grace_days": {"default": True}}, "invalid value"),
        ({"proration": {"default": "actual_days", "allowed": ["full_period"]}}, "default must be in allowed"),
        ({"proration": {"mode": "restricted", "default": "actual_days"}}, "requires allowed values or bounds"),
        ({"proration": {"mode": "mandatory", "default": "actual_days", "override_at": ["lease"]}}, "cannot offer overrides"),
        ({"time_zone": {"default": "UTC", "override_at": ["user"]}}, "unknown strategy or value"),
        ({"review": {"mode": "proposal", "approval": "explicit", "input": "index_ratio"}}, "source_series"),
        ({"review": {"mode": "proposal", "approval": "explicit", "maximum_pct": "NaN"}}, "invalid value"),
    ],
)
def test_rental_policy_rejects_invalid_settings(synthetic_pack_dir, rent: dict, error: str) -> None:
    synthetic_pack_dir("XA", _policy(**rent))
    with pytest.raises(CountryPackValidationError, match=error):
        CountryRegistry.load("XA")


@pytest.mark.parametrize(
    ("policies", "error"),
    [
        ([_policy(end="2026-02-30", grace_days=0)], "valid YYYY-MM-DD"),
        ([_policy(end="2026-01-01", grace_days=0)], "must be after"),
        (
            [_policy(grace_days=0), _policy("v2", "2027-01-01", grace_days=0)],
            "overlapping effective periods",
        ),
        (
            [_policy(end="2027-01-01", grace_days=0), _policy("v1", "2027-01-01", grace_days=0)],
            "duplicate versions",
        ),
    ],
)
def test_rental_policy_rejects_invalid_versions(synthetic_pack_dir, policies: list, error: str) -> None:
    synthetic_pack_dir("XA", *policies)
    with pytest.raises(CountryPackValidationError, match=error):
        CountryRegistry.load("XA")


def test_policy_allows_whole_strategy_options_and_concurrent_scopes(synthetic_pack_dir) -> None:
    standard = {"unit": "month", "interval": 1, "anchor_day": 1}
    alternative = {"unit": "month", "interval": 1, "anchor_day": 15}
    national = _policy(
        cycle={"default": standard, "allowed": [standard, alternative], "override_at": ["organization"]},
    )
    regional = _policy(cycle=alternative)
    regional["subdivision"] = "XA-N"
    synthetic_pack_dir("XA", national, regional, _policy(category="commercial", cycle=alternative))

    baseline, region, commercial = CountryRegistry.load("XA").rental_policies
    assert baseline.rent["cycle"].mode == "default"
    assert baseline.rent["cycle"].allowed == (standard, alternative)
    assert region.rent["cycle"].default == commercial.rent["cycle"].default == alternative


@pytest.fixture
def jurisdiction_policies(synthetic_pack_dir) -> None:
    levels = ["organization", "building", "unit", "lease"]
    national = _policy(
        "national", time_zone="UTC",
        grace_days={"mode": "restricted", "default": 0, "maximum": 5, "override_at": levels},
        due={"default": {"billing_day": 1, "short_month": "last_day"}, "override_at": ["lease"]},
    )
    regional = dict(
        _policy("region", grace_days={"default": 1, "override_at": levels}),
        subdivision="XA-N",
    )
    local_v1 = dict(
        _policy("local-v1", end="2027-01-01", proration="full_period"),
        subdivision="XA-N", locality="central",
    )
    local_v2 = dict(
        _policy("local-v2", "2027-01-01", end="2028-01-01", proration="actual_days"),
        subdivision="XA-N", locality="central",
    )
    southern = dict(
        _policy("south", proration="full_period"), subdivision="XA-S", locality="central",
    )
    synthetic_pack_dir(
        "XA", local_v2, southern, regional, national, local_v1,
        _policy("commercial", category="commercial", time_zone="Europe/London"),
    )


@pytest.mark.parametrize(
    ("reference_date", "version", "proration"),
    [
        (date(2026, 12, 31), "local-v1", "full_period"),
        (date(2027, 1, 1), "local-v2", "actual_days"),
    ],
)
def test_resolve_jurisdiction_and_override_order(jurisdiction_policies, reference_date, version, proration) -> None:
    options = dict(
        contract_category="residential", reference_date=reference_date,
        subdivision="XA-N", locality="central",
    )
    baseline = CountryRegistry.resolve("XA", **options)
    assert [p.policy_version for p in baseline.applied_rental_policies] == ["national", "region", version]
    assert baseline.rental_settings["grace_days"] == 1
    assert baseline.rental_settings["proration"] == proration
    assert baseline.rental_settings["time_zone"] == "UTC"

    layers = {}
    for level, days in [("organization", 2), ("building", 3), ("unit", 4), ("lease", 5)]:
        layers[f"{level}_overrides"] = {"rental_overrides": {"grace_days": days}}
        config = CountryRegistry.resolve("XA", **options, **layers)
        assert config.rental_settings["grace_days"] == days

    localized = CountryRegistry.resolve(
        "XA", **options, **layers,
        user_locale={"ui_language": "el", "reporting_currency": "JPY", "rental_overrides": {"grace_days": 0}},
    )
    assert localized.ui_language == "el"
    assert localized.reporting_currency == "JPY"
    assert localized.rental_settings == config.rental_settings
    assert localized.applied_rental_policies == config.applied_rental_policies
    with pytest.raises(TypeError):
        localized.rental_settings["grace_days"] = 0


@pytest.mark.parametrize(
    ("options", "error"),
    [
        ({"locality": "central"}, "Ambiguous locality"),
        ({"locality": "missing", "subdivision": "XA-N"}, "Unknown locality"),
        ({"subdivision": "XA-W"}, "Unknown subdivision"),
        (
            {"locality": "central", "subdivision": "XA-N", "reference_date": date(2028, 1, 1)},
            "No active rental policy",
        ),
        ({"reference_date": date(2025, 12, 31)}, "No active rental policy"),
        ({"reference_date": None}, "requires a contract category and reference date"),
        ({"contract_category": "unknown"}, "No rental policy"),
        ({"lease_overrides": {"rental_overrides": {"grace_days": 6}}}, "outside rental policy bounds"),
        ({"lease_overrides": {"rental_overrides": {"grace_days": True}}}, "invalid value"),
        ({"building_overrides": {"rental_overrides": {"due": {"billing_day": 2}}}}, "not permitted"),
        ({"lease_overrides": {"rental_overrides": {"due": {"billing_day": 2}}}}, "missing: short_month"),
        ({"lease_overrides": {"rental_overrides": {"time_zone": "Europe/Athens"}}}, "not permitted"),
        ({"lease_overrides": {"rental_overrides": {"unknown": 1}}}, "Unknown rental setting"),
    ],
)
def test_rejects_unresolved_jurisdiction_and_disallowed_values(jurisdiction_policies, options, error) -> None:
    inputs = {"contract_category": "residential", "reference_date": date(2026, 6, 1)} | options
    with pytest.raises(CountryPackValidationError, match=error):
        CountryRegistry.resolve("XA", **inputs)


def test_scope_and_category_select_independent_versions(jurisdiction_policies) -> None:
    reference = date(2027, 1, 1)
    south = CountryRegistry.resolve(
        "XA", contract_category="residential", reference_date=reference,
        subdivision="XA-S", locality="central",
    )
    commercial = CountryRegistry.resolve("XA", contract_category="commercial", reference_date=reference)
    assert [p.policy_version for p in south.applied_rental_policies] == ["national", "south"]
    assert south.rental_settings["proration"] == "full_period"
    assert commercial.rental_settings == {"time_zone": "Europe/London"}


def test_local_defaults_cannot_replace_mandatory_country_rules(synthetic_pack_dir) -> None:
    national = _policy(time_zone="UTC")
    local = dict(_policy("local", time_zone="Europe/London"), locality="central")
    synthetic_pack_dir("XA", national, local)
    with pytest.raises(CountryPackValidationError, match="conflicts with a mandatory rental rule"):
        CountryRegistry.resolve(
            "XA", locality="central", contract_category="residential", reference_date=date(2026, 1, 1),
        )


def test_gr_residential_pack_uses_contract_review_reminder() -> None:
    config = CountryRegistry.resolve(
        "GR", contract_category="residential", reference_date=date(2025, 8, 1),
        lease_overrides={"rental_overrides": {"proration": "full_period"}},
    )
    policy, = config.applied_rental_policies
    assert policy.policy_version == "gr-residential-v1"
    assert any("statistics.gr" in source for source in policy.sources)
    assert config.rental_settings["time_zone"] == "Europe/Athens"
    assert config.rental_settings["review"] == {"mode": "reminder", "approval": "explicit"}
    assert config.rental_settings["proration"] == "full_period"
