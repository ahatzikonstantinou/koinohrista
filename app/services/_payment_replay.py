"""Serialize payment evidence and replay an idempotent request."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any

from app.domain.ledger import ActualPayerRef, PaymentAllocationRecord, PaymentRecord
from app.engines._common import quantize_money
from app.services._payment_auth import PaymentAllocationView, PaymentView

_ZERO = Decimal("0")


def compute_request_fingerprint(
    *,
    apartment_uuid: str,
    amount: Decimal,
    effective_date: date,
    payment_method: str,
    target_type: str,
    target_uuid: str | None,
    year: int | None,
    month: int | None,
    payer_type: str | None,
    lease_payer_uuid: str | None,
    unit_owner_uuid: str | None,
    reference_code: str | None,
    notes: str | None,
    lease_uuid: str | None,
    currency: str = "EUR",
    use_default_date: bool = False,
    selected_amounts: Mapping[str, Decimal] | None = None,
    credit_amount: Decimal = _ZERO,
    actual_payer_name: str | None = None,
) -> str:
    """Compute canonical SHA-256 fingerprint for ``Idempotency-Key`` payload mismatch checks."""
    norm_currency = currency.strip().upper()
    canonical = {
        "apartment_uuid": apartment_uuid,
        "amount": str(quantize_money(amount, currency=norm_currency)),
        "currency": norm_currency,
        "payment_date": effective_date.isoformat(),
        "use_default_date": bool(use_default_date),
        "payment_method": payment_method,
        "target_type": target_type,
        "target_uuid": target_uuid,
        "selected_amounts": (
            None
            if selected_amounts is None
            else {
                key: str(quantize_money(value, currency=norm_currency))
                for key, value in sorted(selected_amounts.items())
            }
        ),
        "credit_amount": str(quantize_money(credit_amount, currency=norm_currency)),
        "year": year,
        "month": month,
        "payer_type": payer_type,
        "lease_payer_uuid": lease_payer_uuid,
        "lease_uuid": lease_uuid,
        "unit_owner_uuid": unit_owner_uuid,
        "reference_code": reference_code,
        "notes": notes,
    }
    if actual_payer_name:
        canonical["actual_payer_name"] = actual_payer_name
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _serialize_actual_payer(actual_payer: ActualPayerRef | None) -> dict[str, Any] | None:
    if actual_payer is None:
        return None
    return {
        "display_name": actual_payer.display_name,
        "party_kind": actual_payer.party_kind,
        "user_id": actual_payer.user_id,
        "lease_payer_id": actual_payer.lease_payer_id,
        "unit_owner_id": actual_payer.unit_owner_id,
        "reference": actual_payer.reference,
    }


def serialize_payment_view(view: PaymentView) -> dict[str, Any]:
    """Serialize ``PaymentView`` into a currency-accurate JSON dict for audit/replay snapshots."""
    payment = view.payment
    currency = payment.base_currency
    credit = payment.amount_base - sum((a.allocation.allocated_amount for a in view.allocations), _ZERO)
    return {
        "building_uuid": view.building_uuid,
        "apartment_uuid": view.apartment_uuid,
        "lease_uuid": view.lease_uuid,
        "lease_payer_uuid": view.lease_payer_uuid,
        "unit_owner_uuid": view.unit_owner_uuid,
        "idempotency_key": view.idempotency_key or payment.idempotency_key,
        "idempotency_operation": payment.idempotency_operation,
        "payment_domain": payment.payment_domain,
        "verification_status": payment.verification_status,
        "payment_date": payment.payment_date.isoformat(),
        "payment_method": payment.payment_method,
        "base_currency": currency,
        "amount_base": str(quantize_money(payment.amount_base, currency=currency)),
        "credit_amount": str(quantize_money(credit, currency=currency)),
        "notes": payment.notes,
        "reference_code": payment.reference_code,
        "receipt_document_path": payment.receipt_document_path,
        "receipt_file_metadata_flag": payment.receipt_file_metadata_flag,
        "recorded_by_user_id": payment.recorded_by_user_id,
        "beneficiary_type": payment.beneficiary_type,
        "actual_payer": _serialize_actual_payer(payment.actual_payer),
        "allocations": [
            {
                "public_uuid": a.allocation.public_uuid,
                "payment_domain": a.allocation.payment_domain,
                "target_type": a.allocation.target_type,
                "target_uuid": a.target_uuid,
                "assessment_uuid": a.assessment_uuid,
                "expense_bill_uuid": a.expense_bill_uuid,
                "expense_allocation_uuid": a.expense_allocation_uuid,
                "billing_year": a.allocation.billing_year,
                "billing_month": a.allocation.billing_month,
                "allocated_amount": str(quantize_money(a.allocation.allocated_amount, currency=currency)),
            }
            for a in view.allocations
        ],
    }


def deserialize_replay_view(*, payment: PaymentRecord, snapshot: Mapping[str, Any], idempotency_key: str) -> PaymentView:
    """Reconstruct an idempotent-replay ``PaymentView`` from an audit snapshot."""
    currency = payment.base_currency
    fallback_domain = "common_charges" if payment.payment_domain == "combined" else payment.payment_domain
    raw_allocs = snapshot.get("allocations")
    alloc_views: list[PaymentAllocationView] = []
    if isinstance(raw_allocs, list):
        for item in raw_allocs:
            if not isinstance(item, Mapping):
                continue
            raw_amount = Decimal(str(item.get("allocated_amount") or "0"))
            rec = PaymentAllocationRecord(
                organization_id=payment.organization_id,
                payment_id=payment.id or 0,
                public_uuid=str(item.get("public_uuid") or ""),
                payment_domain=str(item.get("payment_domain") or fallback_domain),
                target_type=str(item.get("target_type") or "common_charge_assessment"),
                billing_year=item.get("billing_year"),
                billing_month=item.get("billing_month"),
                allocated_amount=quantize_money(raw_amount, currency=currency),
            )
            alloc_views.append(
                PaymentAllocationView(
                    allocation=rec,
                    target_uuid=item.get("target_uuid"),
                    assessment_uuid=item.get("assessment_uuid"),
                    expense_bill_uuid=item.get("expense_bill_uuid"),
                    expense_allocation_uuid=item.get("expense_allocation_uuid"),
                )
            )
    return PaymentView(
        payment=payment,
        building_uuid=str(snapshot.get("building_uuid") or ""),
        apartment_uuid=str(snapshot.get("apartment_uuid") or ""),
        lease_uuid=snapshot.get("lease_uuid"),
        lease_payer_uuid=snapshot.get("lease_payer_uuid"),
        unit_owner_uuid=snapshot.get("unit_owner_uuid"),
        idempotency_key=idempotency_key,
        idempotent_replay=True,
        allocations=tuple(alloc_views),
    )
