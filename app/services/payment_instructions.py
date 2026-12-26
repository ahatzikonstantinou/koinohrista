"""Resolve approved collection destinations for already-authorized obligations."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal
from unicodedata import category

from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord, UnitOwnerRecord
from app.domain.ledger import ExpenseBillRecord
from app.domain.rent import PaymentProfileRecord, RentChargeRecord
from app.engines import allocate_with_largest_remainder
from app.engines._common import currency_minor_units
from app.iam.crypto import CryptoError, FieldCryptoService
from app.ingestion.validators import validate_rf_reference
from app.repositories.rent_interfaces import RentRepositoryPort
from app.services._qr_svg import render_qr_svg
from app.services.payment_profiles import PaymentProfileDestination, has_valid_iban_checksum, validate_iris_png

PaymentDomain = Literal["common_charges", "rent", "private_bill"]
DestinationStatus = Literal[
    "ready", "missing_destination", "ambiguous_destination", "unverified_destination", "invalid_reference",
]
Destination = BuildingRecord | UnitOwnerRecord

# EPC069-12 v3.1 §2.2 requires BIC for non-EEA SCT participants. The profiles store IBAN only.
# EEA IBAN lengths come from the SWIFT IBAN Registry.
_EEA_IBAN_LENGTHS = {
    "AT": 20, "BE": 16, "BG": 22, "CY": 28, "CZ": 24, "DE": 22, "DK": 18,
    "EE": 20, "ES": 24, "FI": 18, "FR": 27, "GR": 27, "HR": 21, "HU": 28,
    "IE": 22, "IS": 26, "IT": 27, "LI": 21, "LT": 20, "LU": 20, "LV": 21,
    "MT": 31, "NL": 18, "NO": 15, "PL": 28, "PT": 25, "RO": 24, "SE": 24,
    "SI": 19, "SK": 24,
}
_EPC_MAX_BYTES = 331
_EPC_MIN_AMOUNT = Decimal("0.01")
_EPC_MAX_AMOUNT = Decimal("999999999.99")
_QR_DISALLOWED_CHARACTERS = {"Cc", "Cf", "Cs", "Zl", "Zp"}


def _epc_qr(
    *, name: str, iban: str, currency: str, amount: Decimal, reference: str, rf_reference: str | None,
) -> str | None:
    if (
        currency != "EUR" or len(iban) != _EEA_IBAN_LENGTHS.get(iban[:2]) or not has_valid_iban_checksum(iban)
        or not amount.is_finite() or not _EPC_MIN_AMOUNT <= amount <= _EPC_MAX_AMOUNT
    ):
        return None
    formatted = format(amount, ".2f")
    if Decimal(formatted) != amount:
        return None
    # RF references arrive normalized and checked by private_bill. Use exactly one remittance field.
    remittance = rf_reference if rf_reference else reference
    if (
        not name.strip() or len(name) > 70 or len(remittance) > (35 if rf_reference else 140)
        or any(category(char) in _QR_DISALLOWED_CHARACTERS for char in name + remittance)
    ):
        return None
    fields = (
        "BCD", "002", "1", "SCT", "", name, iban, f"EUR{formatted}", "", rf_reference or "",
        "" if rf_reference else remittance,
    )
    payload = "\n".join(fields).rstrip("\n")
    if len(payload.encode("utf-8")) > _EPC_MAX_BYTES:
        return None
    return render_qr_svg(payload, ecc="M", title=name)


@dataclass(frozen=True, slots=True)
class PaymentObligation:
    payment_domain: PaymentDomain
    target_uuid: str
    payer_uuid: str | None
    amount_due: Decimal
    currency: str
    payment_reference: str
    due_date: date | None
    is_overdue: bool


@dataclass(frozen=True, slots=True)
class PaymentInstruction(PaymentObligation):
    status: DestinationStatus
    beneficiary_uuid: str | None = None
    beneficiary_name: str | None = None
    iban_display: str | None = field(default=None, repr=False)
    iban_masked: str | None = None
    rf_reference: str | None = None
    epc_qr_svg: str | None = field(default=None, repr=False)
    iris_qr_png: str | None = field(default=None, repr=False)


class PaymentInstructionService:
    """Request-scoped resolver for a building, apartment and lease in the payer's scope."""

    def __init__(
        self, rent_repo: RentRepositoryPort, *, building: BuildingRecord, apartment: ApartmentRecord,
        lease: LeaseRecord, owners: Sequence[UnitOwnerRecord], crypto: FieldCryptoService | None,
    ) -> None:
        self._rent = rent_repo
        self._building = building
        self._apartment = apartment
        self._lease = lease
        self._owners = {
            owner.id: owner for owner in owners
            if owner.id is not None
            and owner.organization_id == building.organization_id
            and owner.apartment_id == apartment.id
        }
        self._crypto = crypto
        self._profiles: dict[tuple[PaymentDomain, str, str], list[PaymentProfileRecord]] = {}

    def common_charges(self, obligation: PaymentObligation) -> PaymentInstruction:
        return self._resolve(obligation, (self._building,))

    def private_bill(
        self, obligation: PaymentObligation, bill: ExpenseBillRecord,
    ) -> PaymentInstruction:
        if (
            bill.organization_id != self._building.organization_id or bill.building_id != self._building.id
            or bill.apartment_id != self._apartment.id or bill.public_uuid != obligation.target_uuid
            or bill.verification_status != "verified"
            or bill.collection_mode != "standalone" or bill.status != "issued"
            or bill.entry_direction == "refund"
        ):
            return self._instruction(obligation, "missing_destination")
        bill_date = bill.bill_date or date(bill.billing_year, bill.billing_month, 1)
        if bill_date < self._lease.start_date or (self._lease.end_date is not None and bill_date > self._lease.end_date):
            return self._instruction(obligation, "missing_destination")
        eligible_owners = tuple(
            owner for owner in self._owners.values()
            if owner.is_active and owner.ownership_type != "bare_ownership"
            and (owner.valid_from is None or owner.valid_from <= bill_date)
            and (owner.valid_to is None or bill_date <= owner.valid_to)
        )
        if bill.beneficiary_type == "unit_owner":
            if bill.beneficiary_unit_owner_id is not None:
                matched = tuple(o for o in eligible_owners if o.id == bill.beneficiary_unit_owner_id)
                if not matched:
                    return self._instruction(obligation, "missing_destination")
                destinations: tuple[Destination, ...] = matched
            else:
                destinations = eligible_owners
        elif bill.beneficiary_type == "building":
            destinations = (self._building,)
        else:
            destinations = (self._building, *eligible_owners)
        reference = (bill.payment_reference_code or "").strip()
        if reference[:2].upper() == "RF":
            rf = validate_rf_reference(reference, country_code=self._building.country_code)
            if not rf.is_valid:
                return self._instruction(obligation, "invalid_reference")
            return self._resolve(obligation, destinations, rf_reference=rf.normalized_value)
        return self._resolve(obligation, destinations, payment_reference=reference or obligation.payment_reference)

    def rent(self, obligation: PaymentObligation, charge: RentChargeRecord) -> tuple[PaymentInstruction, ...]:
        if (
            charge.id is None or charge.organization_id != self._building.organization_id
            or charge.lease_id != self._lease.id or charge.public_uuid != obligation.target_uuid
            or charge.currency != obligation.currency
        ):
            return (self._instruction(obligation, "missing_destination"),)
        shares = [
            row for row in self._rent.list_charge_beneficiaries(charge.id, organization_id=charge.organization_id)
            if row.amount_expected > 0
        ]
        if not shares:
            return (self._instruction(obligation, "missing_destination"),)
        collector_uuid = shares[0].beneficiary_snapshot.get("collector_uuid")
        if any(row.beneficiary_snapshot.get("collector_uuid") != collector_uuid for row in shares):
            return (self._instruction(obligation, "ambiguous_destination"),)
        if collector_uuid is not None:
            collectors_in_scope = tuple(owner for owner in self._owners.values() if owner.public_uuid == collector_uuid)
            return (self._resolve(obligation, collectors_in_scope),)

        weights = {row.beneficiary_id: row.amount_expected for row in shares}
        if len(weights) != len(shares) or sum(weights.values()) != charge.amount_due or not weights.keys() <= self._owners.keys():
            return (self._instruction(obligation, "ambiguous_destination"),)
        amounts = allocate_with_largest_remainder(
            obligation.amount_due, weights, decimals=currency_minor_units(obligation.currency),
        )
        return tuple(
            self._resolve(obligation, (self._owners[owner_id],), amount_due=amount)
            for owner_id, amount in amounts.items() if amount > 0
        )

    def _resolve(
        self, obligation: PaymentObligation, destinations: Sequence[Destination], *,
        amount_due: Decimal | None = None, payment_reference: str | None = None, rf_reference: str | None = None,
    ) -> PaymentInstruction:
        approved = [
            (destination, profiles)
            for destination in destinations
            if (profiles := self._approved_profiles(obligation, destination))
        ]
        if len(approved) != 1:
            status = "ambiguous_destination" if approved else "missing_destination"
            beneficiary_uuid = destinations[0].public_uuid if len(destinations) == 1 else None
            return self._instruction(obligation, status, amount_due=amount_due, beneficiary_uuid=beneficiary_uuid)

        destination, profiles = approved[0]
        names = {profile.beneficiary_name for profile in profiles}
        if len(names) != 1:
            return self._instruction(
                obligation, "ambiguous_destination", amount_due=amount_due, beneficiary_uuid=destination.public_uuid,
            )
        iban = self._verified_iban(destination, profiles)
        if iban is None:
            return self._instruction(
                obligation, "unverified_destination", amount_due=amount_due, beneficiary_uuid=destination.public_uuid,
            )
        name = next(iter(names))
        amount = obligation.amount_due if amount_due is None else amount_due
        reference = payment_reference or obligation.payment_reference
        methods = {profile.method: profile for profile in profiles}
        has_bank_method = bool(methods.keys() & {"bank_transfer", "epc_sct"})
        epc = _epc_qr(
            name=name, iban=iban, currency=obligation.currency, amount=amount,
            reference=reference, rf_reference=rf_reference,
        ) if "epc_sct" in methods else None
        iris = self._iris_qr(destination, iban, obligation.currency, methods.get("iris_static"))
        return self._instruction(
            obligation, "ready" if has_bank_method or iris else "unverified_destination",
            amount_due=amount, payment_reference=reference, rf_reference=rf_reference,
            beneficiary_uuid=destination.public_uuid, beneficiary_name=name,
            iban=iban if has_bank_method else None, epc_qr_svg=epc, iris_qr_png=iris,
        )

    def _iris_qr(
        self, destination: Destination, iban: str, currency: str, profile: PaymentProfileRecord | None,
    ) -> str | None:
        if self._crypto is None or profile is None or not profile.static_qr_encrypted:
            return None
        if (not PaymentProfileDestination(destination, self._building).supports_iris(iban, currency)
                or len(iban) != 27 or not has_valid_iban_checksum(iban)):
            return None
        try:
            png = self._crypto.decrypt_field(profile.static_qr_encrypted)
            validate_iris_png(png)
        except (CryptoError, ValueError):
            return None
        return png

    def _approved_profiles(
        self, obligation: PaymentObligation, destination: Destination,
    ) -> list[PaymentProfileRecord]:
        key = (obligation.payment_domain, obligation.currency, destination.public_uuid)
        if key not in self._profiles:
            is_building = isinstance(destination, BuildingRecord)
            self._profiles[key] = self._rent.list_approved_payment_profiles(
                organization_id=self._building.organization_id, payment_domain=obligation.payment_domain,
                currency=obligation.currency, building_id=destination.id if is_building else None,
                unit_owner_id=None if is_building else destination.id,
            )
        return self._profiles[key]

    def _verified_iban(self, destination: Destination, profiles: Sequence[PaymentProfileRecord]) -> str | None:
        if isinstance(destination, BuildingRecord):
            token, fingerprint = destination.iban_encrypted, destination.iban_hmac
        else:
            token, fingerprint = destination.payout_iban_encrypted, destination.payout_iban_hmac
        if (
            self._crypto is None or not token or not fingerprint
            or any(profile.destination_hmac != fingerprint for profile in profiles)
        ):
            return None
        try:
            iban = self._crypto.normalize_iban(self._crypto.decrypt_iban(token))
        except (CryptoError, ValueError):
            return None
        return iban if self._crypto.verify_iban_hmac(iban, fingerprint) else None

    @staticmethod
    def _instruction(
        obligation: PaymentObligation, status: DestinationStatus, *, amount_due: Decimal | None = None,
        payment_reference: str | None = None, rf_reference: str | None = None,
        beneficiary_uuid: str | None = None, beneficiary_name: str | None = None, iban: str | None = None,
        epc_qr_svg: str | None = None, iris_qr_png: str | None = None,
    ) -> PaymentInstruction:
        return PaymentInstruction(
            payment_domain=obligation.payment_domain, target_uuid=obligation.target_uuid,
            payer_uuid=obligation.payer_uuid, amount_due=obligation.amount_due if amount_due is None else amount_due,
            currency=obligation.currency, payment_reference=payment_reference or obligation.payment_reference,
            due_date=obligation.due_date, is_overdue=obligation.is_overdue, status=status,
            beneficiary_uuid=beneficiary_uuid, beneficiary_name=beneficiary_name,
            iban_display=iban, iban_masked=FieldCryptoService.mask_iban(iban) if iban else None,
            rf_reference=rf_reference, epc_qr_svg=epc_qr_svg, iris_qr_png=iris_qr_png,
        )
