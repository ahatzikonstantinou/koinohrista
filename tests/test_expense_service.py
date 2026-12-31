"""Unit, 3-Silo security, recurring/split, file-security, and AST purity tests for ``ExpenseService``."""

from __future__ import annotations

import ast
import io
import struct
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pypdf import PdfWriter
from sqlalchemy.orm import Session

from app.db.models import IamOrganization
from app.domain.building import AllocationProfileRecord, ApartmentRecord, BuildingRecord, UnitOwnerRecord
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ledger import PaymentAllocationRecord, PaymentRecord
from app.iam._auth_helpers import (
    TEST_ARGON2_MEMORY_COST,
    TEST_ARGON2_PARALLELISM,
    TEST_ARGON2_TIME_COST,
    Argon2PasswordService,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.ingestion import (
    EmptyFileError,
    FileTooLargeGuardError,
    MAX_INGESTION_FILE_BYTES,
    UnsupportedFileTypeError,
)
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    SQLAlchemyLedgerRepository,
)
from app.services import (
    ExpenseConflictError,
    ExpenseNotFoundError,
    ExpenseService,
    ExpenseSplitLineSpec,
    ExpenseValidationError,
)
from app.services._expense_files import load_expense_receipt


def test_tenant_paid_owner_expense_offsets_only_the_selected_rent_share(
    client, db_session: Session, default_org: IamOrganization, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.domain.building import LeasePayerRecord, LeaseRecord
    from app.domain.rent import RentChargeBeneficiaryRecord, RentChargePayerRecord, RentChargeRecord
    from app.iam.dependencies import get_current_actor
    from app.iam.policy_engine import SiloPolicyEngine
    from app.main import app
    from app.repositories.finance_repo import SQLAlchemyFinanceRepository
    from app.repositories.rent_repo import SQLAlchemyRentRepository
    from app.services.credit_service import CreditService, CreditValidationError
    from app.services.tenant_expense_offset import record_tenant_expense_offset

    _, ledger, buildings, iam, passwords = _make_services(db_session, data_dir=tmp_path)
    org_id = default_org.id
    finance = SQLAlchemyFinanceRepository(db_session)
    rent = SQLAlchemyRentRepository(db_session)
    policy = SiloPolicyEngine(iam_repo=iam, building_repo=buildings)
    building = buildings.create_building(BuildingRecord(organization_id=org_id, name="Offset building"))
    apt = buildings.create_apartment(ApartmentRecord(organization_id=org_id, building_id=building.id, name="A1"))
    user, owner = _create_actor(
        iam, passwords, org=default_org, email="offset-owner@example.com",
        role="unit_owner", scope_type="unit", scope_id=apt.id,
    )
    _, manager = _create_actor(
        iam, passwords, org=default_org, email="offset-manager@example.com",
        role="building_admin", scope_type="building", scope_id=building.id,
    )
    right = buildings.create_unit_owner(UnitOwnerRecord(
        organization_id=org_id, apartment_id=apt.id, user_id=user.id, owner_name="Owner",
    ))
    lease = buildings.create_lease(LeaseRecord(
        organization_id=org_id, apartment_id=apt.id, tenant_name="Tenant",
        start_date=date(2026, 12, 1), monthly_rent=Decimal("100"),
    ))
    payer = buildings.create_lease_payer(LeasePayerRecord(
        organization_id=org_id, lease_id=lease.id, payer_name="Tenant",
    ))
    charge = rent.create_rent_charge(RentChargeRecord(
        organization_id=org_id, lease_id=lease.id, period_start=date(2026, 12, 1),
        period_end=date(2027, 1, 1), contractual_amount=Decimal("100"), amount_due=Decimal("100"),
        issued_at=FIXED_NOW,
    ))
    share = rent.create_charge_payer(RentChargePayerRecord(
        organization_id=org_id, rent_charge_id=charge.id, payer_id=payer.id,
        amount_responsible=Decimal("100"),
    ))
    rent.create_charge_beneficiary(RentChargeBeneficiaryRecord(
        organization_id=org_id, rent_charge_id=charge.id, beneficiary_id=right.id,
        amount_expected=Decimal("100"), ownership_right="full_ownership",
    ))
    expense_service = ExpenseService(
        ledger_repo=ledger, building_repo=buildings, iam_repo=iam, finance_repo=finance,
        policy_engine=policy, now_fn=lambda: FIXED_NOW,
    )
    credit_service = CreditService(
        ledger_repo=ledger, building_repo=buildings, iam_repo=iam, finance_repo=finance,
        policy_engine=policy, now_fn=lambda: FIXED_NOW, rent_repo=rent,
    )
    params = dict(
        expense_service=expense_service, credit_service=credit_service, building_repo=buildings,
        ledger_repo=ledger, finance_repo=finance, rent_repo=rent, iam_repo=iam, policy_engine=policy,
        apartment_uuid=apt.public_uuid, charge_uuid=charge.public_uuid, lease_payer_uuid=payer.public_uuid,
        title="Repair", amount=Decimal("35"), payment_date=date(2026, 12, 4),
        idempotency_key="repair-offset", ip_address=None,
    )

    with pytest.raises(SiloAccessDeniedError):
        record_tenant_expense_offset(manager, **params)

    def reject_application(*args, **kwargs):
        raise CreditValidationError("Application failed.")

    with monkeypatch.context() as patch:
        patch.setattr(credit_service, "apply_credit", reject_application)
        with pytest.raises(CreditValidationError):
            record_tenant_expense_offset(owner, **params)
    assert finance.list_credit_sources(organization_id=org_id) == []
    assert expense_service.list_expenses(owner, building_uuid=building.public_uuid) == []

    bill_uuid = record_tenant_expense_offset(owner, **params)
    assert record_tenant_expense_offset(owner, **params) == bill_uuid
    with pytest.raises(ExpenseConflictError):
        record_tenant_expense_offset(owner, **{**params, "amount": Decimal("36")})
    bill = ledger.get_expense_bill_by_uuid(bill_uuid, organization_id=org_id)
    assert bill.silo == "ownership" and bill.provider_paid_date == params["payment_date"]
    source, = finance.list_credit_sources(organization_id=org_id)
    assert source.source_type == "third_party_expense" and source.expense_bill_id == bill.id
    entry, = finance.list_credit_entries(organization_id=org_id, credit_source_id=source.id)
    assert entry.target.target_uuid == share.public_uuid and entry.amount == Decimal("35")
    assert rent.list_applied_rent_credit((charge.id,), organization_id=org_id) == {share.id: Decimal("35")}

    db_session.commit()
    monkeypatch.setitem(app.dependency_overrides, get_current_actor, lambda: owner)
    http_payload = {
        "apartment_uuid": apt.public_uuid, "charge_uuid": charge.public_uuid, "lease_payer_uuid": payer.public_uuid,
        "title": "Repair", "amount": "35", "payment_date": "2026-12-04",
    }
    response = client.post(
        "/api/v2/expenses/tenant-rent-offset", json=http_payload, headers={"Idempotency-Key": "repair-offset"},
    )
    assert response.status_code == 201
    assert response.json() == {"expense_uuid": bill_uuid}
    unit_response = client.get(f"/api/v2/ui/units/{apt.public_uuid}", params={"year": 2026, "month": 12})
    assert unit_response.status_code == 200
    assert Decimal(unit_response.json()["rent_summary"]["balance_due"]) == Decimal("65")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SERVICES_DIR = PROJECT_ROOT / "app" / "services"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette")
FIXED_NOW = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)


def _make_jpeg_segment(marker_low: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker_low]) + struct.pack(">H", len(payload) + 2) + payload


def _build_minimal_jpeg(*extra_segments: bytes) -> bytes:
    app0 = _make_jpeg_segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
    sof0 = _make_jpeg_segment(0xC0, b"\x08\x00\x01\x00\x01\x01\x11\x00")
    sos = _make_jpeg_segment(0xDA, b"\x01\x01\x00\x00\x3f\x00")
    return b"\xff\xd8" + app0 + b"".join(extra_segments) + sof0 + sos + b"\x00\xff\x00\x12" + b"\xff\xd9"


def _build_minimal_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_metadata({"/Producer": "Adobe Photoshop CS6"})
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_services(
    db_session: Session,
    *,
    data_dir: Path,
) -> tuple[
    ExpenseService,
    SQLAlchemyLedgerRepository,
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    Argon2PasswordService,
]:
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    building_repo = SQLAlchemyBuildingRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    svc = ExpenseService(
        ledger_repo=ledger_repo,
        building_repo=building_repo,
        iam_repo=iam_repo,
        data_dir=data_dir,
        now_fn=lambda: FIXED_NOW,
    )
    return svc, ledger_repo, building_repo, iam_repo, pwd_svc


def _create_actor(
    iam_repo: SQLAlchemyIAMRepository,
    pwd_svc: Argon2PasswordService,
    *,
    org: IamOrganization,
    email: str,
    role: str,
    scope_type: str = "organization",
    scope_id: int | None = None,
    granted_by_user_id: int | None = None,
    is_read_only: bool = False,
) -> tuple[IamUserRecord, ActorContext]:
    user = iam_repo.create_user(
        IamUserRecord(
            email=email,
            phone_e164="+306900000010",
            password_hash=pwd_svc.hash_password("SecretPass!123"),
            is_active=True,
        )
    )
    assert user.id is not None
    db_role = "building_admin" if role == "org_admin" else role
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            user_id=user.id,
            organization_id=org.id,
            role=db_role,
            scope_type=scope_type,
            scope_id=scope_id,
            granted_by_user_id=granted_by_user_id,
            is_read_only=is_read_only,
        )
    )
    return user, ActorContext(user_uuid=user.public_uuid, organization_uuid=org.public_uuid, active_role=role)


def _seed_building_setup(
    building_repo: SQLAlchemyBuildingRepository,
    *,
    org_id: int,
) -> tuple[BuildingRecord, ApartmentRecord, ApartmentRecord, AllocationProfileRecord, AllocationProfileRecord]:
    bld = building_repo.create_building(
        BuildingRecord(organization_id=org_id, name="Ευδόξου 26", country_code="GR", base_currency="EUR")
    )
    assert bld.id is not None
    apt1 = building_repo.create_apartment(
        ApartmentRecord(organization_id=org_id, building_id=bld.id, name="Α1", floor="1", sqm=Decimal("75"))
    )
    apt2 = building_repo.create_apartment(
        ApartmentRecord(organization_id=org_id, building_id=bld.id, name="Β1", floor="2", sqm=Decimal("85"))
    )
    prof_gen = building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org_id, building_id=bld.id, name="Γενικά", code="general", is_default=True
        )
    )
    prof_elev = building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org_id, building_id=bld.id, name="Ανελκυστήρας", code="elevator"
        )
    )
    return bld, apt1, apt2, prof_gen, prof_elev


def test_expense_service_ast_purity_and_size() -> None:
    """ExpenseService modules must have zero SQLAlchemy/FastAPI/Starlette imports and stay < 450 lines."""
    for filename in ("expense_service.py", "_expense_files.py", "_expense_allocations.py", "meter_service.py", "provider_payments.py"):
        path = SERVICES_DIR / filename
        lines = path.read_text(encoding="utf-8").splitlines()
        limit = 700 if filename == "_expense_allocations.py" else (550 if filename == "meter_service.py" else 450)
        assert len(lines) < limit, f"{filename} has {len(lines)} lines (limit {limit})"
        tree = ast.parse("\n".join(lines))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(FORBIDDEN_PREFIXES), f"{filename}: forbidden import {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(FORBIDDEN_PREFIXES), f"{filename}: forbidden import {node.module}"


def test_expense_crud_future_validation_and_filters(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """CRUD in BUILDING_SILO, future bill_date=None & reminder_start_date validation, and filters."""
    svc, _, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    bld, _, _, prof_gen, prof_elev = _seed_building_setup(b_repo, org_id=default_org.id)
    assert bld.id is not None
    _, bld_admin = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="badmin@exp.gr",
        role="building_admin", scope_type="building", scope_id=bld.id,
    )

    # Current period requires bill_date
    with pytest.raises(ExpenseValidationError):
        svc.create_expense(
            bld_admin,
            building_uuid=bld.public_uuid,
            title="ΔΕΗ Κοινοχρήστων",
            billing_year=2026,
            billing_month=12,
            amount_base=Decimal("120.50"),
            bill_date=None,
        )

    # Invalid reminder_start_date > due_date
    with pytest.raises(ExpenseValidationError):
        svc.create_expense(
            bld_admin,
            building_uuid=bld.public_uuid,
            title="ΔΕΗ Κοινοχρήστων",
            billing_year=2026,
            billing_month=12,
            amount_base=Decimal("120.50"),
            bill_date=date(2026, 12, 1),
            due_date=date(2026, 12, 15),
            reminder_start_date=date(2026, 12, 20),
        )

    # Valid current-month common_charge bill
    cur = svc.create_expense(
        bld_admin,
        building_uuid=bld.public_uuid,
        title="Συντήρηση Ανελκυστήρα",
        category="elevator",
        billing_year=2026,
        billing_month=12,
        amount_base=Decimal("85.00"),
        allocation_profile_uuid=prof_elev.public_uuid,
        bill_date=date(2026, 12, 5),
        due_date=date(2026, 12, 25),
        reminder_start_date=date(2026, 12, 10),
        provider_paid_date=date(2026, 12, 12),
    )
    assert cur.bill.common_charge_statement_id is not None
    assert cur.allocation_profile_uuid == prof_elev.public_uuid
    assert cur.bill.provider_paid_date == date(2026, 12, 12)

    # Valid future-month bill with bill_date=None & reminder_start_date
    fut = svc.create_expense(
        bld_admin,
        building_uuid=bld.public_uuid,
        title="Καθαρισμός Ιανουαρίου",
        billing_year=2027,
        billing_month=1,
        amount_base=Decimal("60.00"),
        allocation_profile_uuid=prof_gen.public_uuid,
        bill_date=None,
        due_date=date(2027, 1, 25),
        reminder_start_date=date(2027, 1, 15),
    )
    assert fut.bill.bill_date is None

    # List filters
    assert len(svc.list_expenses(bld_admin, building_uuid=bld.public_uuid)) == 2
    fut_only = svc.list_expenses(bld_admin, building_uuid=bld.public_uuid, future_only=True)
    assert [v.bill.public_uuid for v in fut_only] == [fut.bill.public_uuid]
    unpaid = svc.list_expenses(bld_admin, building_uuid=bld.public_uuid, unpaid_provider_only=True)
    assert [v.bill.public_uuid for v in unpaid] == [fut.bill.public_uuid]

    # Update & delete
    updated = svc.update_expense(
        bld_admin, cur.bill.public_uuid, title="Συντήρηση Ανελκυστήρα Δεκ", amount_base=Decimal("90.00")
    )
    assert updated.bill.amount_base == Decimal("90.00")
    assert svc.get_expense(bld_admin, updated.bill.public_uuid).bill.title == "Συντήρηση Ανελκυστήρα Δεκ"
    assert svc.delete_expense(bld_admin, fut.bill.public_uuid) is True
    with pytest.raises(SiloAccessDeniedError):
        svc.get_expense(bld_admin, fut.bill.public_uuid)


def test_expense_3_silo_isolation_and_zero_enumeration(
    db_session: Session, default_org: IamOrganization, second_org: IamOrganization, tmp_path: Path
) -> None:
    """Enforce strict BUILDING_SILO vs OWNERSHIP_SILO boundaries and cross-org 404 Zero Enumeration."""
    svc, ledger_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    bld, apt1, apt2, _, _ = _seed_building_setup(b_repo, org_id=default_org.id)
    assert bld.id is not None and apt1.id is not None and apt2.id is not None

    _, bld_admin = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="badmin@silo.gr", role="building_admin", scope_type="organization"
    )
    owner1_user, owner1 = _create_actor(iam_repo, pwd_svc, org=default_org, email="own1@silo.gr", role="unit_owner")
    owner2_user, owner2 = _create_actor(iam_repo, pwd_svc, org=default_org, email="own2@silo.gr", role="unit_owner")
    bare_user, bare_owner = _create_actor(iam_repo, pwd_svc, org=default_org, email="bare@silo.gr", role="unit_owner")
    _, field_staff = _create_actor(iam_repo, pwd_svc, org=default_org, email="staff@silo.gr", role="field_staff")
    _, accountant = _create_actor(iam_repo, pwd_svc, org=default_org, email="acc@silo.gr", role="accountant")
    _, tenant = _create_actor(iam_repo, pwd_svc, org=default_org, email="ten@silo.gr", role="tenant")
    _, other_org_admin = _create_actor(iam_repo, pwd_svc, org=second_org, email="org2@silo.gr", role="org_admin")

    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apt1.id, user_id=owner1_user.id,
            owner_name="Owner 1", ownership_type="full_ownership", ownership_share_pct=Decimal("100.00"),
        )
    )
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apt2.id, user_id=owner2_user.id,
            owner_name="Owner 2", ownership_type="full_ownership", ownership_share_pct=Decimal("50.00"),
        )
    )
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apt2.id, user_id=bare_user.id,
            owner_name="Bare Owner", ownership_type="bare_ownership", ownership_share_pct=Decimal("50.00"),
        )
    )

    common_bill = svc.create_expense(
        bld_admin, building_uuid=bld.public_uuid, title="Κοινόχρηστο Φως",
        billing_year=2026, billing_month=12, amount_base=Decimal("100.00"), bill_date=date(2026, 12, 1),
    )

    # building_admin CANNOT write or read OWNERSHIP_SILO specific_bill
    with pytest.raises(SiloAccessDeniedError):
        svc.create_expense(
            bld_admin, building_uuid=bld.public_uuid, apartment_uuid=apt1.public_uuid,
            title="Private Repair", bill_type="specific_bill", billing_year=2026, billing_month=12,
            amount_base=Decimal("50.00"), bill_date=date(2026, 12, 2),
        )

    # owner1 CANNOT write BUILDING_SILO common_charge
    with pytest.raises(SiloAccessDeniedError):
        svc.create_expense(
            owner1, building_uuid=bld.public_uuid, title="Unauthorized Common",
            billing_year=2026, billing_month=12, amount_base=Decimal("50.00"), bill_date=date(2026, 12, 2),
        )

    # bare_ownership CANNOT write OWNERSHIP_SILO specific_bill
    with pytest.raises(SiloAccessDeniedError):
        svc.create_expense(
            bare_owner, building_uuid=bld.public_uuid, apartment_uuid=apt2.public_uuid,
            title="Bare Denied", bill_type="specific_bill", billing_year=2026, billing_month=12,
            amount_base=Decimal("40.00"), bill_date=date(2026, 12, 2),
        )

    # owner1 creates specific_bill on apt1
    spec1 = svc.create_expense(
        owner1, building_uuid=bld.public_uuid, apartment_uuid=apt1.public_uuid,
        title="Υδραυλικός Α1", bill_type="specific_bill", billing_year=2026, billing_month=12,
        amount_base=Decimal("75.00"), bill_date=date(2026, 12, 3),
    )
    assert spec1.bill_type == "specific_bill"
    assert spec1.bill.track_settlement is True

    # Visibility checks
    assert {v.bill.public_uuid for v in svc.list_expenses(bld_admin, building_uuid=bld.public_uuid)} == {common_bill.bill.public_uuid}
    assert {v.bill.public_uuid for v in svc.list_expenses(owner1, building_uuid=bld.public_uuid)} == {
        common_bill.bill.public_uuid, spec1.bill.public_uuid
    }
    assert {v.bill.public_uuid for v in svc.list_expenses(owner2, building_uuid=bld.public_uuid)} == {
        common_bill.bill.public_uuid
    }
    assert {v.bill.public_uuid for v in svc.list_expenses(accountant, building_uuid=bld.public_uuid)} == {
        common_bill.bill.public_uuid
    }
    with pytest.raises(SiloAccessDeniedError):
        svc.get_expense(bld_admin, spec1.bill.public_uuid)
    with pytest.raises(SiloAccessDeniedError):
        svc.get_expense(owner2, spec1.bill.public_uuid)
    with pytest.raises(SiloAccessDeniedError):
        svc.list_expenses(tenant, building_uuid=bld.public_uuid)
    with pytest.raises(SiloAccessDeniedError):
        svc.list_expenses(other_org_admin, building_uuid=bld.public_uuid)
    for ro_actor in (field_staff, accountant):
        with pytest.raises(SiloAccessDeniedError):
            svc.update_expense(ro_actor, common_bill.bill.public_uuid, title="Blocked")

    # PaymentAllocation conflict blocks delete and reducing amount_base below allocated
    pmt = ledger_repo.create_payment(
        PaymentRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt1.id,
            payment_date=date(2026, 12, 10), amount_base=Decimal("40.00"),
        )
    )
    assert pmt.id is not None and spec1.bill.id is not None
    ledger_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=default_org.id, payment_id=pmt.id, allocated_amount=Decimal("40.00"),
            target_type="specific_bill", expense_bill_id=spec1.bill.id,
        )
    )
    with pytest.raises(ExpenseConflictError):
        svc.delete_expense(owner1, spec1.bill.public_uuid)
    with pytest.raises(ExpenseConflictError):
        svc.update_expense(owner1, spec1.bill.public_uuid, amount_base=Decimal("30.00"))


def test_expense_recurring_batch_and_idempotency(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """Batch-generate future recurring bills with bill_date=None and idempotent skip."""
    svc, _, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    bld, _, _, prof_gen, _ = _seed_building_setup(b_repo, org_id=default_org.id)
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="rec@exp.gr", role="org_admin")

    source = svc.create_expense(
        admin,
        building_uuid=bld.public_uuid,
        title="Καθαρισμός Κτηρίου",
        billing_year=2026,
        billing_month=12,
        amount_base=Decimal("95.00"),
        allocation_profile_uuid=prof_gen.public_uuid,
        bill_date=date(2026, 12, 1),
        due_date=date(2026, 12, 20),
        reminder_start_date=date(2026, 12, 15),
    )

    generated = svc.generate_recurring(
        admin, source_expense_uuid=source.bill.public_uuid, interval_months=1, end_year=2027, end_month=3
    )
    assert [(v.bill.billing_year, v.bill.billing_month) for v in generated] == [
        (2027, 1), (2027, 2), (2027, 3)
    ]
    assert all(v.bill.bill_date is None for v in generated)
    assert generated[0].bill.due_date == date(2027, 1, 20)
    assert generated[0].bill.reminder_start_date == date(2027, 1, 15)
    assert all(v.bill.common_charge_statement_id is not None for v in generated)

    # Re-running is idempotent (0 duplicates)
    again = svc.generate_recurring(
        admin, source_expense_uuid=source.bill.public_uuid, interval_months=1, end_year=2027, end_month=3
    )
    assert again == []


def test_expense_manual_1_to_n_split_same_silo_and_decimal_sum(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """Manual 1-to-N Split validates exact Decimal sum, stays in Silo, inherits receipt, and audits."""
    svc, _, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    bld, apt1, apt2, prof_gen, prof_elev = _seed_building_setup(b_repo, org_id=default_org.id)
    assert bld.id is not None and apt1.id is not None
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="split@exp.gr", role="org_admin")
    owner1_user, owner1 = _create_actor(iam_repo, pwd_svc, org=default_org, email="ownsplit@exp.gr", role="unit_owner")
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apt1.id, user_id=owner1_user.id,
            owner_name="Owner Split", ownership_type="full_ownership", ownership_share_pct=Decimal("100.00"),
        )
    )

    # Common charge with receipt -> split into 2 profiles
    common = svc.create_expense(
        admin, building_uuid=bld.public_uuid, title="Συγκεντρωτικό Τιμολόγιο",
        billing_year=2026, billing_month=12, amount_base=Decimal("100.00"), bill_date=date(2026, 12, 5),
    )
    common = svc.upload_receipt(
        admin, expense_uuid=common.bill.public_uuid, file_bytes=_build_minimal_pdf(), filename="inv.pdf"
    )

    # Sum mismatch rejected without deleting source
    with pytest.raises(ExpenseValidationError):
        svc.split_expense(
            admin,
            expense_uuid=common.bill.public_uuid,
            lines=[
                ExpenseSplitLineSpec(title="Part A", amount_base=Decimal("60.00")),
                ExpenseSplitLineSpec(title="Part B", amount_base=Decimal("39.99")),
            ],
        )
    assert svc.get_expense(admin, common.bill.public_uuid).bill.amount_base == Decimal("100.00")

    split_res = svc.split_expense(
        admin,
        expense_uuid=common.bill.public_uuid,
        lines=[
            ExpenseSplitLineSpec(
                title="Γενικά Κοινόχρηστα", amount_base=Decimal("60.00"),
                allocation_profile_uuid=prof_gen.public_uuid, category="general",
            ),
            ExpenseSplitLineSpec(
                title="Ανελκυστήρας", amount_base=Decimal("40.00"),
                allocation_profile_uuid=prof_elev.public_uuid, category="elevator",
            ),
        ],
    )
    assert split_res.source_deleted is True
    assert len(split_res.created_expenses) == 2
    assert sum(v.bill.amount_base for v in split_res.created_expenses) == Decimal("100.00")
    assert all(v.bill.receipt_document_path == common.bill.receipt_document_path for v in split_res.created_expenses)
    with pytest.raises(SiloAccessDeniedError):
        svc.get_expense(admin, common.bill.public_uuid)
    # Receipt file remains downloadable from split children
    dl = svc.download_receipt(admin, expense_uuid=split_res.created_expenses[0].bill.public_uuid)
    assert dl.media_type == "application/pdf"

    # Specific bill (OWNERSHIP_SILO) split cannot target another apartment or allocation profile
    spec = svc.create_expense(
        owner1, building_uuid=bld.public_uuid, apartment_uuid=apt1.public_uuid,
        title="Επισκευές Α1", bill_type="specific_bill", billing_year=2026, billing_month=12,
        amount_base=Decimal("80.00"), bill_date=date(2026, 12, 6),
    )
    with pytest.raises(ExpenseValidationError):
        svc.split_expense(
            owner1,
            expense_uuid=spec.bill.public_uuid,
            lines=[
                ExpenseSplitLineSpec(title="A1", amount_base=Decimal("50.00"), apartment_uuid=apt1.public_uuid),
                ExpenseSplitLineSpec(title="B1 Cross", amount_base=Decimal("30.00"), apartment_uuid=apt2.public_uuid),
            ],
        )

    audits = iam_repo.list_audit_logs(default_org.id, entity_uuid=common.bill.public_uuid)
    assert any(a.action == "expense_bill_split" for a in audits)


def test_expense_receipt_file_security_and_path_traversal(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """Enforce magic bytes, <=5MB, EXIF/PDF stripping, Silo isolation & resolve_under traversal guard."""
    svc, ledger_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    bld, apt1, _, _, _ = _seed_building_setup(b_repo, org_id=default_org.id)
    assert apt1.id is not None
    _, bld_admin = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="secadmin@exp.gr", role="building_admin", scope_type="organization"
    )
    owner_user, owner1 = _create_actor(iam_repo, pwd_svc, org=default_org, email="secown@exp.gr", role="unit_owner")
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apt1.id, user_id=owner_user.id,
            owner_name="Sec Owner", ownership_type="full_ownership", ownership_share_pct=Decimal("100.00"),
        )
    )

    bill = svc.create_expense(
        bld_admin, building_uuid=bld.public_uuid, title="ΔΕΗ",
        billing_year=2026, billing_month=12, amount_base=Decimal("55.00"), bill_date=date(2026, 12, 1),
    )

    # Spoofed MIME / filename rejected
    with pytest.raises(UnsupportedFileTypeError):
        svc.upload_receipt(
            bld_admin, expense_uuid=bill.bill.public_uuid,
            file_bytes=b"<html>not a pdf</html>", filename="fake.pdf", declared_content_type="application/pdf",
        )
    with pytest.raises(EmptyFileError):
        svc.upload_receipt(bld_admin, expense_uuid=bill.bill.public_uuid, file_bytes=b"")
    with pytest.raises(FileTooLargeGuardError):
        svc.upload_receipt(
            bld_admin, expense_uuid=bill.bill.public_uuid,
            file_bytes=b"%PDF-1.4" + b"0" * MAX_INGESTION_FILE_BYTES,
        )

    # EXIF stripping on JPEG upload + download
    exif_seg = _make_jpeg_segment(0xE1, b"Exif\x00\x00Adobe Photoshop GPS")
    jpeg_bytes = _build_minimal_jpeg(exif_seg)
    with_jpg = svc.upload_receipt(
        bld_admin, expense_uuid=bill.bill.public_uuid, file_bytes=jpeg_bytes, filename="receipt.jpg"
    )
    assert with_jpg.bill.receipt_document_path is not None
    dl = svc.download_receipt(bld_admin, expense_uuid=bill.bill.public_uuid)
    assert dl.media_type == "image/jpeg"
    assert b"Adobe Photoshop" not in dl.content

    # Silo guard: owner1 cannot upload to common_charge; building_admin cannot upload/download owner's specific_bill
    with pytest.raises(SiloAccessDeniedError):
        svc.upload_receipt(owner1, expense_uuid=bill.bill.public_uuid, file_bytes=jpeg_bytes)
    spec = svc.create_expense(
        owner1, building_uuid=bld.public_uuid, apartment_uuid=apt1.public_uuid,
        title="Own Receipt", bill_type="specific_bill", billing_year=2026, billing_month=12,
        amount_base=Decimal("30.00"), bill_date=date(2026, 12, 4),
    )
    spec = svc.upload_receipt(owner1, expense_uuid=spec.bill.public_uuid, file_bytes=_build_minimal_pdf())
    with pytest.raises(SiloAccessDeniedError):
        svc.download_receipt(bld_admin, expense_uuid=spec.bill.public_uuid)

    # Path-traversal guard in load_expense_receipt
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP_SECRET", encoding="utf-8")
    tampered = replace(bill.bill, receipt_document_path="../../secret.txt")
    with pytest.raises(ExpenseNotFoundError):
        load_expense_receipt(data_dir=tmp_path, bill=tampered)
    # Even inside data_dir outside uploads/receipts/
    staging_file = tmp_path / "uploads" / "ingestion_staging" / "leak.pdf"
    staging_file.parent.mkdir(parents=True, exist_ok=True)
    staging_file.write_bytes(_build_minimal_pdf())
    with pytest.raises(ExpenseNotFoundError):
        load_expense_receipt(
            data_dir=tmp_path,
            bill=replace(bill.bill, receipt_document_path="uploads/ingestion_staging/leak.pdf"),
        )

    # Replacing receipt cleans up old unreferenced file; deleting bill cleans up current file
    old_file = tmp_path / with_jpg.bill.receipt_document_path
    assert old_file.is_file()
    with_pdf = svc.upload_receipt(bld_admin, expense_uuid=bill.bill.public_uuid, file_bytes=_build_minimal_pdf())
    assert not old_file.exists()
    assert with_pdf.bill.receipt_document_path is not None
    new_file = tmp_path / with_pdf.bill.receipt_document_path
    assert new_file.is_file()
    svc.delete_expense(bld_admin, bill.bill.public_uuid)
    assert not new_file.exists()
    assert ledger_repo.get_expense_bill_by_uuid(bill.bill.public_uuid, organization_id=default_org.id) is None


def test_expense_service_creates_updates_allocations_and_enforces_oil_manual_override(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """ExpenseService syncs per-payer ExpenseAllocations and enforces manual_override on linked oil bills."""
    from app.domain.building import AllocationProfileShareRecord, LeasePayerRecord, LeaseRecord, OilPurchaseRecord
    from app.services import OilSettlementService

    svc, ledger_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    oil_settle_svc = OilSettlementService(
        building_repo=b_repo, ledger_repo=ledger_repo, iam_repo=iam_repo, now_fn=lambda: FIXED_NOW
    )
    bld = b_repo.create_building(
        BuildingRecord(
            organization_id=default_org.id, name="Αχαρνών 10", country_code="GR",
            base_currency="EUR", module_overrides={"has_oil_tank": True},
        )
    )
    assert bld.id is not None
    apt1 = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Α1"))
    assert apt1.id is not None
    b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id, building_id=bld.id, name="Θέρμανση", code="heating", is_default=True,
            shares=(AllocationProfileShareRecord(apartment_id=apt1.id, share_value=Decimal("1000")),),
        )
    )
    b_repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=default_org.id, building_id=bld.id, purchase_date=date(2026, 11, 1),
            liters=Decimal("400.00"), price_per_liter=Decimal("1.0000"), total_cost=Decimal("400.00"),
            billing_year=2026, billing_month=11, remaining_liters=Decimal("400.00"),
        )
    )

    _, bld_admin = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="badmin@eaexp.gr",
        role="building_admin", scope_type="building", scope_id=bld.id,
    )
    owner_u, owner1 = _create_actor(iam_repo, pwd_svc, org=default_org, email="own@eaexp.gr", role="unit_owner")
    owner_rec = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apt1.id, user_id=owner_u.id,
            owner_name="Ιδιοκτήτης Α1", ownership_type="full_ownership", ownership_share_pct=Decimal("100.00"),
        )
    )
    lease = b_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id, apartment_id=apt1.id, tenant_name="Μισθωτής Α",
            start_date=date(2026, 1, 1), monthly_rent=Decimal("500.00"), is_active=True,
        )
    )
    assert lease.id is not None
    lp1 = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=lease.id, payer_name="Συγκάτοικος 1",
            payer_role="primary_tenant", charge_category="all", split_type="percentage", split_value=Decimal("70.00"),
        )
    )
    lp2 = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=lease.id, payer_name="Συγκάτοικος 2",
            payer_role="co_tenant", charge_category="all", split_type="percentage", split_value=Decimal("30.00"),
        )
    )

    # 1. Tracked tenant specific_bill auto-creates ExpenseAllocations for roommates
    tenant_spec = svc.create_expense(
        owner1,
        building_uuid=bld.public_uuid,
        apartment_uuid=apt1.public_uuid,
        title="Ατομική δαπάνη ενοίκων",
        bill_type="specific_bill",
        payer_responsibility="tenant",
        billing_year=2026,
        billing_month=12,
        bill_date=date(2026, 12, 5),
        amount_base=Decimal("100.00"),
    )
    assert tenant_spec.lease_uuid == lease.public_uuid
    assert {a.lease_payer_id: a.amount_due for a in tenant_spec.allocations} == {
        lp1.id: Decimal("70.00"),
        lp2.id: Decimal("30.00"),
    }

    # Update amount_base -> updates ExpenseAllocations; paid floor guard prevents reducing below amount_paid
    updated_spec = svc.update_expense(owner1, tenant_spec.bill.public_uuid, amount_base=Decimal("200.00"))
    assert {a.lease_payer_id: a.amount_due for a in updated_spec.allocations} == {
        lp1.id: Decimal("140.00"),
        lp2.id: Decimal("60.00"),
    }
    lp1_ea = next(a for a in updated_spec.allocations if a.lease_payer_id == lp1.id)
    ledger_repo.update_expense_allocation_settlement(
        lp1_ea.public_uuid, amount_paid=Decimal("100.00"), status="partially_paid", organization_id=default_org.id
    )
    with pytest.raises(ExpenseConflictError):
        svc.update_expense(owner1, tenant_spec.bill.public_uuid, amount_base=Decimal("100.00"))
    with pytest.raises(ExpenseConflictError):
        svc.delete_expense(owner1, tenant_spec.bill.public_uuid)

    # Owner specific_bill creates unit_owner_id allocation
    owner_spec = svc.create_expense(
        owner1,
        building_uuid=bld.public_uuid,
        apartment_uuid=apt1.public_uuid,
        title="Δαπάνη ιδιοκτήτη",
        bill_type="specific_bill",
        payer_responsibility="owner",
        billing_year=2026,
        billing_month=12,
        bill_date=date(2026, 12, 6),
        amount_base=Decimal("80.00"),
    )
    assert len(owner_spec.allocations) == 1
    assert owner_spec.allocations[0].unit_owner_id == owner_rec.id
    assert owner_spec.allocations[0].amount_due == Decimal("80.00")

    # 2. Linked oil_move_in bill requires manual_override=True for direct financial edits and propagates desync
    preview = oil_settle_svc.preview_move_in(
        bld_admin, bld.public_uuid, lease_uuid=lease.public_uuid,
        settlement_date=date(2026, 12, 1), remaining_liters=Decimal("100.00"), share_pct=Decimal("100.00"),
    )
    move_in = oil_settle_svc.confirm_move_in(
        bld_admin, bld.public_uuid, lease_uuid=lease.public_uuid,
        settlement_date=date(2026, 12, 1), remaining_liters=Decimal("100.00"), share_pct=Decimal("100.00"),
        preview_fingerprint=preview.fingerprint,
    )
    assert move_in.expense_bill_uuid is not None

    # Unit owner cannot mutate BUILDING_SILO oil_move_in bill
    with pytest.raises(SiloAccessDeniedError):
        svc.update_expense(owner1, move_in.expense_bill_uuid, amount_base=Decimal("120.00"), manual_override=True)

    # building_admin sees it and cannot edit amount/delete/split without manual_override=True
    fetched = svc.get_expense(bld_admin, move_in.expense_bill_uuid)
    assert fetched.desync_warning is None
    assert len(fetched.allocations) == 2

    with pytest.raises(ExpenseConflictError):
        svc.update_expense(bld_admin, move_in.expense_bill_uuid, amount_base=Decimal("120.00"))
    with pytest.raises(ExpenseConflictError):
        svc.delete_expense(bld_admin, move_in.expense_bill_uuid)
    with pytest.raises(ExpenseConflictError):
        svc.split_expense(
            bld_admin,
            expense_uuid=move_in.expense_bill_uuid,
            lines=[
                ExpenseSplitLineSpec(title="A", amount_base=Decimal("50.00")),
                ExpenseSplitLineSpec(title="B", amount_base=Decimal("50.00")),
            ],
        )

    overridden = svc.update_expense(
        bld_admin, move_in.expense_bill_uuid, amount_base=Decimal("120.00"), manual_override=True
    )
    assert overridden.bill.manual_override is True
    assert overridden.desync_warning == "manual_override_desynced"
    assert {a.lease_payer_id: a.amount_due for a in overridden.allocations} == {
        lp1.id: Decimal("84.00"),
        lp2.id: Decimal("36.00"),
    }
    settlement_after = oil_settle_svc.get_settlement(bld_admin, bld.public_uuid, move_in.settlement.public_uuid)
    assert settlement_after.settlement.manual_override is True
    assert settlement_after.desync_warning == "manual_override_desynced"


def test_metered_expense_preview_issue_tenant_change_new_member_correction_and_no_reissue(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """MeterService + ExpenseService enforce identical preview/issue snapshots, historical consistency, and corrections."""
    from app.domain.building import LeasePayerRecord, LeaseRecord, SubmeterParticipantRecord, SubmeterRecord
    from app.services.meter_service import MeterService

    svc, _, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    meter_svc = MeterService(building_repo=b_repo)
    bld = b_repo.create_building(BuildingRecord(organization_id=default_org.id, name="Ευδόξου 26", country_code="GR", base_currency="EUR"))
    assert bld.id is not None
    apt_4 = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="4ος"))
    apt_g = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Γκαρσονιέρα"))
    apt_3 = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="3ος"))
    assert apt_4.id is not None and apt_g.id is not None and apt_3.id is not None
    for apt_rec, name in ((apt_4, "Ιδιοκτήτης 4ου"), (apt_g, "Ιδιοκτήτης Γκ."), (apt_3, "Ιδιοκτήτης 3ου")):
        b_repo.create_unit_owner(
            UnitOwnerRecord(
                organization_id=default_org.id, apartment_id=apt_rec.id, owner_name=name,
                ownership_type="full_ownership", ownership_share_pct=Decimal("100.00"),
                valid_from=date(2025, 1, 1),
            )
        )
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="meter@exp.gr", role="building_admin", scope_type="building", scope_id=bld.id)

    prof = b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id, building_id=bld.id, name="Φυσικό αέριο", code="gas",
            allocation_method="submeter", default_collection_mode="standalone",
        )
    )
    assert prof.id is not None
    m_4 = b_repo.create_submeter(
        SubmeterRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt_4.id, profile_id=prof.id,
            meter_code="GAS-4", unit="hours", initial_reading=Decimal("0"), initial_reading_date=date(2025, 11, 1),
        )
    )
    m_g = b_repo.create_submeter(
        SubmeterRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt_g.id, profile_id=prof.id,
            meter_code="GAS-G", unit="hours", initial_reading=Decimal("0"), initial_reading_date=date(2025, 11, 1),
        )
    )
    prof = b_repo.replace_submeter_participants(
        prof.id,
        (
            SubmeterParticipantRecord(apartment_id=apt_4.id, meter_id=m_4.id),
            SubmeterParticipantRecord(apartment_id=apt_g.id, meter_id=m_g.id),
        ),
        organization_id=default_org.id, building_id=bld.id,
    )
    base_4 = meter_svc.record_initial_reading(organization_id=default_org.id, building_id=bld.id, meter=m_4)
    base_g = meter_svc.record_initial_reading(organization_id=default_org.id, building_id=bld.id, meter=m_g)
    assert base_4.expense_bill_id is None and base_g.expense_bill_id is None

    # Duplicate baseline rejected
    with pytest.raises(ExpenseConflictError):
        meter_svc.record_initial_reading(organization_id=default_org.id, building_id=bld.id, meter=m_4)

    # 1. Preview & issue first settlement (2026-01-18: 132.45 EUR -> 56.07 / 76.38)
    r_jan = {apt_4.public_uuid: Decimal("114.90"), apt_g.public_uuid: Decimal("156.51")}
    pv_jan = svc.preview_metered_expense(
        admin, building_uuid=bld.public_uuid, allocation_profile_uuid=prof.public_uuid,
        bill_type="Εκκαθαριστικός", reading_date=date(2026, 1, 18), amount_base=Decimal("132.45"),
        readings_by_apartment_uuid=r_jan,
    )
    exp_jan, _, snaps_jan = svc.issue_metered_expense(
        admin, building_uuid=bld.public_uuid, allocation_profile_uuid=prof.public_uuid,
        title="Φυσικό αέριο Ιαν 2026", billing_year=2026, billing_month=1, amount_base=Decimal("132.45"),
        reading_bill_type="Εκκαθαριστικός", reading_date=date(2026, 1, 18),
        readings_by_apartment_uuid=r_jan, preview_fingerprint=pv_jan.preview_fingerprint,
    )
    by_apt_jan = {s.apartment_id: s for s in snaps_jan}
    assert by_apt_jan[apt_4.id].allocated_amount == Decimal("56.07")
    assert by_apt_jan[apt_g.id].allocated_amount == Decimal("76.38")
    assert by_apt_jan[apt_4.id].base_reading_id == base_4.id
    assert by_apt_jan[apt_g.id].base_reading_id == base_g.id
    assert all(s.is_frozen for s in snaps_jan)

    # Silent re-issuance onto the same bill is forbidden
    with pytest.raises(ExpenseConflictError):
        meter_svc.issue_metered_snapshots(
            bill=exp_jan.bill, building=bld, profile=prof, bill_type="Εκκαθαριστικός",
            reading_date=date(2026, 1, 18), readings_by_apartment_uuid=r_jan,
        )

    # 2. Tenant change does NOT alter frozen snapshots; next estimate uses Jan 18 base
    b_repo.create_lease(LeaseRecord(organization_id=default_org.id, apartment_id=apt_4.id, tenant_name="Old", start_date=date(2025, 1, 1), end_date=date(2026, 2, 1), monthly_rent=Decimal("500"), is_active=False))
    b_repo.create_lease(LeaseRecord(organization_id=default_org.id, apartment_id=apt_4.id, tenant_name="New", start_date=date(2026, 2, 2), monthly_rent=Decimal("520"), is_active=True))

    r_mar_est = {apt_4.public_uuid: Decimal("145.00"), apt_g.public_uuid: Decimal("214.00")}
    _, _, snaps_mar_est = svc.issue_metered_expense(
        admin, building_uuid=bld.public_uuid, allocation_profile_uuid=prof.public_uuid,
        title="Αέριο Έναντι 13/03", billing_year=2026, billing_month=3, amount_base=Decimal("28.17"),
        reading_bill_type="Έναντι", reading_date=date(2026, 3, 13), readings_by_apartment_uuid=r_mar_est,
    )
    assert {s.apartment_id: s.base_reading_id for s in snaps_mar_est} == {
        apt_4.id: by_apt_jan[apt_4.id].id,
        apt_g.id: by_apt_jan[apt_g.id].id,
    }
    # Settlement on 2026-03-18 MUST compare against Jan 18 settlement, NOT Mar 13 estimate (70.86 / 138.54)
    r_mar_set = {apt_4.public_uuid: Decimal("231.09"), apt_g.public_uuid: Decimal("383.66")}
    _, _, snaps_mar_set = svc.issue_metered_expense(
        admin, building_uuid=bld.public_uuid, allocation_profile_uuid=prof.public_uuid,
        title="Αέριο Εκκαθ 18/03", billing_year=2026, billing_month=3, amount_base=Decimal("209.40"),
        reading_bill_type="Εκκαθαριστικός", reading_date=date(2026, 3, 18), readings_by_apartment_uuid=r_mar_set,
    )
    by_apt_ms = {s.apartment_id: s for s in snaps_mar_set}
    assert by_apt_ms[apt_4.id].base_reading_id == by_apt_jan[apt_4.id].id
    assert by_apt_ms[apt_4.id].allocated_amount == Decimal("70.86")
    assert by_apt_ms[apt_g.id].allocated_amount == Decimal("138.54")

    # 3. Explicit correction creates a new correction bill and leaves original frozen snapshots untouched
    corr_view, _, corr_snaps = svc.correct_metered_expense(
        admin, original_expense_uuid=exp_jan.bill.public_uuid, reason="Reading typo verified",
        reading_bill_type="Εκκαθαριστικός", reading_date=date(2026, 1, 18),
        amount_base=Decimal("132.45"),
        readings_by_apartment_uuid={apt_4.public_uuid: Decimal("120.00"), apt_g.public_uuid: Decimal("160.00")},
    )
    assert corr_view.bill.origin_type == "correction"
    assert corr_view.bill.public_uuid != exp_jan.bill.public_uuid
    assert all(s.expense_bill_id == corr_view.bill.id and s.is_frozen for s in corr_snaps)
    assert all(f"correction_of={exp_jan.bill.public_uuid}" in (s.notes or "") for s in corr_snaps)
    orig_reloaded = b_repo.list_meter_readings_for_building(bld.id, organization_id=default_org.id, expense_bill_id=exp_jan.bill.id)
    assert {s.apartment_id: s.current_reading for s in orig_reloaded} == {
        apt_4.id: Decimal("114.90"),
        apt_g.id: Decimal("156.51"),
    }

    # 4. New participant invalidates stale preview and requires its own baseline reading
    pv_stale = svc.preview_metered_expense(
        admin, building_uuid=bld.public_uuid, allocation_profile_uuid=prof.public_uuid,
        bill_type="Έναντι", reading_date=date(2026, 6, 13), amount_base=Decimal("102.86"),
        readings_by_apartment_uuid={apt_4.public_uuid: Decimal("280.00"), apt_g.public_uuid: Decimal("480.00")},
    )
    m_3 = b_repo.create_submeter(
        SubmeterRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt_3.id, profile_id=prof.id,
            meter_code="GAS-3", unit="hours", initial_reading=Decimal("10.00"), initial_reading_date=date(2026, 4, 1),
        )
    )
    b_repo.replace_submeter_participants(
        prof.id,
        (
            SubmeterParticipantRecord(apartment_id=apt_4.id, meter_id=m_4.id),
            SubmeterParticipantRecord(apartment_id=apt_g.id, meter_id=m_g.id),
            SubmeterParticipantRecord(apartment_id=apt_3.id, meter_id=m_3.id),
        ),
        organization_id=default_org.id, building_id=bld.id,
    )
    with pytest.raises((ExpenseConflictError, ExpenseValidationError)):
        svc.issue_metered_expense(
            admin, building_uuid=bld.public_uuid, allocation_profile_uuid=prof.public_uuid,
            title="Stale preview bill", billing_year=2026, billing_month=6, amount_base=Decimal("102.86"),
            reading_bill_type="Έναντι", reading_date=date(2026, 6, 13),
            readings_by_apartment_uuid={apt_4.public_uuid: Decimal("280.00"), apt_g.public_uuid: Decimal("480.00")},
            preview_fingerprint=pv_stale.preview_fingerprint,
        )
    # Missing baseline for apt_3 rejected
    r_jun_3 = {apt_4.public_uuid: Decimal("280.00"), apt_g.public_uuid: Decimal("480.00"), apt_3.public_uuid: Decimal("25.00")}
    with pytest.raises(ExpenseValidationError):
        svc.preview_metered_expense(
            admin, building_uuid=bld.public_uuid, allocation_profile_uuid=prof.public_uuid,
            bill_type="Έναντι", reading_date=date(2026, 6, 13), amount_base=Decimal("102.86"),
            readings_by_apartment_uuid=r_jun_3,
        )
    # After recording baseline for apt_3, all 3 apartments issue cleanly using their own bases
    base_3 = meter_svc.record_initial_reading(organization_id=default_org.id, building_id=bld.id, meter=m_3)
    pv_jun = svc.preview_metered_expense(
        admin, building_uuid=bld.public_uuid, allocation_profile_uuid=prof.public_uuid,
        bill_type="Έναντι", reading_date=date(2026, 6, 13), amount_base=Decimal("102.86"),
        readings_by_apartment_uuid=r_jun_3,
    )
    assert len(pv_jun.lines) == 3
    _, _, snaps_jun = svc.issue_metered_expense(
        admin, building_uuid=bld.public_uuid, allocation_profile_uuid=prof.public_uuid,
        title="Αέριο 3 μέλη", billing_year=2026, billing_month=6, amount_base=Decimal("102.86"),
        reading_bill_type="Έναντι", reading_date=date(2026, 6, 13), readings_by_apartment_uuid=r_jun_3,
        preview_fingerprint=pv_jun.preview_fingerprint,
    )
    assert {s.apartment_id: s.base_reading_id for s in snaps_jun}[apt_3.id] == base_3.id
    # Old bill still has only 2 frozen snapshots
    assert len(b_repo.list_meter_readings_for_building(bld.id, organization_id=default_org.id, expense_bill_id=exp_jan.bill.id)) == 2


def test_unified_expense_draft_issue_profile_default_and_override(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """Unified expense: profile OR unit, default collection_mode with draft override, issue lock, split & recurring."""
    from app.domain.building import AllocationProfileShareRecord

    svc, ledger_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    bld = b_repo.create_building(BuildingRecord(organization_id=default_org.id, name="Ενιαίο Κτήριο", country_code="GR", base_currency="EUR"))
    assert bld.id is not None
    apt1 = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Α1"))
    apt2 = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Β1"))
    assert apt1.id is not None and apt2.id is not None
    _, bld_admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="uni@exp.gr", role="building_admin", scope_type="building", scope_id=bld.id)
    own_u, owner1 = _create_actor(iam_repo, pwd_svc, org=default_org, email="uniown@exp.gr", role="unit_owner")
    owner_rec = b_repo.create_unit_owner(UnitOwnerRecord(organization_id=default_org.id, apartment_id=apt1.id, user_id=own_u.id, owner_name="Owner A1", ownership_type="full_ownership", ownership_share_pct=Decimal("100.00")))
    b_repo.create_unit_owner(UnitOwnerRecord(organization_id=default_org.id, apartment_id=apt2.id, owner_name="Owner B1", ownership_type="full_ownership", ownership_share_pct=Decimal("100.00")))

    prof_standalone = b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id, building_id=bld.id, name="Κοινό Αέριο", code="shared_gas",
            allocation_method="equal", default_collection_mode="standalone",
            shares=(AllocationProfileShareRecord(apartment_id=apt1.id, share_value=Decimal("500")), AllocationProfileShareRecord(apartment_id=apt2.id, share_value=Decimal("500"))),
        )
    )
    prof_monthly = b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id, building_id=bld.id, name="Καθαρισμός", code="cleaning",
            allocation_method="equal", default_collection_mode="common_charges",
            shares=(AllocationProfileShareRecord(apartment_id=apt1.id, share_value=Decimal("500")), AllocationProfileShareRecord(apartment_id=apt2.id, share_value=Decimal("500"))),
        )
    )

    # Reject specifying both profile and apartment
    with pytest.raises(ExpenseValidationError):
        svc.create_expense(
            bld_admin, building_uuid=bld.public_uuid, title="Αμφίσημη",
            billing_year=2026, billing_month=12, amount_base=Decimal("100.00"), bill_date=date(2026, 12, 1),
            allocation_profile_uuid=prof_monthly.public_uuid, apartment_uuid=apt1.public_uuid,
        )

    # Draft inherits profile default_collection_mode='standalone' with NO statement and NO allocations yet
    draft = svc.create_expense(
        bld_admin, building_uuid=bld.public_uuid, title="Πρόχειρη Δαπάνη",
        billing_year=2026, billing_month=12, amount_base=Decimal("100.00"), bill_date=date(2026, 12, 5),
        allocation_profile_uuid=prof_standalone.public_uuid, status="draft",
    )
    assert draft.collection_mode == "standalone"
    assert draft.bill.status == "draft"
    assert draft.bill.issued_at is None
    assert draft.bill.common_charge_statement_id is None
    assert draft.allocations == ()

    # Change collection_mode before issuance (standalone -> common_charges)
    switched = svc.update_expense(bld_admin, draft.bill.public_uuid, collection_mode="common_charges")
    assert switched.collection_mode == "common_charges"
    assert switched.bill.status == "draft"
    assert switched.bill.common_charge_statement_id is None

    # Issue attaches monthly statement and locks collection_mode
    issued = svc.issue_expense(bld_admin, switched.bill.public_uuid)
    assert issued.bill.status == "issued"
    assert issued.bill.issued_at is not None
    assert issued.bill.common_charge_statement_id is not None
    with pytest.raises(ExpenseConflictError):
        svc.issue_expense(bld_admin, issued.bill.public_uuid)
    with pytest.raises(ExpenseValidationError):
        svc.update_expense(bld_admin, issued.bill.public_uuid, collection_mode="standalone")

    # Override common_charges profile to standalone draft, then issue -> creates standalone allocations
    ov_draft = svc.create_expense(
        bld_admin, building_uuid=bld.public_uuid, title="Αυτοτελής Παράκαμψη",
        billing_year=2026, billing_month=12, amount_base=Decimal("80.00"), bill_date=date(2026, 12, 6),
        allocation_profile_uuid=prof_monthly.public_uuid, collection_mode="standalone",
        payer_responsibility="owner", status="draft",
    )
    assert ov_draft.collection_mode == "standalone"
    assert ov_draft.allocations == ()
    ov_issued = svc.issue_expense(bld_admin, ov_draft.bill.public_uuid)
    assert ov_issued.bill.status == "issued"
    assert ov_issued.bill.common_charge_statement_id is None
    assert len(ov_issued.allocations) == 2
    assert sorted(a.amount_due for a in ov_issued.allocations) == [Decimal("40.00"), Decimal("40.00")]

    # Filter by collection_mode
    only_standalone = svc.list_expenses(bld_admin, building_uuid=bld.public_uuid, collection_mode="standalone")
    assert [v.bill.public_uuid for v in only_standalone] == [ov_issued.bill.public_uuid]

    # Split rejects mismatched collection_mode line
    with pytest.raises(ExpenseValidationError):
        svc.split_expense(
            bld_admin, expense_uuid=ov_issued.bill.public_uuid,
            lines=[
                ExpenseSplitLineSpec(title="A", amount_base=Decimal("40.00"), collection_mode="common_charges"),
                ExpenseSplitLineSpec(title="B", amount_base=Decimal("40.00")),
            ],
        )

    # Recurring keeps collection_mode and creates draft occurrences
    rec = svc.generate_recurring(bld_admin, source_expense_uuid=issued.bill.public_uuid, interval_months=1, end_year=2027, end_month=1)
    assert len(rec) == 1
    assert rec[0].bill.status == "draft"
    assert rec[0].bill.issued_at is None
    assert rec[0].collection_mode == "common_charges"

    # Ownership-silo standalone bill sets silo='ownership' and beneficiary_unit_owner_id
    own_bill = svc.create_expense(
        owner1, building_uuid=bld.public_uuid, apartment_uuid=apt1.public_uuid,
        title="Επισκευή Ιδιοκτήτη", billing_year=2026, billing_month=12,
        amount_base=Decimal("60.00"), bill_date=date(2026, 12, 7), collection_mode="standalone",
    )
    assert own_bill.bill.silo == "ownership"
    assert own_bill.bill.beneficiary_type == "unit_owner"
    assert own_bill.bill.beneficiary_unit_owner_id == owner_rec.id
    assert ledger_repo.get_expense_bill_by_uuid(own_bill.bill.public_uuid, organization_id=default_org.id) is not None


def test_provider_payments_partial_70_30_personal_third_party_and_reversal(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """Manual §2: 100€ bill with 70€ + 30€ stays unpaid until 100€, leaves tenant debts untouched, supports third-party credit & reversal."""
    from app.domain.building import AllocationProfileShareRecord, LeasePayerRecord, LeaseRecord
    from app.domain.ledger import FinancialRelationshipKey
    from app.repositories.finance_repo import SQLAlchemyFinanceRepository

    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)
    finance_repo = SQLAlchemyFinanceRepository(db_session)
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    svc = ExpenseService(
        ledger_repo=ledger_repo,
        building_repo=b_repo,
        iam_repo=iam_repo,
        finance_repo=finance_repo,
        data_dir=tmp_path,
        now_fn=lambda: FIXED_NOW,
    )
    bld = b_repo.create_building(BuildingRecord(organization_id=default_org.id, name="Ευδόξου Πάροχος", country_code="GR", base_currency="EUR"))
    assert bld.id is not None
    apt1 = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Α1"))
    assert apt1.id is not None
    admin_u, bld_admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="provadmin@exp.gr", role="building_admin", scope_type="building", scope_id=bld.id)
    own_u, owner1 = _create_actor(iam_repo, pwd_svc, org=default_org, email="provown@exp.gr", role="unit_owner")
    owner_rec = b_repo.create_unit_owner(UnitOwnerRecord(organization_id=default_org.id, apartment_id=apt1.id, user_id=own_u.id, owner_name="Owner A1", ownership_type="full_ownership", ownership_share_pct=Decimal("100.00")))
    assert owner_rec.id is not None
    lease = b_repo.create_lease(LeaseRecord(organization_id=default_org.id, apartment_id=apt1.id, tenant_name="Tenant A1", start_date=date(2026, 1, 1), monthly_rent=Decimal("300.00")))
    assert lease.id is not None
    lp = b_repo.create_lease_payer(LeasePayerRecord(organization_id=default_org.id, lease_id=lease.id, payer_name="Tenant A1", payer_role="primary_tenant", split_type="percentage", split_value=Decimal("100.00"), is_active=True))
    assert lp.id is not None
    prof = b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id, building_id=bld.id, name="Αέριο", code="gas_prov",
            allocation_method="equal", default_collection_mode="standalone",
            shares=(AllocationProfileShareRecord(apartment_id=apt1.id, share_value=Decimal("1000")),),
        )
    )

    # 1. Standalone 100€ bill creates tenant receivable of 100.00
    bill_view = svc.create_expense(
        bld_admin, building_uuid=bld.public_uuid, title="ΔΕΗ 100€",
        billing_year=2026, billing_month=12, amount_base=Decimal("100.00"), bill_date=date(2026, 12, 1),
        allocation_profile_uuid=prof.public_uuid, collection_mode="standalone", payer_responsibility="tenant", status="issued",
    )
    assert bill_view.bill.id is not None
    assert ledger_repo.get_specific_bill_outstanding(bill_view.bill.id, organization_id=default_org.id) == Decimal("100.00")

    # 2. Partial manager_personal payment of 70€ -> unpaid with 30€ outstanding; tenant receivable untouched
    p1 = svc.record_provider_payment(
        bld_admin, bill_view.bill.public_uuid,
        payment_date=date(2026, 12, 5), amount=Decimal("70.00"),
        funding_source="manager_personal", payer_name="Διαχειριστής", paid_by_user_id=admin_u.id,
        idempotency_key="prov-70",
    )
    assert p1.payment.funding_source == "manager_personal"
    # Idempotent replay returns same record
    p1_replay = svc.record_provider_payment(
        bld_admin, bill_view.bill.public_uuid,
        payment_date=date(2026, 12, 5), amount=Decimal("70.00"),
        funding_source="manager_personal", payer_name="Διαχειριστής", paid_by_user_id=admin_u.id,
        idempotency_key="prov-70",
    )
    assert p1_replay.payment.public_uuid == p1.payment.public_uuid
    # Idempotency conflict with different amount rejected
    with pytest.raises(ExpenseConflictError):
        svc.record_provider_payment(
            bld_admin, bill_view.bill.public_uuid,
            payment_date=date(2026, 12, 5), amount=Decimal("60.00"),
            funding_source="manager_personal", idempotency_key="prov-70",
        )
    s70 = svc.list_provider_payments(bld_admin, bill_view.bill.public_uuid)
    assert s70.paid_amount == Decimal("70.00")
    assert s70.outstanding_amount == Decimal("30.00")
    assert s70.status == "unpaid"
    assert s70.funding_totals == {"manager_personal": Decimal("70.00")}
    assert svc.get_expense(bld_admin, bill_view.bill.public_uuid).bill.provider_paid_date is None
    assert ledger_repo.get_specific_bill_outstanding(bill_view.bill.id, organization_id=default_org.id) == Decimal("100.00")

    # Overpayment above remaining 30€ rejected
    with pytest.raises(ExpenseValidationError):
        svc.record_provider_payment(
            bld_admin, bill_view.bill.public_uuid,
            payment_date=date(2026, 12, 6), amount=Decimal("31.00"), funding_source="building_bank",
        )

    # 3. Remaining 30€ payment from building_cash -> paid (70 + 30 = 100), tenant receivable STILL 100€
    p2 = svc.record_provider_payment(
        bld_admin, bill_view.bill.public_uuid,
        payment_date=date(2026, 12, 10), amount=Decimal("30.00"), funding_source="building_cash",
    )
    s100 = svc.list_provider_payments(bld_admin, bill_view.bill.public_uuid)
    assert s100.paid_amount == Decimal("100.00")
    assert s100.outstanding_amount == Decimal("0.00")
    assert s100.status == "paid"
    assert s100.funding_totals == {"manager_personal": Decimal("70.00"), "building_cash": Decimal("30.00")}
    assert svc.get_expense(bld_admin, bill_view.bill.public_uuid).bill.provider_paid_date == date(2026, 12, 10)
    assert ledger_repo.get_specific_bill_outstanding(bill_view.bill.id, organization_id=default_org.id) == Decimal("100.00")

    # 4. Append-only reversal of 30€ returns status to unpaid (70 paid, 30 outstanding) & records LedgerReversal
    rev = svc.reverse_provider_payment(
        bld_admin, bill_view.bill.public_uuid, p2.payment.public_uuid,
        reason="Λάθος ημερομηνία απόδειξης", idempotency_key="rev-30",
    )
    assert rev.is_reversal is True
    assert rev.reverses_payment_uuid == p2.payment.public_uuid
    s_after_rev = svc.list_provider_payments(bld_admin, bill_view.bill.public_uuid)
    assert s_after_rev.paid_amount == Decimal("70.00")
    assert s_after_rev.outstanding_amount == Decimal("30.00")
    assert s_after_rev.status == "unpaid"
    assert s_after_rev.funding_totals == {"manager_personal": Decimal("70.00")}
    assert svc.get_expense(bld_admin, bill_view.bill.public_uuid).bill.provider_paid_date is None
    assert len(finance_repo.list_reversal_entries(organization_id=default_org.id, original_entity_type="provider_payment", original_entity_uuid=p2.payment.public_uuid)) == 1
    # Double reversal & reversing a reversal are blocked
    with pytest.raises(ExpenseConflictError):
        svc.reverse_provider_payment(bld_admin, bill_view.bill.public_uuid, p2.payment.public_uuid, reason="Again")
    with pytest.raises(ExpenseValidationError):
        svc.reverse_provider_payment(bld_admin, bill_view.bill.public_uuid, rev.payment.public_uuid, reason="Meta")

    # 5. Recognized third_party expense in OWNERSHIP_SILO creates linked CreditSourceRecord
    own_bill = svc.create_expense(
        owner1, building_uuid=bld.public_uuid, apartment_uuid=apt1.public_uuid,
        title="Επισκευή Ιδιοκτήτη 100€", billing_year=2026, billing_month=12,
        amount_base=Decimal("100.00"), bill_date=date(2026, 12, 8), collection_mode="standalone",
    )
    with pytest.raises(ExpenseValidationError):
        svc.record_provider_payment(
            owner1, own_bill.bill.public_uuid,
            payment_date=date(2026, 12, 9), amount=Decimal("100.00"), funding_source="third_party",
        )
    rel = FinancialRelationshipKey(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt1.id,
        payer_responsibility="tenant", payer_role="primary_tenant", silo="ownership",
        beneficiary_type="unit_owner", beneficiary_id=owner_rec.id, currency="EUR",
        lease_id=lease.id, lease_payer_id=lp.id,
    )
    p_tp = svc.record_provider_payment(
        owner1, own_bill.bill.public_uuid,
        payment_date=date(2026, 12, 9), amount=Decimal("100.00"),
        funding_source="third_party", payer_name="Tenant A1",
        idempotency_key="tp-100", credit_relationship=rel,
    )
    assert p_tp.credit_source_uuid is not None
    credit = finance_repo.get_credit_source_by_uuid(p_tp.credit_source_uuid, organization_id=default_org.id)
    assert credit is not None and credit.source_type == "third_party_expense" and credit.original_amount == Decimal("100.00")
    assert finance_repo.get_available_credit_balance(organization_id=default_org.id, relationship=rel) == Decimal("100.00")
    # Reversing third-party payment with credit_source reversal zeroes available credit
    rev_tp = svc.reverse_provider_payment(
        owner1, own_bill.bill.public_uuid, p_tp.payment.public_uuid,
        reason="Ακύρωση τιμολογίου", reverse_credit_source_uuid=p_tp.credit_source_uuid,
    )
    assert rev_tp.credit_source_uuid is not None
    assert finance_repo.get_available_credit_balance(organization_id=default_org.id, relationship=rel) == Decimal("0.00")
    # Cross-silo building_admin cannot access ownership-silo provider payments (Zero Enumeration)
    with pytest.raises(SiloAccessDeniedError):
        svc.list_provider_payments(bld_admin, own_bill.bill.public_uuid)


def test_oil_purchase_linked_bill_409_guards_and_metadata_edit_preserves_allocations(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """ExpenseService enforces 409 on delete/split/structural edits of OilPurchase-linked bills."""
    from app.domain.building import AllocationProfileShareRecord, LeasePayerRecord, LeaseRecord
    from app.services import OilService

    svc, ledger_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    oil_svc = OilService(
        building_repo=b_repo, iam_repo=iam_repo, ledger_repo=ledger_repo, now_fn=lambda: FIXED_NOW
    )
    bld = b_repo.create_building(
        BuildingRecord(
            organization_id=default_org.id, name="Πετρέλαιο 409", country_code="GR",
            base_currency="EUR", module_overrides={"has_oil_tank": True},
        )
    )
    assert bld.id is not None
    apt1 = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Α1"))
    apt2 = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Β1"))
    assert apt1.id is not None and apt2.id is not None
    prof = b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id, building_id=bld.id, name="Θέρμανση", code="heating", is_default=True,
            shares=(
                AllocationProfileShareRecord(apartment_id=apt1.id, share_value=Decimal("600")),
                AllocationProfileShareRecord(apartment_id=apt2.id, share_value=Decimal("400")),
            ),
        )
    )
    lease = b_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id, apartment_id=apt1.id, tenant_name="Μισθωτής Α1",
            start_date=date(2026, 1, 1), monthly_rent=Decimal("500.00"), is_active=True,
        )
    )
    assert lease.id is not None
    b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=lease.id, payer_name="Μισθωτής Α1",
            payer_role="primary_tenant", charge_category="all", split_type="percentage", split_value=Decimal("100.00"),
        )
    )
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apt2.id, owner_name="Ιδιοκτήτης Β1",
            ownership_type="full_ownership", ownership_share_pct=Decimal("100.00"),
        )
    )
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="oil409@exp.gr", role="org_admin")

    # Custom-weighted purchase (allocation_profile_id=None) with 1 linked ExpenseBill
    created = oil_svc.create_oil_purchase(
        admin, bld.public_uuid, purchase_date=date(2026, 12, 5), liters=Decimal("500"),
        price_per_liter=Decimal("1.00"),
        custom_weights={apt1.public_uuid: Decimal("70"), apt2.public_uuid: Decimal("30")},
    )
    assert created.purchase.expense_bill_id is not None
    linked_bill = ledger_repo.get_expense_bill_by_id(created.purchase.expense_bill_id, organization_id=default_org.id)
    assert linked_bill is not None
    before_allocs = ledger_repo.list_expense_allocations(organization_id=default_org.id, expense_bill_id=linked_bill.id)
    assert len(before_allocs) == 2

    # 1. Direct delete rejected (409)
    with pytest.raises(ExpenseConflictError) as exc_del:
        svc.delete_expense(admin, linked_bill.public_uuid)
    assert exc_del.value.http_status == 409

    # 2. Direct split rejected (409)
    with pytest.raises(ExpenseConflictError) as exc_split:
        svc.split_expense(
            admin, expense_uuid=linked_bill.public_uuid,
            lines=[ExpenseSplitLineSpec(title="A", amount_base=Decimal("250.00")), ExpenseSplitLineSpec(title="B", amount_base=Decimal("250.00"))],
        )
    assert exc_split.value.http_status == 409

    # 3. Direct changes to amount_base, allocation_profile_uuid, apartment_uuid, or collection_mode rejected (409) even with manual_override=True
    for bad_kwargs in (
        {"amount_base": Decimal("600.00"), "manual_override": True},
        {"allocation_profile_uuid": prof.public_uuid, "manual_override": True},
        {"apartment_uuid": apt1.public_uuid, "manual_override": True},
        {"collection_mode": "common_charges", "manual_override": True},
    ):
        with pytest.raises(ExpenseConflictError) as exc_upd:
            svc.update_expense(admin, linked_bill.public_uuid, **bad_kwargs)
        assert exc_upd.value.http_status == 409

    # 4. Non-structural metadata edit (notes) succeeds and preserves OilService-managed custom allocations
    updated = svc.update_expense(admin, linked_bill.public_uuid, notes="Invoice copy received")
    assert updated.bill.notes == "Invoice copy received"
    assert updated.bill.amount_base == Decimal("500.00")
    after_allocs = ledger_repo.list_expense_allocations(organization_id=default_org.id, expense_bill_id=linked_bill.id)
    assert [(a.apartment_id, a.amount_due) for a in after_allocs] == [(a.apartment_id, a.amount_due) for a in before_allocs]
