"""Project and scope §9 finance ledgers (submeters, credits, inter-silo, advances)."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from app.domain.building import (
    AllocationProfileRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    MeterReadingSnapshotRecord,
    SubmeterRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import ExpenseBillRecord
from app.importer import schema
from app.repositories.interfaces import FinanceLedgerRepositoryPort

if TYPE_CHECKING:
    from app.exporter._scope import ExportScope


def load_finance_rows(
    finance_repo: FinanceLedgerRepositoryPort | None,
    organization_id: int,
    *,
    buildings: dict[int, BuildingRecord],
    apartments: dict[int, ApartmentRecord],
    profiles: dict[int, AllocationProfileRecord],
    submeters: dict[int, SubmeterRecord],
    readings: list[MeterReadingSnapshotRecord],
    bills: dict[int, ExpenseBillRecord],
    oil_purchases: dict[int, Any],
    leases: dict[int, LeaseRecord],
    payers: dict[int, LeasePayerRecord],
    owners: dict[int, UnitOwnerRecord],
    silo: str,
) -> dict[str, tuple[Any, ...]]:
    """Translate persisted §9 submeter, credit, inter-silo, and advance records to UUID rows."""
    building_uuids = {bid: b.public_uuid for bid, b in buildings.items()}
    apt_uuids = {aid: a.public_uuid for aid, a in apartments.items()}
    profile_uuids = {pid: p.public_uuid for pid, p in profiles.items()}
    bill_uuids = {bid: b.public_uuid for bid, b in bills.items()}
    purchase_uuids = {pid: p.public_uuid for pid, p in oil_purchases.items()}
    lease_uuids = {lid: l.public_uuid for lid, l in leases.items()}
    payer_uuids = {pid: p.public_uuid for pid, p in payers.items()}
    owner_uuids = {oid: o.public_uuid for oid, o in owners.items()}

    participant_rows: list[schema.SubmeterParticipantRow] = []
    for prof in profiles.values():
        if prof.allocation_method != "submeter":
            continue
        for participant in prof.participants:
            if participant.apartment_id not in apt_uuids:
                continue
            participant_rows.append(
                schema.SubmeterParticipantRow(
                    public_uuid=participant.public_uuid,
                    profile_uuid=prof.public_uuid,
                    apartment_uuid=apt_uuids[participant.apartment_id],
                    is_active=participant.is_active,
                    notes=None,
                )
            )

    reading_rows: list[schema.MeterReadingRow] = []
    for snap in readings:
        sm = submeters.get(snap.meter_id)
        if sm is None or snap.apartment_id not in apt_uuids:
            continue
        prof_uuid = profile_uuids.get(sm.profile_id) if sm.profile_id is not None else None
        if not prof_uuid:
            continue
        exp_uuid = (
            bill_uuids.get(snap.expense_bill_id) if snap.expense_bill_id is not None else None
        )
        reading_rows.append(
            schema.MeterReadingRow(
                public_uuid=snap.public_uuid,
                submeter_uuid=sm.public_uuid,
                profile_uuid=prof_uuid,
                apartment_uuid=apt_uuids[snap.apartment_id],
                expense_bill_uuid=exp_uuid,
                reading_type=snap.reading_type,
                reading_value=snap.current_reading,
                reading_date=snap.reading_date,
                notes=snap.notes,
            )
        )

    if finance_repo is None or not building_uuids:
        return {
            "submeter_participants": tuple(participant_rows),
            "meter_readings": tuple(reading_rows),
            "credit_sources": (),
            "credit_entries": (),
            "inter_silo_settlements": (),
            "advance_requests": (),
            "advance_settlements": (),
        }

    raw_sources = finance_repo.list_credit_sources(
        organization_id=organization_id,
        include_restricted=True,
    )
    scoped_sources = [
        src for src in raw_sources
        if src.id is not None
        and src.relationship.building_id in building_uuids
        and (src.relationship.apartment_id is None or src.relationship.apartment_id in apt_uuids)
        and (src.relationship.lease_id is None or src.relationship.lease_id in lease_uuids)
        and (src.relationship.lease_payer_id is None or src.relationship.lease_payer_id in payer_uuids)
        and (src.relationship.unit_owner_id is None or src.relationship.unit_owner_id in owner_uuids)
        and (
            src.relationship.beneficiary_type == "building"
            or src.relationship.beneficiary_id in owner_uuids
        )
    ]
    source_uuids_by_id = {src.id: src.public_uuid for src in scoped_sources if src.id is not None}

    credit_source_rows = tuple(
        schema.CreditSourceRow(
            public_uuid=src.public_uuid,
            building_uuid=building_uuids[src.relationship.building_id],
            apartment_uuid=(
                apt_uuids[src.relationship.apartment_id]
                if src.relationship.apartment_id is not None else None
            ),
            lease_uuid=(
                lease_uuids[src.relationship.lease_id]
                if silo != "BUILDING_SILO" and src.relationship.lease_id is not None else None
            ),
            lease_payer_uuid=(
                payer_uuids[src.relationship.lease_payer_id]
                if silo != "BUILDING_SILO" and src.relationship.lease_payer_id is not None else None
            ),
            unit_owner_uuid=(
                owner_uuids[src.relationship.unit_owner_id]
                if silo in ("ALL", "OWNERSHIP_SILO") and src.relationship.unit_owner_id is not None
                else None
            ),
            silo=src.relationship.silo,
            beneficiary_type=src.relationship.beneficiary_type,
            beneficiary_unit_owner_uuid=(
                owner_uuids[src.relationship.beneficiary_id]
                if silo in ("ALL", "OWNERSHIP_SILO")
                and src.relationship.beneficiary_type == "unit_owner"
                and src.relationship.beneficiary_id is not None
                else None
            ),
            source_type=src.source_type,
            currency=src.currency,
            amount=src.original_amount,
            effective_date=src.effective_date,
            is_restricted=src.is_restricted,
            notes=src.notes,
        )
        for src in scoped_sources
    )

    raw_entries = finance_repo.list_credit_entries(
        organization_id=organization_id,
        credit_source_ids=tuple(source_uuids_by_id),
    ) if source_uuids_by_id else []
    entry_by_id = {e.id: e for e in raw_entries if e.id is not None}
    credit_entry_rows = tuple(
        schema.CreditEntryRow(
            public_uuid=entry.public_uuid,
            credit_source_uuid=source_uuids_by_id[entry.credit_source_id],
            entry_type=entry.entry_type,
            target_type=entry.target.target_type if entry.target is not None else None,
            target_uuid=entry.target.target_uuid if entry.target is not None else None,
            currency=entry.currency,
            amount=entry.amount,
            effective_date=entry.effective_date,
            notes=entry.notes,
        )
        for entry in raw_entries
        if entry.credit_source_id in source_uuids_by_id
    )

    inter_silo_rows: list[schema.InterSiloSettlementRow] = []
    if silo == "ALL":
        for row in finance_repo.list_inter_silo_settlements(organization_id=organization_id):
            if row.building_id not in building_uuids or row.apartment_id not in apt_uuids:
                continue
            linked_entry = entry_by_id.get(row.credit_entry_id)
            if linked_entry is None or linked_entry.credit_source_id not in source_uuids_by_id:
                continue
            inter_silo_rows.append(
                schema.InterSiloSettlementRow(
                    public_uuid=row.public_uuid,
                    building_uuid=building_uuids[row.building_id],
                    apartment_uuid=apt_uuids[row.apartment_id],
                    credit_source_uuid=source_uuids_by_id[linked_entry.credit_source_id],
                    source_silo=row.from_silo,
                    target_silo=row.to_silo,
                    target_type=(
                        linked_entry.target.target_type
                        if linked_entry.target is not None else "inter_silo_settlement"
                    ),
                    target_uuid=(
                        linked_entry.target.target_uuid
                        if linked_entry.target is not None else row.counterpart_group_uuid
                    ),
                    currency=row.currency,
                    amount=row.amount,
                    settlement_date=row.effective_date,
                    cash_settled=(row.cash_status == "settled"),
                    notes=row.notes,
                )
            )

    adv_req_rows: list[schema.AdvanceRequestRow] = []
    adv_settle_rows: list[schema.AdvanceSettlementRow] = []
    if silo in ("ALL", "BUILDING_SILO"):
        for bld_id in building_uuids:
            bld_adv_uuids: dict[int, str] = {}
            reqs = finance_repo.list_advance_requests(
                organization_id=organization_id, building_id=bld_id
            )
            for req in reqs:
                if req.id is None:
                    continue
                if req.expense_bill_id is not None and req.expense_bill_id not in bill_uuids:
                    continue
                if req.allocation_profile_id is not None and req.allocation_profile_id not in profile_uuids:
                    continue
                bld_adv_uuids[req.id] = req.public_uuid
                ref_date = (
                    req.due_date
                    or (req.issued_at.date() if req.issued_at is not None else None)
                    or (req.created_at.date() if req.created_at is not None else None)
                )
                billing_year = ref_date.year if ref_date is not None else 1970
                billing_month = ref_date.month if ref_date is not None else 1
                adv_req_rows.append(
                    schema.AdvanceRequestRow(
                        public_uuid=req.public_uuid,
                        building_uuid=building_uuids[req.building_id],
                        allocation_profile_uuid=(
                            profile_uuids[req.allocation_profile_id]
                            if req.allocation_profile_id is not None else None
                        ),
                        title=req.title,
                        status=req.status,
                        currency=req.currency,
                        total_amount=req.total_requested,
                        billing_year=billing_year,
                        billing_month=billing_month,
                        due_date=req.due_date,
                        notes=req.notes,
                        expense_bill_uuid=bill_uuids.get(req.expense_bill_id) if req.expense_bill_id else None,
                    )
                )
            if bld_adv_uuids:
                for settle in finance_repo.list_advance_settlements(
                    organization_id=organization_id,
                    building_id=bld_id,
                    advance_request_ids=tuple(bld_adv_uuids),
                ):
                    if settle.advance_request_id not in bld_adv_uuids:
                        continue
                    adv_settle_rows.append(
                        schema.AdvanceSettlementRow(
                            public_uuid=settle.public_uuid,
                            advance_request_uuid=bld_adv_uuids[settle.advance_request_id],
                            expense_bill_uuid=(
                                bill_uuids.get(settle.expense_bill_id)
                                if settle.expense_bill_id is not None else None
                            ),
                            oil_purchase_uuid=(
                                purchase_uuids.get(settle.oil_purchase_id)
                                if settle.oil_purchase_id is not None else None
                            ),
                            currency=settle.currency,
                            actual_amount=settle.actual_total_amount,
                            collected_amount=settle.collected_total_amount,
                            settled_date=settle.settled_at.date(),
                            notes=settle.notes,
                        )
                    )

    return {
        "submeter_participants": tuple(participant_rows),
        "meter_readings": tuple(reading_rows),
        "credit_sources": credit_source_rows,
        "credit_entries": credit_entry_rows,
        "inter_silo_settlements": tuple(inter_silo_rows),
        "advance_requests": tuple(adv_req_rows),
        "advance_settlements": tuple(adv_settle_rows),
    }


def scoped_finance_rows(
    bundle: schema.WorkbookBundle,
    scope: ExportScope,
    sheets: frozenset[str],
    buildings: tuple[schema.BuildingRow, ...],
    apartments: tuple[schema.ApartmentRow, ...],
    allocation_shares: tuple[schema.AllocationShareRow, ...],
    leases: tuple[schema.LeaseRow, ...],
    owners: tuple[schema.OwnerRow, ...],
    expense_bills: tuple[schema.ExpenseBillRow, ...],
) -> dict[str, tuple[Any, ...]]:
    """Filter §9 finance rows by Silo, property, relationship, and period before export."""
    if not sheets.intersection(schema.FINANCE_LEDGER_SHEETS):
        return {field: () for field, _ in schema.FINANCE_LEDGER_SHEETS.values()}

    silo = scope.silo or "ALL"
    has_period = scope.year is not None or scope.month is not None

    def matches_period(year: int | None, month: int | None) -> bool:
        if scope.year is not None and year != scope.year:
            return False
        if scope.month is not None and month != scope.month:
            return False
        return True

    bld_uuids = {b.public_uuid for b in buildings if b.public_uuid}
    bld_addrs = {b.address.strip() or b.name.strip() for b in buildings}
    apt_uuids = {a.public_uuid for a in apartments if a.public_uuid}
    owner_uuids = {o.public_uuid for o in owners if o.public_uuid}
    lease_uuids = {l.public_uuid for l in leases if l.public_uuid}
    # Advance due dates and settlements can fall outside their bill's period.
    scoped_bill_uuids = {eb.public_uuid for eb in expense_bills if eb.public_uuid}
    visible_bill_uuids = {
        eb.public_uuid for eb in expense_bills if eb.public_uuid and matches_period(eb.billing_year, eb.billing_month)
    }

    profile_uuids = {
        s.profile_public_uuid for s in allocation_shares if s.profile_public_uuid
    }
    if not profile_uuids and bundle.allocation_shares:
        profile_uuids = {
            s.profile_public_uuid
            for s in bundle.allocation_shares
            if s.profile_public_uuid and s.building_address in bld_addrs
        }

    if silo == "TENANCY_SILO":
        if scope.lease_payer_uuids is None:
            payer_uuids: set[str] = set()
        else:
            payer_uuids = {
                p.public_uuid
                for p in bundle.lease_payers
                if p.lease_uuid in lease_uuids and p.public_uuid in scope.lease_payer_uuids
            }
    else:
        payer_uuids = {
            p.public_uuid
            for p in bundle.lease_payers
            if not lease_uuids or p.lease_uuid in lease_uuids
        }

    participants = tuple(
        row for row in bundle.submeter_participants
        if silo in ("ALL", "BUILDING_SILO")
        and schema.SHEET_SUBMETER_PARTICIPANTS in sheets
        and row.apartment_uuid in apt_uuids
        and (not profile_uuids or row.profile_uuid in profile_uuids)
    )

    readings_out: list[schema.MeterReadingRow] = []
    if silo in ("ALL", "BUILDING_SILO") and schema.SHEET_METER_READINGS in sheets:
        for row in bundle.meter_readings:
            if row.apartment_uuid not in apt_uuids:
                continue
            if profile_uuids and row.profile_uuid not in profile_uuids:
                continue
            if not matches_period(row.reading_date.year, row.reading_date.month):
                continue
            exp_uuid = row.expense_bill_uuid
            if (
                exp_uuid is not None
                and schema.SHEET_EXPENSE_BILLS in sheets
                and exp_uuid not in visible_bill_uuids
            ):
                exp_uuid = None
            readings_out.append(
                replace(row, expense_bill_uuid=exp_uuid) if exp_uuid != row.expense_bill_uuid else row
            )

    restricted_scope = (
        silo != "ALL"
        or not scope.include_inactive
        or any(
            val is not None
            for val in (scope.building_uuids, scope.apartment_uuids, scope.lease_uuids, scope.lease_payer_uuids)
        )
    )

    credit_sources_out: list[schema.CreditSourceRow] = []
    allowed_source_uuids: set[str] = set()
    scope_source_uuids: set[str] = set()
    for row in bundle.credit_sources:
        if row.building_uuid not in bld_uuids:
            continue
        if row.apartment_uuid is not None and row.apartment_uuid not in apt_uuids:
            continue
        if scope.apartment_uuids is not None and row.apartment_uuid not in apt_uuids:
            continue
        if scope.lease_uuids is not None and row.lease_uuid not in lease_uuids:
            continue
        if silo == "BUILDING_SILO":
            if row.silo != "building" or row.beneficiary_type != "building":
                continue
            if row.unit_owner_uuid is not None and scope.lease_uuids is not None:
                continue
            masked_row = replace(
                row,
                lease_uuid=None,
                lease_payer_uuid=None,
                unit_owner_uuid=None,
                beneficiary_unit_owner_uuid=None,
            )
        elif silo == "OWNERSHIP_SILO":
            if row.silo != "ownership":
                continue
            if row.unit_owner_uuid is not None and row.unit_owner_uuid not in owner_uuids:
                continue
            if (
                row.beneficiary_unit_owner_uuid is not None
                and row.beneficiary_unit_owner_uuid not in owner_uuids
            ):
                continue
            masked_row = row
        elif silo == "TENANCY_SILO":
            if (
                row.lease_uuid not in lease_uuids
                or row.lease_payer_uuid not in payer_uuids
                or row.unit_owner_uuid is not None
            ):
                continue
            masked_row = replace(row, beneficiary_unit_owner_uuid=None, unit_owner_uuid=None)
        else:
            if restricted_scope:
                if row.lease_uuid is not None and row.lease_uuid not in lease_uuids:
                    continue
                if row.unit_owner_uuid is not None and row.unit_owner_uuid not in owner_uuids:
                    continue
            masked_row = row

        scope_source_uuids.add(row.public_uuid)
        if not matches_period(row.effective_date.year, row.effective_date.month):
            continue
        allowed_source_uuids.add(row.public_uuid)
        if schema.SHEET_CREDIT_SOURCES in sheets:
            credit_sources_out.append(masked_row)

    credit_entries_out = tuple(
        row for row in bundle.credit_entries
        if schema.SHEET_CREDIT_ENTRIES in sheets
        and (
            row.credit_source_uuid in scope_source_uuids
            if has_period
            else row.credit_source_uuid in allowed_source_uuids
        )
        and matches_period(row.effective_date.year, row.effective_date.month)
    )

    inter_silo_out = tuple(
        row for row in bundle.inter_silo_settlements
        if silo == "ALL"
        and schema.SHEET_INTER_SILO_SETTLEMENTS in sheets
        and row.building_uuid in bld_uuids
        and row.apartment_uuid in apt_uuids
        and (not bundle.credit_sources or row.credit_source_uuid in scope_source_uuids)
        and matches_period(row.settlement_date.year, row.settlement_date.month)
    )

    building_adv_uuids: set[str] = set()
    advance_requests_out: list[schema.AdvanceRequestRow] = []
    allowed_adv_uuids: set[str] = set()
    if silo in ("ALL", "BUILDING_SILO"):
        for row in bundle.advance_requests:
            if row.building_uuid not in bld_uuids:
                continue
            if row.expense_bill_uuid is not None and row.expense_bill_uuid not in scoped_bill_uuids:
                continue
            if (
                row.allocation_profile_uuid is not None
                and profile_uuids
                and row.allocation_profile_uuid not in profile_uuids
            ):
                continue
            building_adv_uuids.add(row.public_uuid)
            if not matches_period(row.billing_year, row.billing_month):
                continue
            allowed_adv_uuids.add(row.public_uuid)
            if schema.SHEET_ADVANCE_REQUESTS in sheets:
                advance_requests_out.append(row)

    advance_settlements_out = tuple(
        row for row in bundle.advance_settlements
        if silo in ("ALL", "BUILDING_SILO")
        and schema.SHEET_ADVANCE_SETTLEMENTS in sheets
        and (row.expense_bill_uuid is None or row.expense_bill_uuid in scoped_bill_uuids)
        and (
            row.advance_request_uuid in building_adv_uuids
            if has_period
            else row.advance_request_uuid in allowed_adv_uuids
        )
        and matches_period(row.settled_date.year, row.settled_date.month)
    )

    return {
        "submeter_participants": participants,
        "meter_readings": tuple(readings_out),
        "credit_sources": tuple(credit_sources_out),
        "credit_entries": credit_entries_out,
        "inter_silo_settlements": inter_silo_out,
        "advance_requests": tuple(advance_requests_out),
        "advance_settlements": advance_settlements_out,
    }
