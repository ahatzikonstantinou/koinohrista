"""Internal token, UTC datetime, locale-pack, and Argon2id password helpers for ``app.iam``."""

from __future__ import annotations

import copy
import hashlib
import secrets
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.domain.iam import IamUserRecord
from app.repositories.iam_interfaces import IAMRepositoryPort

DEFAULT_ARGON2_TIME_COST = 2
DEFAULT_ARGON2_MEMORY_COST = 32768  # 32 MiB: OWASP-compliant & RPi4-friendly
DEFAULT_ARGON2_PARALLELISM = 1
TEST_ARGON2_TIME_COST = 1
TEST_ARGON2_MEMORY_COST = 1024
TEST_ARGON2_PARALLELISM = 1
MAX_PASSWORD_LENGTH = 1024


def utcnow() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime) -> datetime:
    """Normalize naive or offset-aware datetimes to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def generate_raw_token() -> str:
    """Generate a URL-safe 256-bit cryptographically random secret token."""
    return secrets.token_urlsafe(32)


def hash_token(raw_token: str) -> str:
    """Return the 64-char lowercase SHA-256 hex digest of a raw secret token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def resolve_optional_org_id(
    repo: IAMRepositoryPort, organization_uuid: str | None
) -> tuple[bool, int | None]:
    """Resolve optional organization_uuid into ``(found_or_omitted, organization_id)``."""
    if organization_uuid is None:
        return True, None
    org = repo.get_organization_by_uuid(organization_uuid)
    if org is None or org.id is None:
        return False, None
    return True, org.id


def select_organization_switch_role(
    role_names: Iterable[str],
    current_role: str,
) -> str | None:
    """Prefer org_admin, otherwise preserve a current role granted in the target organization."""
    available_roles = set(role_names)
    if "org_admin" in available_roles:
        return "org_admin"
    if current_role in available_roles:
        return current_role
    return None


def default_locale_pack() -> dict[str, Any]:
    """Return the baseline locale pack when no linked user account is present."""
    return {
        "locale_country_code": "GR",
        "ui_language": "el",
        "reporting_currency": "EUR",
        "tax_residence_country": "GR",
        "preferred_messaging": "email",
        "font_scale_pct": 100,
        "theme_mode": "light",
        "ui_preferences": {},
    }


def build_user_locale_pack(user: IamUserRecord) -> dict[str, Any]:
    """Build an isolated ActorContext user_locale_pack dictionary from an IamUserRecord."""
    return {
        "locale_country_code": user.locale_country_code,
        "ui_language": user.ui_language,
        "reporting_currency": user.reporting_currency,
        "tax_residence_country": user.tax_residence_country,
        "preferred_messaging": user.preferred_messaging,
        "font_scale_pct": user.font_scale_pct,
        "theme_mode": user.theme_mode,
        "ui_preferences": copy.deepcopy(user.ui_preferences_json),
    }


class Argon2PasswordService:
    """Argon2id password hashing, constant-safe verification, and timing padding."""

    def __init__(
        self,
        *,
        password_hasher: PasswordHasher | None = None,
        time_cost: int = DEFAULT_ARGON2_TIME_COST,
        memory_cost: int = DEFAULT_ARGON2_MEMORY_COST,
        parallelism: int = DEFAULT_ARGON2_PARALLELISM,
    ) -> None:
        self._hasher = password_hasher or PasswordHasher(
            time_cost=time_cost,
            memory_cost=memory_cost,
            parallelism=parallelism,
            hash_len=32,
            salt_len=16,
            type=Type.ID,
        )
        self._dummy_hash: str | None = None

    def hash_password(self, password: str) -> str:
        """Hash a non-empty password using Argon2id."""
        if not isinstance(password, str) or not password:
            raise ValueError("Password must be a non-empty string")
        if len(password) > MAX_PASSWORD_LENGTH:
            raise ValueError(f"Password exceeds maximum length of {MAX_PASSWORD_LENGTH}")
        return self._hasher.hash(password)

    def verify_password(self, password: str, password_hash: str) -> bool:
        """Verify a candidate password against a stored Argon2 hash without leaking errors."""
        if (
            not isinstance(password, str)
            or not password
            or len(password) > MAX_PASSWORD_LENGTH
            or not password_hash
        ):
            return False
        try:
            return bool(self._hasher.verify(password_hash, password))
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    def needs_rehash(self, password_hash: str) -> bool:
        """Return True if the stored Argon2 hash uses outdated parameters."""
        return bool(self._hasher.check_needs_rehash(password_hash))

    def run_dummy_verify(self, password: str) -> None:
        """Equalize timing when an email is unknown or has no password_hash."""
        if self._dummy_hash is None:
            self._dummy_hash = self._hasher.hash("__koinohrista_timing_pad__")
        self.verify_password(password, self._dummy_hash)
