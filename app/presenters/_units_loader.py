"""Internal repository-loading and Silo-ownership resolution helpers for ``UnitsPresenter``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from app.countries import EffectiveConfig
from app.domain.building import (
    AllocationProfileRecord,
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    CreditEntryRecord,
    CreditSourceRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.domain.rent import RentChargeRecord
from app.engines import MonthlyActualStatementResult, quantize_money, resolve_payment_credit
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.presenters._helpers import BuildingSiloScope
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.repositories.rent_interfaces import RentRepositoryPort


@dataclass(frozen=True, slots=True)
class UnitRentShare:
    charge: RentChargeRecord
    charge_payer_uuid: str
    lease: LeaseRecord
    payer: LeasePayerRecord
    amount_due: Decimal
    verified_paid: Decimal
    pending: Decimal
    settled: Decimal
    days_overdue: int
    due_date: date | None

    @property
    def balance(self) -> Decimal:
        return max(Decimal("0.00"), self.amount_due - self.verified_paid - self.settled)


@dataclass(slots=True)
class BuildingLedgerBundle:
    """Pre-indexed repository ledger & stakeholder records for evaluating building units."""

    building: BuildingRecord
    effective_config: EffectiveConfig
    scope: BuildingSiloScope
    all_apartments: Sequence[ApartmentRecord]
    all_leases: Sequence[LeaseRecord]
    occupancy_periods: Sequence[ApartmentOccupancyPeriodRecord]
    profiles: Sequence[AllocationProfileRecord]
    owners_by_apt: dict[int, list[UnitOwnerRecord]]
    owners_by_id: dict[int, UnitOwnerRecord]
    payers_by_lease: dict[int, list[LeasePayerRecord]]
    payers_by_id: dict[int, LeasePayerRecord]
    my_payer_ids: frozenset[int]
    stmt_by_id: dict[int, CommonChargeStatementRecord]
    assessments_by_apt: dict[int, list[CommonChargeAssessmentRecord]]
    all_bills: list[ExpenseBillRecord]
    expense_allocations_by_bill: dict[int, list[ExpenseAllocationRecord]]
    all_payments: list[PaymentRecord]
    all_allocations: list[PaymentAllocationRecord]
    rent_shares_by_apt: dict[int, list[UnitRentShare]]
    verified_allocs_by_assessment: dict[int, Decimal]
    pending_allocs_by_assessment: dict[int, Decimal]
    credit_sources_by_apt: dict[int, list[CreditSourceRecord]]
    credit_entries_by_source: dict[int, list[CreditEntryRecord]]
    year: int
    month: int
    period_start: date
    period_end: date
    ref_date: date
    currency: str
    statement_cache: dict[tuple[int, int], MonthlyActualStatementResult | None]


def resolve_unit_ownership_apt_ids(
    *,
    actor: ActorContext,
    scope: BuildingSiloScope,
    policy_engine: SiloPolicyEngine,
    as_of: datetime,
    target_apartment: ApartmentRecord | None = None,
) -> frozenset[int]:
    """Return apartment IDs for which the actor holds ``OWNERSHIP_SILO`` read access."""
    if scope.effective_role in ("unit_owner", "co_owner", "property_manager", "agent"):
        return scope.visible_apartment_ids
    if "OWNERSHIP_SILO" in scope.allowed_silos:
        candidates = (target_apartment,) if target_apartment is not None else scope.visible_apartments
        allowed_ids: list[int] = []
        for apt in candidates:
            if apt.id is None:
                continue
            try:
                policy_engine.evaluate(
                    actor,
                    DataSilo.OWNERSHIP_SILO,
                    PolicyTarget(apartment_uuid=apt.public_uuid),
                    AccessMode.READ,
                    as_of=as_of,
                )
                allowed_ids.append(apt.id)
            except SiloAccessDeniedError:
                continue
        return frozenset(allowed_ids)
    return frozenset()


def load_visible_leases(
    *, building_repo: BuildingRepositoryPort, scope: BuildingSiloScope, org_id: int
) -> tuple[dict[int, list[LeaseRecord]], tuple[LeaseRecord, ...]]:
    """Load leases strictly bounded by ``scope`` (accessible leases only for tenants)."""
    leases_by_apt: dict[int, list[LeaseRecord]] = defaultdict(list)
    all_leases: list[LeaseRecord] = []
    if scope.effective_role == "tenant":
        for ls in scope.accessible_leases:
            leases_by_apt[ls.apartment_id].append(ls)
            all_leases.append(ls)
        return leases_by_apt, tuple(all_leases)

    for apt in scope.visible_apartments:
        if apt.id is None:
            continue
        apt_ls = building_repo.list_leases_for_apartment(apt.id, organization_id=org_id)
        leases_by_apt[apt.id] = apt_ls
        all_leases.extend(apt_ls)
    return leases_by_apt, tuple(all_leases)


def load_building_ledger_bundle(
    *,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    rent_repo: RentRepositoryPort,
    org_id: int,
    user: IamUserRecord | None,
    building: BuildingRecord,
    effective_config: EffectiveConfig,
    scope: BuildingSiloScope,
    apartments: Sequence[ApartmentRecord],
    all_apartments: Sequence[ApartmentRecord],
    all_leases: Sequence[LeaseRecord],
    leases_by_apt: dict[int, list[LeaseRecord]],
    ownership_apt_ids: frozenset[int],
    profiles: Sequence[AllocationProfileRecord],
    year: int,
    month: int,
    period_start: date,
    period_end: date,
    ref_date: date,
    currency: str,
    finance_repo: FinanceLedgerRepositoryPort | None = None,
    tenant_payer_ids: frozenset[int] | None = None,
    include_foreign_rent: bool = False,
) -> BuildingLedgerBundle:
    """Load and pre-index owners, lease payers, statements, assessments, bills & payments."""
    assert building.id is not None
    owners_by_apt: dict[int, list[UnitOwnerRecord]] = {}
    owners_by_id: dict[int, UnitOwnerRecord] = {}
    for apt in apartments:
        if apt.id is None:
            continue
        apt_owners = building_repo.list_unit_owners_for_apartment(
            apt.id, organization_id=org_id, active_only=False
        )
        owners_by_apt[apt.id] = apt_owners
        for own in apt_owners:
            if own.id is not None:
                owners_by_id[own.id] = own

    payers_by_lease: dict[int, list[LeasePayerRecord]] = {}
    payers_by_id: dict[int, LeasePayerRecord] = {}
    for apt_ls in leases_by_apt.values():
        for ls in apt_ls:
            if ls.id is None or ls.id in payers_by_lease:
                continue
            lps = building_repo.list_lease_payers(ls.id, organization_id=org_id, active_only=False)
            payers_by_lease[ls.id] = lps
            for lp in lps:
                if lp.id is not None:
                    payers_by_id[lp.id] = lp

    my_payer_ids = tenant_payer_ids if tenant_payer_ids is not None else frozenset(
        lp.id
        for lp in payers_by_id.values()
        if lp.id is not None and user is not None and user.id is not None and lp.user_id == user.id
    )

    statements = [
        s
        for s in ledger_repo.list_statements_for_building(building.id, organization_id=org_id)
        if s.status != "void" and (s.year, s.month) <= (year, month)
    ]
    stmt_by_id = {s.id: s for s in statements if s.id is not None}

    assessments_by_apt: dict[int, list[CommonChargeAssessmentRecord]] = defaultdict(list)
    for stmt in statements:
        if stmt.id is not None:
            for assess in ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org_id):
                assessments_by_apt[assess.apartment_id].append(assess)

    all_bills = ledger_repo.list_expense_bills(building.id, organization_id=org_id)
    specific_bill_ids = tuple(
        b.id for b in all_bills
        if b.id is not None and b.collection_mode == "standalone" and b.status == "issued"
    )
    expense_allocations_by_bill: dict[int, list[ExpenseAllocationRecord]] = defaultdict(list)
    if specific_bill_ids:
        for ea in ledger_repo.list_expense_allocations(
            organization_id=org_id,
            expense_bill_ids=specific_bill_ids,
        ):
            expense_allocations_by_bill[ea.expense_bill_id].append(ea)
    all_payments = ledger_repo.list_payments(building.id, organization_id=org_id)
    all_allocations: list[PaymentAllocationRecord] = []
    verified_allocs: dict[int, Decimal] = defaultdict(Decimal)
    pending_allocs: dict[int, Decimal] = defaultdict(Decimal)
    for pmt in all_payments:
        if pmt.id is None or pmt.payment_domain == "rent":
            continue
        pmt_allocs = ledger_repo.list_allocations_for_payment(pmt.id, organization_id=org_id)
        all_allocations.extend(pmt_allocs)
        credit = resolve_payment_credit(pmt)
        for alloc in pmt_allocs:
            if alloc.target_type != "common_charge_assessment" or alloc.common_charge_assessment_id is None:
                continue
            amt = quantize_money(alloc.allocated_amount, decimals=2)
            if credit.is_verified:
                verified_allocs[alloc.common_charge_assessment_id] += amt
            elif credit.verification_status == "pending_review":
                pending_allocs[alloc.common_charge_assessment_id] += amt

    credit_sources_by_apt: dict[int, list[CreditSourceRecord]] = defaultdict(list)
    credit_entries_by_source: dict[int, list[CreditEntryRecord]] = defaultdict(list)
    if finance_repo is not None:
        apt_id_set = {apt.id for apt in apartments if apt.id is not None}
        sources = [
            src
            for src in finance_repo.list_credit_sources(
                organization_id=org_id,
                include_restricted=True,
            )
            if src.relationship.building_id == building.id and src.relationship.apartment_id in apt_id_set
        ]
        source_ids = tuple(src.id for src in sources if src.id is not None)
        for src in sources:
            credit_sources_by_apt[src.relationship.apartment_id].append(src)
        if source_ids:
            for entry in finance_repo.list_credit_entries(
                organization_id=org_id,
                credit_source_ids=source_ids,
            ):
                credit_entries_by_source[entry.credit_source_id].append(entry)

    occupancy_periods = building_repo.list_occupancy_periods_for_building(building.id, organization_id=org_id)
    return BuildingLedgerBundle(
        building=building,
        effective_config=effective_config,
        scope=scope,
        all_apartments=all_apartments,
        all_leases=all_leases,
        occupancy_periods=occupancy_periods,
        profiles=profiles,
        owners_by_apt=owners_by_apt,
        owners_by_id=owners_by_id,
        payers_by_lease=payers_by_lease,
        payers_by_id=payers_by_id,
        my_payer_ids=my_payer_ids,
        stmt_by_id=stmt_by_id,
        assessments_by_apt=assessments_by_apt,
        all_bills=all_bills,
        expense_allocations_by_bill=expense_allocations_by_bill,
        all_payments=all_payments,
        all_allocations=all_allocations,
        rent_shares_by_apt=_load_unit_rent_shares(
            rent_repo=rent_repo, org_id=org_id, scope=scope, ownership_apt_ids=ownership_apt_ids,
            leases_by_apt=leases_by_apt, payers_by_id=payers_by_id, my_payer_ids=my_payer_ids,
            period_end=period_end, ref_date=ref_date, currency=None if include_foreign_rent else currency,
        ),
        verified_allocs_by_assessment=verified_allocs,
        pending_allocs_by_assessment=pending_allocs,
        credit_sources_by_apt=credit_sources_by_apt,
        credit_entries_by_source=credit_entries_by_source,
        year=year,
        month=month,
        period_start=period_start,
        period_end=period_end,
        ref_date=ref_date,
        currency=currency,
        statement_cache={},
    )


def _load_unit_rent_shares(
    *,
    rent_repo: RentRepositoryPort,
    org_id: int,
    scope: BuildingSiloScope,
    ownership_apt_ids: frozenset[int],
    leases_by_apt: dict[int, list[LeaseRecord]],
    payers_by_id: dict[int, LeasePayerRecord],
    my_payer_ids: frozenset[int],
    period_end: date,
    ref_date: date,
    currency: str | None,
) -> dict[int, list[UnitRentShare]]:
    is_tenant = scope.effective_role == "tenant"
    leases = {
        lease.id: lease
        for apt_id, apt_leases in leases_by_apt.items()
        if is_tenant or apt_id in ownership_apt_ids
        for lease in apt_leases
        if lease.id is not None and (not is_tenant or lease.id in scope.accessible_lease_ids)
    }
    if not leases or (is_tenant and not my_payer_ids):
        return {}
    # Unit totals use the base currency. Payment instructions retain the issued currency.
    charges = {
        charge.id: charge
        for charge in rent_repo.list_rent_charges(
            org_id, lease_ids=tuple(leases), period_end=period_end + timedelta(days=1),
        )
        if charge.id is not None and (currency is None or charge.currency == currency)
    }
    charge_ids = tuple(charges)
    if not charge_ids:
        return {}
    paid: dict[int, Decimal] = defaultdict(Decimal)
    pending: dict[int, Decimal] = defaultdict(Decimal)
    settled: dict[int, Decimal] = defaultdict(
        Decimal, rent_repo.list_applied_rent_credit(charge_ids, organization_id=org_id),
    )
    for payment, allocation in rent_repo.list_payments_by_charge_ids(charge_ids, organization_id=org_id):
        share_id = allocation.rent_charge_payer_id
        if share_id is None:
            continue
        credit = resolve_payment_credit(payment)
        if credit.is_verified:
            paid[share_id] += allocation.allocated_amount
        elif credit.verification_status == "pending_review":
            pending[share_id] += allocation.allocated_amount
    for entry in rent_repo.list_settlements_by_charge_ids(charge_ids, organization_id=org_id):
        settled[entry.rent_charge_payer_id] += entry.amount

    shares_by_apt: dict[int, list[UnitRentShare]] = defaultdict(list)
    for share in rent_repo.list_charge_payers_by_charge_ids(charge_ids, organization_id=org_id):
        payer = payers_by_id.get(share.payer_id)
        if share.id is None or payer is None or (is_tenant and share.payer_id not in my_payer_ids):
            continue
        charge = charges[share.rent_charge_id]
        lease = leases[charge.lease_id]
        due_date = share.due_date or charge.due_date
        days_overdue = max(0, (ref_date - due_date).days - share.grace_days) if due_date is not None else 0
        shares_by_apt[lease.apartment_id].append(UnitRentShare(
            charge=charge, charge_payer_uuid=share.public_uuid, lease=lease, payer=payer,
            amount_due=share.amount_responsible,
            verified_paid=paid[share.id], pending=pending[share.id], settled=settled[share.id],
            days_overdue=days_overdue, due_date=due_date,
        ))
    return shares_by_apt
