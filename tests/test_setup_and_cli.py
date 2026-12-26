"""Unit, security, CLI, and AST purity tests for ``FirstRunSetupService`` and ``app.cli``."""

from __future__ import annotations

import ast
import getpass
import io
import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

import app.cli as cli_mod
from app.countries import CountryRegistry
from app.domain.iam import IamMagicLinkRecord, IamOrganizationRecord, IamUserRecord
from app.iam import LocalBuiltInAuthProvider, SubscriptionPolicyGuard
from app.iam._auth_helpers import hash_token
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.repositories import SQLAlchemyIAMRepository
from app.services import (
    DEFAULT_TRIAL_DAYS,
    FirstRunSetupService,
    OnboardingService,
    SelfRegistrationDisabledError,
    SetupAlreadyCompletedError,
    SetupConflictError,
    SetupNotFoundError,
    SetupValidationError,
    get_self_registration_enabled,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SETUP_SERVICE_PATH = PROJECT_ROOT / "app" / "services" / "setup_service.py"
CLI_PATH = PROJECT_ROOT / "app" / "cli.py"
FORBIDDEN_SERVICE_PREFIXES = ("sqlalchemy", "fastapi", "starlette")
FORBIDDEN_CLI_PREFIXES = ("click", "typer", "rich", "fastapi", "starlette")
FIXED_NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


def _make_service(
    db_session: Session,
    *,
    deployment_mode: str | None = None,
    self_registration_enabled: bool | None = None,
) -> tuple[FirstRunSetupService, SQLAlchemyIAMRepository]:
    repo = SQLAlchemyIAMRepository(db_session)
    svc = FirstRunSetupService.for_testing(
        repo,
        deployment_mode=deployment_mode,
        self_registration_enabled=self_registration_enabled,
        now_fn=lambda: FIXED_NOW,
    )
    return svc, repo


@pytest.fixture
def regional_country_pack(monkeypatch: pytest.MonkeyPatch) -> None:
    load = CountryRegistry.load
    greece = load("GR")
    policy = greece.rental_policies[0]
    zone = policy.rent["time_zone"]
    ontario = replace(
        policy,
        subdivision="CA-ON",
        rent={
            "time_zone": replace(
                zone,
                mode="restricted",
                default="America/Toronto",
                allowed=("America/Toronto", "America/Thunder_Bay"),
                override_at=("organization",),
            )
        },
    )
    british_columbia = replace(
        policy,
        subdivision="CA-BC",
        rent={"time_zone": replace(zone, default="America/Vancouver")},
    )
    canada = replace(greece, country_code="CA", rental_policies=(ontario, british_columbia))
    monkeypatch.setattr(CountryRegistry, "load", staticmethod(lambda code: canada if code == "CA" else load(code)))
    monkeypatch.setattr(CountryRegistry, "list_available", staticmethod(lambda: ("CA", "GR")))


def test_setup_service_and_cli_ast_purity() -> None:
    setup_tree = ast.parse(SETUP_SERVICE_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(setup_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(FORBIDDEN_SERVICE_PREFIXES)
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(FORBIDDEN_SERVICE_PREFIXES)

    cli_tree = ast.parse(CLI_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(cli_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(FORBIDDEN_CLI_PREFIXES)
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(FORBIDDEN_CLI_PREFIXES)


def test_self_registration_env_defaults_and_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEPLOYMENT_MODE", raising=False)
    monkeypatch.delenv("ENABLE_SELF_REGISTRATION", raising=False)
    assert get_self_registration_enabled() is False
    assert get_self_registration_enabled(deployment_mode="saas") is True

    monkeypatch.setenv("ENABLE_SELF_REGISTRATION", "true")
    assert get_self_registration_enabled(deployment_mode="self_hosted") is True

    monkeypatch.setenv("ENABLE_SELF_REGISTRATION", "false")
    assert get_self_registration_enabled(deployment_mode="saas") is False

    monkeypatch.setenv("ENABLE_SELF_REGISTRATION", "maybe")
    with pytest.raises(ValueError, match="Unsupported ENABLE_SELF_REGISTRATION"):
        get_self_registration_enabled()


def test_first_run_setup_lifecycle_dual_role_and_404_lock(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DEPLOYMENT_MODE", raising=False)
    monkeypatch.delenv("ENABLE_SELF_REGISTRATION", raising=False)
    svc, repo = _make_service(db_session)

    assert svc.is_setup_required() is True
    assert svc.is_self_registration_enabled() is False

    result = svc.complete_first_run_setup(
        "Κτήριο Ευδόξου",
        "  Admin@Example.COM ",
        "StrongPass!123",
        enable_dual_role=True,
        ui_language="el",
        ip_address="192.168.1.10",
    )
    db_session.flush()

    assert result.deployment_mode == "self_hosted"
    assert result.organization.name == "Κτήριο Ευδόξου"
    assert result.organization.subscription_status == "active"
    assert result.organization.property_country_code == "GR"
    assert result.organization.property_subdivision is None
    assert result.organization.property_time_zone == "Europe/Athens"
    assert result.user.email == "admin@example.com"
    assert result.user.is_platform_admin is True
    assert result.user.password_hash is not None
    assert "StrongPass!123" not in result.user.password_hash
    assert {r.role for r in result.roles} == {"org_admin", "building_admin", "unit_owner"}
    assert all(r.scope_type == "organization" for r in result.roles)
    assert svc.is_setup_required() is False

    # Verify Argon2id password works with LocalBuiltInAuthProvider
    provider = LocalBuiltInAuthProvider.for_testing(repo)
    session = provider.authenticate_with_password(
        email="admin@example.com",
        password="StrongPass!123",
        as_of=FIXED_NOW,
    )
    assert session.actor.user_uuid == result.user.public_uuid
    assert session.actor.organization_uuid == result.organization.public_uuid

    # Audit log recorded
    assert result.organization.id is not None
    logs = repo.list_audit_logs(result.organization.id, action="first_run_setup_completed")
    assert len(logs) == 1
    assert logs[0].actor_user_id == result.user.id
    assert logs[0].ip_address == "192.168.1.10"
    assert logs[0].new_value_json is not None
    assert logs[0].new_value_json["is_platform_admin"] is True

    # Permanent 404 lock after first user exists (even with invalid inputs)
    with pytest.raises(SetupAlreadyCompletedError) as exc_info:
        svc.complete_first_run_setup("Second Org", "other@example.com", "StrongPass!123")
    assert exc_info.value.http_status == 404
    assert repo.count_users() == 1


def test_first_run_setup_single_role_and_validation(db_session: Session) -> None:
    svc, repo = _make_service(db_session)

    with pytest.raises(SetupValidationError) as exc_org:
        svc.complete_first_run_setup("   ", "admin@example.com", "StrongPass!123")
    assert exc_org.value.http_status == 422

    with pytest.raises(SetupValidationError):
        svc.complete_first_run_setup("Org", "not-an-email", "StrongPass!123")

    with pytest.raises(SetupValidationError):
        svc.complete_first_run_setup("Org", "admin@example.com", "short")

    with pytest.raises(SetupValidationError):
        svc.complete_first_run_setup("Org", "admin@example.com", "StrongPass!123", ui_language="fr")

    assert repo.count_users() == 0

    result = svc.complete_first_run_setup(
        "Single Role Org",
        "single@example.com",
        "StrongPass!123",
        enable_dual_role=False,
        ui_language="en",
    )
    assert [r.role for r in result.roles] == ["org_admin"]
    assert result.user.ui_language == "en"


def test_self_service_registration_guard_self_hosted_vs_saas(db_session: Session) -> None:
    # Disabled by default in self_hosted -> 404
    self_hosted_svc, repo = _make_service(db_session, deployment_mode="self_hosted")
    assert self_hosted_svc.is_self_registration_enabled() is False
    with pytest.raises(SelfRegistrationDisabledError) as exc_info:
        self_hosted_svc.register_self_service_org("New Org", "user1@example.com", "StrongPass!123")
    assert exc_info.value.http_status == 404
    assert repo.count_users() == 0

    # Enabled in saas -> trialing org + non-platform-admin user
    saas_svc, _ = _make_service(db_session, deployment_mode="saas")
    assert saas_svc.is_self_registration_enabled() is True
    reg = saas_svc.register_self_service_org(
        "SaaS Tenant Org",
        "owner@saas-example.com",
        "StrongPass!123",
        enable_dual_role=True,
        ui_language="el",
    )
    db_session.flush()

    assert reg.organization.subscription_status == "trialing"
    assert reg.organization.trial_ends_at == FIXED_NOW + timedelta(days=DEFAULT_TRIAL_DAYS)
    assert reg.user.is_platform_admin is False
    assert {r.role for r in reg.roles} == {"org_admin", "building_admin", "unit_owner"}

    assert reg.organization.id is not None
    reg_logs = repo.list_audit_logs(reg.organization.id, action="self_service_org_registered")
    assert len(reg_logs) == 1

    # Duplicate email -> 409 conflict
    with pytest.raises(SetupConflictError) as conflict_exc:
        saas_svc.register_self_service_org("Other Org", "OWNER@saas-example.com", "StrongPass!123")
    assert conflict_exc.value.http_status == 409

    # Explicit opt-in in self_hosted creates active org
    self_hosted_open, _ = _make_service(
        db_session,
        deployment_mode="self_hosted",
        self_registration_enabled=True,
    )
    reg2 = self_hosted_open.register_self_service_org(
        "Self Hosted Org 2",
        "owner2@example.com",
        "StrongPass!123",
        enable_dual_role=False,
    )
    assert reg2.organization.subscription_status == "active"
    assert reg2.organization.trial_ends_at is None
    assert reg2.user.is_platform_admin is False
    assert [r.role for r in reg2.roles] == ["org_admin"]


@pytest.mark.usefixtures("regional_country_pack")
@pytest.mark.parametrize("operation", ["complete_first_run_setup", "register_self_service_org"])
def test_setup_validates_and_persists_property_jurisdiction(
    db_session: Session, operation: str,
) -> None:
    service, repo = _make_service(db_session, deployment_mode="saas", self_registration_enabled=True)
    create_org = getattr(service, operation)
    credentials = ("Regional Org", "regional@example.com", "StrongPass!123")
    for fields, error in (
        ({}, "Select a property country"),
        ({"property_country_code": "ZZ"}, "unavailable"),
        ({"property_country_code": "CA"}, "Select a property subdivision"),
        ({"property_country_code": "CA", "property_subdivision": "GR-A"}, "supported property subdivision"),
        ({"property_country_code": "CA", "property_subdivision": "CA-ON"}, "supported property time zone"),
        (
            {"property_country_code": "CA", "property_subdivision": "CA-BC", "property_time_zone": "Europe/Athens"},
            "supported property time zone",
        ),
    ):
        with pytest.raises(SetupValidationError, match=error):
            create_org(*credentials, **fields)
    assert repo.list_organizations(active_only=False) == []
    assert repo.count_users() == 0

    result = create_org(
        *credentials,
        property_country_code=" ca ",
        property_subdivision=" ca-on ",
        property_time_zone=" America/Thunder_Bay ",
        locale_country_code="GB",
        reporting_currency="GBP",
        tax_residence_country="DE",
        ui_language="en",
    )
    db_session.expire_all()
    org = repo.get_organization_by_uuid(result.organization.public_uuid)
    assert org is not None
    assert (org.property_country_code, org.property_subdivision, org.property_time_zone) == (
        "CA", "CA-ON", "America/Thunder_Bay",
    )
    assert org.allow_multi_country is False
    assert (result.user.locale_country_code, result.user.reporting_currency, result.user.tax_residence_country) == (
        "GB", "GBP", "DE",
    )
    assert org.id is not None
    audit = repo.list_audit_logs(org.id)[0].new_value_json
    assert audit is not None
    assert audit["property_time_zone"] == "America/Thunder_Bay"


@pytest.mark.usefixtures("regional_country_pack")
def test_invite_claim_uses_existing_organization_jurisdiction(db_session: Session) -> None:
    service, repo = _make_service(db_session, self_registration_enabled=True)
    setup = service.complete_first_run_setup(
        "Regional Org", "admin@example.com", "StrongPass!123",
        property_country_code="CA", property_subdivision="CA-BC",
    )
    assert setup.organization.id is not None
    assert setup.organization.property_time_zone == "America/Vancouver"
    other = service.register_self_service_org(
        "Greek Org", "greek-admin@example.com", "StrongPass!123", property_country_code="GR",
    )
    user = repo.create_user(IamUserRecord(
        email="invitee@example.com", is_active=False, locale_country_code="GR", reporting_currency="EUR",
    ))
    token = "test-invite-token"
    repo.create_magic_link(IamMagicLinkRecord(
        token_hash=hash_token(token),
        organization_id=setup.organization.id,
        user_id=user.id,
        scope_type="organization",
        expires_at=FIXED_NOW + timedelta(days=1),
        permissions_json={"purpose": "invite_claim", "role": "org_admin"},
    ))

    claim = OnboardingService.for_testing(repo).claim_invite(token, "InvitePass!123", as_of=FIXED_NOW)
    assert claim.user.is_active
    assert claim.organization == setup.organization
    assert claim.user.locale_country_code == "GR"
    assert claim.user.reporting_currency == "EUR"
    db_session.expire_all()
    organizations = {org.public_uuid: org for org in repo.list_organizations()}
    assert organizations == {org.public_uuid: org for org in (setup.organization, other.organization)}


def test_grant_grace_period_authorization_and_audit(db_session: Session) -> None:
    svc, repo = _make_service(db_session, deployment_mode="saas")
    setup_res = svc.complete_first_run_setup(
        "Platform Org",
        "platform@example.com",
        "StrongPass!123",
    )
    target_org = repo.create_organization(
        IamOrganizationRecord(
            name="Expired Customer Org",
            subscription_status="expired",
            is_active=True,
        )
    )
    regular_user = repo.create_user(
        IamUserRecord(
            email="orgadmin@customer.com",
            password_hash="x",
            is_active=True,
            is_platform_admin=False,
        )
    )
    db_session.flush()

    platform_actor = ActorContext(
        user_uuid=setup_res.user.public_uuid,
        organization_uuid=setup_res.organization.public_uuid,
        active_role="org_admin",
    )
    regular_actor = ActorContext(
        user_uuid=regular_user.public_uuid,
        organization_uuid=target_org.public_uuid,
        active_role="org_admin",
    )
    magic_actor = ActorContext(
        organization_uuid=target_org.public_uuid,
        active_role="tenant",
        is_magic_link=True,
        magic_link_scope={"scope_type": "lease", "scope_id": 1},
    )

    # Non-platform-admin / magic-link / None without via_cli -> 404 Zero Enumeration
    for bad_actor in (None, regular_actor, magic_actor):
        with pytest.raises(SiloAccessDeniedError):
            svc.grant_grace_period(target_org.public_uuid, 14, "Check cleared", actor=bad_actor)

    # Validation checks
    with pytest.raises(SetupValidationError):
        svc.grant_grace_period(target_org.public_uuid, 0, "Invalid days", actor=platform_actor)
    with pytest.raises(SetupValidationError):
        svc.grant_grace_period(target_org.public_uuid, 14, "   ", actor=platform_actor)
    with pytest.raises(SetupNotFoundError) as not_found:
        svc.grant_grace_period("not-a-uuid", 14, "Valid reason", actor=platform_actor)
    assert not_found.value.http_status == 404

    # Valid platform-admin grant
    guard = SubscriptionPolicyGuard(deployment_mode="saas", now_fn=lambda: FIXED_NOW)
    grace_res = svc.grant_grace_period(
        target_org.public_uuid,
        10,
        "Bank wire pending verification",
        actor=platform_actor,
        ip_address="10.0.0.5",
    )
    db_session.flush()

    assert grace_res.previous_status == "expired"
    assert grace_res.organization.subscription_status == "grace"
    assert grace_res.grace_ends_at == FIXED_NOW + timedelta(days=10)
    guard.check_write_access(grace_res.organization, as_of=FIXED_NOW)

    assert target_org.id is not None
    logs = repo.list_audit_logs(target_org.id, action="subscription_grace_granted")
    assert len(logs) == 1
    assert logs[0].actor_user_id == setup_res.user.id
    assert logs[0].old_value_json == {"subscription_status": "expired", "grace_ends_at": None}
    assert logs[0].new_value_json is not None
    assert logs[0].new_value_json["days"] == 10
    assert logs[0].new_value_json["via_cli"] is False


@pytest.mark.usefixtures("regional_country_pack")
def test_cli_create_admin_and_grant_grace_with_session_factory(
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    TestingSessionLocal = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    def _fast_service(repo: SQLAlchemyIAMRepository) -> FirstRunSetupService:
        return FirstRunSetupService.for_testing(repo, now_fn=lambda: FIXED_NOW)

    # 1. Interactive getpass mismatch -> exit code 1
    prompts = iter(["SecretPass!123", "Mismatch!123"])
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: next(prompts))
    err_buf = io.StringIO()
    code_mismatch = cli_mod.main(
        ["create-admin", "--org-name", "CLI Org", "--email", "cli@example.com"],
        session_factory=TestingSessionLocal,
        init_db=False,
        service_factory=_fast_service,
        stderr=err_buf,
    )
    assert code_mismatch == 1
    assert "do not match" in err_buf.getvalue()

    # 2. Password via stdin + JSON output -> exit code 0
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    code_ok = cli_mod.main(
        [
            "create-admin",
            "--org-name",
            "CLI Building Org",
            "--email",
            "cli-admin@example.com",
            "--property-country",
            "CA",
            "--property-subdivision",
            "CA-ON",
            "--property-time-zone",
            "America/Toronto",
            "--password-stdin",
            "--json",
        ],
        session_factory=TestingSessionLocal,
        init_db=False,
        service_factory=_fast_service,
        stdin=io.StringIO("CliStrongPass!123\n"),
        stdout=out_buf,
        stderr=err_buf,
    )
    assert code_ok == 0, err_buf.getvalue()
    created = json.loads(out_buf.getvalue())
    assert created["status"] == "ok"
    assert created["email"] == "cli-admin@example.com"
    assert created["is_platform_admin"] is True
    assert created["property_country_code"] == "CA"
    assert created["property_subdivision"] == "CA-ON"
    assert created["property_time_zone"] == "America/Toronto"
    assert set(created["roles"]) == {"org_admin", "building_admin", "unit_owner"}

    # 3. Second create-admin -> exit code 1 (setup already completed)
    err_dup = io.StringIO()
    code_dup = cli_mod.main(
        [
            "create-admin",
            "--org-name",
            "Another Org",
            "--email",
            "other@example.com",
            "--password-stdin",
        ],
        session_factory=TestingSessionLocal,
        init_db=False,
        service_factory=_fast_service,
        stdin=io.StringIO("CliStrongPass!123\n"),
        stderr=err_dup,
    )
    assert code_dup == 1
    assert "already been completed" in err_dup.getvalue()

    # 4. grant-grace via CLI -> updates org to grace & logs audit with via_cli=True
    grace_out = io.StringIO()
    grace_err = io.StringIO()
    code_grace = cli_mod.main(
        [
            "grant-grace",
            "--org",
            created["organization_uuid"],
            "--days",
            "14",
            "--reason",
            "CLI invoice grace",
            "--json",
        ],
        session_factory=TestingSessionLocal,
        init_db=False,
        service_factory=_fast_service,
        stdout=grace_out,
        stderr=grace_err,
    )
    assert code_grace == 0, grace_err.getvalue()
    grace_payload = json.loads(grace_out.getvalue())
    assert grace_payload["subscription_status"] == "grace"
    assert grace_payload["days"] == 14

    with TestingSessionLocal() as verify_session:
        repo = SQLAlchemyIAMRepository(verify_session)
        org = repo.get_organization_by_uuid(created["organization_uuid"])
        assert org is not None and org.id is not None
        assert org.subscription_status == "grace"
        logs = repo.list_audit_logs(org.id, action="subscription_grace_granted")
        assert len(logs) == 1
        assert logs[0].new_value_json is not None
        assert logs[0].new_value_json["via_cli"] is True


def test_cli_subprocess_entrypoint(tmp_path: Path) -> None:
    env = os.environ.copy()
    env.pop("DATABASE_URL", None)
    env["KOINOHRISTA_DATA_DIR"] = str(tmp_path)

    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.cli",
            "create-admin",
            "--org-name",
            "Subprocess Org",
            "--email",
            "sub@example.com",
            "--password-stdin",
            "--json",
        ],
        input="SubprocessPass!123\n",
        text=True,
        capture_output=True,
        cwd=str(PROJECT_ROOT),
        env=env,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    assert payload["email"] == "sub@example.com"
    assert payload["is_platform_admin"] is True

    res_grace = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.cli",
            "grant-grace",
            "--org",
            payload["organization_uuid"],
            "--days",
            "7",
            "--reason",
            "Subprocess grace test",
            "--skip-init-db",
            "--json",
        ],
        text=True,
        capture_output=True,
        cwd=str(PROJECT_ROOT),
        env=env,
        check=False,
    )
    assert res_grace.returncode == 0, res_grace.stderr
    grace_payload = json.loads(res_grace.stdout)
    assert grace_payload["subscription_status"] == "grace"
    assert grace_payload["days"] == 7
