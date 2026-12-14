from __future__ import annotations

import subprocess
import sys

import pytest
from cryptography.fernet import Fernet

from app.iam.crypto import (
    MASTER_KEY_ENV_VAR,
    CryptoConfigurationError,
    CryptoDecryptionError,
    FieldCryptoService,
    get_field_crypto_service,
    mask_iban,
    normalize_iban,
)


def test_crypto_module_has_zero_sqlalchemy_or_fastapi_dependencies() -> None:
    """Importing app.iam.crypto must not load SQLAlchemy or FastAPI."""
    code = (
        "import sys, app.iam.crypto; "
        "forbidden = [m for m in ('sqlalchemy', 'fastapi') if m in sys.modules]; "
        "assert not forbidden, f'Forbidden imports loaded: {forbidden}'; "
        "print('CLEAN_CRYPTO_IMPORTS')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CLEAN_CRYPTO_IMPORTS" in result.stdout


def test_iban_normalization_and_masking() -> None:
    raw = " gr16 0110-1250 0000 0001 2300 695 "
    assert normalize_iban(raw) == "GR1601101250000000012300695"
    assert mask_iban(raw) == "GR16*******************0695"
    assert mask_iban("DE893704") == "****3704"

    with pytest.raises(ValueError):
        normalize_iban("   ")
    with pytest.raises(ValueError):
        normalize_iban("GR16!@#0000")
    with pytest.raises(ValueError):
        normalize_iban("GR1")


def test_iban_tax_id_and_totp_round_trip_and_domain_separation() -> None:
    key = Fernet.generate_key().decode("ascii")
    service = FieldCryptoService(key)

    iban = "gr16 0110 1250 0000 0001 2300 695"
    enc_iban = service.encrypt_iban(iban)
    assert enc_iban != iban
    assert service.decrypt_iban(enc_iban) == "GR1601101250000000012300695"

    enc_afm = service.encrypt_tax_id(" 094014201 ")
    assert service.decrypt_tax_id(enc_afm) == "094014201"

    enc_totp = service.encrypt_totp_secret(" JBSWY3DPEHPK3PXP ")
    assert service.decrypt_totp_secret(enc_totp) == "JBSWY3DPEHPK3PXP"

    # HKDF domain separation prevents cross-domain ciphertext substitution
    with pytest.raises(CryptoDecryptionError):
        service.decrypt_tax_id(enc_iban)
    with pytest.raises(CryptoDecryptionError):
        service.decrypt_iban(enc_totp)
    with pytest.raises(CryptoDecryptionError):
        service.decrypt_totp_secret(enc_afm)


def test_iban_hmac_lock_deterministic_and_tamper_detection() -> None:
    key = Fernet.generate_key().decode("ascii")
    service = FieldCryptoService(key)

    hmac_a = service.compute_iban_hmac("gr16 0110 1250 0000 0001 2300 695")
    hmac_b = service.compute_iban_hmac("GR1601101250000000012300695")
    assert len(hmac_a) == 64
    assert hmac_a == hmac_b

    assert service.verify_iban_hmac("GR16 0110 1250 0000 0001 2300 695", hmac_a) is True
    assert service.verify_iban_hmac("GR16 0110 1250 0000 0001 2300 695", hmac_a.upper()) is True

    # Tampered IBAN or tampered HMAC fails verification
    assert service.verify_iban_hmac("GR1601101250000000012300696", hmac_a) is False
    tampered_hmac = ("0" if hmac_a[0] != "0" else "1") + hmac_a[1:]
    assert service.verify_iban_hmac("GR1601101250000000012300695", tampered_hmac) is False
    assert service.verify_iban_hmac("GR1601101250000000012300695", "not-hex") is False
    assert service.verify_iban_hmac("bad", hmac_a) is False

    # Same IBAN under a different master key yields a different HMAC
    other_service = FieldCryptoService(Fernet.generate_key().decode("ascii"))
    assert other_service.verify_iban_hmac("GR1601101250000000012300695", hmac_a) is False


def test_zero_downtime_multifernet_and_hmac_key_rotation() -> None:
    old_key = Fernet.generate_key().decode("ascii")
    new_key = Fernet.generate_key().decode("ascii")

    old_service = FieldCryptoService(old_key)
    old_enc_iban = old_service.encrypt_iban("GR1601101250000000012300695")
    old_enc_totp = old_service.encrypt_totp_secret("JBSWY3DPEHPK3PXP")
    old_hmac = old_service.compute_iban_hmac("GR1601101250000000012300695")

    # Combined service: primary=new_key, legacy=old_key
    dual_service = FieldCryptoService(f"{new_key}, {old_key}")
    assert dual_service.key_count == 2
    assert dual_service.decrypt_iban(old_enc_iban) == "GR1601101250000000012300695"
    assert dual_service.decrypt_totp_secret(old_enc_totp) == "JBSWY3DPEHPK3PXP"
    assert dual_service.verify_iban_hmac("GR1601101250000000012300695", old_hmac) is True

    # Rotate old tokens onto primary (new_key)
    rotated_iban = dual_service.rotate_token(old_enc_iban, domain="iban")
    rotated_totp = dual_service.rotate_token(old_enc_totp)
    new_hmac = dual_service.compute_iban_hmac("GR1601101250000000012300695")
    assert new_hmac != old_hmac

    # Once old_key is retired, rotated tokens and new HMAC still work while old ones fail
    new_only_service = FieldCryptoService(new_key)
    assert new_only_service.decrypt_iban(rotated_iban) == "GR1601101250000000012300695"
    assert new_only_service.decrypt_totp_secret(rotated_totp) == "JBSWY3DPEHPK3PXP"
    assert new_only_service.verify_iban_hmac("GR1601101250000000012300695", new_hmac) is True
    assert new_only_service.verify_iban_hmac("GR1601101250000000012300695", old_hmac) is False

    with pytest.raises(CryptoDecryptionError):
        new_only_service.decrypt_iban(old_enc_iban)
    with pytest.raises(CryptoDecryptionError):
        new_only_service.rotate_token(old_enc_iban)


def test_configuration_and_decryption_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(MASTER_KEY_ENV_VAR, raising=False)
    with pytest.raises(CryptoConfigurationError):
        FieldCryptoService.from_env()
    with pytest.raises(CryptoConfigurationError):
        get_field_crypto_service()

    for bad_key in ("", "   ", "k1,,k2", "k1,", []):
        with pytest.raises(CryptoConfigurationError):
            FieldCryptoService(bad_key)

    key_a = Fernet.generate_key().decode("ascii")
    key_b = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv(MASTER_KEY_ENV_VAR, key_a)
    svc_a = get_field_crypto_service()
    assert svc_a is get_field_crypto_service()

    token = svc_a.encrypt_iban("GR1601101250000000012300695")

    # Updating env var yields a fresh service instance for the new key
    monkeypatch.setenv(MASTER_KEY_ENV_VAR, key_b)
    svc_b = get_field_crypto_service()
    assert svc_b is not svc_a
    with pytest.raises(CryptoDecryptionError):
        svc_b.decrypt_iban(token)

    with pytest.raises(CryptoDecryptionError):
        svc_b.decrypt_iban("not-a-valid-fernet-token")
    with pytest.raises(CryptoDecryptionError):
        svc_b.decrypt_iban("")


def test_supply_config_round_trip_and_domain_isolation() -> None:
    key = Fernet.generate_key().decode("ascii")
    service = FieldCryptoService(key)

    config = {
        "provider": "dei",
        "supply_number": "1234567890",
        "username": "admin@example.gr",
        "api_secret": "s3cr3t-κωδικός",
        "polling": {"enabled": True},
    }
    enc_supply = service.encrypt_supply_config(config)
    assert isinstance(enc_supply, str) and enc_supply
    assert service.decrypt_supply_config(enc_supply) == config

    with pytest.raises(ValueError):
        service.encrypt_supply_config(["not", "a", "dict"])  # type: ignore[arg-type]

    # Domain isolation vs iban, tax_id, and generic field
    enc_iban = service.encrypt_iban("GR1601101250000000012300695")
    enc_field = service.encrypt_field('{"provider":"dei"}', domain="field")

    with pytest.raises(CryptoDecryptionError):
        service.decrypt_iban(enc_supply)
    with pytest.raises(CryptoDecryptionError):
        service.decrypt_field(enc_supply, domain="field")
    with pytest.raises(CryptoDecryptionError):
        service.decrypt_supply_config(enc_iban)
    with pytest.raises(CryptoDecryptionError):
        service.decrypt_supply_config(enc_field)

    # Non-dict JSON payloads under supply_credentials must fail cleanly
    bad_json_token = service.encrypt_field("not-json", domain="supply_credentials")
    list_json_token = service.encrypt_field("[1,2,3]", domain="supply_credentials")
    with pytest.raises(CryptoDecryptionError):
        service.decrypt_supply_config(bad_json_token)
    with pytest.raises(CryptoDecryptionError):
        service.decrypt_supply_config(list_json_token)


def test_supply_config_key_rotation() -> None:
    old_key = Fernet.generate_key().decode("ascii")
    new_key = Fernet.generate_key().decode("ascii")

    old_service = FieldCryptoService(old_key)
    config = {"provider": "eydap", "counter_id": "998877"}
    old_enc_supply = old_service.encrypt_supply_config(config)

    dual_service = FieldCryptoService(f"{new_key}, {old_key}")
    assert dual_service.decrypt_supply_config(old_enc_supply) == config

    rotated_supply = dual_service.rotate_token(old_enc_supply, domain="supply_credentials")
    new_only_service = FieldCryptoService(new_key)
    assert new_only_service.decrypt_supply_config(rotated_supply) == config

    with pytest.raises(CryptoDecryptionError):
        new_only_service.decrypt_supply_config(old_enc_supply)
