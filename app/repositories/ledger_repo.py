"""SQLAlchemy 2.0 repository adapter implementing ``LedgerRepositoryPort``."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models.ledger import (
    CommonChargeAssessment,
    CommonChargeStatement,
    ExpenseBill,
    Payment,
    PaymentAllocation,
)
from app.db.types import MoneyDecimal
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.repositories._ledger_mappers import (
    COMMON_CHARGE_ASSESSMENT_FIELDS,
    EXPENSE_BILL_FIELDS,
    PAYMENT_ALLOCATION_FIELDS,
    PAYMENT_FIELDS,
    to_assessment_record,
    to_expense_bill_record,
    to_payment_allocation_record,
    to_payment_record,
    to_statement_record,
)
from app.repositories.base import BaseRepository

_ZERO = Decimal("0.0000")
_MONEY_QUANTIZER = Decimal("0.0001")
_MONEY_TYPE = MoneyDecimal(14, 4)


class SQLAlchemyLedgerRepository(BaseRepository[ExpenseBill]):
    """SQLAlchemy 2.0 adapter satisfying ``LedgerRepositoryPort`` with immutable domain outputs."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, ExpenseBill)

    # --- Common Charge Statements & Assessments ---

    def _query_statement_by_period(
        self,
        building_id: int,
        year: int,
        month: int,
        *,
        organization_id: int | None = None,
    ) -> CommonChargeStatement | None:
        stmt = self.select(CommonChargeStatement, organization_id=organization_id).where(
            CommonChargeStatement.building_id == building_id,
            CommonChargeStatement.year == year,
            CommonChargeStatement.month == month,
        )
        return self.session.scalar(stmt)

    def get_or_create_statement(
        self,
        building_id: int,
        year: int,
        month: int,
        *,
        organization_id: int | None = None,
        currency: str = "EUR",
        due_date: date | None = None,
    ) -> CommonChargeStatementRecord:
        existing = self._query_statement_by_period(
            building_id, year, month, organization_id=organization_id
        )
        if existing is not None:
            return to_statement_record(existing)

        orm = CommonChargeStatement(
            building_id=building_id,
            year=year,
            month=month,
            organization_id=organization_id,
            currency=currency,
            due_date=due_date,
        )
        try:
            with self.session.begin_nested():
                self.session.add(orm)
                self.session.flush()
        except IntegrityError:
            existing = self._query_statement_by_period(
                building_id, year, month, organization_id=organization_id
            )
            if existing is not None:
                return to_statement_record(existing)
            raise
        return to_statement_record(orm)

    def get_statement_by_period(
        self,
        building_id: int,
        year: int,
        month: int,
        *,
        organization_id: int | None = None,
    ) -> CommonChargeStatementRecord | None:
        orm = self._query_statement_by_period(
            building_id, year, month, organization_id=organization_id
        )
        return None if orm is None else to_statement_record(orm)

    def get_statement_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> CommonChargeStatementRecord | None:
        return self._get_record(
            CommonChargeStatement,
            to_statement_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )

    def list_statements_for_building(
        self,
        building_id: int,
        *,
        year: int | None = None,
        organization_id: int | None = None,
    ) -> list[CommonChargeStatementRecord]:
        criteria: list[Any] = [CommonChargeStatement.building_id == building_id]
        if year is not None:
            criteria.append(CommonChargeStatement.year == year)
        return self._list_records(
            CommonChargeStatement,
            to_statement_record,
            *criteria,
            organization_id=organization_id,
            order_by=(
                CommonChargeStatement.year,
                CommonChargeStatement.month,
                CommonChargeStatement.id,
            ),
        )

    def update_statement_status(
        self,
        public_uuid: str,
        status: str,
        *,
        total_amount: Decimal | None = None,
        issued_at: datetime | None = None,
        organization_id: int | None = None,
    ) -> CommonChargeStatementRecord | None:
        orm = self._get_orm(
            CommonChargeStatement,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )
        if orm is None:
            return None
        orm.status = status
        if total_amount is not None:
            orm.total_amount = total_amount
        if issued_at is not None:
            orm.issued_at = issued_at
        self.session.flush()
        return to_statement_record(orm)

    def create_assessment(
        self,
        record: CommonChargeAssessmentRecord,
    ) -> CommonChargeAssessmentRecord:
        return self._create_entity(
            CommonChargeAssessment,
            record,
            COMMON_CHARGE_ASSESSMENT_FIELDS,
            to_assessment_record,
        )

    def get_assessment_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> CommonChargeAssessmentRecord | None:
        return self._get_record(
            CommonChargeAssessment,
            to_assessment_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )

    def list_assessments_for_statement(
        self,
        statement_id: int,
        *,
        organization_id: int | None = None,
    ) -> list[CommonChargeAssessmentRecord]:
        return self._list_records(
            CommonChargeAssessment,
            to_assessment_record,
            CommonChargeAssessment.statement_id == statement_id,
            organization_id=organization_id,
            order_by=(CommonChargeAssessment.apartment_id, CommonChargeAssessment.id),
        )

    def delete_assessments_for_statement(
        self,
        statement_id: int,
        *,
        organization_id: int | None = None,
    ) -> int:
        stmt = self.select(CommonChargeAssessment, organization_id=organization_id).where(
            CommonChargeAssessment.statement_id == statement_id
        )
        rows = self.session.scalars(stmt).all()
        for row in rows:
            self.session.delete(row)
        self.session.flush()
        return len(rows)

    def list_assessments_for_payer(
        self,
        *,
        lease_payer_id: int | None = None,
        unit_owner_id: int | None = None,
        unpaid_only: bool = False,
        organization_id: int | None = None,
    ) -> list[CommonChargeAssessmentRecord]:
        if lease_payer_id is None and unit_owner_id is None:
            return []

        stmt = self.select(CommonChargeAssessment, organization_id=organization_id).join(
            CommonChargeStatement,
            CommonChargeAssessment.statement_id == CommonChargeStatement.id,
        )
        if lease_payer_id is not None:
            stmt = stmt.where(CommonChargeAssessment.lease_payer_id == lease_payer_id)
        if unit_owner_id is not None:
            stmt = stmt.where(CommonChargeAssessment.unit_owner_id == unit_owner_id)
        if unpaid_only:
            stmt = stmt.where(
                CommonChargeStatement.status != "void",
                CommonChargeAssessment.status.in_(("unpaid", "partially_paid")),
            )
        stmt = stmt.order_by(
            CommonChargeStatement.year,
            CommonChargeStatement.month,
            CommonChargeAssessment.id,
        )
        return [to_assessment_record(orm) for orm in self.session.scalars(stmt).all()]

    def update_assessment_settlement(
        self,
        public_uuid: str,
        *,
        amount_paid: Decimal,
        status: str,
        organization_id: int | None = None,
    ) -> CommonChargeAssessmentRecord | None:
        orm = self._get_orm(
            CommonChargeAssessment,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )
        if orm is None:
            return None
        orm.amount_paid = amount_paid
        orm.status = status
        self.session.flush()
        return to_assessment_record(orm)

    # --- Expense Bills (Monthly Sheet & Tracked specific_bill) ---

    def create_expense_bill(self, record: ExpenseBillRecord) -> ExpenseBillRecord:
        return self._create_entity(
            ExpenseBill,
            record,
            EXPENSE_BILL_FIELDS,
            to_expense_bill_record,
        )

    def get_expense_bill_by_id(
        self,
        bill_id: int,
        *,
        organization_id: int | None = None,
    ) -> ExpenseBillRecord | None:
        return self._get_record(
            ExpenseBill,
            to_expense_bill_record,
            entity_id=bill_id,
            organization_id=organization_id,
        )

    def get_expense_bill_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> ExpenseBillRecord | None:
        return self._get_record(
            ExpenseBill,
            to_expense_bill_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )

    def list_expense_bills(
        self,
        building_id: int,
        *,
        billing_year: int | None = None,
        billing_month: int | None = None,
        include_in_monthly_sheet: bool | None = None,
        track_settlement: bool | None = None,
        apartment_id: int | None = None,
        organization_id: int | None = None,
    ) -> list[ExpenseBillRecord]:
        criteria: list[Any] = [ExpenseBill.building_id == building_id]
        if billing_year is not None:
            criteria.append(ExpenseBill.billing_year == billing_year)
        if billing_month is not None:
            criteria.append(ExpenseBill.billing_month == billing_month)
        if include_in_monthly_sheet is not None:
            criteria.append(ExpenseBill.include_in_monthly_sheet.is_(include_in_monthly_sheet))
        if track_settlement is not None:
            criteria.append(ExpenseBill.track_settlement.is_(track_settlement))
        if apartment_id is not None:
            criteria.append(ExpenseBill.apartment_id == apartment_id)
        return self._list_records(
            ExpenseBill,
            to_expense_bill_record,
            *criteria,
            organization_id=organization_id,
            order_by=(ExpenseBill.billing_year, ExpenseBill.billing_month, ExpenseBill.id),
        )

    def list_future_expense_bills(
        self,
        building_id: int,
        *,
        as_of_date: date | None = None,
        organization_id: int | None = None,
    ) -> list[ExpenseBillRecord]:
        ref_date = date.today() if as_of_date is None else as_of_date
        future_criteria = or_(
            ExpenseBill.billing_year > ref_date.year,
            and_(
                ExpenseBill.billing_year == ref_date.year,
                ExpenseBill.billing_month > ref_date.month,
            ),
            and_(
                ExpenseBill.bill_date.is_not(None),
                ExpenseBill.bill_date > ref_date,
            ),
        )
        return self._list_records(
            ExpenseBill,
            to_expense_bill_record,
            ExpenseBill.building_id == building_id,
            future_criteria,
            organization_id=organization_id,
            order_by=(ExpenseBill.billing_year, ExpenseBill.billing_month, ExpenseBill.id),
        )

    def update_expense_bill(
        self,
        record: ExpenseBillRecord,
        *,
        organization_id: int | None = None,
    ) -> ExpenseBillRecord | None:
        return self._update_entity(
            ExpenseBill,
            record,
            EXPENSE_BILL_FIELDS,
            to_expense_bill_record,
            organization_id=organization_id,
        )

    def delete_expense_bill(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool:
        return self._delete_by_uuid(ExpenseBill, public_uuid, organization_id=organization_id)

    # --- Payments & Payment Allocations ---

    def create_payment(self, record: PaymentRecord) -> PaymentRecord:
        return self._create_entity(Payment, record, PAYMENT_FIELDS, to_payment_record)

    def get_payment_by_id(
        self,
        payment_id: int,
        *,
        organization_id: int | None = None,
    ) -> PaymentRecord | None:
        return self._get_record(
            Payment,
            to_payment_record,
            entity_id=payment_id,
            organization_id=organization_id,
        )

    def get_payment_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> PaymentRecord | None:
        return self._get_record(
            Payment,
            to_payment_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )

    def list_payments(
        self,
        building_id: int,
        *,
        apartment_id: int | None = None,
        lease_payer_id: int | None = None,
        unit_owner_id: int | None = None,
        verification_status: str | None = None,
        organization_id: int | None = None,
    ) -> list[PaymentRecord]:
        criteria: list[Any] = [Payment.building_id == building_id]
        if apartment_id is not None:
            criteria.append(Payment.apartment_id == apartment_id)
        if lease_payer_id is not None:
            criteria.append(Payment.lease_payer_id == lease_payer_id)
        if unit_owner_id is not None:
            criteria.append(Payment.unit_owner_id == unit_owner_id)
        if verification_status is not None:
            criteria.append(Payment.verification_status == verification_status)
        return self._list_records(
            Payment,
            to_payment_record,
            *criteria,
            organization_id=organization_id,
            order_by=(Payment.payment_date, Payment.id),
        )

    def update_payment_verification(
        self,
        public_uuid: str,
        verification_status: str,
        *,
        organization_id: int | None = None,
    ) -> PaymentRecord | None:
        orm = self._get_orm(
            Payment,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )
        if orm is None:
            return None
        orm.verification_status = verification_status
        self.session.flush()
        return to_payment_record(orm)

    def create_payment_allocation(
        self,
        record: PaymentAllocationRecord,
    ) -> PaymentAllocationRecord:
        return self._create_entity(
            PaymentAllocation,
            record,
            PAYMENT_ALLOCATION_FIELDS,
            to_payment_allocation_record,
        )

    def list_allocations_for_payment(
        self,
        payment_id: int,
        *,
        organization_id: int | None = None,
    ) -> list[PaymentAllocationRecord]:
        return self._list_records(
            PaymentAllocation,
            to_payment_allocation_record,
            PaymentAllocation.payment_id == payment_id,
            organization_id=organization_id,
            order_by=(PaymentAllocation.id,),
        )

    def list_allocations_for_target(
        self,
        *,
        common_charge_assessment_id: int | None = None,
        expense_bill_id: int | None = None,
        organization_id: int | None = None,
    ) -> list[PaymentAllocationRecord]:
        if common_charge_assessment_id is None and expense_bill_id is None:
            return []
        criteria: list[Any] = []
        if common_charge_assessment_id is not None:
            criteria.append(
                PaymentAllocation.common_charge_assessment_id == common_charge_assessment_id
            )
        if expense_bill_id is not None:
            criteria.append(PaymentAllocation.expense_bill_id == expense_bill_id)
        return self._list_records(
            PaymentAllocation,
            to_payment_allocation_record,
            *criteria,
            organization_id=organization_id,
            order_by=(PaymentAllocation.id,),
        )

    def get_unpaid_assessment_balance(
        self,
        *,
        building_id: int,
        apartment_id: int | None = None,
        lease_payer_id: int | None = None,
        unit_owner_id: int | None = None,
        organization_id: int | None = None,
    ) -> Decimal:
        stmt = (
            select(
                func.coalesce(func.sum(CommonChargeAssessment.amount_due), _ZERO, type_=_MONEY_TYPE),
                func.coalesce(func.sum(CommonChargeAssessment.amount_paid), _ZERO, type_=_MONEY_TYPE),
            )
            .select_from(CommonChargeAssessment)
            .join(
                CommonChargeStatement,
                CommonChargeAssessment.statement_id == CommonChargeStatement.id,
            )
            .where(
                CommonChargeStatement.building_id == building_id,
                CommonChargeStatement.status != "void",
                CommonChargeAssessment.status.in_(("unpaid", "partially_paid")),
            )
        )
        if organization_id is not None:
            stmt = stmt.where(CommonChargeAssessment.organization_id == organization_id)
        if apartment_id is not None:
            stmt = stmt.where(CommonChargeAssessment.apartment_id == apartment_id)
        if lease_payer_id is not None:
            stmt = stmt.where(CommonChargeAssessment.lease_payer_id == lease_payer_id)
        if unit_owner_id is not None:
            stmt = stmt.where(CommonChargeAssessment.unit_owner_id == unit_owner_id)

        total_due, total_paid = self.session.execute(stmt).one()
        balance = (total_due - total_paid).quantize(_MONEY_QUANTIZER)
        return max(_ZERO, balance)

    def get_specific_bill_outstanding(
        self,
        expense_bill_id: int,
        *,
        organization_id: int | None = None,
    ) -> Decimal:
        bill = self._get_orm(
            ExpenseBill,
            entity_id=expense_bill_id,
            organization_id=organization_id,
        )
        if bill is None or not bill.track_settlement:
            return _ZERO

        stmt = (
            select(
                func.coalesce(
                    func.sum(PaymentAllocation.allocated_amount),
                    _ZERO,
                    type_=_MONEY_TYPE,
                )
            )
            .select_from(PaymentAllocation)
            .join(Payment, PaymentAllocation.payment_id == Payment.id)
            .where(
                PaymentAllocation.expense_bill_id == expense_bill_id,
                Payment.verification_status == "verified",
            )
        )
        if organization_id is not None:
            stmt = stmt.where(
                PaymentAllocation.organization_id == organization_id,
                Payment.organization_id == organization_id,
            )

        allocated = self.session.scalar(stmt) or _ZERO
        outstanding = (bill.amount_base - allocated).quantize(_MONEY_QUANTIZER)
        return max(_ZERO, outstanding)
