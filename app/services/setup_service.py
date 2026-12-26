"""Pure hexagonal service for First-Run Setup, Self-Registration Guard, and Grace Period grants.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta

from app.domain.iam import (
    IamAuditLogRecord,
    IamOrganizationRecord,
    IamUserRecord,
    IamUserRoleRecord,
)
from app.iam._auth_helpers import (
    DEFAULT_ARGON2_MEMORY_COST,
    DEFAULT_ARGON2_PARALLELISM,
    DEFAULT_ARGON2_TIME_COST,
    TEST_ARGON2_MEMORY_COST,
    TEST_ARGON2_PARALLELISM,
    TEST_ARGON2_TIME_COST,
    Argon2PasswordService,
    ensure_utc,
    utcnow,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.subscription_guard import DeploymentMode, get_deployment_mode
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.services._setup_helpers import (
    DEFAULT_TRIAL_DAYS,
    MAX_GRACE_DAYS,
    MIN_PASSWORD_LENGTH,
    GrantGraceResult,
    PropertyCountryOptions,
    SelfRegistrationDisabledError,
    SetupAlreadyCompletedError,
    SetupConflictError,
    SetupError,
    SetupNotFoundError,
    SetupResult,
    SetupValidationError,
    _validate_country,
    _validate_currency,
    _validate_email,
    _validate_org_name,
    _validate_password,
    _validate_property_jurisdiction,
    _validate_ui_language,
    _validate_uuid,
    get_self_registration_enabled,
    list_property_jurisdiction_options,
)


class FirstRunSetupService:
    """Hexagonal service for race-safe First-Run Setup, self-registration, and grace grants."""

    def __init__(
        self,
        iam_repo: IAMRepositoryPort,
        *,
        password_service: Argon2PasswordService | None = None,
        argon2_time_cost: int = DEFAULT_ARGON2_TIME_COST,
        argon2_memory_cost: int = DEFAULT_ARGON2_MEMORY_COST,
        argon2_parallelism: int = DEFAULT_ARGON2_PARALLELISM,
        deployment_mode: str | None = None,
        self_registration_enabled: bool | None = None,
        default_trial_days: int = DEFAULT_TRIAL_DAYS,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        if default_trial_days < 1:
            raise ValueError("default_trial_days must be positive")
        if deployment_mode is not None:
            get_deployment_mode(deployment_mode)
        self._iam_repo = iam_repo
        self._passwords = password_service or Argon2PasswordService(
            time_cost=argon2_time_cost,
            memory_cost=argon2_memory_cost,
            parallelism=argon2_parallelism,
        )
        self._explicit_deployment_mode = deployment_mode
        self._explicit_self_reg = self_registration_enabled
        self._default_trial_days = default_trial_days
        self._now_fn = now_fn or utcnow

    @classmethod
    def for_testing(
        cls,
        iam_repo: IAMRepositoryPort,
        *,
        deployment_mode: str | None = None,
        self_registration_enabled: bool | None = None,
        default_trial_days: int = DEFAULT_TRIAL_DAYS,
        now_fn: Callable[[], datetime] | None = None,
    ) -> FirstRunSetupService:
        """Create a setup service using lightweight Argon2id parameters for fast tests."""
        return cls(
            iam_repo,
            argon2_time_cost=TEST_ARGON2_TIME_COST,
            argon2_memory_cost=TEST_ARGON2_MEMORY_COST,
            argon2_parallelism=TEST_ARGON2_PARALLELISM,
            deployment_mode=deployment_mode,
            self_registration_enabled=self_registration_enabled,
            default_trial_days=default_trial_days,
            now_fn=now_fn,
        )

    @property
    def deployment_mode(self) -> DeploymentMode:
        return get_deployment_mode(self._explicit_deployment_mode)

    def is_setup_required(self) -> bool:
        """Return True only when zero users exist in the database."""
        return self._iam_repo.count_users() == 0

    def is_self_registration_enabled(self) -> bool:
        """Return whether self-service organization registration is currently enabled."""
        if self._explicit_self_reg is not None:
            return self._explicit_self_reg
        return get_self_registration_enabled(deployment_mode=self.deployment_mode)

    def get_property_jurisdiction_options(self) -> list[PropertyCountryOptions]:
        """Return the active public choices for organization creation."""
        return list_property_jurisdiction_options(ensure_utc(self._now_fn()).date())

    def complete_first_run_setup(
        self,
        org_name: str,
        email: str,
        password: str,
        enable_dual_role: bool = True,
        ui_language: str = "el",
        *,
        locale_country_code: str = "GR",
        reporting_currency: str = "EUR",
        tax_residence_country: str = "GR",
        property_country_code: str | None = None,
        property_subdivision: str | None = None,
        property_time_zone: str | None = None,
        ip_address: str | None = None,
        as_of: datetime | None = None,
    ) -> SetupResult:
        """Bootstrap the first organization and platform-admin account when ``iam_users == 0``."""
        if self._iam_repo.count_users() > 0:
            raise SetupAlreadyCompletedError("Initial setup has already been completed.")

        clean_org_name = _validate_org_name(org_name)
        clean_email = _validate_email(email)
        clean_password = _validate_password(password)
        clean_lang = _validate_ui_language(ui_language)
        clean_country = _validate_country(locale_country_code, field_name="locale_country_code")
        clean_currency = _validate_currency(reporting_currency)
        clean_tax_country = _validate_country(tax_residence_country, field_name="tax_residence_country")
        jurisdiction = _validate_property_jurisdiction(
            property_country_code, property_subdivision, property_time_zone,
            ensure_utc(as_of or self._now_fn()).date(),
        )

        mode = self.deployment_mode
        org = self._iam_repo.create_organization(
            IamOrganizationRecord(
                name=clean_org_name,
                subscription_tier="self_hosted" if mode == "self_hosted" else "free",
                is_active=True,
                subscription_status="active",
                **jurisdiction,
            )
        )
        assert org.id is not None

        password_hash = self._passwords.hash_password(clean_password)
        user = self._iam_repo.create_user(
            IamUserRecord(
                email=clean_email,
                password_hash=password_hash,
                locale_country_code=clean_country,
                ui_language=clean_lang,
                reporting_currency=clean_currency,
                tax_residence_country=clean_tax_country,
                is_active=True,
                is_platform_admin=True,
            )
        )
        assert user.id is not None

        if self._iam_repo.count_users() != 1:
            raise SetupAlreadyCompletedError("Initial setup has already been completed.")

        roles = self._grant_initial_roles(
            organization_id=org.id,
            user_id=user.id,
            enable_dual_role=bool(enable_dual_role),
        )
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org.id,
                actor_user_id=user.id,
                ip_address=ip_address,
                action="first_run_setup_completed",
                entity_type="organization",
                entity_uuid=org.public_uuid,
                new_value_json={
                    "organization_uuid": org.public_uuid,
                    "organization_name": org.name,
                    "admin_user_uuid": user.public_uuid,
                    "admin_email": user.email,
                    "is_platform_admin": True,
                    "enable_dual_role": bool(enable_dual_role),
                    "roles": [r.role for r in roles],
                    "deployment_mode": mode,
                    **jurisdiction,
                },
            )
        )
        return SetupResult(
            organization=org,
            user=user,
            roles=roles,
            deployment_mode=mode,
        )

    def register_self_service_org(
        self,
        org_name: str,
        email: str,
        password: str,
        enable_dual_role: bool = True,
        ui_language: str = "el",
        *,
        locale_country_code: str = "GR",
        reporting_currency: str = "EUR",
        tax_residence_country: str = "GR",
        property_country_code: str | None = None,
        property_subdivision: str | None = None,
        property_time_zone: str | None = None,
        ip_address: str | None = None,
        as_of: datetime | None = None,
    ) -> SetupResult:
        """Create an isolated organization and non-platform-admin owner when self-registration is enabled."""
        if not self.is_self_registration_enabled():
            raise SelfRegistrationDisabledError("Self-registration is disabled.")

        clean_org_name = _validate_org_name(org_name)
        clean_email = _validate_email(email)
        clean_password = _validate_password(password)
        clean_lang = _validate_ui_language(ui_language)
        clean_country = _validate_country(locale_country_code, field_name="locale_country_code")
        clean_currency = _validate_currency(reporting_currency)
        clean_tax_country = _validate_country(tax_residence_country, field_name="tax_residence_country")

        if self._iam_repo.get_user_by_email(clean_email) is not None:
            raise SetupConflictError(
                "An account with this email already exists.",
                error_key="errors.email_already_exists",
            )

        now = ensure_utc(as_of or self._now_fn())
        jurisdiction = _validate_property_jurisdiction(
            property_country_code, property_subdivision, property_time_zone, now.date(),
        )
        mode = self.deployment_mode
        is_saas = mode == "saas"
        trial_ends_at = now + timedelta(days=self._default_trial_days) if is_saas else None

        org = self._iam_repo.create_organization(
            IamOrganizationRecord(
                name=clean_org_name,
                subscription_tier="trial" if is_saas else "self_hosted",
                is_active=True,
                subscription_status="trialing" if is_saas else "active",
                trial_ends_at=trial_ends_at,
                **jurisdiction,
            )
        )
        assert org.id is not None

        password_hash = self._passwords.hash_password(clean_password)
        user = self._iam_repo.create_user(
            IamUserRecord(
                email=clean_email,
                password_hash=password_hash,
                locale_country_code=clean_country,
                ui_language=clean_lang,
                reporting_currency=clean_currency,
                tax_residence_country=clean_tax_country,
                is_active=True,
                is_platform_admin=False,
            )
        )
        assert user.id is not None

        roles = self._grant_initial_roles(
            organization_id=org.id,
            user_id=user.id,
            enable_dual_role=bool(enable_dual_role),
        )
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org.id,
                actor_user_id=user.id,
                ip_address=ip_address,
                action="self_service_org_registered",
                entity_type="organization",
                entity_uuid=org.public_uuid,
                new_value_json={
                    "organization_uuid": org.public_uuid,
                    "organization_name": org.name,
                    "user_uuid": user.public_uuid,
                    "email": user.email,
                    "is_platform_admin": False,
                    "enable_dual_role": bool(enable_dual_role),
                    "roles": [r.role for r in roles],
                    "subscription_status": org.subscription_status,
                    "trial_ends_at": trial_ends_at.isoformat() if trial_ends_at else None,
                    "deployment_mode": mode,
                    **jurisdiction,
                },
            )
        )
        return SetupResult(
            organization=org,
            user=user,
            roles=roles,
            deployment_mode=mode,
        )

    def grant_grace_period(
        self,
        organization_uuid: str,
        days: int,
        reason: str,
        actor: ActorContext | None = None,
        via_cli: bool = False,
        *,
        as_of: datetime | None = None,
        ip_address: str | None = None,
    ) -> GrantGraceResult:
        """Grant a temporary ``grace`` period to an organization (platform admin or CLI only)."""
        acting_user: IamUserRecord | None = None
        if not via_cli:
            if actor is None or actor.is_magic_link or not actor.user_uuid:
                raise SiloAccessDeniedError("Platform admin privileges required.")
            acting_user = self._iam_repo.get_user_by_uuid(actor.user_uuid)
            if (
                acting_user is None
                or acting_user.id is None
                or not acting_user.is_active
                or not acting_user.is_platform_admin
            ):
                raise SiloAccessDeniedError("Platform admin privileges required.")

        if isinstance(days, bool) or not isinstance(days, int) or days < 1 or days > MAX_GRACE_DAYS:
            raise SetupValidationError(f"Grace period days must be an integer between 1 and {MAX_GRACE_DAYS}.")
        if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 500:
            raise SetupValidationError("Grace period reason must be between 1 and 500 characters.")
        clean_reason = reason.strip()

        clean_org_uuid = _validate_uuid(organization_uuid)
        org = self._iam_repo.get_organization_by_uuid(clean_org_uuid)
        if org is None or org.id is None:
            raise SetupNotFoundError("Organization not found.")

        now = ensure_utc(as_of or self._now_fn())
        grace_ends_at = now + timedelta(days=days)
        previous_status = org.subscription_status
        previous_grace_iso = org.grace_ends_at.isoformat() if org.grace_ends_at else None

        updated_org = self._iam_repo.update_organization(
            replace(
                org,
                subscription_status="grace",
                grace_ends_at=grace_ends_at,
            )
        )
        if updated_org is None:
            raise SetupNotFoundError("Organization not found.")

        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org.id,
                actor_user_id=acting_user.id if acting_user is not None else None,
                ip_address=ip_address,
                action="subscription_grace_granted",
                entity_type="organization",
                entity_uuid=org.public_uuid,
                old_value_json={
                    "subscription_status": previous_status,
                    "grace_ends_at": previous_grace_iso,
                },
                new_value_json={
                    "subscription_status": "grace",
                    "grace_ends_at": grace_ends_at.isoformat(),
                    "days": days,
                    "reason": clean_reason,
                    "via_cli": bool(via_cli),
                },
            )
        )
        return GrantGraceResult(
            organization=updated_org,
            previous_status=previous_status,
            grace_ends_at=grace_ends_at,
            days=days,
            reason=clean_reason,
        )

    def _grant_initial_roles(
        self,
        *,
        organization_id: int,
        user_id: int,
        enable_dual_role: bool,
    ) -> tuple[IamUserRoleRecord, ...]:
        role_names: tuple[str, ...] = (
            ("org_admin", "building_admin", "unit_owner")
            if enable_dual_role
            else ("org_admin",)
        )
        granted: list[IamUserRoleRecord] = []
        for role_name in role_names:
            granted.append(
                self._iam_repo.grant_user_role(
                    IamUserRoleRecord(
                        organization_id=organization_id,
                        user_id=user_id,
                        scope_type="organization",
                        scope_id=None,
                        role=role_name,
                        is_read_only=False,
                        granted_by_user_id=user_id,
                    )
                )
            )
        return tuple(granted)
