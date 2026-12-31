"""Import and compare canonical v2 property and payment records in isolated sessions."""
from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.database import DATABASE_URL, _run_alembic_upgrade_head, create_db_engine
from app.db.models.building import (
    AllocationProfile,
    Apartment,
    Building,
    Lease,
    LeasePayer,
    MeterReadingSnapshot,
    OilPurchase,
    Submeter,
    SubmeterParticipant,
    UnitOwner,
)
from app.db.models.iam import IamUser
from app.db.models.ledger import (
    AdvanceRequest,
    AdvanceSettlement,
    CreditEntry,
    CreditSource,
    ExpenseAllocation,
    ExpenseBill,
    InterSiloSettlement,
)
from app.db.models.rent import LeaseRentTerm, RentCharge, RentChargeBeneficiary, RentChargePayer
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.exporter import ExcelExporter
from app.iam.interfaces import ActorContext
from app.importer import CanonicalExcelAdapter, ImportCommitResult, ImportScope, WorkbookBundle, WorkbookImportService
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from scripts._personal_iam import bootstrap_cli_actor, finish_cli_import


@dataclass(frozen=True, slots=True)
class ParityReport:
    """Result of comparing Direct DB Import vs. Canonical `.xlsx` Roundtrip Import."""

    is_identical: bool
    differences: tuple[str, ...]
    direct_counts: dict[str, int]
    roundtrip_counts: dict[str, int]
    direct_owner_users: int = 0
    roundtrip_owner_users: int = 0


def _compare_snapshots(
    snap_a: dict[str, Any], snap_b: dict[str, Any], *, label_a: str, label_b: str
) -> list[str]:
    diffs: list[str] = []
    for section in sorted(set(snap_a) | set(snap_b)):
        list_a = snap_a.get(section, [])
        list_b = snap_b.get(section, [])
        if list_a != list_b:
            diffs.append(
                f"Section '{section}' differs: {label_a}={len(list_a)} vs {label_b}={len(list_b)}"
            )
            for idx, (a_item, b_item) in enumerate(zip(list_a, list_b)):
                if a_item != b_item:
                    diffs.append(f"  [{section}#{idx}] {label_a}={a_item} != {label_b}={b_item}")
                    break
    return diffs


def _count_owner_users(session: Session, organization_id: int) -> int:
    owner_user_ids = {
        uid for uid in session.scalars(
            select(UnitOwner.user_id).where(
                UnitOwner.organization_id == organization_id,
                UnitOwner.user_id.is_not(None),
            )
        )
    }
    if not owner_user_ids:
        return 0
    return len(
        session.scalars(
            select(IamUser.id).where(IamUser.id.in_(owner_user_ids), IamUser.is_active.is_(True))
        ).all()
    )


def _snapshot_database_state(session: Session, organization_id: int) -> dict[str, Any]:
    """Capture a canonical, ID/UUID-independent snapshot of all persisted v2 domain records."""
    b_repo = SQLAlchemyBuildingRepository(session)
    l_repo = SQLAlchemyLedgerRepository(session)

    buildings = sorted(
        b_repo.list_buildings(organization_id=organization_id, active_only=False),
        key=lambda b: (b.address, b.name),
    )
    snap: dict[str, Any] = {
        "buildings": [],
        "apartments": [],
        "owners": [],
        "allocation_shares": [],
        "leases": [],
        "expense_bills": [],
        "expense_allocations": [],
        "submeters": [],
        "submeter_participants": [],
        "meter_readings": [],
        "credit_sources": [],
        "credit_entries": [],
        "inter_silo_settlements": [],
        "advance_requests": [],
        "advance_settlements": [],
        "payments": [],
        "oil_purchases": [],
        "oil_tank_balances": [],
        "oil_tank_settlements": [],
        "statements": [],
        "assessments": [],
    }

    def by_id(model):
        return {r.id: r for r in session.scalars(select(model).where(model.organization_id == organization_id))}

    blds_by_id = by_id(Building)
    apts_by_id_all = by_id(Apartment)
    profiles_by_id_all = by_id(AllocationProfile)
    bills_by_id_all = by_id(ExpenseBill)
    submeters_by_id_all = by_id(Submeter)
    oil_purchases_by_id_all = by_id(OilPurchase)
    leases = by_id(Lease)
    payers = by_id(LeasePayer)
    owners = by_id(UnitOwner)
    terms = by_id(LeaseRentTerm)
    charges = by_id(RentCharge)
    shares = by_id(RentChargePayer)
    snap["lease_payers"] = sorted((p.public_uuid, leases[p.lease_id].public_uuid, p.payer_name,
                                   p.valid_from, p.valid_to) for p in payers.values())
    snap["terms"] = sorted((t.public_uuid, leases[t.lease_id].public_uuid, t.monthly_amount,
                            t.valid_from, t.valid_to) for t in terms.values())
    snap["charges"] = sorted((c.public_uuid, leases[c.lease_id].public_uuid,
                              terms[c.rent_term_id].public_uuid, c.period_start, c.period_end, c.amount_due)
                             for c in charges.values())
    snap["shares"] = sorted((p.public_uuid, charges[p.rent_charge_id].public_uuid,
                             payers[p.payer_id].public_uuid, p.amount_responsible) for p in shares.values())
    snap["beneficiaries"] = sorted((charges[r.rent_charge_id].public_uuid,
                                    owners[r.beneficiary_id].public_uuid, r.amount_expected)
                                   for r in by_id(RentChargeBeneficiary).values())
    def _sort_rows(rows):
        return sorted(rows, key=lambda t: tuple("" if v is None else str(v) for v in t))

    snap["submeters"] = _sort_rows(
        (
            blds_by_id[m.building_id].address or blds_by_id[m.building_id].name,
            apts_by_id_all[m.apartment_id].name,
            profiles_by_id_all[m.profile_id].code if m.profile_id in profiles_by_id_all else None,
            m.meter_code,
            m.unit,
            str(Decimal(str(m.initial_reading)).normalize()),
            m.initial_reading_date.isoformat(),
            m.is_active,
        )
        for m in submeters_by_id_all.values()
    )
    snap["submeter_participants"] = sorted(
        (
            blds_by_id[pt.building_id].address or blds_by_id[pt.building_id].name,
            profiles_by_id_all[pt.profile_id].code,
            apts_by_id_all[pt.apartment_id].name,
            pt.is_active,
        )
        for pt in by_id(SubmeterParticipant).values()
    )
    snap["meter_readings"] = _sort_rows(
        (
            blds_by_id[r.building_id].address or blds_by_id[r.building_id].name,
            apts_by_id_all[r.apartment_id].name,
            submeters_by_id_all[r.meter_id].meter_code,
            bills_by_id_all[r.expense_bill_id].public_uuid if r.expense_bill_id in bills_by_id_all else None,
            r.reading_type,
            str(Decimal(str(r.current_reading)).normalize()),
            r.reading_date.isoformat(),
            r.is_frozen,
        )
        for r in by_id(MeterReadingSnapshot).values()
    )
    snap["expense_allocations"] = _sort_rows(
        (
            bills_by_id_all[ea.expense_bill_id].public_uuid,
            apts_by_id_all[ea.apartment_id].name,
            payers[ea.lease_payer_id].public_uuid if ea.lease_payer_id in payers else None,
            owners[ea.unit_owner_id].public_uuid if ea.unit_owner_id in owners else None,
            ea.collection_mode,
            ea.currency,
            str(Decimal(str(ea.share_pct)).normalize()),
            str(ea.amount_due),
            str(ea.amount_paid),
            ea.status,
        )
        for ea in by_id(ExpenseAllocation).values()
    )
    credit_sources_by_id = by_id(CreditSource)
    snap["credit_sources"] = _sort_rows(
        (
            cs.public_uuid,
            blds_by_id[cs.building_id].address or blds_by_id[cs.building_id].name,
            apts_by_id_all[cs.apartment_id].name,
            payers[cs.lease_payer_id].public_uuid if cs.lease_payer_id in payers else None,
            owners[cs.unit_owner_id].public_uuid if cs.unit_owner_id in owners else None,
            cs.silo,
            cs.beneficiary_type,
            cs.source_type,
            cs.currency,
            str(cs.original_amount),
            cs.effective_date.isoformat(),
            cs.is_restricted,
        )
        for cs in credit_sources_by_id.values()
    )
    snap["credit_entries"] = _sort_rows(
        (
            ce.public_uuid,
            credit_sources_by_id[ce.credit_source_id].public_uuid,
            ce.entry_type,
            ce.target_type,
            ce.currency,
            str(ce.amount),
            ce.effective_date.isoformat(),
        )
        for ce in by_id(CreditEntry).values()
    )
    snap["inter_silo_settlements"] = sorted(
        (
            iss.public_uuid,
            iss.from_silo,
            iss.to_silo,
            iss.currency,
            str(iss.amount),
            iss.effective_date.isoformat(),
            iss.cash_status,
        )
        for iss in by_id(InterSiloSettlement).values()
    )
    adv_reqs_by_id = by_id(AdvanceRequest)
    snap["advance_requests"] = sorted(
        (
            ar.public_uuid,
            blds_by_id[ar.building_id].address or blds_by_id[ar.building_id].name,
            ar.title,
            ar.status,
            ar.currency,
            str(ar.total_requested),
        )
        for ar in adv_reqs_by_id.values()
    )
    snap["advance_settlements"] = _sort_rows(
        (
            st.public_uuid,
            adv_reqs_by_id[st.advance_request_id].public_uuid,
            bills_by_id_all[st.expense_bill_id].public_uuid if st.expense_bill_id in bills_by_id_all else None,
            oil_purchases_by_id_all[st.oil_purchase_id].public_uuid if st.oil_purchase_id in oil_purchases_by_id_all else None,
            st.currency,
            str(st.actual_total_amount),
            str(st.collected_total_amount),
        )
        for st in by_id(AdvanceSettlement).values()
    )

    for b in buildings:
        assert b.id is not None
        b_key = b.address or b.name
        snap["buildings"].append(
            {
                "name": b.name,
                "address": b.address,
                "city": b.city,
                "country_code": b.country_code,
                "base_currency": b.base_currency,
                "billing_model": b.billing_model,
                "rent_period_type": b.rent_period_type,
                "includes_utilities": b.includes_utilities,
                "has_oil_tank": b.has_oil_tank,
                "oil_cm_to_liters": str(b.oil_cm_to_liters) if b.oil_cm_to_liters is not None else None,
            }
        )
        apts = sorted(
            b_repo.list_apartments_for_building(b.id, organization_id=organization_id, active_only=False),
            key=lambda a: a.name,
        )
        apts_by_id = {a.id: a.name for a in apts if a.id is not None}

        for a in apts:
            assert a.id is not None
            snap["apartments"].append(
                {
                    "building": b_key,
                    "name": a.name,
                    "floor": a.floor,
                }
            )
            for o in sorted(
                b_repo.list_unit_owners_for_apartment(a.id, organization_id=organization_id, active_only=False),
                key=lambda x: x.owner_name,
            ):
                snap["owners"].append(
                    {
                        "building": b_key,
                        "apartment": a.name,
                        "owner_name": o.owner_name,
                        "share_pct": str(o.ownership_share_pct),
                        "ownership_type": o.ownership_type,
                    }
                )
            for lease in sorted(
                b_repo.list_leases_for_apartment(a.id, organization_id=organization_id),
                key=lambda x: (x.start_date.isoformat(), x.tenant_name),
            ):
                snap["leases"].append(
                    {
                        "building": b_key,
                        "apartment": a.name,
                        "tenant_name": lease.tenant_name,
                        "start_date": lease.start_date.isoformat(),
                        "end_date": lease.end_date.isoformat() if lease.end_date else None,
                        "monthly_rent": str(lease.monthly_rent),
                        "salutation_gender": lease.salutation_gender,
                        "extra_doorbell_name": lease.extra_doorbell_name,
                        "is_owner_occupied": lease.is_owner_occupied,
                        "is_active": lease.is_active,
                    }
                )

        for profile in sorted(
            b_repo.list_allocation_profiles_for_building(b.id, organization_id=organization_id),
            key=lambda p: (p.code, p.name),
        ):
            for share in sorted(profile.shares, key=lambda s: apts_by_id.get(s.apartment_id, "")):
                snap["allocation_shares"].append(
                    {
                        "building": b_key,
                        "profile_name": profile.name,
                        "profile_code": profile.code,
                        "apartment": apts_by_id.get(share.apartment_id),
                        "share_value": str(Decimal(str(share.share_value)).normalize()),
                        "allocation_method": profile.allocation_method,
                        "default_collection_mode": profile.default_collection_mode,
                        "closed_unit_owner_pct": (
                            None if profile.closed_unit_owner_pct is None
                            else str(Decimal(str(profile.closed_unit_owner_pct)).normalize())
                        ),
                        "is_default": profile.is_default,
                    }
                )

        for bill in sorted(
            l_repo.list_expense_bills(b.id, organization_id=organization_id),
            key=lambda x: (
                x.billing_year, x.billing_month, x.collection_mode, x.status, x.title, str(x.amount_base),
            ),
        ):
            snap["expense_bills"].append(
                {
                    "building": b_key,
                    "title": bill.title,
                    "year": bill.billing_year,
                    "month": bill.billing_month,
                    "amount_base": str(bill.amount_base),
                    "bill_date": bill.bill_date.isoformat() if bill.bill_date else None,
                    "collection_mode": bill.collection_mode,
                    "status": bill.status,
                    "silo": bill.silo,
                    "beneficiary_type": bill.beneficiary_type,
                    "origin_type": bill.origin_type,
                    "entry_direction": bill.entry_direction,
                    "allocation_profile": (
                        profiles_by_id_all[bill.allocation_profile_id].code
                        if bill.allocation_profile_id in profiles_by_id_all
                        else None
                    ),
                    "notes": bill.notes,
                }
            )

        pmt_entries: list[dict[str, Any]] = []
        for pmt in l_repo.list_payments(b.id, organization_id=organization_id):
            assert pmt.id is not None
            allocs = l_repo.list_allocations_for_payment(pmt.id, organization_id=organization_id)
            alloc_summary = sorted(
                (al.target_type, al.billing_year, al.billing_month, str(al.allocated_amount),
                 shares[al.rent_charge_payer_id].public_uuid if al.rent_charge_payer_id else "")
                for al in allocs
            )
            pmt_entries.append(
                {
                    "building": b_key,
                    "apartment": apts_by_id.get(pmt.apartment_id),
                    "payment_date": pmt.payment_date.isoformat(),
                    "amount_base": str(pmt.amount_base),
                    "payer_type": pmt.payer_type,
                    "payment_method": pmt.payment_method,
                    "lease": leases[pmt.lease_id].public_uuid if pmt.lease_id else None,
                    "payer": payers[pmt.lease_payer_id].public_uuid if pmt.lease_payer_id else None,
                    "receipt_flag": pmt.receipt_file_metadata_flag,
                    "notes": pmt.notes,
                    "allocations": alloc_summary,
                }
            )
        snap["payments"].extend(
            sorted(
                pmt_entries,
                key=lambda x: (
                    x["building"],
                    x["apartment"] or "",
                    x["payment_date"],
                    x["amount_base"],
                    json.dumps(x["allocations"]),
                ),
            )
        )

        for op in sorted(
            b_repo.list_oil_purchases(b.id, organization_id=organization_id),
            key=lambda x: (x.purchase_date.isoformat(), str(x.liters), str(x.total_cost)),
        ):
            snap["oil_purchases"].append(
                {
                    "building": b_key,
                    "purchase_date": op.purchase_date.isoformat(),
                    "liters": str(op.liters),
                    "price_per_liter": str(op.price_per_liter),
                    "total_cost": str(op.total_cost),
                    "supplier_name": op.supplier_name,
                    "invoice_number": op.invoice_number,
                }
            )

        balances = b_repo.list_oil_tank_balances(b.id, organization_id=organization_id)
        balance_uuids = {ob.id: ob.public_uuid for ob in balances}
        for ob in sorted(
            balances,
            key=lambda x: (x.measured_at.isoformat(), x.measurement_type, str(x.liters)),
        ):
            snap["oil_tank_balances"].append(
                {
                    "building": b_key,
                    "measured_at": ob.measured_at.isoformat(),
                    "level_cm": str(ob.level_cm) if ob.level_cm is not None else None,
                    "liters": str(ob.liters),
                    "estimated_value": str(ob.estimated_value),
                    "measurement_type": ob.measurement_type,
                    "apartment": apts_by_id.get(ob.apartment_id) if ob.apartment_id else None,
                }
            )

        for st in b_repo.list_oil_tank_settlements(building_id=b.id, organization_id=organization_id):
            snap["oil_tank_settlements"].append((
                st.public_uuid, balance_uuids[st.oil_tank_balance_id], apts_by_id[st.apartment_id],
                leases[st.lease_id].public_uuid, st.settlement_date, st.status, st.share_pct, st.net_amount,
                tuple((p.public_uuid, p.payer_name, p.net_amount) for p in st.payers),
            ))

        for stmt in sorted(
            l_repo.list_statements_for_building(b.id, organization_id=organization_id),
            key=lambda x: (x.year, x.month),
        ):
            assert stmt.id is not None
            snap["statements"].append(
                {
                    "building": b_key,
                    "year": stmt.year,
                    "month": stmt.month,
                    "status": stmt.status,
                    "currency": stmt.currency,
                    "total_amount": str(stmt.total_amount),
                }
            )
            for assess in sorted(
                l_repo.list_assessments_for_statement(stmt.id, organization_id=organization_id),
                key=lambda x: (apts_by_id.get(x.apartment_id, ""), x.payer_responsibility),
            ):
                snap["assessments"].append(
                    {
                        "building": b_key,
                        "year": stmt.year,
                        "month": stmt.month,
                        "apartment": apts_by_id.get(assess.apartment_id),
                        "payer_responsibility": assess.payer_responsibility,
                        "amount_due": str(assess.amount_due),
                        "amount_paid": str(assess.amount_paid),
                        "balance_due": str(assess.balance_due),
                        "status": assess.status,
                    }
                )

    return snap


def _bootstrap_roundtrip_admin(session: Session) -> tuple[Any, ActorContext]:
    """Create a persistent org_admin inside an isolated temporary roundtrip DB for multi-pass imports."""
    from app.db.models.iam import IamOrganization

    org = session.scalar(select(IamOrganization).where(IamOrganization.name == "Default Organization"))
    if org is None:
        org = IamOrganization(name="Default Organization", subscription_tier="pro")
        session.add(org)
        session.flush()
    iam = SQLAlchemyIAMRepository(session)
    user = iam.get_user_by_email("roundtrip-admin@example.invalid")
    if user is None:
        user = iam.create_user(IamUserRecord(email="roundtrip-admin@example.invalid", is_active=True))
    assert user.id is not None and org.id is not None
    if not any(
        r.role == "org_admin" and r.scope_type == "organization" and not r.is_read_only
        for r in iam.list_active_user_roles(user.id, organization_id=org.id)
    ):
        iam.grant_user_role(
            IamUserRoleRecord(
                user_id=user.id, organization_id=org.id, role="org_admin", scope_type="organization",
            )
        )
    return org, ActorContext(
        user_uuid=user.public_uuid, organization_uuid=org.public_uuid, active_role="org_admin",
    )


def verify_parity(bundle: WorkbookBundle, *, passes: int = 2) -> ParityReport:
    """Verify 100% DB state parity between Direct DB Import and Canonical `.xlsx` Roundtrip Import."""
    if passes < 1:
        raise ValueError("passes must be >= 1")
    with tempfile.TemporaryDirectory(prefix="koinohrista_parity_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        db_direct_path = tmp_path / "direct.db"
        db_roundtrip_path = tmp_path / "roundtrip.db"

        eng_direct = create_db_engine(f"sqlite:///{db_direct_path.as_posix()}")
        eng_roundtrip = create_db_engine(f"sqlite:///{db_roundtrip_path.as_posix()}")
        try:
            _run_alembic_upgrade_head(eng_direct)
            _run_alembic_upgrade_head(eng_roundtrip)

            SessionDirect = sessionmaker(bind=eng_direct, autoflush=False, autocommit=False, expire_on_commit=False)
            SessionRoundtrip = sessionmaker(
                bind=eng_roundtrip, autoflush=False, autocommit=False, expire_on_commit=False
            )

            diffs: list[str] = []

            # Path A: Direct DB Import (repeated `passes` times to verify idempotency)
            snap_direct_first: dict[str, Any] = {}
            snap_direct: dict[str, Any] = {}
            direct_owner_users = 0
            for pass_no in range(1, passes + 1):
                with SessionDirect() as sess_a:
                    org_a, actor_a = bootstrap_cli_actor(sess_a)
                    assert org_a.id is not None
                    WorkbookImportService(sess_a).commit(
                        bundle,
                        actor_a,
                        scope=ImportScope(import_strategy="append_upsert"),
                        mode="personal_ods_direct",
                        skip_preview_token=True,
                    )
                    finish_cli_import(sess_a, org_a, actor_a, bundle)
                    sess_a.commit()
                    snap_direct = _snapshot_database_state(sess_a, org_a.id)
                    owner_users_a = _count_owner_users(sess_a, org_a.id)
                    if pass_no == 1:
                        snap_direct_first = snap_direct
                        direct_owner_users = owner_users_a
                    else:
                        diffs.extend(
                            _compare_snapshots(
                                snap_direct_first, snap_direct,
                                label_a="direct_p1", label_b=f"direct_p{pass_no}",
                            )
                        )
                        if owner_users_a != direct_owner_users:
                            diffs.append(
                                f"Direct owner_users changed on pass {pass_no}: {direct_owner_users} vs {owner_users_a}"
                            )

            # Path B: ODS -> Canonical .xlsx -> Standard Import (repeated `passes` times)
            xlsx_bytes = ExcelExporter().export_bundle_to_xlsx(bundle)
            parsed = CanonicalExcelAdapter().parse_file(xlsx_bytes, filename="personal_canonical.xlsx")
            if parsed.has_errors:
                err_msgs = tuple(
                    f"Canonical parse error ({w.sheet_name} row {w.row_number}): {w.message}"
                    for w in parsed.warnings
                    if w.severity == "error"
                )
                return ParityReport(
                    is_identical=False,
                    differences=err_msgs,
                    direct_counts={k: len(v) for k, v in snap_direct.items()},
                    roundtrip_counts={},
                    direct_owner_users=direct_owner_users,
                    roundtrip_owner_users=0,
                )

            snap_roundtrip_first: dict[str, Any] = {}
            snap_roundtrip: dict[str, Any] = {}
            roundtrip_owner_users = 0
            for pass_no in range(1, passes + 1):
                with SessionRoundtrip() as sess_b:
                    org_b, actor_b = _bootstrap_roundtrip_admin(sess_b)
                    assert org_b.id is not None
                    WorkbookImportService(sess_b).commit(
                        parsed.bundle,
                        actor_b,
                        scope=ImportScope(import_strategy="append_upsert"),
                        mode="standard",
                        skip_preview_token=True,
                    )
                    sess_b.commit()
                    snap_roundtrip = _snapshot_database_state(sess_b, org_b.id)
                    owner_users_b = _count_owner_users(sess_b, org_b.id)
                    if pass_no == 1:
                        snap_roundtrip_first = snap_roundtrip
                        roundtrip_owner_users = owner_users_b
                    else:
                        diffs.extend(
                            _compare_snapshots(
                                snap_roundtrip_first, snap_roundtrip,
                                label_a="xlsx_p1", label_b=f"xlsx_p{pass_no}",
                            )
                        )
                        if owner_users_b != roundtrip_owner_users:
                            diffs.append(
                                f"XLSX owner_users changed on pass {pass_no}: {roundtrip_owner_users} vs {owner_users_b}"
                            )
        finally:
            eng_direct.dispose()
            eng_roundtrip.dispose()

    diffs.extend(
        _compare_snapshots(snap_direct, snap_roundtrip, label_a="direct", label_b="roundtrip")
    )

    return ParityReport(
        is_identical=len(diffs) == 0,
        differences=tuple(diffs),
        direct_counts={k: len(v) for k, v in snap_direct.items()},
        roundtrip_counts={k: len(v) for k, v in snap_roundtrip.items()},
        direct_owner_users=direct_owner_users,
        roundtrip_owner_users=roundtrip_owner_users,
    )


def import_bundle_direct(
    bundle: WorkbookBundle,
    *,
    database_url: str | None = None,
    organization_name: str = "Default Organization",
    actor_email: str | None = None,
    strategy: str = "append_upsert",
) -> ImportCommitResult:
    """Import a `WorkbookBundle` directly into the configured v2 database."""
    target_url = (database_url or "").strip() or DATABASE_URL
    eng = create_db_engine(target_url)
    try:
        _run_alembic_upgrade_head(eng)
        # The imported property data and IAM provisioning share the outer transaction.
        with eng.begin() as conn, Session(
            bind=conn, autoflush=False, expire_on_commit=False, join_transaction_mode="rollback_only",
        ) as session:
            org, actor = bootstrap_cli_actor(
                session, organization_name=organization_name, actor_email=actor_email
            )
            result = WorkbookImportService(session).commit(
                bundle,
                actor,
                scope=ImportScope(import_strategy=strategy),
                mode="personal_ods_direct",
                skip_preview_token=True,
            )
            finish_cli_import(session, org, actor, bundle)
            session.commit()
            return result
    finally:
        eng.dispose()
