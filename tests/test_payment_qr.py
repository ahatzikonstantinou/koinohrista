"""Offline QR interoperability and payment-instruction regressions."""

from __future__ import annotations

from base64 import b64decode, b64encode
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
from struct import pack
from types import SimpleNamespace
from xml.etree import ElementTree
from zlib import compress, crc32

import pytest

from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord
from app.domain.ledger import ExpenseBillRecord
from app.domain.rent import PaymentProfileRecord
from app.iam.crypto import FieldCryptoService
from app.services._qr_svg import build_qr_matrix, render_qr_svg
from app.services.payment_instructions import PaymentInstructionService, PaymentObligation

GR_IBAN = "GR1601101250000000012300695"
FR_IBAN = "FR1420041010050500013M02606"
RF_REFERENCE = "RF18539007547034"
DATE = date(2026, 3, 1)


def _matrix_digest(payload: str, ecc: str) -> str:
    return sha256(b"".join(map(bytes, build_qr_matrix(payload, ecc=ecc)))).hexdigest()


def test_ecc_m_matches_offline_scanned_epc_example():
    # EPC069-12 v3.1 §2.3 version 001 example, checked by ZXing-C++ independently.
    payload = ("BCD\n001\n1\nSCT\nBHBLDEHHXXX\nFranz Mustermänn\nDE71110220330123456789"
               "\nEUR12.3\nGDDS\nRF18539007547034")
    assert _matrix_digest(payload, "M") == "27dc6b29d4634e0cc9ecb0d9af21e2ca1d0ba9fadcd10c357b85916fcd9a5e65"
    with pytest.raises(ValueError, match="V13 ECC-M"):
        build_qr_matrix("a" * 332, ecc="M")
    with pytest.raises(ValueError, match="Unsupported QR error correction level"):
        build_qr_matrix(payload, ecc="Q")


def test_totp_default_retains_independently_scanned_ecc_l_matrix():
    uri = "otpauth://totp/Example:alice?secret=JBSWY3DPEHPK3PXP&issuer=Example"
    assert build_qr_matrix(uri) == build_qr_matrix(uri, ecc="L")
    assert _matrix_digest(uri, "L") == "35123283939b13182835e2a580b5dc8e134d3425a9e6cc68af27af670c588f8a"


@pytest.fixture(scope="module")
def crypto() -> FieldCryptoService:
    return FieldCryptoService("payment-qr-test-master-key")


@pytest.fixture
def instructions(crypto):
    def create(
        *, iban=GR_IBAN, name="Διαχείριση", currency="EUR", domain="common_charges",
        methods=("epc_sct",), static_token=None, fingerprint=None, country="GR",
    ):
        building = BuildingRecord(
            id=5, organization_id=1, name="Building", country_code=country,
            iban_encrypted=crypto.encrypt_iban(iban), iban_hmac=crypto.compute_iban_hmac(iban),
        )
        apartment = ApartmentRecord(id=7, organization_id=1, building_id=5, name="Apartment")
        lease = LeaseRecord(id=8, organization_id=1, apartment_id=7, tenant_name="Tenant", start_date=DATE)
        profiles = [PaymentProfileRecord(
            organization_id=1, building_id=5, payment_domain=domain, beneficiary_name=name,
            destination_hmac=fingerprint or building.iban_hmac, currency=currency, method=method,
            approved_by_user_id=2, approved_at=datetime(2026, 3, 1, tzinfo=timezone.utc),
            static_qr_encrypted=static_token if method == "iris_static" else None,
        ) for method in methods]

        def find_profiles(**scope):
            assert scope == {"organization_id": 1, "payment_domain": domain, "currency": currency,
                             "building_id": 5, "unit_owner_id": None}
            return profiles

        service = PaymentInstructionService(
            SimpleNamespace(list_approved_payment_profiles=find_profiles),
            building=building, apartment=apartment, lease=lease, owners=(), crypto=crypto,
        )
        obligation = PaymentObligation(domain, "target", "payer", Decimal("12.30"), currency, "March", DATE, False)
        return service, obligation

    return create


def test_epc_preserves_fields_and_uses_structured_rf_for_private_bills(instructions):
    name = "François D'Alsace S.A."
    service, obligation = instructions(iban=FR_IBAN, name=name, domain="private_bill")
    bill = ExpenseBillRecord(
        organization_id=1, building_id=5, apartment_id=7, public_uuid=obligation.target_uuid, title="Bill",
        billing_year=2026, billing_month=3, amount_base=obligation.amount_due,
        collection_mode="standalone", status="issued", silo="building", beneficiary_type="building",
        payment_reference_code="rf18 5390 0754 7034",
    )
    instruction = service.private_bill(obligation, bill)
    payload = f"BCD\n002\n1\nSCT\n\n{name}\n{FR_IBAN}\nEUR12.30\n\n{RF_REFERENCE}"
    assert instruction.status == "ready"
    assert instruction.rf_reference == RF_REFERENCE
    assert instruction.epc_qr_svg == render_qr_svg(payload, ecc="M", title=name)
    assert _matrix_digest(payload, "M") == "8bb825bd2bbec69999d5b406a135d4cbe29a934b97d6590a8cc121e5a226151a"
    assert instruction.iris_qr_png is None
    invalid = service.private_bill(obligation, replace(bill, payment_reference_code="RF00539007547034"))
    assert invalid.status == "invalid_reference" and invalid.epc_qr_svg is None
    assert service.private_bill(
        obligation,
        replace(bill, collection_mode="common_charges", include_in_monthly_sheet=None, track_settlement=None),
    ).status == "missing_destination"
    assert service.private_bill(obligation, replace(bill, status="draft")).status == "missing_destination"
    assert service.private_bill(obligation, replace(bill, entry_direction="refund")).status == "missing_destination"
    assert service.private_bill(
        obligation,
        replace(bill, silo="ownership", beneficiary_type="unit_owner", beneficiary_unit_owner_id=99),
    ).status == "missing_destination"


def test_epc_accepts_exact_utf8_byte_limit_without_modifying_amount_or_remittance(instructions):
    name = "Ω" * 70
    amount = Decimal("999999999.99")
    prefix = f"BCD\n002\n1\nSCT\n\n{name}\n{GR_IBAN}\nEUR999999999.99\n\n\n"
    remaining = 331 - len(prefix.encode("utf-8"))
    reference = "Ω" * (remaining // 2) + "a" * (remaining % 2)
    payload = prefix + reference
    assert len(payload.encode("utf-8")) == 331
    service, obligation = instructions(name=name)
    obligation = replace(obligation, amount_due=amount, payment_reference=reference)
    result = service.common_charges(obligation)
    assert result.epc_qr_svg == render_qr_svg(payload, ecc="M", title=name)
    assert _matrix_digest(payload, "M") == "6a6123f9bd0e6263022b4238a5fab4f857edd3538f9eb62413d55399dbfbe423"
    assert ElementTree.fromstring(result.epc_qr_svg).attrib["viewBox"] == "0 0 77 77"
    too_long = service.common_charges(replace(obligation, payment_reference=reference + "a"))
    assert too_long.epc_qr_svg is None
    assert too_long.status == "ready" and too_long.iban_display == GR_IBAN


@pytest.mark.parametrize("amount", ["0", "0.001", "12.301", "1000000000", "NaN", "Infinity", "-1"])
def test_epc_rejects_amounts_that_cannot_be_encoded_exactly(instructions, amount):
    service, obligation = instructions()
    assert service.common_charges(replace(obligation, amount_due=Decimal(amount))).epc_qr_svg is None


@pytest.mark.parametrize(("name", "reference"), [
    ("A" * 71, "March"), ("Name\nBIC", "March"), ("Name", "line\r\nEUR1"),
    ("Name", "a" * 141), ("Name", "line\u2028EUR1"),
])
def test_epc_rejects_excess_lengths_and_field_separators(instructions, name, reference):
    service, obligation = instructions(name=name)
    assert service.common_charges(replace(obligation, payment_reference=reference)).epc_qr_svg is None


@pytest.mark.parametrize("iban", ["GB29NWBK60161331926819", "GR1501101250000000012300695", "DE36" + "0" * 15])
def test_epc_requires_supported_iban_country_length_and_checksum(instructions, iban):
    service, obligation = instructions(iban=iban)
    result = service.common_charges(obligation)
    assert result.epc_qr_svg is None
    assert result.status == "ready" and result.iban_display == iban


@pytest.mark.parametrize("currency", ["EUR", "USD"])
def test_manual_bank_profile_generates_no_qr(instructions, currency):
    service, obligation = instructions(currency=currency, methods=("bank_transfer",))
    instruction = service.common_charges(obligation)
    assert instruction.status == "ready"
    assert instruction.epc_qr_svg is None and instruction.iris_qr_png is None


def _static_png() -> bytes:
    def chunk(kind, data):
        return pack(">I", len(data)) + kind + data + pack(">I", crc32(kind + data))

    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", pack(">IIBBBBB", 25, 25, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", compress(bytes(25 * 26))) + chunk(b"IEND", b"")
    )


def test_approved_static_iris_is_the_original_png_even_when_amount_and_reference_change(instructions, crypto):
    original = _static_png()
    token = crypto.encrypt_field(b64encode(original).decode("ascii"))
    service, obligation = instructions(methods=("epc_sct", "iris_static"), static_token=token)
    first = service.common_charges(obligation)
    second = service.common_charges(replace(obligation, amount_due=Decimal("0.01"), payment_reference="April"))
    assert first.epc_qr_svg and second.epc_qr_svg and first.epc_qr_svg != second.epc_qr_svg
    assert b64decode(first.iris_qr_png) == b64decode(second.iris_qr_png) == original


def test_qr_requires_matching_profile_and_valid_provider_png(instructions, crypto):
    token = crypto.encrypt_field(b64encode(_static_png()).decode("ascii"))
    for settings in (
        {"fingerprint": crypto.compute_iban_hmac(FR_IBAN)},
        {"country": "FR"},
        {"static_token": crypto.encrypt_field("not a PNG")},
        {"static_token": "invalid token"},
    ):
        service, obligation = instructions(**({"methods": ("iris_static",), "static_token": token} | settings))
        result = service.common_charges(obligation)
        assert result.status == "unverified_destination"
        assert result.epc_qr_svg is None and result.iris_qr_png is None and result.iban_display is None

    service, obligation = instructions(methods=("iris_static",), static_token=token)
    result = service.common_charges(obligation)
    assert result.status == "ready" and result.iris_qr_png is not None
    assert result.epc_qr_svg is None and result.iban_display is None
