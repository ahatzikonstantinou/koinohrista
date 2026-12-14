"""Greek EYDAP public common-area water bill connector (``gr_eydap_common``).

Polls EYDAP's public bill lookup using the first 7 digits of the Customer Registry
Number (7 πρώτα ψηφία Α.Μ.) via SSRF-guarded ``httpx`` (timeout 15.0s, zero headless
browser, strict anti-CAPTCHA policy).
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import httpx

from app.plugins.bill_connectors._portal_helpers import (
    MAX_CONNECTOR_ATTACHMENT_BYTES,
    poll_public_bill_portal,
)
from app.plugins.bill_connectors.base import (
    BaseBillConnector,
    ConnectorConfigError,
    ConnectorResult,
    mask_secret_value,
)
from app.plugins.bill_connectors.ssrf import DEFAULT_CONNECTOR_TIMEOUT_SECONDS

DEFAULT_EYDAP_COMMON_ENDPOINT_URL: str = "https://www.eydap.gr/api/public/common-bills"
EYDAP_AM_PREFIX_DIGITS: int = 7
_EYDAP_AM_PREFIX_RE = re.compile(r"^[0-9]{7}$")


class GrEydapCommonConnector(BaseBillConnector):
    """Pluggable connector for Greek EYDAP common-area water bills (first 7 digits of A.M.)."""

    default_supply_category: str = "water"
    source_type: str = "provider_api"
    config_fields: tuple[str, ...] = ("am_prefix",)

    def __init__(
        self,
        *,
        endpoint_url: str = DEFAULT_EYDAP_COMMON_ENDPOINT_URL,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DEFAULT_CONNECTOR_TIMEOUT_SECONDS,
        max_attachment_bytes: int = MAX_CONNECTOR_ATTACHMENT_BYTES,
    ) -> None:
        if not isinstance(endpoint_url, str) or not endpoint_url.strip():
            raise ValueError("endpoint_url must be a non-empty string.")
        if timeout <= 0:
            raise ValueError("timeout must be strictly positive.")
        if max_attachment_bytes <= 0:
            raise ValueError("max_attachment_bytes must be strictly positive.")
        self._endpoint_url = endpoint_url.strip()
        self._transport = transport
        self._timeout = float(timeout)
        self._max_attachment_bytes = int(max_attachment_bytes)

    @property
    def provider_code(self) -> str:
        return "gr_eydap_common"

    @property
    def supported_countries(self) -> tuple[str, ...]:
        return ("GR",)

    @property
    def endpoint_url(self) -> str:
        return self._endpoint_url

    @property
    def timeout(self) -> float:
        return self._timeout

    def validate_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        """Validate that ``am_prefix`` (or alias ``registry_prefix``) is an exact 7-digit ASCII string."""
        base = super().validate_config(config)
        raw = base.get("am_prefix")
        if raw is None and "registry_prefix" in base:
            raw = base.get("registry_prefix")
        if not isinstance(raw, str):
            raise ConnectorConfigError(
                "gr_eydap_common requires 'am_prefix' as a 7-digit string."
            )
        cleaned = raw.strip()
        if not _EYDAP_AM_PREFIX_RE.fullmatch(cleaned):
            raise ConnectorConfigError(
                f"Invalid EYDAP am_prefix: expected exactly {EYDAP_AM_PREFIX_DIGITS} ASCII digits (0-9)."
            )
        return {"am_prefix": cleaned}

    def mask_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        """Return masked ``am_prefix`` preserving only the first 3 digits (e.g. ``123****``)."""
        raw: Any = None
        if isinstance(config, Mapping):
            raw = config.get("am_prefix")
            if raw is None and "registry_prefix" in config:
                raw = config.get("registry_prefix")
        text = str(raw) if raw is not None and not isinstance(raw, bool) else None
        return {
            "am_prefix": mask_secret_value(text, visible_prefix=3),
        }

    def fetch_bills(
        self,
        config: Mapping[str, Any],
        *,
        last_external_bill_id: str | None = None,
    ) -> ConnectorResult:
        """Fetch latest common-area EYDAP bill PDF without bypassing any CAPTCHA/WAF protection."""
        validated = self.validate_config(config)
        am_prefix = validated["am_prefix"]
        return poll_public_bill_portal(
            endpoint_url=self._endpoint_url,
            query_params={"am_prefix": am_prefix},
            default_filename_prefix="eydap_common",
            last_external_bill_id=last_external_bill_id,
            transport=self._transport,
            timeout=self._timeout,
            max_bytes=self._max_attachment_bytes,
            sensitive_values=(am_prefix,),
        )


__all__ = [
    "DEFAULT_EYDAP_COMMON_ENDPOINT_URL",
    "EYDAP_AM_PREFIX_DIGITS",
    "GrEydapCommonConnector",
]
