"""IMAP4_SSL email inbox bill connector (``email_imap``).

Polls a configured IMAP mailbox over TLS (`ssl.create_default_context()`, timeout 15.0s)
with mandatory pre-connection SSRF host/IP validation (`validate_public_host`),
pre-download `RFC822.SIZE` / `BODYSTRUCTURE` checks (<= 5 MB), and magic-byte filtering
(PDF/JPEG/PNG) for routing into `IngestionService` (Pipeline 5B).
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import imaplib
import re
import ssl
from collections.abc import Callable, Mapping
from typing import Any

from app.plugins.bill_connectors._imap_helpers import (
    extract_email_attachments,
    extract_fetch_blobs,
    inspect_preflight_metadata,
)
from app.plugins.bill_connectors._portal_helpers import (
    MAX_CONNECTOR_ATTACHMENT_BYTES,
    redact_sensitive_text,
)
from app.plugins.bill_connectors.base import (
    BaseBillConnector,
    ConnectorAttachment,
    ConnectorConfigError,
    ConnectorResult,
    mask_secret_value,
)
from app.plugins.bill_connectors.ssrf import (
    DEFAULT_CONNECTOR_TIMEOUT_SECONDS,
    SsrfBlockedError,
    validate_public_host,
)

DEFAULT_IMAP_PORT: int = 993
DEFAULT_IMAP_FOLDER: str = "INBOX"
DEFAULT_MAX_SCAN_MESSAGES: int = 20
MAX_IMAP_BATCH_ATTACHMENTS: int = 5

_UIDVALIDITY_RE = re.compile(rb"UIDVALIDITY\s+(\d+)", re.IGNORECASE)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _clean_optional_str(raw: Any, *, field_name: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ConnectorConfigError(f"email_imap '{field_name}' must be a string.")
    if _has_control_chars(raw):
        raise ConnectorConfigError(f"email_imap '{field_name}' contains invalid control characters.")
    cleaned = raw.strip()
    return cleaned or None


def _parse_imap_port(raw: Any) -> int:
    if raw is None or raw == "":
        return DEFAULT_IMAP_PORT
    if isinstance(raw, bool):
        raise ConnectorConfigError("email_imap 'imap_port' must be an integer between 1 and 65535.")
    if isinstance(raw, int):
        port = raw
    elif isinstance(raw, str) and raw.strip().isdigit():
        port = int(raw.strip())
    else:
        raise ConnectorConfigError("email_imap 'imap_port' must be an integer between 1 and 65535.")
    if port < 1 or port > 65535:
        raise ConnectorConfigError("email_imap 'imap_port' must be between 1 and 65535.")
    return port


def _mask_username(username: str | None) -> str:
    if not username:
        return ""
    cleaned = username.strip()
    if not cleaned:
        return ""
    if "@" in cleaned:
        local, domain = cleaned.rsplit("@", 1)
        if local and domain:
            return f"****@{domain}"
    return mask_secret_value(cleaned, visible_prefix=1)


def _parse_last_cursor(last_external_bill_id: str | None, current_uidvalidity: str | None) -> int | None:
    if not isinstance(last_external_bill_id, str):
        return None
    cleaned = last_external_bill_id.strip()
    if not cleaned:
        return None
    if ":" in cleaned:
        prev_uv, prev_uid_str = cleaned.split(":", 1)
        if not prev_uid_str.isdigit():
            return None
        if current_uidvalidity is not None and prev_uv != current_uidvalidity:
            return None
        return int(prev_uid_str)
    return int(cleaned) if cleaned.isdigit() else None


def _format_bill_id(uid: int, uidvalidity: str | None) -> str:
    return f"{uidvalidity}:{uid}" if uidvalidity else str(uid)


class EmailImapConnector(BaseBillConnector):
    """Country-agnostic IMAP4_SSL bill connector with SSRF guard and pre-download size checks."""

    default_supply_category: str = "general"
    source_type: str = "email_inbox"
    config_fields: tuple[str, ...] = (
        "imap_host",
        "imap_port",
        "username",
        "password",
        "folder",
        "sender_filter",
        "subject_filter",
        "unseen_only",
    )

    def __init__(
        self,
        *,
        timeout: float = DEFAULT_CONNECTOR_TIMEOUT_SECONDS,
        max_attachment_bytes: int = MAX_CONNECTOR_ATTACHMENT_BYTES,
        max_scan_messages: int = DEFAULT_MAX_SCAN_MESSAGES,
        max_batch_attachments: int = MAX_IMAP_BATCH_ATTACHMENTS,
        imap_factory: Callable[..., Any] | None = None,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be strictly positive.")
        if max_attachment_bytes <= 0:
            raise ValueError("max_attachment_bytes must be strictly positive.")
        if max_scan_messages <= 0:
            raise ValueError("max_scan_messages must be strictly positive.")
        if max_batch_attachments <= 0:
            raise ValueError("max_batch_attachments must be strictly positive.")
        self._timeout = float(timeout)
        self._max_attachment_bytes = int(max_attachment_bytes)
        self._max_scan_messages = int(max_scan_messages)
        self._max_batch_attachments = int(max_batch_attachments)
        self._imap_factory = imap_factory

    @property
    def provider_code(self) -> str:
        return "email_imap"

    @property
    def supported_countries(self) -> tuple[str, ...]:
        return ("*",)

    @property
    def timeout(self) -> float:
        return self._timeout

    def validate_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        """Validate IMAP4_SSL configuration and credentials structurally."""
        base = super().validate_config(config)
        raw_host = base.get("imap_host")
        if raw_host is None and "host" in base:
            raw_host = base.get("host")
        if not isinstance(raw_host, str) or not raw_host.strip():
            raise ConnectorConfigError("email_imap requires a non-empty 'imap_host' string.")
        imap_host = raw_host.strip()
        if any(ch.isspace() for ch in imap_host) or _has_control_chars(imap_host) or "@" in imap_host or "%" in imap_host:
            raise ConnectorConfigError("email_imap 'imap_host' contains invalid characters.")

        imap_port = _parse_imap_port(base.get("imap_port", base.get("port")))

        raw_user = base.get("username")
        if not isinstance(raw_user, str) or not raw_user.strip():
            raise ConnectorConfigError("email_imap requires a non-empty 'username' string.")
        if _has_control_chars(raw_user):
            raise ConnectorConfigError("email_imap 'username' contains invalid control characters.")
        username = raw_user.strip()

        raw_pass = base.get("password")
        if not isinstance(raw_pass, str) or not raw_pass:
            raise ConnectorConfigError("email_imap requires a non-empty 'password' string.")
        if _has_control_chars(raw_pass):
            raise ConnectorConfigError("email_imap 'password' contains invalid control characters.")

        folder = _clean_optional_str(base.get("folder"), field_name="folder") or DEFAULT_IMAP_FOLDER
        sender_filter = _clean_optional_str(base.get("sender_filter"), field_name="sender_filter")
        subject_filter = _clean_optional_str(base.get("subject_filter"), field_name="subject_filter")

        raw_unseen = base.get("unseen_only", False)
        if raw_unseen is None:
            unseen_only = False
        elif isinstance(raw_unseen, bool):
            unseen_only = raw_unseen
        else:
            raise ConnectorConfigError("email_imap 'unseen_only' must be a boolean.")

        return {
            "imap_host": imap_host,
            "imap_port": imap_port,
            "username": username,
            "password": raw_pass,
            "folder": folder,
            "sender_filter": sender_filter,
            "subject_filter": subject_filter,
            "unseen_only": unseen_only,
        }

    def mask_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        """Return redacted IMAP config (e.g. ``****@domain.com``, never plaintext password)."""
        if not isinstance(config, Mapping):
            return {
                "imap_host": "",
                "imap_port": DEFAULT_IMAP_PORT,
                "username": "",
                "password": "",
                "folder": DEFAULT_IMAP_FOLDER,
                "sender_filter": None,
                "subject_filter": None,
                "unseen_only": False,
            }
        raw_host = config.get("imap_host", config.get("host"))
        host_str = str(raw_host).strip() if isinstance(raw_host, str) else ""
        try:
            port_val = _parse_imap_port(config.get("imap_port", config.get("port")))
        except ConnectorConfigError:
            port_val = DEFAULT_IMAP_PORT
        raw_user = config.get("username")
        user_str = raw_user if isinstance(raw_user, str) else None
        raw_pass = config.get("password")
        has_password = isinstance(raw_pass, str) and bool(raw_pass)
        raw_folder = config.get("folder")
        folder_str = raw_folder.strip() if isinstance(raw_folder, str) and raw_folder.strip() else DEFAULT_IMAP_FOLDER
        sender = config.get("sender_filter") if isinstance(config.get("sender_filter"), str) else None
        subject = config.get("subject_filter") if isinstance(config.get("subject_filter"), str) else None
        unseen = bool(config.get("unseen_only")) if isinstance(config.get("unseen_only"), bool) else False
        return {
            "imap_host": host_str,
            "imap_port": port_val,
            "username": _mask_username(user_str),
            "password": "********" if has_password else "",
            "folder": folder_str,
            "sender_filter": sender.strip() or None if sender else None,
            "subject_filter": subject.strip() or None if subject else None,
            "unseen_only": unseen,
        }

    def fetch_bills(
        self,
        config: Mapping[str, Any],
        *,
        last_external_bill_id: str | None = None,
    ) -> ConnectorResult:
        """Poll IMAP4_SSL mailbox with pre-connection SSRF guard and pre-download size checks."""
        validated = self.validate_config(config)
        imap_host: str = validated["imap_host"]
        imap_port: int = validated["imap_port"]
        username: str = validated["username"]
        password: str = validated["password"]
        folder: str = validated["folder"]
        sender_filter: str | None = validated["sender_filter"]
        subject_filter: str | None = validated["subject_filter"]
        unseen_only: bool = validated["unseen_only"]
        cleaned_last_id = (
            last_external_bill_id.strip()
            if isinstance(last_external_bill_id, str) and last_external_bill_id.strip()
            else None
        )

        validate_public_host(imap_host, imap_port)
        ssl_context = ssl.create_default_context()
        factory = self._imap_factory or imaplib.IMAP4_SSL
        client: Any = None
        try:
            client = factory(imap_host, imap_port, ssl_context=ssl_context, timeout=self._timeout)
            login_status, _ = client.login(username, password)
            if login_status != "OK":
                return ConnectorResult(status="parse_error", error_message="IMAP authentication failed.")

            quoted_folder = folder if (folder.startswith('"') and folder.endswith('"')) else f'"{folder}"'
            select_status, _ = client.select(quoted_folder, readonly=True)
            if select_status != "OK":
                return ConnectorResult(status="parse_error", error_message=f"Unable to select IMAP folder {folder!r}.")

            uidvalidity = self._extract_uidvalidity(client)
            last_uid = _parse_last_cursor(cleaned_last_id, uidvalidity)

            criteria = ["UNSEEN"] if unseen_only else ["ALL"]
            if last_uid is not None:
                criteria = ["UID", f"{last_uid + 1}:*"] + ([] if not unseen_only else ["UNSEEN"])

            search_status, search_data = client.uid("SEARCH", None, *criteria)
            if search_status != "OK":
                return ConnectorResult(status="parse_error", error_message="IMAP UID SEARCH command failed.")

            uids = self._parse_uid_list(search_data)
            if last_uid is not None:
                uids = [uid for uid in uids if uid > last_uid]
            if not uids:
                return ConnectorResult(status="no_new_bill", external_bill_id=cleaned_last_id)

            return self._scan_messages(
                client=client,
                uids=uids[-self._max_scan_messages:],
                uidvalidity=uidvalidity,
                cleaned_last_id=cleaned_last_id,
                sender_filter=sender_filter,
                subject_filter=subject_filter,
            )
        except (SsrfBlockedError, ConnectorConfigError):
            raise
        except (imaplib.IMAP4.error, OSError, ssl.SSLError, TimeoutError) as exc:
            raw_err = str(exc).replace(password, "********") if password else str(exc)
            safe_msg = redact_sensitive_text(raw_err, (username,))
            return ConnectorResult(
                status="parse_error",
                error_message=f"IMAP transport/protocol error ({type(exc).__name__}): {safe_msg}",
            )
        finally:
            if client is not None:
                try:
                    client.logout()
                except Exception:
                    pass

    @staticmethod
    def _extract_uidvalidity(client: Any) -> str | None:
        raw_responses = getattr(client, "untagged_responses", None)
        if isinstance(raw_responses, Mapping):
            uv_list = raw_responses.get("UIDVALIDITY")
            if uv_list:
                raw_uv = uv_list[-1]
                val = str(
                    raw_uv.decode("ascii", errors="ignore")
                    if isinstance(raw_uv, (bytes, bytearray))
                    else raw_uv
                ).strip()
                if val.isdigit():
                    return val
            for entry in raw_responses.get("OK") or []:
                raw = entry if isinstance(entry, (bytes, bytearray)) else str(entry).encode("ascii", errors="ignore")
                match = _UIDVALIDITY_RE.search(raw)
                if match:
                    return match.group(1).decode("ascii")
        return None

    @staticmethod
    def _parse_uid_list(search_data: Any) -> list[int]:
        if not search_data:
            return []
        raw_line = search_data[0]
        if isinstance(raw_line, (bytes, bytearray)):
            tokens = bytes(raw_line).split()
        elif isinstance(raw_line, str):
            tokens = raw_line.encode("ascii", errors="ignore").split()
        else:
            return []
        return sorted({int(tok) for tok in tokens if tok.isdigit()})

    def _scan_messages(
        self,
        *,
        client: Any,
        uids: list[int],
        uidvalidity: str | None,
        cleaned_last_id: str | None,
        sender_filter: str | None,
        subject_filter: str | None,
    ) -> ConnectorResult:
        attachments: list[ConnectorAttachment] = []
        highest_bill_id: str | None = None
        oversized_seen = False
        meta_query = (
            "(RFC822.SIZE BODYSTRUCTURE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])"
            if (sender_filter or subject_filter)
            else "(RFC822.SIZE BODYSTRUCTURE)"
        )

        for uid in reversed(uids):
            if len(attachments) >= self._max_batch_attachments:
                break
            meta_status, meta_data = client.uid("FETCH", str(uid), meta_query)
            if meta_status != "OK" or not meta_data:
                continue

            should_download, is_oversized = inspect_preflight_metadata(
                meta_data,
                max_bytes=self._max_attachment_bytes,
                sender_filter=sender_filter,
                subject_filter=subject_filter,
            )
            if is_oversized:
                oversized_seen = True
                continue
            if not should_download:
                continue

            body_status, body_data = client.uid("FETCH", str(uid), "(BODY.PEEK[])")
            if body_status != "OK" or not body_data:
                continue
            _, blobs = extract_fetch_blobs(body_data)
            if not blobs:
                continue
            raw_email = max(blobs, key=len)
            bill_id = _format_bill_id(uid, uidvalidity)

            msg_attachments, part_oversized = extract_email_attachments(
                raw_email,
                uid=uid,
                bill_id=bill_id,
                max_bytes=self._max_attachment_bytes,
                sender_filter=sender_filter,
                subject_filter=subject_filter,
            )
            if part_oversized:
                oversized_seen = True
            if not msg_attachments:
                continue
            remaining = self._max_batch_attachments - len(attachments)
            attachments.extend(msg_attachments[:remaining])
            if highest_bill_id is None:
                highest_bill_id = bill_id

        if attachments:
            return ConnectorResult(
                status="ok",
                external_bill_id=highest_bill_id,
                attachments=tuple(attachments),
            )
        if oversized_seen:
            return ConnectorResult(
                status="parse_error",
                error_message="Email attachment exceeds maximum allowed size (5 MB).",
            )
        return ConnectorResult(status="no_new_bill", external_bill_id=cleaned_last_id)


__all__ = [
    "DEFAULT_IMAP_FOLDER",
    "DEFAULT_IMAP_PORT",
    "DEFAULT_MAX_SCAN_MESSAGES",
    "EmailImapConnector",
    "MAX_IMAP_BATCH_ATTACHMENTS",
]
