"""Unit, 3-Silo security, Zero Dead UI, Quota state, and AST purity tests for `app/presenters/ingestion.py`."""

from __future__ import annotations

import ast
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.domain.building import (
    AllocationProfileRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import (
    IamEmergencyDelegationRecord,
    IamUserRecord,
    IamUserRoleRecord,
)
from app.domain.ingestion import (
    APARTMENT_OCR_MONTHLY_LIMIT,
    BUILDING_OCR_MONTHLY_LIMIT,
    BillIngestionJobRecord,
)
from app.engines import EngineValidationError
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.ingestion.file_guards import FileGuardResult
from app.plugins.ocr import (
    DisabledOcrProvider,
    LocalOcrProvider,
    OcrExtractionResult,
)
from app.presenters import (
    OCR_QUOTA_WARNING_THRESHOLD,
    IngestionContextViewModel,
    IngestionPresenter,
    OcrQuotaBadgeViewModel,
    resolve_ocr_quota_state,
)
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    SQLAlchemyIngestionRepository,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
INGESTION_PRESENTER_FILE = ROOT_DIR / "app" / "presenters" / "ingestion.py"
FORBIDDEN_PREFIXES = (
    "sqlalchemy",
    "fastapi",
    "starlette",
    "app.db",
    "app.database",
    "app.routers",
)
FIXED_NOW = datetime(2026, 5, 15, 10, 0, tzinfo=timezone.utc)


class _StubAiOcrProvider:
    """Test double implementing BaseOcrProvider with ai_ocr_enabled=True."""

    @property
    def provider_name(self) -> str:
        return "stub_ai"

    @property
    def ai_ocr_enabled(self) -> bool:
        return True

    def extract(
        self,
        file_bytes: bytes,
        *,
        file_type: str | None = None,
        country_code: str = "GR",
        filename: str | None = None,
        file_guard_result: FileGuardResult | None = None,
    ) -> OcrExtractionResult:  # pragma: no cover - presenter never invokes extract
        _ = file_bytes, file_type, country_code, filename, file_guard_result
        raise AssertionError("Presenter must never invoke OCR extraction.")


def test_ingestion_presenter_ast_purity_and_line_budget() -> None:
    """app/presenters/ingestion.py must have zero DB/HTTP framework imports and stay <= 450 lines."""
    source = INGESTION_PRESENTER_FILE.read_text(encoding="utf-8")
    line_count = len(source.splitlines())
    assert line_count <= 450, f"ingestion.py exceeded 450 lines ({line_count})"

    tree = ast.parse(source, filename=str(INGESTION_PRESENTER_FILE))
    for node in ast.walk(tree):
        module_names: list[str] = []
        if isinstance(node, ast.Import):
            module_names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            module_names.append(node.module)
        for mod in module_names:
            for forbidden in FORBIDDEN_PREFIXES:
                assert not (
                    mod == forbidden or mod.startswith(f"{forbidden}.")
                ), f"Forbidden import '{mod}' at line {node.lineno}"


def test_resolve_ocr_quota_state_and_viewmodel_zero_dead_ui_invariants() -> None:
    """Quota states classify remaining units (ok >3, warning 1..3, exhausted <=0) & ViewModel guards invariants."""
    assert OCR_QUOTA_WARNING_THRESHOLD == 3
    assert resolve_ocr_quota_state(25) == "ok"
    assert resolve_ocr_quota_state(4) == "ok"
    assert resolve_ocr_quota_state(3) == "warning"
    assert resolve_ocr_quota_state(1) == "warning"
    assert resolve_ocr_quota_state(0) == "exhausted"
    assert resolve_ocr_quota_state(-1) == "exhausted"

    with pytest.raises(EngineValidationError):
        resolve_ocr_quota_state(True)  # type: ignore[arg-type]

    base_kwargs = {
        "organization_uuid": str(uuid.uuid4()),
        "building_uuid": str(uuid.uuid4()),
        "building_name": "Ευδόξου 26",
        "active_role": "building_admin",
        "effective_role": "building_admin",
        "year": 2026,
        "month": 5,
    }
    badge = OcrQuotaBadgeViewModel(
        remaining=21,
        limit=25,
        used=4,
        state="ok",
        year=2026,
        month=5,
        scope_type="building",
        scope_uuid=base_kwargs["building_uuid"],
    )

    # Zero Dead UI violation: ai_ocr_enabled=False must NOT expose an ocr_quota badge
    with pytest.raises(ValidationError):
        IngestionContextViewModel(
            **base_kwargs,
            can_upload=True,
            ai_ocr_enabled=False,
            ocr_quota=badge,
        )

    # Zero Dead UI violation: can_upload=False must NOT expose ai_ocr_enabled, quota, or pending_count
    with pytest.raises(ValidationError):
        IngestionContextViewModel(
            **base_kwargs,
            can_upload=False,
            ai_ocr_enabled=True,
            ocr_quota=None,
        )
    with pytest.raises(ValidationError):
        IngestionContextViewModel(
            **base_kwargs,
            can_upload=False,
            ai_ocr_enabled=False,
            pending_count=2,
        )

    # When can_upload=True and ai_ocr_enabled=True, ocr_quota is required
    with pytest.raises(ValidationError):
        IngestionContextViewModel(
            **base_kwargs,
            can_upload=True,
            ai_ocr_enabled=True,
            ocr_quota=None,
        )


def _seed_fixture_graph(db_session: Session, org_id: int):
    iam_repo = SQLAlchemyIAMRepository(db_session)
    building_repo = SQLAlchemyBuildingRepository(db_session)
    ingestion_repo = SQLAlchemyIngestionRepository(db_session)
    policy_engine = SiloPolicyEngine(iam_repo, building_repo)

    building = building_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name="Ευδόξου 26",
            city="Athens",
            address="Ευδόξου 26",
            country_code="GR",
            base_currency="EUR",
        )
    )
    assert building.id is not None

    profile = building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Κοινόχρηστα Χιλιοστά",
            code="general",
            allocation_method="per_mill",
            is_default=True,
        )
    )

    apt1 = building_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Α1",
            floor="1",
            general_mills=Decimal("500.0000"),
        )
    )
    apt2 = building_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Β1",
            floor="2",
            general_mills=Decimal("500.0000"),
        )
    )
    assert apt1.id is not None and apt2.id is not None

    return iam_repo, building_repo, ingestion_repo, policy_engine, building, profile, apt1, apt2


def _create_user_with_role(
    iam_repo: SQLAlchemyIAMRepository,
    *,
    org_id: int,
    org_uuid: str,
    email: str,
    role: str,
    scope_type: str,
    scope_id: int | None = None,
    is_read_only: bool = False,
    granted_by_user_id: int | None = None,
) -> tuple[IamUserRecord, ActorContext]:
    user = iam_repo.create_user(
        IamUserRecord(
            email=email,
            password_hash="argon2id$test",
        )
    )
    assert user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            user_id=user.id,
            organization_id=org_id,
            role=role,
            scope_type=scope_type,
            scope_id=scope_id,
            is_read_only=is_read_only,
            granted_by_user_id=granted_by_user_id,
        )
    )
    actor = ActorContext(
        user_uuid=user.public_uuid,
        organization_uuid=org_uuid,
        active_role=role,
        session_uuid=str(uuid.uuid4()),
    )
    return user, actor


def _seed_job(
    ingestion_repo: SQLAlchemyIngestionRepository,
    *,
    org_id: int,
    scope_type: str,
    scope_id: int,
    status: str = "pending_review",
    tag: str,
) -> BillIngestionJobRecord:
    digest = (tag.encode("utf-8").hex() * 64)[:64]
    return ingestion_repo.create_ingestion_job(
        BillIngestionJobRecord(
            organization_id=org_id,
            scope_type=scope_type,
            scope_id=scope_id,
            source_type="camera_ocr",
            file_sha256=digest,
            status=status,
        )
    )


def test_authorized_roles_with_ai_ocr_enabled_and_quota_states(
    db_session: Session,
    default_org,
) -> None:
    """Org_Admin, Building_Admin, Unit_Owner & Property_Manager get Silo-scoped quotas (ok/warning/exhausted) without blocking."""
    (
        iam_repo,
        building_repo,
        ingestion_repo,
        policy_engine,
        building,
        profile,
        apt1,
        apt2,
    ) = _seed_fixture_graph(db_session, default_org.id)
    assert building.id is not None and apt1.id is not None and apt2.id is not None

    presenter = IngestionPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ingestion_repo=ingestion_repo,
        policy_engine=policy_engine,
        ocr_provider=_StubAiOcrProvider(),
    )

    org_admin_user, org_scoped_admin_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="orgadmin@example.com",
        role="building_admin",
        scope_type="organization",
    )
    _, bld_admin_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="bldadmin@example.com",
        role="building_admin",
        scope_type="building",
        scope_id=building.id,
    )
    owner_user, owner_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="owner1@example.com",
        role="unit_owner",
        scope_type="unit",
        scope_id=apt1.id,
    )
    assert owner_user.id is not None
    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            user_id=owner_user.id,
            owner_name="Owner A1",
            ownership_type="full_ownership",
            ownership_share_pct=Decimal("100.00"),
        )
    )
    _, pm_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="pm1@example.com",
        role="property_manager",
        scope_type="unit",
        scope_id=apt1.id,
        granted_by_user_id=owner_user.id,
    )

    # Seed pending & confirmed jobs across building, apt1, and apt2
    _seed_job(ingestion_repo, org_id=default_org.id, scope_type="building", scope_id=building.id, status="pending_review", tag="b1")
    _seed_job(ingestion_repo, org_id=default_org.id, scope_type="building", scope_id=building.id, status="pending_review", tag="b2")
    _seed_job(ingestion_repo, org_id=default_org.id, scope_type="building", scope_id=building.id, status="confirmed", tag="b3")
    _seed_job(ingestion_repo, org_id=default_org.id, scope_type="apartment", scope_id=apt1.id, status="pending_review", tag="a1")
    _seed_job(ingestion_repo, org_id=default_org.id, scope_type="apartment", scope_id=apt2.id, status="pending_review", tag="a2")

    # 1a. Organization-scoped Building_Admin -> default building quota (25/25 ok)
    vm_org_scoped = presenter.present(
        org_scoped_admin_actor, building_uuid=building.public_uuid, as_of=FIXED_NOW
    )
    assert vm_org_scoped.can_upload is True
    assert vm_org_scoped.ai_ocr_enabled is True
    assert vm_org_scoped.pending_count == 2
    assert vm_org_scoped.default_scope_type == "building"
    assert vm_org_scoped.default_scope_uuid == building.public_uuid
    assert vm_org_scoped.ocr_quota is not None
    assert vm_org_scoped.ocr_quota.limit == BUILDING_OCR_MONTHLY_LIMIT == 25
    assert vm_org_scoped.ocr_quota.remaining == 25
    assert vm_org_scoped.ocr_quota.used == 0
    assert vm_org_scoped.ocr_quota.state == "ok"
    assert len(vm_org_scoped.split_apartments) == 2
    assert [p.allocation_profile_uuid for p in vm_org_scoped.allocation_profiles] == [profile.public_uuid]

    # 1b. Pure IAMRepositoryPort org_admin role -> building + 2 apartment upload targets & apartment scope switch
    assert org_admin_user.id is not None

    class _OrgAdminRepoProxy:
        def __getattr__(self, name: str):
            return getattr(iam_repo, name)

        def list_active_user_roles(self, user_id: int, *, organization_id: int | None = None, as_of=None):
            if user_id == org_admin_user.id:
                return [
                    IamUserRoleRecord(
                        organization_id=default_org.id,
                        user_id=user_id,
                        scope_type="organization",
                        role="org_admin",
                        is_read_only=False,
                    )
                ]
            return iam_repo.list_active_user_roles(user_id, organization_id=organization_id, as_of=as_of)

    org_admin_presenter = IngestionPresenter(
        iam_repo=_OrgAdminRepoProxy(),  # type: ignore[arg-type]
        building_repo=building_repo,
        ingestion_repo=ingestion_repo,
        policy_engine=policy_engine,
        ocr_provider=_StubAiOcrProvider(),
    )
    org_admin_actor = ActorContext(
        user_uuid=org_admin_user.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="org_admin",
        session_uuid=str(uuid.uuid4()),
    )
    vm_org = org_admin_presenter.present(
        org_admin_actor, building_uuid=building.public_uuid, as_of=FIXED_NOW
    )
    assert vm_org.can_upload is True
    assert vm_org.effective_role == "org_admin"
    assert len(vm_org.upload_targets) == 3

    # Ensure zero internal integer DB IDs leak in serialized ViewModel
    dumped = vm_org.model_dump()
    assert "id" not in dumped
    assert "building_id" not in dumped
    assert "organization_id" not in dumped

    # Org_Admin targeting a specific apartment -> apartment quota (15/15 ok)
    vm_org_apt = org_admin_presenter.present(
        org_admin_actor,
        building_uuid=building.public_uuid,
        apartment_uuid=apt1.public_uuid,
        as_of=FIXED_NOW,
    )
    assert vm_org_apt.can_upload is True
    assert vm_org_apt.default_scope_type == "apartment"
    assert vm_org_apt.default_scope_uuid == apt1.public_uuid
    assert vm_org_apt.ocr_quota is not None
    assert vm_org_apt.ocr_quota.limit == APARTMENT_OCR_MONTHLY_LIMIT == 15
    assert vm_org_apt.pending_count == 1

    # 2. Building_Admin quota state transitions: ok (4 left) -> warning (3 left) -> exhausted (0 left, STILL can_upload=True!)
    ingestion_repo.consume_monthly_quota(default_org.id, "building", building.id, 2026, 5, units=21)
    vm_bld_ok = presenter.present(bld_admin_actor, building_uuid=building.public_uuid, as_of=FIXED_NOW)
    assert vm_bld_ok.can_upload is True
    assert vm_bld_ok.ocr_quota is not None
    assert (vm_bld_ok.ocr_quota.remaining, vm_bld_ok.ocr_quota.state) == (4, "ok")
    assert [t.scope_type for t in vm_bld_ok.upload_targets] == ["building"]
    assert len(vm_bld_ok.split_apartments) == 2

    ingestion_repo.consume_monthly_quota(default_org.id, "building", building.id, 2026, 5, units=1)
    vm_bld_warn = presenter.present(bld_admin_actor, building_uuid=building.public_uuid, as_of=FIXED_NOW)
    assert vm_bld_warn.ocr_quota is not None
    assert (vm_bld_warn.ocr_quota.remaining, vm_bld_warn.ocr_quota.state) == (3, "warning")

    ingestion_repo.consume_monthly_quota(default_org.id, "building", building.id, 2026, 5, units=3)
    vm_bld_exhausted = presenter.present(bld_admin_actor, building_uuid=building.public_uuid, as_of=FIXED_NOW)
    assert vm_bld_exhausted.can_upload is True  # Non-blocking! Tier 1 & manual review still allowed
    assert vm_bld_exhausted.ocr_quota is not None
    assert (vm_bld_exhausted.ocr_quota.remaining, vm_bld_exhausted.ocr_quota.state) == (0, "exhausted")

    # Building_Admin requesting an owner's apartment scope -> isolated from OWNERSHIP_SILO (Zero Dead UI)
    vm_bld_on_apt = presenter.present(
        bld_admin_actor,
        building_uuid=building.public_uuid,
        apartment_uuid=apt1.public_uuid,
        as_of=FIXED_NOW,
    )
    assert vm_bld_on_apt.can_upload is False
    assert vm_bld_on_apt.ai_ocr_enabled is False
    assert vm_bld_on_apt.ocr_quota is None
    assert vm_bld_on_apt.pending_count == 0

    # 3. Unit_Owner & Property_Manager -> strictly scoped to apt1 (limit=15, pending_count=1, never sees apt2)
    for unit_actor in (owner_actor, pm_actor):
        vm_unit = presenter.present(unit_actor, building_uuid=building.public_uuid, as_of=FIXED_NOW)
        assert vm_unit.can_upload is True
        assert vm_unit.ai_ocr_enabled is True
        assert vm_unit.default_scope_type == "apartment"
        assert vm_unit.default_scope_uuid == apt1.public_uuid
        assert vm_unit.pending_count == 1
        assert vm_unit.ocr_quota is not None
        assert vm_unit.ocr_quota.limit == 15
        assert vm_unit.ocr_quota.remaining == 15
        assert vm_unit.ocr_quota.state == "ok"
        assert [t.scope_uuid for t in vm_unit.upload_targets] == [apt1.public_uuid]
        assert [a.apartment_uuid for a in vm_unit.split_apartments] == [apt1.public_uuid]
        assert vm_unit.allocation_profiles == ()


def test_zero_dead_ui_when_ai_ocr_disabled_keeps_upload_and_hides_only_quota_badge(
    db_session: Session,
    default_org,
) -> None:
    """With DisabledOcrProvider or LocalOcrProvider, authorized roles keep can_upload=True while ocr_quota is None."""
    (
        iam_repo,
        building_repo,
        ingestion_repo,
        policy_engine,
        building,
        _,
        apt1,
        _,
    ) = _seed_fixture_graph(db_session, default_org.id)
    assert building.id is not None and apt1.id is not None

    # Also verify a 0-apartment building works for Building_Admin!
    empty_building = building_repo.create_building(
        BuildingRecord(
            organization_id=default_org.id,
            name="Νέο Κτήριο Χωρίς Διαμερίσματα",
            country_code="GR",
        )
    )
    assert empty_building.id is not None

    _, org_admin_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="org_offline@example.com",
        role="building_admin",
        scope_type="organization",
    )
    _, bld_admin_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="bld_offline@example.com",
        role="building_admin",
        scope_type="building",
        scope_id=building.id,
    )
    owner_user, owner_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="owner_offline@example.com",
        role="unit_owner",
        scope_type="unit",
        scope_id=apt1.id,
    )
    assert owner_user.id is not None
    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            user_id=owner_user.id,
            owner_name="Usufruct Owner",
            ownership_type="usufruct",
            ownership_share_pct=Decimal("100.00"),
        )
    )
    _, pm_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="pm_offline@example.com",
        role="property_manager",
        scope_type="unit",
        scope_id=apt1.id,
        granted_by_user_id=owner_user.id,
    )

    _seed_job(ingestion_repo, org_id=default_org.id, scope_type="building", scope_id=building.id, tag="off_b1")
    _seed_job(ingestion_repo, org_id=default_org.id, scope_type="apartment", scope_id=apt1.id, tag="off_a1")

    for offline_provider in (DisabledOcrProvider(), LocalOcrProvider()):
        presenter = IngestionPresenter(
            iam_repo=iam_repo,
            building_repo=building_repo,
            ingestion_repo=ingestion_repo,
            policy_engine=policy_engine,
            ocr_provider=offline_provider,
        )
        for actor in (org_admin_actor, bld_admin_actor, owner_actor, pm_actor):
            vm = presenter.present(actor, building_uuid=building.public_uuid, as_of=FIXED_NOW)
            assert vm.can_upload is True
            assert vm.ai_ocr_enabled is False
            assert vm.ocr_quota is None
            assert vm.pending_count == 1
            assert len(vm.upload_targets) >= 1

        vm_empty = presenter.present(org_admin_actor, building_uuid=empty_building.public_uuid, as_of=FIXED_NOW)
        assert vm_empty.can_upload is True
        assert vm_empty.ai_ocr_enabled is False
        assert vm_empty.ocr_quota is None
        assert [t.scope_uuid for t in vm_empty.upload_targets] == [empty_building.public_uuid]


def test_zero_dead_ui_hides_everything_for_tenant_field_staff_and_readonly_roles(
    db_session: Session,
    default_org,
) -> None:
    """Tenant, Magic_Link, Field_Staff, Accountant, Agent, bare_ownership & read-only roles get can_upload=False."""
    (
        iam_repo,
        building_repo,
        ingestion_repo,
        policy_engine,
        building,
        _,
        apt1,
        apt2,
    ) = _seed_fixture_graph(db_session, default_org.id)
    assert building.id is not None and apt1.id is not None and apt2.id is not None

    # Even when AI OCR is enabled globally, unauthorized/read-only roles see NOTHING
    presenter = IngestionPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ingestion_repo=ingestion_repo,
        policy_engine=policy_engine,
        ocr_provider=_StubAiOcrProvider(),
    )
    _seed_job(ingestion_repo, org_id=default_org.id, scope_type="building", scope_id=building.id, tag="sec_b1")
    _seed_job(ingestion_repo, org_id=default_org.id, scope_type="apartment", scope_id=apt1.id, tag="sec_a1")

    # Tenant with active lease on apt1
    tenant_user, tenant_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="tenant@example.com",
        role="tenant",
        scope_type="unit",
        scope_id=apt1.id,
    )
    assert tenant_user.id is not None
    lease = building_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            tenant_name="Tenant A1",
            start_date=date(2025, 1, 1),
            monthly_rent=Decimal("650.00"),
            is_active=True,
        )
    )
    assert lease.id is not None
    building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease.id,
            user_id=tenant_user.id,
            payer_name="Tenant A1",
        )
    )

    # Field_Staff (writable in field portal, but forbidden from bill ingestion!)
    _, field_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="field@example.com",
        role="field_staff",
        scope_type="building",
        scope_id=building.id,
        is_read_only=False,
    )
    # Accountant
    _, accountant_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="acc@example.com",
        role="accountant",
        scope_type="building",
        scope_id=building.id,
    )
    # Full owner to delegate an Agent
    grantor_owner, _ = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="grantor_owner@example.com",
        role="unit_owner",
        scope_type="unit",
        scope_id=apt1.id,
    )
    assert grantor_owner.id is not None
    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            user_id=grantor_owner.id,
            owner_name="Grantor Owner",
            ownership_type="full_ownership",
            ownership_share_pct=Decimal("50.00"),
        )
    )
    _, agent_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="agent@example.com",
        role="agent",
        scope_type="unit",
        scope_id=apt1.id,
        granted_by_user_id=grantor_owner.id,
    )
    # Bare-ownership-only owner on apt1
    bare_user, bare_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="bare@example.com",
        role="unit_owner",
        scope_type="unit",
        scope_id=apt1.id,
    )
    assert bare_user.id is not None
    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            user_id=bare_user.id,
            owner_name="Bare Owner",
            ownership_type="bare_ownership",
            ownership_share_pct=Decimal("50.00"),
        )
    )
    # Read-only Building_Admin
    _, ro_bld_admin_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="ro_bld@example.com",
        role="building_admin",
        scope_type="building",
        scope_id=building.id,
        is_read_only=True,
    )

    for forbidden_actor in (
        tenant_actor,
        field_actor,
        accountant_actor,
        agent_actor,
        bare_actor,
        ro_bld_admin_actor,
    ):
        vm = presenter.present(forbidden_actor, building_uuid=building.public_uuid, as_of=FIXED_NOW)
        assert vm.can_upload is False
        assert vm.ai_ocr_enabled is False
        assert vm.ocr_quota is None
        assert vm.pending_count == 0
        assert vm.default_scope_type is None
        assert vm.default_scope_uuid is None
        assert vm.upload_targets == ()
        assert vm.split_apartments == ()
        assert vm.allocation_profiles == ()

    # Mixed owner: bare_ownership on apt1 + usufruct on apt2 -> building view exposes ONLY apt2
    mixed_user = iam_repo.create_user(
        IamUserRecord(email="mixed@example.com", password_hash="argon2id$test")
    )
    assert mixed_user.id is not None
    for scoped_apt_id in (apt1.id, apt2.id):
        iam_repo.grant_user_role(
            IamUserRoleRecord(
                user_id=mixed_user.id,
                organization_id=default_org.id,
                role="unit_owner",
                scope_type="unit",
                scope_id=scoped_apt_id,
            )
        )
    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            user_id=mixed_user.id,
            owner_name="Mixed Bare A1",
            ownership_type="bare_ownership",
            ownership_share_pct=Decimal("100.00"),
        )
    )
    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt2.id,
            user_id=mixed_user.id,
            owner_name="Mixed Usufruct B1",
            ownership_type="usufruct",
            ownership_share_pct=Decimal("100.00"),
        )
    )
    mixed_actor = ActorContext(
        user_uuid=mixed_user.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="unit_owner",
        session_uuid=str(uuid.uuid4()),
    )

    vm_mixed_bld = presenter.present(mixed_actor, building_uuid=building.public_uuid, as_of=FIXED_NOW)
    assert vm_mixed_bld.can_upload is True
    assert vm_mixed_bld.default_scope_uuid == apt2.public_uuid
    assert [t.scope_uuid for t in vm_mixed_bld.upload_targets] == [apt2.public_uuid]

    vm_mixed_bare_apt = presenter.present(
        mixed_actor, apartment_uuid=apt1.public_uuid, as_of=FIXED_NOW
    )
    assert vm_mixed_bare_apt.can_upload is False
    assert vm_mixed_bare_apt.ocr_quota is None


def test_zero_enumeration_404_and_break_glass_delegation(
    db_session: Session,
    default_org,
    second_org,
) -> None:
    """Cross-org, cross-silo, and invalid targets raise SiloAccessDeniedError; writable Break-Glass succeeds."""
    (
        iam_repo,
        building_repo,
        ingestion_repo,
        policy_engine,
        building,
        _,
        apt1,
        apt2,
    ) = _seed_fixture_graph(db_session, default_org.id)
    assert building.id is not None and apt1.id is not None and apt2.id is not None

    presenter = IngestionPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ingestion_repo=ingestion_repo,
        policy_engine=policy_engine,
        ocr_provider=_StubAiOcrProvider(),
    )

    # Owner of apt1 probing apt2 -> SiloAccessDeniedError (Zero Enumeration)
    owner1_user, owner1_actor = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="only_a1@example.com",
        role="unit_owner",
        scope_type="unit",
        scope_id=apt1.id,
    )
    assert owner1_user.id is not None
    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            user_id=owner1_user.id,
            owner_name="Only A1",
            ownership_type="full_ownership",
            ownership_share_pct=Decimal("100.00"),
        )
    )
    with pytest.raises(SiloAccessDeniedError):
        presenter.present(owner1_actor, apartment_uuid=apt2.public_uuid, as_of=FIXED_NOW)

    # Cross-org admin probing default_org building -> SiloAccessDeniedError
    _, other_org_actor = _create_user_with_role(
        iam_repo,
        org_id=second_org.id,
        org_uuid=second_org.public_uuid,
        email="other_org@example.com",
        role="building_admin",
        scope_type="organization",
    )
    with pytest.raises(SiloAccessDeniedError):
        presenter.present(other_org_actor, building_uuid=building.public_uuid, as_of=FIXED_NOW)

    # Missing both building_uuid and apartment_uuid -> EngineValidationError
    with pytest.raises(EngineValidationError):
        presenter.present(owner1_actor, as_of=FIXED_NOW)

    # Break-Glass emergency_delegate inheriting from writable Building_Admin -> can_upload=True
    grantor_admin, _ = _create_user_with_role(
        iam_repo,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="grantor_bld@example.com",
        role="building_admin",
        scope_type="building",
        scope_id=building.id,
    )
    delegate_user = iam_repo.create_user(
        IamUserRecord(
            email="delegate@example.com",
            password_hash="argon2id$test",
        )
    )
    assert grantor_admin.id is not None and delegate_user.id is not None
    iam_repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=default_org.id,
            grantor_user_id=grantor_admin.id,
            delegate_user_id=delegate_user.id,
            delegate_email=delegate_user.email,
            scope_type="building",
            scope_id=building.id,
            status="active",
            activated_at=FIXED_NOW,
        )
    )
    delegate_actor = ActorContext(
        user_uuid=delegate_user.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="emergency_delegate",
        session_uuid=str(uuid.uuid4()),
    )
    vm_delegate = presenter.present(
        delegate_actor, building_uuid=building.public_uuid, as_of=FIXED_NOW
    )
    assert vm_delegate.can_upload is True
    assert vm_delegate.effective_role == "building_admin"
    assert vm_delegate.ocr_quota is not None
    assert vm_delegate.ocr_quota.limit == 25
