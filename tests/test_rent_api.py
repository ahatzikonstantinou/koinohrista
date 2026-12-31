from __future__ import annotations

from base64 import b64encode
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import inspect
import json
from pathlib import Path
import struct
from uuid import uuid4
import zoneinfo
from zlib import compress, crc32

from fastapi.routing import APIRoute
import pytest
from sqlalchemy.exc import IntegrityError

from app.domain.building import ApartmentRecord, BuildingRecord, LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.rent import LeaseRentTermRecord
from app.engines.rent_review_engine import RentReviewClause
from app.iam._auth_helpers import Argon2PasswordService
from app.iam.crypto import FieldCryptoService
from app.iam.dependencies import get_current_actor
from app.iam.interfaces import ActorContext
from app.main import app
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository
from app.repositories.rent_repo import SQLAlchemyIndicatorRepository, SQLAlchemyRentRepository
from app.routers import rent as rent_routes
from app.routers import _payment_profile_routes as payment_profile_routes
from app.routers._rent_indicator_routes import router as indicator_router
from app.routers.rent import router
from app.services.indicator_fetcher import IndicatorDocument, IndicatorFetcher
from app.services.rent_review_service import RentReviewRule, RentReviewService


INDICATORS = "/api/v2/rent-billing/indicators"
PAYMENT_PROFILES = "/api/v2/payment-profiles"
PROFILE = {"country_code": "GR", "profile_code": "ELSTAT_DKT87"}
MONTH = "2025-07-01"
SOURCE = "https://www.statistics.gr/documents/20181/c73e236e-ba88-561e-6803-80790be5fef2"
PDF = Path(__file__).parent / "fixtures" / "elstat_dkt87_2025_m07.pdf"
START, REVIEW = date(2025, 1, 1), date(2026, 1, 1)
RULE = RentReviewRule(
    "v1", {"mode": "proposal", "approval": "explicit", "input": "fixed_pct"},
    RentReviewClause("annual", "fixed_percentage", percentage=Decimal(5)),
    required_documents=("agreement",),
)


def test_rent_router_exposes_card_and_scheduler_contracts() -> None:
    endpoints = [route for branch in (router, indicator_router, payment_profile_routes.router)
                 for route in branch.routes if isinstance(route, APIRoute)]
    routes = {
        (route.path if route.path.startswith("/api/v2") else f"/api/v2{route.path}", tuple(sorted(route.methods)))
        for route in endpoints
    }
    assert routes == {
        ("/api/v2/buildings/{building_uuid}/rent-tab", ("GET",)),
        ("/api/v2/leases/{lease_uuid}/rent-charges", ("GET",)),
        ("/api/v2/leases/{lease_uuid}/rent-charges/generate", ("POST",)),
        ("/api/v2/leases/{lease_uuid}/backfill/preview", ("POST",)),
        ("/api/v2/leases/{lease_uuid}/backfill/commit", ("POST",)),
        ("/api/v2/rent-billing/run", ("POST",)),
        ("/api/v2/rent-billing/status", ("GET",)),
        ("/api/v2/leases/{lease_uuid}/rent-reviews", ("GET",)),
        ("/api/v2/leases/{lease_uuid}/rent-reviews/{review_uuid}/decision", ("POST",)),
        (INDICATORS, ("GET",)),
        (f"{INDICATORS}/refresh", ("POST",)),
        (f"{INDICATORS}/import", ("POST",)),
        (f"{INDICATORS}/manual", ("POST",)),
        (f"{INDICATORS}/manual/{{candidate_uuid}}", ("GET",)),
        (f"{INDICATORS}/manual/{{candidate_uuid}}/validate", ("POST",)),
        (f"{PAYMENT_PROFILES}/{{target_uuid}}", ("GET",)),
        (f"{PAYMENT_PROFILES}/{{target_uuid}}", ("PUT",)),
    }
    assert all(not inspect.iscoroutinefunction(route.endpoint) for route in endpoints)


def test_rent_client_uses_same_public_paths_and_exports() -> None:
    source = Path("app/frontend/js/core/_api_rent.js").read_text(encoding="utf-8")
    for export in (
        "fetchRentTabOverview",
        "fetchRentCharges",
        "generateRentCharges",
        "previewRentBackfill",
        "commitRentBackfill",
        "runRentBilling",
        "fetchRentBillingStatus",
        "fetchRentReviews",
        "decideRentReview",
        "fetchRentIndicators",
        "refreshRentIndicators",
        "importRentIndicatorDocument",
        "submitRentIndicatorValue",
        "fetchRentIndicatorValue",
        "validateRentIndicatorValue",
        "fetchPaymentProfiles",
        "savePaymentProfiles",
    ):
        assert f"export function {export}" in source
    assert "/api/v2/buildings/${encodeURIComponent(buildingUuid)}/rent-tab" in source
    assert "/api/v2/leases/${encodeURIComponent(leaseUuid)}/rent-charges" in source
    assert "/api/v2/rent-billing/run" in source
    assert "/api/v2/rent-billing/status" in source
    assert "/api/v2/leases/${encodeURIComponent(leaseUuid)}/backfill/preview" in source
    assert "/api/v2/leases/${encodeURIComponent(leaseUuid)}/backfill/commit" in source
    assert "/api/v2/leases/${encodeURIComponent(leaseUuid)}/rent-reviews/${encodeURIComponent(reviewUuid)}/decision" in source
    assert f'const indicatorPath = "{INDICATORS}";' in source
    assert f"{PAYMENT_PROFILES}/${{encodeURIComponent(targetUuid)}}" in source
    assert 'method: "PUT", body: payload' in source
    for path in ("/refresh", "/import", "/manual", "/manual/${encodeURIComponent(candidateUuid)}/validate"):
        assert f"${{indicatorPath}}{path}" in source
    for field in ("country_code", "profile_code", "reference_period", "source_url", "file"):
        assert f'form.append("{field}",' in source


def test_rent_api_locales_have_the_same_keys() -> None:
    def keys(tree, prefix=""):
        for key, value in tree.items():
            path = f"{prefix}{key}"
            if isinstance(value, dict):
                yield from keys(value, f"{path}.")
            else:
                yield path

    locales = Path("app/frontend/locales")
    el, en = (json.loads((locales / f"{language}.json").read_text(encoding="utf-8")) for language in ("el", "en"))
    assert set(keys(el)) == set(keys(en))


def test_rent_router_is_mounted_once_on_application() -> None:
    paths = app.openapi()["paths"]
    assert set(paths) >= {
        "/api/v2/leases/{lease_uuid}/rent-charges",
        "/api/v2/leases/{lease_uuid}/rent-charges/generate",
        "/api/v2/leases/{lease_uuid}/backfill/preview",
        "/api/v2/leases/{lease_uuid}/backfill/commit",
        "/api/v2/rent-billing/run",
        "/api/v2/rent-billing/status",
        "/api/v2/leases/{lease_uuid}/rent-reviews",
        "/api/v2/leases/{lease_uuid}/rent-reviews/{review_uuid}/decision",
        INDICATORS,
        f"{INDICATORS}/refresh",
        f"{INDICATORS}/import",
        f"{INDICATORS}/manual",
        f"{INDICATORS}/manual/{{candidate_uuid}}",
        f"{INDICATORS}/manual/{{candidate_uuid}}/validate",
    }
    assert set(paths["/api/v2/leases/{lease_uuid}/rent-charges"]) == {"get"}
    assert set(paths["/api/v2/rent-billing/run"]) == {"post"}
    assert set(paths["/api/v2/rent-billing/status"]) == {"get"}
    assert set(paths[f"{PAYMENT_PROFILES}/{{target_uuid}}"]) == {"get", "put"}


def test_public_api_reexports_rent_client() -> None:
    source = Path("app/frontend/js/core/api.js").read_text(encoding="utf-8")
    assert 'export * from "./_api_rent.js";' in source


PROFILE_IBAN = "GR1601101250000000012300695"
PROFILE_PASSWORD = "payment-profile-test-password"


@pytest.fixture
def payment_destination(db_session, default_org, sign_in, monkeypatch):
    crypto = FieldCryptoService("payment-profile-test-key")
    monkeypatch.setattr(payment_profile_routes, "get_field_crypto_service", lambda: crypto)
    actor = sign_in(default_org)
    iam = SQLAlchemyIAMRepository(db_session)
    user = iam.get_user_by_uuid(actor.user_uuid)
    user = iam.update_user(replace(user, password_hash=Argon2PasswordService().hash_password(PROFILE_PASSWORD)))
    building = SQLAlchemyBuildingRepository(db_session).create_building(BuildingRecord(
        name="Payment destination", organization_id=default_org.id, beneficiary_name="Payment recipient",
        iban_encrypted=crypto.encrypt_iban(PROFILE_IBAN), iban_hmac=crypto.compute_iban_hmac(PROFILE_IBAN),
    ))
    db_session.commit()
    return building, user, crypto


def _profile_request(beneficiary="Payment recipient", **approval):
    return {
        "currency": "EUR", "current_password": PROFILE_PASSWORD,
        "approval": {"beneficiary_name": beneficiary, "iban": PROFILE_IBAN, "verified": True, **approval},
    }


def _static_png(pixel=0):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc32(kind + data))

    return b64encode(
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 25, 25, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", compress((bytes(1) + bytes([pixel]) * 25) * 25)) + chunk(b"IEND", b"")
    ).decode("ascii")


def test_payment_profile_first_put_retry_and_revocation(client, db_session, payment_destination):
    building, user, _ = payment_destination
    path = f"{PAYMENT_PROFILES}/{building.public_uuid}"
    empty = client.get(path)
    assert empty.status_code == 200 and empty.headers["Cache-Control"] == "no-store"
    assert empty.json()["profiles"] == []
    assert empty.json()["iban_masked"].endswith("0695")
    assert empty.json()["iris_available"] is True
    assert PROFILE_IBAN not in empty.text

    body = _profile_request()
    first = client.put(path, json=body)
    assert first.status_code == 200, first.text
    bank, = first.json()["profiles"]
    assert bank["method"] == "bank_transfer"
    assert bank["beneficiary_name"] == "Payment recipient"
    assert bank["covers_all"] is True
    rent = SQLAlchemyRentRepository(db_session)
    scope = {"organization_id": building.organization_id, "building_id": building.id}
    assert {row.payment_domain for row in rent.list_approved_payment_profiles(**scope)} == {
        "common_charges", "oil", "reserve_fund", "private_bill",
    }
    assert client.put(path, json=body).json() == first.json()
    assert PROFILE_IBAN not in first.text and "destination_hmac" not in first.text

    updated = client.put(path, json=_profile_request(bank_method="epc_sct"))
    assert updated.status_code == 200
    assert [profile["method"] for profile in updated.json()["profiles"]] == ["epc_sct"]
    revoked = client.put(path, json={**body, "approval": None})
    assert revoked.status_code == 200 and revoked.json()["profiles"] == []
    assert client.get(path).json()["profiles"] == []
    assert rent.list_approved_payment_profiles(**scope) == []
    logs = SQLAlchemyIAMRepository(db_session).list_audit_logs(
        building.organization_id, entity_type="payment_profile", entity_uuid=building.public_uuid,
    )
    assert [log.action for log in logs] == [
        "payment_profile.revoked", "payment_profile.approved", "payment_profile.approved",
    ]
    assert all(log.actor_user_id == user.id for log in logs)
    assert PROFILE_IBAN not in repr(logs) and PROFILE_PASSWORD not in repr(logs)


def test_payment_profile_iris_requires_evidence_and_preserves_provider_image(client, db_session, payment_destination):
    building, _, crypto = payment_destination
    path = f"{PAYMENT_PROFILES}/{building.public_uuid}"
    qr = _static_png()
    fields = {"iris_mode": "replace", "iris_png": qr}
    for candidate, code in (
        (_profile_request(**fields), "error_iris"),
        (_profile_request(**{**fields, "iris_png": "PHN2Zy8+"}, iris_verified=True), "error_qr"),
        ({**_profile_request(**fields, iris_verified=True), "currency": "USD"}, "error_iris"),
    ):
        response = client.put(path, json=candidate)
        assert response.status_code == 422 and response.json()["detail"] == f"payment_profiles.{code}"
    assert client.get(path).json()["profiles"] == []
    assert client.put(path, json=_profile_request(**fields, iris_verified=True)).status_code == 200
    stored = SQLAlchemyRentRepository(db_session).list_approved_payment_profiles(
        organization_id=building.organization_id, building_id=building.id,
    )
    iris = next(record for record in stored if record.method == "iris_static")
    assert iris.static_qr_encrypted != qr
    assert crypto.decrypt_field(iris.static_qr_encrypted) == qr
    assert {row.static_qr_encrypted for row in stored if row.method == "iris_static"} == {iris.static_qr_encrypted}
    retry = client.put(path, json=_profile_request(**fields, iris_verified=True))
    assert [profile["method"] for profile in retry.json()["profiles"]] == ["bank_transfer", "iris_static"]
    assert all(profile["covers_all"] for profile in retry.json()["profiles"])
    assert qr not in retry.text and iris.static_qr_encrypted not in retry.text
    assert client.put(path, json=_profile_request()).json() == retry.json()
    assert client.put(path, json=_profile_request(iris_mode="remove")).status_code == 200
    assert [profile["method"] for profile in client.get(path).json()["profiles"]] == ["bank_transfer"]


def test_payment_profile_rejects_bad_account_payload_and_step_up(client, db_session, payment_destination):
    building, user, crypto = payment_destination
    path = f"{PAYMENT_PROFILES}/{building.public_uuid}"
    failures = (
        (_profile_request(iban="GR1601101250000000012300696"), 422, "error_iban_match"),
        (_profile_request("Someone else"), 422, "error_beneficiary"),
        ({**_profile_request(), "payment_domain": "rent"}, 422, "error_request"),
        ({**_profile_request(), "currency": "ZZZ"}, 422, "error_currency"),
        ({**_profile_request(), "current_password": "wrong"}, 403, "error_step_up"),
        ({**_profile_request(), "irrelevant": PROFILE_IBAN}, 422, "error_request"),
        (_profile_request(iban={"secret": PROFILE_IBAN}), 422, "error_request"),
        (_profile_request(verified=False), 422, "error_request"),
    )
    for body, expected_status, code in failures:
        response = client.put(path, json=body)
        assert response.status_code == expected_status, response.text
        assert response.json() == {"detail": f"payment_profiles.{code}"}
    iam = SQLAlchemyIAMRepository(db_session)
    iam.update_user(replace(user, totp_secret_enc=crypto.encrypt_totp_secret("JBSWY3DPEHPK3PXP")))
    buildings = SQLAlchemyBuildingRepository(db_session)
    buildings.update_building(replace(building, iban_hmac=crypto.compute_iban_hmac("GR1601101250000000012300696")))
    db_session.commit()
    assert client.get(path).json()["requires_totp"] is True
    assert client.get(path).json()["iban_masked"] is None
    assert client.put(path, json=_profile_request()).status_code == 403
    assert iam.list_audit_logs(building.organization_id, entity_type="payment_profile") == []


def test_payment_profile_enforces_organization_and_individual_owner_scope(
    client, db_session, payment_destination, default_org, second_org, sign_in, local_zones,
):
    building, _, crypto = payment_destination
    path = f"{PAYMENT_PROFILES}/{building.public_uuid}"
    sign_in(second_org, platform=True)
    assert client.get(path).status_code == client.put(path, json=_profile_request()).status_code == 404
    assert client.get(f"{PAYMENT_PROFILES}/invalid-identifier").status_code == 404
    readonly = sign_in(default_org, read_only=True)
    assert client.get(path).json()["can_edit"] is False
    assert client.put(path, json=_profile_request()).status_code == 404
    sign_in(default_org, role="field_staff")
    assert client.get(path).status_code == client.put(path, json=_profile_request()).status_code == 404
    app.dependency_overrides[get_current_actor] = lambda: readonly.model_copy(update={"is_magic_link": True})
    assert client.get(path).status_code == 404

    actor = sign_in(default_org, role="co_owner")
    iam = SQLAlchemyIAMRepository(db_session)
    user = iam.get_user_by_uuid(actor.user_uuid)
    iam.update_user(replace(user, password_hash=Argon2PasswordService().hash_password(PROFILE_PASSWORD)))
    buildings = SQLAlchemyBuildingRepository(db_session)
    apartment = buildings.create_apartment(ApartmentRecord(
        name="1", building_id=building.id, organization_id=default_org.id,
    ))
    owner = buildings.create_unit_owner(UnitOwnerRecord(
        organization_id=default_org.id, apartment_id=apartment.id, owner_name="Owner", user_id=user.id,
        ownership_share_pct=Decimal(50), payout_iban_encrypted=crypto.encrypt_iban(PROFILE_IBAN),
        payout_iban_hmac=crypto.compute_iban_hmac(PROFILE_IBAN),
    ))
    other_owner = buildings.create_unit_owner(replace(
        owner, id=None, public_uuid=str(uuid4()), owner_name="Other owner", user_id=None,
    ))
    db_session.commit()
    owner_path = f"{PAYMENT_PROFILES}/{owner.public_uuid}"
    other_path = f"{PAYMENT_PROFILES}/{other_owner.public_uuid}"
    approval = _profile_request("Owner")
    assert client.get(other_path).status_code == client.put(other_path, json=approval).status_code == 404
    assert client.get(owner_path).json()["profiles"] == []
    response = client.put(owner_path, json=approval)
    assert response.status_code == 200
    assert response.json()["profiles"][0]["covers_all"] is True
    rent = SQLAlchemyRentRepository(db_session)
    scope = {"organization_id": default_org.id, "unit_owner_id": owner.id}
    assert {row.payment_domain for row in rent.list_approved_payment_profiles(**scope)} == {
        "rent", "deposit", "private_bill",
    }
    rent_only = {"rent_only": "true"}
    assert client.get(path, params=rent_only).status_code == 404
    assert client.get(other_path, params=rent_only).status_code == 404
    assert client.get(owner_path, params=rent_only).json()["can_edit"] is True
    revoked = client.put(owner_path, params=rent_only, json={**approval, "approval": None})
    assert revoked.status_code == 200 and revoked.json()["profiles"] == []
    assert {row.payment_domain for row in rent.list_approved_payment_profiles(**scope)} == {"deposit", "private_bill"}

    iam.grant_user_role(IamUserRoleRecord(
        user_id=user.id, organization_id=default_org.id, role="building_admin",
        scope_type="building", scope_id=building.id,
    ))
    db_session.commit()
    app.dependency_overrides[get_current_actor] = lambda: actor.model_copy(
        update={"active_roles": ("building_admin", "co_owner")},
    )
    assert client.get(owner_path).json()["can_edit"] is True
    assert client.get(owner_path, params=rent_only).json()["can_edit"] is True
    assert client.put(owner_path, json={**approval, "currency": "USD"}).status_code == 200
    assert client.put(owner_path, json={**approval, "approval": None}).json()["profiles"][0]["currency"] == "USD"
    assert {row.currency for row in rent.list_approved_payment_profiles(**scope)} == {"USD"}
    assert client.get(other_path).status_code == client.put(other_path, json=approval).status_code == 404


def test_payment_profile_reapproval_extends_partial_profile_and_preserves_iris(client, db_session, payment_destination):
    building, _, crypto = payment_destination
    path = f"{PAYMENT_PROFILES}/{building.public_uuid}"
    qr = _static_png()
    initial = _profile_request(iris_mode="replace", iris_png=qr, iris_verified=True)
    assert client.put(path, json=initial).status_code == 200
    rent = SQLAlchemyRentRepository(db_session)
    scope = {"organization_id": building.organization_id, "building_id": building.id, "currency": "EUR"}
    for domain in ("common_charges", "oil", "reserve_fund"):
        rent.replace_payment_profiles((), **scope, unit_owner_id=None, payment_domain=domain)
    db_session.commit()
    partial = client.get(path).json()["profiles"]
    assert partial and all(not row["covers_all"] for row in partial)

    updated = client.put(path, json=_profile_request())
    assert updated.status_code == 200
    assert all(row["covers_all"] for row in updated.json()["profiles"])
    profiles = rent.list_approved_payment_profiles(**scope)
    iris = {row.payment_domain: crypto.decrypt_field(row.static_qr_encrypted)
            for row in profiles if row.method == "iris_static"}
    assert iris == dict.fromkeys(("common_charges", "oil", "reserve_fund", "private_bill"), qr)


def test_payment_profile_requires_explicit_choice_if_saved_iris_images_disagree(client, db_session, payment_destination):
    building, _, crypto = payment_destination
    path = f"{PAYMENT_PROFILES}/{building.public_uuid}"
    initial = _profile_request(iris_mode="replace", iris_png=_static_png(), iris_verified=True)
    assert client.put(path, json=initial).status_code == 200
    rent = SQLAlchemyRentRepository(db_session)
    scope = {
        "organization_id": building.organization_id, "building_id": building.id,
        "unit_owner_id": None, "currency": "EUR", "payment_domain": "oil",
    }
    bank, iris = rent.list_approved_payment_profiles(**scope)
    alternate = crypto.encrypt_field(_static_png(pixel=125))
    rent.replace_payment_profiles((bank, replace(iris, static_qr_encrypted=alternate)), **scope)
    db_session.commit()

    rejected = client.put(path, json=_profile_request())
    assert rejected.status_code == 422
    assert rejected.json()["detail"] == "payment_profiles.error_iris_reconfirm"
    assert rent.list_approved_payment_profiles(**scope)[1].static_qr_encrypted == alternate
    resolved = client.put(path, json=_profile_request(iris_mode="remove"))
    assert resolved.status_code == 200
    assert [row["method"] for row in resolved.json()["profiles"]] == ["bank_transfer"]


def test_payment_profile_rolls_back_if_audit_fails(client, payment_destination, monkeypatch):
    building, _, _ = payment_destination
    path = f"{PAYMENT_PROFILES}/{building.public_uuid}"

    def fail_audit(*_args):
        raise IntegrityError(None, None, ValueError("synthetic audit failure"))

    monkeypatch.setattr(SQLAlchemyIAMRepository, "append_audit_log", fail_audit)
    assert client.put(path, json=_profile_request()).status_code == 409
    assert client.get(path).json()["profiles"] == []


@pytest.fixture
def sign_in(client, db_session):
    def assign(org, *, role="org_admin", platform=False, read_only=False):
        iam = SQLAlchemyIAMRepository(db_session)
        user = iam.create_user(IamUserRecord(email=f"{uuid4()}@rent.test", is_platform_admin=platform))
        iam.grant_user_role(IamUserRoleRecord(
            organization_id=org.id, user_id=user.id, role=role, scope_type="organization", is_read_only=read_only,
        ))
        db_session.commit()
        actor = ActorContext(user_uuid=user.public_uuid, organization_uuid=org.public_uuid, active_role=role)
        app.dependency_overrides[get_current_actor] = lambda: actor
        return actor

    return assign


@pytest.fixture
def local_zones(tmp_path):
    root = tmp_path / "zones"
    for key, offset in (("Test/ReviewAPI", 0), ("Europe/Athens", int(timedelta(hours=3).total_seconds()))):
        zone = root / key
        zone.parent.mkdir(parents=True, exist_ok=True)
        zone.write_bytes(
            struct.pack(">4sc15x6I", b"TZif", b"\0", 0, 0, 0, 0, 1, 4)
            + struct.pack(">lBB4s", offset, 0, 0, b"TST\0")
        )
    previous = zoneinfo.TZPATH
    zoneinfo.ZoneInfo.clear_cache(only_keys=["Test/ReviewAPI", "Europe/Athens"])
    zoneinfo.reset_tzpath([str(root), *previous])
    try:
        yield
    finally:
        zoneinfo.ZoneInfo.clear_cache(only_keys=["Test/ReviewAPI", "Europe/Athens"])
        zoneinfo.reset_tzpath(previous)


@pytest.fixture
def proposal(db_session, default_org, monkeypatch, local_zones):
    buildings = SQLAlchemyBuildingRepository(db_session)
    iam = SQLAlchemyIAMRepository(db_session)
    ledger = SQLAlchemyRentRepository(db_session)
    org_id = default_org.id
    building = buildings.create_building(BuildingRecord(
        organization_id=org_id, name="Review API", country_code="GR", time_zone="Test/ReviewAPI",
    ))
    unit = buildings.create_apartment(ApartmentRecord(organization_id=org_id, building_id=building.id, name="A1"))
    lease = buildings.create_lease(LeaseRecord(
        organization_id=org_id, apartment_id=unit.id, tenant_name="Tenant", start_date=START,
        monthly_rent=Decimal(600),
    ))
    term = ledger.create_rent_term(LeaseRentTermRecord(
        organization_id=org_id, lease_id=lease.id, monthly_amount=Decimal(600), valid_from=START, clause_code="annual",
    ))
    service = RentReviewService(
        rent_repo=ledger, indicator_repo=SQLAlchemyIndicatorRepository(db_session),
        iam_repo=iam, building_repo=buildings, resolve_rule=lambda *_: RULE,
    )
    saved = service.propose(org_id, lease.public_uuid, review_date=REVIEW, effective_from=REVIEW)
    db_session.commit()
    # Provide an explicit, trusted agreement for this lease at both service entry points.
    def service_with_agreement(**kwargs):
        return RentReviewService(**kwargs, resolve_rule=lambda *_: RULE)

    monkeypatch.setattr(rent_routes, "RentReviewService", service_with_agreement)
    return lease, term, saved


def _review_paths(proposal):
    lease, _, review = proposal
    path = f"/api/v2/leases/{lease.public_uuid}/rent-reviews"
    return path, f"{path}/{review.public_uuid}/decision"


def test_backfill_requires_write_access_to_the_leases_apartment(
    client, db_session, default_org, second_org, sign_in, proposal,
):
    lease, _, _ = proposal
    buildings = SQLAlchemyBuildingRepository(db_session)
    buildings.create_lease_payer(LeasePayerRecord(
        organization_id=default_org.id, lease_id=lease.id, payer_name="Tenant",
    ))
    buildings.create_unit_owner(UnitOwnerRecord(
        organization_id=default_org.id, apartment_id=lease.apartment_id, owner_name="Owner",
    ))
    iam = SQLAlchemyIAMRepository(db_session)
    grantor = iam.get_user_by_uuid(sign_in(default_org).user_uuid)
    actor = sign_in(default_org, role="property_manager")
    user = iam.get_user_by_uuid(actor.user_uuid)
    grant = IamUserRoleRecord(
        organization_id=default_org.id, user_id=user.id, role="property_manager",
        scope_type="unit", scope_id=lease.apartment_id, is_read_only=True, granted_by_user_id=grantor.id,
    )
    iam.grant_user_role(grant)
    db_session.commit()
    path = f"/api/v2/leases/{lease.public_uuid}/backfill"
    payload = {"window_start": START.isoformat(), "window_end": (START + timedelta(days=1)).isoformat()}
    headers = {"Idempotency-Key": "backfill-test"}

    def assert_denied():
        denied_preview = client.post(f"{path}/preview", json=payload)
        assert denied_preview.status_code == 404, denied_preview.text
        denied = client.post(
            f"{path}/commit", json={**payload, "preview_fingerprint": "0" * 64}, headers=headers,
        )
        assert denied.status_code == 404

    assert_denied()
    sign_in(second_org)
    assert_denied()
    sign_in(default_org, role="property_manager")
    assert_denied()

    manager = sign_in(default_org, role="property_manager")
    iam.grant_user_role(replace(grant, user_id=iam.get_user_by_uuid(manager.user_uuid).id, is_read_only=False))
    db_session.commit()
    preview = client.post(f"{path}/preview", json=payload)
    assert preview.status_code == 200, preview.text
    committed = client.post(
        f"{path}/commit", json={**payload, "preview_fingerprint": preview.json()["fingerprint"]}, headers=headers,
    )
    assert committed.status_code == 200, committed.text
    assert len(committed.json()["charge_uuids"]) == 1


def test_review_api_validates_approval_and_publishes_allowed_actions(client, sign_in, default_org, proposal):
    sign_in(default_org)
    listing, decide = _review_paths(proposal)
    _, _, review = proposal
    displayed, = client.get(listing).json()["reviews"]
    assert displayed["uuid"] == review.public_uuid
    assert displayed["requirements"]["required_documents"] == ["agreement"]
    assert displayed["allowed_decisions"] == ["deferred", "rejected", "approved"]
    assert Decimal(displayed["calculation"]["base_amount"]) == 600
    assert not ({"id", "organization_id", "observation_id", "rent_term_id"} & displayed.keys())

    for payload in ({"decision": "approved"}, {"decision": "stale"}, {"decision": "rejected", "rent_term_id": 1}):
        assert client.post(decide, json=payload).status_code == 422
    payload = {"decision": "approved", "confirmed_version": displayed["data_version"], "effective_from": REVIEW.isoformat()}
    assert client.post(decide, json=payload).status_code == 422
    assert client.post(decide, json={**payload, "confirmed_version": "0" * 64}).status_code == 409
    assert client.get(listing).json()["reviews"][0]["decision"] == "pending"
    response = client.post(decide, json={**payload, "evidence": {"documents": {"agreement": "doc-1"}}})
    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "approved"
    assert Decimal(response.json()["proposed_amount"]) == 630
    assert response.json()["allowed_decisions"] == []


def test_review_api_denies_wrong_scope_and_read_only_writes(client, sign_in, default_org, second_org, proposal):
    listing, decide = _review_paths(proposal)
    for org, role in ((second_org, "org_admin"), (default_org, "building_admin")):
        sign_in(org, role=role)
        assert client.get(listing).status_code == 404
        assert client.post(decide, json={"decision": "rejected"}).status_code == 404
    sign_in(default_org, read_only=True)
    assert client.get(listing).json()["reviews"][0]["allowed_decisions"] == []
    assert client.post(decide, json={"decision": "rejected"}).status_code == 404
    sign_in(default_org)
    for review_uuid in (str(uuid4()), "invalid"):
        response = client.post(f"{listing}/{review_uuid}/decision", json={"decision": "rejected"})
        assert response.status_code == 404


def test_review_api_commits_stale_before_responding_with_conflict(client, sign_in, db_session, default_org, proposal):
    sign_in(default_org)
    _, term, _ = proposal
    SQLAlchemyRentRepository(db_session).revise_rent_term(replace(term, valid_to=REVIEW))
    db_session.commit()
    listing, decide = _review_paths(proposal)
    for _ in range(2):
        response = client.post(decide, json={"decision": "deferred"})
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "review_inputs_changed"
    displayed = client.get(listing).json()["reviews"][0]
    assert displayed["decision"] == "stale"
    assert displayed["allowed_decisions"] == []


@pytest.fixture
def indicator_env(monkeypatch, local_zones):
    monkeypatch.setenv("RENT_INDICATORS_OFFLINE", "true")
    monkeypatch.setenv("RENT_INDICATOR_SERIES", " ELSTAT_DKT87 ")


def _publication(client):
    response = client.get(INDICATORS, params={"reference_period": MONTH})
    assert response.status_code == 200, response.text
    return response.json()["profiles"][0]


def _document_upload(client, content=None, **overrides):
    return client.post(
        f"{INDICATORS}/import",
        data={**PROFILE, "reference_period": MONTH, "source_url": SOURCE, **overrides},
        files={"file": (PDF.name, PDF.read_bytes() if content is None else content, "application/pdf")},
    )


def _manual_value(client, **overrides):
    return client.post(f"{INDICATORS}/manual", json={
        **PROFILE, "series_code": PROFILE["profile_code"], "reference_period": MONTH,
        "published_on": "2025-08-08", "application_period": "2025-08-01",
        "source_url": SOURCE, "value": "3.1", **overrides,
    })


def test_indicator_draft_is_private_and_validation_publishes_only_in_scope(
    client, sign_in, default_org, second_org, indicator_env,
):
    sign_in(default_org)
    assert _manual_value(client, reference_period="2025-07-02").status_code == 422
    assert _manual_value(client, value="3.100000001").status_code == 422
    assert _manual_value(client, source_url="https://invalid.example/cpi").status_code == 422
    assert _manual_value(client, series_code="UNKNOWN").status_code == 422
    assert _manual_value(client, profile_code="UNKNOWN").status_code == 404
    response = _manual_value(client)
    assert response.status_code == 201, response.text
    draft = f"{INDICATORS}/manual/{response.json()['candidate_uuid']}"
    assert client.get(draft).json() == response.json()
    assert _publication(client)["observations"] == []
    assert client.post(f"{draft}/validate", json=PROFILE).status_code == 404
    sign_in(second_org, platform=True)
    assert client.get(draft).status_code == 404
    assert client.post(f"{draft}/validate", json=PROFILE).status_code == 404
    assert _publication(client)["observations"] == []

    sign_in(default_org, platform=True)
    published = client.post(f"{draft}/validate", json=PROFILE)
    assert published.status_code == 200, published.text
    assert published.json()["version"] == 1
    assert client.post(f"{draft}/validate", json=PROFILE).json() == published.json()
    sign_in(second_org)
    assert _publication(client)["observations"] == [published.json()]
    assert client.get(draft).status_code == 404


def test_indicator_file_import_and_stale_manual_review(client, sign_in, default_org, indicator_env):
    sign_in(default_org, platform=True)
    candidate = _manual_value(client).json()["candidate_uuid"]
    assert _document_upload(client, b"broken").status_code == 422
    assert _document_upload(client, reference_period="2025-07-02").status_code == 422
    assert _document_upload(client, reference_period="2025-06-01").status_code == 422
    assert _document_upload(client, source_url="https://invalid.example/cpi").status_code == 422
    assert _publication(client)["observations"] == []
    response = _document_upload(client)
    assert response.status_code == 200, response.text
    observations = response.json()["observations"]
    assert [Decimal(row["value"]) for row in observations] == [Decimal("3.1"), Decimal("2.3")]
    assert _publication(client)["observations"] == observations
    assert _document_upload(client).json()["observations"] == observations
    conflict = client.post(f"{INDICATORS}/manual/{candidate}/validate", json=PROFILE)
    assert conflict.status_code == 409, conflict.text
    assert _publication(client)["observations"] == observations


def test_indicator_refresh_is_scoped_configured_and_offline_safe(
    client, sign_in, default_org, indicator_env, monkeypatch,
):
    calls = []

    def fetch(_self, profile, *, reference_period):
        calls.append((profile.series_code, reference_period.isoformat()))
        return IndicatorDocument(PDF.read_bytes(), SOURCE, "application/pdf", "utf-8", datetime.now(timezone.utc))

    monkeypatch.setattr(IndicatorFetcher, "fetch", fetch)
    endpoint = f"{INDICATORS}/refresh"
    payload = {**PROFILE, "reference_period": MONTH}
    sign_in(default_org, role="building_admin")
    assert client.get(INDICATORS, params={"reference_period": MONTH}).status_code == 404
    assert client.post(endpoint, json=payload).status_code == 404
    sign_in(default_org, read_only=True)
    assert client.post(endpoint, json=payload).status_code == 404
    sign_in(default_org)
    assert _document_upload(client).status_code == 404
    assert client.post(endpoint, json=payload).json()["detail"] == "indicator_refresh_offline"
    assert _publication(client)["can_refresh"] is False
    monkeypatch.delenv("RENT_INDICATORS_OFFLINE")
    monkeypatch.delenv("RENT_INDICATOR_SERIES")
    assert client.post(endpoint, json=payload).json()["detail"] == "indicator_series_disabled"
    monkeypatch.setenv("RENT_INDICATOR_SERIES", PROFILE["profile_code"])
    assert _publication(client)["can_refresh"] is True
    assert calls == []
    response = client.post(endpoint, json=payload)
    assert response.status_code == 200, response.text
    assert calls == [(PROFILE["profile_code"], MONTH)]
    assert [row["series_code"] for row in response.json()["observations"]] == [PROFILE["profile_code"]]
    assert _publication(client)["missing_series"] == ["ELSTAT_DKT87_PUBLISHED_RATE"]
