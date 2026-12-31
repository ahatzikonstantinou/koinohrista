"""SQLAlchemy adapters for the private rent ledger and public indicators."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, fields, replace
from datetime import date
from decimal import Decimal
from typing import TypeVar

from sqlalchemy import Select, and_, false, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from app.db.models.building import Apartment, Building, Lease, LeasePayer, UnitOwner
from app.db.models.iam import IamAuditLog
from app.db.models.ledger import CreditEntry, CreditSource, Payment, PaymentAllocation
from app.db.models.rent import (
    DepositMovement,
    IndicatorObservation,
    LeaseRentTerm,
    PaymentProfile,
    RentCharge,
    RentChargeBeneficiary,
    RentChargePayer,
    RentReviewProposal,
    RentSettlement,
)
from app.domain.iam import IamAuditLogRecord
from app.domain.ledger import PaymentAllocationRecord, PaymentRecord
from app.domain.rent import (
    DepositMovementRecord,
    IndicatorObservationRecord,
    LeaseRentTermRecord,
    PaymentProfileRecord,
    RentChargeBeneficiaryRecord,
    RentChargePayerRecord,
    RentChargeRecord,
    RentReviewProposalRecord,
    RentSettlementRecord,
)
from app.repositories.base import extract_fields
from app.repositories._ledger_mappers import to_payment_allocation_record, to_payment_record
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.rent_interfaces import IndicatorVersionConflictError

_RecordT = TypeVar(
    "_RecordT",
    DepositMovementRecord,
    IndicatorObservationRecord,
    LeaseRentTermRecord,
    PaymentProfileRecord,
    RentChargeRecord,
    RentChargePayerRecord,
    RentChargeBeneficiaryRecord,
    RentReviewProposalRecord,
    RentSettlementRecord,
)
_RentModel = (
    IndicatorObservation | LeaseRentTerm | RentCharge | RentChargePayer
    | RentChargeBeneficiary | RentReviewProposal | RentSettlement | DepositMovement | PaymentProfile
)


def _to_record(record_type: type[_RecordT], row: _RentModel) -> _RecordT:
    values = extract_fields(row, tuple(field.name for field in fields(record_type)))
    return record_type(**deepcopy(values))


def _insert(session: Session, model: type[_RentModel], record: _RecordT) -> _RecordT:
    values = asdict(record)
    values.pop("id")
    row = model(**values)
    session.add(row)
    session.flush()
    session.refresh(row)
    return _to_record(type(record), row)


class SQLAlchemyIndicatorRepository:
    """Public publications share the caller's transaction."""

    def __init__(self, session: Session) -> None:
        self.session = session

    @staticmethod
    def _reference_month(series_code: str, reference_year: int, reference_month: int) -> Select:
        return select(IndicatorObservation).where(
            IndicatorObservation.series_code == series_code,
            IndicatorObservation.reference_year == reference_year,
            IndicatorObservation.reference_month == reference_month,
        )

    def get_observation_by_document(
        self, series_code: str, reference_year: int, reference_month: int, document_hash: str,
    ) -> IndicatorObservationRecord | None:
        row = self.session.scalar(
            self._reference_month(series_code, reference_year, reference_month)
            .where(IndicatorObservation.document_hash == document_hash)
        )
        return None if row is None else _to_record(IndicatorObservationRecord, row)

    def store_observation(
        self, record: IndicatorObservationRecord, *, assign_version: bool = False,
    ) -> IndicatorObservationRecord:
        period = (record.series_code, record.reference_year, record.reference_month)
        if not assign_version:
            existing = self.get_observation_by_document(*period, record.document_hash)
            if existing is not None:
                return existing
        self.session.flush()
        if self.session.get_bind().dialect.name == "sqlite":
            # Start the outer write transaction before SAVEPOINT even when the
            # publication is the first write. No existing publication is changed.
            self.session.execute(
                update(IndicatorObservation)
                .where(false())
                .values(version=IndicatorObservation.version)
                .execution_options(synchronize_session=False)
            )
        if assign_version:
            existing = self.get_observation_by_document(*period, record.document_hash)
            if existing is not None:
                return existing
            latest = self.session.scalar(
                self._reference_month(*period)
                .with_only_columns(IndicatorObservation.version)
                .order_by(IndicatorObservation.version.desc())
                .limit(1)
            )
            record = replace(record, version=(latest or 0) + 1)
        try:
            with self.session.begin_nested():
                return _insert(self.session, IndicatorObservation, record)
        except IntegrityError as exc:
            # Only a competing copy of the same document is an idempotent retry.
            existing = self.get_observation_by_document(*period, record.document_hash)
            if existing is not None:
                return existing
            diagnostic = getattr(exc.orig, "diag", None)
            if assign_version and getattr(diagnostic, "constraint_name", None) == "uq_indicator_observations_version":
                raise IndicatorVersionConflictError() from exc
            raise

    def get_latest_validated_observation(
        self, series_code: str, reference_year: int, reference_month: int
    ) -> IndicatorObservationRecord | None:
        statement = (
            self._reference_month(series_code, reference_year, reference_month)
            .where(IndicatorObservation.validated_at.is_not(None))
            .order_by(IndicatorObservation.version.desc())
            .limit(1)
        )
        row = self.session.scalar(statement)
        return None if row is None else _to_record(IndicatorObservationRecord, row)


class SQLAlchemyRentRepository:
    """Writes are flushed on the caller's session, which owns commit and rollback."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def _get_by_uuid(
        self,
        model: type[LeaseRentTerm | RentCharge],
        record_type: type[_RecordT],
        public_uuid: str,
        organization_id: int,
    ) -> _RecordT | None:
        row = self.session.scalar(
            select(model).where(
                model.public_uuid == public_uuid, model.organization_id == organization_id
            )
        )
        return None if row is None else _to_record(record_type, row)

    def _list(self, statement: Select, record_type: type[_RecordT]) -> list[_RecordT]:
        return [_to_record(record_type, row) for row in self.session.scalars(statement)]

    def _require_reference(self, statement: Select, label: str) -> None:
        if self.session.scalar(statement) is None:
            raise ValueError(f"{label} is outside the ledger scope")

    def _lock_lease(self, organization_id: int, target: ColumnElement[bool]) -> bool:
        self.session.flush()
        # This also starts the outer write transaction on SQLite before a savepoint.
        lock = (
            update(Lease)
            .where(Lease.organization_id == organization_id, target)
            .values(updated_at=Lease.updated_at)
            .execution_options(synchronize_session=False)
        )
        return self.session.execute(lock).rowcount == 1

    @contextmanager
    def generation_transaction(self, organization_id: int, lease_uuid: str) -> Iterator[bool]:
        """Serialize issuers of this lease and roll back all writes on a failed run."""
        found = self._lock_lease(organization_id, Lease.public_uuid == lease_uuid)
        # A session may still hold rows read before another issuer released the lock.
        self.session.expire_all()
        with self.session.begin_nested():
            yield found

    def get_backfill_commit(
        self, organization_id: int, lease_uuid: str, key_hash: str,
    ) -> dict | None:
        """The immutable commit audit doubles as a replay record under the lease lock."""
        return self.session.scalar(select(IamAuditLog.new_value_json).where(
            IamAuditLog.organization_id == organization_id,
            IamAuditLog.entity_type == "lease",
            IamAuditLog.entity_uuid == lease_uuid,
            IamAuditLog.action == "rent_backfill.committed",
            IamAuditLog.new_value_json["key_hash"].as_string() == key_hash,
        ))

    @contextmanager
    def lease_creation_transaction(self, organization_id: int, apartment_id: int) -> Iterator[bool]:
        """Lock the unit before checking for competing contracts and opening a savepoint."""
        self.session.flush()
        lock = (
            update(Apartment)
            .where(Apartment.organization_id == organization_id, Apartment.id == apartment_id,
                   Apartment.is_active.is_(True))
            .values(updated_at=Apartment.updated_at)
            .execution_options(synchronize_session=False)
        )
        found = self.session.execute(lock).rowcount == 1
        with self.session.begin_nested():
            yield found

    def append_generation_audit(self, record: IamAuditLogRecord) -> None:
        SQLAlchemyIAMRepository(self.session).append_audit_log(record)

    def _check_term_interval(self, record: LeaseRentTermRecord, *, exclude_id: int | None = None) -> None:
        if record.valid_to is not None and record.valid_to <= record.valid_from:
            raise ValueError("Rent term requires a non-empty validity interval")
        if not self._lock_lease(record.organization_id, Lease.id == record.lease_id):
            raise ValueError("Lease is outside the ledger scope")
        overlap = select(LeaseRentTerm.id).where(
            LeaseRentTerm.organization_id == record.organization_id,
            LeaseRentTerm.lease_id == record.lease_id,
            or_(LeaseRentTerm.valid_to.is_(None), LeaseRentTerm.valid_to > record.valid_from),
        )
        if record.valid_to is not None:
            overlap = overlap.where(LeaseRentTerm.valid_from < record.valid_to)
        if exclude_id is not None:
            overlap = overlap.where(LeaseRentTerm.id != exclude_id)
        if self.session.scalar(overlap.limit(1)) is not None:
            raise ValueError("Rent term overlaps an existing validity interval")

    def create_rent_term(self, record: LeaseRentTermRecord) -> LeaseRentTermRecord:
        self._check_term_interval(record)
        return _insert(self.session, LeaseRentTerm, record)

    def revise_rent_term(self, record: LeaseRentTermRecord) -> None:
        """Close a term or amend its opening terms without moving its identity or start."""
        self._check_term_interval(record, exclude_id=record.id)
        row = self.session.scalar(select(LeaseRentTerm).where(
            LeaseRentTerm.organization_id == record.organization_id,
            LeaseRentTerm.lease_id == record.lease_id,
            LeaseRentTerm.id == record.id,
            LeaseRentTerm.public_uuid == record.public_uuid,
            LeaseRentTerm.valid_from == record.valid_from,
        ))
        if row is None:
            raise ValueError("Rent term is outside the ledger scope or has a different start")
        for name in (
            "valid_to", "coverage_from", "coverage_to", "monthly_amount", "currency",
            "billing_cycle", "due_day", "proration_strategy", "clause_code", "source", "snapshot",
        ):
            setattr(row, name, deepcopy(getattr(record, name)))
        self.session.flush()

    def get_rent_term_by_uuid(
        self, public_uuid: str, *, organization_id: int
    ) -> LeaseRentTermRecord | None:
        return self._get_by_uuid(LeaseRentTerm, LeaseRentTermRecord, public_uuid, organization_id)

    def list_rent_terms(
        self,
        organization_id: int,
        *,
        lease_id: int | None = None,
        as_of: date | None = None,
        lease_ids: Sequence[int] | None = None,
    ) -> list[LeaseRentTermRecord]:
        if lease_ids is not None and not lease_ids:
            return []
        stmt = select(LeaseRentTerm).where(LeaseRentTerm.organization_id == organization_id)
        if lease_id is not None:
            stmt = stmt.where(LeaseRentTerm.lease_id == lease_id)
        if lease_ids is not None:
            stmt = stmt.where(LeaseRentTerm.lease_id.in_(lease_ids))
        if as_of is not None:
            stmt = stmt.where(
                LeaseRentTerm.valid_from <= as_of,
                or_(LeaseRentTerm.valid_to.is_(None), LeaseRentTerm.valid_to > as_of),
            )
        return self._list(
            stmt.order_by(LeaseRentTerm.lease_id, LeaseRentTerm.valid_from, LeaseRentTerm.id),
            LeaseRentTermRecord,
        )

    def create_rent_charge(self, record: RentChargeRecord) -> RentChargeRecord:
        self._require_reference(
            select(Lease.id).where(
                Lease.id == record.lease_id, Lease.organization_id == record.organization_id
            ),
            "Lease",
        )
        if record.rent_term_id is not None:
            self._require_reference(
                select(LeaseRentTerm.id).where(
                    LeaseRentTerm.id == record.rent_term_id,
                    LeaseRentTerm.organization_id == record.organization_id,
                    LeaseRentTerm.lease_id == record.lease_id,
                ),
                "Rent term",
            )
        return _insert(
            self.session,
            RentCharge,
            replace(
                record,
                coverage_from=record.coverage_from or record.period_start,
                coverage_to=record.coverage_to or record.period_end,
            ),
        )

    def get_rent_charge_by_uuid(
        self, public_uuid: str, *, organization_id: int
    ) -> RentChargeRecord | None:
        return self._get_by_uuid(RentCharge, RentChargeRecord, public_uuid, organization_id)

    def latest_rent_coverage_by_lease(self, organization_id: int, lease_ids: Sequence[int]) -> dict[int, date]:
        if not lease_ids:
            return {}
        stmt = (
            select(RentCharge.lease_id, func.max(RentCharge.coverage_to))
            .where(RentCharge.organization_id == organization_id, RentCharge.lease_id.in_(lease_ids))
            .group_by(RentCharge.lease_id)
        )
        return {lease_id: end for lease_id, end in self.session.execute(stmt) if end is not None}

    def list_rent_charges(
        self,
        organization_id: int,
        *,
        lease_id: int | None = None,
        lease_ids: Sequence[int] | None = None,
        period_start: date | None = None,
        period_end: date | None = None,
    ) -> list[RentChargeRecord]:
        if lease_ids is not None and not lease_ids:
            return []
        if period_start is not None and period_end is not None and period_start >= period_end:
            return []
        stmt = select(RentCharge).where(RentCharge.organization_id == organization_id)
        if lease_id is not None:
            stmt = stmt.where(RentCharge.lease_id == lease_id)
        if lease_ids is not None:
            stmt = stmt.where(RentCharge.lease_id.in_(lease_ids))
        if period_start is not None:
            stmt = stmt.where(RentCharge.coverage_to > period_start)
        if period_end is not None:
            stmt = stmt.where(RentCharge.coverage_from < period_end)
        return self._list(stmt.order_by(RentCharge.period_start, RentCharge.id), RentChargeRecord)

    def list_rent_charges_by_uuids(
        self, public_uuids: Sequence[str], *, organization_id: int
    ) -> list[RentChargeRecord]:
        if not public_uuids:
            return []
        stmt = select(RentCharge).where(
            RentCharge.organization_id == organization_id, RentCharge.public_uuid.in_(public_uuids)
        )
        return self._list(stmt.order_by(RentCharge.period_start, RentCharge.id), RentChargeRecord)

    def create_charge_payer(self, record: RentChargePayerRecord) -> RentChargePayerRecord:
        self._require_reference(
            select(RentCharge.id)
            .join(LeasePayer, LeasePayer.lease_id == RentCharge.lease_id)
            .where(
                RentCharge.id == record.rent_charge_id,
                RentCharge.organization_id == record.organization_id,
                LeasePayer.id == record.payer_id,
                LeasePayer.organization_id == record.organization_id,
            ),
            "Charge or lease payer",
        )
        return _insert(self.session, RentChargePayer, record)

    def list_charge_payers(
        self, rent_charge_id: int, *, organization_id: int
    ) -> list[RentChargePayerRecord]:
        return self.list_charge_payers_by_charge_ids([rent_charge_id], organization_id=organization_id)

    def list_charge_payers_by_charge_ids(
        self, rent_charge_ids: Sequence[int], *, organization_id: int
    ) -> list[RentChargePayerRecord]:
        if not rent_charge_ids:
            return []
        stmt = select(RentChargePayer).where(
            RentChargePayer.organization_id == organization_id,
            RentChargePayer.rent_charge_id.in_(rent_charge_ids),
        )
        return self._list(stmt.order_by(RentChargePayer.id), RentChargePayerRecord)

    def list_payments_by_charge_ids(
        self, rent_charge_ids: Sequence[int], *, organization_id: int
    ) -> list[tuple[PaymentRecord, PaymentAllocationRecord]]:
        if not rent_charge_ids:
            return []
        stmt = (
            select(Payment, PaymentAllocation)
            .join(PaymentAllocation, PaymentAllocation.payment_id == Payment.id)
            .join(RentChargePayer, RentChargePayer.id == PaymentAllocation.rent_charge_payer_id)
            .where(
                Payment.organization_id == organization_id,
                PaymentAllocation.organization_id == organization_id,
                RentChargePayer.organization_id == organization_id,
                Payment.payment_domain == "rent",
                PaymentAllocation.payment_domain == "rent",
                RentChargePayer.rent_charge_id.in_(rent_charge_ids),
            )
            .order_by(Payment.payment_date, Payment.id, PaymentAllocation.id)
        )
        return [
            (to_payment_record(payment), to_payment_allocation_record(allocation))
            for payment, allocation in self.session.execute(stmt)
        ]

    def create_charge_beneficiary(
        self, record: RentChargeBeneficiaryRecord
    ) -> RentChargeBeneficiaryRecord:
        self._require_reference(
            select(RentCharge.id)
            .join(Lease, Lease.id == RentCharge.lease_id)
            .join(UnitOwner, UnitOwner.apartment_id == Lease.apartment_id)
            .where(
                RentCharge.id == record.rent_charge_id,
                RentCharge.organization_id == record.organization_id,
                Lease.organization_id == record.organization_id,
                UnitOwner.id == record.beneficiary_id,
                UnitOwner.organization_id == record.organization_id,
            ),
            "Charge or beneficiary",
        )
        return _insert(self.session, RentChargeBeneficiary, record)

    def list_charge_beneficiaries(
        self, rent_charge_id: int, *, organization_id: int
    ) -> list[RentChargeBeneficiaryRecord]:
        stmt = select(RentChargeBeneficiary).where(
            RentChargeBeneficiary.organization_id == organization_id,
            RentChargeBeneficiary.rent_charge_id == rent_charge_id,
        )
        return self._list(stmt.order_by(RentChargeBeneficiary.id), RentChargeBeneficiaryRecord)

    def create_settlement(self, record: RentSettlementRecord) -> RentSettlementRecord:
        if record.settlement_type == "deposit_offset":
            raise ValueError("Use create_deposit_offset to record both sides of the offset")
        self._require_reference(
            select(RentChargePayer.id).where(
                RentChargePayer.id == record.rent_charge_payer_id,
                RentChargePayer.organization_id == record.organization_id,
            ),
            "Charge payer",
        )
        return _insert(self.session, RentSettlement, record)

    def create_deposit_movement(self, record: DepositMovementRecord) -> DepositMovementRecord:
        if record.movement_type == "deposit_offset":
            raise ValueError("Use create_deposit_offset to record both sides of the offset")
        if not self._lock_lease(record.organization_id, Lease.id == record.lease_id):
            raise ValueError("Lease is outside the ledger scope")
        return _insert(self.session, DepositMovement, record)

    def list_deposit_movements(
        self, *, organization_id: int, lease_id: int
    ) -> list[DepositMovementRecord]:
        statement = select(DepositMovement).where(
            DepositMovement.organization_id == organization_id,
            DepositMovement.lease_id == lease_id,
        )
        return self._list(
            statement.order_by(DepositMovement.effective_at, DepositMovement.id),
            DepositMovementRecord,
        )

    def get_confirmed_deposit_balance(self, *, organization_id: int, lease_id: int) -> Decimal:
        movements = self.list_deposit_movements(organization_id=organization_id, lease_id=lease_id)
        return sum((movement.balance_change for movement in movements), Decimal("0"))

    def create_deposit_offset(
        self, settlement: RentSettlementRecord, *, lease_id: int, movement_public_uuid: str | None = None
    ) -> tuple[RentSettlementRecord, DepositMovementRecord]:
        if settlement.settlement_type != "deposit_offset" or settlement.actor_user_id is None:
            raise ValueError("Deposit offset requires a deposit settlement and an actor")
        if not settlement.amount.is_finite() or settlement.amount <= 0:
            raise ValueError("Deposit offset amount must be finite and positive")
        org_id = settlement.organization_id
        if not self._lock_lease(org_id, Lease.id == lease_id):
            raise ValueError("Lease is outside the ledger scope")

        with self.session.begin_nested():
            target = self.session.execute(
                select(RentCharge.id, RentCharge.public_uuid, RentCharge.currency)
                .join(RentChargePayer, RentChargePayer.rent_charge_id == RentCharge.id)
                .where(
                    RentCharge.organization_id == org_id,
                    RentCharge.lease_id == lease_id,
                    RentChargePayer.organization_id == org_id,
                    RentChargePayer.id == settlement.rent_charge_payer_id,
                )
            ).one_or_none()
            if target is None or settlement.target_uuid not in (None, target.public_uuid):
                raise ValueError("Charge payer is outside the deposit offset scope")

            saved = _insert(
                self.session, RentSettlement, replace(settlement, target_uuid=target.public_uuid)
            )
            movement = _insert(self.session, DepositMovement, DepositMovementRecord(
                organization_id=org_id,
                lease_id=lease_id,
                movement_type="deposit_offset",
                amount=saved.amount,
                currency=target.currency,
                reason=saved.reason,
                effective_at=saved.effective_at,
                actor_user_id=settlement.actor_user_id,
                rent_charge_id=target.id,
                rent_charge_payer_id=saved.rent_charge_payer_id,
                rent_settlement_id=saved.id,
                **({"public_uuid": movement_public_uuid} if movement_public_uuid is not None else {}),
            ))
        return saved, movement

    def create_payment_profile(self, record: PaymentProfileRecord) -> PaymentProfileRecord:
        return _insert(self.session, PaymentProfile, record)

    @staticmethod
    def _payment_profiles(
        *,
        organization_id: int,
        payment_domain: str | None = None,
        currency: str | None = None,
        building_id: int | None = None,
        unit_owner_id: int | None = None,
    ) -> Select:
        if (building_id is None) == (unit_owner_id is None):
            raise ValueError("Payment profile selection requires exactly one destination")
        statement = select(PaymentProfile).where(
            PaymentProfile.organization_id == organization_id,
            PaymentProfile.building_id == building_id,
            PaymentProfile.unit_owner_id == unit_owner_id,
        )
        if payment_domain is not None:
            statement = statement.where(PaymentProfile.payment_domain == payment_domain)
        if currency is not None:
            statement = statement.where(PaymentProfile.currency == currency)
        return statement.order_by(PaymentProfile.payment_domain, PaymentProfile.currency, PaymentProfile.method)

    def list_approved_payment_profiles(
        self, *, organization_id: int, payment_domain: str | None = None, currency: str | None = None,
        building_id: int | None = None, unit_owner_id: int | None = None,
    ) -> list[PaymentProfileRecord]:
        statement = self._payment_profiles(
            organization_id=organization_id, payment_domain=payment_domain, currency=currency,
            building_id=building_id, unit_owner_id=unit_owner_id,
        )
        return self._list(statement, PaymentProfileRecord)

    def lock_payment_profile_destination(
        self, *, organization_id: int, destination_hmac: str | None,
        building_id: int | None, unit_owner_id: int | None,
    ) -> bool:
        if (building_id is None) == (unit_owner_id is None):
            raise ValueError("Payment profile selection requires exactly one destination")
        if building_id is not None:
            model, row_id, fingerprint = Building, building_id, Building.iban_hmac
        else:
            model, row_id, fingerprint = UnitOwner, unit_owner_id, UnitOwner.payout_iban_hmac
        # An UPDATE acquires the writer lock on SQLite as well as a row lock on server databases.
        statement = (
            update(model)
            .where(model.id == row_id, model.organization_id == organization_id,
                   model.is_active.is_(True), fingerprint == destination_hmac)
            .values({fingerprint: fingerprint, model.updated_at: model.updated_at})
        )
        return self.session.execute(statement).rowcount == 1

    def replace_payment_profiles(
        self, records: Sequence[PaymentProfileRecord], *, organization_id: int,
        payment_domain: str, currency: str, building_id: int | None, unit_owner_id: int | None,
    ) -> None:
        target = (organization_id, payment_domain, currency, building_id, unit_owner_id)
        if any((r.organization_id, r.payment_domain, r.currency, r.building_id, r.unit_owner_id) != target
               for r in records):
            raise ValueError("Payment profile is outside the replacement scope")
        statement = self._payment_profiles(
            organization_id=organization_id, payment_domain=payment_domain, currency=currency,
            building_id=building_id, unit_owner_id=unit_owner_id,
        )
        existing = {row.method: row for row in self.session.scalars(statement)}
        for record in records:
            row = existing.pop(record.method, None)
            if row is None:
                self.create_payment_profile(record)
            else:
                row.beneficiary_name = record.beneficiary_name
                row.destination_hmac = record.destination_hmac
                row.static_qr_encrypted = record.static_qr_encrypted
                row.approved_by_user_id = record.approved_by_user_id
                row.approved_at = record.approved_at
        for row in existing.values():
            self.session.delete(row)
        self.session.flush()

    def list_settlements(
        self, rent_charge_payer_id: int, *, organization_id: int
    ) -> list[RentSettlementRecord]:
        stmt = select(RentSettlement).where(
            RentSettlement.organization_id == organization_id,
            RentSettlement.rent_charge_payer_id == rent_charge_payer_id,
        )
        return self._list(
            stmt.order_by(RentSettlement.effective_at, RentSettlement.id), RentSettlementRecord
        )

    def list_settlements_by_charge_ids(
        self, rent_charge_ids: Sequence[int], *, organization_id: int
    ) -> list[RentSettlementRecord]:
        if not rent_charge_ids:
            return []
        stmt = (
            select(RentSettlement)
            .join(RentChargePayer, RentChargePayer.id == RentSettlement.rent_charge_payer_id)
            .where(
                RentSettlement.organization_id == organization_id,
                RentChargePayer.organization_id == organization_id,
                RentChargePayer.rent_charge_id.in_(rent_charge_ids),
            )
        )
        return self._list(
            stmt.order_by(RentSettlement.effective_at, RentSettlement.id), RentSettlementRecord
        )

    def list_open_payer_balances(
        self, rent_charge_ids: Sequence[int], *, organization_id: int
    ) -> dict[int, Decimal]:
        if not rent_charge_ids:
            return {}
        stmt = (
            select(RentChargePayer.id, RentChargePayer.amount_responsible, RentSettlement.amount)
            .outerjoin(
                RentSettlement,
                and_(
                    RentSettlement.rent_charge_payer_id == RentChargePayer.id,
                    RentSettlement.organization_id == RentChargePayer.organization_id,
                ),
            )
            .where(
                RentChargePayer.organization_id == organization_id,
                RentChargePayer.rent_charge_id.in_(rent_charge_ids),
            )
            .order_by(RentChargePayer.id)
        )
        # Subtract exact Decimal amounts even on databases with floating-point SUM.
        balances: dict[int, Decimal] = {}
        for payer_id, amount_due, settled in self.session.execute(stmt):
            balance = balances.get(payer_id, amount_due)
            balances[payer_id] = balance if settled is None else balance - settled
        return {payer_id: balance for payer_id, balance in balances.items() if balance > 0}

    def list_applied_rent_credit(
        self, rent_charge_ids: Sequence[int], *, organization_id: int,
    ) -> dict[int, Decimal]:
        if not rent_charge_ids:
            return {}
        reversal = aliased(CreditEntry)
        statement = (
            select(CreditEntry.id, CreditEntry.rent_charge_payer_id, CreditEntry.amount, reversal.amount)
            .join(RentChargePayer, and_(
                RentChargePayer.id == CreditEntry.rent_charge_payer_id,
                RentChargePayer.organization_id == CreditEntry.organization_id,
            ))
            .join(CreditSource, and_(
                CreditSource.id == CreditEntry.credit_source_id,
                CreditSource.organization_id == CreditEntry.organization_id,
            ))
            .outerjoin(Payment, and_(
                Payment.id == CreditSource.payment_id, Payment.organization_id == CreditSource.organization_id,
            ))
            .outerjoin(reversal, and_(
                reversal.reverses_entry_id == CreditEntry.id,
                reversal.organization_id == CreditEntry.organization_id,
                reversal.entry_type == "reversal",
            ))
            .where(
                CreditEntry.organization_id == organization_id,
                CreditEntry.entry_type == "application",
                CreditEntry.target_type == "rent_charge_payer",
                RentChargePayer.rent_charge_id.in_(rent_charge_ids),
                CreditSource.reverses_source_id.is_(None),
                or_(CreditSource.payment_id.is_(None), Payment.verification_status == "verified"),
            )
        )
        totals: dict[int, Decimal] = {}
        seen_entries: set[int] = set()
        for entry_id, payer_id, amount, reversed_amount in self.session.execute(statement):
            if entry_id not in seen_entries:
                totals[payer_id] = totals.get(payer_id, Decimal(0)) + amount
                seen_entries.add(entry_id)
            if reversed_amount is not None:
                totals[payer_id] -= reversed_amount
        return totals

    @staticmethod
    def _review_scope(organization_id: int, lease_id: int) -> Select:
        return select(RentReviewProposal).where(
            RentReviewProposal.organization_id == organization_id,
            RentReviewProposal.lease_id == lease_id,
        )

    def create_review_proposal(self, record: RentReviewProposalRecord) -> RentReviewProposalRecord:
        if not self._lock_lease(record.organization_id, Lease.id == record.lease_id):
            raise ValueError("lease is outside the ledger scope")
        query = self._review_scope(record.organization_id, record.lease_id).where(
            RentReviewProposal.rent_term_id == record.rent_term_id,
            RentReviewProposal.review_date == record.review_date,
            RentReviewProposal.data_version == record.data_version,
        )
        existing = self.session.scalar(query)
        if existing is not None:
            return _to_record(RentReviewProposalRecord, existing)

        terms = select(LeaseRentTerm.id).where(
            LeaseRentTerm.organization_id == record.organization_id,
            LeaseRentTerm.lease_id == record.lease_id,
        )
        self._require_reference(terms.where(LeaseRentTerm.id == record.rent_term_id), "rent term")
        if record.new_term_id is not None:
            self._require_reference(terms.where(LeaseRentTerm.id == record.new_term_id), "new rent term")
        return _insert(self.session, RentReviewProposal, record)

    def get_review_proposal_by_uuid(
        self, public_uuid: str, *, organization_id: int, lease_id: int
    ) -> RentReviewProposalRecord | None:
        query = self._review_scope(organization_id, lease_id).where(
            RentReviewProposal.public_uuid == public_uuid
        )
        row = self.session.scalar(query)
        return None if row is None else _to_record(RentReviewProposalRecord, row)

    def save_review_decision(self, record: RentReviewProposalRecord) -> None:
        """Only change decision fields on an open proposal under the caller's lease lock."""
        if record.decision == "pending":
            raise ValueError("A decision is required")
        row = self.session.scalar(self._review_scope(record.organization_id, record.lease_id).where(
            RentReviewProposal.public_uuid == record.public_uuid,
            RentReviewProposal.rent_term_id == record.rent_term_id,
            RentReviewProposal.data_version == record.data_version,
            RentReviewProposal.decision.in_(("pending", "deferred")),
        ))
        if row is None:
            raise ValueError("Review is outside the lease scope or already closed")
        for name in ("decision", "decided_by_user_id", "decided_at", "decision_reason", "new_term_id"):
            setattr(row, name, getattr(record, name))
        self.session.flush()

    def list_review_proposals(
        self, *, organization_id: int, lease_id: int
    ) -> list[RentReviewProposalRecord]:
        query = self._review_scope(organization_id, lease_id).order_by(
            RentReviewProposal.review_date, RentReviewProposal.id
        )
        return self._list(query, RentReviewProposalRecord)

    def list_review_proposals_by_lease_ids(
        self, *, organization_id: int, lease_ids: Sequence[int]
    ) -> list[RentReviewProposalRecord]:
        unique_ids = tuple(dict.fromkeys(lease_ids))
        if not unique_ids:
            return []
        query = (
            select(RentReviewProposal)
            .where(
                RentReviewProposal.organization_id == organization_id,
                RentReviewProposal.lease_id.in_(unique_ids),
            )
            .order_by(RentReviewProposal.lease_id, RentReviewProposal.review_date, RentReviewProposal.id)
        )
        return self._list(query, RentReviewProposalRecord)
