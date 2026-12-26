"""Hexagonal service for free payer credit sources, applications, refunds, and reversals.

Enforces strict relationship & currency isolation, 3-Silo RBAC with Zero Enumeration (HTTP 404),
source + receivable locking inside ``finance_transaction``, exact ISO 4217 minor-unit precision,
idempotency replay / 409 conflict detection, and append-only ``IamAuditLog`` entries.
Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.domain.building import ApartmentRecord, BuildingRecord
from app.domain.iam import IamAuditLogRecord
from app.domain.ledger import (
    CREDIT_SOURCE_TYPES,
    CommonChargeAssessmentRecord,
    CreditEntryRecord,
    CreditSourceRecord,
    ExpenseAllocationRecord,
    FinancialRelationshipKey,
    RECEIVABLE_TARGET_TYPES,
    ReceivableTargetRef,
    ReversalEntryRecord,
)
from app.engines._common import EngineValidationError, quantize_money, to_decimal
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.repositories.rent_interfaces import RentRepositoryPort
from app.services import _payment_reconcile as _reconcile
from app.services._property_auth import ensure_utc, normalize_uuid_or_404, resolve_org_and_user

_SILO_MAP: dict[str, DataSilo] = {
    "building": DataSilo.BUILDING_SILO,
    "ownership": DataSilo.OWNERSHIP_SILO,
    "tenancy": DataSilo.TENANCY_SILO,
}
_REASON_REQUIRED_SOURCES: frozenset[str] = frozenset({"correction", "opening_balance"})


class CreditError(Exception):
    """Base application error for payer credit operations."""

    http_status: int = 400
    error_key: str = "errors.credit_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class CreditNotFoundError(CreditError):
    """Raised when a credit source/entry is absent in scope (HTTP 404)."""

    http_status: int = 404
    error_key: str = "errors.not_found"


class CreditValidationError(CreditError):
    """Raised when inputs, precision, or balance invariants fail (HTTP 422)."""

    http_status: int = 422
    error_key: str = "errors.credit_validation_failed"


class CreditConflictError(CreditError):
    """Raised on idempotency mismatch, double reversal, or conflicting state (HTTP 409)."""

    http_status: int = 409
    error_key: str = "errors.credit_conflict"


@dataclass(frozen=True, slots=True)
class CreditSourceSummary:
    """Reconciled view of a single ``CreditSourceRecord`` and its entries."""

    source: CreditSourceRecord
    original_amount: Decimal
    applied_amount: Decimal
    refunded_amount: Decimal
    reversed_source_amount: Decimal
    available_amount: Decimal
    is_eligible_free_credit: bool
    entries: tuple[CreditEntryRecord, ...]


@dataclass(frozen=True, slots=True)
class ReceivableBalanceLine:
    """Reconciled balance breakdown for one issued receivable."""

    target_type: str
    target_id: int
    target_uuid: str
    currency: str
    amount_due: Decimal
    cash_paid: Decimal
    credit_applied: Decimal
    open_balance: Decimal


@dataclass(frozen=True, slots=True)
class RelationshipBalanceSummary:
    """Isolated receivable, free-credit, restricted-credit, and net position for one relationship."""

    relationship: FinancialRelationshipKey
    currency: str
    open_receivables: Decimal
    available_credit: Decimal
    restricted_credit: Decimal
    net_balance: Decimal
    has_open_receivables: bool
    receivables: tuple[ReceivableBalanceLine, ...]
    credit_sources: tuple[CreditSourceSummary, ...]


def _parse_positive_amount(value: Decimal | int | str | float, *, currency: str, field_name: str = "amount") -> Decimal:
    if isinstance(value, bool):
        raise CreditValidationError(f"{field_name} must be numeric, not bool.")
    try:
        raw = to_decimal(value, field_name=field_name)
    except EngineValidationError as exc:
        raise CreditValidationError(str(exc)) from exc
    if not raw.is_finite() or raw <= 0:
        raise CreditValidationError(f"{field_name} must be a finite positive amount.")
    quantized = quantize_money(raw, currency=currency)
    if quantized != raw:
        raise CreditValidationError(f"{field_name} exceeds allowed decimal precision for {currency}.")
    return quantized


def _clean_optional_str(value: str | None, *, max_len: int, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise CreditValidationError(f"{field_name} must be a string.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_len:
        raise CreditValidationError(f"{field_name} cannot exceed {max_len} characters.")
    return cleaned


def _clean_required_str(value: str | None, *, max_len: int, field_name: str) -> str:
    cleaned = _clean_optional_str(value, max_len=max_len, field_name=field_name)
    if cleaned is None:
        raise CreditValidationError(f"{field_name} must not be empty.")
    return cleaned


def _zero(currency: str) -> Decimal:
    return quantize_money(Decimal("0"), currency=currency)


class CreditService:
    """Hexagonal service managing payer credit sources, applications, refunds, and reversals."""

    def __init__(
        self,
        *,
        finance_repo: FinanceLedgerRepositoryPort,
        ledger_repo: LedgerRepositoryPort,
        building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort,
        rent_repo: RentRepositoryPort | None = None,
        policy_engine: SiloPolicyEngine | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._finance_repo = finance_repo
        self._ledger_repo = ledger_repo
        self._building_repo = building_repo
        self._iam_repo = iam_repo
        self._rent_repo = rent_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utcnow

    def _now(self) -> datetime:
        return ensure_utc(self._now_fn())

    def _audit(
        self,
        *,
        org_id: int,
        user_id: int | None,
        action: str,
        entity_type: str,
        entity_uuid: str,
        ip: str | None = None,
        old_val: dict[str, Any] | None = None,
        new_val: dict[str, Any] | None = None,
    ) -> None:
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org_id,
                actor_user_id=user_id,
                ip_address=ip,
                action=action,
                entity_type=entity_type,
                entity_uuid=entity_uuid,
                old_value_json=old_val,
                new_value_json=new_val,
            )
        )

    def _authorize_relationship(
        self,
        actor: ActorContext,
        org_id: int,
        rel: FinancialRelationshipKey,
        mode: AccessMode,
        *,
        now: datetime,
        ip_address: str | None,
    ) -> tuple[BuildingRecord, ApartmentRecord]:
        if rel.organization_id != org_id:
            raise SiloAccessDeniedError("Target not found.")
        bld = self._building_repo.get_building_by_id(rel.building_id, organization_id=org_id)
        apt = self._building_repo.get_apartment_by_id(rel.apartment_id, organization_id=org_id)
        if (
            bld is None
            or bld.id is None
            or not bld.is_active
            or apt is None
            or apt.id is None
            or not apt.is_active
            or apt.building_id != bld.id
        ):
            raise SiloAccessDeniedError("Target not found.")

        if mode == AccessMode.WRITE and actor.is_magic_link:
            raise SiloAccessDeniedError("Target not found.")
        if mode == AccessMode.WRITE and actor.active_role in {"tenant", "co_tenant"}:
            raise SiloAccessDeniedError("Target not found.")

        silo = _SILO_MAP[rel.silo]
        lease_uuid: str | None = None
        if rel.lease_id is not None:
            ls = self._building_repo.get_lease_by_id(rel.lease_id, organization_id=org_id)
            if ls is None or ls.apartment_id != apt.id:
                raise SiloAccessDeniedError("Target not found.")
            lease_uuid = ls.public_uuid
        target = PolicyTarget(
            building_uuid=bld.public_uuid,
            apartment_uuid=apt.public_uuid,
            lease_uuid=lease_uuid,
            lease_payer_id=rel.lease_payer_id,
        )
        self._policy_engine.evaluate(actor, silo, target, mode, as_of=now, ip_address=ip_address)
        return bld, apt

    def _validate_relationship_parties(
        self,
        *,
        org_id: int,
        apt: ApartmentRecord,
        rel: FinancialRelationshipKey,
    ) -> None:
        if rel.payer_responsibility == "tenant":
            assert rel.lease_id is not None and rel.lease_payer_id is not None
            payers = self._building_repo.list_lease_payers(
                rel.lease_id, organization_id=org_id, active_only=False,
            )
            if not any(p.id == rel.lease_payer_id for p in payers):
                raise CreditValidationError("lease_payer_id does not belong to the specified lease.")
        else:
            assert rel.unit_owner_id is not None and apt.id is not None
            owners = self._building_repo.list_unit_owners_for_apartment(
                apt.id, organization_id=org_id, active_only=False,
            )
            if not any(o.id == rel.unit_owner_id for o in owners):
                raise CreditValidationError("unit_owner_id does not belong to the specified apartment.")

        if rel.beneficiary_type == "unit_owner":
            assert apt.id is not None
            owners = self._building_repo.list_unit_owners_for_apartment(
                apt.id, organization_id=org_id, active_only=False,
            )
            if not any(o.id == rel.beneficiary_id for o in owners):
                raise CreditValidationError("beneficiary unit_owner does not belong to the apartment.")

    def _is_source_payment_verified(self, org_id: int, source: CreditSourceRecord) -> bool:
        if source.payment_id is None:
            return True
        pmt = self._ledger_repo.get_payment_by_id(source.payment_id, organization_id=org_id)
        return pmt is not None and pmt.verification_status == "verified"

    def _summarize_source(
        self,
        *,
        org_id: int,
        source: CreditSourceRecord,
        all_sources: list[CreditSourceRecord] | None = None,
        all_entries: list[CreditEntryRecord] | None = None,
    ) -> CreditSourceSummary:
        assert source.id is not None
        currency = source.currency
        zero = _zero(currency)
        orig_amt = quantize_money(source.original_amount, currency=currency)

        if all_sources is None:
            all_sources = self._finance_repo.list_credit_sources(
                organization_id=org_id, relationship=source.relationship, currency=currency, include_restricted=True,
            )
        rev_source_amt = zero
        for s in all_sources:
            if s.reverses_source_id == source.id and s.currency == currency:
                rev_source_amt += quantize_money(s.original_amount, currency=currency)
        for lr in self._finance_repo.list_reversal_entries(
            organization_id=org_id,
            original_entity_type="credit_source",
            original_entity_uuid=source.public_uuid,
        ):
            if lr.currency == currency:
                rev_source_amt += quantize_money(lr.amount, currency=currency)

        entries = (
            [e for e in all_entries if e.credit_source_id == source.id]
            if all_entries is not None
            else self._finance_repo.list_credit_entries(organization_id=org_id, credit_source_id=source.id)
        )
        reversed_by_entry_id: dict[int, Decimal] = {}
        for e in entries:
            if e.entry_type == "reversal" and e.reverses_entry_id is not None and e.currency == currency:
                reversed_by_entry_id[e.reverses_entry_id] = (
                    reversed_by_entry_id.get(e.reverses_entry_id, zero)
                    + quantize_money(e.amount, currency=currency)
                )

        applied = zero
        refunded = zero
        for e in entries:
            if e.currency != currency or e.entry_type == "reversal":
                continue
            rev = reversed_by_entry_id.get(e.id, zero) if e.id is not None else zero
            net = max(zero, quantize_money(e.amount, currency=currency) - rev)
            if e.entry_type == "application":
                applied += net
            elif e.entry_type == "refund":
                refunded += net

        payment_ok = self._is_source_payment_verified(org_id, source)
        eligible = (
            source.reverses_source_id is None
            and not source.is_restricted
            and payment_ok
        )
        if source.reverses_source_id is not None or not payment_ok:
            available = zero
        else:
            available = max(zero, orig_amt - rev_source_amt - applied - refunded)

        return CreditSourceSummary(
            source=source,
            original_amount=orig_amt,
            applied_amount=quantize_money(applied, currency=currency),
            refunded_amount=quantize_money(refunded, currency=currency),
            reversed_source_amount=quantize_money(rev_source_amt, currency=currency),
            available_amount=quantize_money(available, currency=currency),
            is_eligible_free_credit=eligible,
            entries=tuple(entries),
        )

    # --- Source Creation ---

    def create_credit_source(
        self,
        actor: ActorContext,
        *,
        relationship: FinancialRelationshipKey,
        source_type: str,
        amount: Decimal | int | str | float,
        effective_date: date,
        payment_uuid: str | None = None,
        expense_bill_uuid: str | None = None,
        advance_settlement_uuid: str | None = None,
        is_restricted: bool = False,
        idempotency_key: str | None = None,
        notes: str | None = None,
        ip_address: str | None = None,
    ) -> CreditSourceRecord:
        """Create an immutable credit source from any of the six supported source types."""
        if source_type not in CREDIT_SOURCE_TYPES:
            raise CreditValidationError(
                f"Unsupported source_type {source_type!r}; expected one of {sorted(CREDIT_SOURCE_TYPES)}."
            )
        clean_idem = _clean_optional_str(idempotency_key, max_len=200, field_name="idempotency_key")
        clean_notes = _clean_optional_str(notes, max_len=2000, field_name="notes")
        if source_type in _REASON_REQUIRED_SOURCES and clean_notes is None:
            raise CreditValidationError(f"source_type={source_type!r} requires non-empty notes.")
        parsed_amount = _parse_positive_amount(amount, currency=relationship.currency, field_name="amount")

        org, user, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        now = self._now()

        with self._finance_repo.finance_transaction(org.id):
            bld, apt = self._authorize_relationship(
                actor, org.id, relationship, AccessMode.WRITE, now=now, ip_address=ip_address,
            )
            self._validate_relationship_parties(org_id=org.id, apt=apt, rel=relationship)

            payment_id: int | None = None
            expense_bill_id: int | None = None
            advance_settlement_id: int | None = None

            if payment_uuid is not None:
                pmt = self._ledger_repo.get_payment_by_uuid(
                    normalize_uuid_or_404(payment_uuid), organization_id=org.id,
                )
                if pmt is None or pmt.id is None:
                    raise SiloAccessDeniedError("Target not found.")
                if pmt.verification_status != "verified":
                    raise CreditValidationError("Only verified payments can create credit sources.")
                pmt_currency = pmt.currency_original if pmt.amount_original is not None else pmt.base_currency
                if pmt_currency != relationship.currency:
                    raise CreditValidationError("Payment currency does not match credit currency.")
                payment_id = pmt.id

            if expense_bill_uuid is not None:
                bill = self._ledger_repo.get_expense_bill_by_uuid(
                    normalize_uuid_or_404(expense_bill_uuid), organization_id=org.id,
                )
                if bill is None or bill.id is None:
                    raise SiloAccessDeniedError("Target not found.")
                if bill.building_id != bld.id:
                    raise SiloAccessDeniedError("Target not found.")
                if bill.apartment_id is not None and bill.apartment_id != apt.id:
                    raise CreditValidationError("Expense bill belongs to a different apartment.")
                bill_currency = bill.currency_original if bill.amount_original is not None else bill.base_currency
                if bill_currency != relationship.currency:
                    raise CreditValidationError("Expense bill currency does not match credit currency.")
                expense_bill_id = bill.id

            if advance_settlement_uuid is not None:
                if source_type != "advance_settlement":
                    raise CreditValidationError("advance_settlement_uuid requires source_type='advance_settlement'.")
                st = self._finance_repo.get_advance_settlement_by_uuid(
                    normalize_uuid_or_404(advance_settlement_uuid), organization_id=org.id,
                )
                if st is None or st.id is None or st.building_id != bld.id:
                    raise SiloAccessDeniedError("Target not found.")
                if st.currency != relationship.currency:
                    raise CreditValidationError("Advance settlement currency does not match credit currency.")
                advance_settlement_id = st.id

            if source_type in {"overpayment", "prepayment"} and payment_id is None:
                raise CreditValidationError(f"source_type={source_type!r} requires payment_uuid.")
            if source_type == "advance_settlement" and advance_settlement_id is None:
                raise CreditValidationError("source_type='advance_settlement' requires advance_settlement_uuid.")
            if source_type == "third_party_expense" and expense_bill_id is None:
                raise CreditValidationError("source_type='third_party_expense' requires expense_bill_uuid.")

            # Idempotency check before surplus-cap check so replays succeed cleanly.
            if clean_idem is not None:
                existing_sources = self._finance_repo.list_credit_sources(
                    organization_id=org.id, currency=relationship.currency, include_restricted=True,
                )
                matched = next((s for s in existing_sources if s.idempotency_key == clean_idem), None)
                if matched is not None:
                    if (
                        matched.relationship == relationship
                        and matched.source_type == source_type
                        and matched.original_amount == parsed_amount
                        and matched.effective_date == effective_date
                        and matched.is_restricted == is_restricted
                        and matched.payment_id == payment_id
                        and matched.expense_bill_id == expense_bill_id
                        and matched.advance_settlement_id == advance_settlement_id
                    ):
                        return matched
                    raise CreditConflictError("Idempotency-Key reused with different credit source parameters.")

            # Prevent over-crediting the same payment beyond its unallocated surplus.
            if payment_id is not None:
                pmt = self._ledger_repo.get_payment_by_id(payment_id, organization_id=org.id)
                assert pmt is not None
                pmt_total = quantize_money(
                    pmt.amount_original if pmt.amount_original is not None else pmt.amount_base,
                    currency=relationship.currency,
                )
                allocs = self._ledger_repo.list_allocations_for_payment(payment_id, organization_id=org.id)
                alloc_total = quantize_money(
                    sum((a.allocated_amount for a in allocs), _zero(relationship.currency)),
                    currency=relationship.currency,
                )
                prior_sources = self._finance_repo.list_credit_sources(
                    organization_id=org.id, currency=relationship.currency, include_restricted=True,
                )
                reversed_by_src: dict[int, Decimal] = {}
                for s in prior_sources:
                    if s.reverses_source_id is not None and s.currency == relationship.currency:
                        reversed_by_src[s.reverses_source_id] = (
                            reversed_by_src.get(s.reverses_source_id, _zero(relationship.currency))
                            + quantize_money(s.original_amount, currency=relationship.currency)
                        )
                net_prior_credits = _zero(relationship.currency)
                for s in prior_sources:
                    if s.payment_id == payment_id and s.reverses_source_id is None:
                        rev = reversed_by_src.get(s.id, _zero(relationship.currency)) if s.id is not None else _zero(relationship.currency)
                        net_prior_credits += max(_zero(relationship.currency), s.original_amount - rev)
                if quantize_money(alloc_total + net_prior_credits + parsed_amount, currency=relationship.currency) > pmt_total:
                    raise CreditValidationError(
                        "Credit amount plus existing allocations and credits exceed the payment amount."
                    )

            try:
                created = self._finance_repo.create_credit_source(
                    CreditSourceRecord(
                        organization_id=org.id,
                        relationship=relationship,
                        source_type=source_type,
                        original_amount=parsed_amount,
                        currency=relationship.currency,
                        effective_date=effective_date,
                        is_restricted=is_restricted,
                        payment_id=payment_id,
                        expense_bill_id=expense_bill_id,
                        advance_settlement_id=advance_settlement_id,
                        recorded_by_user_id=user.id,
                        idempotency_key=clean_idem,
                        notes=clean_notes,
                    )
                )
            except ValueError as exc:
                raise CreditValidationError(str(exc)) from exc

            self._audit(
                org_id=org.id,
                user_id=user.id,
                action="credit_source_created",
                entity_type="credit_source",
                entity_uuid=created.public_uuid,
                ip=ip_address,
                new_val={
                    "source_type": source_type,
                    "original_amount": str(parsed_amount),
                    "currency": relationship.currency,
                    "is_restricted": is_restricted,
                    "payment_id": payment_id,
                    "expense_bill_id": expense_bill_id,
                    "advance_settlement_id": advance_settlement_id,
                },
            )
            return created

    # --- Receivable Resolution & Locking Check ---

    def _resolve_and_check_receivable(
        self,
        *,
        org_id: int,
        source: CreditSourceRecord,
        target_type: str,
        target_uuid: str,
        amount: Decimal,
    ) -> tuple[ReceivableTargetRef, CommonChargeAssessmentRecord | None, ExpenseAllocationRecord | None]:
        currency = source.currency
        zero = _zero(currency)
        norm_uuid = normalize_uuid_or_404(target_uuid)

        if target_type == "common_charge_assessment":
            assess = self._ledger_repo.get_assessment_by_uuid(norm_uuid, organization_id=org_id)
            if assess is None or assess.id is None:
                raise SiloAccessDeniedError("Target not found.")
            stmts = {
                s.id: s
                for s in self._ledger_repo.list_statements_for_building(
                    source.relationship.building_id, organization_id=org_id,
                )
                if s.id is not None
            }
            stmt = stmts.get(assess.statement_id)
            if stmt is None or stmt.status == "void":
                raise SiloAccessDeniedError("Target not found.")
            if assess.currency != currency:
                raise CreditValidationError("Assessment currency does not match credit currency.")
            due = quantize_money(assess.amount_due, currency=currency)
            cash_paid = _reconcile._compute_assessment_verified_allocs(
                ledger_repo=self._ledger_repo, assessment_id=assess.id, org_id=org_id, currency=currency,
            )
            credit_paid = _reconcile.compute_target_credit_applied(
                finance_repo=self._finance_repo,
                org_id=org_id,
                target_type="common_charge_assessment",
                target_id=assess.id,
                currency=currency,
                ledger_repo=self._ledger_repo,
            )
            open_bal = min(
                max(zero, due - quantize_money(assess.amount_paid, currency=currency)),
                max(zero, due - cash_paid - credit_paid),
            )
            if amount > open_bal:
                raise CreditValidationError("Credit application amount exceeds the assessment open balance.")
            return (
                ReceivableTargetRef(
                    target_type=target_type,
                    target_id=assess.id,
                    target_uuid=assess.public_uuid,
                    currency=currency,
                    due_date=assess.due_date or stmt.due_date,
                ),
                assess,
                None,
            )

        if target_type == "expense_allocation":
            ea = self._ledger_repo.get_expense_allocation_by_uuid(norm_uuid, organization_id=org_id)
            if ea is None or ea.id is None or ea.collection_mode != "standalone":
                raise SiloAccessDeniedError("Target not found.")
            bill = self._ledger_repo.get_expense_bill_by_id(ea.expense_bill_id, organization_id=org_id)
            if bill is None or bill.status != "issued":
                raise CreditConflictError("Standalone expense bill must be issued before applying credit.")
            if ea.currency != currency:
                raise CreditValidationError("Expense allocation currency does not match credit currency.")
            due = quantize_money(ea.amount_due, currency=currency)
            cash_paid = _reconcile._compute_expense_allocation_verified_allocs(
                ledger_repo=self._ledger_repo, expense_allocation_id=ea.id, org_id=org_id, currency=currency,
            )
            credit_paid = _reconcile.compute_target_credit_applied(
                finance_repo=self._finance_repo,
                org_id=org_id,
                target_type="expense_allocation",
                target_id=ea.id,
                currency=currency,
                ledger_repo=self._ledger_repo,
            )
            open_bal = min(
                max(zero, due - quantize_money(ea.amount_paid, currency=currency)),
                max(zero, due - cash_paid - credit_paid),
            )
            if amount > open_bal:
                raise CreditValidationError("Credit application amount exceeds the expense allocation open balance.")
            return (
                ReceivableTargetRef(
                    target_type=target_type,
                    target_id=ea.id,
                    target_uuid=ea.public_uuid,
                    currency=currency,
                    due_date=ea.due_date or bill.due_date,
                ),
                None,
                ea,
            )

        if target_type == "rent_charge_payer":
            if self._rent_repo is None or source.relationship.lease_id is None:
                raise SiloAccessDeniedError("Target not found.")
            charges = self._rent_repo.list_rent_charges(
                org_id, lease_id=source.relationship.lease_id,
            )
            charge_ids = [c.id for c in charges if c.id is not None]
            payers = self._rent_repo.list_charge_payers_by_charge_ids(charge_ids, organization_id=org_id)
            rcp = next((p for p in payers if p.public_uuid == norm_uuid), None)
            if rcp is None or rcp.id is None:
                raise SiloAccessDeniedError("Target not found.")
            charge = next((c for c in charges if c.id == rcp.rent_charge_id), None)
            if charge is None or charge.currency != currency:
                raise CreditValidationError("Rent charge currency does not match credit currency.")
            open_by_payer = self._rent_repo.list_open_payer_balances((rcp.rent_charge_id,), organization_id=org_id)
            base_open = quantize_money(open_by_payer.get(rcp.id, zero), currency=currency)
            credit_paid = _reconcile.compute_target_credit_applied(
                finance_repo=self._finance_repo,
                org_id=org_id,
                target_type="rent_charge_payer",
                target_id=rcp.id,
                currency=currency,
                ledger_repo=self._ledger_repo,
            )
            open_bal = max(zero, base_open - credit_paid)
            if amount > open_bal:
                raise CreditValidationError("Credit application amount exceeds the rent charge open balance.")
            return (
                ReceivableTargetRef(
                    target_type=target_type,
                    target_id=rcp.id,
                    target_uuid=rcp.public_uuid,
                    currency=currency,
                    due_date=charge.due_date,
                ),
                None,
                None,
            )

        if target_type == "advance_request_payer":
            ac = self._finance_repo.get_advance_commitment_by_uuid(norm_uuid, organization_id=org_id)
            if ac is None or ac.id is None:
                raise SiloAccessDeniedError("Target not found.")
            req = self._finance_repo.lock_advance_request(ac.advance_request_id, organization_id=org_id)
            if req is None or req.status != "issued":
                raise CreditConflictError("Advance request must be issued before applying credit.")
            if ac.currency != currency:
                raise CreditValidationError("Advance commitment currency does not match credit currency.")
            credit_paid = _reconcile.compute_target_credit_applied(
                finance_repo=self._finance_repo,
                org_id=org_id,
                target_type="advance_request_payer",
                target_id=ac.id,
                currency=currency,
                ledger_repo=self._ledger_repo,
            )
            open_bal = max(
                zero,
                quantize_money(ac.requested_amount, currency=currency)
                - quantize_money(ac.collected_amount, currency=currency)
                - credit_paid,
            )
            if amount > open_bal:
                raise CreditValidationError("Credit application amount exceeds the advance commitment open balance.")
            return (
                ReceivableTargetRef(
                    target_type=target_type,
                    target_id=ac.id,
                    target_uuid=ac.public_uuid,
                    currency=currency,
                    due_date=req.due_date,
                ),
                None,
                None,
            )

        raise CreditValidationError(f"Unsupported target_type {target_type!r}.")

    # --- Application, Refund & Reversals ---

    def apply_credit(
        self,
        actor: ActorContext,
        *,
        credit_source_uuid: str,
        target_type: str,
        target_uuid: str,
        amount: Decimal | int | str | float,
        effective_date: date,
        idempotency_key: str | None = None,
        notes: str | None = None,
        allow_restricted: bool = False,
        ip_address: str | None = None,
    ) -> CreditEntryRecord:
        """Apply available free credit to a matching receivable under source + org lock."""
        if target_type not in RECEIVABLE_TARGET_TYPES:
            raise CreditValidationError(
                f"Unsupported target_type {target_type!r}; expected one of {sorted(RECEIVABLE_TARGET_TYPES)}."
            )
        clean_idem = _clean_optional_str(idempotency_key, max_len=200, field_name="idempotency_key")
        clean_notes = _clean_optional_str(notes, max_len=2000, field_name="notes")
        src_uuid = normalize_uuid_or_404(credit_source_uuid)
        tgt_uuid = normalize_uuid_or_404(target_uuid)

        org, user, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        now = self._now()

        with self._finance_repo.finance_transaction(org.id):
            source_ref = self._finance_repo.get_credit_source_by_uuid(src_uuid, organization_id=org.id)
            if source_ref is None or source_ref.id is None:
                raise SiloAccessDeniedError("Target not found.")
            source = self._finance_repo.lock_credit_source(source_ref.id, organization_id=org.id)
            if source is None or source.id is None:
                raise SiloAccessDeniedError("Target not found.")
            self._authorize_relationship(
                actor, org.id, source.relationship, AccessMode.WRITE, now=now, ip_address=ip_address,
            )
            if source.reverses_source_id is not None:
                raise CreditConflictError("Cannot apply entries against a reversal credit source.")
            parsed_amount = _parse_positive_amount(amount, currency=source.currency, field_name="amount")

            # Idempotency check before balance check so exact replay succeeds after credit exhaustion.
            if clean_idem is not None:
                existing_entries = self._finance_repo.list_credit_entries(
                    organization_id=org.id, credit_source_id=source.id,
                )
                matched = next((e for e in existing_entries if e.idempotency_key == clean_idem), None)
                if matched is not None:
                    if (
                        matched.entry_type == "application"
                        and matched.amount == parsed_amount
                        and matched.effective_date == effective_date
                        and matched.target is not None
                        and matched.target.target_type == target_type
                        and matched.target.target_uuid == tgt_uuid
                    ):
                        return matched
                    raise CreditConflictError("Idempotency-Key reused with different credit application parameters.")

            if source.is_restricted and not allow_restricted:
                raise CreditValidationError("Restricted credit source cannot be used as free credit.")
            if not self._is_source_payment_verified(org.id, source):
                raise CreditValidationError("Source payment is not verified; credit is unavailable.")

            available = self._finance_repo.get_credit_source_available_balance(
                source.id, organization_id=org.id,
            )
            if parsed_amount > quantize_money(available, currency=source.currency):
                raise CreditValidationError("Insufficient available credit balance.")

            target_ref, assess, ea = self._resolve_and_check_receivable(
                org_id=org.id,
                source=source,
                target_type=target_type,
                target_uuid=tgt_uuid,
                amount=parsed_amount,
            )
            try:
                entry = self._finance_repo.create_credit_entry(
                    CreditEntryRecord(
                        organization_id=org.id,
                        credit_source_id=source.id,
                        entry_type="application",
                        amount=parsed_amount,
                        currency=source.currency,
                        effective_date=effective_date,
                        target=target_ref,
                        recorded_by_user_id=user.id,
                        idempotency_key=clean_idem,
                        notes=clean_notes,
                    ),
                    allow_inter_silo=False,
                    allow_restricted=allow_restricted,
                )
            except ValueError as exc:
                raise CreditValidationError(str(exc)) from exc

            if assess is not None:
                _reconcile.reconcile_assessment_credits(
                    ledger_repo=self._ledger_repo,
                    finance_repo=self._finance_repo,
                    org_id=org.id,
                    building_id=source.relationship.building_id,
                    assessment=assess,
                    credit_delta=parsed_amount,
                )
            elif ea is not None:
                _reconcile.reconcile_expense_allocation_credits(
                    ledger_repo=self._ledger_repo,
                    finance_repo=self._finance_repo,
                    org_id=org.id,
                    allocation=ea,
                    credit_delta=parsed_amount,
                )

            self._audit(
                org_id=org.id,
                user_id=user.id,
                action="credit_applied",
                entity_type="credit_entry",
                entity_uuid=entry.public_uuid,
                ip=ip_address,
                new_val={
                    "credit_source_uuid": source.public_uuid,
                    "target_type": target_type,
                    "target_uuid": target_ref.target_uuid,
                    "amount": str(parsed_amount),
                    "currency": source.currency,
                },
            )
            return entry

    def refund_credit(
        self,
        actor: ActorContext,
        *,
        credit_source_uuid: str,
        amount: Decimal | int | str | float,
        effective_date: date,
        idempotency_key: str | None = None,
        notes: str | None = None,
        allow_restricted: bool = False,
        ip_address: str | None = None,
    ) -> CreditEntryRecord:
        """Record a cash refund against available credit balance under source + org lock."""
        clean_idem = _clean_optional_str(idempotency_key, max_len=200, field_name="idempotency_key")
        clean_notes = _clean_optional_str(notes, max_len=2000, field_name="notes")
        src_uuid = normalize_uuid_or_404(credit_source_uuid)

        org, user, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        now = self._now()

        with self._finance_repo.finance_transaction(org.id):
            source_ref = self._finance_repo.get_credit_source_by_uuid(src_uuid, organization_id=org.id)
            if source_ref is None or source_ref.id is None:
                raise SiloAccessDeniedError("Target not found.")
            source = self._finance_repo.lock_credit_source(source_ref.id, organization_id=org.id)
            if source is None or source.id is None:
                raise SiloAccessDeniedError("Target not found.")
            self._authorize_relationship(
                actor, org.id, source.relationship, AccessMode.WRITE, now=now, ip_address=ip_address,
            )
            if source.reverses_source_id is not None:
                raise CreditConflictError("Cannot refund a reversal credit source.")
            parsed_amount = _parse_positive_amount(amount, currency=source.currency, field_name="amount")

            if clean_idem is not None:
                existing_entries = self._finance_repo.list_credit_entries(
                    organization_id=org.id, credit_source_id=source.id,
                )
                matched = next((e for e in existing_entries if e.idempotency_key == clean_idem), None)
                if matched is not None:
                    if (
                        matched.entry_type == "refund"
                        and matched.amount == parsed_amount
                        and matched.effective_date == effective_date
                    ):
                        return matched
                    raise CreditConflictError("Idempotency-Key reused with different credit refund parameters.")

            if source.is_restricted and not allow_restricted:
                raise CreditValidationError("Restricted credit source cannot be refunded as free credit.")
            if not self._is_source_payment_verified(org.id, source):
                raise CreditValidationError("Source payment is not verified; credit is unavailable.")

            available = self._finance_repo.get_credit_source_available_balance(
                source.id, organization_id=org.id,
            )
            if parsed_amount > quantize_money(available, currency=source.currency):
                raise CreditValidationError("Insufficient available credit balance.")

            try:
                entry = self._finance_repo.create_credit_entry(
                    CreditEntryRecord(
                        organization_id=org.id,
                        credit_source_id=source.id,
                        entry_type="refund",
                        amount=parsed_amount,
                        currency=source.currency,
                        effective_date=effective_date,
                        recorded_by_user_id=user.id,
                        idempotency_key=clean_idem,
                        notes=clean_notes,
                    ),
                    allow_restricted=allow_restricted,
                )
            except ValueError as exc:
                raise CreditValidationError(str(exc)) from exc

            self._audit(
                org_id=org.id,
                user_id=user.id,
                action="credit_refunded",
                entity_type="credit_entry",
                entity_uuid=entry.public_uuid,
                ip=ip_address,
                new_val={
                    "credit_source_uuid": source.public_uuid,
                    "amount": str(parsed_amount),
                    "currency": source.currency,
                },
            )
            return entry

    def reverse_credit_entry(
        self,
        actor: ActorContext,
        *,
        credit_entry_uuid: str,
        reason: str,
        effective_date: date | None = None,
        effective_at: datetime | None = None,
        idempotency_key: str | None = None,
        ip_address: str | None = None,
    ) -> CreditEntryRecord:
        """Append a compensating reversal entry and reopen any affected receivable."""
        clean_reason = _clean_required_str(reason, max_len=500, field_name="reason")
        clean_idem = _clean_optional_str(idempotency_key, max_len=200, field_name="idempotency_key")
        entry_uuid = normalize_uuid_or_404(credit_entry_uuid)

        org, user, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        now = self._now()
        rev_at = ensure_utc(effective_at) if effective_at is not None else now

        with self._finance_repo.finance_transaction(org.id):
            all_entries = self._finance_repo.list_credit_entries(organization_id=org.id)
            orig = next((e for e in all_entries if e.public_uuid == entry_uuid), None)
            if orig is None or orig.id is None:
                raise SiloAccessDeniedError("Target not found.")
            source = self._finance_repo.lock_credit_source(orig.credit_source_id, organization_id=org.id)
            if source is None or source.id is None:
                raise SiloAccessDeniedError("Target not found.")
            self._authorize_relationship(
                actor, org.id, source.relationship, AccessMode.WRITE, now=now, ip_address=ip_address,
            )
            if orig.entry_type == "reversal":
                raise CreditValidationError("Cannot reverse a reversal credit entry.")
            if orig.counterpart_ref is not None and self._finance_repo.list_inter_silo_settlements(
                organization_id=org.id, counterpart_group_uuid=orig.counterpart_ref,
            ):
                raise CreditConflictError(
                    "Credit entry belongs to an inter-silo settlement; reverse the settlement instead."
                )

            rev_date = effective_date or rev_at.date()
            existing_rev = next(
                (e for e in all_entries if e.reverses_entry_id == orig.id),
                None,
            )
            if existing_rev is not None:
                if clean_idem is not None and existing_rev.idempotency_key == clean_idem:
                    return existing_rev
                raise CreditConflictError("Credit entry has already been reversed.")

            try:
                rev_entry = self._finance_repo.create_credit_entry(
                    CreditEntryRecord(
                        organization_id=org.id,
                        credit_source_id=source.id,
                        entry_type="reversal",
                        amount=orig.amount,
                        currency=orig.currency,
                        effective_date=rev_date,
                        reverses_entry_id=orig.id,
                        recorded_by_user_id=user.id,
                        idempotency_key=clean_idem,
                        notes=f"reversal_of={orig.public_uuid}; reason={clean_reason}",
                    )
                )
            except ValueError as exc:
                raise CreditValidationError(str(exc)) from exc

            self._finance_repo.create_reversal_entry(
                ReversalEntryRecord(
                    organization_id=org.id,
                    original_entity_type="credit_entry",
                    original_entity_id=orig.id,
                    original_entity_uuid=orig.public_uuid,
                    amount=orig.amount,
                    currency=orig.currency,
                    reason=clean_reason,
                    effective_at=rev_at,
                    relationship=source.relationship,
                    recorded_by_user_id=user.id,
                    idempotency_key=f"{clean_idem}:ledger" if clean_idem else None,
                )
            )

            if orig.entry_type == "application" and orig.target is not None:
                if orig.target.target_type == "common_charge_assessment":
                    assess = self._ledger_repo.get_assessment_by_uuid(
                        orig.target.target_uuid, organization_id=org.id,
                    )
                    if assess is not None:
                        _reconcile.reconcile_assessment_credits(
                            ledger_repo=self._ledger_repo,
                            finance_repo=self._finance_repo,
                            org_id=org.id,
                            building_id=source.relationship.building_id,
                            assessment=assess,
                            credit_delta=-orig.amount,
                        )
                elif orig.target.target_type == "expense_allocation":
                    ea = self._ledger_repo.get_expense_allocation_by_uuid(
                        orig.target.target_uuid, organization_id=org.id,
                    )
                    if ea is not None:
                        _reconcile.reconcile_expense_allocation_credits(
                            ledger_repo=self._ledger_repo,
                            finance_repo=self._finance_repo,
                            org_id=org.id,
                            allocation=ea,
                            credit_delta=-orig.amount,
                        )

            self._audit(
                org_id=org.id,
                user_id=user.id,
                action="credit_entry_reversed",
                entity_type="credit_entry",
                entity_uuid=rev_entry.public_uuid,
                ip=ip_address,
                old_val={"original_entry_uuid": orig.public_uuid, "amount": str(orig.amount)},
                new_val={"reversal_entry_uuid": rev_entry.public_uuid, "reason": clean_reason},
            )
            return rev_entry

    def reverse_credit_source(
        self,
        actor: ActorContext,
        *,
        credit_source_uuid: str,
        reason: str,
        amount: Decimal | int | str | float | None = None,
        effective_date: date | None = None,
        effective_at: datetime | None = None,
        idempotency_key: str | None = None,
        ip_address: str | None = None,
    ) -> CreditSourceRecord:
        """Append a reversal credit source up to its currently available unconsumed balance."""
        clean_reason = _clean_required_str(reason, max_len=500, field_name="reason")
        clean_idem = _clean_optional_str(idempotency_key, max_len=200, field_name="idempotency_key")
        src_uuid = normalize_uuid_or_404(credit_source_uuid)

        org, user, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        now = self._now()
        rev_at = ensure_utc(effective_at) if effective_at is not None else now

        with self._finance_repo.finance_transaction(org.id):
            source_ref = self._finance_repo.get_credit_source_by_uuid(src_uuid, organization_id=org.id)
            if source_ref is None or source_ref.id is None:
                raise SiloAccessDeniedError("Target not found.")
            orig = self._finance_repo.lock_credit_source(source_ref.id, organization_id=org.id)
            if orig is None or orig.id is None:
                raise SiloAccessDeniedError("Target not found.")
            self._authorize_relationship(
                actor, org.id, orig.relationship, AccessMode.WRITE, now=now, ip_address=ip_address,
            )
            if orig.reverses_source_id is not None:
                raise CreditValidationError("Cannot reverse a reversal credit source.")

            all_sources = self._finance_repo.list_credit_sources(
                organization_id=org.id, relationship=orig.relationship, currency=orig.currency, include_restricted=True,
            )
            existing_rev = next((s for s in all_sources if s.reverses_source_id == orig.id), None)
            if existing_rev is not None:
                if clean_idem is not None and existing_rev.idempotency_key == clean_idem:
                    return existing_rev
                raise CreditConflictError("Credit source has already been reversed.")

            available = quantize_money(
                self._finance_repo.get_credit_source_available_balance(orig.id, organization_id=org.id),
                currency=orig.currency,
            )
            rev_amount = (
                available
                if amount is None
                else _parse_positive_amount(amount, currency=orig.currency, field_name="amount")
            )
            if rev_amount <= _zero(orig.currency):
                raise CreditConflictError("No available balance remains to reverse on this credit source.")
            if rev_amount > available:
                raise CreditConflictError(
                    "Reversal amount exceeds available unconsumed credit balance; reverse entries first."
                )

            rev_date = effective_date or rev_at.date()
            try:
                rev_source = self._finance_repo.create_credit_source(
                    CreditSourceRecord(
                        organization_id=org.id,
                        relationship=orig.relationship,
                        source_type=orig.source_type,
                        original_amount=rev_amount,
                        currency=orig.currency,
                        effective_date=rev_date,
                        is_restricted=orig.is_restricted,
                        payment_id=orig.payment_id,
                        expense_bill_id=orig.expense_bill_id,
                        advance_settlement_id=orig.advance_settlement_id,
                        reverses_source_id=orig.id,
                        recorded_by_user_id=user.id,
                        idempotency_key=clean_idem,
                        notes=f"reversal_of={orig.public_uuid}; reason={clean_reason}",
                    )
                )
            except ValueError as exc:
                raise CreditValidationError(str(exc)) from exc

            self._finance_repo.create_reversal_entry(
                ReversalEntryRecord(
                    organization_id=org.id,
                    original_entity_type="credit_source",
                    original_entity_id=orig.id,
                    original_entity_uuid=orig.public_uuid,
                    amount=rev_amount,
                    currency=orig.currency,
                    reason=clean_reason,
                    effective_at=rev_at,
                    relationship=orig.relationship,
                    recorded_by_user_id=user.id,
                    idempotency_key=f"{clean_idem}:ledger" if clean_idem else None,
                )
            )
            self._audit(
                org_id=org.id,
                user_id=user.id,
                action="credit_source_reversed",
                entity_type="credit_source",
                entity_uuid=rev_source.public_uuid,
                ip=ip_address,
                old_val={"original_source_uuid": orig.public_uuid, "original_amount": str(orig.original_amount)},
                new_val={"reversal_source_uuid": rev_source.public_uuid, "amount": str(rev_amount), "reason": clean_reason},
            )
            return rev_source

    # --- Queries & Balance Reconciliation ---

    def get_credit_source_summary(
        self,
        actor: ActorContext,
        credit_source_uuid: str,
        *,
        ip_address: str | None = None,
    ) -> CreditSourceSummary:
        """Return reconciled original, applied, refunded, reversed, and available amounts for one source."""
        org, _, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        source = self._finance_repo.get_credit_source_by_uuid(
            normalize_uuid_or_404(credit_source_uuid), organization_id=org.id,
        )
        if source is None or source.id is None:
            raise SiloAccessDeniedError("Target not found.")
        self._authorize_relationship(
            actor, org.id, source.relationship, AccessMode.READ, now=now, ip_address=ip_address,
        )
        return self._summarize_source(org_id=org.id, source=source)

    def list_credit_sources_for_relationship(
        self,
        actor: ActorContext,
        relationship: FinancialRelationshipKey,
        *,
        include_restricted: bool = False,
        ip_address: str | None = None,
    ) -> list[CreditSourceSummary]:
        """List authorized credit sources for one exact financial relationship and currency."""
        org, _, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        self._authorize_relationship(
            actor, org.id, relationship, AccessMode.READ, now=now, ip_address=ip_address,
        )
        all_sources = self._finance_repo.list_credit_sources(
            organization_id=org.id,
            relationship=relationship,
            currency=relationship.currency,
            include_restricted=True,
        )
        source_ids = tuple(s.id for s in all_sources if s.id is not None)
        all_entries = (
            self._finance_repo.list_credit_entries(organization_id=org.id, credit_source_ids=source_ids)
            if source_ids
            else []
        )
        result: list[CreditSourceSummary] = []
        for s in all_sources:
            if s.reverses_source_id is not None:
                continue
            if s.is_restricted and not include_restricted:
                continue
            result.append(
                self._summarize_source(org_id=org.id, source=s, all_sources=all_sources, all_entries=all_entries)
            )
        return result

    def _collect_relationship_receivables(
        self,
        *,
        org_id: int,
        rel: FinancialRelationshipKey,
    ) -> list[ReceivableBalanceLine]:
        currency = rel.currency
        zero = _zero(currency)
        lines: list[ReceivableBalanceLine] = []

        def matches_party(responsibility: str, lease_id: int | None, lp_id: int | None, uo_id: int | None) -> bool:
            if responsibility != rel.payer_responsibility:
                return False
            if rel.payer_responsibility == "tenant":
                return lease_id == rel.lease_id and lp_id == rel.lease_payer_id and uo_id is None
            return uo_id == rel.unit_owner_id and lp_id is None

        if rel.silo == "building" and rel.beneficiary_type == "building":
            for stmt in self._ledger_repo.list_statements_for_building(rel.building_id, organization_id=org_id):
                if stmt.id is None or stmt.status in {"draft", "void"} or stmt.currency != currency:
                    continue
                for assess in self._ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org_id):
                    if assess.id is None or assess.apartment_id != rel.apartment_id or assess.currency != currency:
                        continue
                    if not matches_party(
                        assess.payer_responsibility, assess.lease_id, assess.lease_payer_id, assess.unit_owner_id,
                    ):
                        continue
                    due = quantize_money(assess.amount_due, currency=currency)
                    cash = _reconcile._compute_assessment_verified_allocs(
                        ledger_repo=self._ledger_repo, assessment_id=assess.id, org_id=org_id, currency=currency,
                    )
                    cred = _reconcile.compute_target_credit_applied(
                        finance_repo=self._finance_repo,
                        org_id=org_id,
                        target_type="common_charge_assessment",
                        target_id=assess.id,
                        currency=currency,
                        ledger_repo=self._ledger_repo,
                    )
                    open_bal = max(zero, due - max(quantize_money(assess.amount_paid, currency=currency), cash + cred))
                    if open_bal > zero:
                        lines.append(
                            ReceivableBalanceLine(
                                target_type="common_charge_assessment",
                                target_id=assess.id,
                                target_uuid=assess.public_uuid,
                                currency=currency,
                                amount_due=due,
                                cash_paid=cash,
                                credit_applied=cred,
                                open_balance=open_bal,
                            )
                        )

        expected_ben_owner = None if rel.beneficiary_type == "building" else rel.beneficiary_id
        ea_rows = self._ledger_repo.list_expense_allocations(
            organization_id=org_id,
            apartment_id=rel.apartment_id,
            lease_payer_id=rel.lease_payer_id if rel.payer_responsibility == "tenant" else None,
            unit_owner_id=rel.unit_owner_id if rel.payer_responsibility == "owner" else None,
            collection_mode="standalone",
        )
        bill_ids = tuple({ea.expense_bill_id for ea in ea_rows})
        bills_by_id = (
            {
                b.id: b
                for b in self._ledger_repo.list_expense_bills_by_ids(bill_ids, organization_id=org_id)
                if b.id is not None
            }
            if bill_ids
            else {}
        )
        for ea in ea_rows:
            if (
                ea.id is None
                or ea.building_id != rel.building_id
                or ea.currency != currency
                or ea.beneficiary_type != rel.beneficiary_type
                or ea.beneficiary_unit_owner_id != expected_ben_owner
            ):
                continue
            if not matches_party(ea.payer_responsibility, ea.lease_id, ea.lease_payer_id, ea.unit_owner_id):
                continue
            bill = bills_by_id.get(ea.expense_bill_id)
            if bill is None or bill.status != "issued" or bill.silo != rel.silo:
                continue
            due = quantize_money(ea.amount_due, currency=currency)
            cash = _reconcile._compute_expense_allocation_verified_allocs(
                ledger_repo=self._ledger_repo, expense_allocation_id=ea.id, org_id=org_id, currency=currency,
            )
            cred = _reconcile.compute_target_credit_applied(
                finance_repo=self._finance_repo,
                org_id=org_id,
                target_type="expense_allocation",
                target_id=ea.id,
                currency=currency,
                ledger_repo=self._ledger_repo,
            )
            open_bal = max(zero, due - max(quantize_money(ea.amount_paid, currency=currency), cash + cred))
            if open_bal > zero:
                lines.append(
                    ReceivableBalanceLine(
                        target_type="expense_allocation",
                        target_id=ea.id,
                        target_uuid=ea.public_uuid,
                        currency=currency,
                        amount_due=due,
                        cash_paid=cash,
                        credit_applied=cred,
                        open_balance=open_bal,
                    )
                )

        if (
            rel.silo == "ownership"
            and rel.beneficiary_type == "unit_owner"
            and rel.payer_responsibility == "tenant"
            and rel.lease_id is not None
            and self._rent_repo is not None
        ):
            charges = [
                c
                for c in self._rent_repo.list_rent_charges(org_id, lease_id=rel.lease_id)
                if c.id is not None and c.currency == currency
            ]
            charge_ids = [c.id for c in charges if c.id is not None]
            if charge_ids:
                open_by_payer = self._rent_repo.list_open_payer_balances(charge_ids, organization_id=org_id)
                payers = self._rent_repo.list_charge_payers_by_charge_ids(charge_ids, organization_id=org_id)
                for rcp in payers:
                    if rcp.id is None or rcp.payer_id != rel.lease_payer_id:
                        continue
                    rights = self._rent_repo.list_charge_beneficiaries(rcp.rent_charge_id, organization_id=org_id)
                    if not any(r.beneficiary_id == rel.beneficiary_id for r in rights):
                        continue
                    base_open = quantize_money(open_by_payer.get(rcp.id, zero), currency=currency)
                    cred = _reconcile.compute_target_credit_applied(
                        finance_repo=self._finance_repo,
                        org_id=org_id,
                        target_type="rent_charge_payer",
                        target_id=rcp.id,
                        currency=currency,
                        ledger_repo=self._ledger_repo,
                    )
                    open_bal = max(zero, base_open - cred)
                    if open_bal > zero:
                        due = quantize_money(rcp.amount_responsible, currency=currency)
                        cash = max(zero, due - base_open)
                        lines.append(
                            ReceivableBalanceLine(
                                target_type="rent_charge_payer",
                                target_id=rcp.id,
                                target_uuid=rcp.public_uuid,
                                currency=currency,
                                amount_due=due,
                                cash_paid=cash,
                                credit_applied=cred,
                                open_balance=open_bal,
                            )
                        )

        return lines

    def get_relationship_balance_summary(
        self,
        actor: ActorContext,
        relationship: FinancialRelationshipKey,
        *,
        include_restricted: bool = False,
        ip_address: str | None = None,
    ) -> RelationshipBalanceSummary:
        """Compute isolated open receivables, free credit, restricted credit, and net position."""
        org, _, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        self._authorize_relationship(
            actor, org.id, relationship, AccessMode.READ, now=now, ip_address=ip_address,
        )
        currency = relationship.currency
        zero = _zero(currency)

        all_sources = self._finance_repo.list_credit_sources(
            organization_id=org.id,
            relationship=relationship,
            currency=currency,
            include_restricted=True,
        )
        source_ids = tuple(s.id for s in all_sources if s.id is not None)
        all_entries = (
            self._finance_repo.list_credit_entries(organization_id=org.id, credit_source_ids=source_ids)
            if source_ids
            else []
        )

        summaries: list[CreditSourceSummary] = []
        available_credit = zero
        restricted_credit = zero
        for s in all_sources:
            if s.reverses_source_id is not None:
                continue
            summary = self._summarize_source(
                org_id=org.id, source=s, all_sources=all_sources, all_entries=all_entries,
            )
            if summary.is_eligible_free_credit:
                available_credit += summary.available_amount
                summaries.append(summary)
            elif s.is_restricted:
                restricted_credit += summary.available_amount
                if include_restricted:
                    summaries.append(summary)

        receivables = self._collect_relationship_receivables(org_id=org.id, rel=relationship)
        open_receivables = quantize_money(
            sum((r.open_balance for r in receivables), zero), currency=currency,
        )
        available_credit = quantize_money(available_credit, currency=currency)
        restricted_credit = quantize_money(restricted_credit, currency=currency)
        net_balance = quantize_money(open_receivables - available_credit, currency=currency)

        return RelationshipBalanceSummary(
            relationship=relationship,
            currency=currency,
            open_receivables=open_receivables,
            available_credit=available_credit,
            restricted_credit=restricted_credit,
            net_balance=net_balance,
            has_open_receivables=open_receivables > zero,
            receivables=tuple(receivables),
            credit_sources=tuple(summaries),
        )

    def settle_inter_silo(
        self,
        actor: ActorContext,
        *,
        credit_source_uuid: str,
        target_type: str,
        target_uuid: str,
        amount: Decimal | int | str | float,
        effective_date: date,
        beneficiary_unit_owner_uuid: str | None = None,
        idempotency_key: str | None = None,
        notes: str | None = None,
        ip_address: str | None = None,
    ) -> Any:
        """Delegate manual cross-silo credit settlement to ``InterSiloSettlementService``."""
        from app.services.inter_silo_settlement import InterSiloSettlementService

        return InterSiloSettlementService(
            finance_repo=self._finance_repo,
            ledger_repo=self._ledger_repo,
            building_repo=self._building_repo,
            iam_repo=self._iam_repo,
            rent_repo=self._rent_repo,
            policy_engine=self._policy_engine,
            now_fn=self._now_fn,
        ).settle_inter_silo(
            actor,
            credit_source_uuid=credit_source_uuid,
            target_type=target_type,
            target_uuid=target_uuid,
            amount=amount,
            effective_date=effective_date,
            beneficiary_unit_owner_uuid=beneficiary_unit_owner_uuid,
            idempotency_key=idempotency_key,
            notes=notes,
            ip_address=ip_address,
        )
