"""Abstract base contracts, DTOs, and masking helpers for pluggable bill connectors.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

ConnectorStatus = Literal[
    "ok",
    "no_new_bill",
    "blocked_captcha",
    "parse_error",
    "disabled",
]

CONNECTOR_STATUSES: tuple[str, ...] = (
    "ok",
    "no_new_bill",
    "blocked_captcha",
    "parse_error",
    "disabled",
)


class BillConnectorError(Exception):
    """Base exception for pluggable bill connector configuration and registry errors."""


class ConnectorConfigError(BillConnectorError, ValueError):
    """Raised when connector configuration or credentials fail structural validation."""


class UnknownBillConnectorError(BillConnectorError, LookupError):
    """Raised when a requested ``provider_code`` is not registered."""


def mask_secret_value(
    value: str | None,
    *,
    visible_prefix: int = 0,
    visible_suffix: int = 0,
    mask_char: str = "*",
) -> str:
    """Mask sensitive identifier or credential text while preserving optional prefix/suffix."""
    if value is None:
        return ""
    cleaned = str(value).strip()
    if not cleaned:
        return ""
    prefix = max(0, visible_prefix)
    suffix = max(0, visible_suffix)
    if len(cleaned) <= prefix + suffix:
        return mask_char * max(len(cleaned), 4)
    masked_len = len(cleaned) - prefix - suffix
    head = cleaned[:prefix] if prefix else ""
    tail = cleaned[-suffix:] if suffix else ""
    return f"{head}{mask_char * masked_len}{tail}"


@dataclass(frozen=True, slots=True)
class ConnectorAttachment:
    """Immutable binary attachment fetched by a bill connector for ingestion."""

    filename: str
    content: bytes
    content_type: str | None = None
    external_bill_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.filename, str) or not self.filename.strip():
            raise ValueError("Attachment filename must be a non-empty string.")
        object.__setattr__(self, "filename", self.filename.strip())

        if isinstance(self.content, bytearray):
            object.__setattr__(self, "content", bytes(self.content))
        elif not isinstance(self.content, bytes):
            raise TypeError("Attachment content must be bytes.")

        if self.content_type is not None:
            cleaned_ct = str(self.content_type).strip() or None
            object.__setattr__(self, "content_type", cleaned_ct)

        if self.external_bill_id is not None:
            cleaned_id = str(self.external_bill_id).strip() or None
            object.__setattr__(self, "external_bill_id", cleaned_id)


@dataclass(frozen=True, slots=True)
class ConnectorResult:
    """Standardized outcome returned by ``BaseBillConnector.fetch_bills``."""

    status: ConnectorStatus
    external_bill_id: str | None = None
    attachments: tuple[ConnectorAttachment, ...] = ()
    error_message: str | None = None

    def __post_init__(self) -> None:
        if self.status not in CONNECTOR_STATUSES:
            raise ValueError(
                f"Invalid connector status {self.status!r}; expected one of {CONNECTOR_STATUSES}."
            )

        if self.external_bill_id is not None:
            cleaned_id = str(self.external_bill_id).strip() or None
            object.__setattr__(self, "external_bill_id", cleaned_id)

        if self.error_message is not None:
            cleaned_err = str(self.error_message).strip() or None
            object.__setattr__(self, "error_message", cleaned_err)

        raw_attachments: Iterable[ConnectorAttachment] = self.attachments or ()
        normalized_attachments = tuple(raw_attachments)
        for item in normalized_attachments:
            if not isinstance(item, ConnectorAttachment):
                raise TypeError(
                    f"Expected ConnectorAttachment item, got {type(item).__name__}."
                )
        object.__setattr__(self, "attachments", normalized_attachments)


class BaseBillConnector(ABC):
    """Abstract contract for country-aware utility portal, API, and email bill connectors."""

    default_supply_category: str = "general"
    source_type: str = "provider_api"

    @property
    @abstractmethod
    def provider_code(self) -> str:
        """Unique lowercase connector identifier (e.g. ``'gr_dei_common'``, ``'email_imap'``)."""

    @property
    @abstractmethod
    def supported_countries(self) -> tuple[str, ...]:
        """Supported ISO country codes (e.g. ``('GR',)``) or ``('*',)`` for global connectors."""

    def supports_country(self, country_code: str) -> bool:
        """Return ``True`` if this connector is available for ``country_code`` (or wildcard ``*``)."""
        if not isinstance(country_code, str):
            return False
        normalized = country_code.strip().upper()
        if not normalized:
            return False
        supported = {str(code).strip().upper() for code in self.supported_countries}
        return "*" in supported or normalized in supported

    def validate_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        """Validate and normalize connector configuration before encryption/storage or polling."""
        if not isinstance(config, Mapping):
            raise ConnectorConfigError("Connector config must be a JSON object mapping.")
        return dict(config)

    @abstractmethod
    def fetch_bills(
        self,
        config: Mapping[str, Any],
        *,
        last_external_bill_id: str | None = None,
    ) -> ConnectorResult:
        """Poll the external portal/inbox and return downloaded bill attachments or status."""

    @abstractmethod
    def mask_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        """Return a redacted copy of ``config`` safe for API responses and UI display."""


__all__ = [
    "BaseBillConnector",
    "BillConnectorError",
    "CONNECTOR_STATUSES",
    "ConnectorAttachment",
    "ConnectorConfigError",
    "ConnectorResult",
    "ConnectorStatus",
    "UnknownBillConnectorError",
    "mask_secret_value",
]
