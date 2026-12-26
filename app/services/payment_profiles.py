"""Approval of destination-bound payment methods in the caller's transaction."""

from __future__ import annotations

from base64 import b64decode
from binascii import Error as Base64Error, crc32
from dataclasses import dataclass, field
from datetime import datetime
from struct import unpack_from
from typing import Literal
from zlib import decompressobj, error as ZlibError

from app.domain.building import BuildingRecord, UnitOwnerRecord
from app.domain.iam import IamAuditLogRecord
from app.domain.rent import BUILDING_PAYMENT_DOMAINS, OWNER_PAYMENT_DOMAINS, PaymentProfileRecord
from app.engines._common import currency_minor_units
from app.iam.crypto import CryptoError, FieldCryptoService
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort

MAX_IRIS_PNG_BYTES = 512 * 1024
MAX_IRIS_PNG_BASE64 = (MAX_IRIS_PNG_BYTES + 2) // 3 * 4
MAX_IRIS_PNG_SIDE = 2048


class PaymentProfileError(ValueError):
    """Public validation error expressed as a translation key."""


class PaymentProfileConflictError(Exception):
    """The destination changed during approval."""


def has_valid_iban_checksum(iban: str) -> bool:
    """Check a normalized IBAN's basic ISO 13616 structure and check digits."""
    if not (15 <= len(iban) <= 34 and iban.isascii() and iban.isalnum()
            and iban == iban.upper() and iban[:2].isalpha() and iban[2:4].isdigit()
            and 2 <= int(iban[2:4]) <= 98):
        return False
    rearranged = iban[4:] + iban[:4]
    digits = "".join(char if char.isdigit() else str(ord(char) - 55) for char in rearranged)
    return int(digits) % 97 == 1


@dataclass(frozen=True, slots=True)
class PaymentProfileDestination:
    record: BuildingRecord | UnitOwnerRecord
    building: BuildingRecord

    @property
    def scope(self) -> dict[str, int | None]:
        building = isinstance(self.record, BuildingRecord)
        return {
            "organization_id": self.building.organization_id,
            "building_id": self.record.id if building else None,
            "unit_owner_id": None if building else self.record.id,
        }

    @property
    def domains(self) -> tuple[str, ...]:
        return BUILDING_PAYMENT_DOMAINS if isinstance(self.record, BuildingRecord) else OWNER_PAYMENT_DOMAINS

    @property
    def beneficiary(self) -> str | None:
        if isinstance(self.record, BuildingRecord):
            return self.record.beneficiary_name
        return self.record.owner_name

    @property
    def fingerprint(self) -> str | None:
        if isinstance(self.record, BuildingRecord):
            return self.record.iban_hmac
        return self.record.payout_iban_hmac

    def verified_iban(self, crypto: FieldCryptoService | None) -> str | None:
        token = (self.record.iban_encrypted if isinstance(self.record, BuildingRecord)
                 else self.record.payout_iban_encrypted)
        if not (crypto and self.fingerprint and token):
            return None
        try:
            iban = crypto.normalize_iban(crypto.decrypt_iban(token))
        except (CryptoError, ValueError):
            return None
        if iban.startswith("GR") and (len(iban) != 27 or not iban[4:].isdigit()):
            return None
        if not has_valid_iban_checksum(iban) or not crypto.verify_iban_hmac(iban, self.fingerprint):
            return None
        return iban

    def supports_iris(self, iban: str | None, currency: str) -> bool:
        return self.building.country_code == "GR" and currency == "EUR" and bool(iban and iban.startswith("GR"))


@dataclass(frozen=True, slots=True)
class PaymentProfileApproval:
    beneficiary_name: str
    verified: bool
    iban: str = field(repr=False)
    bank_method: Literal["bank_transfer", "epc_sct"] = "bank_transfer"
    iris_mode: Literal["keep", "replace", "remove"] = "keep"
    iris_png: str | None = field(default=None, repr=False)
    iris_verified: bool = False


def validate_iris_png(encoded: str) -> None:
    """Accept a bounded static PNG while retaining the provider's original bytes."""
    invalid = PaymentProfileError("payment_profiles.error_qr")
    if len(encoded) > MAX_IRIS_PNG_BASE64:
        raise invalid
    try:
        data = b64decode(encoded, validate=True)
    except (Base64Error, ValueError) as exc:
        raise invalid from exc
    if not (45 <= len(data) <= MAX_IRIS_PNG_BYTES and data.startswith(b"\x89PNG\r\n\x1a\n")):
        raise invalid
    header_len, kind, width, height = unpack_from(">I4sII", data, 8)
    if header_len != 13 or kind != b"IHDR" or not all(21 <= side <= MAX_IRIS_PNG_SIDE for side in (width, height)):
        raise invalid

    compressed = bytearray()
    cursor = 8
    while cursor + 12 <= len(data):
        length, kind = unpack_from(">I4s", data, cursor)
        end = cursor + 8 + length
        if end + 4 > len(data) or kind in {b"acTL", b"fcTL", b"fdAT"}:
            raise invalid
        if crc32(data[cursor + 4:end]) != unpack_from(">I", data, end)[0]:
            raise invalid
        if kind == b"IDAT":
            compressed.extend(data[cursor + 8:end])
        cursor = end + 4
        if kind == b"IEND" and length == 0 and cursor == len(data) and compressed:
            # Eight bytes per pixel covers 16-bit RGBA. Allow scanline filter bytes for interlacing.
            limit = (width * 8 + 8) * (height + 8)
            stream = decompressobj()
            try:
                pixels = stream.decompress(compressed, limit + 1)
            except ZlibError as exc:
                raise invalid from exc
            if pixels and len(pixels) <= limit and stream.eof and not stream.unused_data:
                return
            break
    raise invalid


class PaymentProfileService:
    def __init__(
        self, rent: RentRepositoryPort, iam: IAMRepositoryPort, crypto: FieldCryptoService | None,
    ) -> None:
        self._rent = rent
        self._iam = iam
        self._crypto = crypto

    def update(
        self, destination: PaymentProfileDestination, *, payment_domain: str, currency: str,
        approval: PaymentProfileApproval | None, user_id: int, now: datetime, ip_address: str | None,
        apply_to_all_domains: bool = False,
    ) -> None:
        if payment_domain not in destination.domains:
            raise PaymentProfileError("payment_profiles.error_domain")
        currency_minor_units(currency)
        scope = destination.scope
        iban = destination.verified_iban(self._crypto) if approval else None
        if approval:
            self._validate_approval(destination, approval, iban, currency)
        if not self._rent.lock_payment_profile_destination(destination_hmac=destination.fingerprint, **scope):
            raise PaymentProfileConflictError
        target_domains = (
            destination.domains
            if apply_to_all_domains and isinstance(destination.record, BuildingRecord)
            else (payment_domain,)
        )
        shared_iris: PaymentProfileRecord | None = None
        if apply_to_all_domains and approval and approval.iris_mode == "keep":
            primary_existing = self._rent.list_approved_payment_profiles(
                **scope, payment_domain=payment_domain, currency=currency,
            )
            shared_iris = next((p for p in primary_existing if p.method == "iris_static"), None)
        for domain in target_domains:
            self._update_domain(
                destination=destination, scope=scope, payment_domain=domain, currency=currency,
                approval=approval, iban=iban, user_id=user_id, now=now, ip_address=ip_address,
                fallback_iris=shared_iris,
            )

    def _update_domain(
        self, *, destination: PaymentProfileDestination, scope: dict[str, int | None],
        payment_domain: str, currency: str, approval: PaymentProfileApproval | None,
        iban: str | None, user_id: int, now: datetime, ip_address: str | None,
        fallback_iris: PaymentProfileRecord | None = None,
    ) -> None:
        key = {**scope, "payment_domain": payment_domain, "currency": currency}
        existing = self._rent.list_approved_payment_profiles(**key)
        methods = {profile.method: profile for profile in existing}
        desired: dict[str, PaymentProfileRecord] = {}
        if approval:
            assert self._crypto is not None and destination.fingerprint is not None
            name = approval.beneficiary_name
            common = {
                **key, "beneficiary_name": name, "destination_hmac": destination.fingerprint,
                "approved_by_user_id": user_id, "approved_at": now,
            }
            bank = methods.get(approval.bank_method)
            desired[approval.bank_method] = (
                bank if bank and bank.beneficiary_name == name
                else PaymentProfileRecord(**common, method=approval.bank_method)
            )
            iris = methods.get("iris_static") or fallback_iris
            if approval.iris_mode == "replace":
                assert approval.iris_png is not None
                if iris and iris.beneficiary_name == name and self._same_qr(iris, approval.iris_png):
                    desired["iris_static"] = (
                        iris if iris.payment_domain == payment_domain
                        else PaymentProfileRecord(**common, method="iris_static", static_qr_encrypted=iris.static_qr_encrypted)
                    )
                else:
                    desired["iris_static"] = PaymentProfileRecord(
                        **common, method="iris_static",
                        static_qr_encrypted=self._crypto.encrypt_field(approval.iris_png),
                    )
            elif approval.iris_mode == "keep" and iris:
                if iris.beneficiary_name != name or not destination.supports_iris(iban, currency):
                    raise PaymentProfileError("payment_profiles.error_iris_reconfirm")
                desired["iris_static"] = (
                    iris if iris.payment_domain == payment_domain
                    else PaymentProfileRecord(**common, method="iris_static", static_qr_encrypted=iris.static_qr_encrypted)
                )

        if methods == desired:
            return
        self._rent.replace_payment_profiles(tuple(desired.values()), **key)
        self._iam.append_audit_log(IamAuditLogRecord(
            organization_id=destination.building.organization_id, actor_user_id=user_id, ip_address=ip_address,
            action="payment_profile.approved" if approval else "payment_profile.revoked",
            entity_type="payment_profile", entity_uuid=destination.record.public_uuid,
            old_value_json={"methods": sorted(methods)},
            new_value_json={
                "payment_domain": payment_domain, "currency": currency, "methods": sorted(desired),
                "iris_verified": bool(approval and approval.iris_mode == "replace"),
            },
            created_at=now,
        ))

    def _same_qr(self, profile: PaymentProfileRecord, verified_png: str) -> bool:
        assert self._crypto is not None and profile.static_qr_encrypted is not None
        try:
            return self._crypto.decrypt_field(profile.static_qr_encrypted) == verified_png
        except (CryptoError, ValueError):
            return False

    def _validate_approval(
        self, destination: PaymentProfileDestination, approval: PaymentProfileApproval,
        iban: str | None, currency: str,
    ) -> None:
        if self._crypto is None or iban is None:
            raise PaymentProfileError("payment_profiles.error_iban_unavailable")
        try:
            supplied = self._crypto.normalize_iban(approval.iban)
        except ValueError as exc:
            raise PaymentProfileError("payment_profiles.error_iban_match") from exc
        if supplied != iban:
            raise PaymentProfileError("payment_profiles.error_iban_match")
        expected = destination.beneficiary
        if not approval.verified or (expected and " ".join(expected.split()).casefold()
                                     != " ".join(approval.beneficiary_name.split()).casefold()):
            raise PaymentProfileError("payment_profiles.error_beneficiary")
        if approval.bank_method == "epc_sct" and currency != "EUR":
            raise PaymentProfileError("payment_profiles.error_currency")
        if approval.iris_mode == "replace":
            if not destination.supports_iris(iban, currency) or not approval.iris_verified or not approval.iris_png:
                raise PaymentProfileError("payment_profiles.error_iris")
            validate_iris_png(approval.iris_png)
