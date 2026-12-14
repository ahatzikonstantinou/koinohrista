"""SSRF and safe outbound HTTP/socket guards for pluggable bill connectors.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Mapping
from typing import Any

import httpx

DEFAULT_CONNECTOR_TIMEOUT_SECONDS: float = 15.0
DEFAULT_ALLOWED_SCHEMES: tuple[str, ...] = ("https",)
DEFAULT_MAX_REDIRECTS: int = 3

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class SsrfBlockedError(ValueError):
    """Raised when a target host, IP address, URL scheme, or redirect violates SSRF policy."""


def _check_ip_address_public(ip: IPAddress, *, host: str) -> None:
    """Ensure an IPv4/IPv6 address (and any embedded IPv4 mapping) is strictly public."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            _check_ip_address_public(ip.ipv4_mapped, host=host)
        if ip.sixtofour is not None:
            _check_ip_address_public(ip.sixtofour, host=host)
        if ip.teredo is not None:
            _check_ip_address_public(ip.teredo[0], host=host)
            _check_ip_address_public(ip.teredo[1], host=host)

    if (
        ip.is_unspecified
        or ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or not ip.is_global
    ):
        raise SsrfBlockedError(
            f"Blocked non-public IP address {ip} resolved for host {host!r}."
        )


def _normalize_host(host: str) -> str:
    if not isinstance(host, str):
        raise SsrfBlockedError("Host must be a non-empty string.")
    cleaned = host.strip()
    if not cleaned:
        raise SsrfBlockedError("Host must not be empty.")
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise SsrfBlockedError(f"Host contains invalid whitespace or control characters: {host!r}")
    if "@" in cleaned or "%" in cleaned:
        raise SsrfBlockedError(f"Host contains forbidden '@' or zone-ID '%' character: {host!r}")

    if cleaned.startswith("[") or cleaned.endswith("]"):
        if not (cleaned.startswith("[") and cleaned.endswith("]")):
            raise SsrfBlockedError(f"Malformed IPv6 bracketed host: {host!r}")
        cleaned = cleaned[1:-1]

    if cleaned.endswith(".") and len(cleaned) > 1:
        cleaned = cleaned[:-1]

    lowered = cleaned.lower()
    if lowered == "localhost" or lowered.endswith(".localhost"):
        raise SsrfBlockedError(f"Blocked loopback/local hostname: {host!r}")
    return cleaned


def validate_public_host(host: str, port: int | None = None) -> tuple[str, ...]:
    """Validate that ``host`` resolves exclusively to globally routable public IPs.

    Blocks loopback, RFC1918/4193 private, link-local (including cloud metadata
    ``169.254.169.254``), multicast, reserved, unspecified, CGNAT (``100.64.0.0/10``),
    and IPv4-mapped IPv6 bypass addresses.
    """
    normalized_host = _normalize_host(host)

    if port is not None:
        if isinstance(port, bool) or not isinstance(port, int) or port < 1 or port > 65535:
            raise SsrfBlockedError(f"Invalid TCP port: {port!r}")

    try:
        literal_ip = ipaddress.ip_address(normalized_host)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        _check_ip_address_public(literal_ip, host=normalized_host)
        return (str(literal_ip),)

    lookup_port = port if port is not None else 443
    try:
        addrinfo = socket.getaddrinfo(
            normalized_host,
            lookup_port,
            type=socket.SOCK_STREAM,
        )
    except OSError as exc:
        raise SsrfBlockedError(
            f"Unable to resolve host {normalized_host!r} for SSRF validation."
        ) from exc

    if not addrinfo:
        raise SsrfBlockedError(
            f"DNS resolution returned no addresses for host {normalized_host!r}."
        )

    validated_ips: list[str] = []
    seen: set[str] = set()
    for entry in addrinfo:
        sockaddr = entry[4]
        raw_ip = str(sockaddr[0])
        if "%" in raw_ip:
            raise SsrfBlockedError(f"Blocked scoped IPv6 address {raw_ip!r} for host {normalized_host!r}.")
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise SsrfBlockedError(
                f"DNS returned invalid IP address {raw_ip!r} for host {normalized_host!r}."
            ) from exc
        _check_ip_address_public(ip_obj, host=normalized_host)
        canonical_ip = str(ip_obj)
        if canonical_ip not in seen:
            seen.add(canonical_ip)
            validated_ips.append(canonical_ip)

    return tuple(validated_ips)


def validate_public_url(
    url: str | httpx.URL,
    *,
    allowed_schemes: tuple[str, ...] = DEFAULT_ALLOWED_SCHEMES,
    allow_userinfo: bool = False,
) -> httpx.URL:
    """Validate URL scheme, userinfo absence, and public host/IP resolution."""
    try:
        parsed = url if isinstance(url, httpx.URL) else httpx.URL(str(url))
    except httpx.InvalidURL as exc:
        raise SsrfBlockedError(f"Invalid URL: {url!r}") from exc

    scheme = (parsed.scheme or "").lower()
    normalized_schemes = tuple(s.lower() for s in allowed_schemes)
    if scheme not in normalized_schemes:
        raise SsrfBlockedError(
            f"Blocked URL scheme {scheme!r}; allowed schemes: {normalized_schemes}."
        )

    if not allow_userinfo and (parsed.username or parsed.password):
        raise SsrfBlockedError("URLs containing embedded credentials are not allowed.")

    host = parsed.host
    if not host:
        raise SsrfBlockedError(f"URL is missing a target hostname: {str(parsed)!r}")

    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else 80 if scheme == "http" else None

    validate_public_host(host, port)
    return parsed


def make_ssrf_request_hook(
    *,
    allowed_schemes: tuple[str, ...] = DEFAULT_ALLOWED_SCHEMES,
) -> Callable[[httpx.Request], None]:
    """Create an ``httpx`` request event hook that validates every outbound request URL."""

    def _hook(request: httpx.Request) -> None:
        validate_public_url(request.url, allowed_schemes=allowed_schemes)

    return _hook


def make_ssrf_redirect_hook(
    *,
    allowed_schemes: tuple[str, ...] = DEFAULT_ALLOWED_SCHEMES,
) -> Callable[[httpx.Response], None]:
    """Create an ``httpx`` response event hook that validates redirect ``Location`` targets."""

    def _hook(response: httpx.Response) -> None:
        if not response.is_redirect:
            return
        location = response.headers.get("location")
        if not location:
            return
        try:
            target_url = response.url.join(location)
        except httpx.InvalidURL as exc:
            raise SsrfBlockedError(f"Invalid redirect location: {location!r}") from exc
        validate_public_url(target_url, allowed_schemes=allowed_schemes)

    return _hook


ssrf_request_event_hook = make_ssrf_request_hook()
ssrf_redirect_event_hook = make_ssrf_redirect_hook()


def create_safe_httpx_client(
    *,
    timeout: float | httpx.Timeout = DEFAULT_CONNECTOR_TIMEOUT_SECONDS,
    follow_redirects: bool = True,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    allowed_schemes: tuple[str, ...] = DEFAULT_ALLOWED_SCHEMES,
    transport: httpx.BaseTransport | None = None,
    headers: Mapping[str, str] | None = None,
    trust_env: bool = False,
    **client_kwargs: Any,
) -> httpx.Client:
    """Build a synchronous ``httpx.Client`` hardened against SSRF, unsafe redirects, and env proxies."""
    request_hooks = [make_ssrf_request_hook(allowed_schemes=allowed_schemes)]
    response_hooks = [make_ssrf_redirect_hook(allowed_schemes=allowed_schemes)]
    return httpx.Client(
        timeout=timeout,
        follow_redirects=follow_redirects,
        max_redirects=max_redirects,
        transport=transport,
        headers=headers,
        trust_env=trust_env,
        event_hooks={"request": request_hooks, "response": response_hooks},
        **client_kwargs,
    )


__all__ = [
    "DEFAULT_ALLOWED_SCHEMES",
    "DEFAULT_CONNECTOR_TIMEOUT_SECONDS",
    "DEFAULT_MAX_REDIRECTS",
    "SsrfBlockedError",
    "create_safe_httpx_client",
    "make_ssrf_redirect_hook",
    "make_ssrf_request_hook",
    "ssrf_redirect_event_hook",
    "ssrf_request_event_hook",
    "validate_public_host",
    "validate_public_url",
]
