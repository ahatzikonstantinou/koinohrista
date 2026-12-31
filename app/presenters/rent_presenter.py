"""Read-side projection of an authorized lease's rent ledger."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence, Set
from datetime import date, timedelta
from decimal import Decimal

from app.domain.building import ApartmentRecord, LeasePayerRecord, LeaseRecord
from app.domain.rent import RentReviewProposalRecord
from app.repositories.interfaces import BuildingRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort
from app.schemas.rent import (
    RentAmountsOut,
    RentBackfillCycleOut,
    RentBackfillPreviewOut,
    RentChargeOut,
    RentCurrencyTotalsOut,
    RentGenerateOut,
    RentHistoryOut,
    RentPayerShareOut,
    RentPaymentOut,
    RentPaymentTargetOut,
    RentReviewOut,
    RentReviewRequirementsOut,
    RentSettlementOut,
    RentTabChargeOut,
    RentTabLeaseItemOut,
    RentTabOverviewOut,
    RentWindow,
    ReviewDecision,
)
from app.services.rent_backfill_service import RentBackfillPreview
from app.services.rent_billing_service import RentBillingResult

_ZERO = Decimal("0")
_AMOUNT_FIELDS = tuple(RentAmountsOut.model_fields)


def present_rent_review(proposal: RentReviewProposalRecord, *, can_decide: bool) -> RentReviewOut:
    allowed: list[ReviewDecision] = []
    if can_decide and proposal.decision in {"pending", "deferred"}:
        allowed.extend(("deferred", "rejected"))
        if proposal.proposed_amount is not None:
            allowed.append("approved")
    snapshot = proposal.calculation_snapshot
    return RentReviewOut(
        public_uuid=proposal.public_uuid, review_date=proposal.review_date,
        effective_from=proposal.effective_from, policy_version=proposal.policy_version,
        data_version=proposal.data_version, proposed_amount=proposal.proposed_amount,
        decision=proposal.decision, decided_at=proposal.decided_at, decision_reason=proposal.decision_reason,
        allowed_decisions=tuple(allowed), calculation=snapshot.get("calculation"),
        requirements=RentReviewRequirementsOut.model_validate(snapshot.get("rule", {})),
        corrections=snapshot.get("corrections", ()),
    )


def _totals(rows: list[RentPayerShareOut]) -> dict[str, Decimal]:
    return {key: sum((getattr(row, key) for row in rows), _ZERO) for key in _AMOUNT_FIELDS}


def present_rent_generation(lease_uuid: str, result: RentBillingResult) -> RentGenerateOut:
    return RentGenerateOut(
        lease_uuid=lease_uuid,
        drafts=tuple(draft.calculation for draft in result.drafts),
        created_charge_uuids=tuple(charge.public_uuid for charge in result.created),
        skipped=result.skipped,
    )


def present_rent_backfill(preview: RentBackfillPreview) -> RentBackfillPreviewOut:
    return RentBackfillPreviewOut(
        lease_uuid=preview.lease_uuid,
        window_start=preview.window_start,
        window_end=preview.window_end,
        policy_versions=preview.policy_versions,
        terms=preview.terms,
        cycles=tuple(RentBackfillCycleOut(
            period=row.period, currency=row.currency, amount_due=row.amount_due, payers=row.payers,
            issued_charge_uuid=row.issued.public_uuid if row.issued else None,
            issue=row.issue,
        ) for row in preview.cycles),
        totals=preview.totals,
        coverage_updates=preview.coverage_updates,
        fingerprint=preview.fingerprint,
    )


class RentPresenter:
    def __init__(self, rent_repo: RentRepositoryPort, building_repo: BuildingRepositoryPort):
        self._rent = rent_repo
        self._buildings = building_repo

    def history(
        self,
        lease: LeaseRecord,
        *,
        as_of: date,
        visible_payer_ids: Set[int] | None,
        can_pay: bool,
        window: RentWindow | None = None,
    ) -> RentHistoryOut:
        """Use a lease and payer scope authorized by the caller.

        None grants all shares of this lease. An empty set grants no shares.
        The property's as_of date determines overdue status for current balances.
        """
        if lease.id is None:
            raise ValueError("Rent history requires a persisted lease")
        org_id = lease.organization_id
        payers = {
            payer.id: payer for payer in self._buildings.list_lease_payers(
                lease.id, organization_id=org_id, active_only=False,
            )
            if payer.id is not None and (visible_payer_ids is None or payer.id in visible_payer_ids)
        }
        rows, targets, totals = self.project(
            organization_id=org_id, lease_ids=(lease.id,), payers=payers,
            as_of=as_of, can_pay=can_pay, window=window or RentWindow(),
        )
        return RentHistoryOut(lease_uuid=lease.public_uuid, as_of=as_of, charges=rows, targets=targets, totals=totals)

    def project(
        self,
        *,
        organization_id: int,
        lease_ids: Sequence[int],
        payers: Mapping[int, LeasePayerRecord],
        as_of: date,
        can_pay: bool,
        window: RentWindow,
    ) -> tuple[tuple[RentChargeOut, ...], tuple[RentPaymentTargetOut, ...], tuple[RentCurrencyTotalsOut, ...]]:
        """Project issued charges for the leases and payer records authorized by the caller."""
        if not lease_ids or not payers:
            return (), (), ()
        org_id = organization_id
        charges = self._rent.list_rent_charges(org_id, lease_ids=lease_ids, period_end=window.window_end)
        charge_ids = [charge.id for charge in charges]
        shares = {
            share.id: share for share in self._rent.list_charge_payers_by_charge_ids(charge_ids, organization_id=org_id)
            if share.payer_id in payers
        }
        payments = defaultdict(dict)
        for payment, allocation in self._rent.list_payments_by_charge_ids(charge_ids, organization_id=org_id):
            share_id = allocation.rent_charge_payer_id
            if share_id in shares:
                # The allocation is the monetary fact. One payment may span several shares or cycles.
                payments[share_id][allocation.public_uuid] = RentPaymentOut(
                    payment_uuid=payment.public_uuid, allocation_uuid=allocation.public_uuid,
                    payment_date=payment.payment_date, verification_status=payment.verification_status,
                    allocated_amount=allocation.allocated_amount,
                )
        settlements = defaultdict(dict)
        for entry in self._rent.list_settlements_by_charge_ids(charge_ids, organization_id=org_id):
            if entry.rent_charge_payer_id in shares:
                settlements[entry.rent_charge_payer_id][entry.public_uuid] = RentSettlementOut.model_validate(entry)

        applied_credit = self._rent.list_applied_rent_credit(charge_ids, organization_id=org_id)
        charges_by_id = {charge.id: charge for charge in charges}
        shares_by_charge = defaultdict(list)
        for share_id, share in shares.items():
            payer = payers[share.payer_id]
            payment_rows = tuple(payments[share_id].values())
            settlement_rows = tuple(settlements[share_id].values())
            paid = sum((row.allocated_amount for row in payment_rows if row.verification_status == "verified"), _ZERO)
            pending = sum(
                (row.allocated_amount for row in payment_rows if row.verification_status == "pending_review"), _ZERO,
            )
            settled = sum((row.amount for row in settlement_rows), applied_credit.get(share_id, _ZERO))
            due_date = share.due_date or charges_by_id[share.rent_charge_id].due_date
            overdue_from = due_date + timedelta(days=share.grace_days + 1) if due_date is not None else None
            balance = share.amount_responsible - paid - settled
            outstanding = max(balance, _ZERO)
            shares_by_charge[share.rent_charge_id].append(RentPayerShareOut(
                public_uuid=share.public_uuid, payer_uuid=payer.public_uuid, payer_name=payer.payer_name,
                due_date=due_date, overdue_from=overdue_from, amount_due=share.amount_responsible,
                verified_paid=paid, pending_payment=pending, settled=settled, outstanding=outstanding,
                credit=max(-balance, _ZERO),
                overdue=outstanding if overdue_from is not None and as_of >= overdue_from else _ZERO,
                payments=payment_rows, settlements=settlement_rows,
            ))

        rows, targets = [], []
        current, earlier = defaultdict(list), defaultdict(list)
        for charge in charges:
            visible = shares_by_charge.get(charge.id)
            if not visible:
                continue
            coverage_to = charge.coverage_to or charge.period_end
            if window.window_start is not None and coverage_to <= window.window_start:
                earlier[charge.currency].extend(visible)
                continue
            current[charge.currency].extend(visible)
            rows.append(RentChargeOut(
                public_uuid=charge.public_uuid, currency=charge.currency, source=charge.source, issued_at=charge.issued_at,
                period_start=charge.period_start, period_end=charge.period_end,
                coverage_from=charge.coverage_from or charge.period_start, coverage_to=coverage_to,
                payers=tuple(visible), **_totals(visible),
            ))
            targets.extend(
                RentPaymentTargetOut(
                    target_uuid=charge.public_uuid, charge_payer_uuid=share.public_uuid,
                    payer_uuid=share.payer_uuid, period_start=charge.period_start, period_end=charge.period_end,
                    currency=charge.currency, outstanding=share.outstanding,
                )
                for share in visible if can_pay and share.outstanding > _ZERO
            )

        totals = tuple(
            RentCurrencyTotalsOut(
                currency=currency, **_totals(current[currency]),
                earlier_outstanding=sum((row.outstanding for row in earlier[currency]), _ZERO),
                earlier_overdue=sum((row.overdue for row in earlier[currency]), _ZERO),
            )
            for currency in sorted(current.keys() | earlier.keys())
        )
        return tuple(rows), tuple(targets), totals

    def overview(
        self,
        *,
        organization_id: int,
        leases: Sequence[LeaseRecord],
        apartments: Mapping[int, ApartmentRecord],
        reviews_by_lease: Mapping[int, Sequence[RentReviewProposalRecord]],
        can_decide_by_lease: Mapping[int, bool],
        as_of: date,
        can_pay: bool,
        window: RentWindow | None = None,
        reviews_unavailable: bool = False,
    ) -> RentTabOverviewOut:
        """Batch-project charges, totals, payable currencies, and reviews for all authorized leases."""
        win = window or RentWindow()
        valid_leases = [lease for lease in leases if lease.id is not None]
        if not valid_leases:
            return RentTabOverviewOut(as_of=as_of, items=(), reviews_unavailable=reviews_unavailable)

        lease_ids = tuple(lease.id for lease in valid_leases if lease.id is not None)
        all_payers = self._buildings.list_lease_payers_by_lease_ids(
            lease_ids, organization_id=organization_id, active_only=False,
        )
        payers = {payer.id: payer for payer in all_payers if payer.id is not None}

        charges = (
            self._rent.list_rent_charges(organization_id, lease_ids=lease_ids, period_end=win.window_end)
            if payers
            else []
        )
        charge_ids = [charge.id for charge in charges if charge.id is not None]
        shares = (
            {
                share.id: share
                for share in self._rent.list_charge_payers_by_charge_ids(
                    charge_ids, organization_id=organization_id,
                )
                if share.payer_id in payers
            }
            if charge_ids
            else {}
        )
        verified = defaultdict(lambda: _ZERO)
        pending_payments = defaultdict(lambda: _ZERO)
        if charge_ids and shares:
            for payment, allocation in self._rent.list_payments_by_charge_ids(
                charge_ids, organization_id=organization_id,
            ):
                share_id = allocation.rent_charge_payer_id
                if share_id in shares:
                    if payment.verification_status == "verified":
                        verified[share_id] += allocation.allocated_amount
                    elif payment.verification_status == "pending_review":
                        pending_payments[share_id] += allocation.allocated_amount
        settlements = defaultdict(lambda: _ZERO)
        if charge_ids and shares:
            for entry in self._rent.list_settlements_by_charge_ids(
                charge_ids, organization_id=organization_id,
            ):
                if entry.rent_charge_payer_id in shares:
                    settlements[entry.rent_charge_payer_id] += entry.amount

        applied_credit = self._rent.list_applied_rent_credit(charge_ids, organization_id=organization_id)
        charges_by_id = {charge.id: charge for charge in charges}
        shares_by_charge = defaultdict(list)
        for share_id, share in shares.items():
            payer = payers[share.payer_id]
            paid = verified[share_id]
            pending = pending_payments[share_id]
            settled = settlements[share_id] + applied_credit.get(share_id, _ZERO)
            due_date = share.due_date or charges_by_id[share.rent_charge_id].due_date
            overdue_from = due_date + timedelta(days=share.grace_days + 1) if due_date is not None else None
            balance = share.amount_responsible - paid - settled
            outstanding = max(balance, _ZERO)
            shares_by_charge[share.rent_charge_id].append(RentPayerShareOut(
                public_uuid=share.public_uuid, payer_uuid=payer.public_uuid, payer_name=payer.payer_name,
                due_date=due_date, overdue_from=overdue_from, amount_due=share.amount_responsible,
                verified_paid=paid, pending_payment=pending, settled=settled, outstanding=outstanding,
                credit=max(-balance, _ZERO),
                overdue=outstanding if overdue_from is not None and as_of >= overdue_from else _ZERO,
                payments=(), settlements=(),
            ))

        charges_by_lease = defaultdict(list)
        for charge in charges:
            charges_by_lease[charge.lease_id].append(charge)

        items: list[RentTabLeaseItemOut] = []
        for lease in valid_leases:
            assert lease.id is not None
            rows, earlier_rows, targets = [], [], []
            current, earlier = defaultdict(list), defaultdict(list)
            payable_currencies: set[str] = set()
            for charge in charges_by_lease.get(lease.id, ()):
                visible = shares_by_charge.get(charge.id)
                if not visible:
                    continue
                can_collect = can_pay and can_decide_by_lease.get(lease.id, False)
                open_shares = [share for share in visible if share.outstanding > _ZERO]
                if can_collect and open_shares:
                    payable_currencies.add(charge.currency)
                coverage_to = charge.coverage_to or charge.period_end
                is_earlier = win.window_start is not None and coverage_to <= win.window_start
                (earlier if is_earlier else current)[charge.currency].extend(visible)
                if is_earlier and not open_shares:
                    continue
                (earlier_rows if is_earlier else rows).append(RentTabChargeOut(
                    public_uuid=charge.public_uuid, currency=charge.currency,
                    coverage_from=charge.coverage_from or charge.period_start, coverage_to=coverage_to,
                    **_totals(visible),
                ))
                targets.extend(
                    RentPaymentTargetOut(
                        target_uuid=charge.public_uuid, charge_payer_uuid=share.public_uuid,
                        payer_uuid=share.payer_uuid, period_start=charge.period_start, period_end=charge.period_end,
                        currency=charge.currency, outstanding=share.outstanding,
                    )
                    for share in open_shares if can_collect
                )

            totals = tuple(
                RentCurrencyTotalsOut(
                    currency=currency, **_totals(current[currency]),
                    earlier_outstanding=sum((row.outstanding for row in earlier[currency]), _ZERO),
                    earlier_overdue=sum((row.overdue for row in earlier[currency]), _ZERO),
                )
                for currency in sorted(current.keys() | earlier.keys())
            )
            can_decide = bool(can_decide_by_lease.get(lease.id, False))
            reviews = tuple(
                present_rent_review(proposal, can_decide=can_decide)
                for proposal in reviews_by_lease.get(lease.id, ())
            )
            items.append(RentTabLeaseItemOut(
                lease_uuid=lease.public_uuid,
                apartment_uuid=apartments[lease.apartment_id].public_uuid,
                apartment_name=apartments[lease.apartment_id].name,
                tenant_name=lease.tenant_name or "",
                charges=tuple(rows),
                earlier_charges=tuple(earlier_rows),
                targets=tuple(targets),
                totals=totals,
                payable_currencies=tuple(sorted(payable_currencies)),
                reviews=reviews,
            ))

        return RentTabOverviewOut(as_of=as_of, items=tuple(items), reviews_unavailable=reviews_unavailable)
