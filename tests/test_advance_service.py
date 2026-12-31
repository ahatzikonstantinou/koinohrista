"""Tests for ``advance_engine.py`` and ``AdvanceService`` (earmarked advance lifecycle)."""

from __future__ import annotations

import ast
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.db.models import IamOrganization
from app.domain.building import (
    ApartmentOccupancyPeriodRecord,
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ledger import (
    AdvanceRequestRecord,
    AdvanceSettlementRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    FinancialRelationshipKey,
)
from app.engines._common import EngineValidationError
from app.engines.advance_engine import (
    ActualShareInput,
    AdvanceCommitmentInput,
    can_transition_advance_status,
    plan_advance_cancellation,
    plan_advance_settlement,
    require_advance_transition,
)
from app.iam._auth_helpers import (
    TEST_ARGON2_MEMORY_COST,
    TEST_ARGON2_PARALLELISM,
    TEST_ARGON2_TIME_COST,
    Argon2PasswordService,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    SQLAlchemyLedgerRepository,
)
from app.repositories.finance_repo import SQLAlchemyFinanceRepository
from app.services.advance_service import (
    AdvanceOwnerConfirmation,
    AdvanceConflictError,
    AdvanceService,
    AdvanceValidationError,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette", "pydantic")
FIXED_NOW = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)


def _create_actor(
    iam_repo: SQLAlchemyIAMRepository,
    pwd_svc: Argon2PasswordService,
    *,
    org: IamOrganization,
    email: str,
    role: str,
    scope_type: str = "organization",
    scope_id: int | None = None,
    is_read_only: bool = False,
) -> tuple[ActorContext, int]:
    user = iam_repo.create_user(
        IamUserRecord(
            email=email,
            phone_e164="+306900000020",
            password_hash=pwd_svc.hash_password("TestPass123!"),
            is_active=True,
        )
    )
    assert user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=user.id,
            role=role,
            scope_type=scope_type,
            scope_id=scope_id,
            is_read_only=is_read_only,
        )
    )
    return (
        ActorContext(
            organization_uuid=org.public_uuid,
            user_uuid=user.public_uuid,
            active_role=role,
        ),
        user.id,
    )


def _make_env(session: Session, *, currency: str = "EUR") -> dict[str, object]:
    org = IamOrganization(name="Org Advances")
    session.add(org)
    session.flush()

    b_repo = SQLAlchemyBuildingRepository(session)
    l_repo = SQLAlchemyLedgerRepository(session)
    f_repo = SQLAlchemyFinanceRepository(session)
    iam_repo = SQLAlchemyIAMRepository(session)
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    svc = AdvanceService(
        finance_repo=f_repo,
        ledger_repo=l_repo,
        building_repo=b_repo,
        iam_repo=iam_repo,
        now_fn=lambda: FIXED_NOW,
    )

    bld = b_repo.create_building(
        BuildingRecord(name="Ευδόξου 26", organization_id=org.id, base_currency=currency)
    )
    bld_other = b_repo.create_building(
        BuildingRecord(name="Ποσειδώνος 10", organization_id=org.id, base_currency=currency)
    )
    assert bld.id is not None and bld_other.id is not None

    apt_a = b_repo.create_apartment(
        ApartmentRecord(building_id=bld.id, organization_id=org.id, name="Α")
    )
    apt_b = b_repo.create_apartment(
        ApartmentRecord(building_id=bld.id, organization_id=org.id, name="Β")
    )
    apt_c = b_repo.create_apartment(
        ApartmentRecord(building_id=bld.id, organization_id=org.id, name="Γ")
    )
    assert apt_a.id is not None and apt_b.id is not None and apt_c.id is not None

    # Occupancy drives the allocation and lease payers receive the standalone shares.
    leases: dict[str, LeaseRecord] = {}
    payers: dict[str, LeasePayerRecord] = {}
    for code, apt in (("A", apt_a), ("B", apt_b), ("C", apt_c)):
        assert apt.id is not None
        b_repo.create_occupancy_period(ApartmentOccupancyPeriodRecord(
            organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
            status="occupied", valid_from=date(2025, 1, 1),
        ))
        b_repo.create_unit_owner(
            UnitOwnerRecord(
                apartment_id=apt.id,
                organization_id=org.id,
                owner_name=f"Ιδιοκτήτης {code}",
                ownership_type="full_ownership",
                ownership_share_pct=Decimal("100.0000"),
                is_active=True,
            )
        )
        ls = b_repo.create_lease(
            LeaseRecord(
                apartment_id=apt.id,
                organization_id=org.id,
                tenant_name=f"Ένοικος {code}",
                start_date=date(2025, 1, 1),
                monthly_rent=Decimal("500.00"),
                currency=currency,
                is_active=True,
            )
        )
        assert ls.id is not None
        lp = b_repo.create_lease_payer(
            LeasePayerRecord(
                lease_id=ls.id,
                organization_id=org.id,
                payer_name=f"Ένοικος {code}",
                payer_role="primary_tenant",
                charge_category="all",
                split_type="percentage",
                split_value=Decimal("100.0000"),
                is_active=True,
            )
        )
        leases[code] = ls
        payers[code] = lp

    profile = b_repo.create_allocation_profile(
        AllocationProfileRecord(
            building_id=bld.id,
            organization_id=org.id,
            name="Πετρέλαιο 30/40/30",
            allocation_method="per_mill",
            default_collection_mode="standalone",
            shares=(
                AllocationProfileShareRecord(apartment_id=apt_a.id, share_value=Decimal("300")),
                AllocationProfileShareRecord(apartment_id=apt_b.id, share_value=Decimal("400")),
                AllocationProfileShareRecord(apartment_id=apt_c.id, share_value=Decimal("300")),
            ),
        )
    )

    admin_actor, _ = _create_actor(
        iam_repo, pwd_svc, org=org, email="admin@test.local",
        role="building_admin", scope_type="building", scope_id=bld.id,
    )
    readonly_actor, _ = _create_actor(
        iam_repo, pwd_svc, org=org, email="readonly@test.local",
        role="building_admin", scope_type="building", scope_id=bld.id, is_read_only=True,
    )
    other_admin_actor, _ = _create_actor(
        iam_repo, pwd_svc, org=org, email="other@test.local",
        role="building_admin", scope_type="building", scope_id=bld_other.id,
    )
    owner_actor, _ = _create_actor(
        iam_repo, pwd_svc, org=org, email="owner@test.local",
        role="unit_owner", scope_type="unit", scope_id=apt_a.id,
    )
    tenant_actor, _ = _create_actor(
        iam_repo, pwd_svc, org=org, email="tenant@test.local",
        role="tenant", scope_type="lease", scope_id=leases["A"].id,
    )

    session.flush()
    return {
        "org": org,
        "svc": svc,
        "b_repo": b_repo,
        "l_repo": l_repo,
        "f_repo": f_repo,
        "bld": bld,
        "bld_other": bld_other,
        "apts": {"A": apt_a, "B": apt_b, "C": apt_c},
        "leases": leases,
        "payers": payers,
        "profile": profile,
        "admin": admin_actor,
        "readonly": readonly_actor,
        "other_admin": other_admin_actor,
        "owner": owner_actor,
        "tenant": tenant_actor,
    }


def _rel(org_id: int, bld_id: int, apt_id: int, lease_id: int, lp_id: int, currency: str = "EUR") -> FinancialRelationshipKey:
    return FinancialRelationshipKey(
        organization_id=org_id,
        building_id=bld_id,
        apartment_id=apt_id,
        payer_responsibility="tenant",
        payer_role="primary_tenant",
        silo="building",
        beneficiary_type="building",
        beneficiary_id=bld_id,
        currency=currency,
        lease_id=lease_id,
        lease_payer_id=lp_id,
    )


# ---------------------------------------------------------------------------
# 1. Architecture Boundary (Zero Framework/DB Imports)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rel_path",
    [
        "app/engines/advance_engine.py",
        "app/services/advance_service.py",
    ],
)
def test_advance_modules_have_zero_framework_imports(rel_path: str) -> None:
    tree = ast.parse((PROJECT_ROOT / rel_path).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(FORBIDDEN_PREFIXES), f"{rel_path} imports {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(FORBIDDEN_PREFIXES), f"{rel_path} imports {node.module}"


# ---------------------------------------------------------------------------
# 2. Pure Engine Tests (advance_engine.py)
# ---------------------------------------------------------------------------


def test_engine_state_transitions() -> None:
    assert can_transition_advance_status("draft", "issued") is True
    assert can_transition_advance_status("draft", "cancelled") is True
    assert can_transition_advance_status("issued", "settled") is True
    assert can_transition_advance_status("issued", "cancelled") is True

    for curr, nxt in (
        ("draft", "settled"),
        ("draft", "draft"),
        ("issued", "draft"),
        ("issued", "issued"),
        ("settled", "issued"),
        ("settled", "settled"),
        ("settled", "cancelled"),
        ("cancelled", "draft"),
        ("cancelled", "issued"),
        ("cancelled", "settled"),
        ("cancelled", "cancelled"),
    ):
        assert can_transition_advance_status(curr, nxt) is False
        with pytest.raises(EngineValidationError):
            require_advance_transition(curr, nxt)


def test_engine_manual_section_5_scenario_1000_800_950() -> None:
    rel_a = _rel(1, 10, 101, 201, 301)
    rel_b = _rel(1, 10, 102, 202, 302)
    rel_c = _rel(1, 10, 103, 203, 303)

    plan = plan_advance_settlement(
        commitments=[
            AdvanceCommitmentInput(commitment_id=1, relationship=rel_a, requested_amount=Decimal("300.00"), collected_amount=Decimal("300.00"), payer_name="Α"),
            AdvanceCommitmentInput(commitment_id=2, relationship=rel_b, requested_amount=Decimal("400.00"), collected_amount=Decimal("200.00"), payer_name="Β"),
            AdvanceCommitmentInput(commitment_id=3, relationship=rel_c, requested_amount=Decimal("300.00"), collected_amount=Decimal("300.00"), payer_name="Γ"),
        ],
        actual_shares=[
            ActualShareInput(relationship=rel_a, actual_share_amount=Decimal("285.00"), payer_name="Α"),
            ActualShareInput(relationship=rel_b, actual_share_amount=Decimal("380.00"), payer_name="Β"),
            ActualShareInput(relationship=rel_c, actual_share_amount=Decimal("285.00"), payer_name="Γ"),
        ],
        actual_total_amount=Decimal("950.00"),
        currency="EUR",
    )

    assert plan.total_requested == Decimal("1000.00")
    assert plan.total_collected == Decimal("800.00")
    assert plan.actual_total_amount == Decimal("950.00")
    assert plan.total_credits == Decimal("30.00")
    assert plan.total_receivables == Decimal("180.00")
    assert plan.net_difference == Decimal("150.00")

    by_rel = {ln.relationship: ln for ln in plan.lines}
    assert by_rel[rel_a].outcome == "credit"
    assert by_rel[rel_a].delta == Decimal("-15.00")
    assert by_rel[rel_a].credit_amount == Decimal("15.00")
    assert by_rel[rel_a].receivable_amount == Decimal("0.00")

    assert by_rel[rel_b].outcome == "receivable"
    assert by_rel[rel_b].delta == Decimal("180.00")
    assert by_rel[rel_b].credit_amount == Decimal("0.00")
    assert by_rel[rel_b].receivable_amount == Decimal("180.00")

    assert by_rel[rel_c].outcome == "credit"
    assert by_rel[rel_c].delta == Decimal("-15.00")
    assert by_rel[rel_c].credit_amount == Decimal("15.00")
    assert by_rel[rel_c].receivable_amount == Decimal("0.00")


def test_engine_settlement_edge_cases_and_validation() -> None:
    rel_a = _rel(1, 10, 101, 201, 301)
    rel_b = _rel(1, 10, 102, 202, 302)
    rel_new = _rel(1, 10, 103, 203, 303)

    # Exact settlement + departed payer (actual=0, collected=50 -> 50 credit) + new payer (collected=0, actual=100 -> 100 receivable)
    plan = plan_advance_settlement(
        commitments=[
            AdvanceCommitmentInput(relationship=rel_a, requested_amount=Decimal("100.00"), collected_amount=Decimal("100.00")),
            AdvanceCommitmentInput(relationship=rel_b, requested_amount=Decimal("50.00"), collected_amount=Decimal("50.00")),
        ],
        actual_shares=[
            ActualShareInput(relationship=rel_a, actual_share_amount=Decimal("100.00")),
            ActualShareInput(relationship=rel_new, actual_share_amount=Decimal("100.00")),
        ],
        actual_total_amount=Decimal("200.00"),
    )
    by_rel = {ln.relationship: ln for ln in plan.lines}
    assert by_rel[rel_a].outcome == "settled_exact"
    assert by_rel[rel_b].outcome == "credit" and by_rel[rel_b].credit_amount == Decimal("50.00")
    assert by_rel[rel_new].outcome == "receivable" and by_rel[rel_new].receivable_amount == Decimal("100.00")

    # Sum mismatch rejected
    with pytest.raises(EngineValidationError, match="must equal actual_total_amount"):
        plan_advance_settlement(
            commitments=[],
            actual_shares=[ActualShareInput(relationship=rel_a, actual_share_amount=Decimal("90.00"))],
            actual_total_amount=Decimal("100.00"),
        )

    # Cancellation plan releases all collected funds
    cplan = plan_advance_cancellation(
        commitments=[
            AdvanceCommitmentInput(relationship=rel_a, requested_amount=Decimal("300.00"), collected_amount=Decimal("150.00")),
            AdvanceCommitmentInput(relationship=rel_b, requested_amount=Decimal("400.00"), collected_amount=Decimal("0.00")),
        ],
        currency="EUR",
    )
    assert cplan.total_collected == Decimal("150.00")
    assert cplan.total_release_credits == Decimal("150.00")


# ---------------------------------------------------------------------------
# 3. Full Service Lifecycle Tests (Manual §5: 1.000 / 800 / 950)
# ---------------------------------------------------------------------------


def test_advance_issue_checks_occupancy_and_confirms_owners_without_eligible_tenant(db_session: Session) -> None:
    env = _make_env(db_session)
    repo, svc, org_id = env["b_repo"], env["svc"], env["org"].id
    apts, payers = env["apts"], env["payers"]
    repo.update_lease_payer(replace(payers["A"], valid_to=date(2026, 12, 31)), organization_id=org_id)
    periods = repo.list_occupancy_periods_for_building(env["bld"].id, organization_id=org_id)
    period = next(p for p in periods if p.apartment_id == apts["B"].id)
    repo.update_occupancy_period(replace(period, status="owner_occupied"), organization_id=org_id)
    bill = env["l_repo"].create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=env["bld"].id, title="Repair", billing_year=2027,
        billing_month=1, amount_base=Decimal("1000.00"), collection_mode="standalone",
        allocation_profile_id=env["profile"].id,
    ))
    req = svc.create_draft(env["admin"], building_uuid=env["bld"].public_uuid,
                           title="Advance", total_requested="800", expense_bill_uuid=bill.public_uuid).request
    args = {"request_uuid": req.public_uuid, "issue_date": date(2026, 12, 31)}
    with pytest.raises(AdvanceOwnerConfirmation) as missing:
        svc.issue(env["admin"], **args)
    assert [a.public_uuid for a in missing.value.apartments] == [apts["A"].public_uuid]
    assert not svc.get_advance_request(env["admin"], request_uuid=req.public_uuid).commitments
    confirmed = frozenset({apts["A"].public_uuid})
    issued = svc.issue(env["admin"], **args, confirmed_owner_apartments=confirmed)
    roles = {c.relationship.apartment_id: c.relationship.payer_responsibility for c in issued.commitments}
    assert roles == {apts["A"].id: "owner", apts["B"].id: "owner", apts["C"].id: "tenant"}
    assert sum(c.requested_amount for c in issued.commitments) == Decimal("800")


def test_imported_advance_retains_collected_total_without_commitments(db_session: Session) -> None:
    env = _make_env(db_session)
    org_id, building_id = env["org"].id, env["bld"].id
    bill = env["l_repo"].create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=building_id, title="Repair", billing_year=2025,
        billing_month=10, amount_base=Decimal("480"), collection_mode="standalone",
        allocation_profile_id=env["profile"].id, status="issued", issued_at=FIXED_NOW,
    ))
    request = env["f_repo"].create_advance_request(AdvanceRequestRecord(
        organization_id=org_id, building_id=building_id, title="Historic advance",
        total_requested=Decimal("500"), expense_bill_id=bill.id,
        status="settled", settled_at=FIXED_NOW,
    ))
    env["f_repo"].create_advance_settlement(AdvanceSettlementRecord(
        organization_id=org_id, building_id=building_id, advance_request_id=request.id,
        expense_bill_id=bill.id, actual_total_amount=Decimal("480"),
        collected_total_amount=Decimal("470"), settled_at=FIXED_NOW, currency="EUR",
    ))
    [view] = env["svc"].list_advance_requests(env["admin"], building_uuid=env["bld"].public_uuid)
    assert not view.commitments
    assert view.total_collected == Decimal("470")
    assert view.total_remaining_requested == 0


def test_advance_full_lifecycle_manual_section_5(db_session: Session) -> None:
    env = _make_env(db_session)
    svc: AdvanceService = env["svc"]  # type: ignore[assignment]
    b_repo: SQLAlchemyBuildingRepository = env["b_repo"]  # type: ignore[assignment]
    l_repo: SQLAlchemyLedgerRepository = env["l_repo"]  # type: ignore[assignment]
    f_repo: SQLAlchemyFinanceRepository = env["f_repo"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    profile: AllocationProfileRecord = env["profile"]  # type: ignore[assignment]
    admin: ActorContext = env["admin"]  # type: ignore[assignment]
    apts: dict[str, ApartmentRecord] = env["apts"]  # type: ignore[assignment]

    # 1. Create draft & edit before issue
    draft = svc.create_draft(
        admin,
        building_uuid=bld.public_uuid,
        title="Προκαταβολή Πετρελαίου",
        total_requested=Decimal("900.00"),
        purpose_type="oil_purchase",
        payer_responsibility="tenant",
        allocation_profile_uuid=profile.public_uuid,
        due_date=date(2026, 11, 15),
    )
    assert draft.request.status == "draft"
    assert draft.commitments == ()

    draft = svc.update_draft(
        admin,
        request_uuid=draft.request.public_uuid,
        total_requested=Decimal("1000.00"),
        notes="Χειμερινή παραλαβή",
    )
    assert draft.request.total_requested == Decimal("1000.00")

    # 2. Issue -> splits 300 / 400 / 300 across A, B, C
    issued = svc.issue(admin, request_uuid=draft.request.public_uuid, issue_date=date(2026, 11, 1))
    assert issued.request.status == "issued"
    assert issued.request.issued_at is not None
    assert len(issued.commitments) == 3

    commit_by_apt = {c.relationship.apartment_id: c for c in issued.commitments}
    c_a = commit_by_apt[apts["A"].id]  # type: ignore[index]
    c_b = commit_by_apt[apts["B"].id]  # type: ignore[index]
    c_c = commit_by_apt[apts["C"].id]  # type: ignore[index]
    assert c_a.requested_amount == Decimal("300.00")
    assert c_b.requested_amount == Decimal("400.00")
    assert c_c.requested_amount == Decimal("300.00")

    # Cannot edit once issued
    with pytest.raises(AdvanceConflictError):
        svc.update_draft(admin, request_uuid=issued.request.public_uuid, title="Changed")

    # 3. Record earmarked collections: A=300, B=120+80 (partial installments=200), C=300 -> Total 800
    svc.record_collection(
        admin,
        request_uuid=issued.request.public_uuid,
        commitment_uuid=c_a.public_uuid,
        amount=Decimal("300.00"),
        payment_date=date(2026, 11, 5),
    )
    svc.record_collection(
        admin,
        request_uuid=issued.request.public_uuid,
        commitment_uuid=c_b.public_uuid,
        amount=Decimal("120.00"),
        payment_date=date(2026, 11, 6),
    )
    col_b2 = svc.record_collection(
        admin,
        request_uuid=issued.request.public_uuid,
        commitment_uuid=c_b.public_uuid,
        amount=Decimal("80.00"),
        payment_date=date(2026, 11, 8),
    )
    assert col_b2.commitment.collected_amount == Decimal("200.00")

    svc.record_collection(
        admin,
        request_uuid=issued.request.public_uuid,
        commitment_uuid=c_c.public_uuid,
        amount=Decimal("300.00"),
        payment_date=date(2026, 11, 9),
    )

    refreshed = svc.get_advance_request(admin, request_uuid=issued.request.public_uuid)
    assert refreshed.total_collected == Decimal("800.00")
    assert refreshed.total_remaining_requested == Decimal("200.00")

    # Earmarked collections MUST NOT appear as free available credit!
    for c in refreshed.commitments:
        assert f_repo.get_available_credit_balance(
            organization_id=org.id, relationship=c.relationship
        ) == Decimal("0.00")

    # 4. Actual oil purchase arrives for 950 €
    assert bld.id is not None
    oil = b_repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=org.id,
            building_id=bld.id,
            purchase_date=date(2026, 11, 20),
            billing_year=2026,
            billing_month=11,
            liters=Decimal("760.00"),
            price_per_liter=Decimal("1.2500"),
            total_cost=Decimal("950.00"),
            supplier_name="Πετρέλαια ΑΕ",
        )
    )

    # Preview settlement without writing
    preview = svc.preview_settlement(
        admin,
        request_uuid=issued.request.public_uuid,
        oil_purchase_uuid=oil.public_uuid,
        settlement_date=date(2026, 11, 20),
    )
    assert preview.actual_total_amount == Decimal("950.00")
    assert preview.total_collected == Decimal("800.00")
    assert preview.total_credits == Decimal("30.00")
    assert preview.total_receivables == Decimal("180.00")
    assert svc.get_advance_request(admin, request_uuid=issued.request.public_uuid).request.status == "issued"

    # 5. Settle once
    settled = svc.settle(
        admin,
        request_uuid=issued.request.public_uuid,
        oil_purchase_uuid=oil.public_uuid,
        settlement_date=date(2026, 11, 20),
        receivable_due_date=date(2026, 12, 5),
        notes="Εκκαθάριση παραλαβής 20/11",
    )
    assert settled.request.status == "settled"
    assert settled.request.oil_purchase_id == oil.id
    assert settled.settlement.actual_total_amount == Decimal("950.00")
    assert settled.settlement.collected_total_amount == Decimal("800.00")
    assert len(settled.created_credit_sources) == 2
    assert len(settled.created_expense_allocations) == 1

    # Verify A: 15 € free credit, B: 180 € standalone receivable, C: 15 € free credit
    assert f_repo.get_available_credit_balance(
        organization_id=org.id, relationship=c_a.relationship
    ) == Decimal("15.00")
    assert f_repo.get_available_credit_balance(
        organization_id=org.id, relationship=c_b.relationship
    ) == Decimal("0.00")
    assert f_repo.get_available_credit_balance(
        organization_id=org.id, relationship=c_c.relationship
    ) == Decimal("15.00")

    b_alloc = settled.created_expense_allocations[0]
    assert b_alloc.apartment_id == apts["B"].id
    assert b_alloc.amount_due == Decimal("180.00")
    assert b_alloc.collection_mode == "standalone"
    assert b_alloc.status == "unpaid"

    # Settlement bill created only for the 180 € remaining receivable (no double-charging of 950 €)
    assert settled.request.expense_bill_id is not None
    sbill = l_repo.get_expense_bill_by_id(settled.request.expense_bill_id, organization_id=org.id)
    assert sbill is not None
    assert sbill.origin_type == "advance_settlement"
    assert sbill.amount_base == Decimal("180.00")

    # 6. Terminal state guards: cannot re-settle, cannot collect, cannot cancel, cannot reuse same oil purchase
    with pytest.raises(AdvanceConflictError):
        svc.settle(admin, request_uuid=issued.request.public_uuid, oil_purchase_uuid=oil.public_uuid)
    with pytest.raises(AdvanceConflictError):
        svc.record_collection(
            admin,
            request_uuid=issued.request.public_uuid,
            commitment_uuid=c_b.public_uuid,
            amount=Decimal("10.00"),
            payment_date=date(2026, 11, 21),
        )
    with pytest.raises(AdvanceConflictError):
        svc.cancel(admin, request_uuid=issued.request.public_uuid, reason="Late cancel")

    second_req = svc.create_draft(
        admin,
        building_uuid=bld.public_uuid,
        title="Δεύτερη Προκαταβολή",
        total_requested=Decimal("500.00"),
        allocation_profile_uuid=profile.public_uuid,
    )
    second_req = svc.issue(admin, request_uuid=second_req.request.public_uuid)
    with pytest.raises(AdvanceConflictError, match="already linked"):
        svc.settle(admin, request_uuid=second_req.request.public_uuid, oil_purchase_uuid=oil.public_uuid)


# ---------------------------------------------------------------------------
# 4. Cancellation, Standalone Bill Guards, Idempotency & RBAC
# ---------------------------------------------------------------------------


def test_advance_cancellation_releases_collected_funds_and_blocks_further_ops(db_session: Session) -> None:
    env = _make_env(db_session)
    svc: AdvanceService = env["svc"]  # type: ignore[assignment]
    f_repo: SQLAlchemyFinanceRepository = env["f_repo"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    profile: AllocationProfileRecord = env["profile"]  # type: ignore[assignment]
    admin: ActorContext = env["admin"]  # type: ignore[assignment]
    apts: dict[str, ApartmentRecord] = env["apts"]  # type: ignore[assignment]

    # Draft cancellation (no collections)
    draft_only = svc.create_draft(
        admin,
        building_uuid=bld.public_uuid,
        title="Ακυρωμένο Πρόχειρο",
        total_requested=Decimal("500.00"),
        purpose_type="repair",
    )
    cancelled_draft = svc.cancel(admin, request_uuid=draft_only.request.public_uuid, reason="Αλλαγή σχεδίου")
    assert cancelled_draft.request.status == "cancelled"
    assert cancelled_draft.released_credit_sources == ()

    # Issued cancellation with partial collection -> releases collected amount as free credit
    req = svc.create_draft(
        admin,
        building_uuid=bld.public_uuid,
        title="Προκαταβολή Επισκευής",
        total_requested=Decimal("1000.00"),
        purpose_type="repair",
        allocation_profile_uuid=profile.public_uuid,
    )
    req = svc.issue(admin, request_uuid=req.request.public_uuid, issue_date=date(2026, 11, 1))
    commit_by_apt = {c.relationship.apartment_id: c for c in req.commitments}
    c_a = commit_by_apt[apts["A"].id]  # type: ignore[index]
    c_b = commit_by_apt[apts["B"].id]  # type: ignore[index]

    svc.record_collection(
        admin,
        request_uuid=req.request.public_uuid,
        commitment_uuid=c_a.public_uuid,
        amount=Decimal("150.00"),
        payment_date=date(2026, 11, 5),
    )

    cancelled = svc.cancel(
        admin,
        request_uuid=req.request.public_uuid,
        reason="Ματαίωση εργασιών",
        cancel_date=date(2026, 11, 10),
    )
    assert cancelled.request.status == "cancelled"
    assert len(cancelled.released_credit_sources) == 1
    assert cancelled.released_credit_sources[0].original_amount == Decimal("150.00")
    assert req.request.public_uuid in (cancelled.released_credit_sources[0].notes or "")

    assert f_repo.get_available_credit_balance(
        organization_id=org.id, relationship=c_a.relationship
    ) == Decimal("150.00")
    assert f_repo.get_available_credit_balance(
        organization_id=org.id, relationship=c_b.relationship
    ) == Decimal("0.00")

    with pytest.raises(AdvanceConflictError):
        svc.cancel(admin, request_uuid=req.request.public_uuid, reason="Again")
    with pytest.raises(AdvanceConflictError):
        svc.record_collection(
            admin,
            request_uuid=req.request.public_uuid,
            commitment_uuid=c_b.public_uuid,
            amount=Decimal("50.00"),
            payment_date=date(2026, 11, 11),
        )


def test_advance_settlement_rejects_common_charges_or_preallocated_bill(db_session: Session) -> None:
    env = _make_env(db_session)
    svc: AdvanceService = env["svc"]  # type: ignore[assignment]
    l_repo: SQLAlchemyLedgerRepository = env["l_repo"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    profile: AllocationProfileRecord = env["profile"]  # type: ignore[assignment]
    admin: ActorContext = env["admin"]  # type: ignore[assignment]
    apts: dict[str, ApartmentRecord] = env["apts"]  # type: ignore[assignment]
    leases: dict[str, LeaseRecord] = env["leases"]  # type: ignore[assignment]
    payers: dict[str, LeasePayerRecord] = env["payers"]  # type: ignore[assignment]

    req = svc.create_draft(
        admin,
        building_uuid=bld.public_uuid,
        title="Προκαταβολή Εξοπλισμού",
        total_requested=Decimal("1000.00"),
        purpose_type="equipment",
        allocation_profile_uuid=profile.public_uuid,
    )
    req = svc.issue(admin, request_uuid=req.request.public_uuid, issue_date=date(2026, 11, 1))

    assert bld.id is not None
    cc_bill = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org.id,
            building_id=bld.id,
            title="Μηνιαία Δαπάνη",
            billing_year=2026,
            billing_month=11,
            amount_base=Decimal("950.00"),
            collection_mode="common_charges",
            status="issued",
            issued_at=FIXED_NOW,
        )
    )
    with pytest.raises(AdvanceValidationError, match="standalone"):
        svc.settle(admin, request_uuid=req.request.public_uuid, expense_bill_uuid=cc_bill.public_uuid)

    prealloc_bill = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org.id,
            building_id=bld.id,
            title="Ήδη επιμερισμένη δαπάνη",
            billing_year=2026,
            billing_month=11,
            amount_base=Decimal("950.00"),
            collection_mode="standalone",
            status="issued",
            issued_at=FIXED_NOW,
        )
    )
    assert prealloc_bill.id is not None
    l_repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=org.id,
            building_id=bld.id,
            expense_bill_id=prealloc_bill.id,
            apartment_id=apts["A"].id,  # type: ignore[arg-type]
            lease_id=leases["A"].id,
            lease_payer_id=payers["A"].id,
            payer_responsibility="tenant",
            amount_due=Decimal("950.00"),
            collection_mode="standalone",
        )
    )
    with pytest.raises(AdvanceConflictError, match="double-charge"):
        svc.settle(admin, request_uuid=req.request.public_uuid, expense_bill_uuid=prealloc_bill.public_uuid)

    # Clean standalone bill with no existing allocations succeeds without double-charging
    clean_bill = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org.id,
            building_id=bld.id,
            title="Αγορά εξοπλισμού",
            billing_year=2026,
            billing_month=11,
            amount_base=Decimal("1000.00"),
            collection_mode="standalone",
            status="issued",
            issued_at=FIXED_NOW,
        )
    )
    commit_by_apt = {c.relationship.apartment_id: c for c in req.commitments}
    svc.record_collection(
        admin,
        request_uuid=req.request.public_uuid,
        commitment_uuid=commit_by_apt[apts["A"].id].public_uuid,  # type: ignore[index]
        amount=Decimal("300.00"),
        payment_date=date(2026, 11, 5),
    )
    settled = svc.settle(
        admin,
        request_uuid=req.request.public_uuid,
        expense_bill_uuid=clean_bill.public_uuid,
        settlement_date=date(2026, 11, 20),
    )
    assert settled.request.status == "settled"
    assert settled.request.expense_bill_id == clean_bill.id
    assert settled.request.oil_purchase_id is None
    # A paid 300 == 300 exact, B owes 400, C owes 300 (total receivables = 700, never 1000)
    assert settled.plan.total_credits == Decimal("0.00")
    assert settled.plan.total_receivables == Decimal("700.00")
    assert len(settled.created_expense_allocations) == 2


def test_advance_idempotency_and_rbac_zero_enumeration(db_session: Session) -> None:
    env = _make_env(db_session)
    svc: AdvanceService = env["svc"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    profile: AllocationProfileRecord = env["profile"]  # type: ignore[assignment]
    admin: ActorContext = env["admin"]  # type: ignore[assignment]
    readonly: ActorContext = env["readonly"]  # type: ignore[assignment]
    other_admin: ActorContext = env["other_admin"]  # type: ignore[assignment]
    owner: ActorContext = env["owner"]  # type: ignore[assignment]
    tenant: ActorContext = env["tenant"]  # type: ignore[assignment]

    # Draft idempotency replay & conflict
    v1 = svc.create_draft(
        admin,
        building_uuid=bld.public_uuid,
        title="Idempotent Advance",
        total_requested=Decimal("500.00"),
        allocation_profile_uuid=profile.public_uuid,
        idempotency_key="adv-draft-1",
    )
    v2 = svc.create_draft(
        admin,
        building_uuid=bld.public_uuid,
        title="Idempotent Advance",
        total_requested=Decimal("500.00"),
        allocation_profile_uuid=profile.public_uuid,
        idempotency_key="adv-draft-1",
    )
    assert v1.request.public_uuid == v2.request.public_uuid
    with pytest.raises(AdvanceConflictError):
        svc.create_draft(
            admin,
            building_uuid=bld.public_uuid,
            title="Different Title",
            total_requested=Decimal("500.00"),
            allocation_profile_uuid=profile.public_uuid,
            idempotency_key="adv-draft-1",
        )

    issued = svc.issue(admin, request_uuid=v1.request.public_uuid, issue_date=date(2026, 11, 1))
    c0 = issued.commitments[0]

    # Collection idempotency replay & conflict
    r1 = svc.record_collection(
        admin,
        request_uuid=issued.request.public_uuid,
        commitment_uuid=c0.public_uuid,
        amount=Decimal("100.00"),
        payment_date=date(2026, 11, 5),
        idempotency_key="adv-col-1",
    )
    r2 = svc.record_collection(
        admin,
        request_uuid=issued.request.public_uuid,
        commitment_uuid=c0.public_uuid,
        amount=Decimal("100.00"),
        payment_date=date(2026, 11, 5),
        idempotency_key="adv-col-1",
    )
    assert r1.payment.public_uuid == r2.payment.public_uuid
    assert r2.commitment.collected_amount == Decimal("100.00")
    with pytest.raises(AdvanceConflictError):
        svc.record_collection(
            admin,
            request_uuid=issued.request.public_uuid,
            commitment_uuid=c0.public_uuid,
            amount=Decimal("120.00"),
            payment_date=date(2026, 11, 5),
            idempotency_key="adv-col-1",
        )

    # Read-only admin can read but cannot write
    assert svc.get_advance_request(readonly, request_uuid=issued.request.public_uuid).request.public_uuid == issued.request.public_uuid
    with pytest.raises(SiloAccessDeniedError):
        svc.cancel(readonly, request_uuid=issued.request.public_uuid, reason="Denied")

    # Other building admin, owner, and tenant get Zero Enumeration 404
    for unauthorized in (other_admin, owner, tenant):
        with pytest.raises(SiloAccessDeniedError):
            svc.get_advance_request(unauthorized, request_uuid=issued.request.public_uuid)
        with pytest.raises(SiloAccessDeniedError):
            svc.create_draft(
                unauthorized,
                building_uuid=bld.public_uuid,
                title="Unauthorized",
                total_requested=Decimal("100.00"),
            )
