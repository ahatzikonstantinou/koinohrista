"""HTTP acceptance tests for the manager workflows in architecture §10."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.db.models.iam import IamAuditLog
from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.rent import RentChargePayerRecord, RentChargeRecord
from app.iam._auth_helpers import Argon2PasswordService
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository
from app.repositories.finance_repo import SQLAlchemyFinanceRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository

API = "/api/v2"
CHARGES = f"{API}/common-charges"
YEAR = 2026
PASSWORD = "ManagerAcceptance!2026"


def _json(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def _user(db, org, email, *roles):
    iam = SQLAlchemyIAMRepository(db)
    user = iam.create_user(IamUserRecord(
        email=email, password_hash=Argon2PasswordService().hash_password(PASSWORD), is_active=True,
    ))
    for role, scope_type, scope_id in roles:
        iam.grant_user_role(IamUserRoleRecord(
            organization_id=org.id, user_id=user.id, role=role,
            scope_type=scope_type, scope_id=scope_id,
        ))
    db.commit()
    return user


def _login(client, user, org):
    return _json(client.post(f"{API}/auth/login", json={
        "email": user.email, "password": PASSWORD, "organization_uuid": org.public_uuid,
    }))


@pytest.fixture
def property_setup(db_session, default_org):
    repo = SQLAlchemyBuildingRepository(db_session)
    building = repo.create_building(BuildingRecord(
        organization_id=default_org.id, name="Manager acceptance", country_code="GR",
        address="Case Street 12", normalized_address_key="case street 12",
    ))
    occupied, vacant = [
        repo.create_apartment(ApartmentRecord(
            organization_id=default_org.id, building_id=building.id, name=label,
        ))
        for label in ("A1", "B1")
    ]
    repo.create_unit_owner(UnitOwnerRecord(
        organization_id=default_org.id, apartment_id=vacant.id, owner_name="Vacant unit owner",
        ownership_type="full_ownership", ownership_share_pct=Decimal("100"),
        valid_from=date(YEAR, 1, 1),
    ))
    profile = repo.create_allocation_profile(AllocationProfileRecord(
        organization_id=default_org.id, building_id=building.id, name="General",
        code="general", allocation_method="per_mill", closed_unit_owner_pct=Decimal("30"),
        shares=tuple(
            AllocationProfileShareRecord(apartment_id=unit.id, share_value=Decimal("500"))
            for unit in (occupied, vacant)
        ),
    ))
    manager = _user(db_session, default_org, "manager@example.test",
                    ("building_admin", "building", building.id))
    return building, occupied, vacant, profile, manager


def _occupancy(client, building, apartment, status, **contact):
    return _json(client.post(
        f"{API}/buildings/{building.public_uuid}/apartments/{apartment.public_uuid}/occupancy",
        json={"status": status, "valid_from": "2026-01-01", **contact},
    ), 201)


def _expense(client, building, profile, amount):
    return _json(client.post(f"{API}/expenses", json={
        "building_uuid": building.public_uuid, "allocation_profile_uuid": profile.public_uuid,
        "title": "Cleaning", "billing_year": YEAR, "billing_month": 1,
        "bill_date": "2026-01-05", "amount_base": amount, "collection_mode": "common_charges",
    }), 201)


def _calculate(client, building, month=1):
    return _json(client.post(f"{CHARGES}/calculate", json={
        "building_uuid": building.public_uuid, "year": YEAR, "month": month,
    }))


@pytest.mark.parametrize("with_roommates", [False, True])
def test_occupancy_drives_one_assessment_per_unit_and_responsibility(
    client, db_session, default_org, property_setup, with_roommates,
):
    building, occupied, vacant, profile, manager = property_setup
    if with_roommates:
        repo = SQLAlchemyBuildingRepository(db_session)
        lease = repo.create_lease(LeaseRecord(
            organization_id=default_org.id, apartment_id=occupied.id, tenant_name="First roommate",
            start_date=date(YEAR, 1, 1), monthly_rent=Decimal("600"), is_active=True,
        ))
        for name in ("First roommate", "Second roommate"):
            repo.create_lease_payer(LeasePayerRecord(
                organization_id=default_org.id, lease_id=lease.id, payer_name=name,
                charge_category="all", split_type="percentage", split_value=Decimal("50"),
                is_active=True,
            ))
        db_session.commit()
    _login(client, manager, default_org)
    _occupancy(client, building, occupied, "occupied",
               occupant_display_name="First roommate", contact_email="occupant@example.test")
    _occupancy(client, building, vacant, "vacant")
    _expense(client, building, profile, "200")
    draft = _calculate(client, building)
    issued = _json(client.post(f"{CHARGES}/{draft['public_uuid']}/issue"))
    assert issued["status"] == "issued"
    assessments = issued["assessments"]
    assert len(assessments) == 2
    assert {
        (row["apartment_uuid"], row["payer_responsibility"], Decimal(row["amount_due"]))
        for row in assessments
    } == {
        (occupied.public_uuid, "tenant", Decimal("170")),
        (vacant.public_uuid, "owner", Decimal("30")),
    }
    assert all(row["lease_uuid"] is None and row["lease_payer_uuid"] is None for row in assessments)


@pytest.mark.parametrize("correction_mode", ["reissue", "carryover_adjustment"])
def test_issue_quick_collection_and_correction(
    client, db_session, default_org, property_setup, correction_mode,
):
    building, occupied, vacant, profile, manager = property_setup
    _login(client, manager, default_org)
    if correction_mode == "carryover_adjustment":
        _json(client.patch(f"{API}/buildings/{building.public_uuid}", json={
            "post_issue_correction_mode": correction_mode,
        }))
    _occupancy(client, building, occupied, "occupied")
    _occupancy(client, building, vacant, "vacant")
    bill = _expense(client, building, profile, "200")
    draft = _calculate(client, building)
    assert (draft["status"], draft["issued_at"], draft["revision_number"]) == ("draft", None, 1)
    assert draft["post_issue_correction_mode"] == correction_mode
    statement_uuid = draft["public_uuid"]
    reissue_url = f"{CHARGES}/statements/{statement_uuid}/reissue"
    assert client.post(reissue_url).status_code == 409
    issued = _json(client.post(f"{CHARGES}/{statement_uuid}/issue"))
    assert (issued["status"], issued["revision_number"]) == ("issued", 1)
    assert issued["issued_at"] is not None
    tenant = next(row for row in issued["assessments"] if row["payer_responsibility"] == "tenant")
    _json(client.post(f"{API}/ui/payments/quick", headers={"Idempotency-Key": "manager-acceptance-collection"}, json={
        "apartment_uuid": occupied.public_uuid, "target_type": "common_charge_assessment",
        "target_uuid": tenant["public_uuid"], "payer_type": "tenant", "amount": tenant["amount_due"],
        "payment_date": "2026-01-20", "payment_method": "cash", "year": YEAR, "month": 1,
    }))
    _json(client.patch(f"{API}/expenses/{bill['public_uuid']}", json={"amount_base": "300"}))
    if correction_mode == "reissue":
        revised = _json(client.post(reissue_url))
        assert (revised["public_uuid"], revised["status"], revised["revision_number"]) == (
            statement_uuid, "partially_paid", 2,
        )
        assert revised["issued_at"] is not None
        updated = next(row for row in revised["assessments"] if row["public_uuid"] == tenant["public_uuid"])
        assert Decimal(updated["amount_due"]) == Decimal("255")
        assert Decimal(updated["amount_paid"]) == Decimal("170")
        assert db_session.scalar(select(IamAuditLog.id).where(
            IamAuditLog.action == "common_charges_statement_reissued",
        )) is not None
        _json(client.patch(f"{API}/expenses/{bill['public_uuid']}", json={"amount_base": "100"}))
        reduced = _json(client.post(reissue_url))
        assert reduced["revision_number"] == 3
        reduced_tenant = next(row for row in reduced["assessments"] if row["public_uuid"] == tenant["public_uuid"])
        assert Decimal(reduced_tenant["amount_due"]) == Decimal(reduced_tenant["amount_paid"]) == Decimal("85")
        (credit,) = SQLAlchemyFinanceRepository(db_session).list_credit_sources(organization_id=default_org.id)
        assert credit.source_type == "overpayment" and credit.original_amount == Decimal("85")
        assert credit.relationship.apartment_id == occupied.id and credit.relationship.lease_payer_id is None
    else:
        assert client.post(reissue_url).status_code == 409
        adjustment = _json(client.post(f"{CHARGES}/recalculate-adjustment", json={
            "building_uuid": building.public_uuid, "source_year": YEAR, "source_month": 1,
            "target_year": YEAR, "target_month": 2,
        }))
        assert adjustment["transferred_count"] == 2
        assert sum(Decimal(line["delta"]) for line in adjustment["lines"]) == Decimal("100")
        following = _calculate(client, building, month=2)
        assert Decimal(following["total_amount"]) == Decimal("100")
        january = _json(client.get(CHARGES, params={
            "building_uuid": building.public_uuid, "year": YEAR, "month": 1,
        }))
        assert january["revision_number"] == 1
        assert Decimal(january["total_amount"]) == Decimal("200")


def test_multi_role_session_limits_owner_view_to_own_unit(client, db_session, default_org, property_setup):
    building, owned, other, _, _ = property_setup
    dual = _user(db_session, default_org, "dual@example.test",
                 ("building_admin", "building", building.id), ("unit_owner", "unit", owned.id),
                 ("tenant", "unit", other.id))
    SQLAlchemyBuildingRepository(db_session).create_unit_owner(UnitOwnerRecord(
        organization_id=default_org.id, apartment_id=owned.id, user_id=dual.id,
        owner_name="Resident owner", ownership_type="full_ownership",
        ownership_share_pct=Decimal("100"),
    ))
    db_session.commit()
    assert set(_login(client, dual, default_org)["active_roles"]) == {"building_admin", "unit_owner"}
    _occupancy(client, building, owned, "occupied",
               occupant_display_name="Resident", contact_email="resident@example.test")
    for unit, sees_owner in ((owned, True), (other, False)):
        card = _json(client.get(f"{API}/ui/units/{unit.public_uuid}", params={"year": YEAR, "month": 1}))
        assert card["show_manager_tabs"] is True
        assert card["show_owner_tabs"] is sees_owner
        assert card["can_edit_ownership_fields"] is sees_owner
        assert card["can_view_ownership_fields"] is sees_owner
    apartments_url = f"{API}/buildings/{building.public_uuid}/apartments"
    updated = _json(client.patch(f"{apartments_url}/{owned.public_uuid}",
                                 json={"floor": "2", "occupant_count": 3}))
    assert updated["occupant_count"] == 3
    assert client.patch(f"{apartments_url}/{other.public_uuid}",
                        json={"occupant_count": 3}).status_code == 404
    roles_url = f"{API}/auth/active-roles"
    assert client.put(roles_url, json={"active_roles": ["building_admin", "tenant"]}).status_code == 422
    assert _json(client.put(roles_url, json={"active_roles": ["unit_owner"]}))["active_roles"] == ["unit_owner"]
    assert _json(client.get(f"{API}/ui/units/{owned.public_uuid}"))["can_edit_ownership_fields"] is True
    assert client.get(f"{API}/ui/units/{other.public_uuid}").status_code == 404
    portal = _json(client.put(roles_url, json={"active_roles": ["tenant"]}))
    assert portal["active_roles"] == ["tenant"]
    assert portal["shell_url"] != "/"


def test_ownership_fields_require_active_role_and_linked_owner(client, db_session, default_org, property_setup):
    building, unit, _, _, _ = property_setup
    manager = _user(db_session, default_org, "manager-owner@example.test",
                    ("building_admin", "organization", None), ("unit_owner", "organization", None))
    admin = _user(db_session, default_org, "ownership-admin@example.test", ("org_admin", "organization", None))
    unit_url = f"{API}/buildings/{building.public_uuid}/apartments/{unit.public_uuid}"
    card_url = f"{API}/ui/units/{unit.public_uuid}"
    identifiers = {"kaek": "123456789012", "atak": "12345678901", "property_number": "A1"}

    _login(client, admin, default_org)
    _json(client.patch(unit_url, json={"occupant_count": 2, "property_identifiers": identifiers}))
    owner = _json(client.post(f"{unit_url}/owners", json={"full_name": "Owner", "ownership_pct": "100"}), 201)
    assert _json(client.get(card_url))["property_identifiers"] == identifiers

    _login(client, manager, default_org)
    for roles in (["building_admin"], ["building_admin", "unit_owner"]):
        _json(client.put(f"{API}/auth/active-roles", json={"active_roles": roles}))
        card = _json(client.get(card_url))
        assert not card["can_view_ownership_fields"]
        assert not card["can_edit_ownership_fields"]
        assert card["property_identifiers"] == {}
        assert card["occupant_count"] is None
        assert client.get(f"{unit_url}/owners").status_code == 404
        denied = client.patch(unit_url, json={"name": "Denied rename", "occupant_count": 3,
                                              "property_identifiers": {}})
        assert denied.status_code == 404
        assert _json(client.get(card_url))["apartment_name"] == unit.name
        updated = _json(client.patch(unit_url, json={"floor": "2"}))
        assert updated["floor"] == "2"
        assert updated["occupant_count"] is None
        assert updated["property_identifiers"] == {}

    _login(client, admin, default_org)
    _json(client.patch(f"{unit_url}/owners/{owner['public_uuid']}", json={"email": manager.email}))
    _login(client, manager, default_org)
    _json(client.put(f"{API}/auth/active-roles", json={"active_roles": ["unit_owner"]}))
    card = _json(client.get(card_url))
    assert card["can_view_ownership_fields"]
    assert card["can_edit_ownership_fields"]
    assert card["property_identifiers"] == identifiers
    assert card["occupant_count"] == 2
    assert _json(client.patch(unit_url, json={"occupant_count": 3}))["occupant_count"] == 3


@pytest.mark.parametrize("admin_scope", ["building", "organization"])
def test_lease_tabs_use_ownership_scope(client, db_session, default_org, property_setup, admin_scope):
    building, owned, other, _, _ = property_setup
    manager = _user(
        db_session, default_org, "lease-scope@example.test",
        ("building_admin", admin_scope, building.id if admin_scope == "building" else None),
        ("unit_owner", "unit", owned.id),
    )
    repo = SQLAlchemyBuildingRepository(db_session)
    rent_owner = repo.create_unit_owner(UnitOwnerRecord(
        organization_id=default_org.id, apartment_id=owned.id, user_id=manager.id,
        owner_name="Owner", ownership_type="full_ownership", ownership_share_pct=Decimal("100"),
    ))
    active, past, _ = [
        repo.create_lease(LeaseRecord(
            organization_id=default_org.id, apartment_id=unit.id, tenant_name=label,
            start_date=date(start_year, 1, 1), end_date=end,
            monthly_rent=Decimal("600"), is_active=end is None,
        ))
        for unit, label, start_year, end in (
            (owned, "Current tenant", 2024, None),
            (owned, "Past tenant", 2023, date(2023, 12, 31)),
            (other, "Other tenant", 2024, None),
        )
    ]
    payer = repo.create_lease_payer(LeasePayerRecord(
        organization_id=default_org.id, lease_id=active.id, payer_name="Current tenant",
    ))
    rent = SQLAlchemyRentRepository(db_session)
    window_end = date(2024, 2, 1)
    charge = rent.create_rent_charge(RentChargeRecord(
        organization_id=default_org.id, lease_id=active.id,
        period_start=active.start_date, period_end=window_end,
        contractual_amount=Decimal("600"), amount_due=Decimal("600"),
    ))
    rent.create_charge_payer(RentChargePayerRecord(
        organization_id=default_org.id, rent_charge_id=charge.id, payer_id=payer.id,
        amount_responsible=Decimal("600"),
    ))
    db_session.commit()
    _login(client, manager, default_org)
    leases_url = f"{API}/leases"
    rent_url = f"{API}/buildings/{building.public_uuid}/rent-tab"
    history_url = f"{leases_url}/{active.public_uuid}/rent-charges"
    params = {"building_uuid": building.public_uuid}
    roles_url = f"{API}/auth/active-roles"
    for roles in (["building_admin", "unit_owner"], ["unit_owner"]):
        _json(client.put(roles_url, json={"active_roles": roles}))
        listing = _json(client.get(leases_url, params=params))
        assert [apt["public_uuid"] for apt in listing["apartments"]] == [owned.public_uuid]
        assert listing["apartments"][0]["can_write"]
        assert [lease["public_uuid"] for lease in listing["active_leases"]] == [active.public_uuid]
        assert [lease["public_uuid"] for lease in listing["past_leases"]] == [past.public_uuid]
        overview = _json(client.get(rent_url))
        assert {item["lease_uuid"] for item in overview["items"]} == {
            active.public_uuid, past.public_uuid,
        }
        assert {item["apartment_uuid"] for item in overview["items"]} == {owned.public_uuid}
        assert [(destination["owner_uuid"], destination["apartment_uuid"])
                for destination in overview["profile_destinations"]] == [(rent_owner.public_uuid, owned.public_uuid)]
        targets = next(item["targets"] for item in overview["items"] if item["lease_uuid"] == active.public_uuid)
        history = _json(client.get(history_url, params={"window_end": window_end.isoformat()}))
        assert [target["target_uuid"] for target in targets] == [charge.public_uuid]
        assert history["targets"] == targets
        assert client.get(leases_url, params={**params, "apartment_uuid": other.public_uuid}).status_code == 404
        assert client.get(rent_url, params={"apartment_uuid": other.public_uuid}).status_code == 404
    _json(client.put(roles_url, json={"active_roles": ["building_admin"]}))
    assert client.get(leases_url, params=params).status_code == 404
    assert client.get(rent_url).status_code == 404
    assert client.get(history_url).status_code == 404


def test_lease_tenant_composition_corrections_and_history(client, db_session, default_org, property_setup):
    building, apartment, _, _, _ = property_setup
    admin = _user(db_session, default_org, "composition@example.test", ("org_admin", "organization", None))
    _login(client, admin, default_org)
    start = date.today().replace(year=date.today().year + 1, month=1, day=1)
    draft = {
        "apartment_uuid": apartment.public_uuid, "start_date": start.isoformat(), "monthly_rent": "600",
    }
    first = {"full_name": "First Tenant", "contact_email": "first@example.test", "percentage": "60"}
    second = {"full_name": "Second Tenant", "contact_phone": "2100000000", "percentage": "40"}
    leases_url = f"{API}/leases"
    assert client.post(leases_url, json=draft).status_code == 422
    assert client.post(leases_url, json={**draft, "tenants": [first]}).status_code == 422
    created = _json(client.post(leases_url, json={**draft, "tenants": [first, second]}), 201)
    lease_url = f"{leases_url}/{created['public_uuid']}"
    assert client.get(f"{lease_url}/charge-splits").status_code == 404
    assert client.put(f"{lease_url}/charge-splits", json={"rules": []}).status_code == 404
    first["public_uuid"], second["public_uuid"] = [payer["public_uuid"] for payer in created["payers"]]
    assert created["payers"][0]["email"] == "first@example.test"
    assert created["payers"][1]["phone"] == "2100000000"
    assert client.patch(lease_url, json={"tenants": []}).status_code == 422

    corrected = _json(client.patch(lease_url, json={"tenants": [{**first, "percentage": "100"}]}))
    assert [payer["public_uuid"] for payer in corrected["payers"]] == [first["public_uuid"]]
    repo = SQLAlchemyBuildingRepository(db_session)
    assert repo.get_lease_payer_by_uuid(second["public_uuid"], organization_id=default_org.id) is None

    payer = repo.get_lease_payer_by_uuid(first["public_uuid"], organization_id=default_org.id)
    repo.update_lease_payer(replace(payer, user_id=admin.id), organization_id=default_org.id)
    db_session.commit()
    replacement = {"full_name": "Replacement Tenant", "percentage": "100"}
    assert client.patch(lease_url, json={"tenants": [replacement]}).status_code == 409
    listing = _json(client.get(leases_url, params={"building_uuid": building.public_uuid}))
    assert listing["active_leases"][0]["payers"][0]["has_linked_records"]

    change_date = start.replace(month=2).isoformat()
    rent = SQLAlchemyRentRepository(db_session)
    issued = rent.create_rent_charge(RentChargeRecord(
        organization_id=default_org.id, lease_id=payer.lease_id,
        period_start=start, period_end=start.replace(month=2),
        contractual_amount=Decimal("600"), amount_due=Decimal("600"),
    ))
    db_session.commit()
    proposed = [{**first, "percentage": "50"}, {**replacement, "percentage": "50"}]
    listing = _json(client.get(leases_url, params={"building_uuid": building.public_uuid}))
    assert listing["active_leases"][0]["issued_rent_coverage_to"] == change_date
    conflict = client.patch(lease_url, json={"tenants": proposed, "dry_run": True})
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["earliest_effective_from"] == change_date
    change = {"tenants": proposed, "tenant_change_from": change_date}
    _json(client.patch(lease_url, json=change))
    changed = _json(client.get(leases_url, params={"building_uuid": building.public_uuid}))
    history = changed["active_leases"][0]["payers"]
    previous = next(row for row in history if row["public_uuid"] == first["public_uuid"])
    assert previous["valid_to"] == change_date
    assert previous["is_active"] is False
    assert {row["payer_name"] for row in history if row["valid_from"] == change_date} == {
        first["full_name"], replacement["full_name"],
    }
    assert rent.get_rent_charge_by_uuid(issued.public_uuid, organization_id=default_org.id).amount_due == Decimal("600")
    survivor = next(row for row in history if row["payer_name"] == replacement["full_name"])
    revised_tenants = [{**replacement, "public_uuid": survivor["public_uuid"]}]
    before = client.patch(lease_url, json={"tenants": revised_tenants, "tenant_change_from": start.isoformat()})
    assert before.status_code == 409
    assert before.json()["detail"]["earliest_effective_from"] == change_date
    blocked = client.patch(lease_url, json={"tenants": revised_tenants, "tenant_change_from": change_date})
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["earliest_effective_from"] == start.replace(month=2, day=2).isoformat()
    successor = next(row for row in history if row["payer_name"] == first["full_name"] and row["valid_from"] == change_date)
    record = repo.get_lease_payer_by_uuid(successor["public_uuid"], organization_id=default_org.id)
    repo.update_lease_payer(replace(record, user_id=None), organization_id=default_org.id)
    db_session.commit()
    _json(client.patch(lease_url, json={"tenants": revised_tenants, "tenant_change_from": change_date}))
    revised = _json(client.get(leases_url, params={"building_uuid": building.public_uuid}))
    rows = revised["active_leases"][0]["payers"]
    assert [(row["payer_name"], Decimal(row["split_value"])) for row in rows if row["valid_from"] == change_date] == [
        (replacement["full_name"], Decimal("100")),
    ]


def test_join_code_is_single_use_and_discovery_only_reveals_opt_in_match(
    client, db_session, default_org, second_org, property_setup, monkeypatch,
):
    monkeypatch.setenv("KOINOHRISTA_MASTER_KEY", Fernet.generate_key().decode("ascii"))
    building, first, second, _, manager = property_setup
    requester = _user(db_session, second_org, "requester@example.test",
                      ("org_admin", "organization", None))
    buildings = f"{API}/buildings"
    _login(client, manager, default_org)
    code = _json(client.post(f"{buildings}/{building.public_uuid}/apartments/{first.public_uuid}/join-codes",
                             json={}), 201)["code"]
    _login(client, requester, second_org)
    assert client.get(f"{buildings}/{building.public_uuid}").status_code == 404
    address = {"address": "CASE street 12", "country_code": "GR"}
    hidden = _json(client.post(f"{buildings}/address-discovery", json=address))
    missing = _json(client.post(f"{buildings}/address-discovery", json={"address": "Unknown 51"}))
    assert hidden == missing == {"match_found": False, "request_token": None}

    default_org.allow_address_discovery = True
    db_session.commit()
    match = _json(client.post(f"{buildings}/address-discovery", json=address))
    assert set(match) == {"match_found", "request_token"}
    assert match["match_found"] is True and match["request_token"]
    link = _json(client.post(f"{buildings}/link-requests", json={
        "request_token": match["request_token"], "apartment_label": second.name,
    }), 201)
    assert set(link) == {"public_uuid", "status"} and link["status"] == "pending"
    queue_url = f"{buildings}/{building.public_uuid}/link-requests"
    assert client.get(queue_url).status_code == 404
    redeemed = _json(client.post(f"{buildings}/join-by-code", json={"code": code}))
    assert (redeemed["building_uuid"], redeemed["apartment_uuid"], redeemed["granted_role"]) == (
        building.public_uuid, first.public_uuid, "unit_owner",
    )
    replay = client.post(f"{buildings}/join-by-code", json={"code": code})
    invalid = client.post(f"{buildings}/join-by-code", json={"code": "invalid-code"})
    assert replay.status_code == 409
    assert invalid.status_code == 404

    _login(client, manager, default_org)
    pending = _json(client.get(queue_url))
    assert [row["public_uuid"] for row in pending] == [link["public_uuid"]]
    decision = _json(client.post(f"{queue_url}/{link['public_uuid']}/decision", json={
        "decision": "approved", "apartment_uuid": second.public_uuid,
    }))
    assert decision["status"] == "approved"
    assert _login(client, requester, default_org)["active_roles"] == ["unit_owner"]
    roles = SQLAlchemyIAMRepository(db_session).list_active_user_roles(
        requester.id, organization_id=default_org.id,
    )
    assert {(role.role, role.scope_type, role.scope_id) for role in roles} == {
        ("unit_owner", "unit", first.id), ("unit_owner", "unit", second.id),
    }
