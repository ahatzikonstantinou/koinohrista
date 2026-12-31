"""Lease-scoped rent reviews. The caller owns the outer transaction."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, fields, is_dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol
from uuid import uuid4

from app.countries import CountryRegistry
from app.countries.rental_policy import IndicatorMetric
from app.domain.building import BuildingRecord, LeaseRecord
from app.domain.iam import IamAuditLogRecord
from app.domain.rent import (
    LeaseRentTermRecord, RentDifference, RentReviewProposalRecord, RentSettlementRecord,
)
from app.engines.rent_review_engine import RentReviewClause, calculate_rent_review
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.repositories.rent_interfaces import (
    IndicatorRepositoryPort, RentRepositoryPort, RentReviewRepositoryPort,
)
from app.services._lease_helpers import _LeaseServiceHelpersMixin
from app.services._lease_rules import LeaseConflictError, LeaseValidationError
from app.services._property_auth import authorize_silo, ensure_utc, normalize_uuid_or_404, resolve_org_and_user


class _ReviewLedger(RentRepositoryPort, RentReviewRepositoryPort, Protocol):
    def generation_transaction(self, organization_id: int, lease_uuid: str) -> AbstractContextManager[bool]: ...

    def revise_rent_term(self, record: LeaseRentTermRecord) -> None: ...

    def save_review_decision(self, record: RentReviewProposalRecord) -> None: ...


@dataclass(frozen=True, slots=True)
class RentReviewRule:
    """Trusted resolution of the agreement and policy, never supplied by a decision request."""

    policy_version: str
    review_policy: Mapping[str, object]
    clause: RentReviewClause | None = None
    metric: IndicatorMetric | None = None
    reference_month: date | None = None
    base_reference_month: date | None = None
    notice_days: int | None = None
    consent_required: bool = False
    required_documents: tuple[str, ...] = ()

    def __post_init__(self):
        if self.notice_days is not None and self.notice_days < 0:
            raise ValueError("Invalid notice period")


def _country_rule(building: BuildingRecord, term: LeaseRentTermRecord, effective: date) -> RentReviewRule:
    config = CountryRegistry.resolve(
        building.country_code, subdivision=building.subdivision, locality=building.locality,
        contract_category=term.snapshot.get("contract_category", "residential"), reference_date=effective,
    )
    # A clause code alone cannot establish the agreed parameters.
    return RentReviewRule(config.applied_rental_policies[-1].policy_version, config.rental_settings["review"])


@dataclass(frozen=True, slots=True)
class RentReviewEvidence:
    notified_on: date | None = None
    consent_on: date | None = None
    documents: Mapping[str, str] = field(default_factory=dict)

    def validate(self, rule: RentReviewRule, today: date, effective: date) -> None:
        if any(day and day > min(today, effective) for day in (self.notified_on, self.consent_on)):
            raise LeaseValidationError("Evidence must predate or coincide with approval and effect.")
        if rule.notice_days is not None and (
            self.notified_on is None or (effective - self.notified_on).days < rule.notice_days
        ):
            raise LeaseValidationError("Notice period not satisfied.")
        if rule.consent_required and self.consent_on is None:
            raise LeaseValidationError("Consent is required.")
        if any(not isinstance(self.documents.get(name), str) or not self.documents[name].strip()
               for name in rule.required_documents):
            raise LeaseValidationError("Missing supporting document reference.")


@dataclass(frozen=True, slots=True)
class _Plan:
    proposal: RentReviewProposalRecord
    rule: RentReviewRule
    closed: LeaseRentTermRecord | None = None
    replacement: LeaseRentTermRecord | None = None
    differences: tuple[tuple[int, RentDifference], ...] = ()

    def matches(self, saved: RentReviewProposalRecord) -> bool:
        return all(getattr(self.proposal, name) == getattr(saved, name) for name in (
            "rent_term_id", "data_version", "policy_version", "observation_id", "proposed_amount",
            "calculation_snapshot",
        ))


def _snapshot(value):
    if is_dataclass(value):
        return {f.name: _snapshot(getattr(value, f.name)) for f in fields(value)
                if f.name not in {"id", "organization_id", "lease_id"}}
    if isinstance(value, Mapping):
        return {k: _snapshot(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_snapshot(v) for v in value]
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    return value


class RentReviewService(_LeaseServiceHelpersMixin):
    def __init__(
        self, *, rent_repo: _ReviewLedger, indicator_repo: IndicatorRepositoryPort,
        building_repo: BuildingRepositoryPort, iam_repo: IAMRepositoryPort,
        resolve_rule: Callable[[BuildingRecord, LeaseRentTermRecord, date], RentReviewRule] = _country_rule,
        now_fn: Callable[[], datetime] = utcnow,
    ) -> None:
        self._rent = rent_repo
        self._indicators = indicator_repo
        self._building_repo = building_repo
        self._iam_repo = iam_repo
        self._policy_engine = SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
        self._resolve_rule = resolve_rule
        self._now_fn = now_fn

    def _now(self):
        return ensure_utc(self._now_fn())

    def list_reviews(
        self, actor: ActorContext, lease_uuid: str, *, ip_address: str | None = None,
    ) -> tuple[list[RentReviewProposalRecord], bool]:
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        if role in {"building_admin", "tenant", "co_tenant"}:
            raise SiloAccessDeniedError("Target not found.")
        org_id, _, building, apartment, lease = self._require_lease_target(
            actor, lease_uuid, mode=AccessMode.READ, ip_address=ip_address,
        )
        try:
            authorize_silo(
                actor=actor, org=org, user=user, normalized_role=role,
                silo=DataSilo.OWNERSHIP_SILO,
                target=PolicyTarget(
                    building_uuid=building.public_uuid, apartment_uuid=apartment.public_uuid,
                    lease_uuid=lease.public_uuid,
                ),
                mode=AccessMode.WRITE, iam_repo=self._iam_repo, policy_engine=self._policy_engine,
                now=self._now(), ip_address=ip_address,
            )
        except SiloAccessDeniedError:
            can_decide = False
        else:
            can_decide = True
        return self._rent.list_review_proposals(organization_id=org_id, lease_id=lease.id), can_decide

    def _plan(
        self, building: BuildingRecord, lease: LeaseRecord, review_date: date, effective: date | None,
    ) -> _Plan | None:
        org = lease.organization_id
        if (not lease.is_active or lease.is_owner_occupied or effective is None
                or not lease.start_date <= review_date <= effective <= (lease.end_date or date.max)):
            return None
        terms = self._rent.list_rent_terms(org, lease_id=lease.id)
        term = next((t for t in terms if t.valid_from < effective < (t.valid_to or date.max)), None)
        if term is None or term.valid_from > review_date:
            return None
        rule = self._resolve_rule(building, term, effective)

        def observation(month):
            if month is None or rule.metric is None:
                return None
            return self._indicators.get_latest_validated_observation(
                rule.metric.series_code, month.year, month.month,
            )

        result = calculate_rent_review(
            term, rule.clause, review_policy=rule.review_policy, metric=rule.metric,
            reference_month=rule.reference_month, observation=observation(rule.reference_month),
            base_reference_month=rule.base_reference_month, base_observation=observation(rule.base_reference_month),
        )
        closed = replacement = None
        charges, differences = [], ()
        if result.proposed_amount is not None:
            closed = self._close_term(term, effective)
            covered = term.coverage_from and (term.coverage_to is None or term.coverage_to > effective)
            replacement = replace(
                term, id=None, public_uuid=str(uuid4()), created_at=None, valid_from=effective,
                monthly_amount=result.proposed_amount, source="rent_review",
                coverage_from=max(term.coverage_from, effective) if covered else None,
                coverage_to=term.coverage_to if covered else None,
                snapshot={**term.snapshot, "policy_version": rule.policy_version},
            )
            index = terms.index(term)
            terms[index:index + 1] = [closed, replacement]
            charges = self._rent.list_rent_charges(
                org, lease_id=lease.id, period_start=effective, period_end=term.valid_to,
            )
            if charges:
                differences = tuple(self._differences(lease, terms, charges))

        snapshot = _snapshot({
            "term": term, "rule": rule, "calculation": result, "effective_from": effective,
            "lease_end": lease.end_date, "charge_uuids": [c.public_uuid for c in charges],
            "corrections": [diff for _, diff in differences],
        })
        version = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
        proposal = RentReviewProposalRecord(
            organization_id=org, lease_id=lease.id, rent_term_id=term.id, review_date=review_date,
            policy_version=rule.policy_version, data_version=version, calculation_snapshot=snapshot,
            observation_id=result.observations[0].id if result.observations else None,
            proposed_amount=result.proposed_amount, effective_from=effective, created_at=self._now(),
        )
        return _Plan(proposal, rule, closed, replacement, differences)

    def propose(
        self, organization_id: int, lease_uuid: str, *, review_date: date, effective_from: date,
    ) -> RentReviewProposalRecord:
        """Internal scheduler operation. Repeated scans preserve prior decisions."""
        with self._rent.generation_transaction(organization_id, lease_uuid) as found:
            lease = self._building_repo.get_lease_by_uuid(lease_uuid, organization_id=organization_id)
            if not found or lease is None:
                raise SiloAccessDeniedError("Target not found.")
            existing = self._rent.list_review_proposals(organization_id=organization_id, lease_id=lease.id)
            event = [p for p in existing if p.review_date == review_date]
            for previous in event:
                if previous.decision == "approved":
                    return previous
            apt = self._building_repo.get_apartment_by_id(lease.apartment_id, organization_id=organization_id)
            if apt is None or not apt.is_active:
                raise SiloAccessDeniedError("Target not found.")
            building = self._building_repo.get_building_by_id(apt.building_id, organization_id=organization_id)
            if building is None or not building.is_active:
                raise SiloAccessDeniedError("Target not found.")
            plan = self._plan(building, lease, review_date, effective_from)
            if plan is None:
                for previous in event:
                    if previous.effective_from == effective_from and previous.decision in ("pending", "deferred"):
                        return self._stale(previous)
                raise LeaseValidationError("Review falls outside a valid rent term.")
            for previous in event:
                if previous.decision in ("pending", "deferred") and previous.data_version != plan.proposal.data_version:
                    self._stale(previous)
            return self._rent.create_review_proposal(plan.proposal)

    def _save(self, proposal, *, evidence=None, ip_address=None):
        self._rent.save_review_decision(proposal)
        self._iam_repo.append_audit_log(IamAuditLogRecord(
            organization_id=proposal.organization_id, actor_user_id=proposal.decided_by_user_id,
            entity_type="rent_review", entity_uuid=proposal.public_uuid,
            action=f"rent_review.{proposal.decision}", ip_address=ip_address, created_at=self._now(),
            new_value_json={"data_version": proposal.data_version, "reason": proposal.decision_reason,
                            "effective_from": _snapshot(proposal.effective_from), "evidence": _snapshot(evidence)},
        ))
        return proposal

    def _stale(self, proposal):
        return self._save(replace(proposal, decision="stale", decided_at=None, decided_by_user_id=None,
                                  decision_reason="review_inputs_changed"))

    def decide(
        self, actor: ActorContext, lease_uuid: str, review_uuid: str, *, decision: str,
        effective_from: date | None = None, confirmed_version: str | None = None,
        evidence: RentReviewEvidence | None = None, reason: str | None = None, ip_address: str | None = None,
    ) -> RentReviewProposalRecord:
        """Commit a returned stale marker before mapping it to a conflict at the API boundary."""
        org, _, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        if role == "building_admin":
            raise SiloAccessDeniedError("Target not found.")
        with self._rent.generation_transaction(org.id, normalize_uuid_or_404(lease_uuid)) as found:
            if not found:
                raise SiloAccessDeniedError("Target not found.")
            org_id, user, building, _, lease = self._require_lease_target(
                actor, lease_uuid, mode=AccessMode.WRITE, ip_address=ip_address,
            )
            proposal = self._rent.get_review_proposal_by_uuid(
                normalize_uuid_or_404(review_uuid), organization_id=org_id, lease_id=lease.id,
            )
            if proposal is None:
                raise SiloAccessDeniedError("Target not found.")
            if decision not in ("deferred", "rejected", "approved"):
                raise LeaseValidationError("Unsupported review decision.")
            if proposal.decision == "stale":
                return proposal
            if decision == "approved" and (
                effective_from != proposal.effective_from or confirmed_version != proposal.data_version
            ):
                raise LeaseConflictError("Confirm the effective date and calculation preview.")
            if proposal.decision == decision and decision != "deferred":
                return proposal
            if proposal.decision not in ("pending", "deferred"):
                raise LeaseConflictError("Review already closed.")
            plan = self._plan(building, lease, proposal.review_date, proposal.effective_from)
            if plan is None or not plan.matches(proposal):
                return self._stale(proposal)
            if proposal.decision == decision:
                return proposal
            now = self._now()
            new_term_id = None
            if decision == "approved":
                if plan.replacement is None:
                    raise LeaseValidationError("A reminder cannot be approved.")
                today = self._today(building)
                evidence = evidence or RentReviewEvidence()
                evidence.validate(plan.rule, today, effective_from)
                new_term_id = self._apply(lease, proposal, plan, today, now, user)
            return self._save(replace(
                proposal, decision=decision, decided_by_user_id=user, decided_at=now,
                new_term_id=new_term_id, decision_reason=self._clean_opt(reason),
            ), evidence=evidence if decision == "approved" else None, ip_address=ip_address)

    def _apply(self, lease: LeaseRecord, proposal, plan: _Plan, today, now, user):
        org = lease.organization_id
        self._rent.revise_rent_term(plan.closed)
        term = self._rent.create_rent_term(replace(
            plan.replacement, created_at=now,
            snapshot={**plan.replacement.snapshot, "review_uuid": proposal.public_uuid},
        ))
        for target, diff in plan.differences:
            self._rent.create_settlement(RentSettlementRecord(
                organization_id=org, rent_charge_payer_id=target, settlement_type="correction",
                amount=diff.amount, target_uuid=diff.charge_uuid, source="lease_change", reason="lease.rent_review",
                actor_user_id=user, effective_at=now,
                snapshot={"previous": str(diff.previous), "proposed": str(diff.proposed),
                          "currency": diff.currency, "effective_from": term.valid_from.isoformat(),
                          "review_uuid": proposal.public_uuid},
            ))
        day = min(today, lease.end_date or date.max)
        if term.valid_from <= day < (term.valid_to or date.max):
            updated = self._building_repo.update_lease(
                replace(lease, monthly_rent=term.monthly_amount, currency=term.currency), organization_id=org,
            )
            if updated is None:
                raise SiloAccessDeniedError("Target not found.")
        for other in self._rent.list_review_proposals(organization_id=org, lease_id=lease.id):
            if (other.id != proposal.id and other.rent_term_id == proposal.rent_term_id
                    and other.decision in ("pending", "deferred")):
                self._stale(other)
        return term.id
