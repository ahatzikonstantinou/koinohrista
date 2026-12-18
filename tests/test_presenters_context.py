"""Unit, Silo security, Zero Dead UI, and AST purity tests for `app/presenters/context.py`."""

from __future__ import annotations

import ast
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord, UnitOwnerRecord
from app.domain.iam import IamOrganizationRecord, IamUserRecord, IamUserRoleRecord
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.local_provider import LocalBuiltInAuthProvider
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters import (
    AccessibilityPreferencesViewModel,
    UIContextPresenter,
    UIContextViewModel,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository

ROOT_DIR = Path(__file__).resolve().parent.parent
PRESENTERS_DIR = ROOT_DIR / "app" / "presenters"
FORBIDDEN_PREFIXES = (
    "sqlalchemy",
    "fastapi",
    "starlette",
    "app.db",
    "app.database",
)


def _iter_presenter_files() -> list[Path]:
    assert PRESENTERS_DIR.is_dir(), f"Missing presenters directory: {PRESENTERS_DIR}"
    files = sorted(PRESENTERS_DIR.rglob("*.py"))
    assert files
    return files


@pytest.mark.parametrize(
    "py_file",
    _iter_presenter_files(),
    ids=lambda p: p.relative_to(ROOT_DIR).as_posix(),
)
def test_presenters_have_no_forbidden_framework_or_db_imports(py_file: Path) -> None:
    """Every module in app/presenters must stay free of SQLAlchemy and FastAPI."""
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    imports: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append((node.lineno, node.module))

    rel_path = py_file.relative_to(ROOT_DIR).as_posix()
    for lineno, module_name in imports:
        for forbidden in FORBIDDEN_PREFIXES:
            assert not (
                module_name == forbidden or module_name.startswith(f"{forbidden}.")
            ), f"{rel_path}:{lineno} imports forbidden module '{module_name}'"


def _setup_presenter(db_session: Session):
    iam_repo = SQLAlchemyIAMRepository(db_session)
    building_repo = SQLAlchemyBuildingRepository(db_session)
    policy_engine = SiloPolicyEngine(iam_repo, building_repo)
    presenter = UIContextPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        policy_engine=policy_engine,
    )
    auth_provider = LocalBuiltInAuthProvider.for_testing(iam_repo)
    return iam_repo, building_repo, presenter, auth_provider


def _create_building_with_apartments(
    building_repo: SQLAlchemyBuildingRepository,
    *,
    org_id: int,
    name: str,
    apartment_count: int,
    module_overrides: dict | None = None,
) -> tuple[BuildingRecord, list[ApartmentRecord]]:
    building = building_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name=name,
            city="Athens",
            address="Eudoxou 26",
            country_code="GR",
            module_overrides=module_overrides or {},
        )
    )
    assert building.id is not None
    apartments: list[ApartmentRecord] = []
    for idx in range(1, apartment_count + 1):
        apt = building_repo.create_apartment(
            ApartmentRecord(
                organization_id=org_id,
                building_id=building.id,
                name=f"A{idx}",
            )
        )
        apartments.append(apt)
    return building, apartments


def test_shell_mapping_for_management_and_minimal_portals(
    db_session: Session, default_org
) -> None:
    iam_repo, building_repo, presenter, _ = _setup_presenter(db_session)
    org_id = default_org.id
    assert org_id is not None

    building, apartments = _create_building_with_apartments(
        building_repo, org_id=org_id, name="Test Building", apartment_count=2
    )
    assert building.id is not None
    apt = apartments[0]
    assert apt.id is not None

    lease = building_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=apt.id,
            tenant_name="Maria",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("600.0000"),
        )
    )
    assert lease.id is not None

    for role, expected_shell, expected_url, scope_type, scope_id in (
        ("building_admin", "main_workspace", "/", "building", building.id),
        ("unit_owner", "main_workspace", "/", "unit", apt.id),
        ("co_owner", "main_workspace", "/", "unit", apt.id),
        ("property_manager", "main_workspace", "/", "unit", apt.id),
        ("accountant", "main_workspace", "/", "building", building.id),
        ("tenant", "tenant_portal", "/portal/tenant", "lease", lease.id),
        ("field_staff", "field_portal", "/portal/field", "building", building.id),
        ("agent", "agent_portal", "/portal/agent", "unit", apt.id),
    ):
        user = iam_repo.create_user(IamUserRecord(email=f"{role}@example.com"))
        assert user.id is not None
        grantor_id = user.id if role in {"property_manager", "agent", "accountant"} else None
        iam_repo.grant_user_role(
            IamUserRoleRecord(
                organization_id=org_id,
                user_id=user.id,
                scope_type=scope_type,
                scope_id=scope_id,
                role=role,
                granted_by_user_id=grantor_id,
            )
        )
        if role in {"unit_owner", "co_owner"}:
            building_repo.create_unit_owner(
                UnitOwnerRecord(
                    organization_id=org_id,
                    apartment_id=apt.id,
                    owner_name=role,
                    user_id=user.id,
                )
            )
        actor = ActorContext(
            user_uuid=user.public_uuid,
            organization_uuid=default_org.public_uuid,
            active_role=role,
        )
        ctx = presenter.present(actor, building_uuid=building.public_uuid)
        assert ctx.shell_type == expected_shell
        assert ctx.shell_url == expected_url
        assert ctx.workspace_switcher.show is False
        assert len(ctx.workspace_switcher.options) == 1
        assert ctx.workspace_switcher.return_to_management_url is None


def test_workspace_switcher_deduplicates_roles_and_handles_return_url(
    db_session: Session, default_org
) -> None:
    iam_repo, building_repo, presenter, auth_provider = _setup_presenter(db_session)
    org_id = default_org.id
    assert org_id is not None

    building, apartments = _create_building_with_apartments(
        building_repo, org_id=org_id, name="Multi Role Bldg", apartment_count=2
    )
    assert building.id is not None and apartments[0].id is not None and apartments[1].id is not None
    lease = building_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=apartments[1].id,
            tenant_name="Dual User",
            start_date=date(2026, 1, 1),
        )
    )
    assert lease.id is not None

    # 1. User with two grants for the SAME role (unit_owner on A1 and A2) -> switcher hidden!
    owner_only = iam_repo.create_user(IamUserRecord(email="same_role@example.com"))
    assert owner_only.id is not None
    for apt in apartments:
        assert apt.id is not None
        iam_repo.grant_user_role(
            IamUserRoleRecord(
                organization_id=org_id,
                user_id=owner_only.id,
                scope_type="unit",
                scope_id=apt.id,
                role="unit_owner",
            )
        )
        building_repo.create_unit_owner(
            UnitOwnerRecord(
                organization_id=org_id,
                apartment_id=apt.id,
                owner_name="Owner",
                user_id=owner_only.id,
            )
        )

    owner_actor = ActorContext(
        user_uuid=owner_only.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="unit_owner",
    )
    owner_ctx = presenter.present(owner_actor, building_uuid=building.public_uuid)
    assert owner_ctx.workspace_switcher.show is False
    assert [opt.role for opt in owner_ctx.workspace_switcher.options] == ["unit_owner"]

    # 2. Multi-role user: building_admin + tenant
    dual_user = iam_repo.create_user(IamUserRecord(email="dual@example.com"))
    assert dual_user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=dual_user.id,
            scope_type="building",
            scope_id=building.id,
            role="building_admin",
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=dual_user.id,
            scope_type="lease",
            scope_id=lease.id,
            role="tenant",
        )
    )

    admin_actor = ActorContext(
        user_uuid=dual_user.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="building_admin",
    )
    admin_ctx = presenter.present(admin_actor, building_uuid=building.public_uuid)
    assert admin_ctx.workspace_switcher.show is True
    assert [o.role for o in admin_ctx.workspace_switcher.options] == ["building_admin", "tenant"]
    assert admin_ctx.workspace_switcher.return_to_management_url is None

    tenant_actor = ActorContext(
        user_uuid=dual_user.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="tenant",
    )
    tenant_ctx = presenter.present(tenant_actor, building_uuid=building.public_uuid)
    assert tenant_ctx.shell_type == "tenant_portal"
    assert tenant_ctx.shell_url == "/portal/tenant"
    assert tenant_ctx.workspace_switcher.show is True
    assert tenant_ctx.workspace_switcher.return_to_management_url == "/"
    assert tenant_ctx.workspace_switcher.return_to_management_role == "building_admin"

    # 3. Magic link NEVER exposes workspace switcher even if linked to a multi-role user
    issued_ml = auth_provider.issue_magic_link(
        organization_uuid=default_org.public_uuid,
        scope_type="lease",
        scope_id=lease.id,
        user_uuid=dual_user.public_uuid,
        permissions={"role": "tenant", "mode": "read"},
    )
    ml_actor = auth_provider.resolve_magic_link(issued_ml.raw_token)
    ml_ctx = presenter.present(ml_actor, building_uuid=building.public_uuid)
    assert ml_ctx.is_magic_link is True
    assert ml_ctx.shell_type == "tenant_portal"
    assert ml_ctx.workspace_switcher.show is False
    assert ml_ctx.workspace_switcher.options == ()
    assert ml_ctx.workspace_switcher.return_to_management_url is None

    # 4. Multi-role user with ONLY portal roles (tenant + field_staff) has no management return link
    portal_only = iam_repo.create_user(IamUserRecord(email="portals@example.com"))
    assert portal_only.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=portal_only.id,
            scope_type="lease",
            scope_id=lease.id,
            role="tenant",
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=portal_only.id,
            scope_type="building",
            scope_id=building.id,
            role="field_staff",
        )
    )
    portal_ctx = presenter.present(
        ActorContext(
            user_uuid=portal_only.public_uuid,
            organization_uuid=default_org.public_uuid,
            active_role="tenant",
        ),
        building_uuid=building.public_uuid,
    )
    assert portal_ctx.workspace_switcher.show is True
    assert portal_ctx.workspace_switcher.return_to_management_url is None
    assert portal_ctx.workspace_switcher.return_to_management_role is None


def test_zero_dead_ui_hides_heating_oil_and_cross_silo_items(
    db_session: Session, default_org
) -> None:
    iam_repo, building_repo, presenter, _ = _setup_presenter(db_session)
    org_id = default_org.id
    assert org_id is not None

    b_oil, apts_oil = _create_building_with_apartments(
        building_repo,
        org_id=org_id,
        name="With Oil",
        apartment_count=2,
        module_overrides={"has_oil_tank": True},
    )
    b_no_oil, _ = _create_building_with_apartments(
        building_repo,
        org_id=org_id,
        name="No Oil",
        apartment_count=2,
        module_overrides={"has_oil_tank": False},
    )
    assert b_oil.id is not None and b_no_oil.id is not None and apts_oil[0].id is not None

    admin = iam_repo.create_user(IamUserRecord(email="admin@example.com"))
    assert admin.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=admin.id,
            scope_type="organization",
            role="building_admin",
        )
    )
    admin_actor = ActorContext(
        user_uuid=admin.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="building_admin",
    )

    ctx_with_oil = presenter.present(admin_actor, building_uuid=b_oil.public_uuid)
    assert ctx_with_oil.has_oil_tank is True
    assert "heating_oil" in ctx_with_oil.enabled_modules
    assert any(item.id == "building" for item in ctx_with_oil.navigation_items)
    assert not any(item.id == "heating_oil" for item in ctx_with_oil.navigation_items)
    assert any(item.id == "ingestion" for item in ctx_with_oil.navigation_items)
    # Building admin never sees OWNERSHIP/TENANCY leases tab
    assert not any(item.id == "leases" for item in ctx_with_oil.navigation_items)
    assert "short_term_rental" not in ctx_with_oil.enabled_modules

    ctx_no_oil = presenter.present(admin_actor, building_uuid=b_no_oil.public_uuid)
    assert ctx_no_oil.has_oil_tank is False
    assert "heating_oil" not in ctx_no_oil.enabled_modules
    assert any(item.id == "building" for item in ctx_no_oil.navigation_items)
    assert not any(item.id == "heating_oil" for item in ctx_no_oil.navigation_items)

    # Agent on oil-enabled building gets Zero Dead UI minimal showcase only
    agent_user = iam_repo.create_user(IamUserRecord(email="agent@example.com"))
    assert agent_user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=agent_user.id,
            scope_type="unit",
            scope_id=apts_oil[0].id,
            role="agent",
            granted_by_user_id=admin.id,
        )
    )
    agent_ctx = presenter.present(
        ActorContext(
            user_uuid=agent_user.public_uuid,
            organization_uuid=default_org.public_uuid,
            active_role="agent",
        ),
        building_uuid=b_oil.public_uuid,
    )
    assert agent_ctx.shell_type == "agent_portal"
    assert agent_ctx.enabled_modules == ()
    assert [i.id for i in agent_ctx.navigation_items] == ["agent_showcase"]


def test_adaptive_density_threshold_and_preferences_override(
    db_session: Session, default_org
) -> None:
    iam_repo, building_repo, presenter, _ = _setup_presenter(db_session)
    org_id = default_org.id
    assert org_id is not None

    b4, _ = _create_building_with_apartments(
        building_repo, org_id=org_id, name="Small 4", apartment_count=4
    )
    b5, apts5 = _create_building_with_apartments(
        building_repo, org_id=org_id, name="Medium 5", apartment_count=5
    )

    admin = iam_repo.create_user(
        IamUserRecord(
            email="prefs_admin@example.com",
            theme_mode="high_contrast",
            font_scale_pct=140,
            ui_language="en",
            ui_preferences_json={
                "accent_preset": "custom",
                "accent_custom_hex": "#1d4ed8",
                "density": {
                    "units": {
                        b5.public_uuid: "bento_cards",
                    },
                    "dashboard": {
                        b4.public_uuid: "compact_grid",
                    },
                },
            },
        )
    )
    assert admin.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=admin.id,
            scope_type="organization",
            role="building_admin",
        )
    )
    actor = ActorContext(
        user_uuid=admin.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="building_admin",
    )

    # 4 units -> auto bento_cards on units screen, compact_grid override on dashboard screen
    ctx_b4_units = presenter.present(actor, building_uuid=b4.public_uuid, screen="units")
    assert ctx_b4_units.apartment_count == 4
    assert ctx_b4_units.density == "bento_cards"

    ctx_b4_dash = presenter.present(actor, building_uuid=b4.public_uuid, screen="dashboard")
    assert ctx_b4_dash.density == "compact_grid"

    # 5 units -> override forces bento_cards on units, auto compact_grid on dashboard
    ctx_b5_units = presenter.present(actor, building_uuid=b5.public_uuid, screen="units")
    assert ctx_b5_units.apartment_count == 5
    assert ctx_b5_units.density == "bento_cards"

    ctx_b5_dash = presenter.present(actor, building_uuid=b5.public_uuid, screen="dashboard")
    assert ctx_b5_dash.density == "compact_grid"

    # Accessibility values normalized and RTL detected for Arabic
    assert ctx_b4_units.accessibility.theme_mode == "high_contrast"
    assert ctx_b4_units.accessibility.accent_preset == "custom"
    assert ctx_b4_units.accessibility.accent_custom_hex == "#1D4ED8"
    assert ctx_b4_units.accessibility.font_scale_pct == 140
    assert ctx_b4_units.accessibility.ui_language == "en"
    assert ctx_b4_units.accessibility.text_direction == "ltr"

    # Owner owning only 1 unit in 5-unit building gets bento_cards (1 visible apartment)
    small_owner = iam_repo.create_user(
        IamUserRecord(
            email="small_owner@example.com",
            ui_language="ar",
            ui_preferences_json={"accent_preset": "custom", "accent_custom_hex": "not-hex"},
        )
    )
    assert small_owner.id is not None and apts5[0].id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=small_owner.id,
            scope_type="unit",
            scope_id=apts5[0].id,
            role="unit_owner",
        )
    )
    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=apts5[0].id,
            owner_name="Small Owner",
            user_id=small_owner.id,
        )
    )
    owner_ctx = presenter.present(
        ActorContext(
            user_uuid=small_owner.public_uuid,
            organization_uuid=default_org.public_uuid,
            active_role="unit_owner",
        ),
        building_uuid=b5.public_uuid,
    )
    assert owner_ctx.apartment_count == 1
    assert owner_ctx.density == "bento_cards"
    assert owner_ctx.accessibility.text_direction == "rtl"
    assert owner_ctx.accessibility.accent_preset == "warm"
    assert owner_ctx.accessibility.accent_custom_hex is None


def test_cross_tenant_and_unauthorized_building_raise_silo_denied_and_models_frozen(
    db_session: Session, default_org, second_org
) -> None:
    iam_repo, building_repo, presenter, _ = _setup_presenter(db_session)
    assert default_org.id is not None and second_org.id is not None

    b_org1, _ = _create_building_with_apartments(
        building_repo, org_id=default_org.id, name="Org1 Bldg", apartment_count=2
    )
    b_org2, _ = _create_building_with_apartments(
        building_repo, org_id=second_org.id, name="Org2 Bldg", apartment_count=2
    )

    user1 = iam_repo.create_user(IamUserRecord(email="user1@example.com"))
    assert user1.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=user1.id,
            scope_type="building",
            scope_id=b_org1.id,
            role="building_admin",
        )
    )
    actor1 = ActorContext(
        user_uuid=user1.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="building_admin",
    )

    # Cross-org access denied (Zero Enumeration)
    with pytest.raises(SiloAccessDeniedError):
        presenter.present(actor1, building_uuid=b_org2.public_uuid)

    # Unknown or malformed building UUID denied (Zero Enumeration)
    with pytest.raises(SiloAccessDeniedError):
        presenter.present(actor1, building_uuid=str(uuid.uuid4()))
    with pytest.raises(SiloAccessDeniedError):
        presenter.present(actor1, building_uuid="non-existent-uuid")

    # Baseline context without building_uuid succeeds and returns immutable ViewModel
    ctx = presenter.present(actor1)
    assert isinstance(ctx, UIContextViewModel)
    assert ctx.building_uuid == b_org1.public_uuid
    assert [b.public_uuid for b in ctx.buildings] == [b_org1.public_uuid]
    assert ctx.density == "bento_cards"
    with pytest.raises(ValidationError):
        ctx.density = "compact_grid"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        AccessibilityPreferencesViewModel(accent_custom_hex="bad")


@pytest.mark.parametrize("role", ["org_admin", "building_admin", "unit_owner"])
def test_org_scoped_roles_get_buildings_list_and_first_building_autoselected(
    db_session: Session, default_org, role: str
) -> None:
    iam_repo, building_repo, presenter, _ = _setup_presenter(db_session)
    assert default_org.id is not None
    b1, _ = _create_building_with_apartments(
        building_repo, org_id=default_org.id, name="Alpha", apartment_count=2
    )
    b2, _ = _create_building_with_apartments(
        building_repo, org_id=default_org.id, name="Beta", apartment_count=2
    )
    user = iam_repo.create_user(IamUserRecord(email=f"{role}@example.com"))
    assert user.id is not None
    for r in ("org_admin", "building_admin", "unit_owner"):
        iam_repo.grant_user_role(
            IamUserRoleRecord(
                organization_id=default_org.id,
                user_id=user.id,
                scope_type="organization",
                scope_id=None,
                role=r,
            )
        )
    actor = ActorContext(
        user_uuid=user.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role=role,
    )
    ctx = presenter.present(actor)
    uuids = {b1.public_uuid, b2.public_uuid}
    assert {b.public_uuid for b in ctx.buildings} == uuids
    assert ctx.building_uuid in uuids
    assert ctx.building_uuid == ctx.buildings[0].public_uuid


def test_reports_nav_item_is_read_only_for_admins_and_owners(
    db_session: Session, default_org
) -> None:
    iam_repo, building_repo, presenter, _ = _setup_presenter(db_session)
    assert default_org.id is not None

    building, apartments = _create_building_with_apartments(
        building_repo, org_id=default_org.id, name="Reports Bldg", apartment_count=2
    )
    assert building.id is not None
    apt = apartments[0]
    assert apt.id is not None

    for active_role, db_role, scope_type, scope_id, expected_silo in (
        ("org_admin", "building_admin", "organization", default_org.id, "BUILDING_SILO"),
        ("building_admin", "building_admin", "building", building.id, "BUILDING_SILO"),
        ("unit_owner", "unit_owner", "unit", apt.id, "OWNERSHIP_SILO"),
        ("co_owner", "co_owner", "unit", apt.id, "OWNERSHIP_SILO"),
    ):
        user = iam_repo.create_user(IamUserRecord(email=f"rep-{active_role}@example.com"))
        assert user.id is not None
        iam_repo.grant_user_role(
            IamUserRoleRecord(
                organization_id=default_org.id,
                user_id=user.id,
                scope_type=scope_type,
                scope_id=scope_id,
                role=db_role,
            )
        )
        if active_role in {"unit_owner", "co_owner"}:
            building_repo.create_unit_owner(
                UnitOwnerRecord(
                    organization_id=default_org.id,
                    apartment_id=apt.id,
                    owner_name=active_role,
                    user_id=user.id,
                )
            )
        ctx = presenter.present(
            ActorContext(
                user_uuid=user.public_uuid,
                organization_uuid=default_org.public_uuid,
                active_role=active_role,
            ),
            building_uuid=building.public_uuid,
        )
        reports_items = [item for item in ctx.navigation_items if item.id == "reports"]
        assert len(reports_items) == 1, f"Expected #reports nav item for {active_role}"
        assert reports_items[0].route == "#reports"
        assert reports_items[0].silo == expected_silo
        assert reports_items[0].is_read_only is True
