from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone

import httpx
import pytest

from app.countries.registry import CountryRegistry
from app.countries.rental_policy import parse_indicator_source_profiles
from app.services import indicator_fetcher
from app.services.indicator_fetcher import (
    IndicatorFetchError,
    IndicatorFetcher,
    IndicatorUnavailableError,
)


@pytest.fixture
def direct_profile():
    profile, = parse_indicator_source_profiles([{
        "source_code": "STATISTICS_OFFICE",
        "series_code": "OFFICE_CPI",
        "official_url": "https://stats.example.org/cpi",
        "allowed_hosts": ["stats.example.org", "data.example.org"],
        "schedule": {"publication_month_offset": 1, "poll_interval_hours": 12, "time_zone": "UTC"},
        "discovery": {"kind": "direct"},
        "format": "csv",
        "parser": "csv",
        "mapping": {
            "locale": "en",
            "decimal_separator": ".",
            "reference_period": "period",
            "published_on": "released",
            "application_period": "effective_month",
            "metrics": [{
                "series_code": "OFFICE_CPI",
                "value_kind": "index_level",
                "unit": "index_points",
                "source_field": "cpi",
            }],
        },
    }])
    return profile


@pytest.fixture
def monthly_profile():
    profile, = CountryRegistry.load("GR").indicator_source_profiles
    return profile


class _TrackedStream(httpx.SyncByteStream):
    def __init__(self, *chunks: bytes) -> None:
        self.chunks = chunks
        self.read_chunks = 0
        self.closed = False

    def __iter__(self):
        for chunk in self.chunks:
            self.read_chunks += 1
            yield chunk

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def setup_fetch():
    def setup(handler, **options):
        requests = []
        delays = []

        def record(request):
            requests.append(request)
            return handler(request)

        fetcher = IndicatorFetcher(
            transport=httpx.MockTransport(record), wait=delays.append, **options,
        )
        return fetcher, requests, delays

    return setup


def test_fetches_direct_document_over_only_allowed_redirects(direct_profile, setup_fetch):
    redirects = {
        "/cpi": "https://data.example.org/reports/current",
        "/reports/current": "monthly.csv?revision=2",
    }

    def respond(request):
        if location := redirects.get(request.url.path):
            return httpx.Response(302, headers={"location": location, "set-cookie": "tracking=1; Path=/"})
        return httpx.Response(200, headers={"content-type": "text/csv; charset=utf-8"}, content=b"cpi\n102\n")

    fetcher, requests, delays = setup_fetch(respond, timeout=4.0)
    before = datetime.now(timezone.utc)
    document = fetcher.fetch(direct_profile)

    assert [str(request.url) for request in requests] == [
        "https://stats.example.org/cpi",
        "https://data.example.org/reports/current",
        "https://data.example.org/reports/monthly.csv?revision=2",
    ]
    for request in requests:
        assert request.method == "GET"
        assert request.content == b""
        assert request.headers["accept"] == "text/csv, application/csv"
        assert request.headers["accept-encoding"] == "identity"
        assert {"authorization", "cookie", "referer"}.isdisjoint(request.headers)
        assert 0 < request.extensions["timeout"]["read"] <= 4.0
    assert document.content == b"cpi\n102\n"
    assert document.source_url == str(requests[-1].url)
    assert document.media_type == "text/csv"
    assert before <= document.retrieved_at <= datetime.now(timezone.utc)
    assert not delays


@pytest.mark.parametrize("location", [
    "https://other.example.org/cpi",
    "//other.example.org/cpi",
    "http://stats.example.org/cpi",
    "https://stats.example.org:8443/cpi",
    "https://user@stats.example.org/cpi",
])
def test_rejects_redirect_outside_profile_policy(direct_profile, setup_fetch, location):
    fetcher, requests, delays = setup_fetch(
        lambda request: httpx.Response(302, headers={"location": location}),
    )
    with pytest.raises(IndicatorFetchError, match="HTTPS on an allowed host"):
        fetcher.fetch(direct_profile)
    assert len(requests) == 1
    assert not delays


def test_rechecks_official_url_before_any_request(direct_profile, setup_fetch):
    fetcher, requests, _ = setup_fetch(lambda request: pytest.fail("unexpected request"))
    profile = replace(direct_profile, official_url="https://other.example.org/cpi")
    with pytest.raises(IndicatorFetchError, match="HTTPS on an allowed host"):
        fetcher.fetch(profile)
    assert not requests


def test_stops_redirect_loop_without_reading_redirect_bodies(direct_profile, setup_fetch):
    streams = []

    def respond(request):
        stream = _TrackedStream(b"redirect body")
        streams.append(stream)
        return httpx.Response(302, headers={"location": "/cpi"}, stream=stream)

    fetcher, requests, delays = setup_fetch(respond, max_redirects=2)
    with pytest.raises(IndicatorFetchError, match="redirect limit"):
        fetcher.fetch(direct_profile)
    assert len(requests) == 3
    assert all(stream.closed and stream.read_chunks == 0 for stream in streams)
    assert not delays


@pytest.mark.parametrize(("status", "error", "retries"), [
    (404, IndicatorUnavailableError, False),
    (410, IndicatorUnavailableError, False),
    (429, IndicatorUnavailableError, True),
    (503, IndicatorUnavailableError, True),
    (403, IndicatorFetchError, False),
    (206, IndicatorFetchError, False),
])
def test_http_failures_close_streams_and_retry_only_transient_statuses(
    direct_profile, setup_fetch, status, error, retries,
):
    streams = []

    def respond(request):
        stream = _TrackedStream(b"error body")
        streams.append(stream)
        return httpx.Response(status, stream=stream)

    fetcher, requests, delays = setup_fetch(respond)
    with pytest.raises(error) as failure:
        fetcher.fetch(direct_profile)
    assert type(failure.value) is error
    assert len(requests) == (3 if retries else 1)
    assert delays == ([1.0, 2.0] if retries else [])
    assert all(stream.closed and stream.read_chunks == 0 for stream in streams)


def test_recovers_from_network_and_read_timeouts(direct_profile, setup_fetch):
    class InterruptedStream(_TrackedStream):
        def __iter__(self):
            yield from super().__iter__()
            raise httpx.ReadTimeout("interrupted document download")

    interrupted = InterruptedStream(b"partial")

    def respond(request):
        if len(requests) == 1:
            raise httpx.ConnectError("offline", request=request)
        if len(requests) == 2:
            return httpx.Response(200, headers={"content-type": "text/csv"}, stream=interrupted)
        return httpx.Response(200, headers={"content-type": "text/csv"}, content=b"complete")

    fetcher, requests, delays = setup_fetch(respond)
    assert fetcher.fetch(direct_profile).content == b"complete"
    assert len(requests) == 3
    assert delays == [1.0, 2.0]
    assert interrupted.closed


def test_stops_retrying_an_offline_source(direct_profile, setup_fetch):
    def respond(request):
        raise httpx.ConnectTimeout("offline", request=request)

    fetcher, requests, delays = setup_fetch(respond)
    with pytest.raises(IndicatorUnavailableError, match="after retries"):
        fetcher.fetch(direct_profile)
    assert len(requests) == 3
    assert delays == [1.0, 2.0]


def test_limits_elapsed_time_while_receiving_chunks(direct_profile, setup_fetch, monkeypatch):
    clock = 0.0

    class SlowStream(_TrackedStream):
        def __iter__(self):
            nonlocal clock
            for chunk in super().__iter__():
                clock += 0.6
                yield chunk

    monkeypatch.setattr(indicator_fetcher, "monotonic", lambda: clock)
    streams = []

    def respond(request):
        stream = SlowStream(b"ab", b"cd", b"ef")
        streams.append(stream)
        return httpx.Response(200, headers={"content-type": "text/csv"}, stream=stream)

    fetcher, requests, delays = setup_fetch(respond, timeout=1.0)
    with pytest.raises(IndicatorUnavailableError, match="after retries"):
        fetcher.fetch(direct_profile)
    assert len(requests) == 3
    assert delays == [1.0, 2.0]
    assert all(stream.closed and stream.read_chunks == 2 for stream in streams)


@pytest.mark.parametrize(("headers", "message"), [
    ({"content-type": "text/html"}, "MIME"),
    ({}, "MIME"),
    ([("content-type", "text/csv; charset=utf-8"), ("content-type", "text/html")], "MIME"),
    ({"content-type": "text/csv", "content-encoding": "gzip"}, "encoding"),
    ({"content-type": "text/csv", "content-length": "80"}, "size limit"),
    ({"content-type": "text/csv", "content-length": "invalid"}, "content length"),
])
def test_rejects_invalid_response_headers_before_reading(
    direct_profile, setup_fetch, headers, message,
):
    stream = _TrackedStream(b"body")
    fetcher, requests, delays = setup_fetch(
        lambda request: httpx.Response(200, headers=headers, stream=stream), max_bytes=8,
    )
    with pytest.raises(IndicatorFetchError, match=message):
        fetcher.fetch(direct_profile)
    assert len(requests) == 1
    assert stream.closed and stream.read_chunks == 0
    assert not delays


def test_caps_stream_without_content_length(direct_profile, setup_fetch):
    stream = _TrackedStream(b"abc", b"def", b"tail")
    fetcher, _, delays = setup_fetch(
        lambda request: httpx.Response(200, headers={"content-type": "text/csv"}, stream=stream),
        max_bytes=5,
    )
    with pytest.raises(IndicatorFetchError, match="size limit"):
        fetcher.fetch(direct_profile)
    assert stream.closed and stream.read_chunks == 2
    assert not delays


@pytest.mark.parametrize(("body", "declared_length"), [(b"", "0"), (b"partial", "20")])
def test_rejects_empty_or_incomplete_document(direct_profile, setup_fetch, body, declared_length):
    fetcher, requests, delays = setup_fetch(
        lambda request: httpx.Response(
            200, headers={"content-type": "text/csv", "content-length": declared_length}, content=body,
        ),
    )
    with pytest.raises(IndicatorFetchError, match="empty or incomplete"):
        fetcher.fetch(direct_profile)
    assert len(requests) == 1
    assert not delays


@pytest.mark.parametrize(("document_format", "mime", "body"), [
    ("pdf", "application/pdf", b"<html>not a PDF</html>"),
    ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", b"not a workbook"),
])
def test_rejects_wrong_binary_file_with_expected_mime(direct_profile, setup_fetch, document_format, mime, body):
    fetcher, requests, delays = setup_fetch(
        lambda request: httpx.Response(200, headers={"content-type": mime}, content=body),
    )
    profile = replace(direct_profile, format=document_format)
    with pytest.raises(IndicatorFetchError, match="file signature"):
        fetcher.fetch(profile)
    assert len(requests) == 1
    assert not delays


def test_fetches_profile_link_for_reference_month(monthly_profile, setup_fetch):
    month_page = "/el/statistics/-/publication/DKT87/2025-M07"
    final_page = "/publications/2025-07/index.html"
    pdf_path = "/publications/2025-07/rent.pdf"
    pdf = b"%PDF-1.7\n"
    label = monthly_profile.discovery.link_text
    html = (
        f'<a href="other.pdf">Other publication</a><a href="rent.pdf"> {label} </a>'
        f'<a href="{pdf_path}"><span>{label}</span></a>'
    )

    def respond(request):
        if request.url.path == month_page:
            return httpx.Response(301, headers={"location": final_page})
        if request.url.path == final_page:
            assert request.headers["accept"].startswith("text/html")
            return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=html)
        assert request.headers["accept"] == "application/pdf"
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=pdf)

    fetcher, requests, delays = setup_fetch(respond)
    document = fetcher.fetch(monthly_profile, reference_period=date(2025, 7, 1))
    assert [request.url.path for request in requests] == [month_page, final_page, pdf_path]
    assert document.content == pdf
    assert document.source_url == str(requests[-1].url)
    assert not delays


def test_monthly_discovery_requires_a_reference_month(monthly_profile, setup_fetch):
    fetcher, requests, _ = setup_fetch(lambda request: pytest.fail("unexpected request"))
    with pytest.raises(ValueError, match="reference period"):
        fetcher.fetch(monthly_profile)
    assert not requests


def test_malformed_publication_page_reports_a_fetch_error(monthly_profile, setup_fetch):
    fetcher, requests, delays = setup_fetch(
        lambda request: httpx.Response(200, headers={"content-type": "text/html"}, text="<![unknown[>"),
    )
    with pytest.raises(IndicatorFetchError, match="Invalid indicator publication page"):
        fetcher.fetch(monthly_profile, reference_period=date(2025, 7, 1))
    assert len(requests) == 1
    assert not delays


@pytest.mark.parametrize(("hrefs", "error", "message"), [
    ([], IndicatorUnavailableError, "missing"),
    (["/one.pdf", "/another.pdf"], IndicatorFetchError, "ambiguous"),
    (["https://other.example.org/notice.pdf"], IndicatorFetchError, "HTTPS on an allowed host"),
])
def test_monthly_discovery_rejects_missing_ambiguous_or_unapproved_links(
    monthly_profile, setup_fetch, hrefs, error, message,
):
    label = monthly_profile.discovery.link_text
    html = "".join(f'<a href="{href}">{label}</a>' for href in hrefs) or "<p>Pending</p>"
    fetcher, requests, delays = setup_fetch(
        lambda request: httpx.Response(200, headers={"content-type": "text/html"}, text=html),
    )
    with pytest.raises(error, match=message):
        fetcher.fetch(monthly_profile, reference_period=date(2025, 7, 1))
    assert len(requests) == 1
    assert not delays
