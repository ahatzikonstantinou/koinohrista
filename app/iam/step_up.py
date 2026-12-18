"""Shared IAM step-up verification for password and TOTP credentials."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import struct
from datetime import datetime, timezone

from app.domain.iam import IamUserRecord
from app.iam._auth_helpers import Argon2PasswordService
from app.iam.crypto import CryptoError, FieldCryptoService, get_field_crypto_service


class StepUpRequiredError(Exception):
    """Raised when the supplied credentials cannot satisfy IAM step-up."""


class StepUpCryptoError(Exception):
    """Raised when the encrypted TOTP secret cannot be decrypted."""


def _ensure_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def verify_totp_code(
    secret_b32: str,
    code: str,
    *,
    now: datetime,
    valid_window: int = 1,
    digits: int = 6,
    interval_seconds: int = 30,
) -> bool:
    """Verify an RFC 6238 HMAC-SHA1 TOTP code using only the Python standard library."""
    cleaned_code = code.strip().replace(" ", "")
    if len(cleaned_code) != digits or not cleaned_code.isdigit():
        return False
    cleaned_secret = secret_b32.strip().replace(" ", "").upper()
    if not cleaned_secret:
        return False
    try:
        key = base64.b32decode(cleaned_secret + ("=" * ((-len(cleaned_secret)) % 8)), casefold=True)
    except (binascii.Error, ValueError):
        return False

    counter_base = int(_ensure_utc(now).timestamp()) // interval_seconds
    for offset in range(-valid_window, valid_window + 1):
        counter = counter_base + offset
        if counter < 0:
            continue
        digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
        position = digest[-1] & 0x0F
        candidate = str(
            (struct.unpack(">I", digest[position : position + 4])[0] & 0x7FFFFFFF) % (10**digits)
        ).zfill(digits)
        if hmac.compare_digest(candidate, cleaned_code):
            return True
    return False


def verify_step_up_auth(
    user: IamUserRecord,
    *,
    crypto_service: FieldCryptoService | None = None,
    password_service: Argon2PasswordService,
    totp_code: str | None,
    current_password: str | None,
    now: datetime,
) -> None:
    """Require TOTP when enabled, otherwise require the user's current password."""
    if user.totp_secret_enc:
        if not totp_code or not totp_code.strip():
            raise StepUpRequiredError("A 2FA TOTP code is required.")
        try:
            if crypto_service is None:
                crypto_service = get_field_crypto_service()
            secret = crypto_service.decrypt_totp_secret(user.totp_secret_enc)
        except CryptoError as exc:
            raise StepUpCryptoError("Failed to decrypt the user 2FA TOTP secret.") from exc
        if not verify_totp_code(secret, totp_code, now=now):
            raise StepUpRequiredError("Invalid 2FA TOTP code.")
        return

    if not current_password or not user.password_hash:
        raise StepUpRequiredError("Current password verification is required.")
    if not password_service.verify_password(current_password, user.password_hash):
        raise StepUpRequiredError("Invalid current password.")
