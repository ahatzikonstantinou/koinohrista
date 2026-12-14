"""Greek PPC/DEI public common-area electricity bill connector (``gr_dei_common``).

Polls DEI's public bill lookup using the 12-digit Contract Number (Αρ. Συμβολαίου)
via SSRF-guarded ``httpx`` (timeout 15.0s, zero headless browser, strict anti-CAPTCHA policy).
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

DEFAULT_DEI_COMMON_ENDPOINT_URL: str = "https://ebill.dei.gr/api/public/common-bills"
DEI_CONTRACT_NUMBER_DIGITS: int = 12
_DEI_CONTRACT_RE = re.compile(r"^[0-9]{12}$")


class GrDeiCommonConnector(BaseBillConnector):
    """Pluggable connector for Greek DEI/PPC common-area electricity bills (12-digit contract)."""

    default_supply_category: str = "electricity"
    source_type: str = "provider_api"
    config_fields: tuple[str, ...] = ("contract_number",)

    def __init__(
        self,
        *,
        endpoint_url: str = DEFAULT_DEI_COMMON_ENDPOINT_URL,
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
        return "gr_dei_common"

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
        """Validate that ``contract_number`` is an exact 12-digit ASCII string."""
        base = super().validate_config(config)
        raw = base.get("contract_number")
        if not isinstance(raw, str):
            raise ConnectorConfigError(
                "gr_dei_common requires 'contract_number' as a 12-digit string."
            )
        cleaned = raw.strip()
        if not _DEI_CONTRACT_RE.fullmatch(cleaned):
            raise ConnectorConfigError(
                f"Invalid DEI contract_number: expected exactly {DEI_CONTRACT_NUMBER_DIGITS} ASCII digits (0-9)."
            )
        return {"contract_number": cleaned}

    def mask_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        """Return masked ``contract_number`` preserving only the first 4 digits (e.g. ``1234********``)."""
        raw: Any = config.get("contract_number") if isinstance(config, Mapping) else None
        text = str(raw) if raw is not None and not isinstance(raw, bool) else None
        return {
            "contract_number": mask_secret_value(text, visible_prefix=4),
        }

    def fetch_bills(
        self,
        config: Mapping[str, Any],
        *,
        last_external_bill_id: str | None = None,
    ) -> ConnectorResult:
        """Fetch latest common-area DEI bill PDF without bypassing any CAPTCHA/WAF protection."""
        validated = self.validate_config(config)
        contract_number = validated["contract_number"]
        return poll_public_bill_portal(
            endpoint_url=self._endpoint_url,
            query_params={"contract_number": contract_number},
            default_filename_prefix="dei_common",
            last_external_bill_id=last_external_bill_id,
            transport=self._transport,
            timeout=self._timeout,
            max_bytes=self._max_attachment_bytes,
            sensitive_values=(contract_number,),
        )


__all__ = [
    "DEFAULT_DEI_COMMON_ENDPOINT_URL",
    "DEI_CONTRACT_NUMBER_DIGITS",
    "GrDeiCommonConnector",
]
