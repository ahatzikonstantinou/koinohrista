"""Refresh versioned public observations and review private manual submissions."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.countries.rental_policy import IndicatorMetric, IndicatorSourceProfile
from app.domain.iam import IamAuditLogRecord
from app.domain.rent import IndicatorObservationRecord
from app.engines._billing_rules import ym_from_index, ym_index
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.rent_interfaces import IndicatorRepositoryPort, IndicatorVersionConflictError
from app.repositories.rent_repo import SQLAlchemyIndicatorRepository
from app.services.indicator_fetcher import (
    MAX_INDICATOR_DOCUMENT_BYTES,
    IndicatorDocument,
    IndicatorFetchError,
    IndicatorFetcher,
    IndicatorUnavailableError,
    validate_indicator_source_url,
)
from app.services.indicator_parsers import IndicatorParseError, ParsedIndicatorObservation, parse_indicator_document

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_MANUAL_ENTITY = "indicator_value"
_SUBMITTED = "indicator_value.submitted"
_VALIDATED = "indicator_value.validated"
_VALUE_SCALE = Decimal("0.00000001")
_VALUE_LIMIT = Decimal("10000000000")
_WRITE_ATTEMPTS = 3


class IndicatorValidationError(ValueError):
    """The observation or its provenance cannot be accepted."""


class IndicatorDraftNotFoundError(LookupError):
    """No manual submission exists in the caller's organization."""


class StaleIndicatorDraftError(ValueError):
    """A public version changed after the manual value was submitted."""


@dataclass(frozen=True, slots=True)
class IndicatorRefreshResult:
    reference_period: date
    status: Literal["cached", "available", "offline", "unavailable", "needs_review"]
    observations: tuple[IndicatorObservationRecord, ...]
    missing_series: tuple[str, ...] = ()
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class ManualIndicatorValue:
    series_code: str
    reference_period: date
    published_on: date
    application_period: date
    source_url: str
    value: Decimal


def _clock(now: datetime | None) -> datetime:
    now = datetime.now(timezone.utc) if now is None else now
    if now.utcoffset() is None:
        raise IndicatorValidationError("Indicator operations require a timezone-aware clock")
    return now.astimezone(timezone.utc)


def _local_date(profile: IndicatorSourceProfile, now: datetime) -> date:
    zone = profile.schedule.time_zone
    return now.astimezone(timezone.utc if zone == "UTC" else ZoneInfo(zone)).date()


def expected_indicator_periods(
    profile: IndicatorSourceProfile, *, now: datetime | None = None, lookback_months: int = 3,
) -> tuple[date, ...]:
    """Return expected reference months, newest first, in the source's local calendar."""
    if lookback_months < 1:
        raise ValueError("Indicator lookback must be positive")
    today = _local_date(profile, _clock(now))
    expected = ym_index(today.year, today.month) - profile.schedule.publication_month_offset
    earliest = max(ym_index(1, 1), expected - lookback_months + 1)
    return tuple(date(*ym_from_index(index), 1) for index in range(expected, earliest - 1, -1))


def _require_month(period: date) -> None:
    if type(period) is not date or period.day != 1:
        raise IndicatorValidationError("Use the first day of the exact indicator month")


def _source_url(profile: IndicatorSourceProfile, source_url: str) -> str:
    try:
        return validate_indicator_source_url(profile, source_url)
    except IndicatorFetchError as exc:
        raise IndicatorValidationError(str(exc)) from exc


def _metrics(
    profile: IndicatorSourceProfile, series_codes: Collection[str] | None,
) -> dict[str, IndicatorMetric]:
    mapping = {metric.series_code: metric for metric in profile.mapping.metrics}
    if series_codes is None:
        return mapping
    if not set(series_codes) <= mapping.keys():
        raise IndicatorValidationError("The requested series does not belong to this indicator profile")
    return {code: metric for code, metric in mapping.items() if code in series_codes}


def _observation(
    profile: IndicatorSourceProfile,
    metric: IndicatorMetric,
    value: ManualIndicatorValue | ParsedIndicatorObservation,
    *,
    document_hash: str,
    parser_version: str,
    retrieved_at: datetime,
    now: datetime,
) -> IndicatorObservationRecord:
    _require_month(value.reference_period)
    _require_month(value.application_period)
    if type(value.published_on) is not date or not (
        value.reference_period <= value.published_on <= _local_date(profile, now)
    ):
        raise IndicatorValidationError("Publication date is inconsistent with the reference month or source clock")
    number = value.value
    if (
        not isinstance(number, Decimal) or not number.is_finite() or abs(number) >= _VALUE_LIMIT
        or number != number.quantize(_VALUE_SCALE) or (metric.unit == "index_points" and number <= 0)
    ):
        raise IndicatorValidationError("Indicator value is out of range or loses precision")
    stored_value = Decimal(0) if number.is_zero() else number
    return IndicatorObservationRecord(
        series_code=metric.series_code,
        reference_year=value.reference_period.year,
        reference_month=value.reference_period.month,
        version=1,
        published_on=value.published_on,
        application_year=value.application_period.year,
        application_month=value.application_period.month,
        source_url=_source_url(profile, value.source_url),
        document_hash=document_hash,
        parser_version=parser_version,
        value=stored_value.quantize(_VALUE_SCALE),
        unit=metric.unit,
        retrieved_at=retrieved_at,
        validated_at=now,
    )


def _read_month(
    repository: IndicatorRepositoryPort, period: date, series_codes: Collection[str],
) -> tuple[IndicatorObservationRecord, ...]:
    return tuple(
        row for code in series_codes
        if (row := repository.get_latest_validated_observation(code, period.year, period.month)) is not None
    )


def _store(
    repository: IndicatorRepositoryPort, observations: Sequence[IndicatorObservationRecord],
) -> tuple[IndicatorObservationRecord, ...]:
    stored = tuple(repository.store_observation(row, assign_version=True) for row in observations)
    if any(row.validated_at is None for row in stored):
        raise IndicatorValidationError("An unvalidated copy of this publication requires review")
    if any(saved.value != requested.value for saved, requested in zip(stored, observations, strict=True)):
        raise IndicatorValidationError("The stored observation differs from the submitted decimal value")
    return stored


def _manual_submission(
    audit: SQLAlchemyIAMRepository, organization_id: int, candidate_uuid: str,
) -> IamAuditLogRecord:
    submitted = audit.list_audit_logs(
        organization_id, entity_type=_MANUAL_ENTITY, entity_uuid=candidate_uuid, action=_SUBMITTED, limit=1,
    )
    if not submitted:
        raise IndicatorDraftNotFoundError("Manual indicator submission was not found")
    return submitted[0]


def _manual_input(payload: dict[str, Any]) -> ManualIndicatorValue:
    return ManualIndicatorValue(
        series_code=payload["series_code"],
        reference_period=date.fromisoformat(payload["reference_period"]),
        published_on=date.fromisoformat(payload["published_on"]),
        application_period=date.fromisoformat(payload["application_period"]),
        source_url=payload["source_url"],
        value=Decimal(payload["value"]),
    )


class IndicatorService:
    """Operate on exact reference months; database sessions never span retrieval."""

    def __init__(
        self, session_factory: Callable[[], Session], *, fetcher: IndicatorFetcher | None = None,
        online: bool = True,
    ) -> None:
        self._sessions = session_factory
        self._fetcher = IndicatorFetcher() if fetcher is None else fetcher
        self._online = online

    def check_publication(
        self, profile: IndicatorSourceProfile, period: date, *, series_codes: Collection[str] | None = None,
        refresh: bool = False, now: datetime | None = None,
    ) -> IndicatorRefreshResult:
        """Check missing observations, or explicitly retry a cached month for corrections."""
        now = _clock(now)
        _require_month(period)
        metrics = _metrics(profile, series_codes)
        with self._sessions() as session:
            cached = _read_month(SQLAlchemyIndicatorRepository(session), period, metrics)
        available = {row.series_code for row in cached}
        missing = tuple(code for code in metrics if code not in available)
        if not metrics or (not missing and not refresh):
            return IndicatorRefreshResult(period, "cached", cached)
        if not self._online:
            return IndicatorRefreshResult(period, "offline", cached, missing)
        try:
            document = self._fetcher.fetch(profile, reference_period=period)
            self.import_document(
                profile, period, document, series_codes=metrics if refresh else missing, now=now,
            )
        except IndicatorUnavailableError as exc:
            return IndicatorRefreshResult(period, "unavailable", cached, missing, str(exc))
        except (IndicatorFetchError, IndicatorParseError, IndicatorValidationError) as exc:
            return IndicatorRefreshResult(period, "needs_review", cached, missing, str(exc))
        with self._sessions() as session:
            observations = _read_month(SQLAlchemyIndicatorRepository(session), period, metrics)
        return IndicatorRefreshResult(period, "available", observations)

    def import_document(
        self, profile: IndicatorSourceProfile, period: date, document: IndicatorDocument, *,
        series_codes: Collection[str] | None = None, now: datetime | None = None,
    ) -> tuple[IndicatorObservationRecord, ...]:
        """Validate a downloaded or supplied file before atomically publishing its values."""
        now = _clock(now)
        _require_month(period)
        metrics = _metrics(profile, series_codes)
        if not metrics:
            return ()
        if not 0 < len(document.content) <= MAX_INDICATOR_DOCUMENT_BYTES:
            raise IndicatorValidationError("Indicator file is empty or exceeds the size limit")
        parsed = parse_indicator_document(profile, document, reference_period=period)
        rows = [row for row in parsed if row.series_code in metrics]
        if len(rows) != len(metrics) or {row.series_code for row in rows} != metrics.keys():
            raise IndicatorValidationError("The document must contain each requested series once")
        records = []
        for row in rows:
            metric = metrics[row.series_code]
            if (row.reference_period, row.unit, row.value_kind) != (period, metric.unit, metric.value_kind):
                raise IndicatorValidationError("Indicator period, unit or kind differs from the requested mapping")
            records.append(_observation(
                profile, metric, row,
                document_hash=row.document_hash, parser_version=row.parser_version,
                retrieved_at=_clock(row.retrieved_at), now=now,
            ))
        for attempt in range(_WRITE_ATTEMPTS):
            try:
                with self._sessions() as session, session.begin():
                    return _store(SQLAlchemyIndicatorRepository(session), records)
            except IndicatorVersionConflictError:
                if attempt == _WRITE_ATTEMPTS - 1:
                    raise
        raise AssertionError("Publication retry loop did not finish")

    def submit_manual_value(
        self, profile: IndicatorSourceProfile, organization_id: int, value: ManualIndicatorValue, *,
        actor_user_id: int, now: datetime | None = None,
    ) -> str:
        """Keep the supplied value and its provenance in the organization's private audit log."""
        now = _clock(now)
        metric = _metrics(profile, (value.series_code,))[value.series_code]
        record = _observation(
            profile, metric, value, document_hash="pending", parser_version="manual:1", retrieved_at=now, now=now,
        )
        candidate_uuid = str(uuid4())
        with self._sessions() as session, session.begin():
            repository = SQLAlchemyIndicatorRepository(session)
            latest = repository.get_latest_validated_observation(value.series_code, record.reference_year, record.reference_month)
            SQLAlchemyIAMRepository(session).append_audit_log(IamAuditLogRecord(
                organization_id=organization_id, actor_user_id=actor_user_id, entity_type=_MANUAL_ENTITY,
                entity_uuid=candidate_uuid, action=_SUBMITTED, created_at=now,
                new_value_json={
                    "source_code": profile.source_code, "series_code": record.series_code,
                    "reference_period": value.reference_period.isoformat(), "published_on": record.published_on.isoformat(),
                    "application_period": value.application_period.isoformat(), "source_url": record.source_url,
                    "value": str(record.value), "base_version": latest.version if latest else None,
                },
            ))
        return candidate_uuid

    def get_manual_value(self, organization_id: int, candidate_uuid: str) -> ManualIndicatorValue:
        """Return the original submission within its organization for review."""
        with self._sessions() as session:
            submission = _manual_submission(SQLAlchemyIAMRepository(session), organization_id, candidate_uuid)
            return _manual_input(submission.new_value_json or {})

    def validate_manual_value(
        self, profile: IndicatorSourceProfile, organization_id: int, candidate_uuid: str, *,
        actor_user_id: int, now: datetime | None = None,
    ) -> IndicatorObservationRecord:
        """Publish a reviewed submission exactly once and audit the validation."""
        now = _clock(now)
        for attempt in range(_WRITE_ATTEMPTS):
            try:
                with self._sessions() as session, session.begin():
                    return self._validate_manual(session, profile, organization_id, candidate_uuid, actor_user_id, now)
            except IndicatorVersionConflictError:
                if attempt == _WRITE_ATTEMPTS - 1:
                    raise
        raise AssertionError("Manual validation retry loop did not finish")

    @staticmethod
    def _validate_manual(
        session: Session, profile: IndicatorSourceProfile, organization_id: int, candidate_uuid: str,
        actor_user_id: int, now: datetime,
    ) -> IndicatorObservationRecord:
        # Serialize review/replay within the organization, including on SQLite.
        audit = SQLAlchemyIAMRepository(session)
        if not audit.lock_active_organization(organization_id):
            raise IndicatorDraftNotFoundError("Manual indicator submission was not found")
        scope = {"entity_type": _MANUAL_ENTITY, "entity_uuid": candidate_uuid, "limit": 1}
        submitted = _manual_submission(audit, organization_id, candidate_uuid)
        payload = dict(submitted.new_value_json or {})
        if payload.pop("source_code") != profile.source_code:
            raise IndicatorValidationError("Manual submission was made for a different source profile")
        base_version = payload.pop("base_version")
        value = _manual_input(payload)
        metric = _metrics(profile, (value.series_code,))[value.series_code]
        digest = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        record = _observation(
            profile, metric, value, document_hash=digest, parser_version="manual:1",
            retrieved_at=_clock(submitted.created_at), now=now,
        )
        repository = SQLAlchemyIndicatorRepository(session)
        key = (record.series_code, record.reference_year, record.reference_month)
        if audit.list_audit_logs(organization_id, action=_VALIDATED, **scope):
            existing = repository.get_observation_by_document(*key, digest)
            if existing is None:
                raise IndicatorValidationError("Reviewed manual publication is missing")
            return existing
        latest = repository.get_latest_validated_observation(*key)
        if (latest.version if latest else None) != base_version:
            raise StaleIndicatorDraftError("The published series changed during manual review")
        stored, = _store(repository, (record,))
        if stored.version > (base_version or 0) + 1:
            raise StaleIndicatorDraftError("The published series changed during manual review")
        audit.append_audit_log(IamAuditLogRecord(
            organization_id=organization_id, actor_user_id=actor_user_id, entity_type=_MANUAL_ENTITY,
            entity_uuid=candidate_uuid, action=_VALIDATED, created_at=now,
            new_value_json={"observation_uuid": stored.public_uuid},
        ))
        return stored
