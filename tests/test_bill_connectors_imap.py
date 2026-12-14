"""Unit, SSRF, TLS, pre-download size-cap, MIME extraction, and purity tests for email_imap."""

from __future__ import annotations

import ast
import imaplib
import io
import socket
import ssl
import struct
import zlib
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfWriter

from app.ingestion.file_guards import inspect_and_guard_file
from app.plugins.bill_connectors import (
    DEFAULT_CONNECTOR_TIMEOUT_SECONDS,
    DEFAULT_IMAP_PORT,
    ConnectorConfigError,
    EmailImapConnector,
    SsrfBlockedError,
    get_connector,
    list_connectors_for_country,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONNECTORS_DIR = PROJECT_ROOT / "app" / "plugins" / "bill_connectors"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette")

def _make_valid_pdf_bytes() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_valid_png_bytes() -> bytes:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


SAMPLE_PDF_BYTES = _make_valid_pdf_bytes()
SAMPLE_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
SAMPLE_PNG_BYTES = _make_valid_png_bytes()


def _fake_addrinfo(ips: list[str], port: int = 993) -> list[tuple[Any, ...]]:
    results: list[tuple[Any, ...]] = []
    for ip in ips:
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
        results.append((family, socket.SOCK_STREAM, 6, "", sockaddr))
    return results


@pytest.fixture()
def public_dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    dns_map: dict[str, list[str]] = {
        "imap.gmail.com": ["142.250.184.109"],
        "mail.example.com": ["93.184.216.34"],
        "internal.corp": ["10.0.0.25"],
        "metadata.internal": ["169.254.169.254"],
    }

    def _mock_getaddrinfo(host: str, port: int, type: int = 0) -> list[tuple[Any, ...]]:
        ips = dns_map.get(host)
        if not ips:
            raise socket.gaierror(f"Unknown host {host!r}")
        return _fake_addrinfo(ips, port)

    monkeypatch.setattr("app.plugins.bill_connectors.ssrf.socket.getaddrinfo", _mock_getaddrinfo)
    return dns_map


def _build_email_bytes(
    *,
    sender: str = "billing@dei.gr",
    subject: str = "Monthly Common Electricity Bill",
    body_text: str = "Attached is your monthly bill.",
    attachments: list[tuple[str, bytes, str, str]] | None = None,
) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "building@example.com"
    msg["Subject"] = subject
    msg.set_content(body_text)
    for filename, content, maintype, subtype in attachments or []:
        msg.add_attachment(content, maintype=maintype, subtype=subtype, filename=filename)
    return msg.as_bytes()


class FakeImapMessage:
    def __init__(
        self,
        *,
        uid: int,
        raw_email: bytes,
        rfc822_size: int | None = None,
        bodystructure: bytes | None = None,
        header_bytes: bytes | None = None,
    ) -> None:
        self.uid = uid
        self.raw_email = raw_email
        self.rfc822_size = rfc822_size if rfc822_size is not None else len(raw_email)
        self.bodystructure = bodystructure
        self.header_bytes = header_bytes


class FakeImapClient:
    def __init__(
        self,
        *,
        messages: list[FakeImapMessage] | None = None,
        uidvalidity: str = "100",
        login_error: Exception | None = None,
        select_status: str = "OK",
        search_error: Exception | None = None,
    ) -> None:
        self.messages = {m.uid: m for m in (messages or [])}
        self.uidvalidity = uidvalidity
        self.login_error = login_error
        self.select_status = select_status
        self.search_error = search_error
        self.untagged_responses: dict[str, list[bytes]] = {"UIDVALIDITY": [uidvalidity.encode("ascii")]}
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.logged_out = False
        self.selected_readonly: bool | None = None

    def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        self.calls.append(("login", (user, password)))
        if self.login_error is not None:
            raise self.login_error
        return "OK", [b"Logged in"]

    def select(self, mailbox: str = "INBOX", readonly: bool = False) -> tuple[str, list[bytes]]:
        self.calls.append(("select", (mailbox, readonly)))
        self.selected_readonly = readonly
        return self.select_status, [str(len(self.messages)).encode("ascii")]

    def uid(self, command: str, *args: Any) -> tuple[str, list[Any]]:
        self.calls.append(("uid", (command, *args)))
        cmd = command.upper()
        if cmd == "SEARCH":
            if self.search_error is not None:
                raise self.search_error
            uids = sorted(self.messages)
            # Mimic RFC 3501 UID range quirk: e.g. 10:* still returns highest UID 5 if max < 10
            if len(args) >= 3 and args[1] == "UID" and ":" in str(args[2]):
                start_str = str(args[2]).split(":", 1)[0]
                if start_str.isdigit() and uids:
                    min_uid = int(start_str)
                    filtered = [u for u in uids if u >= min_uid]
                    uids = filtered if filtered else [uids[-1]]
            payload = b" ".join(str(u).encode("ascii") for u in uids)
            return "OK", [payload]

        if cmd == "FETCH":
            uid = int(str(args[0]))
            query = str(args[1])
            msg = self.messages.get(uid)
            if msg is None:
                return "OK", []
            if "BODY.PEEK[]" in query:
                return "OK", [(f"1 (UID {uid} BODY[] {{{len(msg.raw_email)}}}".encode("ascii"), msg.raw_email), b")"]
            meta_parts = [f"1 (UID {uid} RFC822.SIZE {msg.rfc822_size}".encode("ascii")]
            if msg.bodystructure is not None:
                meta_parts.append(b"BODYSTRUCTURE " + msg.bodystructure)
            if "HEADER.FIELDS" in query:
                hdr = msg.header_bytes
                if hdr is None:
                    hdr = msg.raw_email.split(b"\r\n\r\n", 1)[0].split(b"\n\n", 1)[0] + b"\r\n\r\n"
                descriptor = b" ".join(meta_parts) + f" BODY[HEADER.FIELDS (FROM SUBJECT)] {{{len(hdr)}}}".encode("ascii")
                return "OK", [(descriptor, hdr), b")"]
            return "OK", [b" ".join(meta_parts) + b")"]

        return "BAD", []

    def logout(self) -> tuple[str, list[bytes]]:
        self.logged_out = True
        self.calls.append(("logout", ()))
        return "BYE", [b"Logging out"]


# ---------------------------------------------------------------------------
# 1. Purity, Metadata & Country-Agnostic Registry
# ---------------------------------------------------------------------------


def test_imap_modules_purity_and_line_limits() -> None:
    for py_file in (CONNECTORS_DIR / "_imap_helpers.py", CONNECTORS_DIR / "email_imap.py"):
        assert py_file.is_file(), f"Missing module {py_file}"
        lines = len(py_file.read_text(encoding="utf-8").splitlines())
        assert lines <= 450, f"{py_file.name} exceeds 450-line soft limit ({lines} lines)"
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
                        f"{py_file.name}:{node.lineno} imports forbidden {mod!r}"
                    )


def test_registry_exposes_email_imap_for_all_countries() -> None:
    connector = get_connector("email_imap")
    assert isinstance(connector, EmailImapConnector)
    assert connector.provider_code == "email_imap"
    assert connector.supported_countries == ("*",)
    assert connector.source_type == "email_inbox"
    assert connector.timeout == DEFAULT_CONNECTOR_TIMEOUT_SECONDS == 15.0

    for country in ("GR", "DE", "FR", "ES", "IT", "US"):
        codes = [c.provider_code for c in list_connectors_for_country(country)]
        assert "email_imap" in codes


# ---------------------------------------------------------------------------
# 2. Config Validation & Credential Masking
# ---------------------------------------------------------------------------


def test_email_imap_validate_and_mask_config() -> None:
    connector = EmailImapConnector()
    valid = connector.validate_config(
        {
            "imap_host": " mail.example.com ",
            "username": " bills@example.com ",
            "password": "super-secret-password",
        }
    )
    assert valid == {
        "imap_host": "mail.example.com",
        "imap_port": DEFAULT_IMAP_PORT,
        "username": "bills@example.com",
        "password": "super-secret-password",
        "folder": "INBOX",
        "sender_filter": None,
        "subject_filter": None,
        "unseen_only": False,
    }

    # Aliases & custom fields
    custom = connector.validate_config(
        {
            "host": "imap.gmail.com",
            "port": "1993",
            "username": "admin_user",
            "password": "pw",
            "folder": "Bills/2026",
            "sender_filter": "dei.gr",
            "subject_filter": "Λογαριασμός",
            "unseen_only": True,
        }
    )
    assert custom["imap_host"] == "imap.gmail.com"
    assert custom["imap_port"] == 1993
    assert custom["folder"] == "Bills/2026"
    assert custom["unseen_only"] is True

    masked = connector.mask_config(valid)
    assert masked["imap_host"] == "mail.example.com"
    assert masked["imap_port"] == 993
    assert masked["username"] == "****@example.com"
    assert masked["password"] == "********"
    assert "super-secret-password" not in str(masked)
    assert "bills@example.com" not in str(masked)

    masked_non_email = connector.mask_config({"imap_host": "imap.gmail.com", "username": "alice", "password": "x"})
    assert masked_non_email["username"] == "a****"
    assert masked_non_email["password"] == "********"
    assert connector.mask_config({})["password"] == ""

    bad_configs: list[Any] = [
        None,
        {},
        {"imap_host": "", "username": "u@d.com", "password": "p"},
        {"imap_host": "bad host.com", "username": "u@d.com", "password": "p"},
        {"imap_host": "user@mail.example.com", "username": "u@d.com", "password": "p"},
        {"imap_host": "mail.example.com", "imap_port": True, "username": "u", "password": "p"},
        {"imap_host": "mail.example.com", "imap_port": 70000, "username": "u", "password": "p"},
        {"imap_host": "mail.example.com", "username": "", "password": "p"},
        {"imap_host": "mail.example.com", "username": "u", "password": ""},
        {"imap_host": "mail.example.com", "username": "u", "password": "bad\npass"},
        {"imap_host": "mail.example.com", "username": "u", "password": "p", "folder": "INBOX\r\n"},
        {"imap_host": "mail.example.com", "username": "u", "password": "p", "unseen_only": "yes"},
    ]
    for bad in bad_configs:
        with pytest.raises(ConnectorConfigError):
            connector.validate_config(bad)


def test_email_imap_constructor_guards() -> None:
    with pytest.raises(ValueError):
        EmailImapConnector(timeout=0)
    with pytest.raises(ValueError):
        EmailImapConnector(max_attachment_bytes=0)
    with pytest.raises(ValueError):
        EmailImapConnector(max_scan_messages=0)
    with pytest.raises(ValueError):
        EmailImapConnector(max_batch_attachments=0)


# ---------------------------------------------------------------------------
# 3. SSRF & TLS Enforcement
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "blocked_host",
    ["127.0.0.1", "localhost", "10.0.0.1", "169.254.169.254", "::1", "[::ffff:127.0.0.1]", "internal.corp", "metadata.internal"],
)
def test_ssrf_blocks_non_public_imap_host_before_socket_connect(
    public_dns: dict[str, list[str]],
    blocked_host: str,
) -> None:
    called = False

    def fail_if_called(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("IMAP4_SSL must not be called when host is blocked by SSRF guard")

    connector = EmailImapConnector(imap_factory=fail_if_called)
    with pytest.raises(SsrfBlockedError):
        connector.fetch_bills({"imap_host": blocked_host, "username": "a@b.com", "password": "secret"})
    assert called is False


def test_default_imap4_ssl_uses_ssl_default_context_and_15s_timeout(
    public_dns: dict[str, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    fake_client = FakeImapClient(messages=[])

    def fake_imap4_ssl(host: str, port: int, *, ssl_context: ssl.SSLContext, timeout: float) -> FakeImapClient:
        captured["host"] = host
        captured["port"] = port
        captured["ssl_context"] = ssl_context
        captured["timeout"] = timeout
        return fake_client

    monkeypatch.setattr("app.plugins.bill_connectors.email_imap.imaplib.IMAP4_SSL", fake_imap4_ssl)

    connector = EmailImapConnector()
    res = connector.fetch_bills({"imap_host": "imap.gmail.com", "username": "b@x.gr", "password": "pw"})

    assert res.status == "no_new_bill"
    assert captured["host"] == "imap.gmail.com"
    assert captured["port"] == 993
    assert isinstance(captured["ssl_context"], ssl.SSLContext)
    assert captured["ssl_context"].verify_mode == ssl.CERT_REQUIRED
    assert captured["timeout"] == 15.0
    assert fake_client.selected_readonly is True
    assert fake_client.logged_out is True


# ---------------------------------------------------------------------------
# 4. Pre-Download RFC822.SIZE / BODYSTRUCTURE Checks (<= 5 MB)
# ---------------------------------------------------------------------------


def test_preflight_blocks_oversized_attachment_via_bodystructure_without_body_download(
    public_dns: dict[str, list[str]],
) -> None:
    # 8,000,000 octets base64 -> ~6,000,000 bytes decoded (> 5 MB)
    oversized_bs = (
        b'(("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "7BIT" 120 4)'
        b'("APPLICATION" "PDF" ("NAME" "huge.pdf") NIL NIL "BASE64" 8000000 NIL ("ATTACHMENT" ("FILENAME" "huge.pdf"))) "MIXED")'
    )
    msg = FakeImapMessage(uid=10, raw_email=b"should-never-be-downloaded", rfc822_size=8_002_000, bodystructure=oversized_bs)
    fake_client = FakeImapClient(messages=[msg])

    connector = EmailImapConnector(imap_factory=lambda *a, **kw: fake_client)
    res = connector.fetch_bills({"imap_host": "mail.example.com", "username": "u@x.gr", "password": "pw"})

    assert res.status == "parse_error"
    assert "5 MB" in (res.error_message or "")
    body_fetches = [c for c in fake_client.calls if c[0] == "uid" and c[1][0] == "FETCH" and "BODY.PEEK[]" in str(c[1][2])]
    assert body_fetches == []


def test_preflight_blocks_oversized_rfc822_size_without_bodystructure(
    public_dns: dict[str, list[str]],
) -> None:
    msg = FakeImapMessage(uid=11, raw_email=b"never-fetched", rfc822_size=6 * 1024 * 1024, bodystructure=None)
    fake_client = FakeImapClient(messages=[msg])

    connector = EmailImapConnector(imap_factory=lambda *a, **kw: fake_client)
    res = connector.fetch_bills({"imap_host": "mail.example.com", "username": "u@x.gr", "password": "pw"})

    assert res.status == "parse_error"
    body_fetches = [c for c in fake_client.calls if c[0] == "uid" and c[1][0] == "FETCH" and "BODY.PEEK[]" in str(c[1][2])]
    assert body_fetches == []


def test_preflight_skips_text_only_email_without_body_download(
    public_dns: dict[str, list[str]],
) -> None:
    text_only_bs = b'("TEXT" "HTML" ("CHARSET" "UTF-8") NIL NIL "QUOTED-PRINTABLE" 2048 40)'
    msg = FakeImapMessage(uid=12, raw_email=b"never-fetched", rfc822_size=2200, bodystructure=text_only_bs)
    fake_client = FakeImapClient(messages=[msg])

    connector = EmailImapConnector(imap_factory=lambda *a, **kw: fake_client)
    res = connector.fetch_bills({"imap_host": "mail.example.com", "username": "u@x.gr", "password": "pw"})

    assert res.status == "no_new_bill"
    body_fetches = [c for c in fake_client.calls if c[0] == "uid" and c[1][0] == "FETCH" and "BODY.PEEK[]" in str(c[1][2])]
    assert body_fetches == []


def test_preflight_allows_4_5mb_base64_pdf_whose_rfc822_is_6mb(
    public_dns: dict[str, list[str]],
) -> None:
    # 4.5 MB raw PDF in base64 is ~6.0 MB on wire, still <= 5 MB decoded!
    bs = (
        b'(("APPLICATION" "PDF" ("NAME" "bill.pdf") NIL NIL "BASE64" 6000000 NIL ("ATTACHMENT" ("FILENAME" "bill.pdf"))) "MIXED")'
    )
    raw = _build_email_bytes(attachments=[("bill.pdf", SAMPLE_PDF_BYTES, "application", "pdf")])
    msg = FakeImapMessage(uid=13, raw_email=raw, rfc822_size=6_005_000, bodystructure=bs)
    fake_client = FakeImapClient(messages=[msg])

    connector = EmailImapConnector(imap_factory=lambda *a, **kw: fake_client)
    res = connector.fetch_bills({"imap_host": "mail.example.com", "username": "u@x.gr", "password": "pw"})

    assert res.status == "ok"
    assert len(res.attachments) == 1
    assert res.attachments[0].content == SAMPLE_PDF_BYTES


# ---------------------------------------------------------------------------
# 5. MIME Extraction, Magic Bytes, Filters, Dedup & Error Redaction
# ---------------------------------------------------------------------------


def test_extracts_valid_attachments_filters_spoofed_files_and_feeds_file_guards(
    public_dns: dict[str, list[str]],
) -> None:
    raw = _build_email_bytes(
        sender="DEI e-Bill <ebill@dei.gr>",
        subject="Λογαριασμός Κοινοχρήστων Μαρτίου",
        attachments=[
            ("../../etc/dei_bill.exe", SAMPLE_PDF_BYTES, "application", "pdf"),
            ("scan_receipt.bin", SAMPLE_PNG_BYTES, "application", "octet-stream"),
            ("fake_bill.pdf", b"#!/bin/sh\nrm -rf /\n", "application", "pdf"),
        ],
    )
    bs = (
        b'(("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "7BIT" 100 3)'
        b'("APPLICATION" "PDF" ("NAME" "dei_bill.exe") NIL NIL "BASE64" 500)'
        b'("APPLICATION" "OCTET-STREAM" ("NAME" "scan_receipt.png") NIL NIL "BASE64" 400)'
        b'("APPLICATION" "PDF" ("NAME" "fake_bill.pdf") NIL NIL "BASE64" 100) "MIXED")'
    )
    msg = FakeImapMessage(uid=42, raw_email=raw, bodystructure=bs)
    fake_client = FakeImapClient(messages=[msg], uidvalidity="777")

    connector = EmailImapConnector(imap_factory=lambda *a, **kw: fake_client)
    res = connector.fetch_bills(
        {
            "imap_host": "mail.example.com",
            "username": "admin@building.gr",
            "password": "pw",
            "sender_filter": "dei.gr",
            "subject_filter": "Λογαριασμός",
        }
    )

    assert res.status == "ok"
    assert res.external_bill_id == "777:42"
    assert len(res.attachments) == 2
    assert res.attachments[0].filename == "dei_bill.pdf"
    assert res.attachments[0].content_type == "application/pdf"
    assert res.attachments[0].external_bill_id == "777:42#1"
    assert res.attachments[1].filename == "scan_receipt.png"
    assert res.attachments[1].content_type == "image/png"
    assert res.attachments[1].external_bill_id == "777:42#2"

    # Verify Pipeline 5B file_guards accepts extracted attachments cleanly
    for att in res.attachments:
        guarded = inspect_and_guard_file(att.content, filename=att.filename)
        assert guarded.original_size_bytes == len(att.content)
        assert guarded.sanitized_bytes
        assert guarded.file_type in ("pdf", "png", "jpeg")


def test_sender_subject_filters_and_uid_cursor_dedup(
    public_dns: dict[str, list[str]],
) -> None:
    m1 = FakeImapMessage(
        uid=10,
        raw_email=_build_email_bytes(
            sender="newsletter@spam.gr",
            subject="Promo",
            attachments=[("promo.pdf", SAMPLE_PDF_BYTES, "application", "pdf")],
        ),
    )
    m2 = FakeImapMessage(
        uid=11,
        raw_email=_build_email_bytes(
            sender="ebill@eydap.gr",
            subject="Water Bill 04/2026",
            attachments=[("eydap.jpg", SAMPLE_JPEG_BYTES, "image", "jpeg")],
        ),
    )
    fake_client = FakeImapClient(messages=[m1, m2], uidvalidity="555")
    connector = EmailImapConnector(imap_factory=lambda *a, **kw: fake_client)

    res = connector.fetch_bills(
        {
            "imap_host": "mail.example.com",
            "username": "u@x.gr",
            "password": "pw",
            "sender_filter": "eydap.gr",
        }
    )
    assert res.status == "ok"
    assert res.external_bill_id == "555:11"
    assert len(res.attachments) == 1
    assert res.attachments[0].content_type == "image/jpeg"
    # Message 10 was rejected by header preflight, so BODY.PEEK[] was never fetched for UID 10
    uid10_body_fetches = [
        c for c in fake_client.calls if c[0] == "uid" and c[1][0] == "FETCH" and c[1][1] == "10" and "BODY.PEEK[]" in str(c[1][2])
    ]
    assert uid10_body_fetches == []

    # Next poll with last_external_bill_id="555:11" returns no_new_bill (handles IMAP N:* quirk!)
    dedup = connector.fetch_bills(
        {"imap_host": "mail.example.com", "username": "u@x.gr", "password": "pw"},
        last_external_bill_id="555:11",
    )
    assert dedup.status == "no_new_bill"
    assert dedup.external_bill_id == "555:11"

    # UIDVALIDITY rollover resets cursor so UID 11 is accepted under new UIDVALIDITY
    fake_client.uidvalidity = "999"
    fake_client.untagged_responses["UIDVALIDITY"] = [b"999"]
    rollover = connector.fetch_bills(
        {"imap_host": "mail.example.com", "username": "u@x.gr", "password": "pw"},
        last_external_bill_id="555:11",
    )
    assert rollover.status == "ok"
    assert rollover.external_bill_id == "999:11"


def test_imap_error_redacts_password_and_username_and_always_logs_out(
    public_dns: dict[str, list[str]],
) -> None:
    secret_pw = "MyUltraSecretPass99!"
    secret_user = "manager@building.gr"
    fake_client = FakeImapClient(
        login_error=imaplib.IMAP4.error(f"LOGIN failed for {secret_user} with password {secret_pw}"),
    )
    connector = EmailImapConnector(imap_factory=lambda *a, **kw: fake_client)

    res = connector.fetch_bills(
        {"imap_host": "mail.example.com", "username": secret_user, "password": secret_pw}
    )
    assert res.status == "parse_error"
    assert res.error_message is not None
    assert secret_pw not in res.error_message
    assert "MyU" not in res.error_message
    assert secret_user not in res.error_message
    assert "********" in res.error_message
    assert fake_client.logged_out is True
