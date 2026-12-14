"""Unit, mock-httpx, anti-CAPTCHA/WAF, SSRF, and purity tests for DEI & EYDAP portal connectors."""

from __future__ import annotations

import ast
import base64
import json
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.plugins.bill_connectors import (
    DEFAULT_CONNECTOR_TIMEOUT_SECONDS,
    DEFAULT_DEI_COMMON_ENDPOINT_URL,
    DEFAULT_EYDAP_COMMON_ENDPOINT_URL,
    ConnectorConfigError,
    GrDeiCommonConnector,
    GrEydapCommonConnector,
    SsrfBlockedError,
    get_connector,
    list_connectors_for_country,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONNECTORS_DIR = PROJECT_ROOT / "app" / "plugins" / "bill_connectors"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette")

SAMPLE_PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
SAMPLE_PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


def _fake_addrinfo(ips: list[str], port: int = 443) -> list[tuple[Any, ...]]:
    results: list[tuple[Any, ...]] = []
    for ip in ips:
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
        results.append((family, socket.SOCK_STREAM, 6, "", sockaddr))
    return results


@pytest.fixture()
def public_dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Stub DNS resolution so public portal hosts resolve to public IPs offline."""
    dns_map: dict[str, list[str]] = {
        "ebill.dei.gr": ["93.184.216.34"],
        "cdn.dei.gr": ["1.1.1.1"],
        "www.eydap.gr": ["93.184.216.35"],
        "bills.eydap.gr": ["1.0.0.1"],
        "internal.corp": ["10.0.0.42"],
    }

    def _mock_getaddrinfo(host: str, port: int, type: int = 0) -> list[tuple[Any, ...]]:
        ips = dns_map.get(host)
        if not ips:
            raise socket.gaierror(f"Unknown host {host!r}")
        return _fake_addrinfo(ips, port)

    monkeypatch.setattr("app.plugins.bill_connectors.ssrf.socket.getaddrinfo", _mock_getaddrinfo)
    return dns_map


# ---------------------------------------------------------------------------
# 1. Purity, Metadata & Country-Aware Registry Integration
# ---------------------------------------------------------------------------


def test_portal_connector_modules_have_zero_framework_imports() -> None:
    target_files = [
        CONNECTORS_DIR / "_portal_helpers.py",
        CONNECTORS_DIR / "gr_dei_common.py",
        CONNECTORS_DIR / "gr_eydap_common.py",
    ]
    for py_file in target_files:
        assert py_file.is_file(), f"Missing module {py_file}"
        line_count = len(py_file.read_text(encoding="utf-8").splitlines())
        assert line_count <= 450, f"{py_file.name} exceeds 450-line soft limit ({line_count} lines)"
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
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


def test_default_registry_exposes_dei_and_eydap_only_for_greece() -> None:
    dei = get_connector("gr_dei_common")
    eydap = get_connector("gr_eydap_common")

    assert isinstance(dei, GrDeiCommonConnector)
    assert dei.provider_code == "gr_dei_common"
    assert dei.supported_countries == ("GR",)
    assert dei.default_supply_category == "electricity"
    assert dei.source_type == "provider_api"
    assert dei.config_fields == ("contract_number",)
    assert dei.endpoint_url == DEFAULT_DEI_COMMON_ENDPOINT_URL
    assert dei.timeout == DEFAULT_CONNECTOR_TIMEOUT_SECONDS == 15.0

    assert isinstance(eydap, GrEydapCommonConnector)
    assert eydap.provider_code == "gr_eydap_common"
    assert eydap.supported_countries == ("GR",)
    assert eydap.default_supply_category == "water"
    assert eydap.source_type == "provider_api"
    assert eydap.config_fields == ("am_prefix",)
    assert eydap.endpoint_url == DEFAULT_EYDAP_COMMON_ENDPOINT_URL
    assert eydap.timeout == DEFAULT_CONNECTOR_TIMEOUT_SECONDS == 15.0

    gr_codes = [c.provider_code for c in list_connectors_for_country("GR")]
    assert "gr_dei_common" in gr_codes
    assert "gr_eydap_common" in gr_codes

    for non_gr in ("DE", "ES", "IT", "US"):
        other_codes = [c.provider_code for c in list_connectors_for_country(non_gr)]
        assert "gr_dei_common" not in other_codes
        assert "gr_eydap_common" not in other_codes


# ---------------------------------------------------------------------------
# 2. Config Validation & Credential Masking
# ---------------------------------------------------------------------------


def test_dei_validate_and_mask_config() -> None:
    connector = GrDeiCommonConnector()

    assert connector.validate_config(
        {"contract_number": " 001234567890 ", "unexpected_extra": "ignored"}
    ) == {"contract_number": "001234567890"}

    assert connector.mask_config({"contract_number": "123456789012", "secret": "leak"}) == {
        "contract_number": "1234********"
    }
    assert connector.mask_config({"contract_number": "123"}) == {"contract_number": "****"}
    assert connector.mask_config({"contract_number": None}) == {"contract_number": ""}
    assert connector.mask_config({"contract_number": True}) == {"contract_number": ""}
    assert connector.mask_config({}) == {"contract_number": ""}

    invalid_configs: list[Any] = [
        None,
        "123456789012",
        {},
        {"contract_number": None},
        {"contract_number": True},
        {"contract_number": 123456789012},  # int rejected to prevent leading-zero loss
        {"contract_number": ""},
        {"contract_number": "   "},
        {"contract_number": "12345678901"},  # 11 digits
        {"contract_number": "1234567890123"},  # 13 digits
        {"contract_number": "12345678901A"},  # letter
        {"contract_number": "1234-5678-90"},  # hyphens
        {"contract_number": "١٢٣٤٥٦٧٨٩٠١٢"},  # non-ASCII Arabic-Indic digits
    ]
    for bad in invalid_configs:
        with pytest.raises(ConnectorConfigError):
            connector.validate_config(bad)


def test_eydap_validate_and_mask_config() -> None:
    connector = GrEydapCommonConnector()

    assert connector.validate_config(
        {"am_prefix": " 0123456 ", "extra": "dropped"}
    ) == {"am_prefix": "0123456"}
    assert connector.validate_config({"registry_prefix": "7654321"}) == {
        "am_prefix": "7654321"
    }

    assert connector.mask_config({"am_prefix": "1234567", "extra": "hidden"}) == {
        "am_prefix": "123****"
    }
    assert connector.mask_config({"registry_prefix": "7654321"}) == {
        "am_prefix": "765****"
    }
    assert connector.mask_config({"am_prefix": "12"}) == {"am_prefix": "****"}
    assert connector.mask_config({"am_prefix": None}) == {"am_prefix": ""}
    assert connector.mask_config({"am_prefix": False}) == {"am_prefix": ""}

    invalid_configs: list[Any] = [
        None,
        [],
        {},
        {"am_prefix": None},
        {"am_prefix": True},
        {"am_prefix": 1234567},
        {"am_prefix": ""},
        {"am_prefix": "123456"},  # 6 digits
        {"am_prefix": "12345678"},  # 8 digits
        {"am_prefix": "123456A"},  # letter
        {"am_prefix": "123-456"},  # hyphen
        {"am_prefix": "١٢٣٤٥٦٧"},  # non-ASCII digits
    ]
    for bad in invalid_configs:
        with pytest.raises(ConnectorConfigError):
            connector.validate_config(bad)


def test_connector_constructor_guards() -> None:
    with pytest.raises(ValueError):
        GrDeiCommonConnector(endpoint_url="   ")
    with pytest.raises(ValueError):
        GrDeiCommonConnector(timeout=0)
    with pytest.raises(ValueError):
        GrDeiCommonConnector(max_attachment_bytes=0)
    with pytest.raises(ValueError):
        GrEydapCommonConnector(endpoint_url="")
    with pytest.raises(ValueError):
        GrEydapCommonConnector(timeout=-1.0)
    with pytest.raises(ValueError):
        GrEydapCommonConnector(max_attachment_bytes=-5)


# ---------------------------------------------------------------------------
# 3. Happy Paths (Direct PDF, JSON + Secondary PDF / Base64, HTML) & Dedup
# ---------------------------------------------------------------------------


def test_dei_direct_pdf_download_filename_sanitization_and_dedup(
    public_dns: dict[str, list[str]],
) -> None:
    observed_params: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed_params.append(dict(request.url.params))
        return httpx.Response(
            200,
            content=SAMPLE_PDF_BYTES,
            headers={
                "Content-Type": "application/pdf",
                "X-Bill-Id": "DEI-2026-03",
                "Content-Disposition": 'attachment; filename="../../etc/dei_march_2026.exe"',
            },
        )

    connector = GrDeiCommonConnector(transport=httpx.MockTransport(handler))
    res = connector.fetch_bills({"contract_number": "012345678901"})

    assert observed_params == [{"contract_number": "012345678901"}]
    assert res.status == "ok"
    assert res.external_bill_id == "DEI-2026-03"
    assert len(res.attachments) == 1
    att = res.attachments[0]
    assert att.content == SAMPLE_PDF_BYTES
    assert att.content_type == "application/pdf"
    assert att.external_bill_id == "DEI-2026-03"
    # Traversal stripped and .pdf extension enforced from magic bytes
    assert att.filename == "dei_march_2026.pdf"
    assert "/" not in att.filename and ".." not in att.filename

    # Same external_bill_id returns no_new_bill
    dedup = connector.fetch_bills(
        {"contract_number": "012345678901"},
        last_external_bill_id="DEI-2026-03",
    )
    assert dedup.status == "no_new_bill"
    assert dedup.external_bill_id == "DEI-2026-03"
    assert dedup.attachments == ()


def test_eydap_json_lookup_secondary_download_and_early_dedup(
    public_dns: dict[str, list[str]],
) -> None:
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        if request.url.path == "/api/public/common-bills":
            assert request.url.params.get("am_prefix") == "1234567"
            return httpx.Response(
                200,
                json={
                    "bills": [
                        {
                            "bill_id": "EYDAP-2026-04",
                            "pdf_url": "https://bills.eydap.gr/download/2026-04.pdf",
                            "filename": "eydap_2026_04.pdf",
                        },
                        {
                            "bill_id": "EYDAP-2026-03",
                            "pdf_url": "https://bills.eydap.gr/download/2026-03.pdf",
                        },
                    ]
                },
            )
        if request.url.path == "/download/2026-04.pdf":
            return httpx.Response(
                200,
                content=SAMPLE_PDF_BYTES,
                headers={"Content-Type": "application/pdf"},
            )
        return httpx.Response(404)

    connector = GrEydapCommonConnector(transport=httpx.MockTransport(handler))

    # Passing last_external_bill_id="EYDAP-2026-03" skips 03 and downloads only 04
    result = connector.fetch_bills(
        {"am_prefix": "1234567"},
        last_external_bill_id="EYDAP-2026-03",
    )
    assert result.status == "ok"
    assert result.external_bill_id == "EYDAP-2026-04"
    assert len(result.attachments) == 1
    assert result.attachments[0].filename == "eydap_2026_04.pdf"
    assert requested_paths == ["/api/public/common-bills", "/download/2026-04.pdf"]

    # When both entries are already seen, no PDF download is performed at all
    requested_paths.clear()
    only_seen_connector = GrEydapCommonConnector(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={"bill": {"bill_id": "EYDAP-2026-04", "pdf_url": "https://bills.eydap.gr/download/2026-04.pdf"}},
            )
        )
    )
    no_new = only_seen_connector.fetch_bills(
        {"am_prefix": "1234567"},
        last_external_bill_id="EYDAP-2026-04",
    )
    assert no_new.status == "no_new_bill"
    assert no_new.external_bill_id == "EYDAP-2026-04"


def test_portal_json_base64_and_html_link_and_empty_states(
    public_dns: dict[str, list[str]],
) -> None:
    b64_png = base64.b64encode(SAMPLE_PNG_BYTES).decode("ascii")
    dei_b64 = GrDeiCommonConnector(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                json={"bill_id": "DEI-IMG-1", "content_base64": b64_png},
            )
        )
    )
    res_b64 = dei_b64.fetch_bills({"contract_number": "123456789012"})
    assert res_b64.status == "ok"
    assert res_b64.external_bill_id == "DEI-IMG-1"
    assert res_b64.attachments[0].content_type == "image/png"
    assert res_b64.attachments[0].filename.endswith(".png")

    # HTML public view with relative PDF download link
    def html_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/public/common-bills":
            html = (
                "<!doctype html><html><body>"
                '<div data-bill-id="EYDAP-HTML-99">'
                '<a href="/files/bill99.pdf">Λήψη Λογαριασμού PDF</a>'
                "</div></body></html>"
            )
            return httpx.Response(200, text=html, headers={"Content-Type": "text/html; charset=utf-8"})
        if request.url.path == "/files/bill99.pdf":
            return httpx.Response(200, content=SAMPLE_PDF_BYTES, headers={"Content-Type": "application/pdf"})
        return httpx.Response(404)

    eydap_html = GrEydapCommonConnector(transport=httpx.MockTransport(html_handler))
    res_html = eydap_html.fetch_bills({"am_prefix": "1234567"})
    assert res_html.status == "ok"
    assert res_html.external_bill_id == "EYDAP-HTML-99"
    assert res_html.attachments[0].content == SAMPLE_PDF_BYTES

    # Empty / no-new-bill responses (HTTP 204, JSON empty list, Greek HTML empty state)
    for empty_resp in (
        httpx.Response(204),
        httpx.Response(200, json={"bills": []}),
        httpx.Response(200, json={"has_bill": False}),
        httpx.Response(404, json={"status": "no_bill"}),
        httpx.Response(
            200,
            text="<html><body><p>Δεν βρέθηκε λογαριασμός για τον Α.Μ.</p></body></html>",
            headers={"Content-Type": "text/html; charset=utf-8"},
        ),
    ):
        conn = GrEydapCommonConnector(
            transport=httpx.MockTransport(lambda _r, resp=empty_resp: resp)
        )
        out = conn.fetch_bills({"am_prefix": "1234567"})
        assert out.status == "no_new_bill"
        assert out.attachments == ()


# ---------------------------------------------------------------------------
# 4. Strict Anti-CAPTCHA / WAF Policy (Never Bypass — Return blocked_captcha)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "challenge_response",
    [
        httpx.Response(
            503,
            text="<html><head><title>Just a moment...</title></head><body>cloudflare _cf_chl</body></html>",
            headers={"Content-Type": "text/html", "cf-mitigated": "challenge"},
        ),
        httpx.Response(
            200,
            text='<html><body><div class="cf-turnstile" data-sitekey="abc"></div></body></html>',
            headers={"Content-Type": "text/html"},
        ),
        httpx.Response(
            200,
            text='<html><body><script src="https://www.google.com/recaptcha/api.js"></script><div class="g-recaptcha"></div></body></html>',
            headers={"Content-Type": "text/html"},
        ),
        httpx.Response(
            200,
            text='<html><body><div class="h-captcha"></div>Please verify you are human</body></html>',
            headers={"Content-Type": "text/html"},
        ),
        httpx.Response(
            403,
            text="Access Denied",
            headers={"Content-Type": "text/plain"},
        ),
        httpx.Response(
            429,
            json={"error": "rate_limited"},
        ),
        httpx.Response(
            405,
            text="",
            headers={"x-amzn-waf-action": "captcha"},
        ),
        httpx.Response(
            200,
            json={"captcha_required": True},
        ),
    ],
)
def test_captcha_and_waf_responses_return_blocked_captcha_immediately(
    public_dns: dict[str, list[str]],
    challenge_response: httpx.Response,
) -> None:
    call_count = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return challenge_response

    dei = GrDeiCommonConnector(transport=httpx.MockTransport(handler))
    res = dei.fetch_bills({"contract_number": "123456789012"})

    # Single request only: never retries, waits out, or attempts to bypass challenge
    assert call_count == 1
    assert res.status == "blocked_captcha"
    assert res.attachments == ()
    assert res.error_message


def test_secondary_pdf_download_captcha_and_valid_pdf_no_false_positive(
    public_dns: dict[str, list[str]],
) -> None:
    # 1) Secondary PDF URL returning Turnstile HTML -> blocked_captcha
    def secondary_captcha_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/public/common-bills":
            return httpx.Response(200, json={"bill_id": "DEI-1", "pdf_url": "https://cdn.dei.gr/doc.pdf"})
        return httpx.Response(
            200,
            text='<html><body><div class="cf-turnstile"></div></body></html>',
            headers={"Content-Type": "text/html"},
        )

    blocked = GrDeiCommonConnector(transport=httpx.MockTransport(secondary_captcha_handler)).fetch_bills(
        {"contract_number": "123456789012"}
    )
    assert blocked.status == "blocked_captcha"

    # 2) Valid binary PDF containing the word "captcha" inside PDF bytes must NOT false-positive
    pdf_with_word = b"%PDF-1.4\n% comment mentioning captcha in terms\n%%EOF\n"
    ok = GrEydapCommonConnector(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, content=pdf_with_word, headers={"Content-Type": "application/pdf"})
        )
    ).fetch_bills({"am_prefix": "1234567"})
    assert ok.status == "ok"
    assert ok.attachments[0].content == pdf_with_word


# ---------------------------------------------------------------------------
# 5. SSRF, Redirect Guard, 5 MB Size Cap & Error Redaction
# ---------------------------------------------------------------------------


def test_ssrf_and_redirect_guards_block_unsafe_targets(
    public_dns: dict[str, list[str]],
) -> None:
    reached_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        reached_urls.append(str(request.url))
        if request.url.path == "/redirect-metadata":
            return httpx.Response(302, headers={"Location": "https://169.254.169.254/latest/meta-data/"})
        if request.url.path == "/json-ssrf":
            return httpx.Response(200, json={"bill_id": "B1", "pdf_url": "https://internal.corp/secret.pdf"})
        if request.url.path == "/json-http-downgrade":
            return httpx.Response(200, json={"bill_id": "B2", "pdf_url": "http://cdn.dei.gr/bill.pdf"})
        return httpx.Response(200, content=SAMPLE_PDF_BYTES)

    transport = httpx.MockTransport(handler)

    # Direct private/loopback endpoint blocked before hitting transport
    loopback_conn = GrDeiCommonConnector(
        endpoint_url="https://127.0.0.1/api/bills",
        transport=transport,
    )
    with pytest.raises(SsrfBlockedError):
        loopback_conn.fetch_bills({"contract_number": "123456789012"})
    assert reached_urls == []

    # 302 redirect to cloud metadata IP blocked
    redirect_conn = GrDeiCommonConnector(
        endpoint_url="https://ebill.dei.gr/redirect-metadata",
        transport=transport,
    )
    with pytest.raises(SsrfBlockedError):
        redirect_conn.fetch_bills({"contract_number": "123456789012"})
    assert not any("169.254.169.254" in u for u in reached_urls)

    # JSON pdf_url pointing to RFC1918 DNS host blocked
    json_ssrf_conn = GrEydapCommonConnector(
        endpoint_url="https://www.eydap.gr/json-ssrf",
        transport=transport,
    )
    with pytest.raises(SsrfBlockedError):
        json_ssrf_conn.fetch_bills({"am_prefix": "1234567"})
    assert not any("internal.corp" in u for u in reached_urls)

    # JSON pdf_url attempting HTTPS -> HTTP downgrade blocked
    downgrade_conn = GrDeiCommonConnector(
        endpoint_url="https://ebill.dei.gr/json-http-downgrade",
        transport=transport,
    )
    with pytest.raises(SsrfBlockedError):
        downgrade_conn.fetch_bills({"contract_number": "123456789012"})
    assert not any(u.startswith("http://") for u in reached_urls)


def test_payload_size_cap_parse_errors_and_secret_redaction(
    public_dns: dict[str, list[str]],
) -> None:
    # 1) Oversized Content-Length rejected cleanly as parse_error
    oversized_header = GrDeiCommonConnector(
        max_attachment_bytes=1024,
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                content=SAMPLE_PDF_BYTES,
                headers={"Content-Length": "2048", "Content-Type": "application/pdf"},
            )
        ),
    )
    res_len = oversized_header.fetch_bills({"contract_number": "123456789012"})
    assert res_len.status == "parse_error"
    assert "exceeds" in (res_len.error_message or "")

    # 2) Oversized body without Content-Length rejected during streaming
    class _ChunkedStream(httpx.SyncByteStream):
        def __iter__(self):  # type: ignore[no-untyped-def]
            yield b"%PDF-1.4\n"
            yield b"0" * 400
            yield b"0" * 400

    oversized_stream = GrEydapCommonConnector(
        max_attachment_bytes=512,
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, stream=_ChunkedStream())),
    )
    res_stream = oversized_stream.fetch_bills({"am_prefix": "1234567"})
    assert res_stream.status == "parse_error"
    assert "exceeded maximum allowed size" in (res_stream.error_message or "")

    # 3) Corrupt non-PDF response body and malformed JSON return parse_error
    for bad_resp in (
        httpx.Response(500, text="Internal Server Error"),
        httpx.Response(200, content=b"{not-valid-json", headers={"Content-Type": "application/json"}),
        httpx.Response(
            200,
            text="<html><body><h1>Unexpected portal redesign without links</h1></body></html>",
            headers={"Content-Type": "text/html"},
        ),
        httpx.Response(
            200,
            content=json.dumps({"bill_id": "X1", "pdf_base64": base64.b64encode(b"not-a-pdf").decode()}).encode(),
            headers={"Content-Type": "application/json"},
        ),
    ):
        conn = GrDeiCommonConnector(transport=httpx.MockTransport(lambda _r, r=bad_resp: r))
        err_res = conn.fetch_bills({"contract_number": "123456789012"})
        assert err_res.status == "parse_error"

    # 4) Transport timeout echoing full URL never leaks raw 12-digit contract_number
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"Timed out reading {request.url}", request=request)

    timeout_conn = GrDeiCommonConnector(transport=httpx.MockTransport(timeout_handler))
    timeout_res = timeout_conn.fetch_bills({"contract_number": "987654321098"})
    assert timeout_res.status == "parse_error"
    assert "987654321098" not in (timeout_res.error_message or "")
    assert "987*********" in (timeout_res.error_message or "")
