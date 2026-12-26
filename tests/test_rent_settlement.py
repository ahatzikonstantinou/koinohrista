from __future__ import annotations

import struct
import zoneinfo
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.countries import CountryRegistry
from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeaseRecord,
    OilTankBalanceRecord,
    OilTankSettlementPayerRecord,
    OilTankSettlementRecord,
    ReserveFundEntryRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamMagicLinkRecord, IamUserRecord, IamUserRoleRecord
from app.domain.ledger import (
    AdvanceCommitmentRecord,
    AdvanceRequestRecord,
    CreditSourceRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    FinancialRelationshipKey,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.domain.rent import DepositMovementRecord, RentChargeRecord, RentChargePayerRecord
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters import LeasesPresenter
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository, SQLAlchemyLedgerRepository
from app.repositories.finance_repo import SQLAlchemyFinanceRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository
from app.services._lease_helpers import LeaseConflictError, LeaseValidationError
from app.services.lease_service import LeaseService
from app.services.rent_billing_service import RentBillingService
from app.services.rent_settlement_service import RentSettlementService, SettlementDeduction

START = date(2026, 12, 1)
END = date(2026, 12, 10)
NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)
ZONE = "Test/Settlement"


@pytest.fixture(scope="module", autouse=True)
def property_zone(tmp_path_factory):
    root = tmp_path_factory.mktemp("settlement_zones")
    path = root / ZONE
    path.parent.mkdir()
    path.write_bytes(
        struct.pack(">4sc15x6I", b"TZif", b"\0", 0, 0, 0, 0, 1, 4)
        + struct.pack(">lBB4s", 0, 0, 0, b"UTC\0")
    )
    previous = zoneinfo.TZPATH
    zoneinfo.reset_tzpath([str(root), *previous])
    try:
        yield
    finally:
        zoneinfo.ZoneInfo.clear_cache(only_keys=[ZONE])
        zoneinfo.reset_tzpath(previous)


@dataclass(frozen=True)
class Rental:
    lease: LeaseRecord
    charge: RentChargeRecord
    shares: list[RentChargePayerRecord]
    actor: ActorContext
    user_id: int
    building_id: int
    rent: SQLAlchemyRentRepository
    iam: SQLAlchemyIAMRepository
    buildings: SQLAlchemyBuildingRepository
    ledger: SQLAlchemyLedgerRepository
    service: RentSettlementService

    def deposit(self, amount: str, kind: str = "receipt"):
        return self.rent.create_deposit_movement(DepositMovementRecord(
            organization_id=self.lease.organization_id, lease_id=self.lease.id, movement_type=kind,
            amount=Decimal(amount), currency=self.lease.currency, reason="Confirmed test movement",
            effective_at=NOW, actor_user_id=self.user_id,
        ))

    def rent_deduction(self, amount: str, share: int = 0):
        return SettlementDeduction("unpaid_rent", "Agreed rent offset", Decimal(amount), self.shares[share].public_uuid)

    def preview(self, **kwargs):
        return self.service.preview(self.actor, self.lease.public_uuid, termination_date=END, **kwargs)

    def confirm(self, preview, **kwargs):
        return self.service.confirm(
            self.actor, self.lease.public_uuid, termination_date=END, preview_fingerprint=preview.fingerprint, **kwargs,
        )

    def settlements(self):
        return self.rent.list_settlements_by_charge_ids([self.charge.id], organization_id=self.lease.organization_id)

    def movements(self):
        return self.rent.list_deposit_movements(organization_id=self.lease.organization_id, lease_id=self.lease.id)

    def audit(self, action):
        return self.iam.list_audit_logs(
            self.lease.organization_id, entity_type="lease", entity_uuid=self.lease.public_uuid, action=action,
        )


@pytest.fixture
def rental(db_session, default_org):
    org = default_org.id
    iam = SQLAlchemyIAMRepository(db_session)
    buildings = SQLAlchemyBuildingRepository(db_session)
    ledger = SQLAlchemyLedgerRepository(db_session)
    rent = SQLAlchemyRentRepository(db_session)
    user = iam.create_user(IamUserRecord(email="settlement@example.test"))
    iam.grant_user_role(IamUserRoleRecord(
        organization_id=org, user_id=user.id, scope_type="organization", role="building_admin",
    ))
    actor = ActorContext(user_uuid=user.public_uuid, organization_uuid=default_org.public_uuid, active_role="org_admin")
    building = buildings.create_building(BuildingRecord(organization_id=org, name="Building", time_zone=ZONE))
    apt = buildings.create_apartment(ApartmentRecord(organization_id=org, building_id=building.id, name="Unit"))
    buildings.create_unit_owner(UnitOwnerRecord(
        organization_id=org, apartment_id=apt.id, owner_name="Owner", user_id=user.id,
    ))
    leases = LeaseService(building_repo=buildings, iam_repo=iam, rent_repo=rent, now_fn=lambda: NOW)
    lease = leases.create_lease(
        actor, apartment_uuid=apt.public_uuid, start_date=START, coverage_from=START, monthly_rent=620,
        deposit_amount=600, payers=[
            {"full_name": "Primary", "split_value": 60},
            {"full_name": "Roommate", "payer_role": "roommate", "split_value": 40},
        ],
    ).lease
    config = CountryRegistry.resolve("GR", contract_category="residential", reference_date=START)
    charge, = RentBillingService(rent, buildings).generate_missing(org, lease.public_uuid, config=config, now=NOW).created
    shares = sorted(rent.list_charge_payers(charge.id, organization_id=org), key=lambda row: -row.amount_responsible)
    db_session.commit()
    return Rental(
        lease, charge, shares, actor, user.id, building.id, rent, iam, buildings, ledger,
        RentSettlementService(leases, ledger),
    )


def _allocate_payment(rental, status, amount, share):
    org = rental.lease.organization_id
    payment = rental.ledger.create_payment(PaymentRecord(
        organization_id=org, building_id=rental.building_id, apartment_id=rental.lease.apartment_id,
        payment_date=END, amount_base=Decimal(amount), payment_domain="rent", lease_id=rental.lease.id,
        lease_payer_id=share.payer_id, verification_status=status,
    ))
    rental.ledger.create_payment_allocation(PaymentAllocationRecord(
        organization_id=org, payment_id=payment.id, allocated_amount=Decimal(amount), payment_domain="rent",
        target_type="rent", rent_charge_payer_id=share.id,
    ))


def test_preview_is_read_only_and_confirm_is_replayable(db_session, db_engine, rental):
    receipt = rental.deposit("600.00")
    lease = rental.lease
    link = rental.iam.create_magic_link(IamMagicLinkRecord(
        token_hash="e" * 64, organization_id=lease.organization_id, scope_type="lease", scope_id=lease.id,
        expires_at=NOW + timedelta(days=1),
    ))
    db_session.commit()
    deductions = (
        rental.rent_deduction("120"), rental.rent_deduction("80", share=1),
        SettlementDeduction("damages", "Agreed repair", Decimal(50)),
    )
    writes = []

    def observe_writes(conn, cursor, statement, params, context, executemany):
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            writes.append(statement)

    event.listen(db_engine, "before_cursor_execute", observe_writes)
    try:
        preview = rental.preview(deductions=deductions, allow_rent_offset=True)
    finally:
        event.remove(db_engine, "before_cursor_execute", observe_writes)
    assert writes == []
    assert preview.principal_amount == 600
    assert preview.refund_to_tenant == 350
    assert preview.additional_owed_by_tenant == 0
    assert sorted(row.outstanding_amount for row in preview.rent_balances) == [80, 120]
    assert sorted(row.amount for row in preview.lease_change.corrections) == [168, 252]
    assert rental.settlements() == []
    assert rental.movements() == [receipt]

    result = rental.confirm(preview, deductions=deductions, allow_rent_offset=True)
    db_session.commit()
    assert result.lease_view.status == "terminated"
    assert result.lease_view.lease.end_date == END
    assert result.refund_to_tenant == 350
    terms = rental.rent.list_rent_terms(lease.organization_id, lease_id=lease.id)
    assert terms[0].valid_to == terms[0].coverage_to == END + timedelta(days=1)
    assert rental.iam.get_magic_link_by_uuid(link.public_uuid, organization_id=lease.organization_id).revoked_at == NOW
    assert len(rental.audit("lease.terminate")) == 1
    assert len(rental.audit("magic_links.auto_revoked_on_lease_termination")) == 1
    offsets = {row.id: row for row in rental.settlements() if row.settlement_type == "deposit_offset"}
    assert {row.public_uuid for row in offsets.values()} == set(result.settlement_uuids)
    assert sorted(row.amount for row in offsets.values()) == [80, 120]
    debits = [row for row in rental.movements() if row.movement_type != "receipt"]
    assert {row.public_uuid for row in debits} == set(result.deposit_movement_uuids)
    for debit in debits:
        if debit.movement_type == "deduction":
            assert debit.amount == 50
        else:
            offset = offsets[debit.rent_settlement_id]
            assert (debit.amount, debit.rent_charge_payer_id) == (offset.amount, offset.rent_charge_payer_id)
    assert rental.rent.get_confirmed_deposit_balance(organization_id=lease.organization_id, lease_id=lease.id) == 350

    with Session(db_engine, expire_on_commit=False) as fresh:
        leases = LeaseService(
            building_repo=SQLAlchemyBuildingRepository(fresh), iam_repo=SQLAlchemyIAMRepository(fresh),
            rent_repo=SQLAlchemyRentRepository(fresh), now_fn=lambda: NOW,
        )
        service = RentSettlementService(leases, SQLAlchemyLedgerRepository(fresh))
        params = dict(
            termination_date=END, preview_fingerprint=preview.fingerprint, deductions=deductions, allow_rent_offset=True,
        )
        assert service.confirm(rental.actor, lease.public_uuid, **params) == result
        with pytest.raises(LeaseConflictError, match="terminated"):
            service.confirm(rental.actor, lease.public_uuid, **{**params, "notes": "Changed"})
        fresh.commit()
    assert len(rental.settlements()) == 4
    assert len(rental.movements()) == 4
    assert len(rental.audit("rent_settlement.confirmed")) == 1


def test_verified_payments_and_signed_corrections_change_the_reviewed_claim(db_session, rental):
    rental.deposit("60")
    _allocate_payment(rental, "verified", "50", rental.shares[0])
    _allocate_payment(rental, "pending_review", "30", rental.shares[1])
    db_session.commit()
    options = dict(deductions=(rental.rent_deduction("70"),), allow_rent_offset=True)
    preview = rental.preview(**options)
    balances = {row.charge_payer_uuid: row for row in preview.rent_balances}
    primary = balances[rental.shares[0].public_uuid]
    roommate = balances[rental.shares[1].public_uuid]
    assert (primary.outstanding_amount, primary.applied_offset, primary.remaining_due) == (70, 60, 10)
    assert (roommate.outstanding_amount, roommate.remaining_due) == (80, 80)

    _allocate_payment(rental, "verified", "10", rental.shares[0])
    db_session.commit()
    with pytest.raises(LeaseConflictError, match="Review and confirm"):
        rental.confirm(preview, **options)
    assert not rental.settlements()
    assert len(rental.movements()) == 1
    assert rental.buildings.get_lease_by_uuid(
        rental.lease.public_uuid, organization_id=rental.lease.organization_id,
    ).is_active
    options["deductions"] = (rental.rent_deduction("60"),)
    revised = rental.preview(**options)
    assert revised.additional_owed_by_tenant == 80
    rental.confirm(revised, **options)
    assert [row.amount for row in rental.settlements() if row.settlement_type == "deposit_offset"] == [60]


def test_without_explicit_offset_approval_rent_remains_open(db_session, rental):
    rental.deposit("600")
    rental.deposit("1.23", "interest")
    rental.deposit("5", "refund")
    db_session.commit()
    deductions = (rental.rent_deduction("120"), SettlementDeduction("damages", "Repair", Decimal(50)))
    preview = rental.preview(deductions=deductions)
    assert preview.accrued_interest == Decimal("1.23")
    assert preview.available_deposit == Decimal("596.23")
    assert preview.refund_to_tenant == Decimal("546.23")
    assert preview.additional_owed_by_tenant == 200
    result = rental.confirm(preview, deductions=deductions)
    assert result.settlement_uuids == ()
    assert [row.movement_type for row in rental.movements()] == ["receipt", "interest", "refund", "deduction"]


def test_contractual_deposit_alone_cannot_cover_rent_and_target_must_be_scoped(rental):
    options = dict(deductions=(rental.rent_deduction("120"),), allow_rent_offset=True)
    preview = rental.preview(**options)
    assert preview.principal_amount == preview.available_deposit == preview.refund_to_tenant == 0
    assert preview.additional_owed_by_tenant == 200
    assert not preview.applied_items
    with pytest.raises(LeaseValidationError, match="eligible outstanding rent payer share"):
        rental.preview(deductions=(SettlementDeduction(
            "unpaid_rent", "Wrong share", Decimal(1), "00000000-0000-0000-0000-000000000001",
        ),), allow_rent_offset=True)


def test_deposit_change_invalidates_preview_and_termination_closes_future_coverage(db_session, rental):
    lease = rental.lease
    org = lease.organization_id
    future = date(2027, 1, 1)
    rental.service._leases.update_lease(rental.actor, lease.public_uuid, effective_from=future, monthly_rent=750)
    db_session.commit()
    _, term = rental.rent.list_rent_terms(org, lease_id=lease.id)
    assert term.coverage_from == future
    preview = rental.preview()
    rental.deposit("600")
    db_session.commit()
    with pytest.raises(LeaseConflictError, match="Review and confirm"):
        rental.confirm(preview)

    refreshed = rental.preview()
    assert refreshed.refund_to_tenant == 600
    rental.confirm(refreshed)
    current, preserved = rental.rent.list_rent_terms(org, lease_id=lease.id)
    assert current.coverage_to == END + timedelta(days=1)
    assert (preserved.public_uuid, preserved.valid_from, preserved.monthly_amount) == (term.public_uuid, future, 750)
    assert (preserved.coverage_from, preserved.coverage_to) == (None, None)


def test_failed_confirmation_rolls_back_corrections_debits_coverage_and_link_revocation(db_session, rental, monkeypatch):
    lease = rental.lease
    org = lease.organization_id
    receipt = rental.deposit("600")
    link = rental.iam.create_magic_link(IamMagicLinkRecord(
        token_hash="d" * 64, organization_id=org, scope_type="lease", scope_id=lease.id,
        expires_at=NOW + timedelta(days=1),
    ))
    db_session.commit()
    terms_before = rental.rent.list_rent_terms(org, lease_id=lease.id)
    payers_before = rental.buildings.list_lease_payers(lease.id, organization_id=org, active_only=False)
    options = dict(deductions=(rental.rent_deduction("120"), rental.rent_deduction("80", share=1)), allow_rent_offset=True)
    preview = rental.preview(**options)
    save = rental.rent.create_deposit_offset

    def fail_second_offset(settlement, **kwargs):
        if settlement.amount == 80:
            raise RuntimeError("offset failed")
        return save(settlement, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(rental.rent, "create_deposit_offset", fail_second_offset)
        with pytest.raises(RuntimeError, match="offset failed"):
            rental.confirm(preview, **options)
    db_session.commit()
    assert rental.buildings.get_lease_by_uuid(lease.public_uuid, organization_id=org) == lease
    assert rental.rent.list_rent_terms(org, lease_id=lease.id) == terms_before
    assert rental.buildings.list_lease_payers(lease.id, organization_id=org, active_only=False) == payers_before
    assert rental.iam.get_magic_link_by_uuid(link.public_uuid, organization_id=org).revoked_at is None
    assert rental.movements() == [receipt]
    assert not rental.settlements()
    assert not rental.audit("lease.terminate")
    assert not rental.audit("magic_links.auto_revoked_on_lease_termination")
    assert not rental.audit("rent_settlement.confirmed")
    assert len(rental.confirm(preview, **options).settlement_uuids) == 2


def test_confirmation_rechecks_write_permission(db_session, rental):
    preview = rental.preview()
    user = rental.iam.create_user(IamUserRecord(email="readonly@example.test"))
    rental.iam.grant_user_role(IamUserRoleRecord(
        organization_id=rental.lease.organization_id, user_id=user.id, scope_type="organization",
        role="building_admin", is_read_only=True,
    ))
    db_session.commit()
    reader = rental.actor.model_copy(update={"user_uuid": user.public_uuid})
    with pytest.raises(SiloAccessDeniedError):
        rental.service.preview(reader, rental.lease.public_uuid, termination_date=END)
    db_session.rollback()
    with pytest.raises(SiloAccessDeniedError):
        rental.service.confirm(reader, rental.lease.public_uuid, termination_date=END, preview_fingerprint=preview.fingerprint)
    assert not rental.audit("lease.terminate")


def test_preview_and_confirm_project_open_oil_and_move_out_without_mixing_reserve_with_deposit(
    db_session, db_engine, rental,
):
    lease = rental.lease
    org = lease.organization_id
    rental.deposit("600.00")
    payers = sorted(
        rental.buildings.list_lease_payers(lease.id, organization_id=org, active_only=False),
        key=lambda p: -p.split_value,
    )
    primary_payer, roommate_payer = payers[0], payers[1]

    # 1. Oil Move-In expense (100 EUR -> 60 / 40, both unpaid)
    move_in_bill = rental.ledger.create_expense_bill(ExpenseBillRecord(
        organization_id=org, building_id=rental.building_id, apartment_id=lease.apartment_id,
        lease_id=lease.id, title="Heating oil Move-In (2026-12-01)",
        payer_responsibility="tenant", collection_mode="standalone", status="issued",
        issued_at=NOW, silo="building", beneficiary_type="building",
        billing_year=2026, billing_month=12, bill_date=START, due_date=date(2026, 12, 5),
        amount_base=Decimal("100.00"), origin_type="oil_move_in", entry_direction="charge",
    ))
    ea_mi_1 = rental.ledger.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org, building_id=rental.building_id, expense_bill_id=move_in_bill.id,
        apartment_id=lease.apartment_id, lease_id=lease.id, lease_payer_id=primary_payer.id,
        payer_responsibility="tenant", collection_mode="standalone",
        beneficiary_type="building",
        payer_name=primary_payer.payer_name, share_pct=Decimal("60.0000"),
        currency="EUR", amount_due=Decimal("60.00"), due_date=date(2026, 12, 5),
    ))
    ea_mi_2 = rental.ledger.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org, building_id=rental.building_id, expense_bill_id=move_in_bill.id,
        apartment_id=lease.apartment_id, lease_id=lease.id, lease_payer_id=roommate_payer.id,
        payer_responsibility="tenant", collection_mode="standalone",
        beneficiary_type="building",
        payer_name=roommate_payer.payer_name, share_pct=Decimal("40.0000"),
        currency="EUR", amount_due=Decimal("40.00"), due_date=date(2026, 12, 5),
    ))

    # 2. Oil purchase expense (50 EUR -> 30 / 20; Primary pays 30 via verified payment, Roommate unpaid)
    purchase_bill = rental.ledger.create_expense_bill(ExpenseBillRecord(
        organization_id=org, building_id=rental.building_id, apartment_id=lease.apartment_id,
        lease_id=lease.id, title="Oil Purchase Dec",
        payer_responsibility="tenant", collection_mode="standalone", status="issued",
        issued_at=NOW, silo="building", beneficiary_type="building",
        billing_year=2026, billing_month=12, bill_date=date(2026, 12, 3), due_date=date(2026, 12, 8),
        amount_base=Decimal("50.00"), origin_type="oil_purchase", entry_direction="charge",
    ))
    ea_pur_1 = rental.ledger.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org, building_id=rental.building_id, expense_bill_id=purchase_bill.id,
        apartment_id=lease.apartment_id, lease_id=lease.id, lease_payer_id=primary_payer.id,
        payer_responsibility="tenant", collection_mode="standalone",
        beneficiary_type="building",
        payer_name=primary_payer.payer_name, share_pct=Decimal("60.0000"),
        currency="EUR", amount_due=Decimal("30.00"), amount_paid=Decimal("30.00"), status="paid",
        due_date=date(2026, 12, 8),
    ))
    ea_pur_2 = rental.ledger.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org, building_id=rental.building_id, expense_bill_id=purchase_bill.id,
        apartment_id=lease.apartment_id, lease_id=lease.id, lease_payer_id=roommate_payer.id,
        payer_responsibility="tenant", collection_mode="standalone",
        beneficiary_type="building",
        payer_name=roommate_payer.payer_name, share_pct=Decimal("40.0000"),
        currency="EUR", amount_due=Decimal("20.00"), due_date=date(2026, 12, 8),
    ))
    oil_pmt = rental.ledger.create_payment(PaymentRecord(
        organization_id=org, building_id=rental.building_id, apartment_id=lease.apartment_id,
        payment_date=date(2026, 12, 4), amount_base=Decimal("30.00"), payment_domain="private_bill",
        lease_id=lease.id, lease_payer_id=primary_payer.id, verification_status="verified",
    ))
    rental.ledger.create_payment_allocation(PaymentAllocationRecord(
        organization_id=org, payment_id=oil_pmt.id, allocated_amount=Decimal("30.00"),
        payment_domain="private_bill", target_type="specific_bill",
        expense_bill_id=purchase_bill.id, expense_allocation_id=ea_pur_1.id, lease_payer_id=primary_payer.id,
    ))

    # 3. Recorded Move-Out oil settlement & Reserve Fund entries (must stay strictly separate from deposit)
    mo_bal = rental.buildings.record_oil_tank_balance(OilTankBalanceRecord(
        organization_id=org, building_id=rental.building_id, measured_at=NOW,
        liters=Decimal("400.00"), unit_price=Decimal("1.2000"), estimated_value=Decimal("480.00"),
        measurement_type="move_out", apartment_id=lease.apartment_id, lease_id=lease.id,
    ))
    mo_bill = rental.ledger.create_expense_bill(ExpenseBillRecord(
        organization_id=org, building_id=rental.building_id, apartment_id=lease.apartment_id,
        lease_id=lease.id, title="Heating oil Move-Out (2026-12-10)",
        payer_responsibility="tenant", collection_mode="standalone", status="issued",
        issued_at=NOW, silo="building", beneficiary_type="building",
        billing_year=2026, billing_month=12, bill_date=END,
        amount_base=Decimal("60.00"), origin_type="oil_move_out", entry_direction="refund",
    ))
    mo_settlement = rental.buildings.create_oil_tank_settlement(OilTankSettlementRecord(
        organization_id=org, building_id=rental.building_id, apartment_id=lease.apartment_id,
        lease_id=lease.id, oil_tank_balance_id=mo_bal.id, expense_bill_id=mo_bill.id,
        settlement_type="move_out", settlement_date=END, currency="EUR",
        valuation_method="fifo_layers", remaining_liters=Decimal("400.00"),
        effective_unit_price=Decimal("1.2000"), tank_total_value=Decimal("480.00"),
        share_pct=Decimal("16.6667"), gross_amount=Decimal("80.00"),
        offset_amount=Decimal("20.00"), net_amount=Decimal("60.00"), status="confirmed",
        payers=(
            OilTankSettlementPayerRecord(
                organization_id=org, settlement_id=0, lease_payer_id=primary_payer.id,
                payer_name=primary_payer.payer_name, split_pct=Decimal("60.0000"),
                gross_amount=Decimal("48.00"), offset_amount=Decimal("0.00"), net_amount=Decimal("48.00"),
            ),
            OilTankSettlementPayerRecord(
                organization_id=org, settlement_id=0, lease_payer_id=roommate_payer.id,
                payer_name=roommate_payer.payer_name, split_pct=Decimal("40.0000"),
                gross_amount=Decimal("32.00"), offset_amount=Decimal("20.00"), net_amount=Decimal("12.00"),
            ),
        ),
    ))
    rental.buildings.create_reserve_fund_entry(ReserveFundEntryRecord(
        organization_id=org, building_id=rental.building_id, apartment_id=lease.apartment_id,
        lease_id=lease.id, oil_tank_settlement_id=mo_settlement.id, entry_date=END,
        entry_type="withdrawal", party_type="tenant", source_type="oil_move_out",
        currency="EUR", amount=Decimal("60.00"), description="Move-out oil refund",
    ))
    rental.buildings.create_reserve_fund_entry(ReserveFundEntryRecord(
        organization_id=org, building_id=rental.building_id, entry_date=START,
        entry_type="contribution", party_type="building", source_type="manual",
        currency="EUR", amount=Decimal("500.00"), description="Building reserve balance",
    ))
    db_session.commit()
    reserve_before = rental.buildings.list_reserve_fund_entries(organization_id=org, building_id=rental.building_id)

    writes = []

    def observe_writes(conn, cursor, statement, params, context, executemany):
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            writes.append(statement)

    event.listen(db_engine, "before_cursor_execute", observe_writes)
    try:
        preview = rental.preview()
    finally:
        event.remove(db_engine, "before_cursor_execute", observe_writes)
    assert writes == []

    # Deposit/rent side remains completely isolated from Reserve Fund and Move-Out oil refund
    assert preview.principal_amount == Decimal("600.00")
    assert preview.available_deposit == Decimal("600.00")
    assert preview.refund_to_tenant == Decimal("600.00")
    assert preview.additional_owed_by_tenant == Decimal("200.00")

    # Open oil/Move-In allocations projected per lease_payer_uuid (excluding paid Primary oil_purchase & refund Move-Out)
    assert len(preview.open_oil_expenses) == 3
    by_ea_uuid = {row.expense_allocation_uuid: row for row in preview.open_oil_expenses}
    assert set(by_ea_uuid) == {ea_mi_1.public_uuid, ea_mi_2.public_uuid, ea_pur_2.public_uuid}
    assert by_ea_uuid[ea_mi_1.public_uuid].lease_payer_uuid == primary_payer.public_uuid
    assert by_ea_uuid[ea_mi_1.public_uuid].outstanding_amount == Decimal("60.00")
    assert by_ea_uuid[ea_mi_2.public_uuid].lease_payer_uuid == roommate_payer.public_uuid
    assert by_ea_uuid[ea_mi_2.public_uuid].outstanding_amount == Decimal("40.00")
    assert by_ea_uuid[ea_pur_2.public_uuid].lease_payer_uuid == roommate_payer.public_uuid
    assert by_ea_uuid[ea_pur_2.public_uuid].outstanding_amount == Decimal("20.00")

    # Move-Out oil settlement projected cleanly with per-payer breakdown
    assert preview.oil_move_out is not None
    assert preview.oil_move_out.settlement_uuid == mo_settlement.public_uuid
    assert preview.oil_move_out.expense_bill_uuid == mo_bill.public_uuid
    assert (preview.oil_move_out.gross_amount, preview.oil_move_out.offset_amount, preview.oil_move_out.net_amount) == (
        Decimal("80.00"), Decimal("20.00"), Decimal("60.00"),
    )
    assert {p.lease_payer_uuid: p.net_amount for p in preview.oil_move_out.payers} == {
        primary_payer.public_uuid: Decimal("48.00"),
        roommate_payer.public_uuid: Decimal("12.00"),
    }

    # Changing an oil allocation invalidates the stale preview
    rental.ledger.update_expense_allocation_settlement(
        ea_pur_2.public_uuid, amount_paid=Decimal("20.00"), status="paid", organization_id=org,
    )
    db_session.commit()
    with pytest.raises(LeaseConflictError, match="Review and confirm"):
        rental.confirm(preview)

    refreshed = rental.preview()
    assert len(refreshed.open_oil_expenses) == 2
    confirmed = rental.confirm(refreshed)
    db_session.commit()
    assert confirmed.refund_to_tenant == Decimal("600.00")
    assert confirmed.open_oil_expenses == refreshed.open_oil_expenses
    assert confirmed.oil_move_out == refreshed.oil_move_out
    assert rental.buildings.list_reserve_fund_entries(organization_id=org, building_id=rental.building_id) == reserve_before

    # Replay remains identical even if oil bill is later settled
    rental.ledger.update_expense_allocation_settlement(
        ea_mi_1.public_uuid, amount_paid=Decimal("60.00"), status="paid", organization_id=org,
    )
    db_session.commit()
    assert rental.confirm(refreshed) == confirmed


def test_building_admin_without_ownership_silo_denied_rent_settlement(db_session, rental):
    org = rental.lease.organization_id
    preview = rental.preview()
    bld_scoped_user = rental.iam.create_user(IamUserRecord(email="badmin-bld@example.test"))
    org_scoped_user = rental.iam.create_user(IamUserRecord(email="badmin-org@example.test"))
    dual_in_building_silo = rental.iam.create_user(IamUserRecord(email="badmin-dual@example.test"))
    rental.iam.grant_user_role(IamUserRoleRecord(
        organization_id=org, user_id=bld_scoped_user.id, scope_type="building",
        scope_id=rental.building_id, role="building_admin",
    ))
    rental.iam.grant_user_role(IamUserRoleRecord(
        organization_id=org, user_id=org_scoped_user.id, scope_type="organization",
        role="building_admin",
    ))
    rental.iam.grant_user_role(IamUserRoleRecord(
        organization_id=org, user_id=dual_in_building_silo.id, scope_type="building",
        scope_id=rental.building_id, role="building_admin",
    ))
    rental.iam.grant_user_role(IamUserRoleRecord(
        organization_id=org, user_id=dual_in_building_silo.id, scope_type="unit",
        scope_id=rental.lease.apartment_id, role="unit_owner",
    ))
    rental.buildings.create_unit_owner(UnitOwnerRecord(
        organization_id=org, apartment_id=rental.lease.apartment_id,
        owner_name="Dual Owner", user_id=dual_in_building_silo.id,
    ))
    db_session.commit()

    policy_engine = SiloPolicyEngine(rental.iam, rental.buildings)
    leases_presenter = LeasesPresenter(
        iam_repo=rental.iam, building_repo=rental.buildings,
        policy_engine=policy_engine, rent_repo=rental.rent,
    )
    bld = rental.buildings.get_building_by_id(rental.building_id, organization_id=org)

    for admin_user in (bld_scoped_user, dual_in_building_silo):
        b_actor = ActorContext(
            user_uuid=admin_user.public_uuid,
            organization_uuid=rental.actor.organization_uuid,
            active_role="building_admin",
        )
        with pytest.raises(SiloAccessDeniedError):
            rental.service.preview(b_actor, rental.lease.public_uuid, termination_date=END)
        db_session.rollback()
        with pytest.raises(SiloAccessDeniedError):
            rental.service.confirm(
                b_actor, rental.lease.public_uuid, termination_date=END, preview_fingerprint=preview.fingerprint,
            )
        db_session.rollback()
        with pytest.raises(SiloAccessDeniedError):
            rental.service.record_deposit_receipt(
                b_actor, rental.lease.public_uuid, amount=Decimal("100.00"),
                received_on=END, reason="Denied", idempotency_key="denied-badmin",
            )
        db_session.rollback()
        with pytest.raises(SiloAccessDeniedError):
            leases_presenter.present(b_actor, building_uuid=bld.public_uuid)
        db_session.rollback()

    org_badmin_actor = ActorContext(
        user_uuid=org_scoped_user.public_uuid,
        organization_uuid=rental.actor.organization_uuid,
        active_role="building_admin",
    )
    from app.iam.policy_engine import DataSilo, PolicyTarget
    with pytest.raises(SiloAccessDeniedError):
        policy_engine.evaluate(org_badmin_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(lease_uuid=rental.lease.public_uuid))
    assert not rental.audit("lease.terminate")


def test_payer_closeout_isolates_credits_commitments_oil_and_blocks_cross_lease_transfer(
    db_session, rental,
):
    """Per-payer closeout exposes credits, balances, commitments, and oil with zero cross-lease transfer."""
    lease = rental.lease
    org = lease.organization_id
    finance = SQLAlchemyFinanceRepository(db_session)
    service = RentSettlementService(rental.service._leases, rental.ledger, finance_repo=finance)
    rental.deposit("600.00")

    payers = sorted(
        rental.buildings.list_lease_payers(lease.id, organization_id=org, active_only=False),
        key=lambda p: -p.split_value,
    )
    primary, roommate = payers[0], payers[1]

    primary_rel = FinancialRelationshipKey(
        organization_id=org, building_id=rental.building_id, apartment_id=lease.apartment_id,
        payer_responsibility="tenant", payer_role=primary.payer_role,
        silo="building", beneficiary_type="building", beneficiary_id=rental.building_id,
        currency="EUR", lease_id=lease.id, lease_payer_id=primary.id,
    )
    roommate_rel = FinancialRelationshipKey(
        organization_id=org, building_id=rental.building_id, apartment_id=lease.apartment_id,
        payer_responsibility="tenant", payer_role=roommate.payer_role,
        silo="building", beneficiary_type="building", beneficiary_id=rental.building_id,
        currency="EUR", lease_id=lease.id, lease_payer_id=roommate.id,
    )

    # Free credits strictly per payer + one restricted source that must NOT show as free credit.
    finance.create_credit_source(CreditSourceRecord(
        organization_id=org, relationship=primary_rel, source_type="opening_balance",
        original_amount=Decimal("25.00"), currency="EUR", effective_date=START,
        recorded_by_user_id=rental.user_id, notes="Primary credit",
    ))
    finance.create_credit_source(CreditSourceRecord(
        organization_id=org, relationship=roommate_rel, source_type="opening_balance",
        original_amount=Decimal("10.00"), currency="EUR", effective_date=START,
        recorded_by_user_id=rental.user_id, notes="Roommate credit",
    ))
    finance.create_credit_source(CreditSourceRecord(
        organization_id=org, relationship=roommate_rel, source_type="opening_balance",
        original_amount=Decimal("50.00"), currency="EUR", effective_date=START,
        is_restricted=True, recorded_by_user_id=rental.user_id, notes="Restricted",
    ))

    # Open earmarked advance request with commitment strictly for Primary.
    adv = finance.create_advance_request(AdvanceRequestRecord(
        organization_id=org, building_id=rental.building_id, title="Oil advance",
        purpose_type="oil_purchase", total_requested=Decimal("100.00"), currency="EUR",
        status="issued", issued_at=NOW, created_by_user_id=rental.user_id,
    ))
    finance.upsert_advance_commitment(AdvanceCommitmentRecord(
        organization_id=org, advance_request_id=adv.id, relationship=primary_rel,
        requested_amount=Decimal("100.00"), collected_amount=Decimal("40.00"), currency="EUR",
    ))

    # Issued standalone oil purchase (50 EUR -> 30 / 20) + a draft oil bill that must NOT count.
    oil_bill = rental.ledger.create_expense_bill(ExpenseBillRecord(
        organization_id=org, building_id=rental.building_id, apartment_id=lease.apartment_id,
        lease_id=lease.id, title="Oil Purchase Issued",
        payer_responsibility="tenant", collection_mode="standalone", status="issued",
        issued_at=NOW, silo="building", beneficiary_type="building",
        billing_year=2026, billing_month=12, bill_date=START, due_date=date(2026, 12, 5),
        amount_base=Decimal("50.00"), origin_type="oil_purchase", entry_direction="charge",
    ))
    rental.ledger.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org, building_id=rental.building_id, expense_bill_id=oil_bill.id,
        apartment_id=lease.apartment_id, lease_id=lease.id, lease_payer_id=primary.id,
        payer_responsibility="tenant", collection_mode="standalone", beneficiary_type="building",
        payer_name=primary.payer_name, share_pct=Decimal("60.0000"),
        currency="EUR", amount_due=Decimal("30.00"), due_date=date(2026, 12, 5),
    ))
    rental.ledger.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org, building_id=rental.building_id, expense_bill_id=oil_bill.id,
        apartment_id=lease.apartment_id, lease_id=lease.id, lease_payer_id=roommate.id,
        payer_responsibility="tenant", collection_mode="standalone", beneficiary_type="building",
        payer_name=roommate.payer_name, share_pct=Decimal("40.0000"),
        currency="EUR", amount_due=Decimal("20.00"), due_date=date(2026, 12, 5),
    ))
    draft_oil_bill = rental.ledger.create_expense_bill(ExpenseBillRecord(
        organization_id=org, building_id=rental.building_id, apartment_id=lease.apartment_id,
        lease_id=lease.id, title="Oil Draft Ignored",
        payer_responsibility="tenant", collection_mode="standalone", status="draft",
        silo="building", beneficiary_type="building",
        billing_year=2026, billing_month=12, bill_date=START,
        amount_base=Decimal("99.00"), origin_type="oil_purchase", entry_direction="charge",
    ))
    rental.ledger.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org, building_id=rental.building_id, expense_bill_id=draft_oil_bill.id,
        apartment_id=lease.apartment_id, lease_id=lease.id, lease_payer_id=primary.id,
        payer_responsibility="tenant", collection_mode="standalone", beneficiary_type="building",
        payer_name=primary.payer_name, share_pct=Decimal("100.0000"),
        currency="EUR", amount_due=Decimal("99.00"),
    ))
    db_session.commit()

    preview = service.preview(rental.actor, lease.public_uuid, termination_date=END)
    # Deposit is untouched by free credits, commitments, or oil.
    assert preview.principal_amount == Decimal("600.00")
    assert preview.available_deposit == Decimal("600.00")
    assert preview.refund_to_tenant == Decimal("600.00")

    by_payer = {row.lease_payer_uuid: row for row in preview.payer_summaries}
    assert set(by_payer) == {primary.public_uuid, roommate.public_uuid}

    p_sum = by_payer[primary.public_uuid]
    assert p_sum.open_rent_balance == Decimal("120.00")
    assert p_sum.open_oil_balance == Decimal("30.00")
    assert p_sum.total_free_credit == Decimal("25.00")
    assert len(p_sum.free_credits) == 1
    assert p_sum.total_earmarked_collected == Decimal("40.00")
    assert len(p_sum.earmarked_commitments) == 1

    r_sum = by_payer[roommate.public_uuid]
    assert r_sum.open_rent_balance == Decimal("80.00")
    assert r_sum.open_oil_balance == Decimal("20.00")
    assert r_sum.total_free_credit == Decimal("10.00")
    assert len(r_sum.free_credits) == 1  # restricted 50.00 EUR excluded
    assert r_sum.total_earmarked_collected == Decimal("0.00")
    assert r_sum.earmarked_commitments == ()

    # Adding a new credit invalidates the stale preview.
    finance.create_credit_source(CreditSourceRecord(
        organization_id=org, relationship=primary_rel, source_type="opening_balance",
        original_amount=Decimal("5.00"), currency="EUR", effective_date=END,
        recorded_by_user_id=rental.user_id, notes="Extra credit",
    ))
    db_session.commit()
    with pytest.raises(LeaseConflictError, match="Review and confirm"):
        service.confirm(
            rental.actor, lease.public_uuid, termination_date=END,
            preview_fingerprint=preview.fingerprint,
        )

    refreshed = service.preview(rental.actor, lease.public_uuid, termination_date=END)
    assert {row.lease_payer_uuid: row.total_free_credit for row in refreshed.payer_summaries}[
        primary.public_uuid
    ] == Decimal("30.00")

    confirmed = service.confirm(
        rental.actor, lease.public_uuid, termination_date=END,
        preview_fingerprint=refreshed.fingerprint,
    )
    db_session.commit()
    assert confirmed.payer_summaries == refreshed.payer_summaries
    # Replay matches exactly.
    assert service.confirm(
        rental.actor, lease.public_uuid, termination_date=END,
        preview_fingerprint=refreshed.fingerprint,
    ) == confirmed

    # Start a new lease on the same apartment — ZERO transfer of credits, commitments, oil, or deposit.
    apt = rental.buildings.get_apartment_by_id(lease.apartment_id, organization_id=org)
    new_start = END + timedelta(days=1)
    new_lease = rental.service._leases.create_lease(
        rental.actor, apartment_uuid=apt.public_uuid, start_date=new_start,
        coverage_from=new_start, monthly_rent=650, deposit_amount=650,
        payers=[{"full_name": "Incoming Tenant", "split_value": 100}],
    ).lease
    db_session.commit()

    new_preview = service.preview(
        rental.actor, new_lease.public_uuid, termination_date=new_start + timedelta(days=5),
    )
    assert new_preview.principal_amount == Decimal("0.00")
    assert new_preview.available_deposit == Decimal("0.00")
    assert new_preview.open_oil_expenses == ()
    assert new_preview.oil_move_out is None
    assert len(new_preview.payer_summaries) == 1
    in_sum = new_preview.payer_summaries[0]
    assert in_sum.payer_name == "Incoming Tenant"
    assert in_sum.open_rent_balance == Decimal("0.00")
    assert in_sum.open_oil_balance == Decimal("0.00")
    assert in_sum.total_free_credit == Decimal("0.00")
    assert in_sum.free_credits == ()
    assert in_sum.total_earmarked_collected == Decimal("0.00")
    assert in_sum.earmarked_commitments == ()
