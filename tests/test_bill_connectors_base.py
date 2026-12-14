"""Unit, SSRF security, registry, and AST purity tests for app/plugins/bill_connectors/."""

from __future__ import annotations

import ast
import socket
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.plugins.bill_connectors import (
    CONNECTOR_STATUSES,
    DEFAULT_CONNECTOR_TIMEOUT_SECONDS,
    BaseBillConnector,
    BillConnectorRegistry,
    ConnectorAttachment,
    ConnectorConfigError,
    ConnectorResult,
    SsrfBlockedError,
    UnknownBillConnectorError,
    create_safe_httpx_client,
    get_connector,
    list_connectors,
    list_connectors_for_country,
    mask_secret_value,
    register_connector,
    unregister_connector,
    validate_public_host,
    validate_public_url,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONNECTORS_DIR = PROJECT_ROOT / "app" / "plugins" / "bill_connectors"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette")


def _fake_addrinfo(ips: list[str], port: int = 443) -> list[tuple[Any, ...]]:
    results: list[tuple[Any, ...]] = []
    for ip in ips:
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
        results.append((family, socket.SOCK_STREAM, 6, "", sockaddr))
    return results


# ---------------------------------------------------------------------------
# 1. Purity & Zero Framework Imports
# ---------------------------------------------------------------------------


def test_bill_connectors_package_has_zero_framework_imports() -> None:
    py_files = sorted(CONNECTORS_DIR.glob("*.py"))
    assert py_files, "Expected Python modules in app/plugins/bill_connectors/"

    for py_file in py_files:
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            mods: list[str] = []
            if isinstance(node, ast.Import):
                mods = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            for mod in mods:
                for forbidden in FORBIDDEN_PREFIXES:
                    assert not (mod == forbidden or mod.startswith(f"{forbidden}.")), (
                        f"{py_file.name}:{node.lineno} imports forbidden module {mod!r}"
                    )

    code = (
        "import sys, app.plugins.bill_connectors; "
        "bad = [m for m in ('sqlalchemy', 'fastapi', 'starlette') if m in sys.modules]; "
        "assert not bad, f'Forbidden imports loaded: {bad}'; "
        "print('CLEAN_CONNECTOR_IMPORTS')"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "CLEAN_CONNECTOR_IMPORTS" in proc.stdout


# ---------------------------------------------------------------------------
# 2. SSRF Host, IP, URL & Redirect Hook Guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "public_ip",
    [
        "8.8.8.8",
        "1.1.1.1",
        "93.184.216.34",
        "2606:4700:4700::1111",
        "[2606:4700:4700::1111]",
    ],
)
def test_validate_public_host_accepts_public_ip_literals(public_ip: str) -> None:
    resolved = validate_public_host(public_ip, 443)
    assert len(resolved) == 1


@pytest.mark.parametrize(
    "blocked_host",
    [
        "127.0.0.1",
        "127.1.2.3",
        "::1",
        "[::1]",
        "localhost",
        "api.localhost",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.50",
        "169.254.169.254",
        "fe80::1",
        "fc00::1",
        "fd12:3456:789a::1",
        "224.0.0.1",
        "ff02::1",
        "0.0.0.0",
        "::",
        "100.64.0.1",  # RFC 6598 CGNAT
        "240.0.0.1",  # Reserved
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
        "::ffff:10.0.0.5",  # IPv4-mapped private
        "::ffff:169.254.169.254",  # IPv4-mapped metadata
        "fe80::1%eth0",  # Zone ID
        "user@example.com",
        "",
        "   ",
        "[::1",
    ],
)
def test_validate_public_host_blocks_non_public_and_malformed_hosts(blocked_host: str) -> None:
    with pytest.raises(SsrfBlockedError):
        validate_public_host(blocked_host, 443)


@pytest.mark.parametrize("bad_port", [0, -1, 65536, True])
def test_validate_public_host_rejects_invalid_ports(bad_port: Any) -> None:
    with pytest.raises(SsrfBlockedError):
        validate_public_host("8.8.8.8", bad_port)


def test_validate_public_host_dns_resolution_and_mixed_dual_stack(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.plugins.bill_connectors.ssrf.socket.getaddrinfo",
        lambda host, port, type=0: _fake_addrinfo(["93.184.216.34", "93.184.216.34"], port),
    )
    assert validate_public_host("portal.example.gr.", 443) == ("93.184.216.34",)

    # Dual-stack or DNS rebinding returning one public IP and one private IP must be blocked.
    monkeypatch.setattr(
        "app.plugins.bill_connectors.ssrf.socket.getaddrinfo",
        lambda host, port, type=0: _fake_addrinfo(["93.184.216.34", "10.0.0.8"], port),
    )
    with pytest.raises(SsrfBlockedError, match="10.0.0.8"):
        validate_public_host("dualstack.example.gr", 443)

    def raise_gai(*_args: Any, **_kwargs: Any) -> list[tuple[Any, ...]]:
        raise socket.gaierror("Name or service not known")

    monkeypatch.setattr("app.plugins.bill_connectors.ssrf.socket.getaddrinfo", raise_gai)
    with pytest.raises(SsrfBlockedError):
        validate_public_host("missing.example.gr", 443)


def test_validate_public_url_enforces_scheme_and_userinfo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.plugins.bill_connectors.ssrf.socket.getaddrinfo",
        lambda host, port, type=0: _fake_addrinfo(["93.184.216.34"], port),
    )

    parsed = validate_public_url("https://ebill.dei.gr/api/bills")
    assert parsed.scheme == "https"
    assert parsed.host == "ebill.dei.gr"

    for bad_url in (
        "http://ebill.dei.gr/api/bills",
        "file:///etc/passwd",
        "ftp://ebill.dei.gr/bill.pdf",
        "https://user:pass@ebill.dei.gr/api",
        "https:///missing-host",
    ):
        with pytest.raises(SsrfBlockedError):
            validate_public_url(bad_url)


def test_safe_httpx_client_timeout_and_redirect_ssrf_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dns_map = {
        "portal.dei.gr": ["93.184.216.34"],
        "cdn.dei.gr": ["1.1.1.1"],
        "internal.corp": ["192.168.1.10"],
    }

    def mock_getaddrinfo(host: str, port: int, type: int = 0) -> list[tuple[Any, ...]]:
        ips = dns_map.get(host)
        if not ips:
            raise socket.gaierror(f"Unknown host {host}")
        return _fake_addrinfo(ips, port)

    monkeypatch.setattr("app.plugins.bill_connectors.ssrf.socket.getaddrinfo", mock_getaddrinfo)

    called_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_urls.append(str(request.url))
        if request.url.path == "/ok":
            return httpx.Response(200, text="bill-ok")
        if request.url.path == "/bill.pdf":
            return httpx.Response(200, content=b"%PDF-1.4\n")
        if request.url.path == "/redirect-public":
            return httpx.Response(302, headers={"Location": "https://cdn.dei.gr/bill.pdf"})
        if request.url.path == "/redirect-metadata":
            return httpx.Response(
                302,
                headers={"Location": "https://169.254.169.254/latest/meta-data/"},
            )
        if request.url.path == "/redirect-private-dns":
            return httpx.Response(
                302,
                headers={"Location": "https://internal.corp/admin"},
            )
        if request.url.path == "/redirect-downgrade":
            return httpx.Response(
                302,
                headers={"Location": "http://cdn.dei.gr/insecure"},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    with create_safe_httpx_client(transport=transport) as client:
        assert client.timeout == httpx.Timeout(DEFAULT_CONNECTOR_TIMEOUT_SECONDS)
        assert DEFAULT_CONNECTOR_TIMEOUT_SECONDS == 15.0
        assert client.trust_env is False

        ok_resp = client.get("https://portal.dei.gr/ok")
        assert ok_resp.status_code == 200
        assert ok_resp.text == "bill-ok"

        public_redirect = client.get("https://portal.dei.gr/redirect-public")
        assert public_redirect.status_code == 200
        assert called_urls[-1] == "https://cdn.dei.gr/bill.pdf"

        # Initial SSRF target must never even reach the transport.
        before_count = len(called_urls)
        with pytest.raises(SsrfBlockedError):
            client.get("https://127.0.0.1/admin")
        assert len(called_urls) == before_count

        # Redirect to cloud metadata IP must be blocked before following.
        with pytest.raises(SsrfBlockedError):
            client.get("https://portal.dei.gr/redirect-metadata")
        assert "169.254.169.254" not in "".join(called_urls)

        # Redirect to hostname resolving to RFC1918 IP must be blocked before following.
        with pytest.raises(SsrfBlockedError):
            client.get("https://portal.dei.gr/redirect-private-dns")
        assert "internal.corp" not in "".join(called_urls)

        # Redirect downgrading HTTPS -> HTTP must be blocked before following.
        with pytest.raises(SsrfBlockedError):
            client.get("https://portal.dei.gr/redirect-downgrade")
        assert "http://cdn.dei.gr" not in "".join(called_urls)


# ---------------------------------------------------------------------------
# 3. BaseBillConnector, DTOs, Masking & Country-Aware Registry
# ---------------------------------------------------------------------------


class _DummyGrConnector(BaseBillConnector):
    provider_code = "gr_dummy"
    supported_countries = ("GR",)
    default_supply_category = "electricity"

    def validate_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        base = super().validate_config(config)
        contract = str(base.get("contract_number") or "").strip()
        if not contract:
            raise ConnectorConfigError("contract_number is required.")
        return {"contract_number": contract}

    def fetch_bills(
        self,
        config: Mapping[str, Any],
        *,
        last_external_bill_id: str | None = None,
    ) -> ConnectorResult:
        return ConnectorResult(
            status="ok",
            external_bill_id="BILL-1",
            attachments=[
                ConnectorAttachment(
                    filename="bill.pdf",
                    content=b"%PDF-1.4\n",
                    content_type="application/pdf",
                    external_bill_id="BILL-1",
                )
            ],
        )

    def mask_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "contract_number": mask_secret_value(
                config.get("contract_number"),
                visible_prefix=4,
            )
        }


class _DummyGlobalConnector(BaseBillConnector):
    provider_code = "global_mail"
    supported_countries = ("*",)
    source_type = "email_inbox"

    def fetch_bills(
        self,
        config: Mapping[str, Any],
        *,
        last_external_bill_id: str | None = None,
    ) -> ConnectorResult:
        return ConnectorResult(status="no_new_bill")

    def mask_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        return {"password": "****"}


class _DummyDeConnector(BaseBillConnector):
    provider_code = "de_dummy"
    supported_countries = ("DE", "AT")

    def fetch_bills(
        self,
        config: Mapping[str, Any],
        *,
        last_external_bill_id: str | None = None,
    ) -> ConnectorResult:
        return ConnectorResult(status="disabled")

    def mask_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        return {}


def test_base_bill_connector_abc_and_dtos() -> None:
    with pytest.raises(TypeError):
        BaseBillConnector()  # type: ignore[abstract]

    class _Incomplete(BaseBillConnector):
        provider_code = "incomplete"

    with pytest.raises(TypeError):
        _Incomplete()  # type: ignore[abstract]

    att = ConnectorAttachment(filename=" test.pdf ", content=bytearray(b"%PDF-1.4"))
    assert att.filename == "test.pdf"
    assert isinstance(att.content, bytes)

    with pytest.raises(ValueError):
        ConnectorAttachment(filename="   ", content=b"abc")

    res = ConnectorResult(
        status="ok",
        external_bill_id=" 123 ",
        attachments=[att],
        error_message="   ",
    )
    assert res.status == "ok"
    assert res.external_bill_id == "123"
    assert res.error_message is None
    assert isinstance(res.attachments, tuple)
    assert CONNECTOR_STATUSES == ("ok", "no_new_bill", "blocked_captcha", "parse_error", "disabled")

    with pytest.raises(ValueError):
        ConnectorResult(status="unknown_status")  # type: ignore[arg-type]

    with pytest.raises(TypeError):
        ConnectorResult(status="ok", attachments=("not-an-attachment",))  # type: ignore[arg-type]


def test_mask_secret_value_and_supports_country() -> None:
    assert mask_secret_value(None, visible_prefix=4) == ""
    assert mask_secret_value("   ", visible_prefix=4) == ""
    assert mask_secret_value("123456789012", visible_prefix=4) == "1234********"
    assert mask_secret_value("123456789", visible_suffix=4) == "*****6789"
    assert mask_secret_value("abc", visible_prefix=4) == "****"

    gr = _DummyGrConnector()
    assert gr.supports_country("gr") is True
    assert gr.supports_country("GR") is True
    assert gr.supports_country("DE") is False
    assert gr.supports_country("") is False
    assert gr.mask_config({"contract_number": "123456789012"}) == {
        "contract_number": "1234********"
    }

    gl = _DummyGlobalConnector()
    assert gl.supports_country("GR") is True
    assert gl.supports_country("DE") is True
    assert gl.source_type == "email_inbox"


def test_connector_registry_country_filtering_and_default_helpers() -> None:
    registry = BillConnectorRegistry()
    registry.register(_DummyGrConnector)
    registry.register(_DummyDeConnector())
    registry.register(_DummyGlobalConnector())

    with pytest.raises(ValueError, match="already registered"):
        registry.register(_DummyGrConnector)

    # overwrite=True replaces existing registration cleanly
    registry.register(_DummyGrConnector(), overwrite=True)

    assert [c.provider_code for c in registry.list_all()] == [
        "de_dummy",
        "global_mail",
        "gr_dummy",
    ]
    assert [c.provider_code for c in registry.list_for_country("gr")] == [
        "global_mail",
        "gr_dummy",
    ]
    assert [c.provider_code for c in registry.list_for_country("AT")] == [
        "de_dummy",
        "global_mail",
    ]
    assert [c.provider_code for c in registry.list_for_country("*")] == [
        "de_dummy",
        "global_mail",
        "gr_dummy",
    ]
    assert [c.provider_code for c in registry.list_for_country(None)] == [
        "de_dummy",
        "global_mail",
        "gr_dummy",
    ]

    assert isinstance(registry.get("GR_DUMMY"), _DummyGrConnector)
    with pytest.raises(UnknownBillConnectorError):
        registry.get("missing_provider")

    with pytest.raises(ValueError):
        registry.list_for_country("")

    assert registry.unregister("de_dummy") is True
    assert registry.unregister("de_dummy") is False

    # Verify module-level convenience functions work and clean up afterward
    try:
        register_connector(_DummyGrConnector, overwrite=True)
        assert isinstance(get_connector("gr_dummy"), _DummyGrConnector)
        assert any(c.provider_code == "gr_dummy" for c in list_connectors())
        assert any(c.provider_code == "gr_dummy" for c in list_connectors_for_country("GR"))
        assert not any(c.provider_code == "gr_dummy" for c in list_connectors_for_country("DE"))
    finally:
        unregister_connector("gr_dummy")
