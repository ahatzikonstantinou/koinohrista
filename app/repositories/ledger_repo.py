"""SQLAlchemy 2.0 repository adapter implementing ``LedgerRepositoryPort``."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import IamAuditLog, IamOrganization, RentCharge, RentChargePayer
from app.db.models.ledger import (
    AdvanceRequest,
    AdvanceSettlement,
    CommonChargeAssessment,
    CommonChargeLineShare,
    CommonChargeStatement,
    ExpenseAllocation,
    ExpenseBill,
    Payment,
    PaymentAllocation,
    ProviderPayment,
)
from app.db.types import MoneyDecimal
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
    ProviderPaymentRecord,
)
from app.repositories._ledger_mappers import (
    COMMON_CHARGE_ASSESSMENT_FIELDS,
    EXPENSE_ALLOCATION_FIELDS,
    EXPENSE_BILL_FIELDS,
    PAYMENT_ALLOCATION_FIELDS,
    PAYMENT_FIELDS,
    PROVIDER_PAYMENT_FIELDS,
    payment_actual_payer_kwargs,
    to_assessment_record,
    to_expense_allocation_record,
    to_expense_bill_record,
    to_payment_allocation_record,
    to_payment_record,
    to_provider_payment_record,
    to_statement_record,
)
from app.repositories.base import BaseRepository, apply_fields

_ZERO = Decimal("0.0000")
_MONEY_QUANTIZER = Decimal("0.0001")
_MONEY_TYPE = MoneyDecimal(14, 4)


class SQLAlchemyLedgerRepository(BaseRepository[ExpenseBill]):
    """SQLAlchemy 2.0 adapter satisfying ``LedgerRepositoryPort`` with immutable domain outputs."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, ExpenseBill)

    def load_oil_workbook_rows(self, organization_id: int, bundle) -> dict[str, tuple]:
        from app.repositories._oil_workbook_rows import OilWorkbookExport

        return OilWorkbookExport(self.session, organization_id).load(bundle)

    def _lock_scoped_row(
        self,
        model: type[ExpenseBill | ExpenseAllocation],
        *,
        organization_id: int,
        entity_id: int,
    ) -> bool:
        self.session.flush()
        stmt = (
            update(model)
            .where(model.organization_id == organization_id, model.id == entity_id)
            .values(updated_at=model.updated_at)
            .execution_options(synchronize_session=False)
        )
        return self.session.execute(stmt).rowcount == 1

    # --- Common Charge Statements & Assessments ---

    @staticmethod
    def _has_confirmed_shares():
        return select(CommonChargeLineShare.id).where(
            CommonChargeLineShare.expense_allocation_id == ExpenseAllocation.id
        ).exists()

    def archive_confirmed_lines(self, statement_id: int, *, organization_id: int) -> None:
        """Protect historical share records when refreshing their assessment."""
        assessment_ids = select(CommonChargeAssessment.id).where(
            CommonChargeAssessment.statement_id == statement_id,
            CommonChargeAssessment.organization_id == organization_id,
        )
        self.session.execute(update(ExpenseAllocation).where(
            ExpenseAllocation.organization_id == organization_id,
            ExpenseAllocation.common_charge_assessment_id.in_(assessment_ids),
            self._has_confirmed_shares(),
        ).values(common_charge_assessment_id=None).execution_options(synchronize_session=False))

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
        revision_number: int | None = None,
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
        if revision_number is not None:
            orm.revision_number = revision_number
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

    def refresh_draft_assessments(
        self,
        statement_id: int,
        assessments: Sequence[CommonChargeAssessmentRecord],
        *,
        organization_id: int,
    ) -> list[CommonChargeAssessmentRecord]:
        """Refresh amounts in place and preserve every allocated assessment."""
        def payer_key(
            assessment: CommonChargeAssessment | CommonChargeAssessmentRecord,
        ) -> tuple[int, str, int | None, int | None]:
            return (
                assessment.apartment_id, assessment.payer_responsibility,
                assessment.lease_payer_id, assessment.unit_owner_id,
            )

        statement_rows = self.select(CommonChargeAssessment, organization_id=organization_id).where(
            CommonChargeAssessment.statement_id == statement_id
        )
        current = {payer_key(row): row for row in self.session.scalars(statement_rows)}
        allocated_ids = set(self.session.scalars(
            select(PaymentAllocation.common_charge_assessment_id)
            .where(
                PaymentAllocation.organization_id == organization_id,
                PaymentAllocation.common_charge_assessment_id.in_(statement_rows.with_only_columns(
                    CommonChargeAssessment.id
                )),
            )
            .distinct()
        ))
        refreshed = []
        for assessment in assessments:
            existing = current.pop(payer_key(assessment), None)
            if existing is None:
                refreshed.append(self.create_assessment(assessment))
                continue
            existing.amount_due = assessment.amount_due
            existing.due_date = assessment.due_date
            existing.lease_id = assessment.lease_id
            existing.currency = assessment.currency
            existing.status = (
                "paid" if existing.amount_paid >= existing.amount_due
                else "partially_paid" if existing.amount_paid > _ZERO
                else "unpaid"
            )
            refreshed.append(existing)

        for existing in current.values():
            if existing.id in allocated_ids or existing.amount_paid > _ZERO:
                existing.amount_due = _ZERO
                existing.status = "paid"
                refreshed.append(existing)
            else:
                self.session.delete(existing)
        self.session.flush()
        return [
            row if isinstance(row, CommonChargeAssessmentRecord) else to_assessment_record(row)
            for row in refreshed
        ]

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

    def lock_expense_bill(self, bill_id: int, *, organization_id: int) -> ExpenseBillRecord | None:
        if not self._lock_scoped_row(ExpenseBill, organization_id=organization_id, entity_id=bill_id):
            return None
        bill = self.session.scalar(
            select(ExpenseBill).where(
                ExpenseBill.id == bill_id, ExpenseBill.organization_id == organization_id
            ).execution_options(populate_existing=True)
        )
        return to_expense_bill_record(bill) if bill else None

    def expense_has_advance(self, bill_id: int, *, organization_id: int) -> bool:
        return any(
            self.session.scalar(select(model.id).where(
                model.organization_id == organization_id, model.expense_bill_id == bill_id,
            ).limit(1)) is not None
            for model in (AdvanceRequest, AdvanceSettlement)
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
        collection_mode: str | None = None,
        status: str | None = None,
        silo: str | None = None,
        apartment_id: int | None = None,
        organization_id: int | None = None,
    ) -> list[ExpenseBillRecord]:
        criteria: list[Any] = [ExpenseBill.building_id == building_id]
        if billing_year is not None:
            criteria.append(ExpenseBill.billing_year == billing_year)
        if billing_month is not None:
            criteria.append(ExpenseBill.billing_month == billing_month)
        if collection_mode is not None:
            criteria.append(ExpenseBill.collection_mode == collection_mode)
        if status is not None:
            criteria.append(ExpenseBill.status == status)
        if silo is not None:
            criteria.append(ExpenseBill.silo == silo)
        if apartment_id is not None:
            criteria.append(ExpenseBill.apartment_id == apartment_id)
        return self._list_records(
            ExpenseBill,
            to_expense_bill_record,
            *criteria,
            organization_id=organization_id,
            order_by=(ExpenseBill.billing_year, ExpenseBill.billing_month, ExpenseBill.id),
        )

    def list_expense_bills_by_ids(
        self,
        bill_ids: Sequence[int],
        *,
        organization_id: int,
    ) -> list[ExpenseBillRecord]:
        unique_ids = tuple(dict.fromkeys(bill_ids))
        if not unique_ids:
            return []
        return self._list_records(
            ExpenseBill,
            to_expense_bill_record,
            ExpenseBill.id.in_(unique_ids),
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

    # --- Expense Allocations ---

    def create_expense_allocation(
        self,
        record: ExpenseAllocationRecord,
    ) -> ExpenseAllocationRecord:
        if not self._lock_scoped_row(
            ExpenseBill,
            organization_id=record.organization_id,
            entity_id=record.expense_bill_id,
        ):
            raise ValueError("Expense bill is outside the organization scope.")
        return self._create_entity(
            ExpenseAllocation,
            record,
            EXPENSE_ALLOCATION_FIELDS,
            to_expense_allocation_record,
        )

    def get_expense_allocation_by_id(
        self,
        allocation_id: int,
        *,
        organization_id: int,
    ) -> ExpenseAllocationRecord | None:
        return self._get_record(
            ExpenseAllocation,
            to_expense_allocation_record,
            entity_id=allocation_id,
            organization_id=organization_id,
        )

    def get_expense_allocation_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> ExpenseAllocationRecord | None:
        return self._get_record(
            ExpenseAllocation,
            to_expense_allocation_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )

    def list_expense_allocations(
        self,
        *,
        organization_id: int,
        expense_bill_id: int | None = None,
        expense_bill_ids: Sequence[int] | None = None,
        apartment_id: int | None = None,
        lease_id: int | None = None,
        lease_ids: Sequence[int] | None = None,
        lease_payer_id: int | None = None,
        lease_payer_ids: Sequence[int] | None = None,
        unit_owner_id: int | None = None,
        collection_mode: str | None = None,
        common_charge_assessment_id: int | None = None,
        common_charge_assessment_ids: Sequence[int] | None = None,
        status: str | None = None,
        unpaid_only: bool = False,
    ) -> list[ExpenseAllocationRecord]:
        criteria: list[Any] = [or_(ExpenseAllocation.common_charge_assessment_id.is_not(None),
                                   ~self._has_confirmed_shares())]
        if expense_bill_id is not None:
            criteria.append(ExpenseAllocation.expense_bill_id == expense_bill_id)
        if expense_bill_ids is not None:
            unique_bill_ids = tuple(dict.fromkeys(expense_bill_ids))
            if not unique_bill_ids:
                return []
            criteria.append(ExpenseAllocation.expense_bill_id.in_(unique_bill_ids))
        if apartment_id is not None:
            criteria.append(ExpenseAllocation.apartment_id == apartment_id)
        if lease_id is not None:
            criteria.append(ExpenseAllocation.lease_id == lease_id)
        if lease_ids is not None:
            unique_lease_ids = tuple(dict.fromkeys(lease_ids))
            if not unique_lease_ids:
                return []
            criteria.append(ExpenseAllocation.lease_id.in_(unique_lease_ids))
        if lease_payer_id is not None:
            criteria.append(ExpenseAllocation.lease_payer_id == lease_payer_id)
        if lease_payer_ids is not None:
            unique_payer_ids = tuple(dict.fromkeys(lease_payer_ids))
            if not unique_payer_ids:
                return []
            criteria.append(ExpenseAllocation.lease_payer_id.in_(unique_payer_ids))
        if unit_owner_id is not None:
            criteria.append(ExpenseAllocation.unit_owner_id == unit_owner_id)
        if collection_mode is not None:
            criteria.append(ExpenseAllocation.collection_mode == collection_mode)
        if common_charge_assessment_id is not None:
            criteria.append(
                ExpenseAllocation.common_charge_assessment_id == common_charge_assessment_id
            )
        if common_charge_assessment_ids is not None:
            unique_assessment_ids = tuple(dict.fromkeys(common_charge_assessment_ids))
            if not unique_assessment_ids:
                return []
            criteria.append(
                ExpenseAllocation.common_charge_assessment_id.in_(unique_assessment_ids)
            )
        if status is not None:
            criteria.append(ExpenseAllocation.status == status)
        if unpaid_only:
            criteria.append(ExpenseAllocation.status.in_(("unpaid", "partially_paid")))
        return self._list_records(
            ExpenseAllocation,
            to_expense_allocation_record,
            *criteria,
            organization_id=organization_id,
            order_by=(
                ExpenseAllocation.expense_bill_id,
                ExpenseAllocation.apartment_id,
                ExpenseAllocation.id,
            ),
        )

    def update_expense_allocation(
        self,
        record: ExpenseAllocationRecord,
        *,
        organization_id: int,
    ) -> ExpenseAllocationRecord | None:
        orm = self._get_orm(
            ExpenseAllocation,
            entity_id=record.id,
            public_uuid=record.public_uuid,
            organization_id=organization_id,
        )
        if orm is None:
            return None
        if record.expense_bill_id != orm.expense_bill_id:
            raise ValueError("Cannot reassign expense allocation to a different expense bill.")
        self._lock_scoped_row(
            ExpenseBill,
            organization_id=organization_id,
            entity_id=orm.expense_bill_id,
        )
        apply_fields(orm, record, EXPENSE_ALLOCATION_FIELDS)
        self.session.flush()
        return to_expense_allocation_record(orm)

    def update_expense_allocation_settlement(
        self,
        public_uuid: str,
        *,
        amount_paid: Decimal,
        status: str,
        organization_id: int,
    ) -> ExpenseAllocationRecord | None:
        orm = self._get_orm(
            ExpenseAllocation,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )
        if orm is None:
            return None
        self._lock_scoped_row(
            ExpenseBill,
            organization_id=organization_id,
            entity_id=orm.expense_bill_id,
        )
        orm.amount_paid = amount_paid
        orm.status = status
        self.session.flush()
        return to_expense_allocation_record(orm)

    def replace_expense_allocations_for_bill(
        self,
        expense_bill_id: int,
        allocations: Sequence[ExpenseAllocationRecord],
        *,
        organization_id: int,
    ) -> list[ExpenseAllocationRecord] | None:
        if not self._lock_scoped_row(
            ExpenseBill,
            organization_id=organization_id,
            entity_id=expense_bill_id,
        ):
            return None
        for allocation in allocations:
            if allocation.organization_id != organization_id:
                raise ValueError("Expense allocation organization does not match bill scope.")
            if allocation.expense_bill_id != expense_bill_id:
                raise ValueError("Expense allocation bill does not match target bill.")

        def alloc_key(
            row: ExpenseAllocation | ExpenseAllocationRecord,
        ) -> tuple[Any, ...]:
            if row.lease_payer_id is not None:
                return ("lease_payer", row.lease_payer_id)
            if row.unit_owner_id is not None:
                return ("unit_owner", row.unit_owner_id)
            return ("unassigned", row.payer_responsibility, row.apartment_id, row.lease_id)

        bill_rows_stmt = self.select(
            ExpenseAllocation,
            organization_id=organization_id,
        ).where(ExpenseAllocation.expense_bill_id == expense_bill_id,
                or_(ExpenseAllocation.common_charge_assessment_id.is_not(None), ~self._has_confirmed_shares()))
        existing_rows = list(self.session.scalars(bill_rows_stmt).all())
        current = {alloc_key(row): row for row in existing_rows}
        allocated_ids = set(
            self.session.scalars(
                select(PaymentAllocation.expense_allocation_id)
                .where(
                    PaymentAllocation.organization_id == organization_id,
                    PaymentAllocation.expense_bill_id == expense_bill_id,
                    PaymentAllocation.expense_allocation_id.is_not(None),
                )
                .distinct()
            )
        )

        # Reject dropping any allocation that already has linked payment allocations.
        incoming_keys = {alloc_key(allocation) for allocation in allocations}
        for key, existing in current.items():
            if key not in incoming_keys and existing.id in allocated_ids:
                raise ValueError(
                    "Cannot remove expense allocation referenced by payment allocations."
                )

        to_delete = [
            existing for key, existing in current.items() if key not in incoming_keys
        ]
        for existing in to_delete:
            self.session.delete(existing)
        if to_delete:
            self.session.flush()

        for allocation in allocations:
            existing = current.get(alloc_key(allocation))
            if existing is None:
                self._create_entity(
                    ExpenseAllocation,
                    allocation,
                    EXPENSE_ALLOCATION_FIELDS,
                    to_expense_allocation_record,
                )
                continue
            preserved_paid = existing.amount_paid
            apply_fields(existing, allocation, EXPENSE_ALLOCATION_FIELDS)
            if existing.id in allocated_ids:
                existing.amount_paid = preserved_paid
                existing.status = (
                    "paid"
                    if existing.amount_paid >= existing.amount_due
                    else "partially_paid"
                    if existing.amount_paid > _ZERO
                    else "unpaid"
                )
        self.session.flush()
        return self.list_expense_allocations(
            organization_id=organization_id,
            expense_bill_id=expense_bill_id,
        )

    def delete_expense_allocation(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> bool:
        orm = self._get_orm(
            ExpenseAllocation,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )
        if orm is None:
            return False
        self._lock_scoped_row(
            ExpenseBill,
            organization_id=organization_id,
            entity_id=orm.expense_bill_id,
        )
        self.session.delete(orm)
        self.session.flush()
        return True

    def get_expense_allocation_outstanding(
        self,
        expense_allocation_id: int,
        *,
        organization_id: int,
    ) -> Decimal:
        alloc = self._get_orm(
            ExpenseAllocation,
            entity_id=expense_allocation_id,
            organization_id=organization_id,
        )
        if alloc is None:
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
                PaymentAllocation.organization_id == organization_id,
                Payment.organization_id == organization_id,
                PaymentAllocation.expense_allocation_id == expense_allocation_id,
                Payment.verification_status == "verified",
            )
        )
        allocated = self.session.scalar(stmt) or _ZERO
        outstanding = (alloc.amount_due - allocated).quantize(_MONEY_QUANTIZER)
        return max(_ZERO, outstanding)

    # --- Provider Payments ---

    def record_provider_payment(
        self,
        record: ProviderPaymentRecord,
    ) -> ProviderPaymentRecord:
        if not self._lock_scoped_row(
            ExpenseBill,
            organization_id=record.organization_id,
            entity_id=record.expense_bill_id,
        ):
            raise ValueError("Expense bill is outside the organization scope.")
        return self._create_entity(
            ProviderPayment,
            record,
            PROVIDER_PAYMENT_FIELDS,
            to_provider_payment_record,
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
            unique_bill_ids = tuple(dict.fromkeys(expense_bill_ids))
            if not unique_bill_ids:
                return []
            criteria.append(ProviderPayment.expense_bill_id.in_(unique_bill_ids))
        return self._list_records(
            ProviderPayment,
            to_provider_payment_record,
            *criteria,
            organization_id=organization_id,
            order_by=(ProviderPayment.payment_date, ProviderPayment.id),
        )

    # --- Payments & Payment Allocations ---

    @contextmanager
    def payment_transaction(self, organization_uuid: str) -> Iterator[None]:
        """Serialize balance checks and organization-wide keys until the caller commits."""
        self.session.flush()
        scope = IamOrganization.public_uuid == organization_uuid
        if self.session.get_bind().dialect.name == "sqlite":
            # SQLite ignores FOR UPDATE. Acquire the writer lock before reading any balances.
            self.session.execute(
                update(IamOrganization).where(scope).values(updated_at=IamOrganization.updated_at)
                .execution_options(synchronize_session=False)
            )
        else:
            # Keep payment writers serialized without blocking foreign-key checks from lease writers.
            self.session.execute(select(IamOrganization.id).where(scope).with_for_update(key_share=True))
        # A long-lived session can still hold objects read before another writer committed.
        self.session.expire_all()
        with self.session.begin_nested():
            yield

    def payment_request_uuid(self, operation: str, key: str, *, organization_id: int) -> str | None:
        """Keep the original request reserved even after deletion of an unlinked payment."""
        uuid = self.session.scalar(select(Payment.public_uuid).where(
            Payment.organization_id == organization_id, Payment.idempotency_operation == operation,
            Payment.idempotency_key == key,
        ))
        if uuid is None:
            uuid = self.session.scalar(select(IamAuditLog.entity_uuid).where(
                IamAuditLog.organization_id == organization_id, IamAuditLog.entity_type == "payment",
                IamAuditLog.action == "payment_deleted",
                IamAuditLog.old_value_json["idempotency_operation"].as_string() == operation,
                IamAuditLog.old_value_json["idempotency_key"].as_string() == key,
            ))
        return uuid

    def payment_request(
        self, public_uuid: str, operation: str, *, organization_id: int,
    ) -> tuple[int | None, dict[str, Any]]:
        stmt = select(IamAuditLog.actor_user_id, IamAuditLog.new_value_json).where(
            IamAuditLog.organization_id == organization_id, IamAuditLog.entity_type == "payment",
            IamAuditLog.entity_uuid == public_uuid, IamAuditLog.action == operation,
        )
        row = self.session.execute(stmt).first()
        return (row.actor_user_id, row.new_value_json) if row else (None, {})

    def payment_snapshot(self, public_uuid: str, *, organization_id: int) -> dict[str, Any] | None:
        event = self.session.scalar(select(IamAuditLog.new_value_json).where(
            IamAuditLog.organization_id == organization_id, IamAuditLog.entity_type == "payment",
            IamAuditLog.entity_uuid == public_uuid,
            IamAuditLog.new_value_json["payment_snapshot"]["verification_status"].as_string().is_not(None),
        ).order_by(IamAuditLog.id.desc()).limit(1))
        return event["payment_snapshot"] if event else None

    def rent_targets(
        self, payer_ids: Sequence[int], *, organization_id: int,
    ) -> dict[int, str]:
        stmt = select(RentChargePayer.id, RentCharge.public_uuid).join(
            RentCharge, RentCharge.id == RentChargePayer.rent_charge_id,
        ).where(
            RentChargePayer.organization_id == organization_id, RentCharge.organization_id == organization_id,
            RentChargePayer.id.in_(payer_ids),
        )
        return dict(self.session.execute(stmt).tuples().all())

    def verified_rent_splits(
        self, charge_id: int, *, organization_id: int, exclude_payment: str,
    ) -> list[tuple[Decimal, dict[str, str]]]:
        """Read the latest audited split for each still effective installment of this charge."""
        latest = (
            select(func.max(IamAuditLog.id)).where(
                IamAuditLog.organization_id == organization_id, IamAuditLog.entity_type == "payment",
                IamAuditLog.entity_uuid == Payment.public_uuid,
                IamAuditLog.new_value_json["payment_snapshot"]["verification_status"].as_string().is_not(None),
            ).correlate(Payment).scalar_subquery()
        )
        stmt = (
            select(PaymentAllocation.public_uuid, PaymentAllocation.allocated_amount, IamAuditLog.new_value_json)
            .select_from(PaymentAllocation)
            .join(Payment, Payment.id == PaymentAllocation.payment_id)
            .join(RentChargePayer, RentChargePayer.id == PaymentAllocation.rent_charge_payer_id)
            .outerjoin(IamAuditLog, IamAuditLog.id == latest)
            .where(
                Payment.organization_id == organization_id, PaymentAllocation.organization_id == organization_id,
                RentChargePayer.organization_id == organization_id, RentChargePayer.rent_charge_id == charge_id,
                Payment.verification_status == "verified", Payment.public_uuid != exclude_payment,
            )
        )
        result = []
        for uuid, amount, event in self.session.execute(stmt):
            lines = (event or {}).get("payment_snapshot", {}).get("allocations", ())
            split = next((line.get("beneficiary_amounts", {}) for line in lines if line["public_uuid"] == uuid), {})
            result.append((amount, split))
        return result

    def create_payment(self, record: PaymentRecord) -> PaymentRecord:
        return self._create_entity(
            Payment,
            record,
            PAYMENT_FIELDS,
            to_payment_record,
            extra_kwargs=payment_actual_payer_kwargs(record),
        )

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

    def update_payment(
        self,
        public_uuid: str,
        *,
        amount_base: Decimal | None = None,
        payment_date: date | None = None,
        payment_method: str | None = None,
        reference_code: str | None = None,
        notes: str | None = None,
        organization_id: int | None = None,
    ) -> PaymentRecord | None:
        orm = self._get_orm(
            Payment,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )
        if orm is None:
            return None
        if amount_base is not None:
            orm.amount_base = amount_base
            if orm.amount_original is not None and orm.exchange_rate_to_base == Decimal("1.000000"):
                orm.amount_original = amount_base
        if payment_date is not None:
            orm.payment_date = payment_date
        if payment_method is not None:
            orm.payment_method = payment_method
        if reference_code is not None:
            orm.reference_code = reference_code or None
        if notes is not None:
            orm.notes = notes or None
        self.session.flush()
        return to_payment_record(orm)

    def delete_payment(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool:
        orm = self._get_orm(
            Payment,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )
        if orm is None:
            return False
        alloc_stmt = self.select(PaymentAllocation, organization_id=organization_id).where(
            PaymentAllocation.payment_id == orm.id
        )
        allocs = self.session.scalars(alloc_stmt).all()
        if any(
            a.common_charge_assessment_id is not None
            or a.expense_bill_id is not None
            or a.expense_allocation_id is not None
            or a.advance_commitment_id is not None
            or a.target_type == "rent"
            for a in allocs
        ):
            return False
        for a in allocs:
            self.session.delete(a)
        self.session.delete(orm)
        self.session.flush()
        return True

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

    def list_allocations_for_payments(
        self,
        payment_ids: Sequence[int],
        *,
        organization_id: int,
    ) -> list[PaymentAllocationRecord]:
        unique_ids = tuple(dict.fromkeys(payment_ids))
        if not unique_ids:
            return []
        return self._list_records(
            PaymentAllocation,
            to_payment_allocation_record,
            PaymentAllocation.payment_id.in_(unique_ids),
            organization_id=organization_id,
            order_by=(PaymentAllocation.payment_id, PaymentAllocation.id),
        )

    def update_payment_allocation_amount(
        self,
        public_uuid: str,
        allocated_amount: Decimal,
        *,
        organization_id: int | None = None,
    ) -> PaymentAllocationRecord | None:
        orm = self._get_orm(
            PaymentAllocation,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )
        if orm is None:
            return None
        orm.allocated_amount = allocated_amount
        self.session.flush()
        return to_payment_allocation_record(orm)

    def delete_payment_allocation(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool:
        return self._delete_by_uuid(
            PaymentAllocation,
            public_uuid,
            organization_id=organization_id,
        )

    def list_allocations_for_target(
        self,
        *,
        common_charge_assessment_id: int | None = None,
        expense_bill_id: int | None = None,
        expense_allocation_id: int | None = None,
        organization_id: int | None = None,
    ) -> list[PaymentAllocationRecord]:
        if (
            common_charge_assessment_id is None
            and expense_bill_id is None
            and expense_allocation_id is None
        ):
            return []
        criteria: list[Any] = []
        if common_charge_assessment_id is not None:
            criteria.append(
                PaymentAllocation.common_charge_assessment_id == common_charge_assessment_id
            )
        if expense_bill_id is not None:
            criteria.append(PaymentAllocation.expense_bill_id == expense_bill_id)
        if expense_allocation_id is not None:
            criteria.append(PaymentAllocation.expense_allocation_id == expense_allocation_id)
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
        if bill is None or bill.collection_mode != "standalone":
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
