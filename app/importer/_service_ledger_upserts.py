"""Ledger-domain upserts, pure-engine statement recalculation, and carryover helpers."""

from __future__ import annotations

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
    counts: dict[str, int],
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

    affected_periods: set[tuple[str, int, int]] = set()
    for row in bundle.expense_bills:
        bld = bld_by_key.get(row.building_address)
        if bld is None or bld.id is None:
            raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
        apt_id: int | None = None
        if row.apartment_name:
            apt = apt_by_key.get((row.building_address, row.apartment_name))
            if apt is None or apt.id is None:
                raise ImportValidationError(ZERO_ENUMERATION_ERROR_MSG)
            apt_id = apt.id
        prof_id: int | None = None
        if row.allocation_profile_name:
            prof = profiles_by_key.get((row.building_address, row.allocation_profile_name))
            prof_id = prof.id if prof is not None else None

        nat_key = (bld.id, apt_id, row.billing_year, row.billing_month, row.title, row.amount_base)
        existing = (by_uuid.get(row.public_uuid) if row.public_uuid else None) or by_nat.get(nat_key)

        if existing is not None:
            updated = ledger_repo.update_expense_bill(
                replace(
                    existing,
                    apartment_id=apt_id,
                    allocation_profile_id=prof_id,
                    title=row.title,
                    category=row.category,
                    billing_year=row.billing_year,
                    billing_month=row.billing_month,
                    payer_responsibility=row.payer_responsibility,
                    include_in_monthly_sheet=row.include_in_monthly_sheet,
                    track_settlement=row.track_settlement,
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
                    category=row.category,
                    billing_year=row.billing_year,
                    billing_month=row.billing_month,
                    payer_responsibility=row.payer_responsibility,
                    include_in_monthly_sheet=row.include_in_monthly_sheet,
                    track_settlement=row.track_settlement,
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
                    **kwargs,
                )
            )
            by_uuid[created.public_uuid] = created
            by_nat[nat_key] = created
            counts["expense_bills_created"] += 1

        if row.include_in_monthly_sheet:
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
) -> None:
    """Idempotently upsert payments and their allocations."""
    by_uuid: dict[str, PaymentRecord] = {}
    by_nat: dict[tuple[int, int, date, Decimal, str, str | None], PaymentRecord] = {}
    for bld in bld_by_key.values():
        assert bld.id is not None
        for pmt in ledger_repo.list_payments(bld.id, organization_id=org_id):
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
            for ls in leases_by_apt.get(apt.id, ()):
                if not first.payer_name or ls.tenant_name == first.payer_name:
                    lease_id = ls.id
                    if ls.id is not None:
                        payers = building_repo.list_lease_payers(
                            ls.id, organization_id=org_id, active_only=False
                        )
                        if payers:
                            lease_payer_id = payers[0].id
                    break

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
        for alloc_row in group:
            ledger_repo.create_payment_allocation(
                PaymentAllocationRecord(
                    organization_id=org_id,
                    payment_id=created.id,
                    target_type=alloc_row.target_type,
                    lease_payer_id=lease_payer_id,
                    unit_owner_id=unit_owner_id,
                    billing_year=alloc_row.billing_year or alloc_row.payment_date.year,
                    billing_month=alloc_row.billing_month or alloc_row.payment_date.month,
                    allocated_amount=alloc_row.amount_base,
                    notes=alloc_row.notes,
                )
            )
        by_uuid[created.public_uuid] = created
        by_nat[nat_key] = created
        counts["payments_created"] += 1


def recalculate_statements(
    session: Session,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    bld_by_key: dict[str, BuildingRecord],
    affected_periods: set[tuple[str, int, int]],
) -> int:
    """Recalculate monthly statements & assessments via pure `app/engines/` and reconcile payments."""
    recalculated = 0
    for b_key, year, month in sorted(affected_periods):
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
            include_in_monthly_sheet=True,
            organization_id=org_id,
        )
        if not bills:
            continue

        stmt_result = build_monthly_actual_statement(
            building=bld,
            apartments=apartments,
            leases=leases,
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
        if existing_assessments:
            old_ids = [a.id for a in existing_assessments if a.id is not None]
            if old_ids:
                session.execute(
                    update(PaymentAllocation)
                    .where(PaymentAllocation.common_charge_assessment_id.in_(old_ids))
                    .values(common_charge_assessment_id=None)
                )
                session.execute(
                    delete(CommonChargeAssessment).where(CommonChargeAssessment.id.in_(old_ids))
                )
                session.flush()

        period_assessments = build_period_assessments(
            stmt_result,
            unit_owners=unit_owners,
            lease_payers=lease_payers,
            statement_id=stmt_rec.id,
        )
        created_assessments: list[CommonChargeAssessmentRecord] = [
            ledger_repo.create_assessment(a) for a in period_assessments.assessments
        ]

        payments = ledger_repo.list_payments(bld.id, organization_id=org_id)
        linked_allocs: list[PaymentAllocationRecord] = []
        for pmt in payments:
            assert pmt.id is not None
            for alloc in ledger_repo.list_allocations_for_payment(pmt.id, organization_id=org_id):
                if (
                    alloc.target_type != "common_charge_assessment"
                    or alloc.billing_year != year
                    or alloc.billing_month != month
                ):
                    continue
                matched_assess = next(
                    (
                        a
                        for a in created_assessments
                        if a.apartment_id == pmt.apartment_id
                        and (
                            (pmt.payer_type == "owner" and a.payer_responsibility == "owner")
                            or (pmt.payer_type != "owner" and a.payer_responsibility == "tenant")
                        )
                    ),
                    None,
                )
                if matched_assess is not None and matched_assess.id is not None and alloc.id is not None:
                    session.execute(
                        update(PaymentAllocation)
                        .where(PaymentAllocation.id == alloc.id)
                        .values(common_charge_assessment_id=matched_assess.id)
                    )
                    linked_allocs.append(
                        replace(alloc, common_charge_assessment_id=matched_assess.id)
                    )

        reconciled = reconcile_assessments(created_assessments, payments, linked_allocs)
        for line in reconciled.lines:
            ledger_repo.update_assessment_settlement(
                line.assessment.public_uuid,
                amount_paid=line.verified_paid,
                status=line.assessment.status,
                organization_id=org_id,
            )
        ledger_repo.update_statement_status(
            stmt_rec.public_uuid,
            reconciled.statement_status,
            total_amount=stmt_result.total_amount,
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
