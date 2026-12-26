from __future__ import annotations

import json
import struct
import sys
import zoneinfo
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from functools import partial
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

import app.database as database
import app.main as main_mod
import app.scheduler as scheduler
from app.countries import registry
from app.db.models.rent import DepositMovement, RentSettlement
from app.engines.rent_review_engine import RentReviewClause
from app.iam.dependencies import MAGIC_LINK_HEADER_NAME, SESSION_COOKIE_NAME
from app.presenters import portal_tenant
from app.routers import _rent_indicator_routes, rent
from app.services import lease_service, property_service, rent_backfill_service, rent_billing_service
from app.services.rent_review_service import RentReviewService, _country_rule


PASSWORD = "Workflow testing password 2026!"
PORTAL = "/ui/portal/tenant"
INDICATORS = "/rent-billing/indicators"
SERIES = "ELSTAT_DKT87_PUBLISHED_RATE"
JULY = {"year": 2026, "month": 7}
START = "2025-08-01"
REVIEW = "2026-08-01"
PDF = Path(__file__).resolve().parent / "fixtures" / "elstat_dkt87_2025_m07.pdf"


@pytest.fixture
def workflow_runtime(db_engine, tmp_path, monkeypatch):
    class Clock(datetime):
        instant = datetime(2026, 7, 20, 12, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return cls.instant.replace(tzinfo=None)
            return cls.instant.astimezone(tz)

    def deny_network(*args, **kwargs):
        pytest.fail("The workflow made an external HTTP request")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", deny_network)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", deny_network)
    for key, value in {
        "DEPLOYMENT_MODE": "self_hosted", "ENABLE_SELF_REGISTRATION": "true",
        "ENABLE_BILL_CONNECTOR_SCHEDULER": "false", "ENABLE_RENT_REVIEW_SCHEDULER": "false",
        "ENABLE_RENT_BILLING_SCHEDULER": "false", "RENT_BILLING_SCHEDULER_INTERVAL_SECONDS": "3600",
        "RENT_INDICATORS_OFFLINE": "true", "RENT_INDICATOR_SERIES": "ELSTAT_DKT87",
    }.items():
        monkeypatch.setenv(key, value)

    # July and August use fixed offsets in this workflow. The scheduler suite covers DST transitions.
    zone_dir = tmp_path / "zones"
    for name, offset in (("UTC", 0), ("Europe/Athens", 3 * 3600)):
        path = zone_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            struct.pack(">4sc15x6I", b"TZif", b"\0", 0, 0, 0, 0, 1, 4)
            + struct.pack(">iBB4s", offset, 0, 0, b"TST\0")
        )
    pack_dir = tmp_path / "packs"
    pack_dir.mkdir()
    greek = json.loads((registry.COUNTRIES_DIR / "gr.json").read_text(encoding="utf-8"))
    base = greek["rental_policies"][0]
    synthetic = dict(greek, country_code="XA", country_name="Test country", base_currency="KWD",
                     indicator_source_profiles=[], rental_policies=[dict(
                         base, policy_version="xa-residential-v1", rent=dict(
                             base["rent"], time_zone="UTC", due={"billing_day": 10, "short_month": "last_day"},
                         ),
                     )])
    # The fixture contract opts in to a published-rate policy. The shipped Greek pack defaults to reminders.
    base["rent"]["review"] = {
        "mode": "proposal", "approval": "explicit", "input": "published_rate", "source_series": SERIES,
    }
    for pack in (greek, synthetic):
        (pack_dir / f"{pack['country_code'].lower()}.json").write_text(json.dumps(pack), encoding="utf-8")
    monkeypatch.setattr(registry, "COUNTRIES_DIR", pack_dir)

    def agreement(building, term, effective):
        rule = _country_rule(building, term, effective)
        if term.clause_code != "published-anniversary":
            return rule
        profile, = registry.CountryRegistry.load(building.country_code).indicator_source_profiles
        metric = next(metric for metric in profile.mapping.metrics if metric.series_code == SERIES)
        return type(rule)(
            rule.policy_version, rule.review_policy,
            clause=RentReviewClause(term.clause_code, "published_rate", source_series=SERIES),
            metric=metric, reference_month=date(2025, 7, 1), required_documents=("agreement",),
        )

    now = lambda: Clock.now(timezone.utc)
    for module in (rent, scheduler, rent_billing_service, rent_backfill_service, _rent_indicator_routes):
        monkeypatch.setattr(module, "datetime", Clock)
    for module in (lease_service, property_service):
        monkeypatch.setattr(module, "utcnow", now)
    normalize_time = portal_tenant.normalize_utc_datetime
    monkeypatch.setattr(portal_tenant, "normalize_utc_datetime", lambda value: normalize_time(value or now()))
    monkeypatch.setattr(scheduler, "RentReviewService", partial(RentReviewService, resolve_rule=agreement))
    monkeypatch.setattr(rent, "RentReviewService", partial(RentReviewService, resolve_rule=agreement, now_fn=now))

    sessions = sessionmaker(db_engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(main_mod, "init_database", lambda: None)
    monkeypatch.setattr(database, "SessionLocal", sessions)
    monkeypatch.setattr(main_mod, "SessionLocal", sessions)
    monkeypatch.setattr(rent, "SessionLocal", sessions)
    original_zones = zoneinfo.TZPATH
    zone_keys = ["UTC", "Europe/Athens"]
    try:
        zoneinfo.reset_tzpath([str(zone_dir), *original_zones])
        zoneinfo.ZoneInfo.clear_cache(only_keys=zone_keys)
        registry.CountryRegistry.load.cache_clear()
        yield Clock, sessions
    finally:
        registry.CountryRegistry.load.cache_clear()
        zoneinfo.ZoneInfo.clear_cache(only_keys=zone_keys)
        zoneinfo.reset_tzpath(original_zones)


def call(client, method, path, status=200, **kwargs):
    response = client.request(method, f"/api/v2{path}", **kwargs)
    assert response.status_code == status, (method, path, response.text)
    return response


def session_headers(client, response):
    client.cookies.clear()
    return {"Authorization": f"Bearer {response.cookies[SESSION_COOKIE_NAME]}"}


@dataclass(frozen=True)
class Rental:
    organization: str
    admin: dict[str, str]
    building: str
    apartment: str
    lease: str
    payer: str
    roommate: str
    currency: str
    monthly: Decimal

    @property
    def path(self):
        return f"/leases/{self.lease}"


def onboard(client, country, currency, zone, amount, *, bootstrap=False):
    registration = call(client, "POST", f"/auth/{'first-run-setup' if bootstrap else 'register'}", 201, json={
        "organization_name": f"{country} Properties", "email": f"admin-{country}@example.test", "password": PASSWORD,
        "property_country_code": country, "ui_language": "en", "locale_country_code": "GR", "reporting_currency": "EUR",
    })
    admin = session_headers(client, registration)
    building = call(client, "POST", "/buildings", 201, headers=admin, json={"name": f"{country} Property"}).json()
    assert (building["country_code"], building["base_currency"], building["time_zone"]) == (country, currency, zone)
    assert building["jurisdiction_source"] == "organization"
    assert client.cookies.get(SESSION_COOKIE_NAME) is None
    buildings = f"/buildings/{building['public_uuid']}"
    unit = call(client, "POST", f"{buildings}/apartments", 201, headers=admin, json={"name": f"{country} Unit"}).json()
    apartment = unit["public_uuid"]
    call(client, "POST", f"{buildings}/apartments/{apartment}/owners", 201, headers=admin, json={
        "full_name": f"{country} Owner", "ownership_pct": "100", "valid_from": START,
    })
    lease = call(client, "POST", "/leases", 201, headers=admin, json={
        "apartment_uuid": apartment, "start_date": START, "coverage_from": None, "monthly_rent": amount,
        "currency": currency, "deposit_amount": "300", "clause_code": "published-anniversary" if bootstrap else None,
        "payers": [
            {"full_name": f"{country} Tenant", "split_value": "60"},
            {"full_name": f"{country} Roommate", "split_value": "40", "payer_role": "roommate"},
        ],
    }).json()
    payer, roommate = [row["public_uuid"] for row in lease["payers"]]
    return Rental(registration.json()["organization_uuid"], admin, building["public_uuid"], apartment,
                  lease["public_uuid"], payer, roommate, currency, Decimal(amount))


def history(client, rental, month=None):
    params = {"window_start": f"2026-{month:02}-01", "window_end": f"2026-{month + 1:02}-01"} if month else {}
    return call(client, "GET", f"{rental.path}/rent-charges", headers=rental.admin, params=params).json()["charges"]


def backfill(client, rental):
    path = f"{rental.path}/backfill"
    inputs = {"window_start": START, "window_end": REVIEW, "settled_through_period": "2026-06-01"}
    preview = call(client, "POST", f"{path}/preview", headers=rental.admin, json=inputs).json()
    assert len(preview["cycles"]) == 12
    total, = preview["totals"]
    assert total["currency"] == rental.currency
    assert Decimal(total["proposed_settlement"]) == 11 * rental.monthly
    assert Decimal(total["outstanding"]) == rental.monthly
    assert Decimal(total["new_cash_received"]) == 0
    assert history(client, rental) == []
    headers = {**rental.admin, "Idempotency-Key": "reviewed-history"}
    payload = {**inputs, "preview_fingerprint": preview["fingerprint"]}
    saved = call(client, "POST", f"{path}/commit", headers=headers, json=payload).json()
    assert len(saved["charge_uuids"]) == 12 and len(saved["settlement_uuids"]) == 22
    return headers, payload, saved


def tenant_session(client, rental):
    link = call(client, "POST", "/iam/magic-links", 201, headers=rental.admin, json={
        "scope_type": "lease", "scope_uuid": rental.lease, "role": "tenant",
    }).json()
    magic = {MAGIC_LINK_HEADER_NAME: link["raw_token"]}
    upgraded = call(client, "POST", "/auth/upgrade-magic-link", headers=magic, json={
        "email": f"tenant-{rental.currency}@example.test", "password": PASSWORD, "revoke_magic_link": False,
    })
    tenant = session_headers(client, upgraded)
    call(client, "POST", "/iam/roles", 201, headers=rental.admin, json={
        "user_uuid": upgraded.json()["user_uuid"], "role": "building_admin", "scope_type": "building",
        "scope_uuid": rental.building,
    })
    switch = "/ui/workspace/switch"
    call(client, "POST", switch, headers=tenant, json={"target_role": "building_admin", "building_uuid": rental.building})
    call(client, "GET", PORTAL, 404, headers=tenant, params={**JULY, "lease_uuid": rental.lease})
    call(client, "POST", switch, headers=tenant, json={"target_role": "tenant"})
    return tenant, magic


def installment(client, rental, tenant, amount):
    charge, = history(client, rental, 7)
    portal_query = {**JULY, "lease_uuid": rental.lease}
    portal = call(client, "GET", PORTAL, headers=tenant, params=portal_query).json()
    assert portal["organization_uuid"] == rental.organization
    assert portal["writable_payer_uuids"] == [rental.payer]
    assert Decimal(portal["rent_balance_due"]) == rental.monthly * Decimal("0.60")
    endpoint = "/ui/payments/quick"
    payment = {
        **JULY, "apartment_uuid": rental.apartment, "payment_date": "2026-07-20", "target_type": "rent",
        "target_uuid": charge["public_uuid"], "amount": amount, "tenant_declaration": True,
    }
    call(client, "POST", endpoint, 404, headers=tenant, json={**payment, "lease_payer_uuid": rental.roommate})
    pending = call(client, "POST", endpoint, headers={**tenant, "Idempotency-Key": "july-installment"},
                   json={**payment, "lease_payer_uuid": rental.payer}).json()
    assert pending["verification_status"] == "pending_review"
    payment_path = f"/payments/{pending['payment_uuid']}"
    call(client, "GET", f"{payment_path}/pdf/receipt", 404, headers=tenant)
    receipt = call(client, "POST", f"{payment_path}/verify", headers=rental.admin, json={}).json()
    assert receipt["verification_status"] == "verified"
    assert receipt["allocations"][0]["target_uuid"] == charge["public_uuid"]
    return f"{payment_path}/pdf/receipt"


def approve_review(client, greek, regional, sessions):
    path = f"{greek.path}/rent-reviews"
    reminder, = call(client, "GET", path, headers=greek.admin).json()["reviews"]
    assert reminder["proposed_amount"] is None
    call(client, "POST", f"{INDICATORS}/refresh", 409, headers=greek.admin,
         json={"country_code": "GR", "profile_code": "ELSTAT_DKT87", "reference_period": "2025-07-01"})
    profile, = registry.CountryRegistry.load("GR").indicator_source_profiles
    upload = call(client, "POST", f"{INDICATORS}/import", headers=greek.admin, data={
        "country_code": "GR", "profile_code": profile.series_code, "reference_period": "2025-07-01",
        "source_url": "https://www.statistics.gr/documents/20181/c73e236e-ba88-561e-6803-80790be5fef2",
    }, files={"file": (PDF.name, PDF.read_bytes(), "application/pdf")}).json()
    observation = next(row for row in upload["observations"] if row["series_code"] == SERIES)
    assert Decimal(observation["value"]) == Decimal("2.3")
    scheduler.run_scheduled_rent_reminders(sessions)
    reviews = call(client, "GET", path, headers=greek.admin).json()["reviews"]
    stale, = [row for row in reviews if row["uuid"] == reminder["uuid"]]
    assert stale["decision"] == "stale"
    proposal, = [row for row in reviews if row["decision"] == "pending"]
    assert proposal["calculation"]["observations"][0]["uuid"] == observation["uuid"]
    assert Decimal(proposal["proposed_amount"]) == Decimal("613.80")
    before, = history(client, greek, 8)
    assert Decimal(before["outstanding"]) == Decimal("600.00")
    decision = f"{path}/{proposal['uuid']}/decision"
    approval = {"decision": "approved", "effective_from": REVIEW, "confirmed_version": proposal["data_version"],
                "evidence": {"documents": {"agreement": "fixture-agreement"}}}
    call(client, "POST", decision, 404, headers=regional.admin, json=approval)
    approved = call(client, "POST", decision, headers=greek.admin, json=approval).json()
    assert approved["decision"] == "approved"
    assert call(client, "POST", decision, headers=greek.admin, json=approval).json() == approved
    after, = history(client, greek, 8)
    assert after["public_uuid"] == before["public_uuid"]
    assert Decimal(after["outstanding"]) == Decimal("613.80")
    regional_august, = history(client, regional, 8)
    assert Decimal(regional_august["outstanding"]) == Decimal("400.005")


def closeout(client, rental, deduction):
    path = rental.path
    call(client, "POST", f"{path}/deposit/receipts", 201,
         headers={**rental.admin, "Idempotency-Key": "deposit-received"},
         json={"amount": "300", "received_on": START, "reason": "Confirmed transfer"})
    july, = history(client, rental, 7)
    share = next(row for row in july["payers"] if row["payer_uuid"] == rental.payer)
    inputs = {"termination_date": "2026-08-31", "allow_rent_offset": True, "deductions": [{
        "category": "unpaid_rent", "amount": deduction, "description": "Agreed July offset",
        "charge_payer_uuid": share["public_uuid"],
    }]}
    preview = call(client, "POST", f"{path}/settlement/preview", headers=rental.admin, json=inputs).json()
    assert Decimal(preview["refund_to_tenant"]) == Decimal("300") - Decimal(deduction)
    assert history(client, rental, 7) == [july]
    payload = {**inputs, "preview_fingerprint": preview["fingerprint"]}
    ended = call(client, "POST", f"{path}/terminate", headers=rental.admin, json=payload).json()
    assert ended["end_date"] == "2026-08-31"
    assert call(client, "POST", f"{path}/terminate", headers=rental.admin, json=payload).json() == ended
    closed, = history(client, rental, 7)
    assert Decimal(closed["verified_paid"]) == Decimal(july["verified_paid"])
    assert Decimal(closed["settled"]) == Decimal(deduction)
    assert Decimal(closed["outstanding"]) == Decimal(july["outstanding"]) - Decimal(deduction)


def test_two_organizations_keep_their_ledgers_across_restart(workflow_runtime, db_engine, monkeypatch):
    clock, sessions = workflow_runtime
    with TestClient(main_mod.app) as client:
        greek = onboard(client, "GR", "EUR", "Europe/Athens", "600.00", bootstrap=True)
        regional = onboard(client, "XA", "KWD", "UTC", "400.005")
        assert greek.organization != regional.organization
        greek_backfill = backfill(client, greek)
        regional_backfill = backfill(client, regional)
        greek_tenant, greek_magic = tenant_session(client, greek)
        regional_tenant, regional_magic = tenant_session(client, regional)
        greek_receipt = installment(client, greek, greek_tenant, "100.10")
        regional_receipt = installment(client, regional, regional_tenant, "75.001")

    db_engine.dispose()
    clock.instant = datetime(2026, 7, 31, 22, 30, tzinfo=timezone.utc)
    startup_done = Event()
    run_at_startup = main_mod.run_scheduled_rent_billing

    def observe_startup(*args, **kwargs):
        reports = run_at_startup(*args, **kwargs)
        startup_done.set()
        return reports

    monkeypatch.setattr(main_mod, "run_scheduled_rent_billing", observe_startup)
    monkeypatch.setenv("ENABLE_RENT_BILLING_SCHEDULER", "true")
    with TestClient(main_mod.app) as client:
        assert startup_done.wait(timeout=10), "The startup billing run did not finish"
        assert len(history(client, greek, 8)) == 1
        assert history(client, regional, 8) == []
        for rental, (headers, payload, result) in ((greek, greek_backfill), (regional, regional_backfill)):
            replay = call(client, "POST", f"{rental.path}/backfill/commit", headers=headers, json=payload).json()
            assert replay == {**result, "replayed": True}
        clock.instant = datetime(2026, 8, 1, 1, tzinfo=timezone.utc)
        run_path = "/rent-billing/run"
        call(client, "POST", run_path, 404, headers=regional.admin, json={"organization_uuid": greek.organization})
        call(client, "POST", run_path, 404, headers=regional_tenant, json={})
        report = call(client, "POST", run_path, headers=regional.admin, json={}).json()
        assert report["organization_uuid"] == regional.organization
        assert report["scan_failed"] is False
        lease_run, = report["leases"]
        assert lease_run["lease_uuid"] == regional.lease
        assert lease_run["error"] is None
        assert lease_run["created_periods"] == [REVIEW]
        repeated_run, = call(client, "POST", run_path, headers=regional.admin, json={}).json()["leases"]
        assert repeated_run["error"] is None
        assert repeated_run["created_periods"] == []
        regional_august, = history(client, regional, 8)
        assert regional_august["period_start"] == REVIEW
        scheduler.run_scheduled_rent_reminders(sessions)
        approve_review(client, greek, regional, sessions)

        rendered = []

        class ReceiptHTML:
            def __init__(self, *, string, **kwargs):
                self.string = string

            def write_pdf(self, **kwargs):
                rendered.append(self.string)
                return b"%PDF-1.7\nCI render boundary\n"

        monkeypatch.setitem(sys.modules, "weasyprint", SimpleNamespace(HTML=ReceiptHTML))
        for rental, tenant, magic, receipt, foreign, foreign_receipt, amount in (
            (greek, greek_tenant, greek_magic, greek_receipt, regional, regional_receipt, "100.10"),
            (regional, regional_tenant, regional_magic, regional_receipt, greek, greek_receipt, "75.001"),
        ):
            query = {**JULY, "lease_uuid": rental.lease}
            foreign_query = {**JULY, "lease_uuid": foreign.lease}
            portal = call(client, "GET", PORTAL, headers=tenant, params=query).json()
            item, = portal["payment_receipts"]
            assert item["receipt_pdf_url"].startswith(f"/api/v2{receipt}?")
            assert Decimal(item["amount"]) == Decimal(amount)
            call(client, "GET", PORTAL, 404, headers=magic, params=foreign_query)
            call(client, "GET", PORTAL, 404, headers=tenant, params=foreign_query)
            render_count = len(rendered)
            call(client, "GET", foreign_receipt, 404, headers=tenant)
            assert len(rendered) == render_count
            pdf = call(client, "GET", receipt, headers=tenant, params={"lang": "en"})
            assert pdf.headers["content-type"] == "application/pdf" and pdf.content.startswith(b"%PDF-")
            assert len(rendered) == render_count + 1
            currency_label = "€" if rental.currency == "EUR" else rental.currency
            expected_amount = f"{amount} {currency_label}"
            assert expected_amount in rendered[-1], f"Missing receipt amount {expected_amount}"

        clock.instant = datetime(2026, 8, 31, 12, tzinfo=timezone.utc)
        closeout(client, greek, "100.00")
        closeout(client, regional, "60.001")
        for rental, magic in ((greek, greek_magic), (regional, regional_magic)):
            call(client, "GET", PORTAL, 401, headers=magic, params={**JULY, "lease_uuid": rental.lease})

    with sessions() as session:
        offsets = session.scalars(
            select(DepositMovement).where(DepositMovement.rent_settlement_id.is_not(None))
        ).all()
        assert len(offsets) == 2
        assert len({offset.organization_id for offset in offsets}) == 2
        for offset in offsets:
            settlement = session.get(RentSettlement, offset.rent_settlement_id)
            assert (settlement.organization_id, settlement.amount) == (offset.organization_id, offset.amount)
