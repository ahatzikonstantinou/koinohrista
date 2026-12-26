"""End-to-end acceptance suite for §9 unified finance workflows and docs/FINANCE_MANUAL.md."""

from __future__ import annotations

import io
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from decimal import Decimal
from threading import Barrier

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.countries.registry import CountryRegistry
from app.db.models import IamOrganization
from app.db.models.building import MeterReadingSnapshot, OilPurchase
from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    SubmeterParticipantRecord,
    SubmeterRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ledger import (
    CreditSourceRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    FinancialRelationshipKey,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.domain.rent import (
    LeaseRentTermRecord,
    RentChargeBeneficiaryRecord,
    RentChargePayerRecord,
    RentChargeRecord,
)
from app.engines._common import EngineValidationError
from app.engines.allocation_engine import MeteredUtilityReading, allocate_metered_utility
from app.exporter import ExcelExporter, ExportScope
from app.iam import LocalBuiltInAuthProvider
from app.iam._auth_helpers import (
    TEST_ARGON2_MEMORY_COST,
    TEST_ARGON2_PARALLELISM,
    TEST_ARGON2_TIME_COST,
    Argon2PasswordService,
)
from app.iam.interfaces import ActorContext
from app.importer import BuildingRow, CanonicalExcelAdapter, ExpenseBillRow, WorkbookBundle
from app.exporter._scope import filter_bundle_by_scope
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    SQLAlchemyLedgerRepository,
    SQLAlchemyRentRepository,
)
from app.repositories.finance_repo import SQLAlchemyFinanceRepository
from app.services.credit_service import CreditService, CreditValidationError
from app.services.meter_service import MeterService
from app.services.rent_billing_service import RentBillingService

_PASSWORD = "AcceptancePassword!2026"
_NOW = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _mk_user(
    db: Session,
    *,
    org_id: int,
    org_uuid: str,
    email: str,
    roles: list[tuple[str, str, int | None, bool]],
    active_role: str | None = None,
) -> tuple[IamUserRecord, str, ActorContext]:
    iam_repo = SQLAlchemyIAMRepository(db)
    pw_hash = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    ).hash_password(_PASSWORD)
    user = iam_repo.create_user(IamUserRecord(email=email, password_hash=pw_hash, is_active=True))
    assert user.id is not None
    for role, scope_type, scope_id, ro in roles:
        iam_repo.grant_user_role(
            IamUserRoleRecord(
                organization_id=org_id,
                user_id=user.id,
                role=role,
                scope_type=scope_type,
                scope_id=scope_id,
                is_read_only=ro,
            )
        )
    chosen = active_role or roles[0][0]
    issued = LocalBuiltInAuthProvider(iam_repo).create_session_for_user(
        user_uuid=user.public_uuid,
        organization_uuid=org_uuid,
        active_role=chosen,
    )
    db.commit()
    actor = ActorContext(
        user_uuid=user.public_uuid,
        organization_uuid=org_uuid,
        active_role=chosen,
    )
    return user, issued.raw_token, actor


def _seed_eudoxou(db: Session, org: IamOrganization) -> dict[str, object]:
    """Seed Eudoxou 26 with 4ος, Γκαρσονιέρα, Ισόγειο, owners, tenants & dual-silo actor."""
    assert org.id is not None
    b_repo = SQLAlchemyBuildingRepository(db)
    bld = b_repo.create_building(
        BuildingRecord(
            organization_id=org.id,
            name="Ευδόξου 26",
            address="Ευδόξου 26",
            city="Αθήνα",
            country_code="GR",
            base_currency="EUR",
            billing_model="monthly_actual",
            module_overrides={"heating_oil_tank": True},
        )
    )
    assert bld.id is not None
    apt_4 = b_repo.create_apartment(
        ApartmentRecord(organization_id=org.id, building_id=bld.id, name="4ος", floor="4", sqm=Decimal("70"))
    )
    apt_g = b_repo.create_apartment(
        ApartmentRecord(organization_id=org.id, building_id=bld.id, name="Γκαρσονιέρα", floor="5", sqm=Decimal("45"))
    )
    apt_gf = b_repo.create_apartment(
        ApartmentRecord(organization_id=org.id, building_id=bld.id, name="Ισόγειο", floor="0", sqm=Decimal("60"))
    )
    assert apt_4.id is not None and apt_g.id is not None and apt_gf.id is not None

    general_prof = b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org.id,
            building_id=bld.id,
            name="Γενικά",
            code="general",
            allocation_method="per_mill",
            default_collection_mode="common_charges",
            closed_unit_owner_pct=Decimal("30.0000"),
            is_default=True,
            shares=(
                AllocationProfileShareRecord(apartment_id=apt_4.id, share_value=Decimal("400.0000")),
                AllocationProfileShareRecord(apartment_id=apt_g.id, share_value=Decimal("200.0000")),
                AllocationProfileShareRecord(apartment_id=apt_gf.id, share_value=Decimal("400.0000")),
            ),
        )
    )

    dual_user, dual_tok, dual_actor = _mk_user(
        db,
        org_id=org.id,
        org_uuid=org.public_uuid,
        email="dual@eudoxou.gr",
        roles=[
            ("building_admin", "building", bld.id, False),
            ("unit_owner", "unit", apt_4.id, False),
            ("unit_owner", "unit", apt_g.id, False),
        ],
        active_role="building_admin",
    )
    other_owner_user, other_owner_tok, _ = _mk_user(
        db,
        org_id=org.id,
        org_uuid=org.public_uuid,
        email="other@eudoxou.gr",
        roles=[("unit_owner", "unit", apt_gf.id, False)],
    )
    _, org_admin_only_tok, _ = _mk_user(
        db,
        org_id=org.id,
        org_uuid=org.public_uuid,
        email="orgonly@eudoxou.gr",
        roles=[("org_admin", "organization", None, False)],
    )

    owner_4 = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org.id, apartment_id=apt_4.id, user_id=dual_user.id,
            owner_name="Αντώνης", ownership_share_pct=Decimal("100"), ownership_type="full_ownership",
            valid_from=date(2024, 1, 1), is_active=True,
        )
    )
    owner_g = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org.id, apartment_id=apt_g.id, user_id=dual_user.id,
            owner_name="Αντώνης", ownership_share_pct=Decimal("100"), ownership_type="full_ownership",
            valid_from=date(2024, 1, 1), is_active=True,
        )
    )
    owner_gf = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org.id, apartment_id=apt_gf.id, user_id=other_owner_user.id,
            owner_name="Άλλος Ιδιοκτήτης", ownership_share_pct=Decimal("100"), ownership_type="full_ownership",
            valid_from=date(2024, 1, 1), is_active=True,
        )
    )

    lease_4 = b_repo.create_lease(
        LeaseRecord(
            organization_id=org.id, apartment_id=apt_4.id, tenant_name="Μισθωτής 4ου",
            start_date=date(2025, 1, 1), monthly_rent=Decimal("450.00"), is_active=True,
        )
    )
    lease_g = b_repo.create_lease(
        LeaseRecord(
            organization_id=org.id, apartment_id=apt_g.id, tenant_name="Ελένη Γκαρσονιέρα",
            start_date=date(2025, 1, 1), monthly_rent=Decimal("300.00"), is_active=True,
        )
    )
    lease_gf = b_repo.create_lease(
        LeaseRecord(
            organization_id=org.id, apartment_id=apt_gf.id, tenant_name="Μαρία Ισογείου",
            start_date=date(2025, 1, 1), monthly_rent=Decimal("400.00"), is_active=True,
        )
    )
    assert lease_4.id is not None and lease_g.id is not None and lease_gf.id is not None

    maria_user, maria_tok, _ = _mk_user(
        db, org_id=org.id, org_uuid=org.public_uuid, email="maria@eudoxou.gr",
        roles=[("tenant", "lease", lease_gf.id, False)],
    )
    nikos_user, nikos_tok, _ = _mk_user(
        db, org_id=org.id, org_uuid=org.public_uuid, email="nikos@eudoxou.gr",
        roles=[("tenant", "lease", lease_gf.id, False)],
    )
    t_g_user, t_g_tok, _ = _mk_user(
        db, org_id=org.id, org_uuid=org.public_uuid, email="eleni@eudoxou.gr",
        roles=[("tenant", "lease", lease_g.id, False)],
    )

    payer_4 = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org.id, lease_id=lease_4.id, payer_name="Μισθωτής 4ου",
            payer_role="primary_tenant", split_type="percentage", split_value=Decimal("100"), is_active=True,
        )
    )
    payer_g = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org.id, lease_id=lease_g.id, user_id=t_g_user.id, payer_name="Ελένη Γκαρσονιέρα",
            payer_role="primary_tenant", split_type="percentage", split_value=Decimal("100"), is_active=True,
        )
    )
    payer_maria = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org.id, lease_id=lease_gf.id, user_id=maria_user.id, payer_name="Μαρία",
            payer_role="primary_tenant", split_type="percentage", split_value=Decimal("50"), is_active=True,
        )
    )
    payer_nikos = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org.id, lease_id=lease_gf.id, user_id=nikos_user.id, payer_name="Νίκος",
            payer_role="co_tenant", split_type="percentage", split_value=Decimal("50"), is_active=True,
        )
    )
    _, dual_owner_tok, _ = _mk_user(
        db,
        org_id=org.id,
        org_uuid=org.public_uuid,
        email="dual_owner_session@eudoxou.gr",
        roles=[("unit_owner", "unit", apt_4.id, False), ("unit_owner", "unit", apt_g.id, False)],
        active_role="unit_owner",
    ) if False else (None, "", None)
    dual_owner_issued = LocalBuiltInAuthProvider(SQLAlchemyIAMRepository(db)).create_session_for_user(
        user_uuid=dual_user.public_uuid,
        organization_uuid=org.public_uuid,
        active_role="unit_owner",
    )
    dual_owner_tok = dual_owner_issued.raw_token
    db.commit()
    return {
        "bld": bld, "apt_4": apt_4, "apt_g": apt_g, "apt_gf": apt_gf,
        "general_prof": general_prof,
        "owner_4": owner_4, "owner_g": owner_g, "owner_gf": owner_gf,
        "lease_4": lease_4, "lease_g": lease_g, "lease_gf": lease_gf,
        "payer_4": payer_4, "payer_g": payer_g, "payer_maria": payer_maria, "payer_nikos": payer_nikos,
        "dual_user": dual_user, "dual_tok": dual_tok, "dual_owner_tok": dual_owner_tok, "dual_actor": dual_actor,
        "other_owner_tok": other_owner_tok, "org_admin_only_tok": org_admin_only_tok,
        "maria_tok": maria_tok, "nikos_tok": nikos_tok, "t_g_tok": t_g_tok,
    }


def _issue_rent_charge(
    db: Session,
    *,
    org_id: int,
    lease: LeaseRecord,
    payer: LeasePayerRecord,
    owner: UnitOwnerRecord,
    period_start: date,
    period_end: date,
    amount: Decimal,
) -> tuple[RentChargeRecord, RentChargePayerRecord]:
    rent_repo = SQLAlchemyRentRepository(db)
    assert lease.id is not None and payer.id is not None and owner.id is not None
    charge = rent_repo.create_rent_charge(
        RentChargeRecord(
            organization_id=org_id, lease_id=lease.id,
            period_start=period_start, period_end=period_end,
            contractual_amount=amount, amount_due=amount, currency="EUR",
            due_date=period_start,
        )
    )
    assert charge.id is not None
    share = rent_repo.create_charge_payer(
        RentChargePayerRecord(
            organization_id=org_id, rent_charge_id=charge.id, payer_id=payer.id,
            amount_responsible=amount, due_date=period_start,
        )
    )
    rent_repo.create_charge_beneficiary(
        RentChargeBeneficiaryRecord(
            organization_id=org_id, rent_charge_id=charge.id, beneficiary_id=owner.id,
            ownership_right="full_ownership", amount_expected=amount,
        )
    )
    db.commit()
    return charge, share


def test_finance_workflow_draft_issue_and_decoupled_provider_payments(
    client: TestClient, db_session: Session, default_org: IamOrganization, second_org: IamOrganization,
) -> None:
    """§9.1–9.2 & Manual §2: draft exclusion, mode switch before issue, 70+30 provider payments, third-party reversal."""
    w = _seed_eudoxou(db_session, default_org)
    bld = w["bld"]
    prof = w["general_prof"]
    apt_4 = w["apt_4"]
    hdr = _auth(str(w["dual_tok"]))
    _, foreign_tok, _ = _mk_user(
        db_session, org_id=second_org.id, org_uuid=second_org.public_uuid,
        email="otherorg@test.gr", roles=[("org_admin", "organization", None, False)],
    )

    # Create draft as common_charges, then switch to standalone BEFORE issuing
    r_draft = client.post(
        "/api/v2/expenses", headers=hdr,
        json={
            "building_uuid": bld.public_uuid,
            "allocation_profile_uuid": prof.public_uuid,
            "title": "Καθαρισμός Δεξαμενής",
            "billing_year": 2026, "billing_month": 5, "bill_date": "2026-05-01",
            "amount_base": "100.00", "payer_responsibility": "tenant",
            "collection_mode": "common_charges", "status": "draft",
        },
    )
    assert r_draft.status_code == 201, r_draft.text
    draft = r_draft.json()
    exp_uuid = draft["public_uuid"]
    assert draft["status"] == "draft" and draft["collection_mode"] == "common_charges"

    # Draft does NOT appear in Uncollected
    uncollected = client.get(
        "/api/v2/ui/payments", headers=hdr,
        params={"building_uuid": bld.public_uuid, "year": 2026, "month": 5, "scope": "all"},
    )
    assert uncollected.status_code == 200
    assert all(r["expense_bill_uuid"] != exp_uuid for r in uncollected.json()["open_receivables"])

    # Switch collection_mode while draft -> allowed
    r_sw = client.patch(f"/api/v2/expenses/{exp_uuid}", headers=hdr, json={"collection_mode": "standalone"})
    assert r_sw.status_code == 200, r_sw.text
    assert r_sw.json()["collection_mode"] == "standalone"

    # Issue -> locks collection_mode and creates tenant standalone receivables
    r_iss = client.post(f"/api/v2/expenses/{exp_uuid}/issue", headers=hdr)
    assert r_iss.status_code == 200, r_iss.text
    issued = r_iss.json()
    assert issued["status"] == "issued"
    assert sum(Decimal(a["amount_due"]) for a in issued["allocations"]) == Decimal("100.00")

    # Changing collection_mode AFTER issue is rejected
    r_lock = client.patch(f"/api/v2/expenses/{exp_uuid}", headers=hdr, json={"collection_mode": "common_charges"})
    assert r_lock.status_code in (400, 409, 422)

    # Provider payment 70.00 leaves 30.00 outstanding; tenant receivables stay 100.00 unpaid
    pp1 = client.post(
        f"/api/v2/expenses/{exp_uuid}/provider-payments", headers=hdr,
        json={"payment_date": "2026-05-10", "amount": "70.00", "funding_source": "building_bank"},
    )
    assert pp1.status_code == 201, pp1.text
    s1 = client.get(f"/api/v2/expenses/{exp_uuid}/provider-payments", headers=hdr).json()
    assert Decimal(s1["paid_amount"]) == Decimal("70.00")
    assert Decimal(s1["outstanding_amount"]) == Decimal("30.00")
    assert s1["status"] == "unpaid"
    after_pp1 = client.get(f"/api/v2/expenses/{exp_uuid}", headers=hdr).json()
    assert sum(Decimal(a["balance_due"]) for a in after_pp1["allocations"]) == Decimal("100.00")

    # Final provider payment 30.00 marks provider paid, tenant receivables still 100.00 unpaid
    pp2 = client.post(
        f"/api/v2/expenses/{exp_uuid}/provider-payments", headers=hdr,
        json={"payment_date": "2026-05-15", "amount": "30.00", "funding_source": "manager_personal", "payer_name": "Αντώνης"},
    )
    assert pp2.status_code == 201, pp2.text
    s2 = client.get(f"/api/v2/expenses/{exp_uuid}/provider-payments", headers=hdr).json()
    assert Decimal(s2["outstanding_amount"]) == Decimal("0.00") and s2["status"] == "paid"
    assert sum(Decimal(a["balance_due"]) for a in client.get(f"/api/v2/expenses/{exp_uuid}", headers=hdr).json()["allocations"]) == Decimal("100.00")

    # Append-only reversal of pp2 reopens 30.00 provider balance without touching tenant receivables
    rev = client.post(
        f"/api/v2/expenses/{exp_uuid}/provider-payments/{pp2.json()['public_uuid']}/reverse",
        headers=hdr, json={"reason": "Διόρθωση καταβολής", "payment_date": "2026-05-16"},
    )
    assert rev.status_code == 201, rev.text
    s3 = client.get(f"/api/v2/expenses/{exp_uuid}/provider-payments", headers=hdr).json()
    assert Decimal(s3["outstanding_amount"]) == Decimal("30.00") and s3["status"] == "unpaid"

    # Cross-org Zero Enumeration
    assert client.get(f"/api/v2/expenses/{exp_uuid}", headers=_auth(foreign_tok)).status_code == 404
    assert client.get(f"/api/v2/expenses/{exp_uuid}/provider-payments", headers=_auth(foreign_tok)).status_code == 404

    # Third-party repair bill in OWNERSHIP_SILO requires unit_owner active role (building_admin gets 404)
    rep_body = {
        "building_uuid": bld.public_uuid, "apartment_uuid": apt_4.public_uuid,
        "title": "Επισκευή βρύσης 4ου", "billing_year": 2026, "billing_month": 5, "bill_date": "2026-05-01",
        "amount_base": "100.00", "payer_responsibility": "owner",
        "collection_mode": "standalone", "status": "issued",
    }
    assert client.post("/api/v2/expenses", headers=hdr, json=rep_body).status_code == 404
    rep = client.post("/api/v2/expenses", headers=_auth(str(w["dual_owner_tok"])), json=rep_body)
    assert rep.status_code == 201, rep.text
    rep_pp = client.post(
        f"/api/v2/expenses/{rep.json()['public_uuid']}/provider-payments", headers=_auth(str(w["dual_owner_tok"])),
        json={"payment_date": "2026-05-12", "amount": "100.00", "funding_source": "third_party", "payer_name": "Μισθωτής 4ου"},
    )
    assert rep_pp.status_code == 201, rep_pp.text
    assert rep_pp.json()["funding_source"] == "third_party"
    # Direct service-level provider payment with explicit credit_relationship links third_party_expense credit source
    from app.services import ExpenseService

    exp_svc = ExpenseService(
        ledger_repo=SQLAlchemyLedgerRepository(db_session),
        building_repo=SQLAlchemyBuildingRepository(db_session),
        iam_repo=SQLAlchemyIAMRepository(db_session),
        finance_repo=SQLAlchemyFinanceRepository(db_session),
    )
    rep2 = client.post(
        "/api/v2/expenses", headers=_auth(str(w["dual_owner_tok"])),
        json={
            "building_uuid": bld.public_uuid, "apartment_uuid": apt_4.public_uuid,
            "title": "Επισκευή θερμοσίφωνα 4ου", "billing_year": 2026, "billing_month": 5, "bill_date": "2026-05-01",
            "amount_base": "50.00", "payer_responsibility": "owner",
            "collection_mode": "standalone", "status": "issued",
        },
    ).json()
    rel_4_own = FinancialRelationshipKey(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt_4.id,
        payer_responsibility="tenant", payer_role="tenant", silo="ownership",
        beneficiary_type="unit_owner", beneficiary_id=w["owner_4"].id, currency="EUR",
        lease_id=w["lease_4"].id, lease_payer_id=w["payer_4"].id,
    )
    owner_actor = ActorContext(
        user_uuid=w["dual_user"].public_uuid, organization_uuid=default_org.public_uuid, active_role="unit_owner",
    )
    pp_credit = exp_svc.record_provider_payment(
        owner_actor, rep2["public_uuid"], payment_date=date(2026, 5, 13), amount=Decimal("50.00"),
        funding_source="third_party", payer_name="Μισθωτής 4ου", credit_relationship=rel_4_own,
    )
    db_session.commit()
    assert pp_credit.credit_source_uuid is not None


def test_finance_workflow_eudoxou_natural_gas_six_bills_rollover_and_correction(
    client: TestClient, db_session: Session, default_org: IamOrganization,
) -> None:
    """§9.3 & Manual §3: exact 6 Eudoxou gas bills (506.70 = 184.14 + 322.56), rollover 9998->5, correction."""
    w = _seed_eudoxou(db_session, default_org)
    bld, apt_4, apt_g = w["bld"], w["apt_4"], w["apt_g"]
    hdr = _auth(str(w["dual_tok"]))

    # Create submeter profile exclusively for 4ος & Γκαρσονιέρα (default standalone)
    r_prof = client.post(
        f"/api/v2/buildings/{bld.public_uuid}/allocation-profiles", headers=hdr,
        json={
            "name": "Φυσικό Αέριο",
            "allocation_method": "submeter",
            "default_collection_mode": "standalone",
            "participants": [
                {"apartment_uuid": apt_4.public_uuid},
                {"apartment_uuid": apt_g.public_uuid},
            ],
        },
    )
    assert r_prof.status_code == 201, r_prof.text
    prof_uuid = r_prof.json()["public_uuid"]

    # Register frozen initial baselines (0 hours, no expense bill)
    for apt, code in ((apt_4, "GAS-4"), (apt_g, "GAS-G")):
        r_m = client.post(
            f"/api/v2/buildings/{bld.public_uuid}/allocation-profiles/{prof_uuid}/submeters", headers=hdr,
            json={
                "apartment_uuid": apt.public_uuid, "meter_code": code, "unit": "hours",
                "initial_reading": "0", "initial_reading_date": "2025-11-01",
            },
        )
        assert r_m.status_code == 201, r_m.text
    baselines = db_session.scalars(select(MeterReadingSnapshot).where(MeterReadingSnapshot.organization_id == default_org.id)).all()
    assert len(baselines) == 2 and all(b.expense_bill_id is None for b in baselines)

    # All 6 Eudoxou natural gas bills from FINANCE_MANUAL.md §3
    schedule = [
        (1, "εκκαθαριστικός", "2026-01-18", "132.45", "114.90", "156.51", "56.07", "76.38"),
        (3, "έναντι", "2026-03-13", "28.17", "224.09", "364.88", "9.69", "18.48"),
        (3, "εκκαθαριστικός", "2026-03-18", "209.40", "231.09", "383.66", "70.86", "138.54"),
        (6, "έναντι", "2026-06-13", "102.86", "261.10", "446.52", "33.24", "69.62"),
        (9, "εκκαθαριστικός", "2026-09-20", "14.87", "261.10", "446.52", "4.81", "10.06"),
        (11, "εκκαθαριστικός", "2026-11-23", "18.95", "278.30", "463.75", "9.47", "9.48"),
    ]
    total_4 = Decimal("0.00")
    total_g = Decimal("0.00")
    mar_set_uuid = ""
    mar_set_4_alloc = ""
    mar_set_g_alloc = ""
    for m_num, b_type, r_date, amt, r4, rg, exp4, expg in schedule:
        pv = client.post(
            "/api/v2/expenses/metered/preview", headers=hdr,
            json={
                "building_uuid": bld.public_uuid, "allocation_profile_uuid": prof_uuid,
                "bill_type": b_type, "reading_date": r_date, "amount_base": amt,
                "readings_by_apartment_uuid": {apt_4.public_uuid: r4, apt_g.public_uuid: rg},
            },
        )
        assert pv.status_code == 200, pv.text
        lines = {ln["apartment_uuid"]: Decimal(ln["allocated_amount"]) for ln in pv.json()["lines"]}
        assert lines == {apt_4.public_uuid: Decimal(exp4), apt_g.public_uuid: Decimal(expg)}, (r_date, lines)

        iss = client.post(
            "/api/v2/expenses/metered/issue", headers=hdr,
            json={
                "building_uuid": bld.public_uuid, "allocation_profile_uuid": prof_uuid,
                "title": f"Φυσικό αέριο {r_date}", "billing_year": 2026, "billing_month": m_num,
                "amount_base": amt, "reading_bill_type": b_type, "reading_date": r_date,
                "readings_by_apartment_uuid": {apt_4.public_uuid: r4, apt_g.public_uuid: rg},
                "preview_fingerprint": pv.json()["preview_fingerprint"],
            },
        )
        assert iss.status_code == 201, iss.text
        exp_data = iss.json()["expense"]
        assert exp_data["collection_mode"] == "standalone" and exp_data["status"] == "issued"
        total_4 += Decimal(exp4)
        total_g += Decimal(expg)
        if r_date == "2026-03-18":
            mar_set_uuid = exp_data["public_uuid"]
            for a in exp_data["allocations"]:
                if a["payer_name"] == "Μισθωτής 4ου":
                    mar_set_4_alloc = a["public_uuid"]
                else:
                    mar_set_g_alloc = a["public_uuid"]

    assert total_4 == Decimal("184.14")
    assert total_g == Decimal("322.56")
    assert total_4 + total_g == Decimal("506.70")

    # Sept settlement compared against March 18 settlement (NOT June 13 estimate)
    db_session.expire_all()
    snaps = db_session.scalars(
        select(MeterReadingSnapshot).where(MeterReadingSnapshot.organization_id == default_org.id)
    ).all()
    mar_set_ids = {s.id for s in snaps if s.reading_date == date(2026, 3, 18)}
    sep_snaps = [s for s in snaps if s.reading_date == date(2026, 9, 20)]
    assert len(sep_snaps) == 2 and all(s.base_reading_id in mar_set_ids for s in sep_snaps)

    # Manual §4: paying 4ος's 70.86 leaves Γκαρσονιέρα's 138.54 completely untouched
    pay_4 = client.post(
        "/api/v2/payments", headers={**hdr, "Idempotency-Key": "gas-4-pay"},
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_4.public_uuid, "amount_base": "70.86",
            "payment_date": "2026-04-06", "target_type": "specific_bill",
            "target_uuid": mar_set_4_alloc,
        },
    )
    assert pay_4.status_code == 201, pay_4.text
    mar_bill = client.get(f"/api/v2/expenses/{mar_set_uuid}", headers=hdr).json()
    by_alloc = {a["public_uuid"]: Decimal(a["balance_due"]) for a in mar_bill["allocations"]}
    assert by_alloc[mar_set_4_alloc] == Decimal("0.00")
    assert by_alloc[mar_set_g_alloc] == Decimal("138.54")

    # Explicit correction keeps original bill immutable
    corr = client.post(
        f"/api/v2/expenses/{mar_set_uuid}/correct", headers=hdr,
        json={
            "reason": "Έλεγχος ένδειξης", "reading_bill_type": "settlement",
            "reading_date": "2026-03-18", "amount_base": "209.40",
            "readings_by_apartment_uuid": {apt_4.public_uuid: "231.09", apt_g.public_uuid: "383.66"},
        },
    )
    assert corr.status_code == 201, corr.text
    assert corr.json()["expense"]["public_uuid"] != mar_set_uuid
    assert corr.json()["expense"]["origin_type"] == "correction"

    # Rollover 9998 -> 5 with rollover_max=10000 yields delta 7; unexplained decrease raises
    roll = allocate_metered_utility(
        [
            MeteredUtilityReading(date(2026, 1, 1), "initial", Decimal("0"), {"4ος": Decimal("9998"), "Γ": Decimal("100")}),
            MeteredUtilityReading(date(2026, 2, 1), "settlement", Decimal("14.00"), {"4ος": Decimal("5"), "Γ": Decimal("107")}),
        ],
        rollover_max_by_unit={"4ος": Decimal("10000")},
    )
    assert roll[1].deltas_by_unit == {"4ος": Decimal("7"), "Γ": Decimal("7")}
    assert roll[1].charges_by_unit == {"4ος": Decimal("7.00"), "Γ": Decimal("7.00")}
    with pytest.raises(EngineValidationError):
        allocate_metered_utility([
            MeteredUtilityReading(date(2026, 1, 1), "initial", Decimal("0"), {"4ος": Decimal("9998")}),
            MeteredUtilityReading(date(2026, 2, 1), "settlement", Decimal("10.00"), {"4ος": Decimal("5")}),
        ])


def test_finance_workflow_collections_partial_fifo_combined_receipt_and_reversal(
    client: TestClient, db_session: Session, default_org: IamOrganization,
) -> None:
    """§9.4 & Manual §4: partial 8/20, FIFO 30+40+50 paid 100, installments, combined 451.04 + reverse."""
    w = _seed_eudoxou(db_session, default_org)
    bld, apt_g, apt_gf = w["bld"], w["apt_g"], w["apt_gf"]
    prof = w["general_prof"]
    hdr = _auth(str(w["dual_tok"]))
    l_repo = SQLAlchemyLedgerRepository(db_session)

    # Partial 8.00 vs 20.00 common charge on Γκαρσονιέρα (2026-01)
    # Build general expense 100.00 -> Γκαρσονιέρα share is 200‰ = 20.00
    e_jan = client.post(
        "/api/v2/expenses", headers=hdr,
        json={
            "building_uuid": bld.public_uuid, "allocation_profile_uuid": prof.public_uuid,
            "title": "Κοινόχρηστα Ιαν", "billing_year": 2026, "billing_month": 1, "bill_date": "2026-01-01",
            "amount_base": "100.00", "collection_mode": "common_charges", "status": "issued",
        },
    )
    assert e_jan.status_code == 201, e_jan.text
    st_jan = client.post(
        "/api/v2/common-charges/calculate", headers=hdr,
        json={"building_uuid": bld.public_uuid, "year": 2026, "month": 1},
    )
    assert st_jan.status_code == 200, st_jan.text
    client.post(f"/api/v2/common-charges/{st_jan.json()['public_uuid']}/issue", headers=hdr)
    a_g_jan = next(a for a in st_jan.json()["assessments"] if a["apartment_uuid"] == apt_g.public_uuid)
    assert Decimal(a_g_jan["amount_due"]) == Decimal("20.00")

    p_part = client.post(
        "/api/v2/payments", headers={**hdr, "Idempotency-Key": "partial-8"},
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_g.public_uuid, "amount_base": "8.00",
            "payment_date": "2026-01-10", "target_type": "common_charge_assessment",
            "target_uuid": a_g_jan["public_uuid"],
        },
    )
    assert p_part.status_code == 201, p_part.text
    cc_jan = client.get("/api/v2/common-charges", headers=hdr, params={"building_uuid": bld.public_uuid, "year": 2026, "month": 1}).json()
    row_g = next(a for a in cc_jan["assessments"] if a["assessment_uuid"] == a_g_jan["public_uuid"])
    assert Decimal(row_g["amount_paid"]) == Decimal("8.00") and row_g["status"] == "partially_paid"

    # FIFO: 3 months (30, 40, 50) paid 100 -> 30 + 40 + 30 (20 left on March)
    fifo_assessments = []
    for m, total_exp in ((2, "150.00"), (3, "200.00"), (4, "250.00")):
        assert client.post(
            "/api/v2/expenses", headers=hdr,
            json={
                "building_uuid": bld.public_uuid, "allocation_profile_uuid": prof.public_uuid,
                "title": f"Κοιν {m}", "billing_year": 2026, "billing_month": m, "bill_date": f"2026-{m:02d}-01",
                "amount_base": total_exp, "collection_mode": "common_charges", "status": "issued",
            },
        ).status_code == 201
        st = client.post(
            "/api/v2/common-charges/calculate", headers=hdr,
            json={"building_uuid": bld.public_uuid, "year": 2026, "month": m},
        ).json()
        client.post(f"/api/v2/common-charges/{st['public_uuid']}/issue", headers=hdr)
        fifo_assessments.append(next(a for a in st["assessments"] if a["apartment_uuid"] == apt_g.public_uuid))
    # First pay remaining 12 on Jan so FIFO test covers exact Feb(30)/Mar(40)/Apr(50)
    assert client.post(
        "/api/v2/payments", headers={**hdr, "Idempotency-Key": "jan-rest-12"},
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_g.public_uuid, "amount_base": "12.00", "payment_date": "2026-01-20",
            "target_type": "common_charge_assessment", "target_uuid": a_g_jan["public_uuid"],
        },
    ).status_code == 201
    p_fifo = client.post(
        "/api/v2/payments", headers={**hdr, "Idempotency-Key": "fifo-100"},
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_g.public_uuid, "amount_base": "100.00", "payment_date": "2026-04-05",
            "target_type": "common_charge_assessment", "year": 2026, "month": 4,
        },
    )
    assert p_fifo.status_code == 201, p_fifo.text
    alloc_by_m = {a["billing_month"]: Decimal(a["allocated_amount"]) for a in p_fifo.json()["allocations"]}
    assert alloc_by_m == {2: Decimal("30.00"), 3: Decimal("40.00"), 4: Decimal("30.00")}

    # Combined dual-silo receipt: 451.04 = Rent 300.00 + CC 12.50 + Gas 138.54 + Idempotency replay + Reverse
    rent_ch, _ = _issue_rent_charge(
        db_session, org_id=default_org.id, lease=w["lease_g"], payer=w["payer_g"], owner=w["owner_g"],
        period_start=date(2026, 8, 1), period_end=date(2026, 9, 1), amount=Decimal("300.00"),
    )
    assert client.post(
        "/api/v2/expenses", headers=hdr,
        json={
            "building_uuid": bld.public_uuid, "allocation_profile_uuid": prof.public_uuid,
            "title": "Κοιν Αυγ", "billing_year": 2026, "billing_month": 8, "bill_date": "2026-08-01",
            "amount_base": "62.50", "collection_mode": "common_charges", "status": "issued",
        },
    ).status_code == 201
    st_aug = client.post(
        "/api/v2/common-charges/calculate", headers=hdr,
        json={"building_uuid": bld.public_uuid, "year": 2026, "month": 8},
    ).json()
    client.post(f"/api/v2/common-charges/{st_aug['public_uuid']}/issue", headers=hdr)
    a_g_aug = next(a for a in st_aug["assessments"] if a["apartment_uuid"] == apt_g.public_uuid)
    gas_prof = client.post(
        f"/api/v2/buildings/{bld.public_uuid}/allocation-profiles", headers=hdr,
        json={
            "name": "Φυσικό Αέριο Γ", "allocation_method": "submeter",
            "default_collection_mode": "standalone",
            "participants": [{"apartment_uuid": apt_g.public_uuid}],
        },
    ).json()
    assert client.post(
        f"/api/v2/buildings/{bld.public_uuid}/allocation-profiles/{gas_prof['public_uuid']}/submeters", headers=hdr,
        json={
            "apartment_uuid": apt_g.public_uuid, "meter_code": "GAS-AUG-G", "unit": "hours",
            "initial_reading": "0", "initial_reading_date": "2026-07-01",
        },
    ).status_code == 201
    gas_iss = client.post(
        "/api/v2/expenses/metered/issue", headers=hdr,
        json={
            "building_uuid": bld.public_uuid, "allocation_profile_uuid": gas_prof["public_uuid"],
            "title": "Φυσικό αέριο Αυγ", "billing_year": 2026, "billing_month": 8,
            "amount_base": "138.54", "reading_bill_type": "settlement", "reading_date": "2026-08-01",
            "readings_by_apartment_uuid": {apt_g.public_uuid: "100.00"},
        },
    )
    assert gas_iss.status_code == 201, gas_iss.text
    gas_aug = gas_iss.json()["expense"]
    gas_alloc_uuid = gas_aug["allocations"][0]["public_uuid"]

    comb_payload = {
        "building_uuid": bld.public_uuid,
        "apartment_uuid": apt_g.public_uuid, "amount_base": "451.04",
        "payment_date": "2026-08-05", "target_type": "mixed",
        "selected_amounts": {
            rent_ch.public_uuid: "300.00",
            a_g_aug["public_uuid"]: "12.50",
            gas_alloc_uuid: "138.54",
        },
    }
    p_comb = client.post("/api/v2/payments", headers={**hdr, "Idempotency-Key": "comb-45104"}, json=comb_payload)
    assert p_comb.status_code == 201, p_comb.text
    assert p_comb.json()["payment_domain"] == "combined"
    assert len(p_comb.json()["allocations"]) == 3
    comb_uuid = p_comb.json()["public_uuid"]

    # Idempotent replay returns exact same payment UUID
    p_replay = client.post("/api/v2/payments", headers={**hdr, "Idempotency-Key": "comb-45104"}, json=comb_payload)
    assert p_replay.status_code == 201 and p_replay.json()["public_uuid"] == comb_uuid

    # Receipt HTML renders for authorized dual-silo actor with all amounts
    rcpt = client.get(f"/api/v2/payments/{comb_uuid}/pdf/receipt", headers=hdr, params={"format": "html", "lang": "el"})
    assert rcpt.status_code == 200
    assert "451" in rcpt.text and "300" in rcpt.text and "138" in rcpt.text

    # Reversing combined payment restores all 3 open balances
    rev = client.post(
        f"/api/v2/payments/{comb_uuid}/reverse", headers=hdr,
        json={"reason": "Ακύρωση λάθος είσπραξης"},
    )
    assert rev.status_code == 200 and rev.json()["verification_status"] == "rejected"
    db_session.expire_all()
    aug_assess = l_repo.get_assessment_by_uuid(a_g_aug["public_uuid"], organization_id=default_org.id)
    assert aug_assess is not None and aug_assess.amount_paid == Decimal("0.00")
    gas_reloaded = client.get(f"/api/v2/expenses/{gas_aug['public_uuid']}", headers=hdr).json()
    assert Decimal(gas_reloaded["allocations"][0]["balance_due"]) == Decimal("138.54")
    # Reversed receipt PDF is hidden (404)
    assert client.get(f"/api/v2/payments/{comb_uuid}/pdf/receipt", headers=hdr, params={"format": "html"}).status_code == 404

    # Building admin WITHOUT ownership of Ground Floor (Ισόγειο) is denied combined receipt with rent (404)
    gf_ch, _ = _issue_rent_charge(
        db_session, org_id=default_org.id, lease=w["lease_gf"], payer=w["payer_maria"], owner=w["owner_gf"],
        period_start=date(2026, 8, 1), period_end=date(2026, 9, 1), amount=Decimal("200.00"),
    )
    denied = client.post(
        "/api/v2/payments", headers={**hdr, "Idempotency-Key": "denied-gf-comb"},
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_gf.public_uuid, "amount_base": "200.00",
            "payment_date": "2026-08-05", "target_type": "mixed",
            "selected_amounts": {gf_ch.public_uuid: "200.00"},
        },
    )
    assert denied.status_code == 404


def test_finance_workflow_advance_oil_settlement_and_cancellation(
    client: TestClient, db_session: Session, default_org: IamOrganization,
) -> None:
    """§9.5 & Manual §5: 1000/800/950 oil advance -> A +15 credit, B 180 due, C +15 credit, single tank update."""
    assert default_org.id is not None
    b_repo = SQLAlchemyBuildingRepository(db_session)
    bld = b_repo.create_building(
        BuildingRecord(
            organization_id=default_org.id, name="Πολυκατοικία ΑΒΓ", address="Οδός Πετρελαίου 1",
            city="Αθήνα", country_code="GR", base_currency="EUR", module_overrides={"heating_oil_tank": True},
        )
    )
    assert bld.id is not None
    apts = []
    owners = []
    for name in ("Α", "Β", "Γ"):
        apt = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name=name, sqm=Decimal("80")))
        assert apt.id is not None
        apts.append(apt)
        owners.append(
            b_repo.create_unit_owner(
                UnitOwnerRecord(
                    organization_id=default_org.id, apartment_id=apt.id, owner_name=f"Ιδιοκτήτης {name}",
                    ownership_share_pct=Decimal("100"), ownership_type="full_ownership",
                    valid_from=date(2025, 1, 1), is_active=True,
                )
            )
        )
    prof = b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id, building_id=bld.id, name="Θέρμανση", code="heating",
            allocation_method="per_mill", default_collection_mode="standalone",
            closed_unit_owner_pct=Decimal("100"), is_default=True,
            shares=(
                AllocationProfileShareRecord(apartment_id=apts[0].id, share_value=Decimal("300")),
                AllocationProfileShareRecord(apartment_id=apts[1].id, share_value=Decimal("400")),
                AllocationProfileShareRecord(apartment_id=apts[2].id, share_value=Decimal("300")),
            ),
        )
    )
    _, tok, _ = _mk_user(
        db_session, org_id=default_org.id, org_uuid=default_org.public_uuid,
        email="oiladmin@test.gr", roles=[("building_admin", "building", bld.id, False)],
    )
    hdr = _auth(tok)

    # Draft -> Issue 1000.00 (A=300, B=400, C=300)
    adv = client.post(
        "/api/v2/expenses/advances", headers=hdr,
        json={
            "building_uuid": bld.public_uuid, "title": "Προκαταβολή Πετρελαίου",
            "total_requested": "1000.00", "purpose_type": "oil_purchase",
            "payer_responsibility": "owner", "allocation_profile_uuid": prof.public_uuid,
        },
    )
    assert adv.status_code == 201, adv.text
    adv_uuid = adv.json()["public_uuid"]
    issued = client.post(f"/api/v2/expenses/advances/{adv_uuid}/issue", headers=hdr, json={"issue_date": "2026-10-01"})
    assert issued.status_code == 200, issued.text
    comms = {c["apartment_uuid"]: c for c in issued.json()["commitments"]}
    assert {k: Decimal(v["requested_amount"]) for k, v in comms.items()} == {
        apts[0].public_uuid: Decimal("300.00"),
        apts[1].public_uuid: Decimal("400.00"),
        apts[2].public_uuid: Decimal("300.00"),
    }

    # Collect A=300, B=200, C=300 (total 800)
    for idx, (apt, amt) in enumerate(((apts[0], "300.00"), (apts[1], "200.00"), (apts[2], "300.00")), start=1):
        col = client.post(
            f"/api/v2/expenses/advances/{adv_uuid}/collections", headers={**hdr, "Idempotency-Key": f"col-{idx}"},
            json={"commitment_uuid": comms[apt.public_uuid]["public_uuid"], "amount": amt, "payment_date": "2026-10-05"},
        )
        assert col.status_code == 201, col.text

    # Earmarked collections MUST NOT appear as free credit
    ui_pay = client.get(
        "/api/v2/ui/payments", headers=hdr,
        params={"building_uuid": bld.public_uuid, "year": 2026, "month": 10, "scope": "all"},
    ).json()
    assert all(Decimal(cs["free_credit_available"]) == Decimal("0.00") for cs in ui_pay["credit_summaries"])
    assert len(ui_pay["earmarked_advances"]) == 3
    assert sum(Decimal(e["collected_amount"]) for e in ui_pay["earmarked_advances"]) == Decimal("800.00")

    # Record real OilPurchase 950.00 with auto_settle=True
    pur = client.post(
        f"/api/v2/expenses/advances/{adv_uuid}/purchase", headers={**hdr, "Idempotency-Key": "oil-950"},
        json={
            "purchase_kind": "oil_purchase", "purchase_date": "2026-10-15",
            "liters": "950.00", "price_per_liter": "1.00", "total_cost": "950.00",
            "supplier_name": "EKO", "auto_settle": True,
        },
    )
    assert pur.status_code == 201, pur.text
    oil_uuid = pur.json()["oil_purchase_uuid"]
    assert pur.json()["advance"]["status"] == "settled"
    preview_lines = {ln["apartment_uuid"]: ln for ln in pur.json()["preview"]["lines"]}
    assert Decimal(preview_lines[apts[0].public_uuid]["credit_amount"]) == Decimal("15.00")
    assert Decimal(preview_lines[apts[1].public_uuid]["receivable_amount"]) == Decimal("180.00")
    assert Decimal(preview_lines[apts[2].public_uuid]["credit_amount"]) == Decimal("15.00")

    # Exactly ONE OilPurchase row in tank
    db_session.expire_all()
    assert len(db_session.scalars(select(OilPurchase).where(OilPurchase.building_id == bld.id)).all()) == 1
    # Double-settle rejected (409)
    assert client.post(
        f"/api/v2/expenses/advances/{adv_uuid}/settle", headers=hdr,
        json={"oil_purchase_uuid": oil_uuid, "settlement_date": "2026-10-16"},
    ).status_code == 409

    # Cancellation releases collected funds to free credit
    adv2 = client.post(
        "/api/v2/expenses/advances", headers=hdr,
        json={
            "building_uuid": bld.public_uuid, "title": "Προκαταβολή Επισκευής",
            "total_requested": "100.00", "purpose_type": "repair",
            "payer_responsibility": "owner", "allocation_profile_uuid": prof.public_uuid,
        },
    ).json()
    iss2 = client.post(f"/api/v2/expenses/advances/{adv2['public_uuid']}/issue", headers=hdr, json={"issue_date": "2026-11-01"}).json()
    c0 = iss2["commitments"][0]
    assert client.post(
        f"/api/v2/expenses/advances/{adv2['public_uuid']}/collections", headers={**hdr, "Idempotency-Key": "adv2-col"},
        json={"commitment_uuid": c0["public_uuid"], "amount": "20.00", "payment_date": "2026-11-02"},
    ).status_code == 201
    canc = client.post(
        f"/api/v2/expenses/advances/{adv2['public_uuid']}/cancel", headers=hdr,
        json={"reason": "Ακύρωση έργου", "cancellation_date": "2026-11-03"},
    )
    assert canc.status_code == 200, canc.text
    assert canc.json()["released_credit_source_uuids"]


def test_finance_workflow_credits_auto_fifo_concurrency_inter_silo_and_roommates(
    client: TestClient, db_session: Session, db_engine: Engine, default_org: IamOrganization,
) -> None:
    """§9.4 & Manual §6: 50-32=18->12->6->20(14), concurrent lock guard, 100€ inter-silo, refund, roommates."""
    w = _seed_eudoxou(db_session, default_org)
    bld, apt_g, apt_gf = w["bld"], w["apt_g"], w["apt_gf"]
    prof = w["general_prof"]
    hdr = _auth(str(w["dual_tok"]))
    f_repo = SQLAlchemyFinanceRepository(db_session)

    # 1. Overpayment 50 on 32 -> 18 free credit (via real HTTP POST /api/v2/payments)
    assert client.post(
        "/api/v2/expenses", headers=hdr,
        json={
            "building_uuid": bld.public_uuid, "allocation_profile_uuid": prof.public_uuid,
            "title": "Κοιν 1", "billing_year": 2026, "billing_month": 1, "bill_date": "2026-01-01",
            "amount_base": "160.00", "collection_mode": "common_charges", "status": "issued",
        },
    ).status_code == 201
    st1 = client.post("/api/v2/common-charges/calculate", headers=hdr, json={"building_uuid": bld.public_uuid, "year": 2026, "month": 1}).json()
    client.post(f"/api/v2/common-charges/{st1['public_uuid']}/issue", headers=hdr)
    a1 = next(a for a in st1["assessments"] if a["apartment_uuid"] == apt_g.public_uuid)
    assert Decimal(a1["amount_due"]) == Decimal("32.00")
    p50 = client.post(
        "/api/v2/payments", headers={**hdr, "Idempotency-Key": "overpay-50"},
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_g.public_uuid, "amount_base": "50.00", "payment_date": "2026-01-10",
            "target_type": "common_charge_assessment", "target_uuid": a1["public_uuid"], "credit_amount": "18.00",
        },
    )
    assert p50.status_code == 201, p50.text

    # 2. Issuing Feb (12.00) auto-applies 12 -> leaves 6.00 credit; Mar (20.00) auto-applies 6 -> leaves 14.00 due!
    assert client.post(
        "/api/v2/expenses", headers=hdr,
        json={
            "building_uuid": bld.public_uuid, "allocation_profile_uuid": prof.public_uuid,
            "title": "Κοιν 2", "billing_year": 2026, "billing_month": 2, "bill_date": "2026-02-01",
            "amount_base": "60.00", "collection_mode": "common_charges", "status": "issued",
        },
    ).status_code == 201
    st2 = client.post("/api/v2/common-charges/calculate", headers=hdr, json={"building_uuid": bld.public_uuid, "year": 2026, "month": 2}).json()
    iss2 = client.post(f"/api/v2/common-charges/{st2['public_uuid']}/issue", headers=hdr).json()
    a2 = next(a for a in iss2["assessments"] if a["apartment_uuid"] == apt_g.public_uuid)
    assert Decimal(a2["amount_due"]) == Decimal("12.00") and Decimal(a2["amount_paid"]) == Decimal("12.00") and a2["status"] == "paid"

    assert client.post(
        "/api/v2/expenses", headers=hdr,
        json={
            "building_uuid": bld.public_uuid, "allocation_profile_uuid": prof.public_uuid,
            "title": "Κοιν 3", "billing_year": 2026, "billing_month": 3, "bill_date": "2026-03-01",
            "amount_base": "100.00", "collection_mode": "common_charges", "status": "issued",
        },
    ).status_code == 201
    st3 = client.post("/api/v2/common-charges/calculate", headers=hdr, json={"building_uuid": bld.public_uuid, "year": 2026, "month": 3}).json()
    iss3 = client.post(f"/api/v2/common-charges/{st3['public_uuid']}/issue", headers=hdr).json()
    a3 = next(a for a in iss3["assessments"] if a["apartment_uuid"] == apt_g.public_uuid)
    assert Decimal(a3["amount_due"]) == Decimal("20.00") and Decimal(a3["amount_paid"]) == Decimal("6.00") and a3["status"] == "partially_paid"

    # 3. Refund excess guard & valid refund on a standalone opening credit
    rel_g_cc = FinancialRelationshipKey(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt_g.id,
        payer_responsibility="tenant", payer_role="tenant", silo="building",
        beneficiary_type="building", beneficiary_id=bld.id, currency="EUR",
        lease_id=w["lease_g"].id, lease_payer_id=w["payer_g"].id,
    )
    src_conc = f_repo.create_credit_source(
        CreditSourceRecord(
            organization_id=default_org.id, relationship=rel_g_cc, source_type="opening_balance",
            original_amount=Decimal("18.00"), currency="EUR", effective_date=date(2026, 4, 1),
            notes="Test opening balance",
        )
    )
    # Create two standalone bills of 15.00 each for concurrent double-spend check
    l_repo = SQLAlchemyLedgerRepository(db_session)
    ea_targets = []
    for i in (1, 2):
        eb = l_repo.create_expense_bill(
            ExpenseBillRecord(
                organization_id=default_org.id, building_id=bld.id, apartment_id=apt_g.id,
                lease_id=w["lease_g"].id, title=f"Conc {i}", billing_year=2026, billing_month=4,
                amount_base=Decimal("15.00"), base_currency="EUR", currency_original="EUR",
                payer_responsibility="tenant", collection_mode="standalone", status="issued",
                issued_at=_NOW, silo="building", beneficiary_type="building",
            )
        )
        ea_targets.append(
            l_repo.create_expense_allocation(
                ExpenseAllocationRecord(
                    organization_id=default_org.id, building_id=bld.id, expense_bill_id=eb.id,
                    apartment_id=apt_g.id, lease_id=w["lease_g"].id, lease_payer_id=w["payer_g"].id,
                    payer_responsibility="tenant", payer_name="Ελένη Γκαρσονιέρα",
                    share_pct=Decimal("100"), currency="EUR", amount_due=Decimal("15.00"),
                    collection_mode="standalone", beneficiary_type="building",
                )
            )
        )
    db_session.commit()

    # Concurrent double-spend: 2 threads try to consume 15.00 each from the 18.00 credit
    barrier = Barrier(2)
    SessionMaker = sessionmaker(bind=db_engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def _race(target_uuid: str, idem: str) -> str:
        s = SessionMaker()
        try:
            svc = CreditService(
                finance_repo=SQLAlchemyFinanceRepository(s),
                ledger_repo=SQLAlchemyLedgerRepository(s),
                building_repo=SQLAlchemyBuildingRepository(s),
                iam_repo=SQLAlchemyIAMRepository(s),
                rent_repo=SQLAlchemyRentRepository(s),
            )
            barrier.wait(timeout=5)
            svc.apply_credit(
                w["dual_actor"], credit_source_uuid=src_conc.public_uuid,
                target_type="expense_allocation", target_uuid=target_uuid,
                amount=Decimal("15.00"), effective_date=date(2026, 4, 2), idempotency_key=idem,
            )
            s.commit()
            return "ok"
        except Exception as exc:
            s.rollback()
            return f"err:{type(exc).__name__}"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda args: _race(*args), [(ea_targets[0].public_uuid, "race-1"), (ea_targets[1].public_uuid, "race-2")]))
    assert outcomes.count("ok") == 1, outcomes
    db_session.expire_all()
    assert f_repo.get_credit_source_available_balance(src_conc.id, organization_id=default_org.id) == Decimal("3.00")

    # Refund excess rejected, valid refund 3.00 brings available to 0.00
    assert client.post(
        "/api/v2/payments/credits/refund", headers=hdr,
        json={"credit_source_uuid": src_conc.public_uuid, "amount_base": "5.00", "refund_date": "2026-04-03"},
    ).status_code in (400, 409, 422)
    assert client.post(
        "/api/v2/payments/credits/refund", headers={**hdr, "Idempotency-Key": "ref-3"},
        json={"credit_source_uuid": src_conc.public_uuid, "amount_base": "3.00", "refund_date": "2026-04-03"},
    ).status_code == 201

    # 4. Third-party repair 100.00 -> manual inter-silo offsets (25, 30, 20, 25 vs 35 leaves 10) + reversal
    rel_g_own = FinancialRelationshipKey(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt_g.id,
        payer_responsibility="tenant", payer_role="tenant", silo="ownership",
        beneficiary_type="unit_owner", beneficiary_id=w["owner_g"].id, currency="EUR",
        lease_id=w["lease_g"].id, lease_payer_id=w["payer_g"].id,
    )
    repair_src = f_repo.create_credit_source(
        CreditSourceRecord(
            organization_id=default_org.id, relationship=rel_g_own, source_type="third_party_expense",
            original_amount=Decimal("100.00"), currency="EUR", effective_date=date(2026, 6, 1),
            notes="Επισκευή από μισθωτή",
        )
    )
    db_session.commit()
    settlement_uuids = []
    for idx, (m_num, exp_tot, off_amt) in enumerate(((6, "125.00", "25.00"), (7, "150.00", "30.00"), (8, "100.00", "20.00"), (9, "175.00", "25.00")), start=1):
        assert client.post(
            "/api/v2/expenses", headers=hdr,
            json={
                "building_uuid": bld.public_uuid, "allocation_profile_uuid": prof.public_uuid,
                "title": f"Κοιν ΙΣ {m_num}", "billing_year": 2026, "billing_month": m_num, "bill_date": f"2026-{m_num:02d}-01",
                "amount_base": exp_tot, "collection_mode": "common_charges", "status": "issued",
            },
        ).status_code == 201
        st = client.post("/api/v2/common-charges/calculate", headers=hdr, json={"building_uuid": bld.public_uuid, "year": 2026, "month": m_num}).json()
        client.post(f"/api/v2/common-charges/{st['public_uuid']}/issue", headers=hdr)
        assess = next(a for a in st["assessments"] if a["apartment_uuid"] == apt_g.public_uuid)
        s_res = client.post(
            "/api/v2/payments/inter-silo-settlements", headers={**hdr, "Idempotency-Key": f"is-{idx}"},
            json={
                "credit_source_uuid": repair_src.public_uuid,
                "target_type": "common_charge_assessment", "target_uuid": assess["public_uuid"],
                "amount_base": off_amt, "settlement_date": f"2026-{m_num:02d}-10",
            },
        )
        assert s_res.status_code == 201, s_res.text
        settlement_uuids.append((s_res.json()["public_uuid"], assess["public_uuid"]))

    # building_admin active role cannot read OWNERSHIP_SILO credit source (Zero Enumeration 404); unit_owner can
    assert client.get(f"/api/v2/payments/credits/sources/{repair_src.public_uuid}", headers=hdr).status_code == 404
    src_after = client.get(
        f"/api/v2/payments/credits/sources/{repair_src.public_uuid}",
        headers=_auth(str(w["dual_owner_tok"])),
    ).json()
    assert Decimal(src_after["available_amount"]) == Decimal("0.00")
    sep_assess = l_repo.get_assessment_by_uuid(settlement_uuids[-1][1], organization_id=default_org.id)
    assert sep_assess is not None and sep_assess.amount_due - sep_assess.amount_paid == Decimal("10.00")

    # Separate cash settlement on first inter-silo settlement
    cash = client.post(
        f"/api/v2/payments/inter-silo-settlements/{settlement_uuids[0][0]}/cash", headers=hdr,
        json={"settlement_date": "2026-06-20", "payment_method": "bank_transfer"},
    )
    assert cash.status_code == 200 and cash.json()["cash_status"] == "settled"
    # Reverse the last (unsettled) inter-silo settlement -> restores 25.00 credit & 35.00 open balance
    rev_is = client.post(
        f"/api/v2/payments/inter-silo-settlements/{settlement_uuids[-1][0]}/reverse", headers=hdr,
        json={"reason": "Διόρθωση συμψηφισμού"},
    )
    assert rev_is.status_code == 200 and rev_is.json()["cash_status"] == "reversed"
    db_session.expire_all()
    assert f_repo.get_credit_source_available_balance(repair_src.id, organization_id=default_org.id) == Decimal("25.00")

    # 5. Roommate isolation: Maria & Nikos each owe 30.00 (total 150.00 on 400‰ = 60.00 -> 30/30)
    assert client.post(
        "/api/v2/expenses", headers=hdr,
        json={
            "building_uuid": bld.public_uuid, "allocation_profile_uuid": prof.public_uuid,
            "title": "Κοιν Συγκ", "billing_year": 2026, "billing_month": 10, "bill_date": "2026-10-01",
            "amount_base": "150.00", "collection_mode": "common_charges", "status": "issued",
        },
    ).status_code == 201
    st10 = client.post("/api/v2/common-charges/calculate", headers=hdr, json={"building_uuid": bld.public_uuid, "year": 2026, "month": 10}).json()
    client.post(f"/api/v2/common-charges/{st10['public_uuid']}/issue", headers=hdr)
    a_maria = next(a for a in st10["assessments"] if a["lease_payer_uuid"] == w["payer_maria"].public_uuid)
    a_nikos = next(a for a in st10["assessments"] if a["lease_payer_uuid"] == w["payer_nikos"].public_uuid)
    assert Decimal(a_maria["amount_due"]) == Decimal("30.00") and Decimal(a_nikos["amount_due"]) == Decimal("30.00")
    p_maria = client.post(
        "/api/v2/payments", headers={**hdr, "Idempotency-Key": "maria-50"},
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_gf.public_uuid, "amount_base": "50.00", "payment_date": "2026-10-05",
            "target_type": "common_charge_assessment", "target_uuid": a_maria["public_uuid"],
            "lease_payer_uuid": w["payer_maria"].public_uuid, "credit_amount": "20.00",
        },
    )
    assert p_maria.status_code == 201, p_maria.text
    p_nikos = client.post(
        "/api/v2/payments", headers={**hdr, "Idempotency-Key": "nikos-10"},
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_gf.public_uuid, "amount_base": "10.00", "payment_date": "2026-10-05",
            "target_type": "common_charge_assessment", "target_uuid": a_nikos["public_uuid"],
            "lease_payer_uuid": w["payer_nikos"].public_uuid,
        },
    )
    assert p_nikos.status_code == 201, p_nikos.text
    maria_src = next(
        s for s in f_repo.list_credit_sources(organization_id=default_org.id, currency="EUR")
        if s.payment_id is not None and s.original_amount == Decimal("20.00")
    )
    # Applying Maria's 20.00 credit to Nikos's assessment is strictly forbidden
    assert client.post(
        "/api/v2/payments/credits/apply", headers=hdr,
        json={
            "credit_source_uuid": maria_src.public_uuid, "target_type": "common_charge_assessment",
            "target_uuid": a_nikos["public_uuid"], "amount_base": "20.00", "entry_date": "2026-10-06",
        },
    ).status_code in (400, 404, 422)


def test_finance_workflow_api_ui_pdf_xlsx_denials_and_cross_org_isolation(
    client: TestClient, db_session: Session, default_org: IamOrganization, second_org: IamOrganization,
) -> None:
    """§9.6–9.7: org_admin alone denied dual-silo, tenant isolation across portal/PDF/XLSX, _scope standalone guard."""
    w = _seed_eudoxou(db_session, default_org)
    bld, apt_g, apt_gf = w["bld"], w["apt_g"], w["apt_gf"]
    dual_hdr = _auth(str(w["dual_tok"]))
    orgonly_hdr = _auth(str(w["org_admin_only_tok"]))
    maria_hdr = _auth(str(w["maria_tok"]))
    nikos_hdr = _auth(str(w["nikos_tok"]))
    _, foreign_tok, _ = _mk_user(
        db_session, org_id=second_org.id, org_uuid=second_org.public_uuid,
        email="xorg@test.gr", roles=[("org_admin", "organization", None, False)],
    )

    # Create ownership-silo standalone owner bill (via unit_owner role) & building common charge
    priv = client.post(
        "/api/v2/expenses", headers=_auth(str(w["dual_owner_tok"])),
        json={
            "building_uuid": bld.public_uuid, "apartment_uuid": apt_g.public_uuid,
            "title": "ΜΥΣΤΙΚΗ ΙΔΙΩΤΙΚΗ ΕΠΙΣΚΕΥΗ", "billing_year": 2026, "billing_month": 11, "bill_date": "2026-11-01",
            "amount_base": "90.00", "payer_responsibility": "owner",
            "collection_mode": "standalone", "status": "issued",
        },
    )
    assert priv.status_code == 201
    # Issue Nov 2026 common charges so Maria has a real assessment (30.00) and Nikos has 30.00
    assert client.post(
        "/api/v2/expenses", headers=dual_hdr,
        json={
            "building_uuid": bld.public_uuid, "allocation_profile_uuid": w["general_prof"].public_uuid,
            "title": "Κοινόχρηστα Νοε", "billing_year": 2026, "billing_month": 11, "bill_date": "2026-11-01",
            "amount_base": "150.00", "collection_mode": "common_charges", "status": "issued",
        },
    ).status_code == 201
    st11 = client.post("/api/v2/common-charges/calculate", headers=dual_hdr, json={"building_uuid": bld.public_uuid, "year": 2026, "month": 11}).json()
    client.post(f"/api/v2/common-charges/{st11['public_uuid']}/issue", headers=dual_hdr)
    a_maria_11 = next(a for a in st11["assessments"] if a["lease_payer_uuid"] == w["payer_maria"].public_uuid)
    # Issue rent for Ground Floor & verify org_admin alone CANNOT perform cross-domain combined receipt or inter-silo
    gf_ch, _ = _issue_rent_charge(
        db_session, org_id=default_org.id, lease=w["lease_gf"], payer=w["payer_maria"], owner=w["owner_gf"],
        period_start=date(2026, 11, 1), period_end=date(2026, 12, 1), amount=Decimal("200.00"),
    )
    assert client.post(
        "/api/v2/payments", headers={**orgonly_hdr, "Idempotency-Key": "orgonly-comb"},
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_gf.public_uuid, "amount_base": "230.00",
            "payment_date": "2026-11-05", "target_type": "mixed",
            "selected_amounts": {gf_ch.public_uuid: "200.00", a_maria_11["public_uuid"]: "30.00"},
        },
    ).status_code == 404
    assert client.get("/api/v2/payments/inter-silo-settlements", headers=orgonly_hdr).status_code == 200
    assert client.get("/api/v2/payments/inter-silo-settlements", headers=orgonly_hdr).json() == []
    # Roommate payment receipt PDF & tenant portal isolation
    p_maria = client.post(
        "/api/v2/payments", headers={**dual_hdr, "Idempotency-Key": "gf-maria-cc11"},
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_gf.public_uuid, "amount_base": "30.00",
            "payment_date": "2026-11-06", "target_type": "common_charge_assessment",
            "target_uuid": a_maria_11["public_uuid"], "lease_payer_uuid": w["payer_maria"].public_uuid,
        },
    )
    assert p_maria.status_code == 201, p_maria.text
    maria_pmt_uuid = p_maria.json()["public_uuid"]
    # Maria can download her own receipt HTML; Nikos gets 404; foreign org gets 404
    assert client.get(f"/api/v2/payments/{maria_pmt_uuid}/pdf/receipt", headers=maria_hdr, params={"format": "html"}).status_code == 200
    assert client.get(f"/api/v2/payments/{maria_pmt_uuid}/pdf/receipt", headers=nikos_hdr, params={"format": "html"}).status_code == 404
    assert client.get(f"/api/v2/payments/{maria_pmt_uuid}/pdf/receipt", headers=_auth(foreign_tok), params={"format": "html"}).status_code == 404

    # Tenant portal shows zero roommate/private-owner leaks
    portal = client.get("/api/v2/ui/portal/tenant", headers=nikos_hdr, params={"year": 2026, "month": 11})
    assert portal.status_code == 200
    assert "ΜΥΣΤΙΚΗ ΙΔΙΩΤΙΚΗ ΕΠΙΣΚΕΥΗ" not in portal.text
    assert maria_pmt_uuid not in portal.text

    # Notice HTML renders for authorized actor & denies foreign org
    assert client.get(f"/api/v2/leases/{w['lease_gf'].public_uuid}/pdf/notice", headers=maria_hdr, params={"year": 2026, "month": 11, "format": "html"}).status_code == 200
    assert client.get(f"/api/v2/leases/{w['lease_gf'].public_uuid}/pdf/notice", headers=_auth(foreign_tok), params={"year": 2026, "month": 11, "format": "html"}).status_code == 404

    # XLSX export for Nikos excludes Maria's payment & inter_silo_settlements
    xl_nikos = client.get("/api/v2/export/xlsx", headers=nikos_hdr, params={"lang": "el"})
    assert xl_nikos.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(xl_nikos.content), read_only=True)
    all_cells = "\n".join(str(cell) for ws in wb.worksheets for row in ws.iter_rows(values_only=True) for cell in row if cell is not None)
    wb.close()
    assert maria_pmt_uuid not in all_cells
    assert "ΜΥΣΤΙΚΗ ΙΔΙΩΤΙΚΗ ΕΠΙΣΚΕΥΗ" not in all_cells

    # Regression check for _scope.py fix: ExpenseBillRow(collection_mode="standalone", payer_responsibility="owner")
    # with default include_in_monthly_sheet=True MUST be excluded from BUILDING_SILO & TENANCY_SILO
    raw_bundle = WorkbookBundle(
        buildings=(BuildingRow(name="Ευδόξου 26", address="Ευδόξου 26", public_uuid=bld.public_uuid),),
        expense_bills=(
            ExpenseBillRow(
                building_address="Ευδόξου 26", apartment_name="Γκαρσονιέρα",
                title="Owner Standalone Default Flag", billing_year=2026, billing_month=11,
                amount_base=Decimal("50.00"), payer_responsibility="owner",
                collection_mode="standalone", silo="building",
            ),
        ),
    )
    scoped_bld = filter_bundle_by_scope(
        raw_bundle,
        ExportScope(silo="BUILDING_SILO", building_uuids=frozenset({bld.public_uuid})),
    )
    assert scoped_bld.expense_bills == ()
