"""Ledger-domain upserts, pure-engine statement recalculation, and carryover helpers."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from app.db.models.ledger import CommonChargeAssessment, PaymentAllocation
from app.domain.building import (
    AllocationProfileRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines.billing_cycle_engine import build_monthly_actual_statement
from app.engines.split_ledger_engine import build_period_assessments, reconcile_assessments
from app.importer._service_guards import ZERO_ENUMERATION_ERROR_MSG, ImportValidationError
from app.importer.schema import PaymentRow, WorkbookBundle
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort

_ZERO = Decimal("0.0000")


def upsert_expense_bills(
    ledger_repo: LedgerRepositoryPort,
    bundle: WorkbookBundle,
    org_id: int,
    bld_by_key: dict[str, BuildingRecord],
    apt_by_key: dict[tuple[str, str], ApartmentRecord],
    profiles_by_key: dict[tuple[str, str], AllocationProfileRecord],
    leases_by_apt: dict[int, list[LeaseRecord]],
    counts: dict[str, int],
    *,
    owners_by_apt: dict[int, list[UnitOwnerRecord]] | None = None,
) -> set[tuple[str, int, int]]:
    """Upsert expense bills and return affected `(building_key, year, month)` periods."""
    by_uuid: dict[str, ExpenseBillRecord] = {}
    by_nat: dict[tuple[int, int | None, int, int, str, Decimal], ExpenseBillRecord] = {}
    for bld in bld_by_key.values():
        assert bld.id is not None
        for eb in ledger_repo.list_expense_bills(bld.id, organization_id=org_id):
            by_uuid[eb.public_uuid] = eb
            by_nat[
                (bld.id, eb.apartment_id, eb.billing_year, eb.billing_month, eb.title, eb.amount_base)
            ] = eb

    apt_by_uuid = {a.public_uuid: a for a in apt_by_key.values()}
    prof_by_uuid = {p.public_uuid: p for p in profiles_by_key.values()}
    owner_by_uuid = {
        o.public_uuid: o
        for owners in (owners_by_apt or {}).values()
        for o in owners
    }

    affected_periods: set[tuple[str, int, int]] = set()
    for row in bundle.expense_bills:
        bld = bld_by_key.get(row.building_address)
        if bld is None or bld.id is None:
            raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
        apt_id: int | None = None
        if row.apartment_uuid:
            apt = apt_by_uuid.get(row.apartment_uuid)
            if apt is None or apt.id is None or apt.building_id != bld.id:
                raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
            apt_id = apt.id
        elif row.apartment_name:
            apt = apt_by_key.get((row.building_address, row.apartment_name))
            if apt is None or apt.id is None:
                raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
            apt_id = apt.id
        prof_id: int | None = None
        if row.allocation_profile_uuid:
            prof = prof_by_uuid.get(row.allocation_profile_uuid)
            if prof is None or prof.id is None or prof.building_id != bld.id:
                raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
            prof_id = prof.id
        elif row.allocation_profile_name:
            prof = profiles_by_key.get((row.building_address, row.allocation_profile_name))
            prof_id = prof.id if prof is not None else None
        if apt_id is not None and prof_id is not None:
            raise ImportValidationError("Η δαπάνη δεν μπορεί να έχει ταυτόχρονα προφίλ και διαμέρισμα.")

        collection_mode = row.collection_mode or (
            "common_charges" if row.include_in_monthly_sheet else "standalone"
        )
        if collection_mode not in {"common_charges", "standalone"}:
            raise ImportValidationError("Μη έγκυρος τρόπος είσπραξης δαπάνης.")
        bill_status = row.status or "issued"
        if bill_status not in {"draft", "issued", "void"}:
            raise ImportValidationError("Μη έγκυρη κατάσταση δαπάνης.")
        silo = row.silo or "building"
        beneficiary_type = row.beneficiary_type or "building"
        ben_owner_id: int | None = None
        if beneficiary_type == "unit_owner":
            owner = owner_by_uuid.get(row.beneficiary_unit_owner_uuid or "")
            if owner is None or owner.id is None:
                raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
            ben_owner_id = owner.id
            silo = "ownership"
        elif row.beneficiary_unit_owner_uuid is not None:
            raise ImportValidationError("Ο δικαιούχος κτηρίου δεν μπορεί να έχει UUID ιδιοκτήτη.")
        if silo == "ownership" and collection_mode != "standalone":
            raise ImportValidationError("Οι δαπάνες ιδιοκτησίας επιτρέπονται μόνο ως αυτοτελείς.")

        nat_key = (bld.id, apt_id, row.billing_year, row.billing_month, row.title, row.amount_base)
        existing = by_uuid.get(row.public_uuid) if row.public_uuid else None
        if existing is None and (not row.public_uuid or not bundle.oil_ledger_row_count):
            existing = by_nat.get(nat_key)
        lease_id = existing.lease_id if existing is not None else None
        if row.lease_uuid:
            lease = next((lease for lease in leases_by_apt.get(apt_id, ()) if lease.public_uuid == row.lease_uuid), None)
            if lease is None:
                raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
            lease_id = lease.id
        if row.entry_direction not in {"charge", "refund"} or row.origin_type not in {
            "manual", "oil_purchase", "oil_move_in", "oil_move_out",
            "advance_settlement", "reserve_fund", "correction",
        }:
            raise ImportValidationError("Μη έγκυρη κατεύθυνση ή προέλευση δαπάνης.")
        is_explicit = (
            row.lease_uuid is not None or row.origin_type != "manual"
            or row.entry_direction != "charge" or row.manual_override
        )
        ledger_fields = (
            {"lease_id": lease_id, "entry_direction": row.entry_direction,
             "origin_type": row.origin_type, "manual_override": row.manual_override}
            if existing is None or is_explicit else {}
        )

        if existing is not None:
            updated = ledger_repo.update_expense_bill(
                replace(
                    existing,
                    apartment_id=apt_id,
                    allocation_profile_id=prof_id,
                    title=row.title,
                    billing_year=row.billing_year,
                    billing_month=row.billing_month,
                    payer_responsibility=row.payer_responsibility,
                    collection_mode=collection_mode,
                    status=bill_status,
                    silo=silo,
                    beneficiary_type=beneficiary_type,
                    beneficiary_unit_owner_id=ben_owner_id,
                    bill_date=row.bill_date,
                    due_date=row.due_date,
                    reminder_start_date=row.reminder_start_date,
                    provider_name=row.provider_name,
                    provider_paid_date=row.provider_paid_date,
                    currency_original=row.currency_original,
                    amount_original=row.amount_original,
                    exchange_rate_to_base=row.exchange_rate_to_base,
                    base_currency=row.base_currency,
                    amount_base=row.amount_base,
                    notes=row.notes,
                    **ledger_fields,
                ),
                organization_id=org_id,
            )
            assert updated is not None
            by_uuid[updated.public_uuid] = updated
            by_nat[nat_key] = updated
            counts["expense_bills_updated"] += 1
        else:
            kwargs: dict[str, Any] = {"public_uuid": row.public_uuid} if row.public_uuid else {}
            created = ledger_repo.create_expense_bill(
                ExpenseBillRecord(
                    organization_id=org_id,
                    building_id=bld.id,
                    apartment_id=apt_id,
                    allocation_profile_id=prof_id,
                    title=row.title,
                    billing_year=row.billing_year,
                    billing_month=row.billing_month,
                    payer_responsibility=row.payer_responsibility,
                    collection_mode=collection_mode,
                    status=bill_status,
                    silo=silo,
                    beneficiary_type=beneficiary_type,
                    beneficiary_unit_owner_id=ben_owner_id,
                    bill_date=row.bill_date,
                    due_date=row.due_date,
                    reminder_start_date=row.reminder_start_date,
                    provider_name=row.provider_name,
                    provider_paid_date=row.provider_paid_date,
                    currency_original=row.currency_original,
                    amount_original=row.amount_original,
                    exchange_rate_to_base=row.exchange_rate_to_base,
                    base_currency=row.base_currency,
                    amount_base=row.amount_base,
                    notes=row.notes,
                    **ledger_fields,
                    **kwargs,
                )
            )
            by_uuid[created.public_uuid] = created
            by_nat[nat_key] = created
            counts["expense_bills_created"] += 1

        if collection_mode == "common_charges" and bill_status == "issued" and silo == "building":
            affected_periods.add((row.building_address, row.billing_year, row.billing_month))

    return affected_periods


def upsert_payments(
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    bundle: WorkbookBundle,
    org_id: int,
    bld_by_key: dict[str, BuildingRecord],
    apt_by_key: dict[tuple[str, str], ApartmentRecord],
    leases_by_apt: dict[int, list[LeaseRecord]],
    owners_by_apt: dict[int, list[UnitOwnerRecord]],
    counts: dict[str, int],
) -> dict[tuple[str, int, int], dict[int, list[PaymentAllocationRecord]]]:
    """Idempotently upsert payments and their allocations."""
    pending = defaultdict(lambda: defaultdict(list))
    by_uuid: dict[str, PaymentRecord] = {}
    by_nat: dict[tuple[int, int, date, Decimal, str, str | None], PaymentRecord] = {}
    for bld in bld_by_key.values():
        assert bld.id is not None
        for pmt in ledger_repo.list_payments(bld.id, organization_id=org_id):
            if pmt.payment_domain == "rent":
                continue
            by_uuid[pmt.public_uuid] = pmt
            by_nat[
                (
                    bld.id,
                    pmt.apartment_id,
                    pmt.payment_date,
                    pmt.amount_base,
                    pmt.payer_type,
                    pmt.reference_code,
                )
            ] = pmt

    grouped_rows: list[list[PaymentRow]] = []
    uuid_groups: dict[str, list[PaymentRow]] = {}
    for row in bundle.payments:
        if row.public_uuid:
            if row.public_uuid not in uuid_groups:
                uuid_groups[row.public_uuid] = []
                grouped_rows.append(uuid_groups[row.public_uuid])
            uuid_groups[row.public_uuid].append(row)
        else:
            grouped_rows.append([row])

    for group in grouped_rows:
        first = group[0]
        bld = bld_by_key.get(first.building_address)
        apt = apt_by_key.get((first.building_address, first.apartment_name))
        if bld is None or bld.id is None or apt is None or apt.id is None:
            raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)

        total_amount = sum((r.amount_base for r in group), _ZERO)
        offset = first.payment_method == "credit_offset"
        if offset and (
            len(group) != 1 or first.target_type != "common_charge_assessment"
            or first.payer_type != "tenant" or total_amount != _ZERO
            or first.amount_original not in (None, _ZERO)
            or not first.billing_month or not first.billing_year or not first.payer_name
            or first.verification_status != "verified"
        ):
            raise ImportValidationError("Ο συμψηφισμός απαιτεί μία περίοδο και υπόχρεο χωρίς είσπραξη.")
        nat_key = (
            bld.id,
            apt.id,
            first.payment_date,
            total_amount,
            first.payer_type,
            first.reference_code,
        )
        existing = (by_uuid.get(first.public_uuid) if first.public_uuid else None) or by_nat.get(
            nat_key
        )
        if existing is not None:
            if offset or existing.payment_method == "credit_offset":
                if (not offset or existing.payment_method != first.payment_method
                        or existing.apartment_id != apt.id or existing.notes != first.notes
                        or existing.payment_date != first.payment_date or existing.reference_code != first.reference_code):
                    raise ImportValidationError("Ασυμφωνία ιστορικού συμψηφισμού.")
                pending[(first.building_address, first.billing_year, first.billing_month)][existing.id] = []
            if existing.verification_status != first.verification_status:
                ledger_repo.update_payment_verification(
                    existing.public_uuid, first.verification_status, organization_id=org_id
                )
            counts["payments_updated"] += 1
            continue

        lease_id: int | None = None
        lease_payer_id: int | None = None
        unit_owner_id: int | None = None
        if first.payer_type == "owner":
            for own in owners_by_apt.get(apt.id, ()):
                if not first.payer_name or own.owner_name == first.payer_name:
                    unit_owner_id = own.id
                    break
        else:
            matches = [ls for ls in leases_by_apt.get(apt.id, ())
                       if not first.payer_name or ls.tenant_name == first.payer_name]
            period = date(first.billing_year or first.payment_date.year,
                          first.billing_month or first.payment_date.month, 1)
            if first.target_type == "common_charge_assessment" and len(matches) > 1:
                matches = [ls for ls in matches if ls.start_date <= period
                           and (ls.end_date is None or period <= ls.end_date)]
                if len(matches) != 1:
                    raise ImportValidationError("Η πληρωμή απαιτεί μοναδική μίσθωση για την περίοδο.")
            if matches:
                lease_id = matches[0].id
                if lease_id is not None:
                    payers = building_repo.list_lease_payers(
                        lease_id, organization_id=org_id, active_only=False
                    )
                    if first.target_type == "common_charge_assessment":
                        payers = [p for p in payers if p.is_valid_on(period)
                                  and p.charge_category in ("all", "common_charges")]
                    if payers:
                        lease_payer_id = payers[0].id

        kwargs: dict[str, Any] = {"public_uuid": first.public_uuid} if first.public_uuid else {}
        created = ledger_repo.create_payment(
            PaymentRecord(
                organization_id=org_id,
                building_id=bld.id,
                apartment_id=apt.id,
                lease_id=lease_id,
                lease_payer_id=lease_payer_id,
                unit_owner_id=unit_owner_id,
                payer_type=first.payer_type,
                payment_date=first.payment_date,
                payment_method=first.payment_method,
                currency_original=first.currency_original,
                amount_original=first.amount_original,
                exchange_rate_to_base=first.exchange_rate_to_base,
                base_currency=first.base_currency,
                amount_base=total_amount,
                withholding_tax_amount=sum((r.withholding_tax_amount for r in group), _ZERO),
                verification_status=first.verification_status,
                receipt_file_metadata_flag="printed" if first.receipt_printed else None,
                reference_code=first.reference_code,
                notes=first.notes,
                **kwargs,
            )
        )
        assert created.id is not None
        if offset:
            if lease_payer_id is None:
                raise ImportValidationError("Ο συμψηφισμός απαιτεί υπόχρεο της μίσθωσης.")
            # Keep the period even though there is no cash allocation to insert.
            pending[(first.building_address, first.billing_year, first.billing_month)][created.id] = []
        for alloc_row in group:
            if alloc_row.amount_base == _ZERO:
                # A non-cash journal entry has no allocatable receipt.
                continue
            year = alloc_row.billing_year or alloc_row.payment_date.year
            month = alloc_row.billing_month or alloc_row.payment_date.month
            allocation = PaymentAllocationRecord(
                organization_id=org_id, payment_id=created.id, target_type=alloc_row.target_type,
                lease_payer_id=lease_payer_id, unit_owner_id=unit_owner_id, billing_year=year,
                billing_month=month, allocated_amount=alloc_row.amount_base, notes=alloc_row.notes,
            )
            if allocation.target_type == "common_charge_assessment":
                pending[(first.building_address, year, month)][created.id].append(allocation)
            elif allocation.target_type == "specific_bill":
                candidates = ledger_repo.list_expense_bills(
                    bld.id, organization_id=org_id, apartment_id=apt.id, billing_year=year, billing_month=month,
                )
                if len(candidates) != 1:
                    raise ImportValidationError("Η κατανομή απαιτεί μοναδικό στόχο δαπάνης.")
                ledger_repo.create_payment_allocation(replace(allocation, expense_bill_id=candidates[0].id))
            else:
                ledger_repo.create_payment_allocation(allocation)
        by_uuid[created.public_uuid] = created
        by_nat[nat_key] = created
        counts["payments_created"] += 1
    return pending


def recalculate_statements(
    session: Session,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    bld_by_key: dict[str, BuildingRecord],
    affected_periods: set[tuple[str, int, int]],
    pending_allocations: dict[tuple[str, int, int], dict[int, list[PaymentAllocationRecord]]],
) -> int:
    """Recalculate monthly statements & assessments via pure `app/engines/` and reconcile payments."""
    recalculated = 0
    for b_key, year, month in sorted(affected_periods | pending_allocations.keys()):
        bld = bld_by_key.get(b_key)
        if bld is None or bld.id is None or bld.billing_model != "monthly_actual":
            continue

        apartments = building_repo.list_apartments_for_building(
            bld.id, organization_id=org_id, active_only=False
        )
        if not apartments:
            continue

        leases: list[LeaseRecord] = []
        unit_owners: list[UnitOwnerRecord] = []
        lease_payers: list[LeasePayerRecord] = []
        for apt in apartments:
            assert apt.id is not None
            apt_leases = building_repo.list_leases_for_apartment(apt.id, organization_id=org_id)
            leases.extend(apt_leases)
            for ls in apt_leases:
                if ls.id is not None:
                    lease_payers.extend(
                        building_repo.list_lease_payers(
                            ls.id, organization_id=org_id, active_only=False
                        )
                    )
            unit_owners.extend(
                building_repo.list_unit_owners_for_apartment(
                    apt.id, organization_id=org_id, active_only=False
                )
            )

        profiles = building_repo.list_allocation_profiles_for_building(
            bld.id, organization_id=org_id
        )
        bills = ledger_repo.list_expense_bills(
            bld.id,
            billing_year=year,
            billing_month=month,
            collection_mode="common_charges",
            status="issued",
            silo="building",
            organization_id=org_id,
        )
        if not bills:
            continue

        stmt_result = build_monthly_actual_statement(
            building=bld,
            apartments=apartments,
            leases=[replace(ls, is_active=True) if ls.end_date is not None
                    and ls.start_date <= date(year, month, 1) <= ls.end_date else ls
                    for ls in leases],
            bills=bills,
            year=year,
            month=month,
            profiles=profiles,
            statement_status="issued",
        )
        stmt_rec = ledger_repo.get_or_create_statement(
            bld.id, year, month, organization_id=org_id, currency=bld.base_currency
        )
        assert stmt_rec.id is not None

        existing_assessments = ledger_repo.list_assessments_for_statement(
            stmt_rec.id, organization_id=org_id
        )
        old_by_id = {assessment.id: assessment for assessment in existing_assessments}

        period_assessments = build_period_assessments(
            stmt_result,
            unit_owners=unit_owners,
            lease_payers=lease_payers,
            statement_id=stmt_rec.id,
        )
        # A confirmed oil offset needs the original assessment ID when reversed.
        existing_by_uuid = {a.public_uuid: a for a in existing_assessments}
        offsets = defaultdict(Decimal)
        if existing_assessments:
            for settlement in building_repo.list_oil_tank_settlements(organization_id=org_id, building_id=bld.id):
                if settlement.status == "void":
                    continue
                for payer in settlement.payers:
                    for detail in payer.offset_details:
                        if detail.get("target_type") == "common_charge_assessment":
                            assessment = existing_by_uuid.get(detail.get("target_uuid"))
                            if assessment:
                                offsets[assessment.id] += Decimal(detail["applied_amount"])

        def assessment_key(a):
            return (a.apartment_id, a.lease_id, a.lease_payer_id, a.unit_owner_id, a.payer_responsibility)

        retained = {assessment_key(old_by_id[aid]): old_by_id[aid] for aid in offsets}
        created_assessments = []
        reused = set()
        for expected in period_assessments.assessments:
            previous = retained.get(assessment_key(expected))
            if previous is None:
                created_assessments.append(ledger_repo.create_assessment(expected))
            else:
                created_assessments.append(previous)
                reused.add(previous.id)
        created_assessments.extend(a for a in retained.values() if a.id not in reused)

        payments = ledger_repo.list_payments(bld.id, organization_id=org_id)
        linked_allocs: list[PaymentAllocationRecord] = []
        pending_by_payment = pending_allocations.get((b_key, year, month), {})
        settled_by_credit = set()
        for pmt in payments:
            if pmt.payment_domain != "common_charges":
                continue
            assert pmt.id is not None
            if pmt.payment_method == "credit_offset" and pmt.id in pending_by_payment:
                matches = [a.id for a in created_assessments
                           if a.apartment_id == pmt.apartment_id and a.lease_id == pmt.lease_id
                           and a.lease_payer_id == pmt.lease_payer_id and pmt.lease_payer_id is not None]
                if len(matches) != 1:
                    raise ImportValidationError("Ο συμψηφισμός απαιτεί μοναδική χρέωση κοινοχρήστων.")
                settled_by_credit.add(matches[0])
                continue
            allocations = ledger_repo.list_allocations_for_payment(pmt.id, organization_id=org_id)
            for alloc in (*allocations, *pending_by_payment.get(pmt.id, ())):
                previous = old_by_id.get(alloc.common_charge_assessment_id)
                if (
                    alloc.target_type != "common_charge_assessment"
                    or (alloc.id is not None and previous is None)
                ):
                    continue
                responsibility = "owner" if pmt.payer_type == "owner" else "tenant"
                candidates = [
                    a for a in created_assessments
                    if a.apartment_id == pmt.apartment_id
                    and a.payer_responsibility == responsibility
                    and (alloc.lease_payer_id is None or a.lease_payer_id == alloc.lease_payer_id)
                    and (alloc.unit_owner_id is None or a.unit_owner_id == alloc.unit_owner_id)
                    and (previous is None or (
                        previous.lease_payer_id == a.lease_payer_id and previous.unit_owner_id == a.unit_owner_id
                    ))
                ]
                if len(candidates) != 1:
                    if previous is not None or len(candidates) > 1:
                        raise ImportValidationError("Η κατανομή απαιτεί μοναδικό στόχο κοινοχρήστων.")
                    continue
                linked = replace(alloc, common_charge_assessment_id=candidates[0].id)
                if alloc.id is None:
                    linked = ledger_repo.create_payment_allocation(linked)
                else:
                    session.execute(
                        update(PaymentAllocation)
                        .where(PaymentAllocation.id == alloc.id)
                        .values(common_charge_assessment_id=linked.common_charge_assessment_id)
                    )
                linked_allocs.append(linked)

        obsolete = old_by_id.keys() - offsets.keys()
        if obsolete:
            session.execute(delete(CommonChargeAssessment).where(CommonChargeAssessment.id.in_(obsolete)))

        reconciled = reconcile_assessments(created_assessments, payments, linked_allocs)
        statuses = []
        for line in reconciled.lines:
            paid = line.verified_paid + offsets.get(line.assessment.id, _ZERO)
            if line.assessment.id in settled_by_credit:
                paid = max(paid, line.assessment.amount_due)
            status = "paid" if paid >= line.assessment.amount_due else "partially_paid" if paid else "unpaid"
            statuses.append(status)
            ledger_repo.update_assessment_settlement(
                line.assessment.public_uuid,
                amount_paid=paid,
                status=status,
                organization_id=org_id,
            )
        ledger_repo.update_statement_status(
            stmt_rec.public_uuid,
            ("paid" if all(s == "paid" for s in statuses)
             else "partially_paid" if any(s != "unpaid" for s in statuses) else reconciled.statement_status)
            if offsets or settled_by_credit else reconciled.statement_status,
            total_amount=sum((a.amount_due for a in created_assessments), _ZERO) if offsets else stmt_result.total_amount,
            organization_id=org_id,
        )
        recalculated += 1

    return recalculated


def record_carryovers(
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    bundle: WorkbookBundle,
    org_id: int,
    bld_by_key: dict[str, BuildingRecord],
    apt_by_key: dict[tuple[str, str], ApartmentRecord],
    leases_by_apt: dict[int, list[LeaseRecord]],
    counts: dict[str, int],
) -> None:
    """Record carryover balances for periods not already covered by recalculated assessments."""
    for row in bundle.carryovers:
        bld = bld_by_key.get(row.building_address)
        apt = apt_by_key.get((row.building_address, row.apartment_name))
        if bld is None or bld.id is None or apt is None or apt.id is None:
            raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)

        stmt = ledger_repo.get_or_create_statement(
            bld.id,
            row.billing_year,
            row.billing_month,
            organization_id=org_id,
            currency=bld.base_currency,
        )
        assert stmt.id is not None
        existing = ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org_id)
        if any(a.apartment_id == apt.id for a in existing):
            continue

        lease_id: int | None = None
        lease_payer_id: int | None = None
        for ls in leases_by_apt.get(apt.id, ()):
            if not row.tenant_name or ls.tenant_name == row.tenant_name:
                lease_id = ls.id
                if ls.id is not None:
                    payers = building_repo.list_lease_payers(
                        ls.id, organization_id=org_id, active_only=False
                    )
                    if payers:
                        lease_payer_id = payers[0].id
                break

        if row.carryover_balance >= _ZERO:
            ledger_repo.create_assessment(
                CommonChargeAssessmentRecord(
                    organization_id=org_id,
                    statement_id=stmt.id,
                    apartment_id=apt.id,
                    lease_id=lease_id,
                    lease_payer_id=lease_payer_id,
                    payer_responsibility="tenant",
                    currency=bld.base_currency,
                    amount_due=row.carryover_balance,
                    amount_paid=_ZERO,
                    status="paid" if row.carryover_balance == _ZERO else "unpaid",
                )
            )
            counts["carryovers_recorded"] += 1
