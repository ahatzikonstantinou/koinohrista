"""Pure SubscriptionPolicyGuard enforcing self-hosted no-op vs SaaS HTTP 402 & resource quotas.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime
from typing import Literal

from app.domain.iam import IamOrganizationRecord
from app.iam._auth_helpers import ensure_utc, utcnow

DeploymentMode = Literal["self_hosted", "saas"]
ResourceKind = Literal["building", "unit"]

DEFAULT_DEPLOYMENT_MODE: DeploymentMode = "self_hosted"
_ALLOWED_SAAS_WRITE_STATUSES: frozenset[str] = frozenset({"active", "trialing", "grace"})


class SubscriptionRequiredError(Exception):
    """Raised in SaaS mode when an organization's subscription or quota blocks an operation (HTTP 402)."""

    http_status: int = 402
    error_key: str = "errors.subscription_required"

    def __init__(
        self,
        message: str,
        *,
        reason: str = "subscription_required",
        error_key: str | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        if error_key is not None:
            self.error_key = error_key


def get_deployment_mode(env_value: str | None = None) -> DeploymentMode:
    """Resolve ``DEPLOYMENT_MODE`` (``self_hosted`` or ``saas``; defaults to ``self_hosted``)."""
    raw = os.getenv("DEPLOYMENT_MODE") if env_value is None else env_value
    normalized = (raw or DEFAULT_DEPLOYMENT_MODE).strip().lower()
    if not normalized:
        return DEFAULT_DEPLOYMENT_MODE
    if normalized == "self_hosted":
        return "self_hosted"
    if normalized == "saas":
        return "saas"
    raise ValueError(f"Unsupported DEPLOYMENT_MODE: {raw!r}")


class SubscriptionPolicyGuard:
    """Enforces subscription status and resource quotas in SaaS mode (pure no-op in self_hosted)."""

    def __init__(
        self,
        *,
        deployment_mode: str | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.deployment_mode: DeploymentMode = get_deployment_mode(deployment_mode)
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utcnow

    @property
    def is_saas(self) -> bool:
        return self.deployment_mode == "saas"

    def _now(self) -> datetime:
        return ensure_utc(self._now_fn())

    def effective_status(
        self,
        org: IamOrganizationRecord,
        *,
        as_of: datetime | None = None,
    ) -> str:
        """Compute effective subscription status taking expiration timestamps into account."""
        if not org.is_active:
            return "suspended"
        now = ensure_utc(as_of) if as_of is not None else self._now()
        status = (org.subscription_status or "").strip().lower()

        if status == "suspended":
            return "suspended"
        if status == "expired":
            return "expired"
        if status == "trialing":
            if org.trial_ends_at is not None and ensure_utc(org.trial_ends_at) <= now:
                return "expired"
            return "trialing"
        if status == "grace":
            if org.grace_ends_at is not None and ensure_utc(org.grace_ends_at) <= now:
                return "expired"
            return "grace"
        if status == "active":
            if org.current_period_ends_at is not None and ensure_utc(org.current_period_ends_at) <= now:
                if org.grace_ends_at is not None and ensure_utc(org.grace_ends_at) > now:
                    return "grace"
                return "expired"
            return "active"
        return "expired"

    def check_write_access(
        self,
        org: IamOrganizationRecord,
        *,
        as_of: datetime | None = None,
    ) -> None:
        """Allow all in ``self_hosted``; in ``saas`` require active/trialing/grace else raise HTTP 402."""
        if self.deployment_mode == "self_hosted":
            return
        eff = self.effective_status(org, as_of=as_of)
        if eff in _ALLOWED_SAAS_WRITE_STATUSES:
            return
        if eff == "suspended":
            raise SubscriptionRequiredError(
                "Organization subscription is suspended.",
                reason="suspended",
                error_key="errors.subscription_suspended",
            )
        raise SubscriptionRequiredError(
            "Organization subscription has expired. Read-only and export remain available.",
            reason="expired",
            error_key="errors.subscription_expired",
        )

    def check_ocr_access(
        self,
        org: IamOrganizationRecord,
        *,
        as_of: datetime | None = None,
    ) -> None:
        """Enforce SaaS subscription state before invoking bill ingestion / AI OCR."""
        self.check_write_access(org, as_of=as_of)

    def check_resource_quota(
        self,
        org: IamOrganizationRecord,
        *,
        kind: ResourceKind,
        current_count: int,
        increment: int = 1,
        as_of: datetime | None = None,
    ) -> None:
        """Allow all in ``self_hosted``; in ``saas`` check subscription status and ``max_buildings``/``max_units``."""
        if self.deployment_mode == "self_hosted":
            return
        self.check_write_access(org, as_of=as_of)

        if kind not in ("building", "unit"):
            raise ValueError(f"Unsupported resource kind: {kind!r}")
        if isinstance(current_count, bool) or current_count < 0:
            raise ValueError(f"current_count must be a non-negative integer, got {current_count!r}")
        if isinstance(increment, bool) or increment < 1:
            raise ValueError(f"increment must be a positive integer, got {increment!r}")

        limit = org.max_buildings if kind == "building" else org.max_units
        if limit is not None and (current_count + increment) > limit:
            raise SubscriptionRequiredError(
                f"Organization {kind} quota ({limit}) exceeded.",
                reason=f"{kind}_quota_exceeded",
                error_key="errors.subscription_quota_exceeded",
            )


def check_write_access(
    org: IamOrganizationRecord,
    *,
    as_of: datetime | None = None,
    deployment_mode: str | None = None,
) -> None:
    """Convenience wrapper around ``SubscriptionPolicyGuard.check_write_access``."""
    SubscriptionPolicyGuard(deployment_mode=deployment_mode).check_write_access(org, as_of=as_of)


def check_resource_quota(
    org: IamOrganizationRecord,
    *,
    kind: ResourceKind,
    current_count: int,
    increment: int = 1,
    as_of: datetime | None = None,
    deployment_mode: str | None = None,
) -> None:
    """Convenience wrapper around ``SubscriptionPolicyGuard.check_resource_quota``."""
    SubscriptionPolicyGuard(deployment_mode=deployment_mode).check_resource_quota(
        org,
        kind=kind,
        current_count=current_count,
        increment=increment,
        as_of=as_of,
    )
