"""Pluggable 2-Tier OCR & deterministic bill extraction package.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from app.plugins.ocr.gemini_provider import (
    DEFAULT_GEMINI_BASE_URL,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_GEMINI_TIMEOUT,
    DEFENSIVE_SYSTEM_PROMPT,
    GEMINI_API_KEY_ENV_VAR,
    GEMINI_BILL_RESPONSE_SCHEMA,
    GEMINI_OCR_MODEL_ENV_VAR,
    GeminiOcrProvider,
)
from app.plugins.ocr.interfaces import (
    DEFAULT_TIER1_SUFFICIENCY_CONFIDENCE,
    BaseOcrProvider,
    ExtractedBillData,
    OcrError,
    OcrExtractionFailedError,
    OcrExtractionResult,
    OcrProviderUnavailableError,
    OcrQuotaExceededError,
    OcrValidationWarning,
    ParserTier,
)
from app.plugins.ocr.local_provider import (
    DEFAULT_TESSERACT_CMD,
    DEFAULT_TESSERACT_LANGUAGES,
    DEFAULT_TESSERACT_TIMEOUT_SECONDS,
    DisabledOcrProvider,
    LocalOcrProvider,
)
from app.plugins.ocr.tier1_deterministic import Tier1DeterministicParser

if TYPE_CHECKING:
    import httpx

DEFAULT_OCR_PROVIDER: str = "disabled"
OCR_PROVIDER_ENV_VAR: str = "OCR_PROVIDER"


def create_ocr_provider(
    provider_name: str | None = None,
    *,
    api_key: str | None = None,
    model: str | None = None,
    base_url: str = DEFAULT_GEMINI_BASE_URL,
    timeout: float | httpx.Timeout | None = None,
    transport: httpx.BaseTransport | None = None,
    tesseract_cmd: str = DEFAULT_TESSERACT_CMD,
    tesseract_languages: str = DEFAULT_TESSERACT_LANGUAGES,
    tesseract_timeout_seconds: float = DEFAULT_TESSERACT_TIMEOUT_SECONDS,
) -> BaseOcrProvider:
    """Instantiate a Tier 2 ``BaseOcrProvider`` from an explicit name or ``OCR_PROVIDER`` env var.

    Supported values:
    - ``"disabled"`` (default, aliases ``"none"``, ``"off"``) -> ``DisabledOcrProvider``
    - ``"local"`` (alias ``"tesseract"``) -> ``LocalOcrProvider``
    - ``"gemini"`` (aliases ``"gemini_flash_lite"``, ``"gemini-2.5-flash-lite"``) -> ``GeminiOcrProvider``
    """
    raw_name = (
        provider_name
        if provider_name is not None
        else os.getenv(OCR_PROVIDER_ENV_VAR, DEFAULT_OCR_PROVIDER)
    )
    normalized = (raw_name or "").strip().lower() or DEFAULT_OCR_PROVIDER

    if normalized in ("disabled", "none", "off"):
        return DisabledOcrProvider()
    if normalized in ("local", "tesseract"):
        return LocalOcrProvider(
            tesseract_cmd=tesseract_cmd,
            languages=tesseract_languages,
            timeout_seconds=tesseract_timeout_seconds,
        )
    if normalized in ("gemini", "gemini_flash_lite", "gemini-2.5-flash-lite"):
        return GeminiOcrProvider(
            api_key=api_key,
            model=model,
            base_url=base_url,
            timeout=timeout,
            transport=transport,
        )
    raise ValueError(
        f"Unsupported OCR provider: {raw_name!r}. Expected 'gemini', 'local', or 'disabled'."
    )


__all__ = [
    "BaseOcrProvider",
    "DEFAULT_GEMINI_BASE_URL",
    "DEFAULT_GEMINI_MODEL",
    "DEFAULT_GEMINI_TIMEOUT",
    "DEFAULT_OCR_PROVIDER",
    "DEFAULT_TESSERACT_CMD",
    "DEFAULT_TESSERACT_LANGUAGES",
    "DEFAULT_TESSERACT_TIMEOUT_SECONDS",
    "DEFAULT_TIER1_SUFFICIENCY_CONFIDENCE",
    "DEFENSIVE_SYSTEM_PROMPT",
    "DisabledOcrProvider",
    "ExtractedBillData",
    "GEMINI_API_KEY_ENV_VAR",
    "GEMINI_BILL_RESPONSE_SCHEMA",
    "GEMINI_OCR_MODEL_ENV_VAR",
    "GeminiOcrProvider",
    "LocalOcrProvider",
    "OCR_PROVIDER_ENV_VAR",
    "OcrError",
    "OcrExtractionFailedError",
    "OcrExtractionResult",
    "OcrProviderUnavailableError",
    "OcrQuotaExceededError",
    "OcrValidationWarning",
    "ParserTier",
    "Tier1DeterministicParser",
    "create_ocr_provider",
]
