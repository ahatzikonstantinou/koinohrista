"""Pure platform organization CRUD, initial-admin, and self-recovery service."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from app.domain.iam import IamAuditLogRecord, IamOrganizationRecord, IamUserRecord, IamUserRoleRecord
from app.iam._auth_helpers import (
    TEST_ARGON2_MEMORY_COST,
    TEST_ARGON2_PARALLELISM,
    TEST_ARGON2_TIME_COST,
    Argon2PasswordService,
    ensure_utc,
    utcnow,
)
from app.iam.crypto import FieldCryptoService
from app.iam.interfaces import ActorContext
from app.iam.magic_links import MagicLinkService
from app.iam.subscription_guard import DeploymentMode, get_deployment_mode
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.services._platform_org_helpers import (
    PlatformOrgCreateResult,
    PlatformOrgDeleteResult,
    PlatformOrgGrantSelfAdminResult,
    PlatformOrgNotFoundError,
    PlatformOrgReactivateResult,
    PlatformOrgValidationError,
    PlatformOrgView,
    normalize_uuid,
    validate_email,
    validate_multi_country,
    validate_optional_limit,
    validate_org_name,
    validate_property_defaults,
    validate_subscription_status,
    validate_subscription_tier,
)
from app.services._platform_org_lifecycle import (
    delete_organization as delete_org_lifecycle,
    grant_self_admin as grant_self_admin_lifecycle,
    reactivate_organization as reactivate_org_lifecycle,
)

_UNSET = object()


class PlatformOrgService:
    """Manage organizations only for persisted platform administrators."""

    def __init__(
        self,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        *,
        crypto_service: FieldCryptoService | None = None,
        password_service: Argon2PasswordService | None = None,
        deployment_mode: str | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        if deployment_mode is not None:
            get_deployment_mode(deployment_mode)
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._crypto = crypto_service
        self._passwords = password_service or Argon2PasswordService()
        self._explicit_deployment_mode = deployment_mode
        self._now_fn = now_fn or utcnow

    @classmethod
    def for_testing(
        cls,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        *,
        crypto_service: FieldCryptoService | None = None,
        deployment_mode: str | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> PlatformOrgService:
        return cls(
            iam_repo,
            building_repo,
            crypto_service=crypto_service,
            password_service=Argon2PasswordService(
                time_cost=TEST_ARGON2_TIME_COST,
                memory_cost=TEST_ARGON2_MEMORY_COST,
                parallelism=TEST_ARGON2_PARALLELISM,
            ),
            deployment_mode=deployment_mode,
            now_fn=now_fn,
        )

    @property
    def deployment_mode(self) -> DeploymentMode:
        return get_deployment_mode(self._explicit_deployment_mode)

    def _now(self, as_of: datetime | None = None) -> datetime:
        return ensure_utc(as_of or self._now_fn())

    def _require_platform_actor(self, actor: ActorContext | IamUserRecord) -> IamUserRecord:
        if isinstance(actor, IamUserRecord):
            user = self._iam_repo.get_user_by_uuid(actor.public_uuid)
        else:
            user_uuid = getattr(actor, "user_uuid", None)
            user = self._iam_repo.get_user_by_uuid(user_uuid) if isinstance(user_uuid, str) else None
        if user is None or user.id is None or user.is_platform_admin is not True:
            raise PlatformOrgNotFoundError("Organization not found.")
        return user

    def _require_org(self, organization_uuid: str) -> IamOrganizationRecord:
        org = self._iam_repo.get_organization_by_uuid(normalize_uuid(organization_uuid))
        if org is None or org.id is None or not org.is_active:
            raise PlatformOrgNotFoundError("Organization not found.")
        return org

    def _audit(
        self,
        *,
        org_id: int,
        actor_user_id: int,
        action: str,
        entity_uuid: str,
        old_val: dict[str, object] | None = None,
        new_val: dict[str, object] | None = None,
        ip_address: str | None,
        now: datetime,
    ) -> None:
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org_id,
                actor_user_id=actor_user_id,
                ip_address=ip_address,
                action=action,
                entity_type="organization",
                entity_uuid=entity_uuid,
                old_value_json=old_val,
                new_value_json=new_val,
                created_at=now,
            )
        )

    def list_organizations(
        self,
        actor: ActorContext | IamUserRecord,
        *,
        active_only: bool = False,
    ) -> list[PlatformOrgView]:
        self._require_platform_actor(actor)
        views: list[PlatformOrgView] = []
        for org in self._iam_repo.list_organizations(active_only=active_only):
            if org.id is None:
                continue
            views.append(
                PlatformOrgView(
                    organization=org,
                    user_count=self._iam_repo.count_users_for_organization(org.id),
                    building_count=self._building_repo.count_buildings(org.id, active_only=False),
                )
            )
        return views

    def create_organization(
        self,
        actor: ActorContext | IamUserRecord,
        *,
        name: str,
        initial_admin_email: str,
        grant_self_org_admin: bool = True,
        subscription_status: str = "active",
        max_buildings: int | None = None,
        max_units: int | None = None,
        subscription_tier: str | None = None,
        trial_ends_at: datetime | None = None,
        grace_ends_at: datetime | None = None,
        current_period_ends_at: datetime | None = None,
        billing_customer_id: str | None = None,
        property_country_code: str | None = None,
        property_subdivision: str | None = None,
        property_time_zone: str | None = None,
        allow_multi_country: bool = False,
        ip_address: str | None = None,
        as_of: datetime | None = None,
    ) -> PlatformOrgCreateResult:
        platform_admin = self._require_platform_actor(actor)
        now = self._now(as_of)
        clean_name = validate_org_name(name)
        clean_email = validate_email(initial_admin_email)
        clean_status = validate_subscription_status(subscription_status)
        clean_max_buildings = validate_optional_limit(max_buildings, field_name="max_buildings")
        clean_max_units = validate_optional_limit(max_units, field_name="max_units")
        jurisdiction = validate_property_defaults(property_country_code, property_subdivision, property_time_zone, now)
        multi_country = validate_multi_country(allow_multi_country)

        mode = self.deployment_mode
        clean_tier = (
            validate_subscription_tier(subscription_tier)
            if mode == "saas" and subscription_tier is not None
            else ("free" if mode == "saas" else "self_hosted")
        )
        org = self._iam_repo.create_organization(
            IamOrganizationRecord(
                name=clean_name,
                subscription_tier=clean_tier,
                is_active=True,
                subscription_status=clean_status if mode == "saas" else "active",
                trial_ends_at=trial_ends_at if mode == "saas" else None,
                grace_ends_at=grace_ends_at if mode == "saas" else None,
                current_period_ends_at=current_period_ends_at if mode == "saas" else None,
                max_buildings=clean_max_buildings if mode == "saas" else None,
                max_units=clean_max_units if mode == "saas" else None,
                billing_customer_id=billing_customer_id if mode == "saas" else None,
                allow_multi_country=multi_country,
                **jurisdiction,
            )
        )
        assert org.id is not None

        initial_admin = self._iam_repo.get_user_by_email(clean_email)
        invite_link = None
        if initial_admin is None:
            initial_admin = self._iam_repo.create_user(
                IamUserRecord(email=clean_email, is_active=False, is_platform_admin=False)
            )
            assert initial_admin.id is not None
            invite_link = MagicLinkService(self._iam_repo).issue(
                organization_uuid=org.public_uuid,
                scope_type="organization",
                user_uuid=initial_admin.public_uuid,
                permissions={"purpose": "invite_claim", "role": "org_admin", "is_read_only": False},
                ttl_seconds=7 * 86400,
                as_of=now,
            )
        assert initial_admin.id is not None

        initial_role = self._iam_repo.grant_user_role(
            IamUserRoleRecord(
                organization_id=org.id,
                user_id=initial_admin.id,
                scope_type="organization",
                role="org_admin",
                granted_by_user_id=platform_admin.id,
            )
        )
        self_admin_granted = False
        if grant_self_org_admin and initial_admin.id != platform_admin.id:
            self._iam_repo.grant_user_role(
                IamUserRoleRecord(
                    organization_id=org.id,
                    user_id=platform_admin.id,
                    scope_type="organization",
                    role="org_admin",
                    granted_by_user_id=platform_admin.id,
                )
            )
            self_admin_granted = True

        self._audit(
            org_id=org.id,
            actor_user_id=platform_admin.id,
            action="platform_org_created",
            entity_uuid=org.public_uuid,
            new_val={
                "name": org.name,
                "initial_admin_uuid": initial_admin.public_uuid,
                "initial_admin_role_uuid": initial_role.id,
                "self_admin_granted": self_admin_granted,
                "invite_link_uuid": invite_link.magic_link_uuid if invite_link else None,
                "allow_multi_country": multi_country,
                **jurisdiction,
            },
            ip_address=ip_address,
            now=now,
        )
        return PlatformOrgCreateResult(
            organization=org,
            initial_admin=initial_admin,
            invite_link=invite_link,
            self_admin_granted=self_admin_granted,
        )

    def update_organization(
        self,
        actor: ActorContext | IamUserRecord,
        organization_uuid: str,
        *,
        name: str | object = _UNSET,
        subscription_status: str | object = _UNSET,
        max_buildings: int | None | object = _UNSET,
        max_units: int | None | object = _UNSET,
        subscription_tier: str | None | object = _UNSET,
        trial_ends_at: datetime | None | object = _UNSET,
        grace_ends_at: datetime | None | object = _UNSET,
        current_period_ends_at: datetime | None | object = _UNSET,
        billing_customer_id: str | None | object = _UNSET,
        property_country_code: str | object = _UNSET,
        property_subdivision: str | None | object = _UNSET,
        property_time_zone: str | None | object = _UNSET,
        allow_multi_country: bool | object = _UNSET,
        ip_address: str | None = None,
        as_of: datetime | None = None,
    ) -> IamOrganizationRecord:
        platform_admin = self._require_platform_actor(actor)
        org = self._require_org(organization_uuid)
        assert org.id is not None
        now = self._now(as_of)
        changes: dict[str, object] = {}
        old_values: dict[str, object] = {"name": org.name, "subscription_status": org.subscription_status}
        if any(value is not _UNSET for value in (property_country_code, property_subdivision, property_time_zone)):
            country = org.property_country_code if property_country_code is _UNSET else property_country_code
            if not isinstance(country, str):
                raise PlatformOrgValidationError("property_country_code must be a string.")
            same_country = country.strip().upper() == org.property_country_code
            subdivision = property_subdivision
            if subdivision is _UNSET:
                subdivision = org.property_subdivision if same_country else None
            if subdivision is not None and not isinstance(subdivision, str):
                raise PlatformOrgValidationError("property_subdivision must be a string or null.")
            normalized_subdivision = subdivision.strip().upper() if subdivision is not None else None
            same_scope = same_country and normalized_subdivision == org.property_subdivision
            time_zone = property_time_zone
            if time_zone is _UNSET:
                time_zone = org.property_time_zone if same_scope else None
            if time_zone is not None and not isinstance(time_zone, str):
                raise PlatformOrgValidationError("property_time_zone must be a string or null.")
            jurisdiction = validate_property_defaults(country, subdivision, time_zone, now)
            changes.update(jurisdiction)
            old_values.update({key: getattr(org, key) for key in jurisdiction})
        if allow_multi_country is not _UNSET:
            changes["allow_multi_country"] = validate_multi_country(allow_multi_country)
            old_values["allow_multi_country"] = org.allow_multi_country
        if name is not _UNSET:
            if not isinstance(name, str):
                raise PlatformOrgValidationError("Organization name must be a string.")
            changes["name"] = validate_org_name(name)
        if self.deployment_mode == "saas":
            if subscription_status is not _UNSET:
                if not isinstance(subscription_status, str):
                    raise PlatformOrgValidationError("Subscription status must be a string.")
                changes["subscription_status"] = validate_subscription_status(subscription_status)
            if max_buildings is not _UNSET:
                if max_buildings is not None and not isinstance(max_buildings, int):
                    raise PlatformOrgValidationError("max_buildings must be an integer or null.")
                changes["max_buildings"] = validate_optional_limit(
                    max_buildings, field_name="max_buildings"
                )
            if max_units is not _UNSET:
                if max_units is not None and not isinstance(max_units, int):
                    raise PlatformOrgValidationError("max_units must be an integer or null.")
                changes["max_units"] = validate_optional_limit(max_units, field_name="max_units")
            if subscription_tier is not _UNSET:
                if not isinstance(subscription_tier, str):
                    raise PlatformOrgValidationError("Subscription tier must be a string.")
                changes["subscription_tier"] = validate_subscription_tier(subscription_tier)
            if trial_ends_at is not _UNSET:
                if trial_ends_at is not None and not isinstance(trial_ends_at, datetime):
                    raise PlatformOrgValidationError("trial_ends_at must be a datetime or null.")
                changes["trial_ends_at"] = trial_ends_at
            if grace_ends_at is not _UNSET:
                if grace_ends_at is not None and not isinstance(grace_ends_at, datetime):
                    raise PlatformOrgValidationError("grace_ends_at must be a datetime or null.")
                changes["grace_ends_at"] = grace_ends_at
            if current_period_ends_at is not _UNSET:
                if current_period_ends_at is not None and not isinstance(current_period_ends_at, datetime):
                    raise PlatformOrgValidationError(
                        "current_period_ends_at must be a datetime or null."
                    )
                changes["current_period_ends_at"] = current_period_ends_at
            if billing_customer_id is not _UNSET:
                if billing_customer_id is not None and not isinstance(billing_customer_id, str):
                    raise PlatformOrgValidationError(
                        "billing_customer_id must be a string or null."
                    )
                changes["billing_customer_id"] = billing_customer_id

        updated = self._iam_repo.update_organization(replace(org, **changes))
        if updated is None:
            raise PlatformOrgNotFoundError("Organization not found.")
        self._audit(
            org_id=org.id,
            actor_user_id=platform_admin.id,
            action="platform_org_updated",
            entity_uuid=org.public_uuid,
            old_val=old_values,
            new_val=changes,
            ip_address=ip_address,
            now=now,
        )
        return updated

    def delete_organization(
        self,
        actor: ActorContext | IamUserRecord,
        organization_uuid: str,
        *,
        confirm_name: str,
        totp_code: str | None = None,
        current_password: str | None = None,
        ip_address: str | None = None,
        as_of: datetime | None = None,
    ) -> PlatformOrgDeleteResult:
        return delete_org_lifecycle(
            self,
            actor,
            organization_uuid,
            confirm_name=confirm_name,
            totp_code=totp_code,
            current_password=current_password,
            ip_address=ip_address,
            as_of=as_of,
        )

    def reactivate_organization(
        self,
        actor: ActorContext | IamUserRecord,
        organization_uuid: str,
        *,
        totp_code: str | None = None,
        current_password: str | None = None,
        ip_address: str | None = None,
        as_of: datetime | None = None,
    ) -> PlatformOrgReactivateResult:
        return reactivate_org_lifecycle(
            self,
            actor,
            organization_uuid,
            totp_code=totp_code,
            current_password=current_password,
            ip_address=ip_address,
            as_of=as_of,
        )

    def grant_self_admin(
        self,
        actor: ActorContext | IamUserRecord,
        organization_uuid: str,
        *,
        ip_address: str | None = None,
        as_of: datetime | None = None,
    ) -> PlatformOrgGrantSelfAdminResult:
        return grant_self_admin_lifecycle(
            self,
            actor,
            organization_uuid,
            ip_address=ip_address,
            as_of=as_of,
        )
