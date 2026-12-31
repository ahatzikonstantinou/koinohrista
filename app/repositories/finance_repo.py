"""SQLAlchemy 2.0 repository adapter implementing ``FinanceLedgerRepositoryPort``."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select, update
from sqlalchemy.orm import Session

from app.db.models.building import Apartment, Building, Lease, LeasePayer, OilPurchase, UnitOwner
from app.db.models.iam import IamOrganization
from app.db.models.ledger import (
    AdvanceCommitment,
    AdvanceRequest,
    AdvanceSettlement,
    CommonChargeAssessment,
    CommonChargeStatement,
    CreditEntry,
    CreditSource,
    ExpenseAllocation,
    ExpenseBill,
    InterSiloSettlement,
    LedgerReversal,
    Payment,
    PaymentAllocation,
    ProviderPayment,
)
from app.db.models.rent import RentCharge, RentChargeBeneficiary, RentChargePayer
from app.domain.ledger import (
    AdvanceCommitmentRecord,
    AdvanceRequestRecord,
    AdvanceSettlementRecord,
    CreditEntryRecord,
    CreditSourceRecord,
    FinancialRelationshipKey,
    InterSiloSettlementRecord,
    PaymentAllocationRecord,
    PaymentRecord,
    ProviderPaymentRecord,
    ReceivableTargetRef,
    ReversalEntryRecord,
)
from app.repositories._ledger_mappers import (
    PAYMENT_ALLOCATION_FIELDS,
    PAYMENT_FIELDS,
    PROVIDER_PAYMENT_FIELDS,
    payment_actual_payer_kwargs,
    to_payment_allocation_record,
    to_payment_record,
    to_provider_payment_record,
)
from app.repositories.base import BaseRepository, apply_fields, extract_fields

_ZERO = Decimal("0.0000")
_MONEY_Q = Decimal("0.0001")

_ADVANCE_REQUEST_FIELDS = (
    "building_id",
    "title",
    "purpose_type",
    "payer_responsibility",
    "allocation_profile_id",
    "total_requested",
    "currency",
    "status",
    "issued_at",
    "due_date",
    "settled_at",
    "cancelled_at",
    "expense_bill_id",
    "oil_purchase_id",
    "created_by_user_id",
    "idempotency_key",
    "notes",
)
_ADVANCE_SETTLEMENT_FIELDS = (
    "building_id",
    "advance_request_id",
    "expense_bill_id",
    "oil_purchase_id",
    "actual_total_amount",
    "collected_total_amount",
    "currency",
    "settled_at",
    "recorded_by_user_id",
    "idempotency_key",
    "notes",
)
_INTER_SILO_FIELDS = (
    "counterpart_group_uuid",
    "building_id",
    "apartment_id",
    "payer_responsibility",
    "lease_id",
    "lease_payer_id",
    "unit_owner_id",
    "from_silo",
    "to_silo",
    "from_beneficiary_type",
    "from_beneficiary_unit_owner_id",
    "to_beneficiary_type",
    "to_beneficiary_unit_owner_id",
    "credit_entry_id",
    "amount",
    "currency",
    "effective_date",
    "cash_status",
    "cash_settled_at",
    "cash_settlement_reference",
    "cash_settled_by_user_id",
    "reverses_settlement_id",
    "recorded_by_user_id",
    "idempotency_key",
    "notes",
)
_REVERSAL_MODELS: dict[str, type[Any]] = {
    "provider_payment": ProviderPayment,
    "payment": Payment,
    "payment_allocation": PaymentAllocation,
    "credit_source": CreditSource,
    "credit_entry": CreditEntry,
    "advance_settlement": AdvanceSettlement,
    "inter_silo_settlement": InterSiloSettlement,
    "expense_bill": ExpenseBill,
}


def _beneficiary_id(
    building_id: int,
    beneficiary_type: str,
    beneficiary_unit_owner_id: int | None,
) -> int:
    if beneficiary_type == "building":
        return building_id
    if beneficiary_unit_owner_id is None:
        raise ValueError("unit_owner beneficiary requires beneficiary_unit_owner_id")
    return beneficiary_unit_owner_id


def _relationship_from_orm(orm: CreditSource | AdvanceCommitment) -> FinancialRelationshipKey:
    return FinancialRelationshipKey(
        organization_id=orm.organization_id,
        building_id=orm.building_id,
        apartment_id=orm.apartment_id,
        payer_responsibility=orm.payer_responsibility,
        payer_role=orm.payer_role,
        silo=orm.silo,
        beneficiary_type=orm.beneficiary_type,
        beneficiary_id=_beneficiary_id(
            orm.building_id, orm.beneficiary_type, orm.beneficiary_unit_owner_id
        ),
        currency=orm.currency,
        lease_id=orm.lease_id,
        lease_payer_id=orm.lease_payer_id,
        unit_owner_id=orm.unit_owner_id,
    )


def _relationship_orm_kwargs(rel: FinancialRelationshipKey) -> dict[str, Any]:
    return {
        "building_id": rel.building_id,
        "apartment_id": rel.apartment_id,
        "payer_responsibility": rel.payer_responsibility,
        "payer_role": rel.payer_role,
        "silo": rel.silo,
        "beneficiary_type": rel.beneficiary_type,
        "beneficiary_unit_owner_id": (
            None if rel.beneficiary_type == "building" else rel.beneficiary_id
        ),
        "lease_id": rel.lease_id,
        "lease_payer_id": rel.lease_payer_id,
        "unit_owner_id": rel.unit_owner_id,
    }


def _relationship_criteria(
    model: type[Any],
    rel: FinancialRelationshipKey,
    *,
    include_silo: bool = True,
    include_role: bool = True,
    include_beneficiary: bool = True,
) -> list[Any]:
    criteria: list[Any] = [
        model.organization_id == rel.organization_id,
        model.building_id == rel.building_id,
        model.apartment_id == rel.apartment_id,
    ]
    if hasattr(model, "payer_responsibility"):
        criteria.append(model.payer_responsibility == rel.payer_responsibility)
    if include_role and hasattr(model, "payer_role"):
        criteria.append(model.payer_role == rel.payer_role)
    if include_silo and hasattr(model, "silo"):
        criteria.append(model.silo == rel.silo)
    if include_beneficiary and hasattr(model, "beneficiary_type"):
        criteria.append(model.beneficiary_type == rel.beneficiary_type)
        if rel.beneficiary_type == "building":
            criteria.append(model.beneficiary_unit_owner_id.is_(None))
        else:
            criteria.append(model.beneficiary_unit_owner_id == rel.beneficiary_id)
    if hasattr(model, "currency"):
        criteria.append(model.currency == rel.currency)
    if rel.payer_responsibility == "tenant":
        criteria.extend(
            [
                model.lease_id == rel.lease_id,
                model.lease_payer_id == rel.lease_payer_id,
                model.unit_owner_id.is_(None),
            ]
        )
    else:
        criteria.extend(
            [
                model.unit_owner_id == rel.unit_owner_id,
                model.lease_id.is_(None),
                model.lease_payer_id.is_(None),
            ]
        )
    return criteria


def _require_org_match(organization_id: int, rel: FinancialRelationshipKey | None) -> None:
    if rel is not None and rel.organization_id != organization_id:
        raise ValueError("Financial relationship organization does not match scope.")


def _check_party_match(
    *,
    label: str,
    expected_building_id: int,
    expected_apartment_id: int,
    expected_responsibility: str,
    expected_lease_id: int | None,
    expected_lease_payer_id: int | None,
    expected_unit_owner_id: int | None,
    actual_building_id: int,
    actual_apartment_id: int,
    actual_responsibility: str,
    actual_lease_id: int | None,
    actual_lease_payer_id: int | None,
    actual_unit_owner_id: int | None,
) -> None:
    if actual_building_id != expected_building_id or actual_apartment_id != expected_apartment_id:
        raise ValueError(f"{label} belongs to a different building or apartment.")
    if actual_responsibility != expected_responsibility:
        raise ValueError(f"{label} payer responsibility does not match relationship.")
    if expected_responsibility == "tenant":
        if (
            actual_lease_id != expected_lease_id
            or actual_lease_payer_id != expected_lease_payer_id
            or actual_unit_owner_id is not None
        ):
            raise ValueError(f"{label} belongs to a different tenant or lease.")
    else:
        if actual_unit_owner_id != expected_unit_owner_id or actual_lease_payer_id is not None:
            raise ValueError(f"{label} belongs to a different unit owner.")


def _to_credit_source_record(orm: CreditSource) -> CreditSourceRecord:
    return CreditSourceRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        relationship=_relationship_from_orm(orm),
        source_type=orm.source_type,
        original_amount=orm.original_amount,
        currency=orm.currency,
        effective_date=orm.effective_date,
        payment_id=orm.payment_id,
        expense_bill_id=orm.expense_bill_id,
        advance_settlement_id=orm.advance_settlement_id,
        reverses_source_id=orm.reverses_source_id,
        recorded_by_user_id=orm.recorded_by_user_id,
        is_restricted=orm.is_restricted,
        idempotency_key=orm.idempotency_key,
        notes=orm.notes,
        created_at=orm.created_at,
    )


def _to_advance_request_record(orm: AdvanceRequest) -> AdvanceRequestRecord:
    return AdvanceRequestRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, _ADVANCE_REQUEST_FIELDS),
    )


def _to_advance_settlement_record(orm: AdvanceSettlement) -> AdvanceSettlementRecord:
    return AdvanceSettlementRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        **extract_fields(orm, _ADVANCE_SETTLEMENT_FIELDS),
    )


def _to_advance_commitment_record(orm: AdvanceCommitment) -> AdvanceCommitmentRecord:
    return AdvanceCommitmentRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        advance_request_id=orm.advance_request_id,
        relationship=_relationship_from_orm(orm),
        requested_amount=orm.requested_amount,
        collected_amount=orm.collected_amount,
        actual_share_amount=orm.actual_share_amount,
        currency=orm.currency,
        settled_credit_source_id=orm.settled_credit_source_id,
        settled_expense_allocation_id=orm.settled_expense_allocation_id,
        notes=orm.notes,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
    )


def _to_inter_silo_record(orm: InterSiloSettlement) -> InterSiloSettlementRecord:
    return InterSiloSettlementRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        **extract_fields(orm, _INTER_SILO_FIELDS),
    )


def _to_reversal_record(orm: LedgerReversal) -> ReversalEntryRecord:
    return ReversalEntryRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        original_entity_type=orm.original_entity_type,
        original_entity_id=orm.original_entity_id,
        original_entity_uuid=orm.original_entity_uuid,
        amount=orm.amount,
        currency=orm.currency,
        reason=orm.reason,
        effective_at=orm.effective_at,
        counterpart_group_uuid=orm.counterpart_group_uuid,
        recorded_by_user_id=orm.recorded_by_user_id,
        idempotency_key=orm.idempotency_key,
        created_at=orm.created_at,
    )


class SQLAlchemyFinanceRepository(BaseRepository[CreditSource]):
    """SQLAlchemy 2.0 adapter satisfying ``FinanceLedgerRepositoryPort``."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, CreditSource)

    @property
    def _is_sqlite(self) -> bool:
        return self.session.get_bind().dialect.name == "sqlite"

    @contextmanager
    def finance_transaction(self, organization_id: int) -> Iterator[None]:
        """Serialize finance writes within one organization until the caller commits."""
        self.session.flush()
        scope = IamOrganization.id == organization_id
        if self._is_sqlite:
            self.session.execute(
                update(IamOrganization)
                .where(scope)
                .values(updated_at=IamOrganization.updated_at)
                .execution_options(synchronize_session=False)
            )
        else:
            self.session.execute(
                select(IamOrganization.id).where(scope).with_for_update(key_share=True)
            )
        self.session.expire_all()
        with self.session.begin_nested():
            yield

    def _lock_row(self, model: type[Any], entity_id: int, *, organization_id: int) -> bool:
        self.session.flush()
        scope = (model.organization_id == organization_id, model.id == entity_id)
        if self._is_sqlite:
            if hasattr(model, "updated_at"):
                col_name = "updated_at"
            elif hasattr(model, "is_restricted"):
                col_name = "is_restricted"
            else:
                col_name = "notes"
            col = getattr(model, col_name)
            return (
                self.session.execute(
                    update(model)
                    .where(*scope)
                    .values({col_name: col})
                    .execution_options(synchronize_session=False)
                ).rowcount
                == 1
            )
        return (
            self.session.scalar(select(model.id).where(*scope).with_for_update()) is not None
        )

    def _get_fresh_orm(self, model: type[Any], entity_id: int, *, organization_id: int) -> Any:
        stmt = (
            select(model)
            .where(model.organization_id == organization_id, model.id == entity_id)
            .execution_options(populate_existing=True)
        )
        return self.session.scalar(stmt)

    # --- Provider Payments ---

    def record_provider_payment(
        self,
        record: ProviderPaymentRecord,
    ) -> ProviderPaymentRecord:
        if not self._lock_row(ExpenseBill, record.expense_bill_id, organization_id=record.organization_id):
            raise ValueError("Expense bill is outside the organization scope.")
        bill = self._get_fresh_orm(ExpenseBill, record.expense_bill_id, organization_id=record.organization_id)
        if bill.building_id != record.building_id:
            raise ValueError("Provider payment building does not match expense bill.")
        bill_currency = (
            bill.currency_original if bill.amount_original is not None else bill.base_currency
        )
        if bill_currency != record.currency:
            raise ValueError("Provider payment currency does not match expense bill currency.")
        if record.reverses_id is not None:
            orig = self._get_orm(
                ProviderPayment,
                entity_id=record.reverses_id,
                organization_id=record.organization_id,
            )
            if orig is None or orig.expense_bill_id != record.expense_bill_id:
                raise ValueError("Original provider payment not found for this expense bill.")
            if orig.reverses_id is not None:
                raise ValueError("Cannot reverse a reversal provider payment.")
            if orig.currency != record.currency:
                raise ValueError("Reversal currency must match original provider payment.")
            if record.amount > orig.amount:
                raise ValueError("Reversal amount cannot exceed original provider payment amount.")
        return self._create_entity(
            ProviderPayment, record, PROVIDER_PAYMENT_FIELDS, to_provider_payment_record
        )

    def get_provider_payment_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> ProviderPaymentRecord | None:
        return self._get_record(
            ProviderPayment,
            to_provider_payment_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )

    def list_provider_payments(
        self,
        *,
        organization_id: int,
        building_id: int | None = None,
        expense_bill_id: int | None = None,
        expense_bill_ids: Sequence[int] | None = None,
    ) -> list[ProviderPaymentRecord]:
        criteria: list[Any] = []
        if building_id is not None:
            criteria.append(ProviderPayment.building_id == building_id)
        if expense_bill_id is not None:
            criteria.append(ProviderPayment.expense_bill_id == expense_bill_id)
        if expense_bill_ids is not None:
            unique_ids = tuple(dict.fromkeys(expense_bill_ids))
            if not unique_ids:
                return []
            criteria.append(ProviderPayment.expense_bill_id.in_(unique_ids))
        return self._list_records(
            ProviderPayment,
            to_provider_payment_record,
            *criteria,
            organization_id=organization_id,
            order_by=(ProviderPayment.payment_date, ProviderPayment.id),
        )

    # --- Receipts (Payments & Allocations) ---

    def _validate_payment_scope(self, record: PaymentRecord) -> tuple[str, Decimal]:
        apt = self._get_orm(Apartment, entity_id=record.apartment_id, organization_id=record.organization_id)
        if apt is None or apt.building_id != record.building_id:
            raise ValueError("Payment apartment does not belong to building and organization.")
        if record.lease_payer_id is not None:
            lp = self._get_orm(LeasePayer, entity_id=record.lease_payer_id, organization_id=record.organization_id)
            if lp is None or (record.lease_id is not None and lp.lease_id != record.lease_id):
                raise ValueError("Payment lease payer is outside the lease or organization.")
        if record.unit_owner_id is not None:
            uo = self._get_orm(UnitOwner, entity_id=record.unit_owner_id, organization_id=record.organization_id)
            if uo is None or uo.apartment_id != record.apartment_id:
                raise ValueError("Payment unit owner is outside the apartment or organization.")
        if record.beneficiary_unit_owner_id is not None:
            buo = self._get_orm(
                UnitOwner, entity_id=record.beneficiary_unit_owner_id, organization_id=record.organization_id
            )
            if buo is None:
                raise ValueError("Payment beneficiary owner is outside the organization.")
        currency = record.currency_original if record.amount_original is not None else record.base_currency
        amount = record.amount_original if record.amount_original is not None else record.amount_base
        return currency, amount

    def _validate_payment_allocation_target(
        self,
        payment: PaymentRecord,
        payment_currency: str,
        alloc: PaymentAllocationRecord,
    ) -> None:
        if alloc.organization_id != payment.organization_id:
            raise ValueError("Payment allocation organization does not match payment.")
        if alloc.target_type == "common_charge_assessment":
            row = self.session.execute(
                select(CommonChargeAssessment, CommonChargeStatement.building_id)
                .join(CommonChargeStatement, CommonChargeAssessment.statement_id == CommonChargeStatement.id)
                .where(
                    CommonChargeAssessment.id == alloc.common_charge_assessment_id,
                    CommonChargeAssessment.organization_id == payment.organization_id,
                    CommonChargeStatement.organization_id == payment.organization_id,
                )
            ).first()
            if row is None:
                raise ValueError("Common charge assessment not found in organization.")
            assessment, b_id = row
            if b_id != payment.building_id or assessment.apartment_id != payment.apartment_id:
                raise ValueError("Assessment belongs to a different building or apartment.")
            if assessment.currency != payment_currency:
                raise ValueError("Assessment currency does not match payment currency.")
            if payment.lease_payer_id is not None and assessment.lease_payer_id != payment.lease_payer_id:
                raise ValueError("Assessment belongs to a different tenant.")
            if payment.unit_owner_id is not None and assessment.unit_owner_id != payment.unit_owner_id:
                raise ValueError("Assessment belongs to a different unit owner.")
        elif alloc.target_type == "specific_bill":
            if alloc.expense_allocation_id is not None:
                ea = self._get_orm(
                    ExpenseAllocation, entity_id=alloc.expense_allocation_id, organization_id=payment.organization_id
                )
                if ea is None or ea.expense_bill_id != alloc.expense_bill_id or ea.collection_mode != "standalone":
                    raise ValueError("Expense allocation not found or not standalone.")
                if ea.building_id != payment.building_id or ea.apartment_id != payment.apartment_id:
                    raise ValueError("Expense allocation belongs to a different building or apartment.")
                if ea.currency != payment_currency:
                    raise ValueError("Expense allocation currency does not match payment currency.")
                if payment.lease_payer_id is not None and ea.lease_payer_id != payment.lease_payer_id:
                    raise ValueError("Expense allocation belongs to a different tenant.")
                if payment.unit_owner_id is not None and ea.unit_owner_id != payment.unit_owner_id:
                    raise ValueError("Expense allocation belongs to a different unit owner.")
            else:
                bill = self._get_orm(
                    ExpenseBill, entity_id=alloc.expense_bill_id, organization_id=payment.organization_id
                )
                if bill is None or bill.collection_mode != "standalone":
                    raise ValueError("Expense bill not found or not standalone.")
                if bill.building_id != payment.building_id or (
                    bill.apartment_id is not None and bill.apartment_id != payment.apartment_id
                ):
                    raise ValueError("Expense bill belongs to a different building or apartment.")
                bill_currency = bill.currency_original if bill.amount_original is not None else bill.base_currency
                if bill_currency != payment_currency:
                    raise ValueError("Expense bill currency does not match payment currency.")
        elif alloc.target_type == "rent":
            row = self.session.execute(
                select(RentChargePayer, RentCharge.currency, RentCharge.lease_id, Lease.apartment_id, Apartment.building_id)
                .join(RentCharge, RentChargePayer.rent_charge_id == RentCharge.id)
                .join(Lease, RentCharge.lease_id == Lease.id)
                .join(Apartment, Lease.apartment_id == Apartment.id)
                .where(
                    RentChargePayer.id == alloc.rent_charge_payer_id,
                    RentChargePayer.organization_id == payment.organization_id,
                    RentCharge.organization_id == payment.organization_id,
                )
            ).first()
            if row is None:
                raise ValueError("Rent charge payer share not found in organization.")
            rcp, rc_currency, rc_lease_id, apt_id, b_id = row
            if b_id != payment.building_id or apt_id != payment.apartment_id:
                raise ValueError("Rent charge belongs to a different building or apartment.")
            if rc_currency != payment_currency:
                raise ValueError("Rent charge currency does not match payment currency.")
            if payment.lease_id is not None and rc_lease_id != payment.lease_id:
                raise ValueError("Rent charge belongs to a different lease.")
            if payment.lease_payer_id is not None and rcp.payer_id != payment.lease_payer_id:
                raise ValueError("Rent charge belongs to a different tenant.")
        elif alloc.target_type == "advance_request_payer":
            ac = self._get_orm(
                AdvanceCommitment, entity_id=alloc.advance_commitment_id, organization_id=payment.organization_id
            )
            if ac is None:
                raise ValueError("Advance commitment not found in organization.")
            self._lock_row(AdvanceRequest, ac.advance_request_id, organization_id=payment.organization_id)
            if ac.building_id != payment.building_id or ac.apartment_id != payment.apartment_id:
                raise ValueError("Advance commitment belongs to a different building or apartment.")
            if ac.currency != payment_currency:
                raise ValueError("Advance commitment currency does not match payment currency.")
            if payment.lease_payer_id is not None and ac.lease_payer_id != payment.lease_payer_id:
                raise ValueError("Advance commitment belongs to a different tenant.")
            if payment.unit_owner_id is not None and ac.unit_owner_id != payment.unit_owner_id:
                raise ValueError("Advance commitment belongs to a different unit owner.")

    def record_payment(
        self,
        record: PaymentRecord,
        allocations: Sequence[PaymentAllocationRecord] = (),
    ) -> tuple[PaymentRecord, list[PaymentAllocationRecord]]:
        payment_currency, payment_amount = self._validate_payment_scope(record)
        if allocations:
            domains = {a.payment_domain for a in allocations}
            if len(domains) > 1 and record.payment_domain != "combined":
                raise ValueError("Cross-domain allocations require payment_domain='combined'.")
            total_allocated = sum((a.allocated_amount for a in allocations), _ZERO)
            if total_allocated > payment_amount:
                raise ValueError("Total allocated amount exceeds payment amount.")
            for alloc in allocations:
                self._validate_payment_allocation_target(record, payment_currency, alloc)

        payment = self._create_entity(
            Payment,
            record,
            PAYMENT_FIELDS,
            to_payment_record,
            extra_kwargs=payment_actual_payer_kwargs(record),
        )
        assert payment.id is not None
        saved_allocs: list[PaymentAllocationRecord] = []
        for alloc in allocations:
            kwargs = extract_fields(alloc, PAYMENT_ALLOCATION_FIELDS)
            kwargs["payment_id"] = payment.id
            kwargs["public_uuid"] = alloc.public_uuid
            kwargs["organization_id"] = payment.organization_id
            orm_alloc = PaymentAllocation(**kwargs)
            self.session.add(orm_alloc)
            self.session.flush()
            saved_allocs.append(to_payment_allocation_record(orm_alloc))
        return payment, saved_allocs

    def get_payment_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> PaymentRecord | None:
        return self._get_record(
            Payment, to_payment_record, public_uuid=public_uuid, organization_id=organization_id
        )

    def list_payments_for_relationship(
        self,
        *,
        organization_id: int,
        relationship: FinancialRelationshipKey,
        verification_status: str | None = None,
    ) -> list[PaymentRecord]:
        _require_org_match(organization_id, relationship)
        criteria = _relationship_criteria(
            Payment, relationship, include_silo=False, include_role=False
        )
        # Filter on effective receipt currency (currency_original when amount_original is set).
        criteria.append(
            case(
                (Payment.amount_original.is_not(None), Payment.currency_original),
                else_=Payment.base_currency,
            )
            == relationship.currency
        )
        if verification_status is not None:
            criteria.append(Payment.verification_status == verification_status)
        return self._list_records(
            Payment,
            to_payment_record,
            *criteria,
            organization_id=organization_id,
            order_by=(Payment.payment_date, Payment.id),
        )

    # --- Credit Sources & Entries ---

    def lock_credit_source(
        self,
        credit_source_id: int,
        *,
        organization_id: int,
    ) -> CreditSourceRecord | None:
        if not self._lock_row(CreditSource, credit_source_id, organization_id=organization_id):
            return None
        orm = self._get_fresh_orm(CreditSource, credit_source_id, organization_id=organization_id)
        return None if orm is None else _to_credit_source_record(orm)

    def create_credit_source(self, record: CreditSourceRecord) -> CreditSourceRecord:
        rel = record.relationship
        if record.payment_id is not None:
            pmt = self._get_orm(Payment, entity_id=record.payment_id, organization_id=record.organization_id)
            if pmt is None:
                raise ValueError("Source payment not found in organization.")
            if pmt.verification_status != "verified":
                raise ValueError("Only verified payments can create credit sources.")
            pmt_currency = pmt.currency_original if pmt.amount_original is not None else pmt.base_currency
            if pmt_currency != record.currency:
                raise ValueError("Source payment currency does not match credit currency.")
            _check_party_match(
                label="Source payment",
                expected_building_id=rel.building_id,
                expected_apartment_id=rel.apartment_id,
                expected_responsibility=rel.payer_responsibility,
                expected_lease_id=rel.lease_id,
                expected_lease_payer_id=rel.lease_payer_id,
                expected_unit_owner_id=rel.unit_owner_id,
                actual_building_id=pmt.building_id,
                actual_apartment_id=pmt.apartment_id,
                actual_responsibility=("owner" if pmt.payer_type == "owner" else "tenant"),
                actual_lease_id=pmt.lease_id,
                actual_lease_payer_id=pmt.lease_payer_id,
                actual_unit_owner_id=pmt.unit_owner_id,
            )
            if (
                pmt.beneficiary_type != rel.beneficiary_type
                or pmt.beneficiary_unit_owner_id
                != (None if rel.beneficiary_type == "building" else rel.beneficiary_id)
            ):
                raise ValueError("Source payment beneficiary does not match credit relationship.")
        if record.expense_bill_id is not None:
            bill = self._get_orm(ExpenseBill, entity_id=record.expense_bill_id, organization_id=record.organization_id)
            if bill is None or bill.building_id != rel.building_id:
                raise ValueError("Source expense bill is outside the building or organization.")
            if bill.apartment_id is not None and bill.apartment_id != rel.apartment_id:
                raise ValueError("Source expense bill belongs to a different apartment.")
            bill_currency = bill.currency_original if bill.amount_original is not None else bill.base_currency
            if bill_currency != record.currency:
                raise ValueError("Source expense bill currency does not match credit currency.")
        if record.advance_settlement_id is not None:
            st = self._get_orm(
                AdvanceSettlement, entity_id=record.advance_settlement_id, organization_id=record.organization_id
            )
            if st is None or st.building_id != rel.building_id or st.currency != record.currency:
                raise ValueError("Advance settlement does not match credit building or currency.")
        if record.reverses_source_id is not None:
            orig = self.lock_credit_source(record.reverses_source_id, organization_id=record.organization_id)
            if orig is None:
                raise ValueError("Original credit source not found in organization.")
            if orig.relationship != rel or orig.currency != record.currency:
                raise ValueError("Reversal credit source must match original relationship and currency.")
            if record.original_amount > orig.original_amount:
                raise ValueError("Reversal amount cannot exceed original credit source amount.")

        orm = CreditSource(
            public_uuid=record.public_uuid,
            organization_id=record.organization_id,
            source_type=record.source_type,
            original_amount=record.original_amount,
            currency=record.currency,
            effective_date=record.effective_date,
            is_restricted=record.is_restricted,
            payment_id=record.payment_id,
            expense_bill_id=record.expense_bill_id,
            advance_settlement_id=record.advance_settlement_id,
            reverses_source_id=record.reverses_source_id,
            recorded_by_user_id=record.recorded_by_user_id,
            idempotency_key=record.idempotency_key,
            notes=record.notes,
            **_relationship_orm_kwargs(rel),
        )
        self.session.add(orm)
        self.session.flush()
        return _to_credit_source_record(orm)

    def get_credit_source_by_id(
        self,
        credit_source_id: int,
        *,
        organization_id: int,
    ) -> CreditSourceRecord | None:
        return self._get_record(
            CreditSource, _to_credit_source_record, entity_id=credit_source_id, organization_id=organization_id
        )

    def get_credit_source_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> CreditSourceRecord | None:
        return self._get_record(
            CreditSource, _to_credit_source_record, public_uuid=public_uuid, organization_id=organization_id
        )

    def list_credit_sources(
        self,
        *,
        organization_id: int,
        relationship: FinancialRelationshipKey | None = None,
        currency: str | None = None,
        include_restricted: bool = False,
    ) -> list[CreditSourceRecord]:
        _require_org_match(organization_id, relationship)
        criteria: list[Any] = []
        if relationship is not None:
            criteria.extend(_relationship_criteria(CreditSource, relationship))
        if currency is not None:
            criteria.append(CreditSource.currency == currency.strip().upper())
        if not include_restricted:
            criteria.append(CreditSource.is_restricted.is_(False))
        return self._list_records(
            CreditSource,
            _to_credit_source_record,
            *criteria,
            organization_id=organization_id,
            order_by=(CreditSource.effective_date, CreditSource.id),
        )

    def _resolve_credit_target(
        self,
        source: CreditSourceRecord,
        target: ReceivableTargetRef,
        *,
        allow_inter_silo: bool,
    ) -> tuple[str, int, int | None, dict[str, int | None]]:
        rel = source.relationship
        if target.currency != source.currency:
            raise ValueError("Target currency does not match credit source currency.")
        fk_kwargs: dict[str, int | None] = {
            "common_charge_assessment_id": None,
            "expense_allocation_id": None,
            "rent_charge_payer_id": None,
            "advance_commitment_id": None,
        }
        if target.target_type == "common_charge_assessment":
            row = self.session.execute(
                select(CommonChargeAssessment, CommonChargeStatement.building_id)
                .join(CommonChargeStatement, CommonChargeAssessment.statement_id == CommonChargeStatement.id)
                .where(
                    CommonChargeAssessment.id == target.target_id,
                    CommonChargeAssessment.organization_id == source.organization_id,
                    CommonChargeStatement.organization_id == source.organization_id,
                )
            ).first()
            if row is None:
                raise ValueError("Common charge assessment not found in organization.")
            assessment, b_id = row
            if assessment.currency != source.currency:
                raise ValueError("Assessment currency does not match credit source currency.")
            _check_party_match(
                label="Assessment",
                expected_building_id=rel.building_id,
                expected_apartment_id=rel.apartment_id,
                expected_responsibility=rel.payer_responsibility,
                expected_lease_id=rel.lease_id,
                expected_lease_payer_id=rel.lease_payer_id,
                expected_unit_owner_id=rel.unit_owner_id,
                actual_building_id=b_id,
                actual_apartment_id=assessment.apartment_id,
                actual_responsibility=assessment.payer_responsibility,
                actual_lease_id=assessment.lease_id,
                actual_lease_payer_id=assessment.lease_payer_id,
                actual_unit_owner_id=assessment.unit_owner_id,
            )
            target_silo, target_btype, target_bowner = "building", "building", None
            fk_kwargs["common_charge_assessment_id"] = assessment.id
        elif target.target_type == "expense_allocation":
            ea = self._get_orm(
                ExpenseAllocation, entity_id=target.target_id, organization_id=source.organization_id
            )
            if ea is None or ea.collection_mode != "standalone":
                raise ValueError("Expense allocation not found or not standalone.")
            if ea.currency != source.currency:
                raise ValueError("Expense allocation currency does not match credit source currency.")
            _check_party_match(
                label="Expense allocation",
                expected_building_id=rel.building_id,
                expected_apartment_id=rel.apartment_id,
                expected_responsibility=rel.payer_responsibility,
                expected_lease_id=rel.lease_id,
                expected_lease_payer_id=rel.lease_payer_id,
                expected_unit_owner_id=rel.unit_owner_id,
                actual_building_id=ea.building_id,
                actual_apartment_id=ea.apartment_id,
                actual_responsibility=ea.payer_responsibility,
                actual_lease_id=ea.lease_id,
                actual_lease_payer_id=ea.lease_payer_id,
                actual_unit_owner_id=ea.unit_owner_id,
            )
            target_silo = "building" if ea.beneficiary_type == "building" else "ownership"
            target_btype, target_bowner = ea.beneficiary_type, ea.beneficiary_unit_owner_id
            fk_kwargs["expense_allocation_id"] = ea.id
        elif target.target_type == "rent_charge_payer":
            row = self.session.execute(
                select(RentChargePayer, RentCharge.currency, RentCharge.lease_id, RentCharge.id, Lease.apartment_id, Apartment.building_id)
                .join(RentCharge, RentChargePayer.rent_charge_id == RentCharge.id)
                .join(Lease, RentCharge.lease_id == Lease.id)
                .join(Apartment, Lease.apartment_id == Apartment.id)
                .where(
                    RentChargePayer.id == target.target_id,
                    RentChargePayer.organization_id == source.organization_id,
                    RentCharge.organization_id == source.organization_id,
                )
            ).first()
            if row is None:
                raise ValueError("Rent charge payer share not found in organization.")
            rcp, rc_currency, rc_lease_id, rc_id, apt_id, b_id = row
            if rc_currency != source.currency:
                raise ValueError("Rent charge currency does not match credit source currency.")
            _check_party_match(
                label="Rent charge",
                expected_building_id=rel.building_id,
                expected_apartment_id=rel.apartment_id,
                expected_responsibility=rel.payer_responsibility,
                expected_lease_id=rel.lease_id,
                expected_lease_payer_id=rel.lease_payer_id,
                expected_unit_owner_id=rel.unit_owner_id,
                actual_building_id=b_id,
                actual_apartment_id=apt_id,
                actual_responsibility="tenant",
                actual_lease_id=rc_lease_id,
                actual_lease_payer_id=rcp.payer_id,
                actual_unit_owner_id=None,
            )
            target_silo = "ownership"
            if not allow_inter_silo and rel.beneficiary_type == "unit_owner":
                has_right = self.session.scalar(
                    select(RentChargeBeneficiary.id).where(
                        RentChargeBeneficiary.organization_id == source.organization_id,
                        RentChargeBeneficiary.rent_charge_id == rc_id,
                        RentChargeBeneficiary.beneficiary_id == rel.beneficiary_id,
                    )
                )
                if has_right is None:
                    raise ValueError("Credit beneficiary does not hold rights on rent charge.")
                target_btype, target_bowner = "unit_owner", rel.beneficiary_id
            else:
                target_btype, target_bowner = "unit_owner", None
            fk_kwargs["rent_charge_payer_id"] = rcp.id
        else:
            ac = self._get_orm(
                AdvanceCommitment, entity_id=target.target_id, organization_id=source.organization_id
            )
            if ac is None:
                raise ValueError("Advance commitment not found in organization.")
            if ac.currency != source.currency:
                raise ValueError("Advance commitment currency does not match credit source currency.")
            _check_party_match(
                label="Advance commitment",
                expected_building_id=rel.building_id,
                expected_apartment_id=rel.apartment_id,
                expected_responsibility=rel.payer_responsibility,
                expected_lease_id=rel.lease_id,
                expected_lease_payer_id=rel.lease_payer_id,
                expected_unit_owner_id=rel.unit_owner_id,
                actual_building_id=ac.building_id,
                actual_apartment_id=ac.apartment_id,
                actual_responsibility=ac.payer_responsibility,
                actual_lease_id=ac.lease_id,
                actual_lease_payer_id=ac.lease_payer_id,
                actual_unit_owner_id=ac.unit_owner_id,
            )
            target_silo, target_btype, target_bowner = ac.silo, ac.beneficiary_type, ac.beneficiary_unit_owner_id
            fk_kwargs["advance_commitment_id"] = ac.id

        if not allow_inter_silo:
            expected_bowner = None if rel.beneficiary_type == "building" else rel.beneficiary_id
            if target_silo != rel.silo or target_btype != rel.beneficiary_type or target_bowner != expected_bowner:
                raise ValueError("Cross-silo or cross-beneficiary credit application requires inter-silo settlement.")
        return target_silo, target.target_id, target_bowner, fk_kwargs

    def _to_credit_entry_record(self, orm: CreditEntry) -> CreditEntryRecord:
        target: ReceivableTargetRef | None = None
        if orm.target_type is not None:
            model_and_id: dict[str, tuple[type[Any], int | None]] = {
                "common_charge_assessment": (CommonChargeAssessment, orm.common_charge_assessment_id),
                "expense_allocation": (ExpenseAllocation, orm.expense_allocation_id),
                "rent_charge_payer": (RentChargePayer, orm.rent_charge_payer_id),
                "advance_request_payer": (AdvanceCommitment, orm.advance_commitment_id),
            }
            target_model, target_id = model_and_id[orm.target_type]
            assert target_id is not None
            target_uuid = self.session.scalar(
                select(target_model.public_uuid).where(
                    target_model.organization_id == orm.organization_id,
                    target_model.id == target_id,
                )
            )
            if target_uuid is not None:
                target = ReceivableTargetRef(
                    target_type=orm.target_type,
                    target_id=target_id,
                    target_uuid=target_uuid,
                    currency=orm.currency,
                )
        return CreditEntryRecord(
            id=orm.id,
            public_uuid=orm.public_uuid,
            organization_id=orm.organization_id,
            credit_source_id=orm.credit_source_id,
            entry_type=orm.entry_type,
            amount=orm.amount,
            currency=orm.currency,
            effective_date=orm.effective_date,
            target=target,
            reverses_entry_id=orm.reverses_entry_id,
            counterpart_ref=orm.counterpart_group_uuid,
            recorded_by_user_id=orm.recorded_by_user_id,
            idempotency_key=orm.idempotency_key,
            notes=orm.notes,
            created_at=orm.created_at,
        )

    def create_credit_entry(
        self,
        record: CreditEntryRecord,
        *,
        allow_inter_silo: bool = False,
        allow_restricted: bool = False,
    ) -> CreditEntryRecord:
        source = self.lock_credit_source(record.credit_source_id, organization_id=record.organization_id)
        if source is None:
            raise ValueError("Credit source not found in organization.")
        if source.reverses_source_id is not None:
            raise ValueError("Cannot post entries against a reversal credit source.")
        if source.currency != record.currency:
            raise ValueError("Credit entry currency does not match credit source currency.")

        fk_kwargs: dict[str, int | None] = {
            "common_charge_assessment_id": None,
            "expense_allocation_id": None,
            "rent_charge_payer_id": None,
            "advance_commitment_id": None,
        }
        if record.entry_type == "application":
            if source.is_restricted and not allow_restricted:
                raise ValueError("Restricted credit source cannot be applied without explicit opt-in.")
            assert record.target is not None
            _, _, _, fk_kwargs = self._resolve_credit_target(
                source, record.target, allow_inter_silo=allow_inter_silo
            )
            available = self.get_credit_source_available_balance(
                record.credit_source_id, organization_id=record.organization_id
            )
            if record.amount > available:
                raise ValueError("Insufficient available credit balance.")
        elif record.entry_type == "refund":
            if source.is_restricted and not allow_restricted:
                raise ValueError("Restricted credit source cannot be refunded without explicit opt-in.")
            available = self.get_credit_source_available_balance(
                record.credit_source_id, organization_id=record.organization_id
            )
            if record.amount > available:
                raise ValueError("Insufficient available credit balance.")
        else:
            orig = self._get_orm(
                CreditEntry, entity_id=record.reverses_entry_id, organization_id=record.organization_id
            )
            if orig is None or orig.credit_source_id != record.credit_source_id:
                raise ValueError("Original credit entry not found for this credit source.")
            if orig.entry_type == "reversal":
                raise ValueError("Cannot reverse a reversal credit entry.")
            if orig.currency != record.currency:
                raise ValueError("Reversal currency must match original credit entry.")
            if record.amount > orig.amount:
                raise ValueError("Reversal amount cannot exceed original credit entry amount.")

        orm = CreditEntry(
            public_uuid=record.public_uuid,
            organization_id=record.organization_id,
            credit_source_id=record.credit_source_id,
            entry_type=record.entry_type,
            amount=record.amount,
            currency=record.currency,
            effective_date=record.effective_date,
            target_type=(record.target.target_type if record.target is not None else None),
            reverses_entry_id=record.reverses_entry_id,
            counterpart_group_uuid=record.counterpart_ref,
            recorded_by_user_id=record.recorded_by_user_id,
            idempotency_key=record.idempotency_key,
            notes=record.notes,
            **fk_kwargs,
        )
        self.session.add(orm)
        self.session.flush()
        return self._to_credit_entry_record(orm)

    def list_credit_entries(
        self,
        *,
        organization_id: int,
        credit_source_id: int | None = None,
        credit_source_ids: Sequence[int] | None = None,
    ) -> list[CreditEntryRecord]:
        criteria: list[Any] = []
        if credit_source_id is not None:
            criteria.append(CreditEntry.credit_source_id == credit_source_id)
        if credit_source_ids is not None:
            unique_ids = tuple(dict.fromkeys(credit_source_ids))
            if not unique_ids:
                return []
            criteria.append(CreditEntry.credit_source_id.in_(unique_ids))
        return self._list_records(
            CreditEntry,
            self._to_credit_entry_record,
            *criteria,
            organization_id=organization_id,
            order_by=(CreditEntry.effective_date, CreditEntry.id),
        )

    def _compute_available_for_sources(
        self,
        organization_id: int,
        sources: Sequence[CreditSource],
    ) -> Decimal:
        """Aggregate available balance exclusively over pre-filtered CreditSource rows."""
        if not sources:
            return _ZERO
        source_ids = [s.id for s in sources]
        # Exclude sources linked to pending or rejected payments.
        linked_payment_ids = [s.payment_id for s in sources if s.payment_id is not None]
        verified_payment_ids: set[int] = set()
        if linked_payment_ids:
            verified_payment_ids = set(
                self.session.scalars(
                    select(Payment.id).where(
                        Payment.organization_id == organization_id,
                        Payment.id.in_(linked_payment_ids),
                        Payment.verification_status == "verified",
                    )
                )
            )
        eligible = [
            s
            for s in sources
            if s.reverses_source_id is None
            and (s.payment_id is None or s.payment_id in verified_payment_ids)
        ]
        if not eligible:
            return _ZERO
        eligible_ids = [s.id for s in eligible]
        # Subtract reversal sources and ledger_reversals targeting these sources.
        rev_by_source: dict[int, Decimal] = {}
        for rev_src_id, rev_amt in self.session.execute(
            select(CreditSource.reverses_source_id, CreditSource.original_amount).where(
                CreditSource.organization_id == organization_id,
                CreditSource.reverses_source_id.in_(eligible_ids),
            )
        ):
            rev_by_source[rev_src_id] = rev_by_source.get(rev_src_id, _ZERO) + rev_amt
        for ent_id, rev_amt in self.session.execute(
            select(LedgerReversal.original_entity_id, LedgerReversal.amount).where(
                LedgerReversal.organization_id == organization_id,
                LedgerReversal.original_entity_type == "credit_source",
                LedgerReversal.original_entity_id.in_(eligible_ids),
            )
        ):
            rev_by_source[ent_id] = rev_by_source.get(ent_id, _ZERO) + rev_amt
        # Aggregate entries strictly for the eligible source IDs and matching currency.
        entry_delta_by_source: dict[int, Decimal] = {}
        source_currency = {s.id: s.currency for s in eligible}
        for src_id, e_type, e_amt, e_curr in self.session.execute(
            select(
                CreditEntry.credit_source_id,
                CreditEntry.entry_type,
                CreditEntry.amount,
                CreditEntry.currency,
            ).where(
                CreditEntry.organization_id == organization_id,
                CreditEntry.credit_source_id.in_(eligible_ids),
            )
        ):
            if e_curr != source_currency[src_id]:
                continue
            signed = -e_amt if e_type == "reversal" else e_amt
            entry_delta_by_source[src_id] = entry_delta_by_source.get(src_id, _ZERO) + signed

        total = _ZERO
        for s in eligible:
            remaining = (
                s.original_amount
                - rev_by_source.get(s.id, _ZERO)
                - entry_delta_by_source.get(s.id, _ZERO)
            )
            if remaining > _ZERO:
                total += remaining
        return total.quantize(_MONEY_Q)

    def get_credit_source_available_balance(
        self,
        credit_source_id: int,
        *,
        organization_id: int,
    ) -> Decimal:
        source = self._get_fresh_orm(CreditSource, credit_source_id, organization_id=organization_id)
        if source is None:
            return _ZERO
        return self._compute_available_for_sources(organization_id, (source,))

    def get_available_credit_balance(
        self,
        *,
        organization_id: int,
        relationship: FinancialRelationshipKey,
        include_restricted: bool = False,
    ) -> Decimal:
        _require_org_match(organization_id, relationship)
        criteria = _relationship_criteria(CreditSource, relationship)
        criteria.append(CreditSource.reverses_source_id.is_(None))
        if not include_restricted:
            criteria.append(CreditSource.is_restricted.is_(False))
        sources = list(self.session.scalars(select(CreditSource).where(*criteria)).all())
        return self._compute_available_for_sources(organization_id, sources)

    # --- Inter-Silo Settlements ---

    def create_inter_silo_settlement(
        self,
        record: InterSiloSettlementRecord,
    ) -> InterSiloSettlementRecord:
        entry = self._get_orm(CreditEntry, entity_id=record.credit_entry_id, organization_id=record.organization_id)
        if entry is None or entry.entry_type != "application":
            raise ValueError("Inter-silo settlement requires an application credit entry in organization.")
        source = self.lock_credit_source(entry.credit_source_id, organization_id=record.organization_id)
        assert source is not None
        if entry.currency != record.currency or entry.amount != record.amount:
            raise ValueError("Inter-silo settlement amount and currency must match credit entry.")
        rel = source.relationship
        _check_party_match(
            label="Inter-silo settlement",
            expected_building_id=rel.building_id,
            expected_apartment_id=rel.apartment_id,
            expected_responsibility=rel.payer_responsibility,
            expected_lease_id=rel.lease_id,
            expected_lease_payer_id=rel.lease_payer_id,
            expected_unit_owner_id=rel.unit_owner_id,
            actual_building_id=record.building_id,
            actual_apartment_id=record.apartment_id,
            actual_responsibility=record.payer_responsibility,
            actual_lease_id=record.lease_id,
            actual_lease_payer_id=record.lease_payer_id,
            actual_unit_owner_id=record.unit_owner_id,
        )
        expected_from_owner = None if rel.beneficiary_type == "building" else rel.beneficiary_id
        if (
            record.from_silo != rel.silo
            or record.from_beneficiary_type != rel.beneficiary_type
            or record.from_beneficiary_unit_owner_id != expected_from_owner
        ):
            raise ValueError("Inter-silo settlement origin must match credit source silo and beneficiary.")
        return self._create_entity(
            InterSiloSettlement, record, _INTER_SILO_FIELDS, _to_inter_silo_record
        )

    def get_inter_silo_settlement_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> InterSiloSettlementRecord | None:
        return self._get_record(
            InterSiloSettlement, _to_inter_silo_record, public_uuid=public_uuid, organization_id=organization_id
        )

    def list_inter_silo_settlements(
        self,
        *,
        organization_id: int,
        relationship: FinancialRelationshipKey | None = None,
        counterpart_group_uuid: str | None = None,
        cash_status: str | None = None,
    ) -> list[InterSiloSettlementRecord]:
        _require_org_match(organization_id, relationship)
        criteria: list[Any] = []
        if relationship is not None:
            criteria.extend(
                _relationship_criteria(
                    InterSiloSettlement,
                    relationship,
                    include_silo=False,
                    include_role=False,
                    include_beneficiary=False,
                )
            )
        if counterpart_group_uuid is not None:
            criteria.append(InterSiloSettlement.counterpart_group_uuid == counterpart_group_uuid)
        if cash_status is not None:
            criteria.append(InterSiloSettlement.cash_status == cash_status)
        return self._list_records(
            InterSiloSettlement,
            _to_inter_silo_record,
            *criteria,
            organization_id=organization_id,
            order_by=(InterSiloSettlement.effective_date, InterSiloSettlement.id),
        )

    def update_inter_silo_cash_status(
        self,
        public_uuid: str,
        *,
        organization_id: int,
        cash_status: str,
        cash_settled_at: datetime | None = None,
        cash_settlement_reference: str | None = None,
        cash_settled_by_user_id: int | None = None,
    ) -> InterSiloSettlementRecord | None:
        orm = self._get_orm(InterSiloSettlement, public_uuid=public_uuid, organization_id=organization_id)
        if orm is None:
            return None
        if cash_status == "settled" and cash_settled_at is None:
            raise ValueError("cash_settled_at is required when cash_status='settled'.")
        orm.cash_status = cash_status
        orm.cash_settled_at = cash_settled_at if cash_status == "settled" else None
        orm.cash_settlement_reference = cash_settlement_reference
        orm.cash_settled_by_user_id = cash_settled_by_user_id
        self.session.flush()
        return _to_inter_silo_record(orm)

    # --- Advance Requests, Commitments & Settlements ---

    def lock_advance_request(
        self,
        advance_request_id: int,
        *,
        organization_id: int,
    ) -> AdvanceRequestRecord | None:
        if not self._lock_row(AdvanceRequest, advance_request_id, organization_id=organization_id):
            return None
        orm = self._get_fresh_orm(AdvanceRequest, advance_request_id, organization_id=organization_id)
        return None if orm is None else _to_advance_request_record(orm)

    def create_advance_request(self, record: AdvanceRequestRecord) -> AdvanceRequestRecord:
        if self._get_orm(Building, entity_id=record.building_id, organization_id=record.organization_id) is None:
            raise ValueError("Advance request building is outside the organization scope.")
        return self._create_entity(
            AdvanceRequest, record, _ADVANCE_REQUEST_FIELDS, _to_advance_request_record
        )

    def get_advance_request_by_id(
        self,
        advance_request_id: int,
        *,
        organization_id: int,
    ) -> AdvanceRequestRecord | None:
        return self._get_record(
            AdvanceRequest, _to_advance_request_record, entity_id=advance_request_id, organization_id=organization_id
        )

    def get_advance_request_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> AdvanceRequestRecord | None:
        return self._get_record(
            AdvanceRequest, _to_advance_request_record, public_uuid=public_uuid, organization_id=organization_id
        )

    def list_advance_requests(
        self,
        *,
        organization_id: int,
        building_id: int | None = None,
        status: str | None = None,
    ) -> list[AdvanceRequestRecord]:
        criteria: list[Any] = []
        if building_id is not None:
            criteria.append(AdvanceRequest.building_id == building_id)
        if status is not None:
            criteria.append(AdvanceRequest.status == status)
        return self._list_records(
            AdvanceRequest,
            _to_advance_request_record,
            *criteria,
            organization_id=organization_id,
            order_by=(AdvanceRequest.id,),
        )

    def delete_advance_request(self, public_uuid: str, *, organization_id: int) -> bool:
        return self._delete_by_uuid(AdvanceRequest, public_uuid, organization_id=organization_id)

    def update_advance_request(
        self,
        record: AdvanceRequestRecord,
        *,
        organization_id: int,
    ) -> AdvanceRequestRecord | None:
        orm = self._get_orm(
            AdvanceRequest, entity_id=record.id, public_uuid=record.public_uuid, organization_id=organization_id
        )
        if orm is None:
            return None
        self._lock_row(AdvanceRequest, orm.id, organization_id=organization_id)
        apply_fields(orm, record, _ADVANCE_REQUEST_FIELDS)
        self.session.flush()
        return _to_advance_request_record(orm)

    def upsert_advance_commitment(self, record: AdvanceCommitmentRecord) -> AdvanceCommitmentRecord:
        req = self.lock_advance_request(record.advance_request_id, organization_id=record.organization_id)
        if req is None:
            raise ValueError("Advance request not found in organization.")
        rel = record.relationship
        if rel.building_id != req.building_id or record.currency != req.currency:
            raise ValueError("Advance commitment must match advance request building and currency.")
        payer_filter = (
            AdvanceCommitment.lease_payer_id == rel.lease_payer_id
            if rel.payer_responsibility == "tenant"
            else AdvanceCommitment.unit_owner_id == rel.unit_owner_id
        )
        existing = self.session.scalar(
            select(AdvanceCommitment).where(
                AdvanceCommitment.organization_id == record.organization_id,
                AdvanceCommitment.advance_request_id == record.advance_request_id,
                payer_filter,
            )
        )
        if existing is not None:
            existing.requested_amount = record.requested_amount
            existing.collected_amount = record.collected_amount
            existing.actual_share_amount = record.actual_share_amount
            existing.settled_credit_source_id = record.settled_credit_source_id
            existing.settled_expense_allocation_id = record.settled_expense_allocation_id
            existing.notes = record.notes
            self.session.flush()
            return _to_advance_commitment_record(existing)
        orm = AdvanceCommitment(
            public_uuid=record.public_uuid,
            organization_id=record.organization_id,
            advance_request_id=record.advance_request_id,
            currency=record.currency,
            requested_amount=record.requested_amount,
            collected_amount=record.collected_amount,
            actual_share_amount=record.actual_share_amount,
            settled_credit_source_id=record.settled_credit_source_id,
            settled_expense_allocation_id=record.settled_expense_allocation_id,
            notes=record.notes,
            **_relationship_orm_kwargs(rel),
        )
        self.session.add(orm)
        self.session.flush()
        return _to_advance_commitment_record(orm)

    def get_advance_commitment_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> AdvanceCommitmentRecord | None:
        return self._get_record(
            AdvanceCommitment, _to_advance_commitment_record, public_uuid=public_uuid, organization_id=organization_id
        )

    def list_advance_commitments(
        self,
        *,
        organization_id: int,
        advance_request_id: int,
        relationship: FinancialRelationshipKey | None = None,
    ) -> list[AdvanceCommitmentRecord]:
        _require_org_match(organization_id, relationship)
        criteria: list[Any] = [AdvanceCommitment.advance_request_id == advance_request_id]
        if relationship is not None:
            criteria.extend(_relationship_criteria(AdvanceCommitment, relationship))
        return self._list_records(
            AdvanceCommitment,
            _to_advance_commitment_record,
            *criteria,
            organization_id=organization_id,
            order_by=(AdvanceCommitment.apartment_id, AdvanceCommitment.id),
        )

    def create_advance_settlement(self, record: AdvanceSettlementRecord) -> AdvanceSettlementRecord:
        req = self.lock_advance_request(record.advance_request_id, organization_id=record.organization_id)
        if req is None:
            raise ValueError("Advance request not found in organization.")
        if req.building_id != record.building_id or req.currency != record.currency:
            raise ValueError("Advance settlement must match advance request building and currency.")
        if record.expense_bill_id is not None:
            bill = self._get_orm(ExpenseBill, entity_id=record.expense_bill_id, organization_id=record.organization_id)
            if bill is None or bill.building_id != record.building_id:
                raise ValueError("Settlement expense bill is outside the building or organization.")
        if record.oil_purchase_id is not None:
            oil = self._get_orm(OilPurchase, entity_id=record.oil_purchase_id, organization_id=record.organization_id)
            if oil is None or oil.building_id != record.building_id:
                raise ValueError("Settlement oil purchase is outside the building or organization.")
        return self._create_entity(
            AdvanceSettlement, record, _ADVANCE_SETTLEMENT_FIELDS, _to_advance_settlement_record
        )

    def get_advance_settlement_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> AdvanceSettlementRecord | None:
        return self._get_record(
            AdvanceSettlement, _to_advance_settlement_record, public_uuid=public_uuid, organization_id=organization_id
        )

    def list_advance_settlements(
        self,
        *,
        organization_id: int,
        building_id: int | None = None,
        advance_request_ids: Sequence[int] | None = None,
    ) -> list[AdvanceSettlementRecord]:
        criteria: list[Any] = []
        if building_id is not None:
            criteria.append(AdvanceSettlement.building_id == building_id)
        if advance_request_ids is not None:
            unique_ids = tuple(dict.fromkeys(advance_request_ids))
            if not unique_ids:
                return []
            criteria.append(AdvanceSettlement.advance_request_id.in_(unique_ids))
        return self._list_records(
            AdvanceSettlement,
            _to_advance_settlement_record,
            *criteria,
            organization_id=organization_id,
            order_by=(AdvanceSettlement.settled_at, AdvanceSettlement.id),
        )

    # --- Reversals ---

    def _validate_reversal_target(self, record: ReversalEntryRecord) -> None:
        model = _REVERSAL_MODELS[record.original_entity_type]
        orm = self._get_orm(model, entity_id=record.original_entity_id, organization_id=record.organization_id)
        if orm is None or orm.public_uuid != record.original_entity_uuid:
            raise ValueError("Reversal target entity not found in organization.")
        if record.original_entity_type in ("payment", "expense_bill"):
            entity_currency = (
                orm.currency_original if orm.amount_original is not None else orm.base_currency
            )
        elif record.original_entity_type == "payment_allocation":
            parent = self._get_orm(Payment, entity_id=orm.payment_id, organization_id=record.organization_id)
            assert parent is not None
            entity_currency = (
                parent.currency_original if parent.amount_original is not None else parent.base_currency
            )
        else:
            entity_currency = orm.currency
        if entity_currency != record.currency:
            raise ValueError("Reversal currency does not match target entity currency.")
        if record.relationship is not None:
            rel = record.relationship
            if hasattr(orm, "building_id") and orm.building_id != rel.building_id:
                raise ValueError("Reversal relationship building does not match target entity.")
            if hasattr(orm, "apartment_id") and orm.apartment_id is not None and orm.apartment_id != rel.apartment_id:
                raise ValueError("Reversal relationship apartment does not match target entity.")
            if hasattr(orm, "lease_payer_id") and orm.lease_payer_id is not None and orm.lease_payer_id != rel.lease_payer_id:
                raise ValueError("Reversal relationship lease payer does not match target entity.")
            if hasattr(orm, "unit_owner_id") and orm.unit_owner_id is not None and orm.unit_owner_id != rel.unit_owner_id:
                raise ValueError("Reversal relationship unit owner does not match target entity.")

    def create_reversal_entry(self, record: ReversalEntryRecord) -> ReversalEntryRecord:
        self._validate_reversal_target(record)
        rel = record.relationship
        orm = LedgerReversal(
            public_uuid=record.public_uuid,
            organization_id=record.organization_id,
            original_entity_type=record.original_entity_type,
            original_entity_id=record.original_entity_id,
            original_entity_uuid=record.original_entity_uuid,
            amount=record.amount,
            currency=record.currency,
            reason=record.reason,
            effective_at=record.effective_at,
            building_id=(rel.building_id if rel is not None else None),
            apartment_id=(rel.apartment_id if rel is not None else None),
            lease_id=(rel.lease_id if rel is not None else None),
            lease_payer_id=(rel.lease_payer_id if rel is not None else None),
            unit_owner_id=(rel.unit_owner_id if rel is not None else None),
            counterpart_group_uuid=record.counterpart_group_uuid,
            recorded_by_user_id=record.recorded_by_user_id,
            idempotency_key=record.idempotency_key,
        )
        self.session.add(orm)
        self.session.flush()
        return _to_reversal_record(orm)

    def get_reversal_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> ReversalEntryRecord | None:
        return self._get_record(
            LedgerReversal, _to_reversal_record, public_uuid=public_uuid, organization_id=organization_id
        )

    def list_reversal_entries(
        self,
        *,
        organization_id: int,
        original_entity_type: str | None = None,
        original_entity_uuid: str | None = None,
        counterpart_group_uuid: str | None = None,
        relationship: FinancialRelationshipKey | None = None,
    ) -> list[ReversalEntryRecord]:
        _require_org_match(organization_id, relationship)
        criteria: list[Any] = []
        if original_entity_type is not None:
            criteria.append(LedgerReversal.original_entity_type == original_entity_type)
        if original_entity_uuid is not None:
            criteria.append(LedgerReversal.original_entity_uuid == original_entity_uuid)
        if counterpart_group_uuid is not None:
            criteria.append(LedgerReversal.counterpart_group_uuid == counterpart_group_uuid)
        if relationship is not None:
            criteria.extend(
                _relationship_criteria(
                    LedgerReversal,
                    relationship,
                    include_silo=False,
                    include_role=False,
                    include_beneficiary=False,
                )
            )
        return self._list_records(
            LedgerReversal,
            _to_reversal_record,
            *criteria,
            organization_id=organization_id,
            order_by=(LedgerReversal.effective_at, LedgerReversal.id),
        )
