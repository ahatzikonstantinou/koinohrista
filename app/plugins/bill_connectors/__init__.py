"""Pluggable country-aware bill connector registry and public package exports.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import re

from app.plugins.bill_connectors.base import (
    CONNECTOR_STATUSES,
    BaseBillConnector,
    BillConnectorError,
    ConnectorAttachment,
    ConnectorConfigError,
    ConnectorResult,
    ConnectorStatus,
    UnknownBillConnectorError,
    mask_secret_value,
)
from app.plugins.bill_connectors.email_imap import (
    DEFAULT_IMAP_FOLDER,
    DEFAULT_IMAP_PORT,
    DEFAULT_MAX_SCAN_MESSAGES,
    MAX_IMAP_BATCH_ATTACHMENTS,
    EmailImapConnector,
)
from app.plugins.bill_connectors.gr_dei_common import (
    DEFAULT_DEI_COMMON_ENDPOINT_URL,
    DEI_CONTRACT_NUMBER_DIGITS,
    GrDeiCommonConnector,
)
from app.plugins.bill_connectors.gr_eydap_common import (
    DEFAULT_EYDAP_COMMON_ENDPOINT_URL,
    EYDAP_AM_PREFIX_DIGITS,
    GrEydapCommonConnector,
)
from app.plugins.bill_connectors.ssrf import (
    DEFAULT_ALLOWED_SCHEMES,
    DEFAULT_CONNECTOR_TIMEOUT_SECONDS,
    DEFAULT_MAX_REDIRECTS,
    SsrfBlockedError,
    create_safe_httpx_client,
    make_ssrf_redirect_hook,
    make_ssrf_request_hook,
    ssrf_redirect_event_hook,
    ssrf_request_event_hook,
    validate_public_host,
    validate_public_url,
)

_PROVIDER_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{1,62}[a-z0-9]$|^[a-z0-9]{2,64}$")
_COUNTRY_FILTER_RE = re.compile(r"^(\*|[A-Za-z]{2,4})$")


def _normalize_provider_code(provider_code: str) -> str:
    if not isinstance(provider_code, str):
        raise ValueError("provider_code must be a string.")
    cleaned = provider_code.strip().lower()
    if not _PROVIDER_CODE_RE.match(cleaned):
        raise ValueError(
            f"Invalid provider_code {provider_code!r}; expected lowercase alphanumeric/underscore/dot/dash."
        )
    return cleaned


def _normalize_country_filter(country_code: str) -> str:
    if not isinstance(country_code, str):
        raise ValueError("country_code must be a string.")
    cleaned = country_code.strip().upper()
    if not _COUNTRY_FILTER_RE.match(cleaned):
        raise ValueError(
            f"Invalid country_code {country_code!r}; expected 2-4 letter ISO code or '*'."
        )
    return cleaned


class BillConnectorRegistry:
    """In-memory registry for pluggable ``BaseBillConnector`` implementations."""

    def __init__(self) -> None:
        self._connectors: dict[str, BaseBillConnector] = {}

    def register(
        self,
        connector: BaseBillConnector | type[BaseBillConnector],
        *,
        overwrite: bool = False,
    ) -> BaseBillConnector:
        """Register a ``BaseBillConnector`` instance or zero-arg subclass."""
        instance = connector() if isinstance(connector, type) else connector
        if not isinstance(instance, BaseBillConnector):
            raise TypeError(
                f"Expected BaseBillConnector instance or subclass, got {type(connector).__name__}."
            )

        code = _normalize_provider_code(instance.provider_code)
        countries = tuple(instance.supported_countries)
        if not countries:
            raise ValueError(
                f"Connector {code!r} must declare at least one entry in supported_countries."
            )
        for entry in countries:
            _normalize_country_filter(str(entry))

        if code in self._connectors and not overwrite:
            raise ValueError(f"Bill connector {code!r} is already registered.")
        self._connectors[code] = instance
        return instance

    def unregister(self, provider_code: str) -> bool:
        """Remove a connector by ``provider_code``; returns ``True`` if present."""
        code = _normalize_provider_code(provider_code)
        return self._connectors.pop(code, None) is not None

    def get(self, provider_code: str) -> BaseBillConnector:
        """Retrieve a registered connector by ``provider_code``."""
        code = _normalize_provider_code(provider_code)
        connector = self._connectors.get(code)
        if connector is None:
            raise UnknownBillConnectorError(f"Unknown bill connector: {code!r}")
        return connector

    def list_all(self) -> list[BaseBillConnector]:
        """Return all registered connectors sorted deterministically by ``provider_code``."""
        return [self._connectors[key] for key in sorted(self._connectors)]

    def list_for_country(self, country_code: str | None = None) -> list[BaseBillConnector]:
        """Return connectors supporting ``country_code`` (or all when ``None``)."""
        all_connectors = self.list_all()
        if country_code is None:
            return all_connectors
        normalized = _normalize_country_filter(country_code)
        if normalized == "*":
            return all_connectors
        return [c for c in all_connectors if c.supports_country(normalized)]

    def clear(self) -> None:
        """Remove all registered connectors (mainly for isolated tests)."""
        self._connectors.clear()


DEFAULT_CONNECTOR_REGISTRY = BillConnectorRegistry()
DEFAULT_CONNECTOR_REGISTRY.register(GrDeiCommonConnector)
DEFAULT_CONNECTOR_REGISTRY.register(GrEydapCommonConnector)
DEFAULT_CONNECTOR_REGISTRY.register(EmailImapConnector)


def register_connector(
    connector: BaseBillConnector | type[BaseBillConnector],
    *,
    overwrite: bool = False,
) -> BaseBillConnector:
    """Register a bill connector in the default global registry."""
    return DEFAULT_CONNECTOR_REGISTRY.register(connector, overwrite=overwrite)


def unregister_connector(provider_code: str) -> bool:
    """Unregister a bill connector from the default global registry."""
    return DEFAULT_CONNECTOR_REGISTRY.unregister(provider_code)


def get_connector(provider_code: str) -> BaseBillConnector:
    """Fetch a bill connector by ``provider_code`` from the default global registry."""
    return DEFAULT_CONNECTOR_REGISTRY.get(provider_code)


def list_connectors() -> list[BaseBillConnector]:
    """List all bill connectors registered in the default global registry."""
    return DEFAULT_CONNECTOR_REGISTRY.list_all()


def list_connectors_for_country(country_code: str | None = None) -> list[BaseBillConnector]:
    """List registered bill connectors compatible with ``country_code`` (including ``'*'``)."""
    return DEFAULT_CONNECTOR_REGISTRY.list_for_country(country_code)


__all__ = [
    "BaseBillConnector",
    "BillConnectorError",
    "BillConnectorRegistry",
    "CONNECTOR_STATUSES",
    "ConnectorAttachment",
    "ConnectorConfigError",
    "ConnectorResult",
    "ConnectorStatus",
    "DEFAULT_ALLOWED_SCHEMES",
    "DEFAULT_CONNECTOR_REGISTRY",
    "DEFAULT_CONNECTOR_TIMEOUT_SECONDS",
    "DEFAULT_DEI_COMMON_ENDPOINT_URL",
    "DEFAULT_EYDAP_COMMON_ENDPOINT_URL",
    "DEFAULT_IMAP_FOLDER",
    "DEFAULT_IMAP_PORT",
    "DEFAULT_MAX_REDIRECTS",
    "DEFAULT_MAX_SCAN_MESSAGES",
    "DEI_CONTRACT_NUMBER_DIGITS",
    "EYDAP_AM_PREFIX_DIGITS",
    "EmailImapConnector",
    "GrDeiCommonConnector",
    "GrEydapCommonConnector",
    "MAX_IMAP_BATCH_ATTACHMENTS",
    "SsrfBlockedError",
    "UnknownBillConnectorError",
    "create_safe_httpx_client",
    "get_connector",
    "list_connectors",
    "list_connectors_for_country",
    "make_ssrf_redirect_hook",
    "make_ssrf_request_hook",
    "mask_secret_value",
    "register_connector",
    "ssrf_redirect_event_hook",
    "ssrf_request_event_hook",
    "unregister_connector",
    "validate_public_host",
    "validate_public_url",
]
