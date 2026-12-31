"""Decoupled Identity & Access Management (IAM) package."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.iam.break_glass import ALLOWED_DELEGATION_TRANSITIONS, BreakGlassService
from app.iam.interfaces import (
    MANAGEMENT_ROLE_PRIORITY,
    MANAGEMENT_ROLES,
    PORTAL_ROLES,
    ActorContext,
    AuthenticationError,
    BaseAuthProvider,
    EmergencyDelegationError,
    InvalidCredentialsError,
    InvalidTokenError,
    IssuedMagicLink,
    IssuedSession,
    SiloAccessDeniedError,
    validate_active_roles_combination,
)
from app.iam.local_provider import LocalBuiltInAuthProvider
from app.iam.magic_links import MagicLinkService
from app.iam.policy_engine import (
    AccessMode,
    DataSilo,
    InsuranceScopeTarget,
    PolicyDecision,
    PolicyTarget,
    SiloPolicyEngine,
    resolve_insurance_silo,
)
from app.iam.subscription_guard import (
    DEFAULT_DEPLOYMENT_MODE,
    SubscriptionPolicyGuard,
    SubscriptionRequiredError,
    check_resource_quota,
    check_write_access,
    get_deployment_mode,
)

if TYPE_CHECKING:
    from app.iam.dependencies import (
        DEFAULT_AUTH_PROVIDER,
        MAGIC_LINK_HEADER_NAME,
        SESSION_COOKIE_NAME,
        get_auth_provider,
        get_building_repository,
        get_current_actor,
        get_iam_repository,
        get_silo_policy_engine,
        require_insurance_silo_access,
        require_silo_access,
    )

__all__ = [
    "ALLOWED_DELEGATION_TRANSITIONS",
    "AccessMode",
    "ActorContext",
    "AuthenticationError",
    "BaseAuthProvider",
    "BreakGlassService",
    "DEFAULT_AUTH_PROVIDER",
    "DEFAULT_DEPLOYMENT_MODE",
    "DataSilo",
    "EmergencyDelegationError",
    "InsuranceScopeTarget",
    "InvalidCredentialsError",
    "InvalidTokenError",
    "IssuedMagicLink",
    "IssuedSession",
    "LocalBuiltInAuthProvider",
    "MAGIC_LINK_HEADER_NAME",
    "MANAGEMENT_ROLE_PRIORITY",
    "MANAGEMENT_ROLES",
    "MagicLinkService",
    "PORTAL_ROLES",
    "PolicyDecision",
    "PolicyTarget",
    "SESSION_COOKIE_NAME",
    "SiloAccessDeniedError",
    "SiloPolicyEngine",
    "SubscriptionPolicyGuard",
    "SubscriptionRequiredError",
    "check_resource_quota",
    "check_write_access",
    "get_auth_provider",
    "get_building_repository",
    "get_current_actor",
    "get_deployment_mode",
    "get_iam_repository",
    "get_silo_policy_engine",
    "require_insurance_silo_access",
    "require_silo_access",
    "resolve_insurance_silo",
    "validate_active_roles_combination",
]

_DEPENDENCY_EXPORTS = frozenset(
    {
        "DEFAULT_AUTH_PROVIDER",
        "MAGIC_LINK_HEADER_NAME",
        "SESSION_COOKIE_NAME",
        "get_auth_provider",
        "get_building_repository",
        "get_current_actor",
        "get_iam_repository",
        "get_silo_policy_engine",
        "require_insurance_silo_access",
        "require_silo_access",
    }
)


def __getattr__(name: str) -> Any:
    """Lazily expose FastAPI dependencies so importing ``app.iam`` stays framework-free."""
    if name in _DEPENDENCY_EXPORTS:
        from app.iam import dependencies

        return getattr(dependencies, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
