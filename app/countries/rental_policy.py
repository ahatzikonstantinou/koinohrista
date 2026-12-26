"""Immutable, declarative rental policies with a closed vocabulary of strategies."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit


_OVERRIDE_LEVELS = ("organization", "building", "unit", "lease")
_RULE_FIELDS = {"mode", "default", "allowed", "minimum", "maximum", "override_at"}
_ZONE_KEY = re.compile(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*")
_INDICATOR_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,127}")
_DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_DNS_HOST = re.compile(rf"(?:{_DNS_LABEL}\.)+[a-z][a-z0-9-]{{0,61}}[a-z0-9]")
_INDICATOR_PARSERS = ("json", "csv", "html", "xlsx", "pdf_text")

# Each structured strategy is selected as a whole, including its validated parameters.
_STRATEGIES = {
    "cycle": {"unit": ("month", "week"), "interval": (1, None), "anchor_day": (1, 31)},
    "issue": {"relative_to": ("period_start", "period_end"), "offset_days": (None, None)},
    "due": {"billing_day": (1, 31), "short_month": ("last_day", "reject")},
    "review": {
        "mode": ("proposal", "reminder"),
        "input": ("fixed_amount", "fixed_pct", "index_ratio", "index_change", "published_rate"),
        "approval": ("explicit",),
        "source_series": str,
        "minimum_pct": Decimal,
        "maximum_pct": Decimal,
    },
}
_REQUIRED_PARAMETERS = {
    "cycle": {"unit", "interval", "anchor_day"},
    "issue": {"relative_to", "offset_days"},
    "due": {"billing_day", "short_month"},
    "review": {"mode", "approval"},
}
_CHOICES = {
    "grace_days": (0, None),
    "proration": ("actual_days", "full_period"),
    "beneficiary_rights": ["full_ownership", "usufruct", "bare_ownership"],
    "payment_methods": ["bank_copy", "provider_static_qr", "epc_sct"],
}


@dataclass(frozen=True, slots=True)
class RentalRule:
    """Allowed values and override metadata for one policy setting."""

    mode: str
    default: Any
    allowed: tuple[Any, ...]
    minimum: int | None
    maximum: int | None
    override_at: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RentalPolicy:
    """One version for a category and jurisdiction, with an exclusive end date."""

    policy_version: str
    effective_from: date
    effective_to: date | None
    contract_category: str
    subdivision: str | None
    locality: str | None
    sources: tuple[str, ...]
    rent: Mapping[str, RentalRule]


@dataclass(frozen=True, slots=True)
class PropertyAddressRule:
    subdivision: str | None
    locality: str | None
    city: str | None
    postal_code_prefix: str | None


def parse_property_address_rules(
    raw: Any, policies: tuple[RentalPolicy, ...],
) -> tuple[PropertyAddressRule, ...]:
    """Validate local address hints against jurisdictions declared in the pack."""
    if not isinstance(raw, list):
        raise ValueError("property_address_rules must be an array")
    rules = []
    scopes = {(policy.subdivision, policy.locality) for policy in policies}
    for index, value in enumerate(raw):
        path = f"property_address_rules[{index}]"
        fields = {"subdivision", "locality", "city", "postal_code_prefix"}
        data = _object(value, path, fields=fields)
        subdivision, locality, city, postal_prefix = (
            _value(data[key], str, f"{path}.{key}") if key in data else None
            for key in ("subdivision", "locality", "city", "postal_code_prefix")
        )
        if (subdivision is None and locality is None) or (subdivision, locality) not in scopes:
            raise ValueError(f"{path} references an unknown rental jurisdiction")
        if city is None and postal_prefix is None:
            raise ValueError(f"{path} requires a city or postal_code_prefix")
        if postal_prefix is not None and not postal_prefix.isalnum():
            raise ValueError(f"{path}.postal_code_prefix must contain only letters or digits")
        rules.append(PropertyAddressRule(subdivision, locality, city, postal_prefix))
    return tuple(rules)


def _object(
    raw: Any, path: str, *, fields: set[str], required: tuple[str, ...] | set[str] = (),
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must be an object")
    unknown = raw.keys() - fields
    if unknown:
        raise ValueError(f"{path} has unknown fields: {', '.join(sorted(unknown))}")
    missing = set(required) - raw.keys()
    if missing:
        raise ValueError(f"{path} is missing: {', '.join(sorted(missing))}")
    return raw


def _array(raw: Any, path: str) -> list[Any]:
    if not isinstance(raw, list):
        raise ValueError(f"{path} must be an array")
    return raw


def _distinct(values: tuple, path: str) -> tuple:
    if any(value in values[:index] for index, value in enumerate(values)):
        raise ValueError(f"{path} has duplicate values")
    return values


def _value(raw: Any, spec: Any, path: str) -> Any:
    if spec is str:
        if isinstance(raw, str) and raw and raw == raw.strip():
            return raw
    elif spec is Decimal:
        if type(raw) in (str, int):
            try:
                number = Decimal(raw)
            except InvalidOperation:
                pass
            else:
                if number.is_finite():
                    return number
    elif isinstance(spec, list):
        values = tuple(_value(item, tuple(spec), path) for item in _array(raw, path))
        return _distinct(values, path)
    elif isinstance(spec[0], str):
        if raw in spec:
            return raw
        raise ValueError(f"{path} has an unknown strategy or value: {raw!r}")
    else:
        minimum, maximum = spec
        if type(raw) is int and (minimum is None or raw >= minimum) and (
            maximum is None or raw <= maximum
        ):
            return raw
    raise ValueError(f"{path} has an invalid value: {raw!r}")


def _check_bounds(minimum: int | Decimal | None, maximum: int | Decimal | None, path: str) -> None:
    if minimum is not None and maximum is not None and minimum > maximum:
        raise ValueError(f"{path} has contradictory bounds")


def validate_time_zone_key(raw: Any, path: str = "time_zone") -> str:
    """Validate a portable IANA key before looking up local timezone data."""
    if not isinstance(raw, str) or not _ZONE_KEY.fullmatch(raw):
        raise ValueError(f"{path} must be an IANA time zone key, got {raw!r}")
    return raw


def _calendar(raw: Any, path: str) -> Mapping[str, Any]:
    fields = {"working_weekdays", "holidays", "adjustment"}
    data = _object(raw, path, fields=fields, required=fields)
    weekdays_path = f"{path}.working_weekdays"
    weekdays = _distinct(
        tuple(_value(day, (1, 7), weekdays_path) for day in _array(data["working_weekdays"], weekdays_path)),
        weekdays_path,
    )
    if not weekdays:
        raise ValueError(f"{weekdays_path} must contain at least one ISO weekday")
    holidays_path = f"{path}.holidays"
    holidays = _distinct(
        tuple(_date(day, holidays_path) for day in _array(data["holidays"], holidays_path)),
        holidays_path,
    )
    adjustment = _value(data["adjustment"], ("none", "following", "preceding"), f"{path}.adjustment")
    return MappingProxyType({
        "working_weekdays": tuple(sorted(weekdays)),
        "holidays": tuple(sorted(holidays)),
        "adjustment": adjustment,
    })


def _setting(name: str, raw: Any, path: str) -> Any:
    if name == "time_zone":
        return validate_time_zone_key(raw, path)
    if name == "calendar":
        return _calendar(raw, path)
    if name in _CHOICES:
        return _value(raw, _CHOICES[name], path)
    specs = _STRATEGIES[name]
    payload = _object(raw, path, fields=set(specs), required=_REQUIRED_PARAMETERS[name])
    values = {key: _value(value, specs[key], f"{path}.{key}") for key, value in payload.items()}
    if name == "cycle" and values["unit"] == "week" and values["anchor_day"] > 7:
        raise ValueError(f"{path}.anchor_day must be between 1 and 7 for a weekly cycle")
    if name == "review":
        _check_bounds(values.get("minimum_pct"), values.get("maximum_pct"), path)
        if (
            values.get("input") in ("index_ratio", "index_change", "published_rate")
            and "source_series" not in values
        ):
            raise ValueError(f"{path}.source_series is required for an index-based review")
    return MappingProxyType(values)


def _rule(name: str, raw: Any, path: str) -> RentalRule:
    envelope_fields = _RULE_FIELDS - {"mode"} if name == "review" else _RULE_FIELDS
    if not isinstance(raw, dict) or not raw.keys() & envelope_fields:
        return RentalRule("mandatory", _setting(name, raw, path), (), None, None, ())

    payload = _object(raw, path, fields=_RULE_FIELDS, required=("default",))
    mode = _value(payload.get("mode", "default"), ("default", "restricted", "mandatory"), f"{path}.mode")
    default = _setting(name, payload["default"], f"{path}.default")
    allowed = tuple(
        _setting(name, item, f"{path}.allowed")
        for item in _array(payload.get("allowed", []), f"{path}.allowed")
    )
    _distinct(allowed, f"{path}.allowed")
    if "allowed" in payload and default not in allowed:
        raise ValueError(f"{path}.default must be in allowed")

    levels = tuple(
        _value(level, _OVERRIDE_LEVELS, f"{path}.override_at")
        for level in _array(payload.get("override_at", []), f"{path}.override_at")
    )
    _distinct(levels, f"{path}.override_at")
    if mode == "mandatory" and (levels or len(allowed) > 1):
        raise ValueError(f"{path} is mandatory and cannot offer overrides")
    if mode == "restricted" and not allowed and not payload.keys() & {"minimum", "maximum"}:
        raise ValueError(f"{path} is restricted and requires allowed values or bounds")

    minimum, maximum = (
        _setting(name, payload[bound], f"{path}.{bound}") if bound in payload else None
        for bound in ("minimum", "maximum")
    )
    if minimum is not None or maximum is not None:
        if type(default) is not int:
            raise ValueError(f"{path} only supports bounds on numeric settings")
        _check_bounds(minimum, maximum, path)
        for value in (default, *allowed):
            if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
                raise ValueError(f"{path} has a default or allowed value outside its bounds")
    return RentalRule(mode, default, allowed, minimum, maximum, levels)


def _date(raw: Any, path: str) -> date:
    if isinstance(raw, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            pass
    raise ValueError(f"{path} must be a valid YYYY-MM-DD date")


def _policy(raw: Any, path: str) -> RentalPolicy:
    required = ("policy_version", "effective_from", "contract_category", "rent")
    data = _object(
        raw,
        path,
        fields=set(required) | {"effective_to", "subdivision", "locality", "sources"},
        required=required,
    )
    start = _date(data["effective_from"], f"{path}.effective_from")
    end = None
    if data.get("effective_to") is not None:
        end = _date(data["effective_to"], f"{path}.effective_to")
    if end is not None and end <= start:
        raise ValueError(f"{path}.effective_to must be after effective_from")

    rent = _object(
        data["rent"], f"{path}.rent", fields=_CHOICES.keys() | _STRATEGIES.keys() | {"time_zone", "calendar"},
    )
    if not rent:
        raise ValueError(f"{path}.rent must contain at least one setting")
    subdivision = data.get("subdivision")
    locality = data.get("locality")
    sources = _array(data.get("sources", []), f"{path}.sources")
    return RentalPolicy(
        policy_version=_value(data["policy_version"], str, f"{path}.policy_version"),
        effective_from=start,
        effective_to=end,
        contract_category=_value(data["contract_category"], str, f"{path}.contract_category"),
        subdivision=_value(subdivision, str, f"{path}.subdivision") if subdivision is not None else None,
        locality=_value(locality, str, f"{path}.locality") if locality is not None else None,
        sources=tuple(_value(item, str, f"{path}.sources") for item in sources),
        rent=MappingProxyType({name: _rule(name, value, f"{path}.rent.{name}") for name, value in rent.items()}),
    )


def parse_rental_policies(raw: Any) -> tuple[RentalPolicy, ...]:
    """Parse versions and reject ambiguous effective periods within the same scope."""
    policies = tuple(
        _policy(item, f"rental_policies[{index}]")
        for index, item in enumerate(_array(raw, "rental_policies"))
    )
    by_scope: dict[tuple[str | None, str | None, str], list[RentalPolicy]] = {}
    for policy in policies:
        scope = (policy.subdivision, policy.locality, policy.contract_category)
        by_scope.setdefault(scope, []).append(policy)
    for scope, versions in by_scope.items():
        if len({policy.policy_version for policy in versions}) != len(versions):
            raise ValueError(f"rental_policies has duplicate versions for {scope}")
        ordered = sorted(versions, key=lambda policy: policy.effective_from)
        for previous, current in zip(ordered, ordered[1:]):
            if previous.effective_to is None or current.effective_from < previous.effective_to:
                raise ValueError(f"rental_policies has overlapping effective periods for {scope}")
    return policies


@dataclass(frozen=True, slots=True)
class IndicatorSchedule:
    """Expected publication month relative to the reference month, and polling cadence."""

    publication_month_offset: int
    poll_interval_hours: int
    time_zone: str


@dataclass(frozen=True, slots=True)
class IndicatorDiscovery:
    """A direct document or a literal link label on a monthly publication page."""

    kind: str
    publication_path_template: str | None = None
    link_text: str | None = None


@dataclass(frozen=True, slots=True)
class IndicatorMetric:
    series_code: str
    value_kind: str
    unit: str
    source_field: str


@dataclass(frozen=True, slots=True)
class IndicatorMapping:
    """Literal field identifiers or text markers, interpreted by the selected parser."""

    locale: str
    decimal_separator: str
    reference_period: str
    published_on: str
    application_period: str
    metrics: tuple[IndicatorMetric, ...]


@dataclass(frozen=True, slots=True)
class IndicatorSourceProfile:
    source_code: str
    series_code: str
    official_url: str
    allowed_hosts: tuple[str, ...]
    schedule: IndicatorSchedule
    discovery: IndicatorDiscovery
    format: str
    parser: str
    mapping: IndicatorMapping


def _indicator_code(raw: Any, path: str) -> str:
    value = _value(raw, str, path)
    if not _INDICATOR_CODE.fullmatch(value):
        raise ValueError(f"{path} must be an uppercase identifier")
    return value


def _indicator_url(raw: Any, hosts: tuple[str, ...], path: str) -> str:
    value = _value(raw, str, path)
    if re.search(r"[\s\x00-\x1f\x7f\\#{}]", value):
        raise ValueError(f"{path} contains invalid URL characters")
    url = urlsplit(value)
    if url.scheme != "https" or url.netloc not in hosts:
        raise ValueError(f"{path} requires HTTPS on an exact allowed host")
    return value


def _indicator_path(value: str, path: str) -> None:
    if (
        not re.fullmatch(r"/[A-Za-z0-9_./-]+", value)
        or "//" in value
        or any(segment in {".", ".."} for segment in value.split("/"))
    ):
        raise ValueError(f"{path} requires a literal absolute path on the official host")


def _indicator_discovery(raw: Any, path: str) -> IndicatorDiscovery:
    link_fields = {"publication_path_template", "link_text"}
    data = _object(raw, path, fields={"kind"} | link_fields, required={"kind"})
    kind = _value(data["kind"], ("direct", "monthly_link"), f"{path}.kind")
    if kind == "direct":
        _object(data, path, fields={"kind"})
        return IndicatorDiscovery(kind)

    _object(data, path, fields={"kind"} | link_fields, required=link_fields)
    template = _value(data["publication_path_template"], str, f"{path}.publication_path_template")
    if any(template.count(token) != 1 for token in ("{year}", "{month}")):
        raise ValueError(f"{path}.publication_path_template requires one {{year}} and one {{month}}")
    sample_path = template.replace("{year}", "2025").replace("{month}", "07")
    _indicator_path(sample_path, f"{path}.publication_path_template")
    return IndicatorDiscovery(kind, template, _value(data["link_text"], str, f"{path}.link_text"))


def _indicator_mapping(raw: Any, path: str, series_code: str) -> IndicatorMapping:
    fields = {"locale", "decimal_separator", "reference_period", "published_on", "application_period", "metrics"}
    data = _object(raw, path, fields=fields, required=fields)
    locale = _value(data["locale"], str, f"{path}.locale")
    if not re.fullmatch(r"[a-z]{2,3}(?:-[A-Z]{2})?", locale):
        raise ValueError(f"{path}.locale must be a language or language-region tag")
    metrics = []
    metric_fields = {"series_code", "value_kind", "unit", "source_field"}
    for index, item in enumerate(_array(data["metrics"], f"{path}.metrics")):
        metric_path = f"{path}.metrics[{index}]"
        metric = _object(item, metric_path, fields=metric_fields, required=metric_fields)
        code = _indicator_code(metric["series_code"], f"{metric_path}.series_code")
        kind = _value(metric["value_kind"], ("index_level", "index_change", "published_rate"), f"{metric_path}.value_kind")
        unit = _value(metric["unit"], ("index_points", "percent"), f"{metric_path}.unit")
        if (kind == "index_level") != (unit == "index_points"):
            raise ValueError(f"{metric_path}.unit does not match value_kind")
        metrics.append(IndicatorMetric(code, kind, unit, _value(metric["source_field"], str, f"{metric_path}.source_field")))

    codes = _distinct(tuple(metric.series_code for metric in metrics), f"{path}.metrics series codes")
    _distinct(tuple(metric.source_field for metric in metrics), f"{path}.metrics source fields")
    if series_code not in codes:
        raise ValueError(f"{path}.metrics must map the profile series {series_code}")
    return IndicatorMapping(
        locale=locale,
        decimal_separator=_value(data["decimal_separator"], (".", ","), f"{path}.decimal_separator"),
        reference_period=_value(data["reference_period"], str, f"{path}.reference_period"),
        published_on=_value(data["published_on"], str, f"{path}.published_on"),
        application_period=_value(data["application_period"], str, f"{path}.application_period"),
        metrics=tuple(metrics),
    )


def _indicator_profile(raw: Any, path: str) -> IndicatorSourceProfile:
    fields = {"source_code", "series_code", "official_url", "allowed_hosts", "schedule", "discovery", "format", "parser", "mapping"}
    data = _object(raw, path, fields=fields, required=fields)
    source_code = _indicator_code(data["source_code"], f"{path}.source_code")
    series_code = _indicator_code(data["series_code"], f"{path}.series_code")
    hosts = _distinct(
        tuple(_value(host, str, f"{path}.allowed_hosts") for host in _array(data["allowed_hosts"], f"{path}.allowed_hosts")),
        f"{path}.allowed_hosts",
    )
    if not hosts or any(len(host) > 253 or not _DNS_HOST.fullmatch(host) for host in hosts):
        raise ValueError(f"{path}.allowed_hosts requires exact lowercase DNS host names")

    schedule_fields = {"publication_month_offset", "poll_interval_hours", "time_zone"}
    schedule = _object(data["schedule"], f"{path}.schedule", fields=schedule_fields, required=schedule_fields)
    document_format = _value(data["format"], ("json", "csv", "html", "xlsx", "pdf"), f"{path}.format")
    parser = _value(data["parser"], _INDICATOR_PARSERS, f"{path}.parser")
    if parser != {"pdf": "pdf_text"}.get(document_format, document_format):
        raise ValueError(f"{path}.parser is incompatible with format")

    return IndicatorSourceProfile(
        source_code=source_code,
        series_code=series_code,
        official_url=_indicator_url(data["official_url"], hosts, f"{path}.official_url"),
        allowed_hosts=hosts,
        schedule=IndicatorSchedule(
            publication_month_offset=_value(schedule["publication_month_offset"], (0, 12), f"{path}.schedule.publication_month_offset"),
            poll_interval_hours=_value(schedule["poll_interval_hours"], (1, None), f"{path}.schedule.poll_interval_hours"),
            time_zone=validate_time_zone_key(schedule["time_zone"], f"{path}.schedule.time_zone"),
        ),
        discovery=_indicator_discovery(data["discovery"], f"{path}.discovery"),
        format=document_format,
        parser=parser,
        mapping=_indicator_mapping(data["mapping"], f"{path}.mapping", series_code),
    )


def parse_indicator_source_profiles(raw: Any) -> tuple[IndicatorSourceProfile, ...]:
    """Validate public source metadata without network or local timezone lookups."""
    path = "indicator_source_profiles"
    profiles = tuple(
        _indicator_profile(item, f"{path}[{index}]")
        for index, item in enumerate(_array(raw, path))
    )
    _distinct(tuple(metric.series_code for profile in profiles for metric in profile.mapping.metrics), f"{path} series codes")
    return profiles
