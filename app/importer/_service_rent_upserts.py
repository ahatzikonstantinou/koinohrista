"""Restore portable rent ledger records in the caller's workbook transaction."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import fields
from decimal import Decimal
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.db.models.building import Apartment, Building, Lease, LeasePayer, UnitOwner
from app.db.models.ledger import Payment, PaymentAllocation
from app.db.models.rent import (
    DepositMovement, LeaseRentTerm, PaymentProfile, RentCharge, RentChargeBeneficiary,
    RentChargePayer, RentSettlement,
)
from app.domain.building import LeasePayerRecord
from app.domain.ledger import PaymentAllocationRecord, PaymentRecord
from app.domain.rent import (
    DepositMovementRecord, LeaseRentTermRecord, RentChargeBeneficiaryRecord, RentChargePayerRecord,
    RentChargeRecord, RentSettlementRecord,
)
from app.importer._service_guards import (
    ZERO_ENUMERATION_ERROR_MSG, AuthorizedImportContext, ImportAuthorizationError, ImportValidationError,
)
from app.importer.schema import RENT_LEDGER_SHEETS, WorkbookBundle, exchange_rent_snapshot
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository

_MODELS = {
    "lease_rent_terms": LeaseRentTerm,
    "lease_payers": LeasePayer,
    "rent_charges": RentCharge,
    "rent_charge_payers": RentChargePayer,
    "rent_charge_beneficiaries": RentChargeBeneficiary,
    "rent_payments": Payment,
    "rent_payment_allocations": PaymentAllocation,
    "rent_settlements": RentSettlement,
    "deposit_movements": DepositMovement,
}
_REFERENCES = {
    "lease_uuid": Lease,
    "lease_payer_uuid": LeasePayer,
    "rent_term_uuid": LeaseRentTerm,
    "rent_charge_uuid": RentCharge,
    "rent_charge_payer_uuid": RentChargePayer,
    "beneficiary_uuid": UnitOwner,
    "payment_uuid": Payment,
    "rent_settlement_uuid": RentSettlement,
    "target_uuid": RentCharge,
}
_STRUCTURAL_ERROR = "Μη έγκυρο UUID ή ασύμβατη σύνδεση στο καθολικό ενοικίου."
_CONFLICT = "Η εγγραφή ενοικίου με το ίδιο UUID έχει διαφορετικά στοιχεία."
_NON_PORTABLE_FIELDS = {
    "id", "created_at", "updated_at", "user_id", "actor_user_id", "idempotency_operation",
    "idempotency_key", "receipt_document_path", "actual_payer",
}


def _require(condition: bool, message: str = _STRUCTURAL_ERROR) -> None:
    if not condition:
        raise ImportValidationError(message)


def _values(row, *excluded: str) -> dict:
    """Copy shared row fields, leaving translated fields to the caller."""
    return {field.name: getattr(row, field.name) for field in fields(row) if field.name not in excluded}


def protect_replace_scope(session: Session, org_id: int, building_uuid: str | None, *, lock: bool = False) -> None:
    """Keep the destructive property replace operation away from existing private ledgers."""
    buildings = select(Building.id).where(Building.organization_id == org_id)
    if building_uuid is not None:
        buildings = buildings.where(Building.public_uuid == building_uuid)
    apartments = select(Apartment.id).where(Apartment.building_id.in_(buildings))
    leases = select(Lease.id).where(Lease.apartment_id.in_(apartments))
    owners = select(UnitOwner.id).where(UnitOwner.apartment_id.in_(apartments))
    if lock:
        session.execute(update(Lease).where(
            Lease.organization_id == org_id, Lease.apartment_id.in_(apartments),
        ).values(updated_at=Lease.updated_at).execution_options(synchronize_session=False))
    blockers = (
        select(LeaseRentTerm.id).where(LeaseRentTerm.lease_id.in_(leases)),
        select(RentCharge.id).where(RentCharge.lease_id.in_(leases)),
        select(DepositMovement.id).where(DepositMovement.lease_id.in_(leases)),
        select(Payment.id).where(Payment.building_id.in_(buildings), Payment.payment_domain == "rent"),
        select(PaymentProfile.id).where(or_(
            PaymentProfile.building_id.in_(buildings), PaymentProfile.unit_owner_id.in_(owners),
        )),
    )
    _require(
        not any(session.scalar(query.limit(1)) is not None for query in blockers),
        "Το επιλεγμένο εύρος περιέχει ιστορικό ενοικίων ή προφίλ πληρωμών που εμποδίζει "
        "την αντικατάσταση. Για καθαρή δοκιμή, εισαγάγετε το αρχείο σε ξεχωριστή κενή βάση. "
        "Για ενημέρωση των υπαρχόντων δεδομένων, επιλέξτε συγχώνευση.",
    )


class RentWorkbookImport:
    """Resolve public references in the authorized scope and preserve issued records on replay."""

    def __init__(self, session: Session, auth: AuthorizedImportContext) -> None:
        self.session = session
        self.auth = auth
        self.org_id = auth.org.id
        self.rent = SQLAlchemyRentRepository(session)
        self.buildings = SQLAlchemyBuildingRepository(session)
        self.ledger = SQLAlchemyLedgerRepository(session)
        self.rows: dict[tuple[type, str], object] = {}
        self.lease_ids: set[int] = set()

    def _find(self, model, uuid):
        key = (model, uuid)
        if key not in self.rows:
            row = self.session.scalar(select(model).where(
                model.organization_id == self.org_id, model.public_uuid == uuid,
            ))
            if row is not None:
                self._check_scope(row)
                self.rows[key] = row
        return self.rows.get(key)

    def _get(self, model, uuid):
        row = self._find(model, uuid)
        _require(row is not None)
        return row

    def _lease(self, row) -> Lease | None:
        if isinstance(row, Lease):
            return row
        if isinstance(row, DepositMovement):
            return self.session.get(Lease, row.lease_id)
        if isinstance(row, (LeasePayer, LeaseRentTerm, RentCharge, Payment)):
            return row.lease
        if isinstance(row, (RentChargeBeneficiary, RentChargePayer)):
            return row.rent_charge.lease
        if isinstance(row, RentSettlement):
            return row.rent_charge_payer.rent_charge.lease
        return row.payment.lease if isinstance(row, PaymentAllocation) else None

    def _check_scope(self, row) -> None:
        lease = self._lease(row)
        if lease is not None:
            self.lease_ids.add(lease.id)
        apartment = lease.apartment if lease is not None else (
            row.payment.apartment if isinstance(row, PaymentAllocation) else row.apartment
        )
        allowed_apartments = self.auth.allowed_apartment_uuids
        allowed_buildings = self.auth.allowed_building_uuids
        if (
            apartment.organization_id != self.org_id
            or (allowed_apartments is not None and apartment.public_uuid not in allowed_apartments)
            or (allowed_buildings is not None and apartment.building.public_uuid not in allowed_buildings)
        ):
            raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)

    def validate_references(self, bundle: WorkbookBundle, *, active_role: str, lock: bool = False) -> None:
        if active_role == "building_admin":
            raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)

        staged = {
            Lease: {row.public_uuid for row in bundle.leases if row.public_uuid},
            UnitOwner: {row.public_uuid for row in bundle.owners if row.public_uuid},
        }
        for field, _ in RENT_LEDGER_SHEETS.values():
            rows = getattr(bundle, field)
            uuids = {row.public_uuid for row in rows}
            _require(len(uuids) == len(rows))
            staged[_MODELS[field]] = uuids

        for field, _ in RENT_LEDGER_SHEETS.values():
            for row in getattr(bundle, field):
                self._check_uuid(row.public_uuid)
                self._find(_MODELS[field], row.public_uuid)
                for name, model in _REFERENCES.items():
                    uuid = getattr(row, name, None)
                    if uuid is not None:
                        self._check_uuid(uuid)
                        _require(self._find(model, uuid) is not None or uuid in staged.get(model, ()))
        if lock and self.lease_ids:
            self.session.execute(update(Lease).where(
                Lease.organization_id == self.org_id, Lease.id.in_(self.lease_ids),
            ).values(updated_at=Lease.updated_at).execution_options(synchronize_session=False))

    @staticmethod
    def _check_uuid(uuid: str) -> None:
        try:
            canonical = str(UUID(uuid))
        except (ValueError, AttributeError) as exc:
            raise ImportValidationError(_STRUCTURAL_ERROR) from exc
        _require(canonical == uuid)

    def _save(self, model, record, create) -> bool:
        existing = self._find(model, record.public_uuid)
        if existing is None:
            create(record)
            return True
        for field in fields(record):
            name = field.name
            if name in _NON_PORTABLE_FIELDS:
                continue
            actual, expected = getattr(existing, name), getattr(record, name)
            if name.endswith("snapshot"):
                actual = exchange_rent_snapshot(actual)
            elif name == "receipt_file_metadata_flag":
                actual = "printed" if actual == "printed" else None
            _require(actual == expected, _CONFLICT)
        return False

    def write(self, bundle: WorkbookBundle, counts: dict[str, int]) -> None:
        new_charges = set()
        writers = (
            ("lease_rent_terms", self._term),
            ("lease_payers", self._payer),
            ("rent_charges", self._charge),
            ("rent_charge_payers", self._share),
            ("rent_charge_beneficiaries", self._beneficiary),
            ("rent_payments", self._payment),
            ("rent_payment_allocations", self._allocation),
        )
        for field, write in writers:
            for row in getattr(bundle, field):
                if write(row):
                    counts[f"{field}_created"] += 1
                    if field == "rent_payments":
                        counts["payments_created"] += 1
                    if field == "rent_charges":
                        new_charges.add(row.public_uuid)

        for uuid in {row.payment_uuid for row in bundle.rent_payment_allocations}:
            payment = self._get(Payment, uuid)
            allocated = sum(line.allocated_amount for line in self.ledger.list_allocations_for_payment(
                payment.id, organization_id=self.org_id,
            ))
            _require(allocated <= payment.amount_base, "Οι κατανομές υπερβαίνουν το ποσό της είσπραξης.")

        offsets = {row.rent_settlement_uuid: row for row in bundle.deposit_movements if row.rent_settlement_uuid}
        for row in bundle.rent_settlements:
            if self._settlement(row, offsets.get(row.public_uuid)):
                counts["rent_settlements_created"] += 1
                if row.settlement_type == "deposit_offset":
                    counts["deposit_movements_created"] += 1

        leases_with_movements = set()
        for row in bundle.deposit_movements:
            lease = self._get(Lease, row.lease_uuid)
            if self._movement(row, lease):
                counts["deposit_movements_created"] += 1
            leases_with_movements.add(lease.id)
        for lease_id in leases_with_movements:
            _require(
                self.rent.get_confirmed_deposit_balance(organization_id=self.org_id, lease_id=lease_id) >= 0,
                "Οι χρεώσεις εγγύησης υπερβαίνουν το επιβεβαιωμένο υπόλοιπο.",
            )
        self._check_charge_balances(bundle, new_charges)

    def _check_charge_balances(self, bundle: WorkbookBundle, new_charges: set[str]) -> None:
        uuids = new_charges | {row.rent_charge_uuid for row in bundle.rent_charge_payers}
        for rows in (bundle.rent_payment_allocations, bundle.rent_settlements):
            uuids.update(self._get(RentChargePayer, row.rent_charge_payer_uuid).rent_charge.public_uuid for row in rows)
        charges = {charge.id: charge for charge in (self._get(RentCharge, uuid) for uuid in uuids)}
        if not charges:
            return
        shares = self.rent.list_charge_payers_by_charge_ids(tuple(charges), organization_id=self.org_id)
        amounts = defaultdict(Decimal)
        collected = defaultdict(Decimal)
        increases = defaultdict(Decimal)
        for payment, line in self.rent.list_payments_by_charge_ids(tuple(charges), organization_id=self.org_id):
            if payment.verification_status == "verified":
                collected[line.rent_charge_payer_id] += line.allocated_amount
        for settlement in self.rent.list_settlements_by_charge_ids(tuple(charges), organization_id=self.org_id):
            if settlement.amount < 0:
                increases[settlement.rent_charge_payer_id] -= settlement.amount
            elif settlement.settlement_type != "correction":
                # A later reducing correction can legitimately leave the share overpaid.
                collected[settlement.rent_charge_payer_id] += settlement.amount
        for share in shares:
            amounts[share.rent_charge_id] += share.amount_responsible
            _require(
                collected[share.id] <= share.amount_responsible + increases[share.id],
                "Οι εισπράξεις και οι τακτοποιήσεις υπερβαίνουν τη χρέωση του υποχρέου.",
            )
        for charge in charges.values():
            assigned = amounts[charge.id]
            _require(
                assigned <= charge.amount_due and (charge.public_uuid not in new_charges or assigned == charge.amount_due),
                "Τα μερίδια υποχρέων δεν συμφωνούν με το ποσό της χρέωσης ενοικίου.",
            )

    def _term(self, row) -> bool:
        lease = self._get(Lease, row.lease_uuid)
        record = LeaseRentTermRecord(
            organization_id=self.org_id, lease_id=lease.id,
            **_values(row, "lease_uuid", "snapshot"), snapshot=exchange_rent_snapshot(row.snapshot),
        )
        return self._save(LeaseRentTerm, record, self.rent.create_rent_term)

    def _payer(self, row) -> bool:
        lease = self._get(Lease, row.lease_uuid)
        record = LeasePayerRecord(
            organization_id=self.org_id, lease_id=lease.id, preferred_currency=row.currency,
            **_values(row, "lease_uuid", "currency"),
        )
        return self._save(LeasePayer, record, self.buildings.create_lease_payer)

    def _charge(self, row) -> bool:
        lease = self._get(Lease, row.lease_uuid)
        term = self._get(LeaseRentTerm, row.rent_term_uuid) if row.rent_term_uuid is not None else None
        _require(term is None or (term.lease_id == lease.id and term.currency == row.currency))
        record = RentChargeRecord(
            organization_id=self.org_id, lease_id=lease.id, rent_term_id=term.id if term else None,
            calculation_snapshot=exchange_rent_snapshot(row.snapshot),
            **_values(row, "lease_uuid", "rent_term_uuid", "snapshot"),
        )
        return self._save(RentCharge, record, self.rent.create_rent_charge)

    def _share(self, row) -> bool:
        charge = self._get(RentCharge, row.rent_charge_uuid)
        payer = self._get(LeasePayer, row.lease_payer_uuid)
        _require(row.currency == charge.currency and payer.lease_id == charge.lease_id)
        record = RentChargePayerRecord(
            organization_id=self.org_id, rent_charge_id=charge.id, payer_id=payer.id,
            allocation_snapshot=exchange_rent_snapshot(row.snapshot),
            **_values(row, "rent_charge_uuid", "lease_payer_uuid", "currency", "snapshot"),
        )
        return self._save(RentChargePayer, record, self.rent.create_charge_payer)

    def _beneficiary(self, row) -> bool:
        charge = self._get(RentCharge, row.rent_charge_uuid)
        owner = self._get(UnitOwner, row.beneficiary_uuid)
        _require(row.currency == charge.currency and owner.apartment_id == charge.lease.apartment_id)
        record = RentChargeBeneficiaryRecord(
            organization_id=self.org_id, rent_charge_id=charge.id, beneficiary_id=owner.id,
            beneficiary_snapshot=exchange_rent_snapshot(row.snapshot),
            **_values(row, "rent_charge_uuid", "beneficiary_uuid", "currency", "snapshot"),
        )
        return self._save(RentChargeBeneficiary, record, self.rent.create_charge_beneficiary)

    def _payment(self, row) -> bool:
        lease = self._get(Lease, row.lease_uuid)
        payer = self._get(LeasePayer, row.lease_payer_uuid) if row.lease_payer_uuid is not None else None
        _require(payer is None or payer.lease_id == lease.id)
        _require(row.amount_base > 0 and row.exchange_rate_to_base > 0)
        record = PaymentRecord(
            organization_id=self.org_id, payment_domain="rent", base_currency=row.currency,
            building_id=lease.apartment.building_id, apartment_id=lease.apartment_id,
            lease_id=lease.id, lease_payer_id=payer.id if payer else None,
            receipt_file_metadata_flag="printed" if row.receipt_printed else None,
            **_values(row, "lease_uuid", "lease_payer_uuid", "currency", "receipt_printed"),
        )
        return self._save(Payment, record, self.ledger.create_payment)

    def _allocation(self, row) -> bool:
        payment = self._get(Payment, row.payment_uuid)
        share = self._get(RentChargePayer, row.rent_charge_payer_uuid)
        charge = share.rent_charge
        _require(
            payment.payment_domain == "rent" and payment.lease_id == charge.lease_id
            and payment.lease_payer_id == share.payer_id
            and row.currency == payment.base_currency == charge.currency and row.allocated_amount > 0,
        )
        record = PaymentAllocationRecord(
            organization_id=self.org_id, payment_domain="rent", target_type="rent", payment_id=payment.id,
            rent_charge_payer_id=share.id, lease_payer_id=share.payer_id,
            billing_year=charge.period_start.year, billing_month=charge.period_start.month,
            **_values(row, "payment_uuid", "rent_charge_payer_uuid", "currency"),
        )
        return self._save(PaymentAllocation, record, self.ledger.create_payment_allocation)

    def _settlement(self, row, movement) -> bool:
        share = self._get(RentChargePayer, row.rent_charge_payer_uuid)
        charge = share.rent_charge
        _require(row.currency == charge.currency and row.target_uuid in (None, charge.public_uuid))
        is_offset = row.settlement_type == "deposit_offset"
        _require(row.amount != 0 and (row.amount > 0 or row.settlement_type == "correction"))
        record = RentSettlementRecord(
            organization_id=self.org_id, rent_charge_payer_id=share.id, actor_user_id=self.auth.user.id,
            target_uuid=charge.public_uuid if is_offset else row.target_uuid,
            snapshot=exchange_rent_snapshot(row.snapshot),
            **_values(row, "rent_charge_payer_uuid", "currency", "snapshot", "target_uuid"),
        )
        if not is_offset:
            return self._save(RentSettlement, record, self.rent.create_settlement)

        def create_offset(settlement):
            _require(movement is not None, "Ο συμψηφισμός απαιτεί τη συνδεδεμένη κίνηση εγγύησης.")
            _require(
                movement.movement_type == "deposit_offset" and movement.lease_uuid == charge.lease.public_uuid
                and movement.rent_charge_uuid == charge.public_uuid
                and movement.rent_charge_payer_uuid == share.public_uuid
                and movement.amount == record.amount and movement.currency == charge.currency
                and movement.effective_at == record.effective_at and movement.reason == record.reason,
            )
            self.rent.create_deposit_offset(
                settlement, lease_id=charge.lease_id, movement_public_uuid=movement.public_uuid,
            )

        return self._save(RentSettlement, record, create_offset)

    def _movement(self, row, lease) -> bool:
        _require(row.currency == lease.currency)
        charge = self._get(RentCharge, row.rent_charge_uuid) if row.rent_charge_uuid else None
        share = self._get(RentChargePayer, row.rent_charge_payer_uuid) if row.rent_charge_payer_uuid else None
        settlement = self._get(RentSettlement, row.rent_settlement_uuid) if row.rent_settlement_uuid else None
        record = DepositMovementRecord(
            organization_id=self.org_id, lease_id=lease.id, actor_user_id=self.auth.user.id,
            rent_charge_id=charge.id if charge else None, rent_charge_payer_id=share.id if share else None,
            rent_settlement_id=settlement.id if settlement else None,
            **_values(row, "lease_uuid", "rent_charge_uuid", "rent_charge_payer_uuid", "rent_settlement_uuid"),
        )
        if row.movement_type == "deposit_offset":
            _require(self._find(DepositMovement, row.public_uuid) is not None)
        return self._save(DepositMovement, record, self.rent.create_deposit_movement)
