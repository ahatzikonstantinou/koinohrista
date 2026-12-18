"""Pure hexagonal AccountService for user profile, password change, and 2FA TOTP lifecycle.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import base64
import copy
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from urllib.parse import quote

from app.domain.iam import IamAuditLogRecord, IamOrganizationRecord, IamUserRecord
from app.iam._auth_helpers import (
    DEFAULT_ARGON2_MEMORY_COST, DEFAULT_ARGON2_PARALLELISM, DEFAULT_ARGON2_TIME_COST,
    TEST_ARGON2_MEMORY_COST, TEST_ARGON2_PARALLELISM, TEST_ARGON2_TIME_COST,
    Argon2PasswordService, ensure_utc, utcnow,
)
from app.iam.crypto import CryptoError, FieldCryptoService, get_field_crypto_service
from app.iam.interfaces import ActorContext
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.iam.step_up import verify_totp_code
from app.services._qr_svg import render_qr_svg
from app.services.setup_service import (
    SetupValidationError, _validate_country, _validate_currency, _validate_password, _validate_ui_language,
)

_UNSET: Any = object()
_PHONE_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_VALID_MESSAGING: frozenset[str] = frozenset({"email", "sms", "viber", "whatsapp", "telegram"})
_VALID_FONT_SCALES: frozenset[int] = frozenset({100, 120, 140})
_VALID_THEME_MODES: frozenset[str] = frozenset({"light", "dark", "high_contrast"})
_VALID_ACCENT_PRESETS: frozenset[str] = frozenset({"warm", "calm", "custom"})
_MIN_TOTP_SECRET_BYTES = 16


class AccountError(Exception):
    """Base exception for account profile, password, and 2FA TOTP management."""

    http_status: int = 400
    error_key: str = "errors.account_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class AccountNotFoundError(AccountError):
    http_status, error_key = 404, "errors.not_found"


class AccountForbiddenError(AccountError):
    http_status, error_key = 403, "errors.forbidden"


class AccountInvalidCredentialsError(AccountError):
    http_status, error_key = 403, "errors.invalid_credentials"


class AccountConflictError(AccountError):
    http_status, error_key = 409, "errors.account_conflict"


class AccountValidationError(AccountError):
    http_status, error_key = 422, "errors.account_validation_failed"


class AccountCryptoError(AccountError):
    http_status, error_key = 500, "errors.account_crypto_failed"


@dataclass(frozen=True, slots=True)
class AccountProfileResult:
    user: IamUserRecord
    accent_preset: str
    accent_custom_hex: str | None
    totp_enabled: bool


@dataclass(frozen=True, slots=True)
class ChangePasswordResult:
    user: IamUserRecord
    revoked_sessions_count: int


@dataclass(frozen=True, slots=True)
class TotpSetupChallenge:
    secret_b32: str
    otpauth_uri: str
    qr_svg: str
    issuer: str
    account_name: str


@dataclass(frozen=True, slots=True)
class TotpStatusResult:
    user: IamUserRecord
    totp_enabled: bool


def _validate_phone_e164(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AccountValidationError("Phone number must be a string.")
    cleaned = re.sub(r"[\s-]+", "", value.strip())
    if not cleaned:
        return None
    if len(cleaned) > 32 or not _PHONE_E164_RE.match(cleaned):
        raise AccountValidationError("Phone number must be in E.164 format (e.g. +306912345678).")
    return cleaned


def _validate_choice(value: str, allowed: frozenset[str], field_name: str) -> str:
    if not isinstance(value, str):
        raise AccountValidationError(f"{field_name} must be a string.")
    cleaned = value.strip().lower()
    if cleaned not in allowed:
        raise AccountValidationError(f"Unsupported {field_name}: {value!r}")
    return cleaned


def _validate_font_scale(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value not in _VALID_FONT_SCALES:
        raise AccountValidationError("font_scale_pct must be one of 100, 120, or 140.")
    return value


def _validate_accent_hex(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AccountValidationError("accent_custom_hex must be a string.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if not _HEX_COLOR_RE.fullmatch(cleaned):
        raise AccountValidationError("accent_custom_hex must match ^#[0-9A-Fa-f]{6}$.")
    return cleaned.upper()


def _validate_totp_secret(secret_b32: str) -> str:
    if not isinstance(secret_b32, str) or not secret_b32.strip():
        raise AccountValidationError("TOTP secret must not be empty.")
    cleaned = secret_b32.strip().replace(" ", "").rstrip("=").upper()
    if not cleaned:
        raise AccountValidationError("Invalid Base32 TOTP secret.")
    try:
        raw = base64.b32decode(cleaned + ("=" * ((-len(cleaned)) % 8)), casefold=False)
    except Exception as exc:
        raise AccountValidationError("Invalid Base32 TOTP secret.") from exc
    if len(raw) < _MIN_TOTP_SECRET_BYTES:
        raise AccountValidationError("TOTP secret is too short.")
    return cleaned


def _extract_accent(prefs: Mapping[str, Any]) -> tuple[str, str | None]:
    raw_preset = prefs.get("accent_preset", "warm")
    preset = raw_preset if raw_preset in _VALID_ACCENT_PRESETS else "warm"
    raw_hex = prefs.get("accent_custom_hex")
    custom_hex = raw_hex.upper() if isinstance(raw_hex, str) and _HEX_COLOR_RE.fullmatch(raw_hex) else None
    return preset, custom_hex


def _profile_snapshot(user: IamUserRecord, preset: str, custom_hex: str | None) -> dict[str, Any]:
    return {
        "phone_e164": user.phone_e164, "ui_language": user.ui_language,
        "reporting_currency": user.reporting_currency, "locale_country_code": user.locale_country_code,
        "tax_residence_country": user.tax_residence_country, "preferred_messaging": user.preferred_messaging,
        "font_scale_pct": user.font_scale_pct, "theme_mode": user.theme_mode,
        "accent_preset": preset, "accent_custom_hex": custom_hex,
    }


class AccountService:
    """Hexagonal service for user profile, password rotation, and 2FA TOTP setup/disable."""

    def __init__(
        self, iam_repo: IAMRepositoryPort, *,
        crypto_service: FieldCryptoService | None = None,
        password_service: Argon2PasswordService | None = None,
        argon2_time_cost: int = DEFAULT_ARGON2_TIME_COST,
        argon2_memory_cost: int = DEFAULT_ARGON2_MEMORY_COST,
        argon2_parallelism: int = DEFAULT_ARGON2_PARALLELISM,
        totp_issuer: str = "Koinohrista", now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._iam_repo = iam_repo
        self._crypto = crypto_service
        self._passwords = password_service or Argon2PasswordService(
            time_cost=argon2_time_cost, memory_cost=argon2_memory_cost, parallelism=argon2_parallelism,
        )
        self._totp_issuer = totp_issuer.strip() or "Koinohrista"
        self._now_fn = now_fn or utcnow

    @classmethod
    def for_testing(
        cls, iam_repo: IAMRepositoryPort, *,
        crypto_service: FieldCryptoService | None = None,
        totp_issuer: str = "Koinohrista", now_fn: Callable[[], datetime] | None = None,
    ) -> AccountService:
        """Create an account service using lightweight Argon2id parameters for fast tests."""
        return cls(
            iam_repo, crypto_service=crypto_service,
            argon2_time_cost=TEST_ARGON2_TIME_COST, argon2_memory_cost=TEST_ARGON2_MEMORY_COST,
            argon2_parallelism=TEST_ARGON2_PARALLELISM, totp_issuer=totp_issuer, now_fn=now_fn,
        )

    def _get_crypto(self) -> FieldCryptoService:
        if self._crypto is None:
            try:
                self._crypto = get_field_crypto_service()
            except CryptoError as exc:
                raise AccountCryptoError(str(exc)) from exc
        return self._crypto

    def _resolve_account(self, actor: ActorContext) -> tuple[IamOrganizationRecord, IamUserRecord]:
        if actor.is_magic_link or not actor.user_uuid:
            raise AccountForbiddenError("Magic-link actors cannot manage account settings.")
        org = self._iam_repo.get_organization_by_uuid(actor.organization_uuid)
        if org is None or org.id is None or not org.is_active:
            raise AccountNotFoundError("Account not found.")
        user = self._iam_repo.get_user_by_uuid(actor.user_uuid)
        if user is None or user.id is None or not user.is_active or user.email.strip().lower().endswith("@anonymized.local"):
            raise AccountNotFoundError("Account not found.")
        return org, user

    def _verify_current_password(self, user: IamUserRecord, current_password: str) -> None:
        if (
            not isinstance(current_password, str)
            or not current_password
            or not user.password_hash
            or not self._passwords.verify_password(current_password, user.password_hash)
        ):
            raise AccountInvalidCredentialsError("Invalid current password.", error_key="errors.invalid_current_password")

    def _audit(
        self, *, org_id: int, user_id: int, user_uuid: str, action: str,
        old_val: dict[str, Any] | None, new_val: dict[str, Any] | None,
        ip_address: str | None, now: datetime,
    ) -> None:
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org_id, actor_user_id=user_id, ip_address=ip_address,
                action=action, entity_type="user", entity_uuid=user_uuid,
                old_value_json=old_val, new_value_json=new_val, created_at=now,
            )
        )

    def update_profile(
        self, actor: ActorContext, *,
        phone_e164: str | None = _UNSET, ui_language: str = _UNSET,
        reporting_currency: str = _UNSET, locale_country_code: str = _UNSET,
        tax_residence_country: str = _UNSET, preferred_messaging: str = _UNSET,
        font_scale_pct: int = _UNSET, theme_mode: str = _UNSET,
        accent_preset: str = _UNSET, accent_custom_hex: str | None = _UNSET,
        ip_address: str | None = None, as_of: datetime | None = None,
    ) -> AccountProfileResult:
        """Update user profile, locale pack, and UI accessibility preferences with audit logging."""
        org, user = self._resolve_account(actor)
        assert org.id is not None and user.id is not None
        now = ensure_utc(as_of or self._now_fn())
        try:
            next_lang = user.ui_language if ui_language is _UNSET else _validate_ui_language(ui_language)
            next_currency = user.reporting_currency if reporting_currency is _UNSET else _validate_currency(reporting_currency)
            next_country = user.locale_country_code if locale_country_code is _UNSET else _validate_country(locale_country_code, field_name="locale_country_code")
            next_tax = user.tax_residence_country if tax_residence_country is _UNSET else _validate_country(tax_residence_country, field_name="tax_residence_country")
        except SetupValidationError as exc:
            raise AccountValidationError(str(exc)) from exc

        next_phone = user.phone_e164 if phone_e164 is _UNSET else _validate_phone_e164(phone_e164)
        next_msg = user.preferred_messaging if preferred_messaging is _UNSET else _validate_choice(preferred_messaging, _VALID_MESSAGING, "preferred_messaging")
        next_font = user.font_scale_pct if font_scale_pct is _UNSET else _validate_font_scale(font_scale_pct)
        next_theme = user.theme_mode if theme_mode is _UNSET else _validate_choice(theme_mode, _VALID_THEME_MODES, "theme_mode")

        old_prefs = copy.deepcopy(dict(user.ui_preferences_json))
        new_prefs = copy.deepcopy(old_prefs)
        if accent_preset is not _UNSET:
            new_prefs["accent_preset"] = _validate_choice(accent_preset, _VALID_ACCENT_PRESETS, "accent_preset")
        if accent_custom_hex is not _UNSET:
            validated_hex = _validate_accent_hex(accent_custom_hex)
            if validated_hex is None:
                new_prefs.pop("accent_custom_hex", None)
            else:
                new_prefs["accent_custom_hex"] = validated_hex

        resolved_preset, resolved_hex = _extract_accent(new_prefs)
        if resolved_preset == "custom" and resolved_hex is None:
            raise AccountValidationError("accent_custom_hex is required when accent_preset is 'custom'.")

        old_snapshot = _profile_snapshot(user, *_extract_accent(old_prefs))
        updated_user = self._iam_repo.update_user(
            replace(
                user, phone_e164=next_phone, ui_language=next_lang, reporting_currency=next_currency,
                locale_country_code=next_country, tax_residence_country=next_tax,
                preferred_messaging=next_msg, font_scale_pct=next_font, theme_mode=next_theme,
                ui_preferences_json=new_prefs, last_active_at=now,
            )
        )
        if updated_user is None:
            raise AccountNotFoundError("Account not found.")

        self._audit(
            org_id=org.id, user_id=user.id, user_uuid=updated_user.public_uuid,
            action="profile_updated", old_val=old_snapshot,
            new_val=_profile_snapshot(updated_user, resolved_preset, resolved_hex),
            ip_address=ip_address, now=now,
        )
        return AccountProfileResult(
            user=updated_user, accent_preset=resolved_preset,
            accent_custom_hex=resolved_hex, totp_enabled=bool(updated_user.totp_secret_enc),
        )

    def change_password(
        self, actor: ActorContext, *, current_password: str, new_password: str,
        revoke_other_sessions: bool = True, ip_address: str | None = None, as_of: datetime | None = None,
    ) -> ChangePasswordResult:
        """Verify current Argon2id password, rotate hash, optionally revoke sibling sessions, and audit."""
        org, user = self._resolve_account(actor)
        assert org.id is not None and user.id is not None
        now = ensure_utc(as_of or self._now_fn())
        self._verify_current_password(user, current_password)
        try:
            clean_new_password = _validate_password(new_password)
        except SetupValidationError as exc:
            raise AccountValidationError(str(exc)) from exc

        updated_user = self._iam_repo.update_user(
            replace(user, password_hash=self._passwords.hash_password(clean_new_password), last_active_at=now)
        )
        if updated_user is None:
            raise AccountNotFoundError("Account not found.")

        revoked_count = 0
        if revoke_other_sessions:
            for sess in self._iam_repo.list_sessions_for_user(user.id, organization_id=None, active_only=True, as_of=now):
                if actor.session_uuid and sess.public_uuid == actor.session_uuid:
                    continue
                if self._iam_repo.revoke_session(sess.public_uuid, organization_id=sess.organization_id, revoked_at=now) is not None:
                    revoked_count += 1

        self._audit(
            org_id=org.id, user_id=user.id, user_uuid=updated_user.public_uuid,
            action="password_changed", old_val={"has_password": True},
            new_val={"revoked_other_sessions": bool(revoke_other_sessions), "revoked_sessions_count": revoked_count},
            ip_address=ip_address, now=now,
        )
        return ChangePasswordResult(user=updated_user, revoked_sessions_count=revoked_count)

    def begin_totp_setup(self, actor: ActorContext, *, issuer: str | None = None) -> TotpSetupChallenge:
        """Generate an ephemeral Base32 TOTP secret, ``otpauth://`` URI, and pure-Python SVG QR."""
        _, user = self._resolve_account(actor)
        if user.totp_secret_enc:
            raise AccountConflictError("2FA TOTP is already enabled.", error_key="errors.totp_already_enabled")
        secret_b32 = base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
        clean_issuer = issuer.strip() if isinstance(issuer, str) and issuer.strip() else self._totp_issuer
        label = f"{clean_issuer}:{user.email}"
        otpauth_uri = (
            f"otpauth://totp/{quote(label, safe=':')}"
            f"?secret={secret_b32}&issuer={quote(clean_issuer, safe='')}&algorithm=SHA1&digits=6&period=30"
        )
        qr_svg = render_qr_svg(otpauth_uri, title=f"2FA TOTP QR - {user.email}")
        return TotpSetupChallenge(
            secret_b32=secret_b32, otpauth_uri=otpauth_uri, qr_svg=qr_svg,
            issuer=clean_issuer, account_name=user.email,
        )

    def confirm_totp_setup(
        self, actor: ActorContext, *, secret_b32: str, totp_code: str,
        ip_address: str | None = None, as_of: datetime | None = None,
    ) -> TotpStatusResult:
        """Verify a 6-digit RFC 6238 code against ``secret_b32``, encrypt with FieldCryptoService, and persist."""
        org, user = self._resolve_account(actor)
        assert org.id is not None and user.id is not None
        if user.totp_secret_enc:
            raise AccountConflictError("2FA TOTP is already enabled.", error_key="errors.totp_already_enabled")
        clean_secret = _validate_totp_secret(secret_b32)
        if not isinstance(totp_code, str) or not totp_code.strip():
            raise AccountValidationError("2FA TOTP verification code is required.", error_key="errors.invalid_totp_code")
        now = ensure_utc(as_of or self._now_fn())
        if not verify_totp_code(clean_secret, totp_code, now=now):
            raise AccountValidationError("Invalid 2FA TOTP verification code.", error_key="errors.invalid_totp_code")
        try:
            encrypted_secret = self._get_crypto().encrypt_totp_secret(clean_secret)
        except CryptoError as exc:
            raise AccountCryptoError("Failed to encrypt 2FA TOTP secret.") from exc

        updated_user = self._iam_repo.update_user(replace(user, totp_secret_enc=encrypted_secret, last_active_at=now))
        if updated_user is None:
            raise AccountNotFoundError("Account not found.")
        self._audit(
            org_id=org.id, user_id=user.id, user_uuid=updated_user.public_uuid,
            action="totp_enabled", old_val={"totp_enabled": False}, new_val={"totp_enabled": True},
            ip_address=ip_address, now=now,
        )
        return TotpStatusResult(user=updated_user, totp_enabled=True)

    def disable_totp(
        self, actor: ActorContext, *, current_password: str, totp_code: str,
        ip_address: str | None = None, as_of: datetime | None = None,
    ) -> TotpStatusResult:
        """Disable 2FA TOTP after verifying both current Argon2id password and a valid TOTP code."""
        org, user = self._resolve_account(actor)
        assert org.id is not None and user.id is not None
        if not user.totp_secret_enc:
            raise AccountConflictError("2FA TOTP is not enabled.", error_key="errors.totp_not_enabled")
        self._verify_current_password(user, current_password)
        try:
            secret = self._get_crypto().decrypt_totp_secret(user.totp_secret_enc)
        except CryptoError as exc:
            raise AccountCryptoError("Failed to decrypt 2FA TOTP secret.") from exc

        now = ensure_utc(as_of or self._now_fn())
        if not isinstance(totp_code, str) or not verify_totp_code(secret, totp_code, now=now):
            raise AccountInvalidCredentialsError("Invalid 2FA TOTP code.", error_key="errors.invalid_totp_code")

        updated_user = self._iam_repo.update_user(replace(user, totp_secret_enc=None, last_active_at=now))
        if updated_user is None:
            raise AccountNotFoundError("Account not found.")
        self._audit(
            org_id=org.id, user_id=user.id, user_uuid=updated_user.public_uuid,
            action="totp_disabled", old_val={"totp_enabled": True}, new_val={"totp_enabled": False},
            ip_address=ip_address, now=now,
        )
        return TotpStatusResult(user=updated_user, totp_enabled=False)
