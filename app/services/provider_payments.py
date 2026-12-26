"""Provider payment recording, summary, and reversal helpers for ``ExpenseService``.

Handles partial payments, personal manager funding, recognized third-party expenses
(with optional linked ``CreditSourceRecord``), and append-only reversals without
mutating tenant/owner receivable collections.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.domain.ledger import (
    CreditSourceRecord, ExpenseBillRecord, FinancialRelationshipKey,
    PROVIDER_FUNDING_SOURCES, ProviderPaymentRecord, ReversalEntryRecord,
)
from app.engines._common import EngineValidationError, quantize_money, to_decimal
from app.iam.interfaces import SiloAccessDeniedError
from app.repositories.interfaces import FinanceLedgerRepositoryPort, LedgerRepositoryPort
from app.services import _expense_files as _f
from app.services._expense_files import ExpenseConflictError, ExpenseValidationError
from app.services._property_auth import normalize_uuid_or_404

_ZERO = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class ProviderPaymentView:
    """Public-UUID projection of a single ``ProviderPaymentRecord``."""

    payment: ProviderPaymentRecord
    expense_uuid: str
    building_uuid: str
    reverses_payment_uuid: str | None = None
    credit_source_uuid: str | None = None

    @property
    def is_reversal(self) -> bool:
        return self.payment.reverses_id is not None


@dataclass(frozen=True, slots=True)
class ProviderPaymentSummary:
    """Reconciled provider payment status for a single expense bill."""

    expense_uuid: str
    building_uuid: str
    currency: str
    bill_amount: Decimal
    paid_amount: Decimal
    outstanding_amount: Decimal
    status: str
    payments: tuple[ProviderPaymentView, ...]
    funding_totals: dict[str, Decimal]


def bill_effective_currency(bill: ExpenseBillRecord) -> str:
    return bill.currency_original if bill.amount_original is not None else bill.base_currency


def bill_effective_amount(bill: ExpenseBillRecord) -> Decimal:
    raw = bill.amount_original if bill.amount_original is not None else bill.amount_base
    return quantize_money(raw, currency=bill_effective_currency(bill))


def _parse_positive_amount(value: Decimal | int | str | float, *, currency: str, field_name: str = "amount") -> Decimal:
    if isinstance(value, bool):
        raise ExpenseValidationError(f"{field_name} must be numeric, not bool.")
    try:
        dec = to_decimal(value, field_name=field_name)
    except EngineValidationError as exc:
        raise ExpenseValidationError(str(exc)) from exc
    if dec <= 0:
        raise ExpenseValidationError(f"{field_name} must be greater than zero.")
    quantized = quantize_money(dec, currency=currency)
    if quantized != dec:
        raise ExpenseValidationError(f"{field_name} exceeds allowed decimal precision for {currency}.")
    return quantized


def _compute_net_paid(payments: Sequence[ProviderPaymentRecord], *, currency: str) -> Decimal:
    total = sum((-p.amount if p.reverses_id is not None else p.amount for p in payments), Decimal("0"))
    return quantize_money(total, currency=currency)


def _sync_bill_paid_date(
    *, ledger_repo: LedgerRepositoryPort, org_id: int, bill: ExpenseBillRecord, payments: Sequence[ProviderPaymentRecord],
) -> ExpenseBillRecord:
    currency = bill_effective_currency(bill)
    bill_amount = bill_effective_amount(bill)
    net_paid = _compute_net_paid(payments, currency=currency)
    if net_paid >= bill_amount:
        reversed_by_orig: dict[int, Decimal] = {}
        for p in payments:
            if p.reverses_id is not None:
                reversed_by_orig[p.reverses_id] = reversed_by_orig.get(p.reverses_id, Decimal("0")) + p.amount
        reversed_full_ids = {
            p.id for p in payments
            if p.reverses_id is None and p.id is not None and reversed_by_orig.get(p.id, Decimal("0")) >= p.amount
        }
        active_dates = [
            p.payment_date for p in payments
            if p.reverses_id is None and (p.id is None or p.id not in reversed_full_ids)
        ]
        target_date = max(active_dates) if active_dates else bill.provider_paid_date
    else:
        target_date = None
    if target_date == bill.provider_paid_date:
        return bill
    updated = ledger_repo.update_expense_bill(replace(bill, provider_paid_date=target_date), organization_id=org_id)
    return updated if updated is not None else bill


def summarize_provider_payments(
    *, bill: ExpenseBillRecord, building_uuid: str, payments: Sequence[ProviderPaymentRecord],
) -> ProviderPaymentSummary:
    """Build a reconciled ``ProviderPaymentSummary`` without modifying tenant collections."""
    currency = bill_effective_currency(bill)
    bill_amount = bill_effective_amount(bill)
    uuid_by_id = {p.id: p.public_uuid for p in payments if p.id is not None}
    net_paid = _compute_net_paid(payments, currency=currency)
    zero = quantize_money(_ZERO, currency=currency)
    outstanding = max(zero, quantize_money(bill_amount - net_paid, currency=currency))
    status = "paid" if net_paid >= bill_amount else "unpaid"

    raw_by_source: dict[str, Decimal] = {}
    for p in payments:
        delta = -p.amount if p.reverses_id is not None else p.amount
        raw_by_source[p.funding_source] = raw_by_source.get(p.funding_source, Decimal("0")) + delta
    funding_totals = {src: quantize_money(amt, currency=currency) for src, amt in raw_by_source.items() if amt != 0}
    views = tuple(
        ProviderPaymentView(
            payment=p, expense_uuid=bill.public_uuid, building_uuid=building_uuid,
            reverses_payment_uuid=uuid_by_id.get(p.reverses_id) if p.reverses_id is not None else None,
        )
        for p in payments
    )
    return ProviderPaymentSummary(
        expense_uuid=bill.public_uuid, building_uuid=building_uuid, currency=currency,
        bill_amount=bill_amount, paid_amount=net_paid, outstanding_amount=outstanding,
        status=status, payments=views, funding_totals=funding_totals,
    )


def _create_third_party_credit_source(
    *, finance_repo: FinanceLedgerRepositoryPort, org_id: int, user_id: int,
    bill: ExpenseBillRecord, payment: ProviderPaymentRecord, relationship: FinancialRelationshipKey,
    idempotency_key: str | None, notes: str | None,
) -> CreditSourceRecord:
    if relationship.organization_id != org_id:
        raise ExpenseValidationError("Credit relationship organization does not match scope.")
    if relationship.building_id != bill.building_id:
        raise ExpenseValidationError("Credit relationship building does not match expense bill.")
    if bill.apartment_id is not None and relationship.apartment_id != bill.apartment_id:
        raise ExpenseValidationError("Credit relationship apartment does not match expense bill.")
    if relationship.currency != payment.currency:
        raise ExpenseValidationError("Credit relationship currency does not match bill currency.")
    credit_notes = f"provider_payment={payment.public_uuid}" + (f"; {notes}" if notes else "")
    credit_idem = f"{idempotency_key}:credit" if idempotency_key else None
    try:
        return finance_repo.create_credit_source(
            CreditSourceRecord(
                organization_id=org_id, relationship=relationship, source_type="third_party_expense",
                original_amount=payment.amount, currency=payment.currency, effective_date=payment.payment_date,
                expense_bill_id=bill.id, recorded_by_user_id=user_id, idempotency_key=credit_idem, notes=credit_notes,
            )
        )
    except ValueError as exc:
        raise ExpenseValidationError(str(exc)) from exc


def record_bill_provider_payment(
    *, ledger_repo: LedgerRepositoryPort, finance_repo: FinanceLedgerRepositoryPort | None,
    audit_fn: Callable[..., None], org_id: int, user_id: int, bill: ExpenseBillRecord, building_uuid: str,
    payment_date: date, amount: Decimal | int | str | float, funding_source: str = "building_bank",
    payment_method: str = "bank_transfer", payer_name: str | None = None, paid_by_user_id: int | None = None,
    reference_code: str | None = None, idempotency_key: str | None = None, notes: str | None = None,
    credit_relationship: FinancialRelationshipKey | None = None, ip_address: str | None = None,
) -> ProviderPaymentView:
    """Record a partial or full payment to a provider with optional third-party credit source."""
    assert bill.id is not None
    if bill.status == "void":
        raise ExpenseConflictError("Cannot record a provider payment on a void expense bill.")
    if funding_source not in PROVIDER_FUNDING_SOURCES:
        raise ExpenseValidationError(f"Unsupported funding_source {funding_source!r}; expected one of {sorted(PROVIDER_FUNDING_SOURCES)}.")
    clean_method = _f.clean_required_str(payment_method, max_len=50, field_name="payment_method")
    clean_payer = _f.clean_optional_str(payer_name, max_len=200, field_name="payer_name")
    clean_ref = _f.clean_optional_str(reference_code, max_len=120, field_name="reference_code")
    clean_idem = _f.clean_optional_str(idempotency_key, max_len=120, field_name="idempotency_key")
    clean_notes = _f.clean_optional_str(notes, max_len=2000, field_name="notes")

    if funding_source == "third_party" and clean_payer is None:
        raise ExpenseValidationError("funding_source='third_party' requires payer_name.")
    if credit_relationship is not None:
        if funding_source != "third_party":
            raise ExpenseValidationError("credit_relationship is only allowed when funding_source='third_party'.")
        if finance_repo is None:
            raise ExpenseValidationError("Finance repository is required to create a third_party_expense credit source.")

    currency = bill_effective_currency(bill)
    bill_amount = bill_effective_amount(bill)
    parsed_amount = _parse_positive_amount(amount, currency=currency, field_name="amount")

    existing = ledger_repo.list_provider_payments(organization_id=org_id, expense_bill_id=bill.id)
    if clean_idem is not None:
        matched = next((p for p in existing if p.idempotency_key == clean_idem), None)
        if matched is not None:
            if matched.amount == parsed_amount and matched.funding_source == funding_source and matched.payment_date == payment_date:
                return ProviderPaymentView(payment=matched, expense_uuid=bill.public_uuid, building_uuid=building_uuid)
            raise ExpenseConflictError("Idempotency-Key reused with different payment parameters.")

    if quantize_money(_compute_net_paid(existing, currency=currency) + parsed_amount, currency=currency) > bill_amount:
        raise ExpenseValidationError("Provider payment amount exceeds remaining unpaid balance on the expense bill.")

    record = ProviderPaymentRecord(
        organization_id=org_id, building_id=bill.building_id, expense_bill_id=bill.id,
        payment_date=payment_date, amount=parsed_amount, currency=currency,
        funding_source=funding_source, payment_method=clean_method, payer_name=clean_payer,
        paid_by_user_id=paid_by_user_id, recorded_by_user_id=user_id,
        reference_code=clean_ref, idempotency_key=clean_idem, notes=clean_notes,
    )
    writer = finance_repo.record_provider_payment if finance_repo is not None else ledger_repo.record_provider_payment
    try:
        saved = writer(record)
    except ValueError as exc:
        raise ExpenseValidationError(str(exc)) from exc

    credit_uuid: str | None = None
    if credit_relationship is not None and finance_repo is not None:
        credit = _create_third_party_credit_source(
            finance_repo=finance_repo, org_id=org_id, user_id=user_id, bill=bill, payment=saved,
            relationship=credit_relationship, idempotency_key=clean_idem, notes=clean_notes,
        )
        credit_uuid = credit.public_uuid

    _sync_bill_paid_date(ledger_repo=ledger_repo, org_id=org_id, bill=bill, payments=[*existing, saved])
    new_audit: dict[str, Any] = {
        "provider_payment_uuid": saved.public_uuid, "amount": str(saved.amount),
        "currency": saved.currency, "funding_source": saved.funding_source, "payer_name": saved.payer_name,
    }
    if credit_uuid is not None:
        new_audit["credit_source_uuid"] = credit_uuid
    audit_fn(org_id=org_id, user_id=user_id, action="provider_payment_recorded", entity_uuid=bill.public_uuid, ip=ip_address, new_val=new_audit)
    return ProviderPaymentView(payment=saved, expense_uuid=bill.public_uuid, building_uuid=building_uuid, credit_source_uuid=credit_uuid)


def reverse_bill_provider_payment(
    *, ledger_repo: LedgerRepositoryPort, finance_repo: FinanceLedgerRepositoryPort | None,
    audit_fn: Callable[..., None], org_id: int, user_id: int, bill: ExpenseBillRecord, building_uuid: str,
    provider_payment_uuid: str, reason: str, now: datetime, payment_date: date | None = None,
    amount: Decimal | int | str | float | None = None, idempotency_key: str | None = None,
    reverse_credit_source_uuid: str | None = None, ip_address: str | None = None,
) -> ProviderPaymentView:
    """Create an append-only reversal for an existing provider payment."""
    assert bill.id is not None
    clean_reason = _f.clean_required_str(reason, max_len=500, field_name="reason")
    clean_idem = _f.clean_optional_str(idempotency_key, max_len=120, field_name="idempotency_key")
    target_uuid = normalize_uuid_or_404(provider_payment_uuid)

    existing = ledger_repo.list_provider_payments(organization_id=org_id, expense_bill_id=bill.id)
    orig = next((p for p in existing if p.public_uuid == target_uuid), None)
    if orig is None or orig.id is None:
        raise SiloAccessDeniedError("Target not found.")
    if orig.reverses_id is not None:
        raise ExpenseValidationError("Cannot reverse a reversal provider payment.")

    currency = orig.currency
    already_reversed = sum((p.amount for p in existing if p.reverses_id == orig.id), Decimal("0"))
    remaining = quantize_money(orig.amount - already_reversed, currency=currency)
    if remaining <= 0:
        raise ExpenseConflictError("Provider payment has already been fully reversed.")
    rev_amount = remaining if amount is None else _parse_positive_amount(amount, currency=currency, field_name="amount")
    if rev_amount > remaining:
        raise ExpenseValidationError("Reversal amount exceeds the remaining reversible balance of the provider payment.")

    rev_record = ProviderPaymentRecord(
        organization_id=org_id, building_id=bill.building_id, expense_bill_id=bill.id,
        payment_date=payment_date or orig.payment_date, amount=rev_amount, currency=currency,
        funding_source=orig.funding_source, payment_method=orig.payment_method, payer_name=orig.payer_name,
        paid_by_user_id=orig.paid_by_user_id, recorded_by_user_id=user_id, reference_code=orig.reference_code,
        idempotency_key=clean_idem, reverses_id=orig.id, notes=f"reversal_of={orig.public_uuid}; reason={clean_reason}",
    )
    writer = finance_repo.record_provider_payment if finance_repo is not None else ledger_repo.record_provider_payment
    try:
        saved = writer(rev_record)
    except ValueError as exc:
        raise ExpenseValidationError(str(exc)) from exc

    rev_credit_uuid: str | None = None
    if finance_repo is not None:
        finance_repo.create_reversal_entry(
            ReversalEntryRecord(
                organization_id=org_id, original_entity_type="provider_payment",
                original_entity_id=orig.id, original_entity_uuid=orig.public_uuid,
                amount=rev_amount, currency=currency, reason=clean_reason, effective_at=now,
                recorded_by_user_id=user_id, idempotency_key=f"{clean_idem}:ledger" if clean_idem else None,
            )
        )
        if reverse_credit_source_uuid is not None:
            orig_credit = finance_repo.get_credit_source_by_uuid(normalize_uuid_or_404(reverse_credit_source_uuid), organization_id=org_id)
            if orig_credit is None or orig_credit.id is None or orig_credit.expense_bill_id != bill.id:
                raise SiloAccessDeniedError("Target not found.")
            rev_credit = finance_repo.create_credit_source(
                CreditSourceRecord(
                    organization_id=org_id, relationship=orig_credit.relationship, source_type=orig_credit.source_type,
                    original_amount=rev_amount, currency=orig_credit.currency, effective_date=rev_record.payment_date,
                    expense_bill_id=bill.id, reverses_source_id=orig_credit.id, recorded_by_user_id=user_id,
                    idempotency_key=f"{clean_idem}:credit" if clean_idem else None,
                    notes=f"reversal_of={orig_credit.public_uuid}; reason={clean_reason}",
                )
            )
            rev_credit_uuid = rev_credit.public_uuid

    _sync_bill_paid_date(ledger_repo=ledger_repo, org_id=org_id, bill=bill, payments=[*existing, saved])
    audit_fn(
        org_id=org_id, user_id=user_id, action="provider_payment_reversed", entity_uuid=bill.public_uuid, ip=ip_address,
        old_val={"provider_payment_uuid": orig.public_uuid, "amount": str(orig.amount)},
        new_val={
            "reversal_uuid": saved.public_uuid, "amount": str(saved.amount), "reason": clean_reason,
            **({"credit_source_reversal_uuid": rev_credit_uuid} if rev_credit_uuid else {}),
        },
    )
    return ProviderPaymentView(
        payment=saved, expense_uuid=bill.public_uuid, building_uuid=building_uuid,
        reverses_payment_uuid=orig.public_uuid, credit_source_uuid=rev_credit_uuid,
    )
