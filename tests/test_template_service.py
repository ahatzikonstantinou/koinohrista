"""Unit, 3-Silo RBAC, cascade loading, combined preview, and AST purity tests for ``TemplateService``."""

from __future__ import annotations

import ast
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import ModuleType

import pytest
from sqlalchemy.orm import Session

from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import (
    IamOrganizationRecord,
    IamUserRecord,
    IamUserRoleRecord,
)
from app.domain.ledger import ExpenseBillRecord
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.iam.subscription_guard import SubscriptionRequiredError
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    SQLAlchemyLedgerRepository,
)
from app.routers._data_io_pdf import (
    load_lease_notice_document,
    load_lease_receipt_document,
)
from app.repositories.rent_repo import SQLAlchemyRentRepository
from app.services import (
    TemplateService,
    TemplateValidationError,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SERVICE_PATH = PROJECT_ROOT / "app" / "services" / "template_service.py"
PREVIEW_PATH = PROJECT_ROOT / "app" / "services" / "_template_preview.py"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette")


def _seed_template_world(db_session: Session) -> dict:
    iam_repo = SQLAlchemyIAMRepository(db_session)
    bld_repo = SQLAlchemyBuildingRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)

    org = iam_repo.create_organization(
        IamOrganizationRecord(name="Template Org", subscription_status="active")
    )
    assert org.id is not None

    org_admin = iam_repo.create_user(IamUserRecord(email="orgadmin@tpl.test"))
    bld_admin = iam_repo.create_user(IamUserRecord(email="bldadmin@tpl.test"))
    owner_user = iam_repo.create_user(IamUserRecord(email="owner@tpl.test"))
    dual_user = iam_repo.create_user(IamUserRecord(email="dual@tpl.test"))
    tenant_user = iam_repo.create_user(IamUserRecord(email="tenant@tpl.test"))
    ro_owner = iam_repo.create_user(IamUserRecord(email="ro@tpl.test"))

    for usr, role in (
        (org_admin, "org_admin"),
        (bld_admin, "building_admin"),
        (owner_user, "unit_owner"),
        (dual_user, "building_admin"),
        (dual_user, "unit_owner"),
        (tenant_user, "tenant"),
    ):
        assert usr.id is not None
        iam_repo.grant_user_role(
            IamUserRoleRecord(
                organization_id=org.id,
                user_id=usr.id,
                role=role,
                scope_type="organization",
            )
        )
    assert ro_owner.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=ro_owner.id,
            role="unit_owner",
            scope_type="organization",
            is_read_only=True,
        )
    )

    service = TemplateService(iam_repo, bld_repo, ledger_repo)
    return {
        "iam_repo": iam_repo,
        "bld_repo": bld_repo,
        "ledger_repo": ledger_repo,
        "org": org,
        "org_admin": org_admin,
        "bld_admin": bld_admin,
        "owner_user": owner_user,
        "dual_user": dual_user,
        "tenant_user": tenant_user,
        "ro_owner": ro_owner,
        "service": service,
    }


def _actor(org: IamOrganizationRecord, user: IamUserRecord, role: str) -> ActorContext:
    return ActorContext(
        user_uuid=user.public_uuid,
        organization_uuid=org.public_uuid,
        active_role=role,
    )


def test_template_service_ast_purity_and_size() -> None:
    for path in (SERVICE_PATH, PREVIEW_PATH):
        source = path.read_text(encoding="utf-8")
        assert len(source.splitlines()) <= 500, f"{path.name} has {len(source.splitlines())} lines"
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(FORBIDDEN_PREFIXES), f"Forbidden import: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(FORBIDDEN_PREFIXES), f"Forbidden import: {node.module}"


def test_3_silo_authorization_and_dual_role(db_session: Session) -> None:
    w = _seed_template_world(db_session)
    svc: TemplateService = w["service"]
    org: IamOrganizationRecord = w["org"]

    bld_actor = _actor(org, w["bld_admin"], "building_admin")
    owner_actor = _actor(org, w["owner_user"], "unit_owner")
    dual_actor = _actor(org, w["dual_user"], "building_admin")
    tenant_actor = _actor(org, w["tenant_user"], "tenant")
    ro_actor = _actor(org, w["ro_owner"], "unit_owner")
    org_actor = _actor(org, w["org_admin"], "org_admin")

    # building_admin -> notice allowed, receipt denied
    assert svc.get_template(bld_actor, "notice", lang="el").template_key == "notice"
    with pytest.raises(SiloAccessDeniedError):
        svc.get_template(bld_actor, "receipt", lang="el")
    with pytest.raises(SiloAccessDeniedError):
        svc.save_template(bld_actor, "receipt", custom_body="<p>Blocked</p>")

    # unit_owner -> receipt allowed, notice denied
    assert svc.get_template(owner_actor, "receipt", lang="el").template_key == "receipt"
    with pytest.raises(SiloAccessDeniedError):
        svc.get_template(owner_actor, "notice", lang="el")
    with pytest.raises(SiloAccessDeniedError):
        svc.save_template(owner_actor, "notice", custom_body="<p>Blocked</p>")

    # Dual-Role -> both notice and receipt allowed regardless of active_role
    assert svc.get_template(dual_actor, "notice", lang="el").template_key == "notice"
    assert svc.get_template(dual_actor, "receipt", lang="el").template_key == "receipt"

    # org_admin -> both allowed
    assert svc.get_template(org_actor, "notice", lang="en").lang == "en"
    assert svc.get_template(org_actor, "receipt", lang="en").lang == "en"

    # tenant & read-only write denied
    with pytest.raises(SiloAccessDeniedError):
        svc.get_template(tenant_actor, "receipt")
    assert svc.get_template(ro_actor, "receipt").template_key == "receipt"
    with pytest.raises(SiloAccessDeniedError):
        svc.save_template(ro_actor, "receipt", custom_body="<p>RO</p>")

    # Invalid template_key
    with pytest.raises(TemplateValidationError):
        svc.get_template(org_actor, "unknown")


def test_template_cascade_save_reset_and_audit_logs(db_session: Session) -> None:
    w = _seed_template_world(db_session)
    svc: TemplateService = w["service"]
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    bld_repo: SQLAlchemyBuildingRepository = w["bld_repo"]
    org: IamOrganizationRecord = w["org"]
    assert org.id is not None

    bld = bld_repo.create_building(
        BuildingRecord(organization_id=org.id, name="Αθηνάς 10", address="Αθηνάς 10", city="Αθήνα")
    )
    org_actor = _actor(org, w["org_admin"], "org_admin")
    owner_actor = _actor(org, w["owner_user"], "unit_owner")

    # 1. Default before any saves
    default_view = svc.get_template(org_actor, "notice", lang="el")
    assert default_view.is_customized is False
    assert default_view.scope_type == "default"
    notice_keys = {item["key"] for item in default_view.placeholder_catalog}
    assert "utilities_summary_line" in notice_keys
    assert "credit_applied_amount" in notice_keys
    assert "rent_monthly_amount" not in notice_keys
    assert "surplus_credit_amount" not in notice_keys
    receipt_view = svc.get_template(org_actor, "receipt", lang="el")
    receipt_keys = {item["key"] for item in receipt_view.placeholder_catalog}
    assert len(receipt_keys) >= 30
    assert "payment_targets_table" in receipt_keys
    assert "surplus_credit_amount" in receipt_keys

    # 2. Save organization-level notice
    saved_org = svc.save_template(
        org_actor,
        "notice",
        lang="el",
        custom_title="Org Notice",
        custom_body="<p>Org {{salutation_accusative}}</p>",
        custom_css="body { color: #123456; }",
    )
    assert saved_org.is_customized is True
    assert saved_org.scope_type == "organization"
    assert svc.get_template(org_actor, "notice", lang="el", building_uuid=bld.public_uuid).custom_title == "Org Notice"

    # 3. Save building-level override -> takes precedence over organization
    saved_bld = svc.save_template(
        org_actor,
        "notice",
        lang="el",
        building_uuid=bld.public_uuid,
        custom_title="Building Notice",
        custom_body="<p>Building {{apartment_name}}</p>",
    )
    assert saved_bld.scope_type == "building"
    assert saved_bld.scope_uuid == bld.public_uuid
    assert svc.get_template(org_actor, "notice", lang="el", building_uuid=bld.public_uuid).custom_title == "Building Notice"

    # 4. Reset building-level override -> falls back to organization
    after_reset = svc.reset_template(org_actor, "notice", lang="el", building_uuid=bld.public_uuid)
    assert after_reset.scope_type == "organization"
    assert after_reset.custom_title == "Org Notice"

    # 5. Owner-level receipt override
    saved_owner = svc.save_template(
        owner_actor,
        "receipt",
        lang="el",
        custom_title="My Owner Receipt",
        custom_body="<p>Owner {{rent_paid_amount}}</p>",
    )
    assert saved_owner.scope_type == "owner"
    assert saved_owner.scope_uuid == w["owner_user"].public_uuid

    audits = iam_repo.list_audit_logs(org.id)
    actions = [a.action for a in audits]
    assert "document_template_saved" in actions
    assert "document_template_reset" in actions


def test_combined_receipt_preview_empty_db_and_real_data(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = _seed_template_world(db_session)
    svc: TemplateService = w["service"]
    bld_repo: SQLAlchemyBuildingRepository = w["bld_repo"]
    ledger_repo: SQLAlchemyLedgerRepository = w["ledger_repo"]
    org: IamOrganizationRecord = w["org"]
    assert org.id is not None

    dual_actor = _actor(org, w["dual_user"], "building_admin")

    # Empty DB -> demo data synthesized, 1-page combined Receipt (Rent + Common Charges)
    html_preview = svc.render_template_preview(
        dual_actor,
        "receipt",
        lang="el",
        combined_mode=True,
        fmt="html",
    )
    assert html_preview.used_demo_data is True
    assert isinstance(html_preview.content, str)
    assert "Μαρία Παπαδοπούλου" in html_preview.content
    assert "Καθαρισμός &amp; Φωτισμός Κοινοχρήστων" in html_preview.content
    assert "550,00 €" in html_preview.content
    assert "15,00 €" in html_preview.content
    assert "payment-targets" in html_preview.content

    # PDF preview via mocked WeasyPrint
    class _FakeHTML:
        def __init__(self, string: str, base_url: str | None = None):
            self.string = string

        def write_pdf(self) -> bytes:
            return b"%PDF-1.4\n%combined-preview\n"

    fake_weasy = ModuleType("weasyprint")
    fake_weasy.HTML = _FakeHTML
    monkeypatch.setitem(sys.modules, "weasyprint", fake_weasy)

    pdf_preview = svc.render_template_preview(
        dual_actor,
        "receipt",
        lang="en",
        custom_title="Dual Role Combined Preview",
        combined_mode=True,
        fmt="pdf",
    )
    assert pdf_preview.media_type == "application/pdf"
    assert isinstance(pdf_preview.content, bytes)
    assert pdf_preview.content.startswith(b"%PDF-1.4")

    # Real building + apartment + lease + bill -> used_demo_data=False
    bld = bld_repo.create_building(
        BuildingRecord(organization_id=org.id, name="Σόλωνος 50", address="Σόλωνος 50", city="Αθήνα")
    )
    assert bld.id is not None
    apt = bld_repo.create_apartment(
        ApartmentRecord(organization_id=org.id, building_id=bld.id, name="Δ2")
    )
    assert apt.id is not None
    bld_repo.create_lease(
        LeaseRecord(
            organization_id=org.id,
            apartment_id=apt.id,
            tenant_name="Ελένη Κώστα",
            start_date=date(2025, 1, 1),
            monthly_rent=Decimal("680.00"),
            salutation_gender="κυρία",
        )
    )
    today = date.today()
    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org.id,
            building_id=bld.id,
            title="ΔΕΗ Κλιμακοστασίου",
            billing_year=today.year,
            billing_month=today.month,
            amount_base=Decimal("42.00"),
            collection_mode="common_charges",
            status="issued",
            silo="building",
        )
    )
    real_preview = svc.render_template_preview(
        dual_actor,
        "notice",
        lang="el",
        building_uuid=bld.public_uuid,
        fmt="html",
    )
    assert real_preview.used_demo_data is False
    assert isinstance(real_preview.content, str)
    assert "Ελένη Κώστα" in real_preview.content
    assert "ΔΕΗ Κλιμακοστασίου" in real_preview.content


def test_data_io_pdf_loaders_apply_custom_templates_via_cascade(
    db_session: Session, record_verified_november_rent,
) -> None:
    w = _seed_template_world(db_session)
    svc: TemplateService = w["service"]
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    bld_repo: SQLAlchemyBuildingRepository = w["bld_repo"]
    ledger_repo: SQLAlchemyLedgerRepository = w["ledger_repo"]
    org: IamOrganizationRecord = w["org"]
    assert org.id is not None

    bld = bld_repo.create_building(
        BuildingRecord(organization_id=org.id, name="Ερμού 1", address="Ερμού 1", city="Αθήνα")
    )
    assert bld.id is not None
    apt = bld_repo.create_apartment(
        ApartmentRecord(organization_id=org.id, building_id=bld.id, name="Α1")
    )
    assert apt.id is not None
    bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org.id,
            apartment_id=apt.id,
            user_id=w["owner_user"].id,
            owner_name="Unit Owner",
            ownership_share_pct=Decimal("100.00"),
        )
    )
    lease = bld_repo.create_lease(
        LeaseRecord(
            organization_id=org.id,
            apartment_id=apt.id,
            tenant_name="Νίκος Αλεξίου",
            start_date=date(2025, 1, 1),
            monthly_rent=Decimal("500.00"),
        )
    )

    payer = bld_repo.create_lease_payer(LeasePayerRecord(
        organization_id=org.id, lease_id=lease.id, payer_name=lease.tenant_name,
    ))
    record_verified_november_rent(bld, lease, payer, Decimal("500.00"))

    org_actor = _actor(org, w["org_admin"], "org_admin")
    owner_actor = _actor(org, w["owner_user"], "unit_owner")
    svc.save_template(
        org_actor,
        "notice",
        lang="el",
        building_uuid=bld.public_uuid,
        custom_title="Custom Building Notice",
        custom_body="<p>Custom Notice {{tenant_name}}</p>",
    )
    svc.save_template(
        owner_actor,
        "receipt",
        lang="el",
        custom_title="Custom Owner Receipt",
        custom_body="<p>Custom Receipt {{rent_paid_amount}}</p>",
    )

    receipt_doc = load_lease_receipt_document(
        lease_uuid=lease.public_uuid,
        org_id=org.id,
        actor=owner_actor,
        iam_repo=iam_repo,
        building_repo=bld_repo,
        ledger_repo=ledger_repo,
        rent_repo=SQLAlchemyRentRepository(db_session),
        policy_engine=SiloPolicyEngine(iam_repo, bld_repo),
        year=2026,
        month=11,
        lang="el",
    )
    assert receipt_doc.custom_title == "Custom Owner Receipt"
    assert receipt_doc.custom_body == "<p>Custom Receipt {{rent_paid_amount}}</p>"

    notice_doc = load_lease_notice_document(
        lease_uuid=lease.public_uuid,
        org_id=org.id,
        actor=org_actor,
        iam_repo=iam_repo,
        building_repo=bld_repo,
        ledger_repo=ledger_repo,
        year=2026,
        month=11,
        lang="el",
    )
    assert notice_doc.custom_title == "Custom Building Notice"
    assert notice_doc.custom_body == "<p>Custom Notice {{tenant_name}}</p>"


def test_subscription_guard_blocks_template_writes_in_saas_expired(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = _seed_template_world(db_session)
    svc: TemplateService = w["service"]
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    org: IamOrganizationRecord = w["org"]
    assert org.id is not None

    monkeypatch.setenv("DEPLOYMENT_MODE", "saas")
    iam_repo.update_organization(
        IamOrganizationRecord(
            id=org.id,
            public_uuid=org.public_uuid,
            name=org.name,
            is_active=True,
            subscription_status="expired",
            current_period_ends_at=datetime.now(timezone.utc) - timedelta(days=5),
        )
    )
    org_actor = _actor(org, w["org_admin"], "org_admin")
    # Read & preview still allowed
    assert svc.get_template(org_actor, "notice").template_key == "notice"
    # Write blocked with HTTP 402 SubscriptionRequiredError
    with pytest.raises(SubscriptionRequiredError):
        svc.save_template(org_actor, "notice", custom_title="Blocked")
    with pytest.raises(SubscriptionRequiredError):
        svc.reset_template(org_actor, "notice")
