from __future__ import annotations

import builtins
from decimal import Decimal
import json
import subprocess
import sys
from types import ModuleType

import pytest

from app import greek_utils, i18n_loader
from app.countries import ModuleDisabledError as CountryModuleDisabledError
from app.engines import (
    EngineError,
    EngineValidationError,
    ModuleDisabledError,
    allocate_with_largest_remainder,
    quantize_money,
    to_decimal,
    zero_if_dust,
)


def test_i18n_loader_has_zero_db_or_orm_dependencies() -> None:
    """Importing app.i18n_loader in a fresh interpreter must not load SQLAlchemy or ORM models."""
    code = (
        "import sys, app.i18n_loader as mod; "
        "forbidden = [m for m in sys.modules if m == 'sqlalchemy' or m.startswith('sqlalchemy.') or m.startswith('app.models')]; "
        "assert not forbidden, f'Forbidden DB/ORM imports loaded: {forbidden}'; "
        "assert not hasattr(mod, 'get_system_currency'); "
        "assert not hasattr(mod, 'set_system_currency'); "
        "print('CLEAN_I18N_LOADER')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CLEAN_I18N_LOADER" in result.stdout


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, "el"),
        ("", "el"),
        ("EL", "el"),
        ("en-US", "en-us"),
        ("el_GR", "el_gr"),
        ("../../etc/passwd", "etcpasswd"),
        ("!!!", "el"),
    ],
)
def test_re_sanitize_code(raw: str | None, expected: str) -> None:
    assert i18n_loader.re_sanitize_code(raw) == expected


def test_list_available_locales_and_load_locale(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing_dir = tmp_path / "missing_locales"
    monkeypatch.setattr(i18n_loader, "LOCALES_DIR", missing_dir)
    assert i18n_loader.list_available_locales() == [{"code": "el", "label": "🇬🇷 ΕΛ"}]
    assert i18n_loader.load_locale("en") == {}

    locales_dir = tmp_path / "locales"
    locales_dir.mkdir()
    (locales_dir / "el.json").write_text(
        json.dumps({"meta": {"label": "🇬🇷 Ελληνικά"}, "hello": "Γεια"}),
        encoding="utf-8",
    )
    (locales_dir / "en.json").write_text(
        json.dumps({"meta": {"label": "🇬🇧 English"}, "hello": "Hello"}),
        encoding="utf-8",
    )
    (locales_dir / "broken.json").write_text("{not-valid-json", encoding="utf-8")

    monkeypatch.setattr(i18n_loader, "LOCALES_DIR", locales_dir)

    locales = i18n_loader.list_available_locales()
    assert locales == [
        {"code": "broken", "label": "BROKEN"},
        {"code": "el", "label": "🇬🇷 Ελληνικά"},
        {"code": "en", "label": "🇬🇧 English"},
    ]
    assert i18n_loader.load_locale("en")["hello"] == "Hello"
    assert i18n_loader.load_locale("el")["hello"] == "Γεια"
    assert i18n_loader.load_locale("fr")["hello"] == "Γεια"
    assert i18n_loader.load_locale("broken")["hello"] == "Γεια"


def test_amount_in_words_uses_num2words_and_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    locale_data = {
        "currencies": {
            "EUR": {"singular": "ευρώ", "plural": "ευρώ"},
            "USD": {"singular": "dollar", "plural": "dollars"},
        }
    }

    fake_num2words_mod = ModuleType("num2words")
    fake_num2words_mod.num2words = lambda val, lang: f"{lang}:{val}"
    monkeypatch.setitem(sys.modules, "num2words", fake_num2words_mod)

    assert i18n_loader.amount_in_words(Decimal("1.40"), "en", "USD", locale_data) == "en:1 dollar"
    assert i18n_loader.amount_in_words(Decimal("2.50"), "en", "USD", locale_data) == "en:3 dollars"
    assert i18n_loader.amount_in_words(Decimal("-5.00"), "el", "EUR", locale_data) == "el:5 ευρώ"
    assert i18n_loader.amount_in_words(Decimal("10.00"), "en", "GBP", {}) == "en:10 £"
    assert i18n_loader.amount_in_words(Decimal("10.00"), "en", "XYZ", {}) == "en:10 XYZ"

    monkeypatch.delitem(sys.modules, "num2words", raising=False)
    real_import = builtins.__import__

    def fake_import(name: str, *args, **kwargs):
        if name == "num2words":
            raise ImportError("num2words not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert i18n_loader.amount_in_words(Decimal("42.50"), "en", "USD", locale_data) == "43 dollars"


@pytest.mark.parametrize(
    ("amount", "case", "expected"),
    [
        (0, "nominative", "μηδέν"),
        (2_000, "nominative", "δύο χιλιάδες"),
        (2_000, "genitive", "δύο χιλιάδων"),
        (1_000_000, "nominative", "ένα εκατομμύριο"),
        (2_000_000, "nominative", "δύο εκατομμύρια"),
        (2_000_000, "genitive", "δύο εκατομμυρίων"),
        (1_000_000_000, "nominative", "ένα δισεκατομμύριο"),
        (2_000_000_000, "nominative", "δύο δισεκατομμύρια"),
        (2_000_000_000, "genitive", "δύο δισεκατομμυρίων"),
        (Decimal("2500.50"), "nominative", "δύο χιλιάδες πεντακόσια ευρώ και πενήντα λεπτά"),
        (Decimal("2500.50"), "genitive", "δύο χιλιάδων πεντακοσίων ευρώ και πενήντα λεπτών"),
        (Decimal("-15.25"), "nominative", "μείον δεκαπέντε ευρώ και είκοσι πέντε λεπτά"),
        (Decimal("10.255"), "nominative", "δέκα ευρώ και είκοσι έξι λεπτά"),
    ],
)
def test_amount_to_greek_words_cases_and_scales(
    amount: int | Decimal,
    case: str,
    expected: str,
) -> None:
    assert greek_utils.amount_to_greek_words(amount, case=case) == expected


def test_amount_to_greek_words_validation() -> None:
    with pytest.raises(ValueError, match="case"):
        greek_utils.amount_to_greek_words(10, case="accusative")
    with pytest.raises(TypeError, match="number"):
        greek_utils.amount_to_greek_words(True)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="finite"):
        greek_utils.amount_to_greek_words(Decimal("NaN"))


@pytest.mark.parametrize(
    ("full_name", "gender", "expected"),
    [
        ("Γιώργος Παπαδόπουλος", "κύριος", "τον κύριο Γιώργο Παπαδόπουλο"),
        ("  Μαρία   Καραγιάννη  ", "κυρία", "την κυρία Μαρία   Καραγιάννη"),
        ("Άλεξ Νικολάου", None, "Άλεξ Νικολάου"),
        ("Ιωάννης Πέτρου", "κύριος", "τον κύριο Ιωάννη Πέτρου"),
    ],
)
def test_format_salutation_accusative(
    full_name: str,
    gender: str | None,
    expected: str,
) -> None:
    assert greek_utils.format_salutation_accusative(full_name, gender) == expected


@pytest.mark.parametrize(
    ("full_name", "gender", "lang", "expected"),
    [
        ("Γιώργος Παπαδόπουλος", "κύριος", "el", "τον κύριο Γιώργο Παπαδόπουλο"),
        ("Γιώργος Παπαδόπουλος", "κύριος", "el-GR", "τον κύριο Γιώργο Παπαδόπουλο"),
        ("Μαρία Καραγιάννη", "κυρία", "EL", "την κυρία Μαρία Καραγιάννη"),
        ("Άλεξ Νικολάου", None, "el", "Άλεξ Νικολάου"),
        ("Γιώργος Παπαδόπουλος", "male", "el", "τον κύριο Γιώργο Παπαδόπουλο"),
        ("Μαρία Καραγιάννη", "female", "el", "την κυρία Μαρία Καραγιάννη"),
        ("Nikos Papadopoulos", "κύριος", "en", "Mr. Nikos Papadopoulos"),
        ("Nikos Papadopoulos", "mr", "en-US", "Mr. Nikos Papadopoulos"),
        ("Maria Karagianni", "κυρία", "en", "Ms. Maria Karagianni"),
        ("Maria Karagianni", "ms", "EN", "Ms. Maria Karagianni"),
        ("Alex Nikolau", None, "en", "Alex Nikolau"),
        ("Jean Dupont", "κύριος", "fr", "Jean Dupont"),
        ("Hans Müller", "male", "de", "Hans Müller"),
        ("   ", "κύριος", "el", ""),
        ("   ", "κύριος", "en", ""),
    ],
)
def test_locale_aware_format_salutation(
    full_name: str,
    gender: str | None,
    lang: str,
    expected: str,
) -> None:
    assert i18n_loader.format_salutation(full_name, gender, lang=lang) == expected


def test_format_salutation_does_not_call_greek_declension_for_non_el(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _forbidden(*args, **kwargs):
        raise AssertionError("greek_utils.format_salutation_accusative must not be called when lang != 'el'")

    monkeypatch.setattr(greek_utils, "format_salutation_accusative", _forbidden)
    assert i18n_loader.format_salutation("Nikos Papadopoulos", "κύριος", lang="en") == "Mr. Nikos Papadopoulos"
    assert i18n_loader.format_salutation("Maria Karagianni", "κυρία", lang="en") == "Ms. Maria Karagianni"
    assert i18n_loader.format_salutation("Jean Dupont", "κύριος", lang="fr") == "Jean Dupont"


def test_engines_package_has_zero_framework_or_db_dependencies() -> None:
    code = (
        "import sys, app.engines; "
        "forbidden = [m for m in sys.modules if m.startswith(('sqlalchemy', 'fastapi', 'app.db', 'app.repositories', 'app.iam'))]; "
        "assert not forbidden, f'Forbidden imports loaded: {forbidden}'; "
        "print('CLEAN_ENGINES')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CLEAN_ENGINES" in result.stdout


def test_engine_exception_hierarchy() -> None:
    disabled = ModuleDisabledError("has_oil_tank", country_code="ES")
    assert isinstance(disabled, EngineError)
    assert isinstance(disabled, CountryModuleDisabledError)
    assert disabled.http_status == 400
    assert disabled.module_name == "has_oil_tank"
    assert disabled.country_code == "ES"

    invalid = EngineValidationError("bad input")
    assert isinstance(invalid, EngineError)
    assert isinstance(invalid, ValueError)
    assert invalid.http_status == 422


def test_quantize_money_and_to_decimal() -> None:
    assert quantize_money(Decimal("1.005")) == Decimal("1.01")
    assert quantize_money(Decimal("1.015")) == Decimal("1.02")
    assert quantize_money("-0.001") == Decimal("0.00")
    assert str(quantize_money("-0.001")) == "0.00"
    assert quantize_money("12.3456", decimals=4) == Decimal("12.3456")
    assert to_decimal(42) == Decimal("42")

    with pytest.raises(EngineValidationError):
        quantize_money(True)  # type: ignore[arg-type]
    with pytest.raises(EngineValidationError):
        quantize_money(Decimal("NaN"))
    with pytest.raises(EngineValidationError):
        quantize_money("not-a-number")


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        (Decimal("0.00"), Decimal("0.00")),
        (Decimal("0.01"), Decimal("0.00")),
        (Decimal("-0.01"), Decimal("0.00")),
        (Decimal("0.014"), Decimal("0.00")),
        (Decimal("-0.014"), Decimal("0.00")),
        (Decimal("0.016"), Decimal("0.02")),
        (Decimal("0.02"), Decimal("0.02")),
        (Decimal("-0.02"), Decimal("-0.02")),
    ],
)
def test_zero_if_dust(amount: Decimal, expected: Decimal) -> None:
    result = zero_if_dust(amount)
    assert result == expected
    assert str(result) == str(expected)


def test_zero_if_dust_custom_threshold_and_validation() -> None:
    assert zero_if_dust("0.05", threshold="0.05") == Decimal("0.00")
    assert zero_if_dust("0.06", threshold="0.05") == Decimal("0.06")
    with pytest.raises(EngineValidationError):
        zero_if_dust("1.00", threshold="-0.01")


def test_allocate_with_largest_remainder_sequence_and_mapping() -> None:
    seq_res = allocate_with_largest_remainder(Decimal("100.00"), [1, 1, 1])
    assert seq_res == [Decimal("33.34"), Decimal("33.33"), Decimal("33.33")]
    assert sum(seq_res) == Decimal("100.00")

    map_res = allocate_with_largest_remainder(
        Decimal("10.00"),
        {"a": Decimal("1"), "b": Decimal("2"), "c": Decimal("3")},
    )
    assert map_res == {
        "a": Decimal("1.67"),
        "b": Decimal("3.33"),
        "c": Decimal("5.00"),
    }
    assert sum(map_res.values()) == Decimal("10.00")

    zero_weight_res = allocate_with_largest_remainder(
        Decimal("0.01"),
        [Decimal("0"), Decimal("10"), Decimal("20")],
    )
    assert zero_weight_res == [Decimal("0.00"), Decimal("0.00"), Decimal("0.01")]

    neg_res = allocate_with_largest_remainder(Decimal("-100.00"), [1, 1, 1])
    assert neg_res == [Decimal("-33.34"), Decimal("-33.33"), Decimal("-33.33")]
    assert sum(neg_res) == Decimal("-100.00")

    zero_total_res = allocate_with_largest_remainder(Decimal("0.00"), {"a": 0, "b": 0})
    assert zero_total_res == {"a": Decimal("0.00"), "b": Decimal("0.00")}


def test_allocate_with_largest_remainder_validation() -> None:
    with pytest.raises(EngineValidationError):
        allocate_with_largest_remainder(Decimal("10.00"), [])
    with pytest.raises(EngineValidationError):
        allocate_with_largest_remainder(Decimal("10.00"), {})
    with pytest.raises(EngineValidationError):
        allocate_with_largest_remainder(Decimal("10.00"), [1, -1])
    with pytest.raises(EngineValidationError):
        allocate_with_largest_remainder(Decimal("10.00"), [0, 0])
    with pytest.raises(EngineValidationError):
        allocate_with_largest_remainder(Decimal("10.00"), "123")  # type: ignore[arg-type]
