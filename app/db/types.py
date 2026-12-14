"""DB-agnostic SQLAlchemy TypeDecorators for monetary amounts, UTC datetimes, and UUID strings."""

from __future__ import annotations

import math
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from sqlalchemy import DateTime, Numeric, String
from sqlalchemy.types import TypeDecorator


class MoneyDecimal(TypeDecorator[Decimal]):
    """DB-agnostic monetary/share decimal type backed by SQL NUMERIC(precision, scale).

    Accepts Decimal, int, str, or finite float on bind and always returns a quantized
    Decimal on both SQLite and PostgreSQL.
    """

    impl = Numeric
    cache_ok = True

    def __init__(self, precision: int = 14, scale: int = 4) -> None:
        if precision <= 0:
            raise ValueError(f"precision must be positive, got {precision}")
        if scale < 0 or scale > precision:
            raise ValueError(f"scale must be between 0 and precision ({precision}), got {scale}")
        self.precision = precision
        self.scale = scale
        self._quantizer = Decimal(10) ** -scale
        super().__init__(precision=precision, scale=scale, asdecimal=True)

    def _coerce(self, value: Decimal | int | float | str) -> Decimal:
        if isinstance(value, bool):
            raise TypeError("MoneyDecimal cannot accept boolean values")
        if isinstance(value, Decimal):
            dec = value
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError(f"MoneyDecimal cannot accept non-finite float: {value!r}")
            dec = Decimal(str(value))
        elif isinstance(value, int):
            dec = Decimal(value)
        elif isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError("MoneyDecimal cannot accept an empty string")
            try:
                dec = Decimal(stripped)
            except InvalidOperation as exc:
                raise ValueError(f"Invalid MoneyDecimal string: {value!r}") from exc
        else:
            raise TypeError(f"MoneyDecimal expected Decimal, int, float, or str, got {type(value).__name__}")

        if not dec.is_finite():
            raise ValueError(f"MoneyDecimal cannot accept non-finite Decimal: {dec!r}")
        return dec.quantize(self._quantizer, rounding=ROUND_HALF_UP)

    def process_bind_param(self, value: Decimal | int | float | str | None, dialect) -> Decimal | None:
        if value is None:
            return None
        return self._coerce(value)

    def process_result_value(self, value: Decimal | int | float | str | None, dialect) -> Decimal | None:
        if value is None:
            return None
        return self._coerce(value)


class UTCDateTime(TypeDecorator[datetime]):
    """DB-agnostic UTC datetime type backed by DateTime(timezone=True).

    Naive datetimes on input are interpreted as UTC; timezone-aware datetimes are
    converted to UTC. Always returns timezone-aware UTC datetimes on read.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if not isinstance(value, datetime):
            raise TypeError(f"UTCDateTime expected datetime, got {type(value).__name__}")
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            dt_utc = value.replace(tzinfo=timezone.utc)
        else:
            dt_utc = value.astimezone(timezone.utc)

        if dialect.name in {"sqlite", "mysql", "mariadb"}:
            return dt_utc.replace(tzinfo=None)
        return dt_utc

    def process_result_value(self, value: datetime | str | None, dialect) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if not isinstance(value, datetime):
            raise TypeError(f"UTCDateTime expected datetime from DB, got {type(value).__name__}")
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class UUIDString(TypeDecorator[str]):
    """DB-agnostic UUID string type backed by String(36).

    Validates uuid.UUID or UUID strings and normalizes to lowercase 36-char string.
    """

    impl = String(36)
    cache_ok = True

    @staticmethod
    def _normalize(value: uuid.UUID | str) -> str:
        if isinstance(value, uuid.UUID):
            return str(value).lower()
        if isinstance(value, str):
            stripped = value.strip()
            try:
                parsed = uuid.UUID(stripped)
            except ValueError as exc:
                raise ValueError(f"Invalid UUID value: {value!r}") from exc
            return str(parsed).lower()
        raise TypeError(f"UUIDString expected uuid.UUID or str, got {type(value).__name__}")

    def process_bind_param(self, value: uuid.UUID | str | None, dialect) -> str | None:
        if value is None:
            return None
        return self._normalize(value)

    def process_result_value(self, value: uuid.UUID | str | None, dialect) -> str | None:
        if value is None:
            return None
        return self._normalize(value)
