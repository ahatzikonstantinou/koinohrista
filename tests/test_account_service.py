"""Unit, security, QR-matrix, and AST purity tests for ``AccountService`` and ``_qr_svg``."""

from __future__ import annotations

import ast
import base64
import hashlib
import hmac
import struct
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.domain.iam import IamOrganizationRecord, IamSessionRecord, IamUserRecord
from app.iam._auth_helpers import TEST_ARGON2_MEMORY_COST, TEST_ARGON2_PARALLELISM, TEST_ARGON2_TIME_COST, Argon2PasswordService
from app.iam.crypto import FieldCryptoService
from app.iam.interfaces import ActorContext
from app.iam.step_up import verify_totp_code
from app.repositories import SQLAlchemyIAMRepository
from app.services import (
    AccountConflictError,
    AccountForbiddenError,
    AccountInvalidCredentialsError,
    AccountNotFoundError,
    AccountService,
    AccountValidationError,
)
from app.services._qr_svg import build_qr_matrix, render_qr_svg

PROJECT_ROOT = Path(__file__).resolve().parents[1]
QR_SVG_PATH = PROJECT_ROOT / "app" / "services" / "_qr_svg.py"
ACCOUNT_SERVICE_PATH = PROJECT_ROOT / "app" / "services" / "account_service.py"
FORBIDDEN_SERVICE_PREFIXES = ("sqlalchemy", "fastapi", "starlette")
FIXED_NOW = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)
TEST_MASTER_KEY = "test-master-key-for-account-service-2fa-001"


def _totp_for(secret_b32: str, at: datetime = FIXED_NOW) -> str:
    padded = secret_b32 + ("=" * ((-len(secret_b32)) % 8))
    key = base64.b32decode(padded, casefold=True)
    counter = int(at.timestamp()) // 30
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    pos = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[pos : pos + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def _make_passwords() -> Argon2PasswordService:
    return Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )


def _seed_account(
    db_session: Session,
    *,
    password: str = "CorrectHorse99!",
    email: str = "admin@koinohrista.test",
    is_active: bool = True,
    ui_preferences: dict | None = None,
) -> tuple[SQLAlchemyIAMRepository, IamOrganizationRecord, IamUserRecord, ActorContext, AccountService, FieldCryptoService]:
    repo = SQLAlchemyIAMRepository(db_session)
    passwords = _make_passwords()
    crypto = FieldCryptoService(TEST_MASTER_KEY)
    org = repo.create_organization(IamOrganizationRecord(name="Test Org"))
    user = repo.create_user(
        IamUserRecord(
            email=email,
            password_hash=passwords.hash_password(password),
            is_active=is_active,
            ui_preferences_json=ui_preferences or {},
        )
    )
    assert org.id is not None and user.id is not None
    current_session = repo.create_session(
        IamSessionRecord(
            token_hash=hashlib.sha256(b"current-session").hexdigest(),
            organization_id=org.id,
            user_id=user.id,
            active_role="org_admin",
            expires_at=FIXED_NOW + timedelta(hours=12),
        )
    )
    actor = ActorContext(
        user_uuid=user.public_uuid,
        organization_uuid=org.public_uuid,
        active_role="org_admin",
        session_uuid=current_session.public_uuid,
    )
    svc = AccountService.for_testing(
        repo,
        crypto_service=crypto,
        now_fn=lambda: FIXED_NOW,
    )
    return repo, org, user, actor, svc, crypto


def test_account_service_and_qr_ast_purity_and_line_limits() -> None:
    qr_source = QR_SVG_PATH.read_text(encoding="utf-8")
    assert len(qr_source.splitlines()) < 250
    qr_tree = ast.parse(qr_source)
    for node in ast.walk(qr_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name in {"html", "math"}
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module in {"__future__", "html"}

    svc_source = ACCOUNT_SERVICE_PATH.read_text(encoding="utf-8")
    assert len(svc_source.splitlines()) < 450
    svc_tree = ast.parse(svc_source)
    for node in ast.walk(svc_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(FORBIDDEN_SERVICE_PREFIXES)
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(FORBIDDEN_SERVICE_PREFIXES)


def test_qr_svg_matrix_patterns_bch_format_and_xml_safety() -> None:
    uri = "otpauth://totp/Koinohrista:owner%40example.com?secret=JBSWY3DPEHPK3PXP&issuer=Koinohrista&algorithm=SHA1&digits=6&period=30"
    matrix = build_qr_matrix(uri)
    size = len(matrix)
    assert size >= 29 and (size - 17) % 4 == 0

    # Verify all 3 finder patterns (outer 7x7 dark border, 5x5 light ring, 3x3 dark core)
    for r0, c0 in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(7):
            for dc in range(7):
                dist = max(abs(dr - 3), abs(dc - 3))
                expected = 0 if dist == 2 else 1
                assert matrix[r0 + dr][c0 + dc] == expected

    # Dark module at (size - 8, 8) & timing patterns
    assert matrix[size - 8][8] == 1
    for i in range(8, size - 8):
        assert matrix[6][i] == 1 - (i % 2)
        assert matrix[i][6] == 1 - (i % 2)

    # Read 15-bit format info around top-left finder and verify BCH(15, 5) parity + ECC-L (01)
    fmt_val = 0
    for i in range(15):
        if i < 6:
            bit = matrix[i][8]
        elif i == 6:
            bit = matrix[7][8]
        elif i == 7:
            bit = matrix[8][8]
        elif i == 8:
            bit = matrix[8][7]
        else:
            bit = matrix[8][14 - i]
        fmt_val |= bit << i
    unmasked = fmt_val ^ 0x5412
    assert (unmasked >> 13) == 0b01  # ECC-L
    rem = unmasked
    for shift in range(4, -1, -1):
        if (rem >> (shift + 10)) & 1:
            rem ^= 0x537 << shift
    assert rem == 0

    # V7+ version info test (payload > 134 bytes forces >= V7, size >= 45)
    long_uri = uri + "&extra=" + ("x" * 70)
    long_matrix = build_qr_matrix(long_uri)
    assert len(long_matrix) >= 45

    # SVG output is valid XML and escapes title attribute
    svg = render_qr_svg(uri, title='QR "Test" <Tag>')
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    assert root.attrib["aria-label"] == 'QR "Test" <Tag>'
    assert "viewBox" in root.attrib
    assert any(child.tag.endswith("path") for child in root)

    with pytest.raises(ValueError):
        render_qr_svg("")
    with pytest.raises(ValueError):
        render_qr_svg("abc", quiet_zone=-1)


def test_update_profile_persists_fields_preserves_density_and_audits(db_session: Session) -> None:
    repo, org, user, actor, svc, _ = _seed_account(
        db_session,
        ui_preferences={"density": {"units": {"b1": "compact_grid"}}},
    )

    res = svc.update_profile(
        actor,
        phone_e164="+30 691-234-5678",
        ui_language="en",
        reporting_currency="usd",
        locale_country_code="us",
        tax_residence_country="gr",
        preferred_messaging="viber",
        font_scale_pct=120,
        theme_mode="dark",
        accent_preset="custom",
        accent_custom_hex="#0f766e",
        ip_address="192.0.2.10",
    )

    assert res.user.phone_e164 == "+306912345678"
    assert res.user.ui_language == "en"
    assert res.user.reporting_currency == "USD"
    assert res.user.locale_country_code == "US"
    assert res.user.tax_residence_country == "GR"
    assert res.user.preferred_messaging == "viber"
    assert res.user.font_scale_pct == 120
    assert res.user.theme_mode == "dark"
    assert res.accent_preset == "custom"
    assert res.accent_custom_hex == "#0F766E"
    assert res.user.ui_preferences_json["density"] == {"units": {"b1": "compact_grid"}}

    # Clear phone and reset accent to calm
    res2 = svc.update_profile(actor, phone_e164="", accent_preset="calm", accent_custom_hex=None)
    assert res2.user.phone_e164 is None
    assert res2.accent_preset == "calm"
    assert res2.accent_custom_hex is None

    logs = repo.list_audit_logs(org.id, action="profile_updated")
    assert len(logs) == 2
    assert logs[0].actor_user_id == user.id
    assert logs[1].ip_address == "192.0.2.10"


def test_update_profile_validation_and_magic_link_guards(db_session: Session) -> None:
    _, org, _, actor, svc, _ = _seed_account(db_session)

    with pytest.raises(AccountValidationError):
        svc.update_profile(actor, phone_e164="6912345678")
    with pytest.raises(AccountValidationError):
        svc.update_profile(actor, font_scale_pct=150)
    with pytest.raises(AccountValidationError):
        svc.update_profile(actor, font_scale_pct=True)  # type: ignore[arg-type]
    with pytest.raises(AccountValidationError):
        svc.update_profile(actor, theme_mode="sepia")
    with pytest.raises(AccountValidationError):
        svc.update_profile(actor, accent_preset="custom")
    with pytest.raises(AccountValidationError):
        svc.update_profile(actor, accent_custom_hex="not-a-hex")
    with pytest.raises(AccountValidationError):
        svc.update_profile(actor, preferred_messaging="fax")
    with pytest.raises(AccountValidationError):
        svc.update_profile(actor, ui_language="xx")

    ml_actor = ActorContext(
        organization_uuid=org.public_uuid,
        active_role="magic_link",
        is_magic_link=True,
        magic_link_scope={"scope_type": "lease", "scope_id": 1},
    )
    with pytest.raises(AccountForbiddenError):
        svc.update_profile(ml_actor, ui_language="en")

    missing_actor = ActorContext(
        user_uuid="00000000-0000-4000-8000-000000000099",
        organization_uuid=org.public_uuid,
        active_role="org_admin",
    )
    with pytest.raises(AccountNotFoundError):
        svc.update_profile(missing_actor, ui_language="en")


def test_change_password_verifies_old_rotates_hash_and_revokes_other_sessions(db_session: Session) -> None:
    repo, org, user, actor, svc, _ = _seed_account(db_session, password="OldPassword123!")
    assert org.id is not None and user.id is not None

    other_session = repo.create_session(
        IamSessionRecord(
            token_hash=hashlib.sha256(b"other-session").hexdigest(),
            organization_id=org.id,
            user_id=user.id,
            active_role="org_admin",
            expires_at=FIXED_NOW + timedelta(hours=12),
        )
    )

    with pytest.raises(AccountInvalidCredentialsError):
        svc.change_password(actor, current_password="WrongPassword!", new_password="NewPassword456!")

    with pytest.raises(AccountValidationError):
        svc.change_password(actor, current_password="OldPassword123!", new_password="short")

    res = svc.change_password(
        actor,
        current_password="OldPassword123!",
        new_password="NewPassword456!",
        revoke_other_sessions=True,
        ip_address="198.51.100.7",
    )
    assert res.revoked_sessions_count == 1

    passwords = _make_passwords()
    assert res.user.password_hash is not None
    assert passwords.verify_password("NewPassword456!", res.user.password_hash)
    assert not passwords.verify_password("OldPassword123!", res.user.password_hash)

    # Current session remains active; other session was revoked
    active_sessions = repo.list_sessions_for_user(user.id, active_only=True, as_of=FIXED_NOW)
    assert [s.public_uuid for s in active_sessions] == [actor.session_uuid]
    revoked_other = repo.get_session_by_uuid(other_session.public_uuid)
    assert revoked_other is not None and revoked_other.revoked_at is not None

    # Change password again without revoking sessions
    third_session = repo.create_session(
        IamSessionRecord(
            token_hash=hashlib.sha256(b"third-session").hexdigest(),
            organization_id=org.id,
            user_id=user.id,
            active_role="org_admin",
            expires_at=FIXED_NOW + timedelta(hours=12),
        )
    )
    res2 = svc.change_password(
        actor,
        current_password="NewPassword456!",
        new_password="ThirdPassword789!",
        revoke_other_sessions=False,
    )
    assert res2.revoked_sessions_count == 0
    still_active = repo.list_sessions_for_user(user.id, active_only=True, as_of=FIXED_NOW)
    assert {s.public_uuid for s in still_active} == {actor.session_uuid, third_session.public_uuid}

    logs = repo.list_audit_logs(org.id, action="password_changed")
    assert len(logs) == 2
    assert "NewPassword456!" not in str(logs[0].new_value_json)
    assert "ThirdPassword789!" not in str(logs[1].new_value_json)


def test_totp_2fa_full_lifecycle_begin_confirm_and_disable(db_session: Session) -> None:
    repo, org, user, actor, svc, crypto = _seed_account(db_session, password="MySecretPassword1!")
    assert org.id is not None and user.id is not None

    # Cannot disable before enabling
    with pytest.raises(AccountConflictError):
        svc.disable_totp(actor, current_password="MySecretPassword1!", totp_code="123456")

    challenge = svc.begin_totp_setup(actor)
    assert len(challenge.secret_b32) >= 26
    assert challenge.otpauth_uri.startswith("otpauth://totp/Koinohrista:")
    assert f"secret={challenge.secret_b32}" in challenge.otpauth_uri
    assert "<svg " in challenge.qr_svg

    # Not persisted until confirmed
    stored_before = repo.get_user_by_id(user.id)
    assert stored_before is not None and stored_before.totp_secret_enc is None

    # Wrong code fails confirmation without persisting
    with pytest.raises(AccountValidationError):
        svc.confirm_totp_setup(actor, secret_b32=challenge.secret_b32, totp_code="000000")
    stored_still_none = repo.get_user_by_id(user.id)
    assert stored_still_none is not None and stored_still_none.totp_secret_enc is None

    # Valid code confirms and encrypts with FieldCryptoService
    valid_code = _totp_for(challenge.secret_b32, FIXED_NOW)
    confirm_res = svc.confirm_totp_setup(
        actor,
        secret_b32=challenge.secret_b32,
        totp_code=valid_code,
        ip_address="203.0.113.5",
    )
    assert confirm_res.totp_enabled is True
    assert confirm_res.user.totp_secret_enc is not None
    assert confirm_res.user.totp_secret_enc != challenge.secret_b32
    assert crypto.decrypt_totp_secret(confirm_res.user.totp_secret_enc) == challenge.secret_b32
    assert verify_totp_code(challenge.secret_b32, valid_code, now=FIXED_NOW)

    # Cannot begin or confirm again while already enabled
    with pytest.raises(AccountConflictError):
        svc.begin_totp_setup(actor)
    with pytest.raises(AccountConflictError):
        svc.confirm_totp_setup(actor, secret_b32=challenge.secret_b32, totp_code=valid_code)

    # Disable requires BOTH valid current_password AND valid TOTP code
    with pytest.raises(AccountInvalidCredentialsError):
        svc.disable_totp(actor, current_password="WrongPassword!", totp_code=valid_code)
    with pytest.raises(AccountInvalidCredentialsError):
        svc.disable_totp(actor, current_password="MySecretPassword1!", totp_code="999999")

    still_enabled = repo.get_user_by_id(user.id)
    assert still_enabled is not None and still_enabled.totp_secret_enc is not None

    disable_res = svc.disable_totp(
        actor,
        current_password="MySecretPassword1!",
        totp_code=valid_code,
        ip_address="203.0.113.5",
    )
    assert disable_res.totp_enabled is False
    assert disable_res.user.totp_secret_enc is None

    enabled_logs = repo.list_audit_logs(org.id, action="totp_enabled")
    disabled_logs = repo.list_audit_logs(org.id, action="totp_disabled")
    assert len(enabled_logs) == 1
    assert len(disabled_logs) == 1
    assert challenge.secret_b32 not in str(enabled_logs[0].new_value_json)
