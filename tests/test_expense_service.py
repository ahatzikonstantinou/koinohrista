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
    for filename in ("expense_service.py", "_expense_files.py"):
        path = SERVICES_DIR / filename
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) < 450, f"{filename} has {len(lines)} lines (limit 450)"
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
