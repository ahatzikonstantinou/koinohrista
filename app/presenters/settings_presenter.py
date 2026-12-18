"""SettingsPresenter — Silo-scoped Settings, Profile, 2FA, Templates & Capabilities ViewModel.

Works even when no building is selected (or in an empty database).
Depends exclusively on repository ports, pure IAM/country/PDF helpers, and Pydantic v2 —
zero SQLAlchemy, FastAPI, or Starlette imports.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app._pdf_i18n import PLACEHOLDER_CATALOG
from app.domain.building import BuildingRecord
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam.crypto import CryptoError, FieldCryptoService, get_field_crypto_service, mask_iban
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.iam.subscription_guard import DeploymentMode, SubscriptionPolicyGuard
from app.presenters._helpers import (
    normalize_utc_datetime,
    resolve_building_in_org,
    resolve_org_and_user,
)
from app.presenters.context import (
    HEX_COLOR_RE,
    AccentPreset,
    AccessibilityPreferencesViewModel,
    FontScalePct,
    TextDirection,
    ThemeMode,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort

_RTL_LANG_PREFIXES: frozenset[str] = frozenset({"ar", "he", "iw", "fa", "ur"})

__all__ = [
    "SettingsCapabilitiesViewModel",
    "SettingsContextViewModel",
    "SettingsIbanSummaryItem",
    "SettingsPlaceholderItem",
    "SettingsPresenter",
    "SettingsProfileViewModel",
]


class SettingsProfileViewModel(BaseModel):
    """User profile and locale metadata (no secrets or password hashes)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    email: str
    phone_e164: str | None = None
    ui_language: str = "el"
    reporting_currency: str = "EUR"
    locale_country_code: str = "GR"
    tax_residence_country: str = "GR"
    preferred_messaging: str = "email"
    is_platform_admin: bool = False


class SettingsCapabilitiesViewModel(BaseModel):
    """Silo-filtered UI capabilities for Settings & IAM tabs (Zero Dead UI)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    can_edit_notice_template: bool = False
    can_edit_receipt_template: bool = False
    is_dual_role_template_editor: bool = False
    can_manage_org_users: bool = False
    can_manage_delegations: bool = False
    can_manage_magic_links: bool = False
    can_grant_grace_period: bool = False
    can_manage_platform_orgs: bool = False


class SettingsIbanSummaryItem(BaseModel):
    """Silo-filtered masked IBAN summary for a building or unit owner."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scope_type: Literal["building", "owner"]
    scope_uuid: str
    label: str
    iban_masked: str
    has_iban: bool = True


class SettingsPlaceholderItem(BaseModel):
    """Template placeholder metadata entry."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    group: str


class SettingsContextViewModel(BaseModel):
    """Top-level Settings context returned by ``GET /api/v2/settings/context``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    user_uuid: str
    active_role: str
    building_uuid: str | None = None
    profile: SettingsProfileViewModel
    totp_enabled: bool = False
    accessibility: AccessibilityPreferencesViewModel
    capabilities: SettingsCapabilitiesViewModel
    iban_summaries: tuple[SettingsIbanSummaryItem, ...] = ()
    placeholder_catalog: tuple[SettingsPlaceholderItem, ...] = ()
    deployment_mode: DeploymentMode = "self_hosted"
    subscription_status: str | None = None


class SettingsPresenter:
    """Pure hexagonal presenter for Settings, 2FA, Templates, and IAM capabilities."""

    def __init__(
        self,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        policy_engine: SiloPolicyEngine | None = None,
        *,
        crypto_service: FieldCryptoService | None = None,
        deployment_mode: str | None = None,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(iam_repo, building_repo)
        self._crypto_service = crypto_service
        self._subscription_guard = SubscriptionPolicyGuard(deployment_mode=deployment_mode)

    def present(
        self,
        actor: ActorContext,
        building_uuid: str | None = None,
        *,
        as_of: datetime | None = None,
    ) -> SettingsContextViewModel:
        """Build Silo-filtered settings context; works even with ``building_uuid=None``."""
        if actor.is_magic_link:
            raise SiloAccessDeniedError("Target not found.")
        now = normalize_utc_datetime(as_of)
        org, user = resolve_org_and_user(iam_repo=self._iam_repo, actor=actor)
        assert org.id is not None
        if user is None or user.id is None:
            raise SiloAccessDeniedError("Target not found.")

        selected_building: BuildingRecord | None = None
        if building_uuid is not None and building_uuid.strip():
            selected_building = resolve_building_in_org(
                building_repo=self._building_repo,
                org_id=org.id,
                building_uuid=building_uuid,
            )

        roles = self._iam_repo.list_active_user_roles(user.id, organization_id=org.id, as_of=now)
        capabilities = self._resolve_capabilities(
            actor=actor,
            user=user,
            roles=roles,
            building=selected_building,
            as_of=now,
        )
        iban_summaries = self._collect_iban_summaries(
            actor=actor,
            org_id=org.id,
            selected_building=selected_building,
            as_of=now,
        )

        sub_status: str | None = None
        if self._subscription_guard.is_saas:
            sub_status = self._subscription_guard.effective_status(org, as_of=now)

        return SettingsContextViewModel(
            organization_uuid=org.public_uuid,
            user_uuid=user.public_uuid,
            active_role=actor.active_role.strip().lower(),
            building_uuid=selected_building.public_uuid if selected_building is not None else None,
            profile=SettingsProfileViewModel(
                public_uuid=user.public_uuid,
                email=user.email,
                phone_e164=user.phone_e164,
                ui_language=user.ui_language,
                reporting_currency=user.reporting_currency,
                locale_country_code=user.locale_country_code,
                tax_residence_country=user.tax_residence_country,
                preferred_messaging=user.preferred_messaging,
                is_platform_admin=bool(user.is_platform_admin),
            ),
            totp_enabled=bool(user.totp_secret_enc),
            accessibility=self._build_accessibility(user),
            capabilities=capabilities,
            iban_summaries=iban_summaries,
            placeholder_catalog=tuple(
                SettingsPlaceholderItem(key=entry["key"], group=entry["group"])
                for entry in PLACEHOLDER_CATALOG
            ),
            deployment_mode=self._subscription_guard.deployment_mode,
            subscription_status=sub_status,
        )

    def _resolve_capabilities(
        self,
        *,
        actor: ActorContext,
        user: IamUserRecord,
        roles: list[IamUserRoleRecord],
        building: BuildingRecord | None,
        as_of: datetime,
    ) -> SettingsCapabilitiesViewModel:
        active_role = actor.active_role.strip().lower()
        can_grant_grace = bool(user.is_platform_admin)
        can_manage_platform_orgs = user.is_platform_admin is True

        if active_role == "emergency_delegate":
            return SettingsCapabilitiesViewModel(
                can_grant_grace_period=can_grant_grace,
                can_manage_platform_orgs=can_manage_platform_orgs,
            )

        org_admin_roles = [r for r in roles if r.role == "org_admin" and r.scope_type == "organization"]
        is_writable_org_admin = active_role == "org_admin" and any(not r.is_read_only for r in org_admin_roles)

        if is_writable_org_admin:
            return SettingsCapabilitiesViewModel(
                can_edit_notice_template=True,
                can_edit_receipt_template=True,
                is_dual_role_template_editor=True,
                can_manage_org_users=True,
                can_manage_delegations=True,
                can_manage_magic_links=True,
                can_grant_grace_period=can_grant_grace,
                can_manage_platform_orgs=can_manage_platform_orgs,
            )

        if active_role not in {"building_admin", "unit_owner"}:
            return SettingsCapabilitiesViewModel(
                can_grant_grace_period=can_grant_grace,
                can_manage_platform_orgs=can_manage_platform_orgs,
            )

        can_notice = self._can_edit_notice(roles=roles, building=building)
        can_receipt = self._can_edit_receipt(
            actor=actor,
            active_role=active_role,
            roles=roles,
            building=building,
            as_of=as_of,
        )

        has_writable_active_role = False
        if active_role == "building_admin":
            has_writable_active_role = any(
                r.role == "building_admin" and not r.is_read_only for r in roles
            )
        elif active_role == "unit_owner":
            has_writable_active_role = any(
                r.role == "unit_owner" and not r.is_read_only for r in roles
            )

        return SettingsCapabilitiesViewModel(
            can_edit_notice_template=can_notice,
            can_edit_receipt_template=can_receipt,
            is_dual_role_template_editor=can_notice and can_receipt,
            can_manage_org_users=False,
            can_manage_delegations=has_writable_active_role,
            can_manage_magic_links=has_writable_active_role,
            can_grant_grace_period=can_grant_grace,
            can_manage_platform_orgs=can_manage_platform_orgs,
        )

    @staticmethod
    def _can_edit_notice(
        *,
        roles: list[IamUserRoleRecord],
        building: BuildingRecord | None,
    ) -> bool:
        matched: list[IamUserRoleRecord] = []
        for role in roles:
            if role.role != "building_admin":
                continue
            if role.scope_type == "organization":
                matched.append(role)
            elif role.scope_type == "building" and (building is None or role.scope_id == building.id):
                matched.append(role)
        return any(not r.is_read_only for r in matched)

    def _can_edit_receipt(
        self,
        *,
        actor: ActorContext,
        active_role: str,
        roles: list[IamUserRoleRecord],
        building: BuildingRecord | None,
        as_of: datetime,
    ) -> bool:
        owner_roles = [r for r in roles if r.role == "unit_owner" and not r.is_read_only]
        if not owner_roles:
            return False
        if building is None or building.id is None:
            return True
        owner_actor = actor if active_role == "unit_owner" else actor.model_copy(update={"active_role": "unit_owner"})
        try:
            self._policy_engine.evaluate(
                owner_actor,
                DataSilo.OWNERSHIP_SILO,
                PolicyTarget(building_uuid=building.public_uuid),
                AccessMode.WRITE,
                as_of=as_of,
            )
            return True
        except SiloAccessDeniedError:
            pass
        apts = self._building_repo.list_apartments_for_building(
            building.id, organization_id=building.organization_id, active_only=True
        )
        for apt in apts:
            try:
                self._policy_engine.evaluate(
                    owner_actor,
                    DataSilo.OWNERSHIP_SILO,
                    PolicyTarget(apartment_uuid=apt.public_uuid),
                    AccessMode.WRITE,
                    as_of=as_of,
                )
                return True
            except SiloAccessDeniedError:
                continue
        return False

    def _collect_iban_summaries(
        self,
        *,
        actor: ActorContext,
        org_id: int,
        selected_building: BuildingRecord | None,
        as_of: datetime,
    ) -> tuple[SettingsIbanSummaryItem, ...]:
        buildings = (
            [selected_building]
            if selected_building is not None
            else self._building_repo.list_buildings(organization_id=org_id, active_only=True)
        )
        items: list[SettingsIbanSummaryItem] = []
        seen_owners: set[str] = set()

        for bld in buildings:
            if bld.id is None or not bld.is_active:
                continue
            if bld.iban_encrypted and self._has_silo_read(
                actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld.public_uuid), as_of
            ):
                items.append(
                    SettingsIbanSummaryItem(
                        scope_type="building",
                        scope_uuid=bld.public_uuid,
                        label=bld.name,
                        iban_masked=self._mask_encrypted_iban(bld.iban_encrypted),
                        has_iban=True,
                    )
                )

            apts = self._building_repo.list_apartments_for_building(
                bld.id, organization_id=org_id, active_only=True
            )
            for apt in apts:
                if apt.id is None:
                    continue
                if not self._has_silo_read(
                    actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt.public_uuid), as_of
                ):
                    continue
                for owner in self._building_repo.list_unit_owners_for_apartment(apt.id, organization_id=org_id):
                    if not owner.payout_iban_encrypted or owner.public_uuid in seen_owners:
                        continue
                    seen_owners.add(owner.public_uuid)
                    items.append(
                        SettingsIbanSummaryItem(
                            scope_type="owner",
                            scope_uuid=owner.public_uuid,
                            label=f"{bld.name} — {apt.name} ({owner.owner_name})",
                            iban_masked=self._mask_encrypted_iban(owner.payout_iban_encrypted),
                            has_iban=True,
                        )
                    )
        return tuple(items)

    def _has_silo_read(
        self,
        actor: ActorContext,
        silo: DataSilo,
        target: PolicyTarget,
        as_of: datetime,
    ) -> bool:
        try:
            self._policy_engine.evaluate(actor, silo, target, AccessMode.READ, as_of=as_of)
            return True
        except SiloAccessDeniedError:
            return False

    def _mask_encrypted_iban(self, encrypted: str) -> str:
        try:
            crypto = self._crypto_service or get_field_crypto_service()
            return mask_iban(crypto.decrypt_iban(encrypted))
        except CryptoError:
            return "****"

    @staticmethod
    def _build_accessibility(user: IamUserRecord) -> AccessibilityPreferencesViewModel:
        prefs = dict(user.ui_preferences_json)
        raw_theme = user.theme_mode
        theme_mode: ThemeMode = raw_theme if raw_theme in ("light", "dark", "high_contrast") else "light"
        raw_scale = user.font_scale_pct
        font_scale: FontScalePct = raw_scale if raw_scale in (100, 120, 140) else 100
        raw_preset = prefs.get("accent_preset")
        accent_preset: AccentPreset = raw_preset if raw_preset in ("warm", "calm", "custom") else "warm"
        raw_hex = prefs.get("accent_custom_hex")
        accent_hex = (
            raw_hex.strip().upper()
            if isinstance(raw_hex, str) and HEX_COLOR_RE.fullmatch(raw_hex.strip())
            else None
        )
        if accent_preset == "custom" and accent_hex is None:
            accent_preset = "warm"
        lang = (user.ui_language or "el").strip() or "el"
        base_lang = lang.split("-")[0].split("_")[0].lower()
        text_direction: TextDirection = "rtl" if base_lang in _RTL_LANG_PREFIXES else "ltr"
        return AccessibilityPreferencesViewModel(
            theme_mode=theme_mode,
            accent_preset=accent_preset,
            accent_custom_hex=accent_hex,
            font_scale_pct=font_scale,
            ui_language=lang,
            text_direction=text_direction,
        )
