"""Unit and AST purity tests for ``app.iam.subscription_guard``."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.domain.iam import IamOrganizationRecord
from app.iam import (
    DEFAULT_DEPLOYMENT_MODE,
    SubscriptionPolicyGuard,
    SubscriptionRequiredError,
    check_resource_quota,
    check_write_access,
    get_deployment_mode,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
GUARD_PATH = PROJECT_ROOT / "app" / "iam" / "subscription_guard.py"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette")
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


def _org(
    *,
    status: str = "active",
    is_active: bool = True,
    trial_ends_at: datetime | None = None,
    grace_ends_at: datetime | None = None,
    current_period_ends_at: datetime | None = None,
    max_buildings: int | None = None,
    max_units: int | None = None,
) -> IamOrganizationRecord:
    return IamOrganizationRecord(
        id=1,
        name="Test Org",
        is_active=is_active,
        subscription_status=status,
        trial_ends_at=trial_ends_at,
        grace_ends_at=grace_ends_at,
        current_period_ends_at=current_period_ends_at,
        max_buildings=max_buildings,
        max_units=max_units,
    )


def test_subscription_guard_ast_purity() -> None:
    tree = ast.parse(GUARD_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(FORBIDDEN_PREFIXES)
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(FORBIDDEN_PREFIXES)


def test_get_deployment_mode_defaults_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEPLOYMENT_MODE", raising=False)
    assert DEFAULT_DEPLOYMENT_MODE == "self_hosted"
    assert get_deployment_mode() == "self_hosted"

    monkeypatch.setenv("DEPLOYMENT_MODE", "  SAAS ")
    assert get_deployment_mode() == "saas"

    monkeypatch.setenv("DEPLOYMENT_MODE", "enterprise")
    with pytest.raises(ValueError, match="Unsupported DEPLOYMENT_MODE"):
        get_deployment_mode()


def test_self_hosted_mode_is_pure_no_op(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEPLOYMENT_MODE", raising=False)
    guard = SubscriptionPolicyGuard(now_fn=lambda: NOW)
    assert guard.deployment_mode == "self_hosted"
    assert guard.is_saas is False

    for org in (
        _org(status="active"),
        _org(status="expired", max_buildings=1, max_units=1),
        _org(status="suspended", is_active=False),
        _org(status="trialing", trial_ends_at=NOW - timedelta(days=30)),
        _org(status="grace", grace_ends_at=NOW - timedelta(days=1)),
    ):
        guard.check_write_access(org, as_of=NOW)
        guard.check_ocr_access(org, as_of=NOW)
        guard.check_resource_quota(org, kind="building", current_count=100, as_of=NOW)
        guard.check_resource_quota(org, kind="unit", current_count=500, as_of=NOW)

    check_write_access(_org(status="expired"), as_of=NOW)
    check_resource_quota(_org(status="suspended", max_buildings=0), kind="building", current_count=10, as_of=NOW)


def test_saas_mode_allows_active_trialing_grace_and_blocks_expired_suspended_with_402() -> None:
    guard = SubscriptionPolicyGuard(deployment_mode="saas", now_fn=lambda: NOW)
    assert guard.is_saas is True

    # Allowed states
    guard.check_write_access(_org(status="active"), as_of=NOW)
    guard.check_write_access(_org(status="active", current_period_ends_at=NOW + timedelta(days=5)), as_of=NOW)
    guard.check_write_access(_org(status="trialing", trial_ends_at=NOW + timedelta(days=10)), as_of=NOW)
    guard.check_write_access(_org(status="grace", grace_ends_at=NOW + timedelta(days=3)), as_of=NOW)
    # Expired period rescued by active grace_ends_at
    guard.check_write_access(
        _org(
            status="active",
            current_period_ends_at=NOW - timedelta(days=1),
            grace_ends_at=NOW + timedelta(days=2),
        ),
        as_of=NOW,
    )

    # Blocked states -> HTTP 402
    blocked_cases = [
        (_org(status="expired"), "expired"),
        (_org(status="suspended"), "suspended"),
        (_org(status="active", is_active=False), "suspended"),
        (_org(status="trialing", trial_ends_at=NOW), "expired"),
        (_org(status="trialing", trial_ends_at=NOW - timedelta(seconds=1)), "expired"),
        (_org(status="grace", grace_ends_at=NOW), "expired"),
        (_org(status="active", current_period_ends_at=NOW - timedelta(hours=1)), "expired"),
    ]
    for org, expected_reason in blocked_cases:
        with pytest.raises(SubscriptionRequiredError) as exc_info:
            guard.check_write_access(org, as_of=NOW)
        assert exc_info.value.http_status == 402
        assert exc_info.value.reason == expected_reason

        with pytest.raises(SubscriptionRequiredError) as ocr_exc:
            guard.check_ocr_access(org, as_of=NOW)
        assert ocr_exc.value.http_status == 402


def test_saas_mode_resource_quotas() -> None:
    guard = SubscriptionPolicyGuard(deployment_mode="saas", now_fn=lambda: NOW)

    unlimited = _org(status="active", max_buildings=None, max_units=None)
    guard.check_resource_quota(unlimited, kind="building", current_count=50, as_of=NOW)
    guard.check_resource_quota(unlimited, kind="unit", current_count=500, as_of=NOW)

    capped = _org(status="trialing", trial_ends_at=NOW + timedelta(days=7), max_buildings=2, max_units=10)
    guard.check_resource_quota(capped, kind="building", current_count=1, as_of=NOW)
    guard.check_resource_quota(capped, kind="unit", current_count=9, as_of=NOW)

    with pytest.raises(SubscriptionRequiredError) as bld_exc:
        guard.check_resource_quota(capped, kind="building", current_count=2, as_of=NOW)
    assert bld_exc.value.http_status == 402
    assert bld_exc.value.reason == "building_quota_exceeded"

    with pytest.raises(SubscriptionRequiredError) as unit_exc:
        guard.check_resource_quota(capped, kind="unit", current_count=10, as_of=NOW)
    assert unit_exc.value.http_status == 402
    assert unit_exc.value.reason == "unit_quota_exceeded"

    # Bulk increment check
    with pytest.raises(SubscriptionRequiredError):
        guard.check_resource_quota(capped, kind="unit", current_count=8, increment=3, as_of=NOW)

    # Expired org is rejected with 402 even when below quota
    expired_org = _org(status="expired", max_buildings=10, max_units=100)
    with pytest.raises(SubscriptionRequiredError) as exp_exc:
        guard.check_resource_quota(expired_org, kind="building", current_count=0, as_of=NOW)
    assert exp_exc.value.http_status == 402
    assert exp_exc.value.reason == "expired"
