from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.models.models import SystemSetting

LOCALES_DIR = Path(__file__).resolve().parent / "frontend" / "locales"

SUPPORTED_CURRENCIES: dict[str, dict[str, str]] = {
    "EUR": {"code": "EUR", "symbol": "€", "name": "Euro (€)"},
    "USD": {"code": "USD", "symbol": "$", "name": "US Dollar ($)"},
    "GBP": {"code": "GBP", "symbol": "£", "name": "British Pound (£)"},
    "CHF": {"code": "CHF", "symbol": "CHF", "name": "Swiss Franc (CHF)"},
    "BGN": {"code": "BGN", "symbol": "лв.", "name": "Bulgarian Lev (лв.)"},
    "RON": {"code": "RON", "symbol": "lei", "name": "Romanian Leu (lei)"},
    "ALL": {"code": "ALL", "symbol": "Lek", "name": "Albanian Lek (Lek)"},
    "RSD": {"code": "RSD", "symbol": "дин.", "name": "Serbian Dinar (дин.)"},
    "PLN": {"code": "PLN", "symbol": "zł", "name": "Polish Złoty (zł)"},
    "SEK": {"code": "SEK", "symbol": "kr", "name": "Swedish Krona (kr)"},
}


def list_available_locales() -> list[dict[str, str]]:
    """Σαρώνει δυναμικά τα *.json στον φάκελο locales χωρίς hardcoded λίστα γλωσσών."""
    out: list[dict[str, str]] = []
    if not LOCALES_DIR.exists():
        return [{"code": "el", "label": "🇬🇷 ΕΛ"}]
    for path in sorted(LOCALES_DIR.glob("*.json")):
        code = path.stem
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            meta = data.get("meta") or {}
            label = meta.get("label") or code.upper()
            out.append({"code": code, "label": label})
        except Exception:
            out.append({"code": code, "label": code.upper()})
    return out or [{"code": "el", "label": "🇬🇷 ΕΛ"}]


def load_locale(lang: str | None) -> dict[str, Any]:
    """Φορτώνει δυναμικά το JSON της ζητούμενης γλώσσας με fallback στο el.json."""
    safe_lang = re_sanitize_code(lang)
    fallback_path = LOCALES_DIR / "el.json"
    fallback_data = json.loads(fallback_path.read_text(encoding="utf-8")) if fallback_path.exists() else {}
    target_path = LOCALES_DIR / f"{safe_lang}.json"
    if not target_path.exists() or safe_lang == "el":
        return fallback_data
    try:
        return json.loads(target_path.read_text(encoding="utf-8"))
    except Exception:
        return fallback_data


def re_sanitize_code(code: str | None) -> str:
    clean = "".join(ch for ch in (code or "el").lower() if ch.isalnum() or ch in ("-", "_"))
    return clean or "el"


def get_system_currency(db: Session) -> dict[str, str]:
    row = db.query(SystemSetting).filter(SystemSetting.key == "currency").first()
    code = (row.value if row else "EUR").upper()
    return SUPPORTED_CURRENCIES.get(code, SUPPORTED_CURRENCIES["EUR"])


def set_system_currency(db: Session, code: str) -> dict[str, str]:
    upper_code = (code or "").strip().upper()
    if upper_code not in SUPPORTED_CURRENCIES:
        raise ValueError(f"Unsupported currency: {code}")
    row = db.query(SystemSetting).filter(SystemSetting.key == "currency").first()
    if row:
        row.value = upper_code
    else:
        db.add(SystemSetting(key="currency", value=upper_code))
    db.commit()
    return SUPPORTED_CURRENCIES[upper_code]


def amount_in_words(amount: Decimal, lang: str, currency_code: str, locale_data: dict[str, Any]) -> str:
    """Μετατρέπει ακέραιο ποσό ολογράφως στη γλώσσα του locale και στο επιλεγμένο νόμισμα."""
    val = int(abs(amount).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    curr_names = (locale_data.get("currencies") or {}).get(currency_code) or {}
    unit_word = curr_names.get("singular" if val == 1 else "plural") or SUPPORTED_CURRENCIES.get(currency_code, {}).get("symbol", currency_code)

    try:
        from num2words import num2words
        words = num2words(val, lang=lang)
        return f"{words} {unit_word}"
    except Exception:
        return f"{val} {unit_word}"
