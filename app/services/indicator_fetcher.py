"""Retrieve public indicator documents defined by validated country packs."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from time import monotonic, sleep
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from app.countries.rental_policy import IndicatorSourceProfile

_MEDIA_TYPES = {
    "csv": ("text/csv", "application/csv"),
    "html": ("text/html", "application/xhtml+xml"),
    "json": ("application/json",),
    "pdf": ("application/pdf",),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",),
}
_FILE_PREFIXES = {"pdf": b"%PDF-", "xlsx": b"PK\x03\x04"}
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504}
_RETRY_DELAYS = (1.0, 2.0)
_INVALID_URL_CHARACTERS = re.compile(r"[\s\x00-\x1f\x7f\\#{}]")
MAX_INDICATOR_DOCUMENT_BYTES = 8 * 1024 * 1024


class IndicatorFetchError(RuntimeError):
    """The source or response failed the retrieval checks."""


class IndicatorUnavailableError(IndicatorFetchError):
    """The source or requested publication is currently unavailable."""


class _RetryableFetchError(IndicatorUnavailableError):
    pass


@dataclass(frozen=True, slots=True)
class IndicatorDocument:
    content: bytes
    source_url: str
    media_type: str
    encoding: str
    retrieved_at: datetime


class _PublicationLinks(HTMLParser):
    def __init__(self, label: str) -> None:
        super().__init__()
        self.label = " ".join(label.split())
        self.hrefs: set[str] = set()
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text.clear()

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            if self._href and " ".join("".join(self._text).split()) == self.label:
                self.hrefs.add(self._href)
            self._href = None
            self._text.clear()


def _checked_url(
    url: str, allowed_hosts: tuple[str, ...], *, base_url: str | None = None,
) -> str:
    if not url or _INVALID_URL_CHARACTERS.search(url):
        raise IndicatorFetchError("Invalid indicator source URL")
    try:
        reference = urlsplit(url)
        if reference.scheme and not reference.netloc:
            raise IndicatorFetchError("Invalid indicator source URL")
        destination = urljoin(base_url, url) if base_url else url
        parts = urlsplit(destination)
    except ValueError as exc:
        raise IndicatorFetchError("Invalid indicator source URL") from exc
    host = parts.netloc.lower().removesuffix(":443")
    if parts.scheme != "https" or host not in allowed_hosts:
        raise IndicatorFetchError("Indicator source requires HTTPS on an allowed host")
    return urlunsplit(("https", host, parts.path or "/", parts.query, ""))


def _remaining_timeout(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise _RetryableFetchError("Indicator source download timed out")
    return remaining


def validate_indicator_source_url(profile: IndicatorSourceProfile, url: str) -> str:
    """Canonicalize provenance against the same HTTPS allowlist as retrieval."""
    return _checked_url(url, profile.allowed_hosts)


class IndicatorFetcher:
    """Fetch only documents and publication pages specified by a source profile."""

    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        wait: Callable[[float], None] = sleep,
        timeout: float = 10.0,
        max_bytes: int = MAX_INDICATOR_DOCUMENT_BYTES,
        max_redirects: int = 3,
    ) -> None:
        if timeout <= 0 or max_bytes <= 0 or max_redirects < 0:
            raise ValueError("Indicator fetch limits must be positive, with zero redirects allowed")
        self._transport = transport
        self._wait = wait
        self._timeout = timeout
        self._max_bytes = max_bytes
        self._max_redirects = max_redirects

    def fetch(
        self, profile: IndicatorSourceProfile, *, reference_period: date | None = None,
    ) -> IndicatorDocument:
        """Return the document, using the reference month for monthly discovery."""
        official_url = validate_indicator_source_url(profile, profile.official_url)
        with httpx.Client(
            transport=self._transport, trust_env=False, follow_redirects=False,
        ) as client:
            if profile.discovery.kind == "monthly_link":
                if reference_period is None:
                    raise ValueError("Monthly indicator discovery requires a reference period")
                document_url = self._monthly_document_url(
                    client, profile, official_url, reference_period,
                )
            elif profile.discovery.kind == "direct":
                document_url = official_url
            else:
                raise IndicatorFetchError("Unsupported indicator discovery rule")
            return self._download(client, document_url, profile.allowed_hosts, profile.format)

    def _monthly_document_url(
        self,
        client: httpx.Client,
        profile: IndicatorSourceProfile,
        official_url: str,
        reference_period: date,
    ) -> str:
        template = profile.discovery.publication_path_template
        label = profile.discovery.link_text
        if not template or not label:
            raise IndicatorFetchError("Incomplete monthly indicator discovery rule")
        path = template.replace("{year}", f"{reference_period.year:04d}").replace(
            "{month}", f"{reference_period.month:02d}",
        )
        page_url = _checked_url(path, profile.allowed_hosts, base_url=official_url)
        page = self._download(client, page_url, profile.allowed_hosts, "html")
        links = _PublicationLinks(label)
        try:
            links.feed(page.content.decode(page.encoding))
            links.close()
        except (AssertionError, ValueError, LookupError) as exc:
            raise IndicatorFetchError("Invalid indicator publication page") from exc
        urls = {
            _checked_url(href, profile.allowed_hosts, base_url=page.source_url)
            for href in links.hrefs
        }
        if not urls:
            raise IndicatorUnavailableError("The monthly publication link is missing")
        if len(urls) > 1:
            raise IndicatorFetchError("The monthly publication link is ambiguous")
        return urls.pop()

    def _download(
        self,
        client: httpx.Client,
        url: str,
        allowed_hosts: tuple[str, ...],
        document_format: str,
    ) -> IndicatorDocument:
        for delay in (*_RETRY_DELAYS, None):
            try:
                return self._download_once(client, url, allowed_hosts, document_format)
            except (_RetryableFetchError, httpx.TimeoutException, httpx.NetworkError) as exc:
                if delay is None:
                    raise IndicatorUnavailableError("Indicator source unavailable after retries") from exc
                self._wait(delay)
            except (httpx.ProtocolError, httpx.InvalidURL) as exc:
                raise IndicatorFetchError("Invalid HTTP response or indicator source URL") from exc

    def _download_once(
        self,
        client: httpx.Client,
        url: str,
        allowed_hosts: tuple[str, ...],
        document_format: str,
    ) -> IndicatorDocument:
        media_types = _MEDIA_TYPES.get(document_format)
        if media_types is None:
            raise IndicatorFetchError("Unsupported indicator document format")
        deadline = monotonic() + self._timeout
        for hop in range(self._max_redirects + 1):
            client.cookies.clear()
            with client.stream(
                "GET",
                url,
                headers={"Accept": ", ".join(media_types), "Accept-Encoding": "identity"},
                timeout=_remaining_timeout(deadline),
            ) as response:
                _remaining_timeout(deadline)
                status = response.status_code
                if status in _REDIRECT_STATUSES:
                    if hop == self._max_redirects:
                        raise IndicatorFetchError("Indicator redirect limit exceeded")
                    locations = response.headers.get_list("location")
                    if len(locations) != 1:
                        raise IndicatorFetchError("Indicator redirect requires one location")
                    url = _checked_url(locations[0], allowed_hosts, base_url=str(response.url))
                    continue
                if status in _RETRYABLE_STATUSES:
                    raise _RetryableFetchError(f"Indicator source returned HTTP {status}")
                if status in {404, 410}:
                    raise IndicatorUnavailableError(f"Indicator publication returned HTTP {status}")
                if status != 200:
                    raise IndicatorFetchError(f"Unexpected indicator response HTTP {status}")
                return self._read_document(response, document_format, media_types, deadline)

    def _read_document(
        self,
        response: httpx.Response,
        document_format: str,
        media_types: tuple[str, ...],
        deadline: float,
    ) -> IndicatorDocument:
        content_types = response.headers.get_list("content-type")
        if len(content_types) != 1:
            raise IndicatorFetchError("Expected one indicator response MIME type")
        media_type = content_types[0].split(";", 1)[0].strip().lower()
        if media_type not in media_types:
            raise IndicatorFetchError("Unexpected indicator response MIME type")
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise IndicatorFetchError("Unexpected indicator response content encoding")
        raw_length = response.headers.get("content-length")
        declared_size = None
        if raw_length is not None:
            if not re.fullmatch(r"[0-9]{1,20}", raw_length):
                raise IndicatorFetchError("Invalid indicator response content length")
            declared_size = int(raw_length)
            if declared_size > self._max_bytes:
                raise IndicatorFetchError("Indicator response size limit exceeded")
        content = bytearray()
        for chunk in response.iter_bytes():
            _remaining_timeout(deadline)
            if len(content) + len(chunk) > self._max_bytes:
                raise IndicatorFetchError("Indicator response size limit exceeded")
            content.extend(chunk)
        _remaining_timeout(deadline)
        if not content or (declared_size is not None and declared_size != len(content)):
            raise IndicatorFetchError("Indicator response is empty or incomplete")
        prefix = _FILE_PREFIXES.get(document_format)
        if prefix is not None and not content.startswith(prefix):
            raise IndicatorFetchError("Indicator response has an invalid file signature")
        return IndicatorDocument(
            content=bytes(content),
            source_url=str(response.url),
            media_type=media_type,
            encoding=response.encoding or "utf-8",
            retrieved_at=datetime.now(timezone.utc),
        )
