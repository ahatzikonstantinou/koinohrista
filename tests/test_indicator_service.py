from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from threading import Barrier, Event

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.countries.rental_policy import parse_indicator_source_profiles
from app.countries.registry import CountryRegistry
from app.db.models import IamOrganization, IamUser
from app.db.models.building import Lease
from app.db.models.rent import IndicatorObservation, RentCharge
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.rent_interfaces import IndicatorVersionConflictError
from app.repositories.rent_repo import SQLAlchemyIndicatorRepository
from app.scheduler import PeriodicJob, build_indicator_jobs, run_periodic_jobs
from app.services.indicator_fetcher import IndicatorDocument, IndicatorFetcher
from app.services.indicator_parsers import IndicatorParseError
from app.services.indicator_service import (
    IndicatorDraftNotFoundError,
    IndicatorService,
    IndicatorValidationError,
    ManualIndicatorValue,
    StaleIndicatorDraftError,
    expected_indicator_periods,
)

NOW = datetime(2025, 8, 10, tzinfo=timezone.utc)
REFERENCE = date(2025, 7, 1)
APPLICATION = date(2025, 8, 1)
PUBLISHED = date(2025, 8, 8)
URL = "https://stats.example.org/cpi"


@pytest.fixture
def sessions(db_engine):
    return sessionmaker(bind=db_engine, expire_on_commit=False)


@pytest.fixture
def profile():
    profile, = parse_indicator_source_profiles([{
        "source_code": "STATISTICS_OFFICE",
        "series_code": "CPI",
        "official_url": URL,
        "allowed_hosts": ["stats.example.org"],
        "schedule": {"publication_month_offset": 1, "poll_interval_hours": 24, "time_zone": "UTC"},
        "discovery": {"kind": "direct"},
        "format": "json",
        "parser": "json",
        "mapping": {
            "locale": "en-GB", "decimal_separator": ".",
            "reference_period": "period", "published_on": "published", "application_period": "effective",
            "metrics": [
                {"series_code": "CPI", "value_kind": "index_change", "unit": "percent", "source_field": "cpi"},
                {"series_code": "RENT", "value_kind": "published_rate", "unit": "percent", "source_field": "rent"},
            ],
        },
    }])
    return profile


def _document(**fields):
    row = {
        "period": REFERENCE.isoformat(), "published": PUBLISHED.isoformat(), "effective": APPLICATION.isoformat(),
        "cpi": "3.1%", "rent": "2.3%", **fields,
    }
    return IndicatorDocument(json.dumps(row).encode(), URL, "application/json", "utf-8", NOW)


def _fetcher(respond):
    return IndicatorFetcher(transport=httpx.MockTransport(respond), wait=lambda seconds: None)


def _latest(sessions, code, period=REFERENCE):
    with sessions() as session:
        return SQLAlchemyIndicatorRepository(session).get_latest_validated_observation(code, period.year, period.month)


def test_refresh_caches_exact_series_and_versions_a_corrected_publication(sessions, profile):
    document = _document()
    requests = []

    def respond(request):
        requests.append(str(request.url))
        return httpx.Response(200, headers={"content-type": "application/json"}, content=document.content)

    service = IndicatorService(sessions, fetcher=_fetcher(respond))
    result = service.check_publication(profile, REFERENCE, now=NOW)
    assert result.status == "available"
    assert [(row.series_code, row.value, row.version) for row in result.observations] == [
        ("CPI", Decimal("3.1"), 1), ("RENT", Decimal("2.3"), 1),
    ]
    assert service.check_publication(profile, REFERENCE, now=NOW).status == "cached"
    assert requests == [URL]
    original = document
    document = _document(cpi="3.2%", rent="2.4%")
    corrected = service.check_publication(profile, REFERENCE, refresh=True, now=NOW)
    assert [(row.value, row.version) for row in corrected.observations] == [
        (Decimal("3.2"), 2), (Decimal("2.4"), 2),
    ]
    assert service.check_publication(profile, REFERENCE, refresh=True, now=NOW) == corrected
    document = original
    assert service.check_publication(profile, REFERENCE, refresh=True, now=NOW) == corrected

    prior = service.check_publication(profile, date(2025, 6, 1), now=NOW)
    assert (prior.status, prior.observations, prior.missing_series) == ("needs_review", (), ("CPI", "RENT"))
    assert _latest(sessions, "CPI", date(2025, 6, 1)) is None


def test_offline_service_imports_known_local_file_and_leaves_network_idle(sessions, profile):
    def no_network(request):
        pytest.fail("The offline service attempted a network request")

    service = IndicatorService(sessions, fetcher=_fetcher(no_network), online=False)
    initial = service.check_publication(profile, REFERENCE, now=NOW)
    assert (initial.status, initial.observations, initial.missing_series) == ("offline", (), ("CPI", "RENT"))

    file_records = service.import_document(profile, REFERENCE, _document(), series_codes={"RENT"}, now=NOW)
    row, = file_records
    assert row.source_url == URL
    assert row.application_month == 8
    assert row.retrieved_at == NOW
    result = service.check_publication(profile, REFERENCE, now=NOW)
    assert (result.status, result.observations, result.missing_series) == ("offline", file_records, ("CPI",))
    assert service.check_publication(profile, REFERENCE, series_codes={"RENT"}, now=NOW).status == "cached"


def test_offline_service_versions_both_series_from_the_elstat_pdf(sessions):
    profile, = CountryRegistry.load("GR").indicator_source_profiles
    profile = replace(profile, schedule=replace(profile.schedule, time_zone="UTC"))
    fixture = Path(__file__).with_name("fixtures") / "elstat_dkt87_2025_m07.pdf"
    document = IndicatorDocument(
        fixture.read_bytes(), "https://www.statistics.gr/documents/20181/c73e236e-ba88-561e-6803-80790be5fef2",
        "application/pdf", "utf-8", NOW,
    )
    service = IndicatorService(sessions, online=False)
    rows = service.import_document(profile, REFERENCE, document, now=NOW)
    assert [(row.series_code, row.value, row.version, row.application_month) for row in rows] == [
        ("ELSTAT_DKT87", Decimal("3.1"), 1, 8),
        ("ELSTAT_DKT87_PUBLISHED_RATE", Decimal("2.3"), 1, 8),
    ]


@pytest.mark.parametrize(("document", "error"), [
    (replace(_document(), source_url="https://elsewhere.example.org/cpi"), IndicatorValidationError),
    (replace(_document(), content=b""), IndicatorValidationError),
    (_document(published="2025-08-11"), IndicatorValidationError),
    (_document(rent="2.333333333"), IndicatorValidationError),
    (_document(rent="9999999999.12345678"), IndicatorValidationError),
    (_document(rent=None), IndicatorParseError),
    (_document(period="2025-06-01"), IndicatorParseError),
])
def test_invalid_files_do_not_publish_any_series(sessions, profile, document, error):
    service = IndicatorService(sessions, online=False)
    with pytest.raises(error):
        service.import_document(profile, REFERENCE, document, now=NOW)
    assert _latest(sessions, "CPI") is None
    assert _latest(sessions, "RENT") is None


@pytest.mark.parametrize("concurrent", [False, True])
def test_multi_series_publication_rolls_back_together_or_retries(sessions, profile, monkeypatch, concurrent):
    store = SQLAlchemyIndicatorRepository.store_observation
    attempts = 0

    def fail_second(repository, row, **kwargs):
        nonlocal attempts
        if row.series_code == "RENT":
            attempts += 1
            if not concurrent:
                raise RuntimeError("Storage error")
            if attempts == 1:
                raise IndicatorVersionConflictError()
        return store(repository, row, **kwargs)

    monkeypatch.setattr(SQLAlchemyIndicatorRepository, "store_observation", fail_second)
    service = IndicatorService(sessions, online=False)
    if concurrent:
        assert [row.version for row in service.import_document(profile, REFERENCE, _document(), now=NOW)] == [1, 1]
        assert attempts == 2
    else:
        with pytest.raises(RuntimeError, match="Storage error"):
            service.import_document(profile, REFERENCE, _document(), now=NOW)
        assert _latest(sessions, "CPI") is None
        assert _latest(sessions, "RENT") is None


def test_parallel_publications_reserve_distinct_versions(sessions, profile):
    barrier = Barrier(2, timeout=5)

    def publish(rate):
        service = IndicatorService(sessions, online=False)
        barrier.wait()
        return service.import_document(
            profile, REFERENCE, _document(rent=rate), series_codes={"RENT"}, now=NOW,
        )[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        records = list(pool.map(publish, ("2.3%", "2.4%")))
    assert {row.version for row in records} == {1, 2}
    assert _latest(sessions, "RENT") == max(records, key=lambda row: row.version)


@pytest.fixture
def actor_id(sessions):
    with sessions.begin() as session:
        actor = IamUser(email="indicator-reviewer@example.test")
        session.add(actor)
        session.flush()
        return actor.id


def _manual_value():
    return ManualIndicatorValue("RENT", REFERENCE, PUBLISHED, APPLICATION, URL, Decimal("2.3"))


def test_manual_value_is_durable_and_private_until_scoped_validation(
    sessions, profile, default_org, second_org, actor_id,
):
    service = IndicatorService(sessions, online=False)
    draft = service.submit_manual_value(profile, default_org.id, _manual_value(), actor_user_id=actor_id, now=NOW)
    assert _latest(sessions, "RENT") is None
    with sessions() as session:
        audit = SQLAlchemyIAMRepository(session)
        assert audit.list_audit_logs(second_org.id, entity_uuid=draft) == []
        assert audit.list_audit_logs(default_org.id, entity_uuid=draft)[0].new_value_json["value"] == "2.30000000"
    restarted = IndicatorService(sessions, online=False)
    assert restarted.get_manual_value(default_org.id, draft) == _manual_value()
    with pytest.raises(IndicatorDraftNotFoundError):
        restarted.get_manual_value(second_org.id, draft)
    with pytest.raises(IndicatorDraftNotFoundError):
        restarted.validate_manual_value(profile, second_org.id, draft, actor_user_id=actor_id, now=NOW)
    assert _latest(sessions, "RENT") is None

    reviewed_at = NOW + timedelta(hours=1)
    record = restarted.validate_manual_value(
        profile, default_org.id, draft, actor_user_id=actor_id, now=reviewed_at,
    )
    assert (record.value, record.version, record.parser_version) == (Decimal("2.3"), 1, "manual:1")
    assert (record.retrieved_at, record.validated_at) == (NOW, reviewed_at)
    assert _latest(sessions, "RENT") == record
    assert restarted.validate_manual_value(
        profile, default_org.id, draft, actor_user_id=actor_id, now=reviewed_at,
    ) == record
    with sessions() as session:
        audit = SQLAlchemyIAMRepository(session).list_audit_logs(default_org.id, entity_uuid=draft)
        assert [entry.action for entry in audit] == ["indicator_value.validated", "indicator_value.submitted"]
        assert session.get(IamOrganization, default_org.id).updated_at == default_org.updated_at


def test_manual_review_rejects_stale_value_and_keeps_latest_public_version(
    sessions, profile, default_org, actor_id,
):
    service = IndicatorService(sessions, online=False)
    draft = service.submit_manual_value(profile, default_org.id, _manual_value(), actor_user_id=actor_id, now=NOW)
    original, = service.import_document(profile, REFERENCE, _document(rent="2.4%"), series_codes={"RENT"}, now=NOW)
    with pytest.raises(StaleIndicatorDraftError):
        service.validate_manual_value(profile, default_org.id, draft, actor_user_id=actor_id, now=NOW)
    assert _latest(sessions, "RENT") == original


def test_scheduler_looks_for_expected_gaps_in_source_local_month(profile, monkeypatch):
    monkeypatch.setattr(
        "app.services.indicator_service.ZoneInfo", lambda key: timezone(timedelta(hours=3)),
    )
    profile = replace(profile, schedule=replace(profile.schedule, time_zone="Europe/Athens"))
    before = datetime(2025, 12, 31, 20, 59, tzinfo=timezone.utc)
    after = before + timedelta(minutes=1)
    assert expected_indicator_periods(profile, now=before) == (
        date(2025, 11, 1), date(2025, 10, 1), date(2025, 9, 1),
    )
    assert expected_indicator_periods(profile, now=after) == (
        date(2025, 12, 1), date(2025, 11, 1), date(2025, 10, 1),
    )


def test_publication_job_deduplicates_profiles_fetches_active_series_and_backs_off(sessions, profile):
    current = NOW
    calls = []

    def respond(request):
        calls.append(str(request.url))
        if len(calls) == 1:
            return httpx.Response(404)
        return httpx.Response(200, headers={"content-type": "application/json"}, content=_document().content)

    fetcher = _fetcher(respond)
    job, = build_indicator_jobs(
        sessions, (profile, profile), active_series={"RENT"}, lookback_months=1,
        fetcher=fetcher, now=lambda: current,
    )
    job.run()
    assert _latest(sessions, "RENT") is None
    current += timedelta(days=1, minutes=1)
    job.run()
    assert calls == [URL]
    current += timedelta(days=1)
    job.run()
    assert calls == [URL, URL]
    assert _latest(sessions, "RENT").value == Decimal("2.3")
    assert _latest(sessions, "CPI") is None
    restarted, = build_indicator_jobs(
        sessions, (profile,), active_series={"RENT"}, lookback_months=1, fetcher=fetcher, now=lambda: current,
    )
    restarted.run()
    assert calls == [URL, URL]
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(IndicatorObservation)) == 1
        assert session.scalar(select(func.count()).select_from(Lease)) == 0
        assert session.scalar(select(func.count()).select_from(RentCharge)) == 0


def test_offline_job_is_disabled_and_public_source_wait_does_not_delay_rent(sessions, profile):
    indicator_started, release_indicator, rent_ran = Event(), Event(), Event()

    def respond(request):
        indicator_started.set()
        assert release_indicator.wait(5)
        return httpx.Response(200, headers={"content-type": "application/json"}, content=_document().content)

    fetcher = _fetcher(respond)
    rent = PeriodicJob("rent-test", 3600, rent_ran.set)
    indicator, = build_indicator_jobs(
        sessions, (profile,), active_series={"RENT"}, lookback_months=1, fetcher=fetcher, now=lambda: NOW,
    )
    offline, = build_indicator_jobs(sessions, (profile,), active_series={"RENT"}, online=False, fetcher=fetcher)

    async def run_jobs():
        async with run_periodic_jobs(offline) as tasks:
            assert tasks == {}
        assert not indicator_started.is_set()
        async with run_periodic_jobs(indicator, rent):
            try:
                assert await asyncio.to_thread(indicator_started.wait, 3)
                assert await asyncio.to_thread(rent_ran.wait, 3)
            finally:
                release_indicator.set()

    asyncio.run(run_jobs())
    assert _latest(sessions, "RENT").value == Decimal("2.3")
