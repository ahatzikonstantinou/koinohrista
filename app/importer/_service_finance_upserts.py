"""Atomic restoration and validation of §9 finance ledgers (submeters, credits, inter-silo, advances)."""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.building import (
    AllocationProfile,
    Apartment,
    Building,
    Lease,
    LeasePayer,
    MeterReadingSnapshot,
    OilPurchase,
    Submeter,
    SubmeterParticipant,
    UnitOwner,
)
from app.db.models.ledger import (
    AdvanceCommitment,
    AdvanceRequest,
    AdvanceSettlement,
    CommonChargeAssessment,
    CreditEntry,
    CreditSource,
    ExpenseAllocation,
    ExpenseBill,
    InterSiloSettlement,
)
from app.db.models.rent import RentChargeBeneficiary, RentChargePayer
from app.domain.ledger import CreditEntryRecord, ReceivableTargetRef
from app.engines._common import currency_minor_units, quantize_money
from app.engines.advance_engine import is_future_advance_bill
from app.importer._service_guards import (
    ZERO_ENUMERATION_ERROR_MSG,
    AuthorizedImportContext,
    ImportAuthorizationError,
    ImportValidationError,
)
from app.importer.schema import FINANCE_LEDGER_SHEETS, WorkbookBundle
from app.repositories._ledger_mappers import to_expense_bill_record
from app.repositories.finance_repo import SQLAlchemyFinanceRepository

_INVALID_LINK = "Μη έγκυρη σύνδεση στο οικονομικό αρχείο §9."
_CONFLICT = "Η εγγραφή §9 του αρχείου διαφέρει από το υπάρχον οικονομικό ιστορικό."
_ZERO = Decimal("0.0000")
_VALID_READING_TYPES = frozenset({"initial", "estimate", "settlement", "replacement_final", "replacement_initial"})
_BASELINE_READING_TYPES = frozenset({"initial", "replacement_initial"})
_VALID_SOURCE_TYPES = frozenset(
    {"overpayment", "prepayment", "advance_settlement", "third_party_expense", "correction", "opening_balance"}
)
_VALID_ENTRY_TYPES = frozenset({"application", "refund", "reversal"})
_VALID_ADVANCE_STATUSES = frozenset({"draft", "issued", "settled", "cancelled"})
_VALID_CREDIT_SILOS = frozenset({"building", "ownership", "tenancy"})
_VALID_INTER_SILOS = frozenset({"building", "ownership"})

FINANCE_MODELS: dict[str, type] = {
    "submeter_participants": SubmeterParticipant,
    "meter_readings": MeterReadingSnapshot,
    "advance_requests": AdvanceRequest,
    "advance_settlements": AdvanceSettlement,
    "credit_sources": CreditSource,
    "credit_entries": CreditEntry,
    "inter_silo_settlements": InterSiloSettlement,
}

_TARGET_MODELS = {
    "common_charge_assessment": CommonChargeAssessment,
    "expense_allocation": ExpenseAllocation,
    "rent_charge_payer": RentChargePayer,
    "advance_request_payer": AdvanceCommitment,
}


def _require(condition: bool, message: str = _INVALID_LINK) -> None:
    if not condition:
        raise ImportValidationError(message)


def _check_uuid(value: str) -> None:
    try:
        canonical = str(UUID(value))
    except (ValueError, AttributeError) as exc:
        raise ImportValidationError(_INVALID_LINK) from exc
    _require(canonical == value)


def _as_utc(d) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)


def _check_currency_scale(amount: Decimal, currency: str) -> None:
    try:
        currency_minor_units(currency)
        quantize_money(amount, currency=currency)
    except Exception as exc:
        raise ImportValidationError(f"Μη έγκυρο νόμισμα ή ακρίβεια ποσού για '{currency}'.") from exc


def protect_finance_replace_scope(session: Session, org_id: int, building_uuid: str | None) -> None:
    """Block destructive replace_scope when §9 submeter, credit, inter-silo, or advance rows exist."""
    buildings = select(Building.id).where(Building.organization_id == org_id)
    if building_uuid is not None:
        buildings = buildings.where(Building.public_uuid == building_uuid)
    for model in (
        Submeter,
        SubmeterParticipant,
        MeterReadingSnapshot,
        CreditSource,
        InterSiloSettlement,
        AdvanceRequest,
        AdvanceSettlement,
    ):
        found = session.scalar(
            select(model.id).where(model.organization_id == org_id, model.building_id.in_(buildings)).limit(1)
        )
        _require(
            found is None,
            "Το οικονομικό ιστορικό μετρητών, πιστώσεων ή προκαταβολών απαιτεί προσθήκη και ενημέρωση.",
        )


class FinanceWorkbookImport:
    """Validate and atomically restore §9 finance sheets with strict Silo & replay checks."""

    def __init__(self, session: Session, auth: AuthorizedImportContext) -> None:
        self.session = session
        self.auth = auth
        self.org_id = auth.org.id
        self.finance_repo = SQLAlchemyFinanceRepository(session)
        self.cache: dict[tuple[type, str], object] = {}

    def _building(self, item):
        if isinstance(item, Building):
            return item
        if getattr(item, "building_id", None) is not None:
            return self.session.get(Building, item.building_id)
        if getattr(item, "apartment_id", None) is not None:
            return self._building(self.session.get(Apartment, item.apartment_id))
        if getattr(item, "lease_id", None) is not None:
            return self._building(self.session.get(Lease, item.lease_id))
        if isinstance(item, CreditEntry):
            return self._building(item.credit_source)
        if isinstance(item, RentChargePayer):
            return self._building(item.rent_charge.lease)
        if isinstance(item, (ExpenseAllocation, CommonChargeAssessment)):
            return self._building(item.apartment)
        return None

    def _find(self, model, public_uuid: str):
        _check_uuid(public_uuid)
        key = (model, public_uuid)
        if key not in self.cache:
            item = self.session.scalar(
                select(model).where(model.organization_id == self.org_id, model.public_uuid == public_uuid)
            )
            if item is not None:
                bld = self._building(item)
                if self.auth.allowed_building_uuids is not None and (
                    bld is None or bld.public_uuid not in self.auth.allowed_building_uuids
                ):
                    raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)
                apt_uuid = None
                if isinstance(item, Apartment):
                    apt_uuid = item.public_uuid
                elif getattr(item, "apartment_id", None) is not None:
                    apt = self.session.get(Apartment, item.apartment_id)
                    apt_uuid = apt.public_uuid if apt is not None else None
                if self.auth.allowed_apartment_uuids is not None and (
                    apt_uuid is None or apt_uuid not in self.auth.allowed_apartment_uuids
                ):
                    raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)
                self.cache[key] = item
        return self.cache.get(key)

    def _get(self, model, public_uuid: str):
        item = self._find(model, public_uuid)
        _require(item is not None)
        return item

    def _staged_ids(self, bundle: WorkbookBundle) -> dict[type, set[str]]:
        return {
            Building: {r.public_uuid for r in bundle.buildings if r.public_uuid},
            Apartment: {r.public_uuid for r in bundle.apartments if r.public_uuid},
            AllocationProfile: {r.profile_public_uuid for r in bundle.allocation_shares if r.profile_public_uuid},
            Submeter: {r.submeter_uuid for r in bundle.allocation_shares if r.submeter_uuid},
            Lease: {r.public_uuid for r in bundle.leases if r.public_uuid},
            LeasePayer: {r.public_uuid for r in bundle.lease_payers if r.public_uuid},
            UnitOwner: {r.public_uuid for r in bundle.owners if r.public_uuid},
            ExpenseBill: {r.public_uuid for r in bundle.expense_bills if r.public_uuid},
            OilPurchase: {r.public_uuid for r in bundle.oil_purchases if r.public_uuid},
            ExpenseAllocation: {r.public_uuid for r in bundle.expense_allocations if r.public_uuid},
            RentChargePayer: {r.public_uuid for r in bundle.rent_charge_payers if r.public_uuid},
            AdvanceRequest: {r.public_uuid for r in bundle.advance_requests},
            CreditSource: {r.public_uuid for r in bundle.credit_sources},
            CreditEntry: {r.public_uuid for r in bundle.credit_entries},
        }

    def validate(self, bundle: WorkbookBundle, active_role: str) -> None:
        """Validate role/silo access, UUID integrity, and referential consistency before writing."""
        role = active_role.strip().lower()
        if bundle.inter_silo_settlements and role != "org_admin":
            raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)
        if (
            bundle.submeter_participants
            or bundle.meter_readings
            or bundle.advance_requests
            or bundle.advance_settlements
        ) and (role not in {"org_admin", "building_admin"} or self.auth.ownership_silo_only):
            raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)
        if (bundle.credit_sources or bundle.credit_entries) and (
            role not in {"org_admin", "building_admin"} and not self.auth.ownership_silo_only
        ):
            raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)

        staged = self._staged_ids(bundle)
        ref_map = {
            "building_uuid": Building,
            "apartment_uuid": Apartment,
            "profile_uuid": AllocationProfile,
            "allocation_profile_uuid": AllocationProfile,
            "submeter_uuid": Submeter,
            "lease_uuid": Lease,
            "lease_payer_uuid": LeasePayer,
            "unit_owner_uuid": UnitOwner,
            "beneficiary_unit_owner_uuid": UnitOwner,
            "expense_bill_uuid": ExpenseBill,
            "oil_purchase_uuid": OilPurchase,
            "credit_source_uuid": CreditSource,
            "advance_request_uuid": AdvanceRequest,
        }

        def _exists(model, uuid_val: str) -> bool:
            return self._find(model, uuid_val) is not None or uuid_val in staged.get(model, ())

        for field_name, _ in FINANCE_LEDGER_SHEETS.values():
            rows = getattr(bundle, field_name)
            seen: set[str] = set()
            for row in rows:
                _check_uuid(row.public_uuid)
                _require(row.public_uuid not in seen, "Εντοπίστηκε διπλό UUID στο φύλλο §9.")
                seen.add(row.public_uuid)
                self._find(FINANCE_MODELS[field_name], row.public_uuid)
                for attr, model in ref_map.items():
                    val = getattr(row, attr, None)
                    if val is not None:
                        _require(_exists(model, val))

        seen_participants: set[tuple[str, str]] = set()
        for row in bundle.submeter_participants:
            pair = (row.profile_uuid, row.apartment_uuid)
            _require(pair not in seen_participants, "Διπλό μέλος υπομετρητή στο ίδιο προφίλ.")
            seen_participants.add(pair)

        for row in bundle.meter_readings:
            _require(row.reading_type in _VALID_READING_TYPES)
            _require(row.reading_value >= _ZERO)
            _require(row.reading_type not in _BASELINE_READING_TYPES or row.expense_bill_uuid is None)

        settled_by_req = {s.advance_request_uuid: s for s in bundle.advance_settlements}
        seen_settle_reqs: set[str] = set()
        bill_requests: dict[str, str] = {}
        seen_settle_oils: set[str] = set()
        for row in bundle.advance_settlements:
            _require(row.actual_amount > _ZERO and row.collected_amount >= _ZERO)
            _check_currency_scale(row.actual_amount, row.currency)
            has_bill = row.expense_bill_uuid is not None
            has_oil = row.oil_purchase_uuid is not None
            _require(has_bill or has_oil, "Η εκκαθάριση προκαταβολής απαιτεί δαπάνη ή αγορά.")
            _require(row.advance_request_uuid not in seen_settle_reqs, "Διπλή εκκαθάριση προκαταβολής.")
            seen_settle_reqs.add(row.advance_request_uuid)
            if has_bill:
                assert row.expense_bill_uuid is not None
                _require(row.expense_bill_uuid not in bill_requests, "Η δαπάνη έχει ήδη συνδεθεί.")
                bill_requests[row.expense_bill_uuid] = row.advance_request_uuid
            if has_oil:
                assert row.oil_purchase_uuid is not None
                _require(row.oil_purchase_uuid not in seen_settle_oils, "Η αγορά πετρελαίου έχει ήδη συνδεθεί.")
                seen_settle_oils.add(row.oil_purchase_uuid)

        for row in bundle.advance_requests:
            _require(row.status in _VALID_ADVANCE_STATUSES and row.total_amount > _ZERO and row.title.strip())
            _require(1 <= row.billing_month <= 12)
            _check_currency_scale(row.total_amount, row.currency)
            if row.expense_bill_uuid:
                _require(row.status != "cancelled")
                settlement = settled_by_req.get(row.public_uuid)
                _require(settlement is None or settlement.expense_bill_uuid == row.expense_bill_uuid)
                _require(
                    bill_requests.setdefault(row.expense_bill_uuid, row.public_uuid) == row.public_uuid,
                    "Η δαπάνη έχει ήδη συνδεθεί.",
                )
            if row.status == "settled" and row.public_uuid not in settled_by_req:
                existing = self._find(AdvanceRequest, row.public_uuid)
                _require(existing is not None and existing.status == "settled")

        for row in bundle.credit_sources:
            _require(row.source_type in _VALID_SOURCE_TYPES and row.silo in _VALID_CREDIT_SILOS)
            _require(row.amount > _ZERO and row.apartment_uuid is not None)
            _check_currency_scale(row.amount, row.currency)
            if self.auth.ownership_silo_only and row.silo != "ownership":
                raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)
            if row.beneficiary_type == "building":
                _require(row.beneficiary_unit_owner_uuid is None)
            else:
                _require(row.beneficiary_type == "unit_owner" and row.beneficiary_unit_owner_uuid is not None)
            has_tenant = row.lease_payer_uuid is not None or row.lease_uuid is not None
            has_owner = row.unit_owner_uuid is not None
            _require(has_tenant != has_owner, "Η πηγή πίστωσης απαιτεί έναν μοναδικό υπόχρεο.")
            if has_tenant:
                _require(row.lease_uuid is not None and row.lease_payer_uuid is not None)

        for row in bundle.credit_entries:
            _require(row.entry_type in _VALID_ENTRY_TYPES and row.amount > _ZERO)
            _check_currency_scale(row.amount, row.currency)
            if row.entry_type == "application":
                _require(row.target_type in _TARGET_MODELS and row.target_uuid is not None)
                t_model = _TARGET_MODELS[row.target_type]
                _require(_exists(t_model, row.target_uuid))
            else:
                _require(row.target_type is None and row.target_uuid is None)

        for row in bundle.inter_silo_settlements:
            _require(row.source_silo in _VALID_INTER_SILOS and row.target_silo in _VALID_INTER_SILOS)
            _require(row.source_silo != row.target_silo and row.amount > _ZERO)
            _check_currency_scale(row.amount, row.currency)
            _require(row.target_type in _TARGET_MODELS, "Μη έγκυρος στόχος συμψηφισμού τομέων.")
            _require(_exists(_TARGET_MODELS[row.target_type], row.target_uuid))

    def _match_inter_silo_entry_uuids(
        self, bundle: WorkbookBundle
    ) -> tuple[dict[str, str], set[str]]:
        """Pair exported inter-silo settlements 1-to-1 with their linked CreditEntryRow UUIDs."""
        queues: dict[tuple[object, ...], deque[str]] = defaultdict(deque)
        for entry_row in bundle.credit_entries:
            if entry_row.entry_type != "application" or entry_row.target_type is None:
                continue
            key = (
                entry_row.credit_source_uuid,
                entry_row.target_type,
                entry_row.target_uuid,
                entry_row.currency,
                entry_row.amount,
                entry_row.effective_date,
            )
            queues[key].append(entry_row.public_uuid)
        entry_uuid_by_settlement: dict[str, str] = {}
        consumed_entry_uuids: set[str] = set()
        for row in bundle.inter_silo_settlements:
            key = (
                row.credit_source_uuid,
                row.target_type,
                row.target_uuid,
                row.currency,
                row.amount,
                row.settlement_date,
            )
            if queues.get(key):
                matched_uuid = queues[key].popleft()
                entry_uuid_by_settlement[row.public_uuid] = matched_uuid
                consumed_entry_uuids.add(matched_uuid)
        return entry_uuid_by_settlement, consumed_entry_uuids

    def _assert_replay(self, existing, expected: dict) -> None:
        for key, value in expected.items():
            _require(getattr(existing, key) == value, _CONFLICT)

    def write(self, bundle: WorkbookBundle, counts: dict[str, int]) -> None:
        """Persist §9 finance sheets in dependency order without creating duplicate purchases/credits."""
        for row in bundle.submeter_participants:
            if self._write_participant(row):
                counts["submeter_participants_created"] += 1
        for row in bundle.meter_readings:
            if self._write_reading(row):
                counts["meter_readings_created"] += 1

        settlements_by_req = {s.advance_request_uuid: s for s in bundle.advance_settlements}
        for row in bundle.advance_requests:
            if self._write_advance_request(row, settlements_by_req.get(row.public_uuid)):
                counts["advance_requests_created"] += 1
        for row in bundle.advance_settlements:
            if self._write_advance_settlement(row):
                counts["advance_settlements_created"] += 1

        for row in bundle.credit_sources:
            if self._write_credit_source(row):
                counts["credit_sources_created"] += 1
        entry_uuid_by_settlement, consumed_entry_uuids = self._match_inter_silo_entry_uuids(bundle)
        for row in bundle.inter_silo_settlements:
            if self._write_inter_silo(
                row, linked_entry_uuid=entry_uuid_by_settlement.get(row.public_uuid)
            ):
                counts["inter_silo_settlements_created"] += 1
        for row in bundle.credit_entries:
            if row.public_uuid in consumed_entry_uuids:
                continue
            if self._write_credit_entry(row):
                counts["credit_entries_created"] += 1

    def _write_participant(self, row) -> bool:
        profile = self._get(AllocationProfile, row.profile_uuid)
        apt = self._get(Apartment, row.apartment_uuid)
        _require(profile.allocation_method == "submeter" and profile.building_id == apt.building_id)
        existing = self._find(SubmeterParticipant, row.public_uuid)
        if existing is not None:
            self._assert_replay(existing, {"profile_id": profile.id, "apartment_id": apt.id, "is_active": row.is_active})
            return False
        by_pair = self.session.scalar(
            select(SubmeterParticipant).where(
                SubmeterParticipant.organization_id == self.org_id,
                SubmeterParticipant.profile_id == profile.id,
                SubmeterParticipant.apartment_id == apt.id,
            )
        )
        if by_pair is not None:
            _require(by_pair.is_active == row.is_active, _CONFLICT)
            self.cache[SubmeterParticipant, row.public_uuid] = by_pair
            return False
        meter = self.session.scalar(
            select(Submeter).where(
                Submeter.organization_id == self.org_id,
                Submeter.profile_id == profile.id,
                Submeter.apartment_id == apt.id,
                Submeter.is_active.is_(True),
            )
        )
        item = SubmeterParticipant(
            public_uuid=row.public_uuid,
            organization_id=self.org_id,
            building_id=apt.building_id,
            profile_id=profile.id,
            apartment_id=apt.id,
            meter_id=meter.id if meter is not None else None,
            is_active=row.is_active,
        )
        self.session.add(item)
        self.session.flush()
        self.session.expire(profile, ["submeter_participants"])
        self.cache[SubmeterParticipant, row.public_uuid] = item
        return True

    def _write_reading(self, row) -> bool:
        meter = self._get(Submeter, row.submeter_uuid)
        profile = self._get(AllocationProfile, row.profile_uuid)
        apt = self._get(Apartment, row.apartment_uuid)
        bill = self._get(ExpenseBill, row.expense_bill_uuid) if row.expense_bill_uuid else None
        _require(meter.apartment_id == apt.id and meter.building_id == apt.building_id)
        _require(profile.building_id == apt.building_id)
        _require(meter.profile_id is None or meter.profile_id == profile.id)
        _require(bill is None or bill.building_id == apt.building_id)
        expected = {
            "meter_id": meter.id,
            "apartment_id": apt.id,
            "expense_bill_id": bill.id if bill else None,
            "reading_type": row.reading_type,
            "current_reading": row.reading_value,
            "reading_date": row.reading_date,
        }
        existing = self._find(MeterReadingSnapshot, row.public_uuid)
        if existing is not None:
            self._assert_replay(existing, expected)
            return False
        if bill is not None:
            dup = self.session.scalar(
                select(MeterReadingSnapshot.id).where(
                    MeterReadingSnapshot.expense_bill_id == bill.id,
                    MeterReadingSnapshot.meter_id == meter.id,
                )
            )
            _require(dup is None, _CONFLICT)
        item = MeterReadingSnapshot(
            public_uuid=row.public_uuid,
            organization_id=self.org_id,
            building_id=apt.building_id,
            unit=meter.unit,
            is_frozen=bill is not None,
            notes=row.notes,
            **expected,
        )
        self.session.add(item)
        self.session.flush()
        self.cache[MeterReadingSnapshot, row.public_uuid] = item
        return True

    def _advance_bill(self, bill_uuid, building_id, currency, request_uuid):
        bill = self._get(ExpenseBill, bill_uuid)
        _require(bill.building_id == building_id and bill.silo == "building")
        _require(bill.collection_mode == "standalone" and bill.status != "void")
        _require((bill.currency_original if bill.amount_original is not None else bill.base_currency) == currency)
        other = self.session.scalar(select(AdvanceRequest.id).where(
            AdvanceRequest.organization_id == self.org_id,
            AdvanceRequest.expense_bill_id == bill.id,
            AdvanceRequest.public_uuid != request_uuid,
        ))
        _require(other is None, "Η δαπάνη έχει ήδη συνδεθεί.")
        return bill

    def _write_advance_request(self, row, settlement_row) -> bool:
        bld = self._get(Building, row.building_uuid)
        prof = self._get(AllocationProfile, row.allocation_profile_uuid) if row.allocation_profile_uuid else None
        _require(prof is None or prof.building_id == bld.id)
        existing = self._find(AdvanceRequest, row.public_uuid)
        bill_uuid = row.expense_bill_uuid
        if row.status == "settled" and settlement_row:
            bill_uuid = settlement_row.expense_bill_uuid
        bill = self._advance_bill(bill_uuid, bld.id, row.currency, row.public_uuid) if bill_uuid else None
        if bill and row.status in {"draft", "issued"}:
            _require(is_future_advance_bill(to_expense_bill_record(bill), currency=row.currency))
            _require(bill.allocation_profile_id == (prof.id if prof else None))
            _require(prof is None or prof.allocation_method != "submeter")
            _require(self.session.scalar(select(ExpenseAllocation.id).where(
                ExpenseAllocation.organization_id == self.org_id,
                ExpenseAllocation.expense_bill_id == bill.id,
            )) is None)
        if existing is not None:
            if row.expense_bill_uuid:
                _require(existing.expense_bill_id == bill.id, _CONFLICT)
            self._assert_replay(existing, {
                "building_id": bld.id,
                "allocation_profile_id": prof.id if prof else None,
                "title": row.title.strip(),
                "currency": row.currency,
                "total_requested": row.total_amount,
            })
            return False
        settled_at = _as_utc(settlement_row.settled_date) if row.status == "settled" and settlement_row else None
        oil_id = (
            self._get(OilPurchase, settlement_row.oil_purchase_uuid).id
            if row.status == "settled" and settlement_row and settlement_row.oil_purchase_uuid
            else None
        )
        item = AdvanceRequest(
            public_uuid=row.public_uuid,
            organization_id=self.org_id,
            building_id=bld.id,
            allocation_profile_id=prof.id if prof else None,
            title=row.title.strip(),
            status=row.status,
            currency=row.currency,
            total_requested=row.total_amount,
            due_date=row.due_date,
            issued_at=_as_utc(row.due_date) if row.status in {"issued", "settled"} and row.due_date else None,
            settled_at=settled_at,
            cancelled_at=_as_utc(row.due_date) if row.status == "cancelled" and row.due_date else (
                datetime.now(timezone.utc) if row.status == "cancelled" else None
            ),
            expense_bill_id=bill.id if bill else None,
            purpose_type="other" if bill and oil_id is None else "oil_purchase",
            payer_responsibility=bill.payer_responsibility if bill else "tenant",
            oil_purchase_id=oil_id,
            created_by_user_id=self.auth.user.id,
            notes=row.notes,
        )
        self.session.add(item)
        self.session.flush()
        self.cache[AdvanceRequest, row.public_uuid] = item
        return True

    def _write_advance_settlement(self, row) -> bool:
        req = self._get(AdvanceRequest, row.advance_request_uuid)
        bill = self._advance_bill(
            row.expense_bill_uuid, req.building_id, req.currency, req.public_uuid
        ) if row.expense_bill_uuid else None
        oil = self._get(OilPurchase, row.oil_purchase_uuid) if row.oil_purchase_uuid else None
        _require(row.currency == req.currency)
        _require(req.expense_bill_id is None or (bill is not None and bill.id == req.expense_bill_id))
        _require(req.oil_purchase_id is None or (oil is not None and oil.id == req.oil_purchase_id))
        _require(oil is None or oil.building_id == req.building_id)
        if oil and bill:
            # A purchase settled through an advance uses the request's bill,
            # without a second, independently billed oil purchase.
            _require(req.expense_bill_id == bill.id and oil.expense_bill_id is None)
            _require(oil.total_cost == row.actual_amount and bill.status == "issued")
            _require(bill.origin_type in {"oil_purchase", "advance_settlement"})
        expected = {
            "building_id": req.building_id,
            "advance_request_id": req.id,
            "expense_bill_id": bill.id if bill else None,
            "oil_purchase_id": oil.id if oil else None,
            "currency": row.currency,
            "actual_total_amount": row.actual_amount,
            "collected_total_amount": row.collected_amount,
        }
        existing = self._find(AdvanceSettlement, row.public_uuid)
        if existing is not None:
            self._assert_replay(existing, expected)
            return False
        _require(req.status in {"issued", "settled"}, "Μη έγκυρη κατάσταση προκαταβολής για εκκαθάριση.")
        settled_dt = _as_utc(row.settled_date)
        req.status = "settled"
        req.settled_at = settled_dt
        req.expense_bill_id = bill.id if bill else None
        req.oil_purchase_id = oil.id if oil else None
        if oil:
            req.purpose_type = "oil_purchase"
        item = AdvanceSettlement(
            public_uuid=row.public_uuid,
            organization_id=self.org_id,
            settled_at=settled_dt,
            recorded_by_user_id=self.auth.user.id,
            notes=row.notes,
            **expected,
        )
        self.session.add(item)
        self.session.flush()
        self.cache[AdvanceSettlement, row.public_uuid] = item
        return True

    def _write_credit_source(self, row) -> bool:
        bld = self._get(Building, row.building_uuid)
        apt = self._get(Apartment, row.apartment_uuid)
        _require(apt.building_id == bld.id)
        lease = self._get(Lease, row.lease_uuid) if row.lease_uuid else None
        payer = self._get(LeasePayer, row.lease_payer_uuid) if row.lease_payer_uuid else None
        owner = self._get(UnitOwner, row.unit_owner_uuid) if row.unit_owner_uuid else None
        ben_owner = self._get(UnitOwner, row.beneficiary_unit_owner_uuid) if row.beneficiary_unit_owner_uuid else None
        if payer is not None:
            _require(lease is not None and lease.apartment_id == apt.id and payer.lease_id == lease.id)
            payer_resp, payer_role = "tenant", payer.payer_role
        else:
            assert owner is not None
            _require(owner.apartment_id == apt.id)
            payer_resp, payer_role = "owner", "unit_owner"
        if ben_owner is not None:
            _require(ben_owner.apartment_id == apt.id)
        expected = {
            "building_id": bld.id,
            "apartment_id": apt.id,
            "payer_responsibility": payer_resp,
            "lease_id": lease.id if lease else None,
            "lease_payer_id": payer.id if payer else None,
            "unit_owner_id": owner.id if owner else None,
            "silo": row.silo,
            "beneficiary_type": row.beneficiary_type,
            "beneficiary_unit_owner_id": ben_owner.id if ben_owner else None,
            "source_type": row.source_type,
            "currency": row.currency,
            "original_amount": row.amount,
            "effective_date": row.effective_date,
            "is_restricted": row.is_restricted,
        }
        existing = self._find(CreditSource, row.public_uuid)
        if existing is not None:
            self._assert_replay(existing, expected)
            return False
        item = CreditSource(
            public_uuid=row.public_uuid,
            organization_id=self.org_id,
            payer_role=payer_role,
            recorded_by_user_id=self.auth.user.id,
            notes=row.notes,
            **expected,
        )
        self.session.add(item)
        self.session.flush()
        self.cache[CreditSource, row.public_uuid] = item
        return True

    def _write_credit_entry(self, row) -> bool:
        src = self._get(CreditSource, row.credit_source_uuid)
        _require(row.currency == src.currency)
        target = self._get(_TARGET_MODELS[row.target_type], row.target_uuid) if row.entry_type == "application" else None
        existing = self._find(CreditEntry, row.public_uuid)
        if existing is not None:
            self._assert_replay(existing, {
                "credit_source_id": src.id,
                "entry_type": row.entry_type,
                "currency": row.currency,
                "amount": row.amount,
                "effective_date": row.effective_date,
                "target_type": row.target_type,
            })
            return False
        _require(row.entry_type != "reversal", "Δεν επιτρέπεται εισαγωγή αντιλογισμού χωρίς σύνδεση πηγής.")
        _require(not src.is_restricted, "Δεν επιτρέπεται αυτόματη χρήση δεσμευμένης πίστωσης.")
        available = self.finance_repo.get_credit_source_available_balance(src.id, organization_id=self.org_id)
        _require(row.amount <= available, "Η χρήση πίστωσης υπερβαίνει το διαθέσιμο υπόλοιπο.")
        target_ref = (
            ReceivableTargetRef(
                target_type=row.target_type,
                target_id=target.id,
                target_uuid=row.target_uuid,
                currency=row.currency,
            )
            if target is not None else None
        )
        try:
            self.finance_repo.create_credit_entry(
                CreditEntryRecord(
                    public_uuid=row.public_uuid,
                    organization_id=self.org_id,
                    credit_source_id=src.id,
                    entry_type=row.entry_type,
                    amount=row.amount,
                    currency=row.currency,
                    effective_date=row.effective_date,
                    target=target_ref,
                    recorded_by_user_id=self.auth.user.id,
                    notes=row.notes,
                )
            )
        except ValueError as exc:
            raise ImportValidationError(str(exc)) from exc
        return True

    def _write_inter_silo(self, row, *, linked_entry_uuid: str | None = None) -> bool:
        bld = self._get(Building, row.building_uuid)
        apt = self._get(Apartment, row.apartment_uuid)
        src = self._get(CreditSource, row.credit_source_uuid)
        _require(apt.building_id == bld.id and src.building_id == bld.id and src.apartment_id == apt.id)
        _require(row.currency == src.currency)
        expected = {
            "building_id": bld.id,
            "apartment_id": apt.id,
            "from_silo": row.source_silo,
            "to_silo": row.target_silo,
            "currency": row.currency,
            "amount": row.amount,
            "effective_date": row.settlement_date,
            "cash_status": "settled" if row.cash_settled else "pending",
        }
        existing = self._find(InterSiloSettlement, row.public_uuid)
        if existing is not None:
            self._assert_replay(existing, expected)
            if linked_entry_uuid is not None:
                linked_entry = self._find(CreditEntry, linked_entry_uuid)
                _require(linked_entry is not None and linked_entry.id == existing.credit_entry_id, _CONFLICT)
            return False
        _require(not src.is_restricted, "Δεν επιτρέπεται διατομεακός συμψηφισμός δεσμευμένης πίστωσης.")
        _require(row.target_type in _TARGET_MODELS, "Μη έγκυρος στόχος συμψηφισμού τομέων.")
        target = self._get(_TARGET_MODELS[row.target_type], row.target_uuid)
        available = self.finance_repo.get_credit_source_available_balance(src.id, organization_id=self.org_id)
        _require(row.amount <= available, "Ο συμψηφισμός υπερβαίνει το διαθέσιμο υπόλοιπο πίστωσης.")
        group_uuid = str(uuid4())
        entry_kwargs = {"public_uuid": linked_entry_uuid} if linked_entry_uuid is not None else {}
        try:
            entry = self.finance_repo.create_credit_entry(
                CreditEntryRecord(
                    organization_id=self.org_id,
                    credit_source_id=src.id,
                    entry_type="application",
                    amount=row.amount,
                    currency=row.currency,
                    effective_date=row.settlement_date,
                    target=ReceivableTargetRef(
                        target_type=row.target_type,
                        target_id=target.id,
                        target_uuid=row.target_uuid,
                        currency=row.currency,
                    ),
                    counterpart_ref=group_uuid,
                    recorded_by_user_id=self.auth.user.id,
                    notes=row.notes,
                    **entry_kwargs,
                ),
                allow_inter_silo=True,
            )
        except ValueError as exc:
            raise ImportValidationError(str(exc)) from exc
        to_ben_type = "building" if row.target_silo == "building" else "unit_owner"
        to_ben_owner_id = None
        if to_ben_type == "unit_owner":
            if row.target_type == "expense_allocation":
                to_ben_owner_id = target.beneficiary_unit_owner_id
            elif row.target_type == "rent_charge_payer":
                bens = self.session.scalars(
                    select(RentChargeBeneficiary).where(
                        RentChargeBeneficiary.organization_id == self.org_id,
                        RentChargeBeneficiary.rent_charge_id == target.rent_charge_id,
                    )
                ).all()
                _require(len(bens) == 1, "Ο διατομεακός συμψηφισμός ενοικίου απαιτεί έναν δικαιούχο.")
                to_ben_owner_id = bens[0].beneficiary_id
            _require(to_ben_owner_id is not None)
        item = InterSiloSettlement(
            public_uuid=row.public_uuid,
            organization_id=self.org_id,
            counterpart_group_uuid=group_uuid,
            payer_responsibility=src.payer_responsibility,
            lease_id=src.lease_id,
            lease_payer_id=src.lease_payer_id,
            unit_owner_id=src.unit_owner_id,
            from_beneficiary_type=src.beneficiary_type,
            from_beneficiary_unit_owner_id=src.beneficiary_unit_owner_id,
            to_beneficiary_type=to_ben_type,
            to_beneficiary_unit_owner_id=to_ben_owner_id,
            credit_entry_id=entry.id,
            cash_settled_at=_as_utc(row.settlement_date) if row.cash_settled else None,
            recorded_by_user_id=self.auth.user.id,
            notes=row.notes,
            **expected,
        )
        self.session.add(item)
        self.session.flush()
        self.cache[InterSiloSettlement, row.public_uuid] = item
        return True
