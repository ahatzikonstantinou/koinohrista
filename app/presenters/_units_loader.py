"""Internal repository-loading and Silo-ownership resolution helpers for ``UnitsPresenter``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from app.countries import EffectiveConfig
from app.domain.building import (
    AllocationProfileRecord,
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
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines import MonthlyActualStatementResult, quantize_money, resolve_payment_credit
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.presenters._helpers import BuildingSiloScope
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort


@dataclass(slots=True)
class BuildingLedgerBundle:
    """Pre-indexed repository ledger & stakeholder records for evaluating building units."""

    building: BuildingRecord
    effective_config: EffectiveConfig
    scope: BuildingSiloScope
    all_apartments: Sequence[ApartmentRecord]
    all_leases: Sequence[LeaseRecord]
    profiles: Sequence[AllocationProfileRecord]
    owners_by_apt: dict[int, list[UnitOwnerRecord]]
    owners_by_id: dict[int, UnitOwnerRecord]
    payers_by_lease: dict[int, list[LeasePayerRecord]]
    payers_by_id: dict[int, LeasePayerRecord]
    my_payer_ids: frozenset[int]
    stmt_by_id: dict[int, CommonChargeStatementRecord]
    assessments_by_apt: dict[int, list[CommonChargeAssessmentRecord]]
    all_bills: list[ExpenseBillRecord]
    all_payments: list[PaymentRecord]
    payment_by_id: dict[int, PaymentRecord]
    all_allocations: list[PaymentAllocationRecord]
    verified_allocs_by_assessment: dict[int, Decimal]
    pending_allocs_by_assessment: dict[int, Decimal]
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
    if scope.effective_role == "accountant" and "OWNERSHIP_SILO" in scope.allowed_silos:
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
    org_id: int,
    user: IamUserRecord | None,
    building: BuildingRecord,
    effective_config: EffectiveConfig,
    scope: BuildingSiloScope,
    apartments: Sequence[ApartmentRecord],
    all_apartments: Sequence[ApartmentRecord],
    all_leases: Sequence[LeaseRecord],
    leases_by_apt: dict[int, list[LeaseRecord]],
    profiles: Sequence[AllocationProfileRecord],
    year: int,
    month: int,
    period_start: date,
    period_end: date,
    ref_date: date,
    currency: str,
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

    my_payer_ids = frozenset(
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
    all_payments = ledger_repo.list_payments(building.id, organization_id=org_id)
    payment_by_id = {p.id: p for p in all_payments if p.id is not None}

    all_allocations: list[PaymentAllocationRecord] = []
    verified_allocs: dict[int, Decimal] = defaultdict(Decimal)
    pending_allocs: dict[int, Decimal] = defaultdict(Decimal)
    for pmt in all_payments:
        if pmt.id is None:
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

    return BuildingLedgerBundle(
        building=building,
        effective_config=effective_config,
        scope=scope,
        all_apartments=all_apartments,
        all_leases=all_leases,
        profiles=profiles,
        owners_by_apt=owners_by_apt,
        owners_by_id=owners_by_id,
        payers_by_lease=payers_by_lease,
        payers_by_id=payers_by_id,
        my_payer_ids=my_payer_ids,
        stmt_by_id=stmt_by_id,
        assessments_by_apt=assessments_by_apt,
        all_bills=all_bills,
        all_payments=all_payments,
        payment_by_id=payment_by_id,
        all_allocations=all_allocations,
        verified_allocs_by_assessment=verified_allocs,
        pending_allocs_by_assessment=pending_allocs,
        year=year,
        month=month,
        period_start=period_start,
        period_end=period_end,
        ref_date=ref_date,
        currency=currency,
        statement_cache={},
    )
