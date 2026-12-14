"""Field-level authenticated encryption (MultiFernet) and HMAC-SHA256 IBAN Lock.

Provides HKDF-SHA256 domain separation over one or more comma-separated master keys
(``KOINOHRISTA_MASTER_KEY``) for zero-downtime key rotation, with zero SQLAlchemy or
FastAPI dependencies.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
from collections.abc import Sequence
from functools import lru_cache
from typing import Any, Literal

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MASTER_KEY_ENV_VAR = "KOINOHRISTA_MASTER_KEY"

_HKDF_SALT = b"koinohrista.iam.crypto.hkdf.v1"
_IBAN_HMAC_INFO = b"koinohrista:hmac:iban_lock:v1"
_ENCRYPTION_DOMAINS: tuple[str, ...] = (
    "iban",
    "tax_id",
    "totp_secret",
    "supply_credentials",
    "field",
)
_WHITESPACE_AND_HYPHENS_RE = re.compile(r"[\s-]+")

EncryptionDomain = Literal[
    "iban",
    "tax_id",
    "totp_secret",
    "supply_credentials",
    "field",
]


class CryptoError(Exception):
    """Base exception for field encryption and IBAN integrity failures."""


class CryptoConfigurationError(CryptoError):
    """Raised when master key configuration is missing, empty, or malformed."""


class CryptoDecryptionError(CryptoError):
    """Raised when a ciphertext token cannot be verified, decrypted, or rotated."""


def normalize_iban(iban: str) -> str:
    """Normalize an IBAN by stripping whitespace/hyphens and uppercasing."""
    if not isinstance(iban, str):
        raise ValueError("IBAN must be a string.")
    cleaned = _WHITESPACE_AND_HYPHENS_RE.sub("", iban).upper()
    if not cleaned or not cleaned.isalnum() or len(cleaned) < 5 or len(cleaned) > 34:
        raise ValueError("IBAN must be an alphanumeric string between 5 and 34 characters.")
    return cleaned


def mask_iban(iban: str) -> str:
    """Return a masked IBAN preserving the first 4 and last 4 characters."""
    normalized = normalize_iban(iban)
    if len(normalized) <= 8:
        visible_tail = normalized[-4:]
        return f"{'*' * (len(normalized) - len(visible_tail))}{visible_tail}"
    return f"{normalized[:4]}{'*' * (len(normalized) - 8)}{normalized[-4:]}"


def _derive_subkey(master_key: bytes, info: bytes) -> bytes:
    """Derive a 32-byte key using HKDF-SHA256 with explicit domain info."""
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_HKDF_SALT,
        info=info,
    )
    return hkdf.derive(master_key)


def _parse_master_keys(master_keys: str | bytes | Sequence[str | bytes]) -> tuple[bytes, ...]:
    """Parse one or more master keys (comma-separated string or sequence) into bytes."""
    raw_items: list[str | bytes]
    if isinstance(master_keys, str):
        if not master_keys.strip():
            raise CryptoConfigurationError(f"{MASTER_KEY_ENV_VAR} must not be empty.")
        parts = [part.strip() for part in master_keys.split(",")]
        if any(not part for part in parts):
            raise CryptoConfigurationError(
                f"{MASTER_KEY_ENV_VAR} contains an empty key entry."
            )
        raw_items = list(parts)
    elif isinstance(master_keys, (bytes, bytearray)):
        raw_items = [bytes(master_keys)]
    elif isinstance(master_keys, Sequence):
        raw_items = list(master_keys)
    else:
        raise CryptoConfigurationError("Master keys must be a string or sequence of keys.")

    if not raw_items:
        raise CryptoConfigurationError("At least one master key is required.")

    parsed: list[bytes] = []
    for item in raw_items:
        if isinstance(item, str):
            stripped = item.strip()
            if not stripped:
                raise CryptoConfigurationError("Master key entry must not be empty.")
            key_bytes = stripped.encode("utf-8")
        elif isinstance(item, (bytes, bytearray)):
            key_bytes = bytes(item).strip()
            if not key_bytes:
                raise CryptoConfigurationError("Master key entry must not be empty.")
        else:
            raise CryptoConfigurationError("Each master key entry must be str or bytes.")
        parsed.append(key_bytes)

    return tuple(parsed)


class FieldCryptoService:
    """Domain-separated MultiFernet field encryption and HMAC-SHA256 IBAN integrity lock."""

    def __init__(self, master_keys: str | bytes | Sequence[str | bytes]) -> None:
        parsed_keys = _parse_master_keys(master_keys)
        self._key_count = len(parsed_keys)

        self._fernets: dict[str, MultiFernet] = {}
        for domain in _ENCRYPTION_DOMAINS:
            info = f"koinohrista:fernet:{domain}:v1".encode("ascii")
            domain_fernets = [
                Fernet(base64.urlsafe_b64encode(_derive_subkey(key, info)))
                for key in parsed_keys
            ]
            self._fernets[domain] = MultiFernet(domain_fernets)

        self._iban_hmac_keys: tuple[bytes, ...] = tuple(
            _derive_subkey(key, _IBAN_HMAC_INFO) for key in parsed_keys
        )

    @classmethod
    def from_env(cls, env_var: str = MASTER_KEY_ENV_VAR) -> FieldCryptoService:
        """Create a ``FieldCryptoService`` from the configured environment variable."""
        raw = os.getenv(env_var)
        if raw is None or not raw.strip():
            raise CryptoConfigurationError(
                f"Environment variable {env_var!r} is missing or empty."
            )
        return cls(raw)

    @property
    def key_count(self) -> int:
        """Return the number of active/legacy master keys loaded for rotation."""
        return self._key_count

    @staticmethod
    def normalize_iban(iban: str) -> str:
        """Normalize an IBAN by stripping whitespace/hyphens and uppercasing."""
        return normalize_iban(iban)

    @staticmethod
    def mask_iban(iban: str) -> str:
        """Return a masked IBAN preserving the first 4 and last 4 characters."""
        return mask_iban(iban)

    def encrypt_field(self, plaintext: str, *, domain: EncryptionDomain = "field") -> str:
        """Encrypt a non-empty string field under an HKDF-separated MultiFernet domain."""
        if domain not in self._fernets:
            raise ValueError(f"Unsupported encryption domain: {domain!r}")
        if not isinstance(plaintext, str) or not plaintext:
            raise ValueError("Plaintext value must be a non-empty string.")
        token_bytes = self._fernets[domain].encrypt(plaintext.encode("utf-8"))
        return token_bytes.decode("ascii")

    def decrypt_field(self, token: str, *, domain: EncryptionDomain = "field") -> str:
        """Decrypt and authenticate a MultiFernet ciphertext token for the given domain."""
        if domain not in self._fernets:
            raise ValueError(f"Unsupported encryption domain: {domain!r}")
        if not isinstance(token, str) or not token.strip():
            raise CryptoDecryptionError("Ciphertext token must be a non-empty string.")
        try:
            plaintext_bytes = self._fernets[domain].decrypt(token.strip().encode("ascii"))
        except (InvalidToken, UnicodeEncodeError, ValueError) as exc:
            raise CryptoDecryptionError(
                f"Failed to decrypt ciphertext token for domain {domain!r}."
            ) from exc
        return plaintext_bytes.decode("utf-8")

    def encrypt_iban(self, iban: str) -> str:
        """Normalize and encrypt an IBAN using the isolated ``iban`` domain."""
        normalized = normalize_iban(iban)
        return self.encrypt_field(normalized, domain="iban")

    def decrypt_iban(self, token: str) -> str:
        """Decrypt an IBAN encrypted under the ``iban`` domain."""
        return self.decrypt_field(token, domain="iban")

    def encrypt_tax_id(self, tax_id: str) -> str:
        """Trim and encrypt a tax identifier (e.g. ΑΦΜ / TIN) under ``tax_id``."""
        if not isinstance(tax_id, str) or not tax_id.strip():
            raise ValueError("Tax ID must be a non-empty string.")
        return self.encrypt_field(tax_id.strip(), domain="tax_id")

    def decrypt_tax_id(self, token: str) -> str:
        """Decrypt a tax identifier encrypted under ``tax_id``."""
        return self.decrypt_field(token, domain="tax_id")

    def encrypt_totp_secret(self, totp_secret: str) -> str:
        """Trim and encrypt a TOTP seed under the ``totp_secret`` domain."""
        if not isinstance(totp_secret, str) or not totp_secret.strip():
            raise ValueError("TOTP secret must be a non-empty string.")
        return self.encrypt_field(totp_secret.strip(), domain="totp_secret")

    def decrypt_totp_secret(self, token: str) -> str:
        """Decrypt a TOTP seed encrypted under ``totp_secret``."""
        return self.decrypt_field(token, domain="totp_secret")

    def encrypt_supply_config(self, config: dict[str, Any]) -> str:
        """Serialize and encrypt a utility supply account config under ``supply_credentials``."""
        if not isinstance(config, dict):
            raise ValueError("Supply config must be a dictionary.")
        payload = json.dumps(config, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        return self.encrypt_field(payload, domain="supply_credentials")

    def decrypt_supply_config(self, token: str) -> dict[str, Any]:
        """Decrypt and parse a utility supply account config from ``supply_credentials``."""
        raw = self.decrypt_field(token, domain="supply_credentials")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise CryptoDecryptionError(
                "Decrypted supply config is not valid JSON."
            ) from exc
        if not isinstance(parsed, dict):
            raise CryptoDecryptionError(
                "Decrypted supply config must be a JSON object."
            )
        return parsed

    def compute_iban_hmac(self, iban: str) -> str:
        """Compute the primary-key HMAC-SHA256 hex digest for a normalized IBAN."""
        normalized = normalize_iban(iban)
        return hmac.new(
            self._iban_hmac_keys[0],
            normalized.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def verify_iban_hmac(self, iban: str, expected_hmac: str) -> bool:
        """Constant-time verify an IBAN against an HMAC digest across active/legacy keys."""
        if not isinstance(iban, str) or not isinstance(expected_hmac, str):
            return False
        candidate_hex = expected_hmac.strip().lower()
        if len(candidate_hex) != 64:
            return False
        try:
            normalized = normalize_iban(iban)
        except ValueError:
            return False

        payload = normalized.encode("utf-8")
        matched = False
        for key in self._iban_hmac_keys:
            computed = hmac.new(key, payload, hashlib.sha256).hexdigest()
            if hmac.compare_digest(computed, candidate_hex):
                matched = True
        return matched

    def rotate_token(
        self,
        token: str,
        *,
        domain: EncryptionDomain | None = None,
    ) -> str:
        """Re-encrypt an older-key Fernet token under the current primary master key."""
        if not isinstance(token, str) or not token.strip():
            raise CryptoDecryptionError("Ciphertext token must be a non-empty string.")
        token_bytes = token.strip().encode("ascii")

        if domain is not None:
            if domain not in self._fernets:
                raise ValueError(f"Unsupported encryption domain: {domain!r}")
            try:
                return self._fernets[domain].rotate(token_bytes).decode("ascii")
            except (InvalidToken, ValueError) as exc:
                raise CryptoDecryptionError(
                    f"Failed to rotate ciphertext token for domain {domain!r}."
                ) from exc

        for candidate_domain in _ENCRYPTION_DOMAINS:
            try:
                return self._fernets[candidate_domain].rotate(token_bytes).decode("ascii")
            except InvalidToken:
                continue
        raise CryptoDecryptionError("Failed to rotate ciphertext token with active master keys.")


@lru_cache(maxsize=8)
def _build_cached_service(raw_master_key: str) -> FieldCryptoService:
    return FieldCryptoService(raw_master_key)


def get_field_crypto_service(*, master_key: str | None = None) -> FieldCryptoService:
    """Return a cached ``FieldCryptoService`` from ``master_key`` or ``KOINOHRISTA_MASTER_KEY``."""
    raw = master_key if master_key is not None else os.getenv(MASTER_KEY_ENV_VAR)
    if raw is None or not raw.strip():
        raise CryptoConfigurationError(
            f"Environment variable {MASTER_KEY_ENV_VAR!r} is missing or empty."
        )
    return _build_cached_service(raw)
