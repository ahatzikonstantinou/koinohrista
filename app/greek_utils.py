"""Small Greek-language formatting helpers used by the application."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


_MONTHS_NOMINATIVE = (
    "", "Ιανουάριος", "Φεβρουάριος", "Μάρτιος", "Απρίλιος", "Μάιος", "Ιούνιος",
    "Ιούλιος", "Αύγουστος", "Σεπτέμβριος", "Οκτώβριος", "Νοέμβριος", "Δεκέμβριος",
)
_MONTHS_GENITIVE = (
    "", "Ιανουαρίου", "Φεβρουαρίου", "Μαρτίου", "Απριλίου", "Μαΐου", "Ιουνίου",
    "Ιουλίου", "Αυγούστου", "Σεπτεμβρίου", "Οκτωβρίου", "Νοεμβρίου", "Δεκεμβρίου",
)
_MONTHS_ACCUSATIVE = (
    "", "Ιανουάριο", "Φεβρουάριο", "Μάρτιο", "Απρίλιο", "Μάιο", "Ιούνιο",
    "Ιούλιο", "Αύγουστο", "Σεπτέμβριο", "Οκτώβριο", "Νοέμβριο", "Δεκέμβριο",
)


def _validate_month(month: int) -> int:
    if isinstance(month, bool) or not isinstance(month, int) or not 1 <= month <= 12:
        raise ValueError("month must be an integer from 1 to 12")
    return month


def month_name_nominative(month: int) -> str:
    """Return a Greek month name in the nominative case."""
    return _MONTHS_NOMINATIVE[_validate_month(month)]


def month_name_genitive(month: int) -> str:
    """Return a Greek month name in the genitive case."""
    return _MONTHS_GENITIVE[_validate_month(month)]


def month_name_accusative(month: int) -> str:
    """Return a Greek month name in the accusative case."""
    return _MONTHS_ACCUSATIVE[_validate_month(month)]


def format_salutation_accusative(full_name: str, gender: str | None) -> str:
    """Format a person's name for use with the Greek accusative preposition τόν."""
    name = str(full_name).strip()
    if gender == "κύριος":
        words = [word[:-1] if word.endswith("ς") else word for word in name.split()]
        accusative_name = " ".join(words)
        return "τον κύριο " + accusative_name
    if gender == "κυρία":
        return "την κυρία " + name
    return name


def format_rent_period_text(year: int, month: int, rent_period_type: str) -> str:
    """Format a rent period for documents and notices."""
    _validate_month(month)
    if rent_period_type == "mid_month_15":
        previous_month = 12 if month == 1 else month - 1
        return (
            f"το διάστημα 15 {month_name_genitive(previous_month)} - "
            f"15 {month_name_genitive(month)} {year}"
        )
    return f"τον μήνα {month_name_accusative(month)} {year}"


_ONES = (
    "μηδέν", "ένα", "δύο", "τρία", "τέσσερα", "πέντε",
    "έξι", "επτά", "οκτώ", "εννέα", "δέκα", "ένδεκα", "δώδεκα",
    "δεκατρία", "δεκατέσσερα", "δεκαπέντε", "δεκαέξι", "δεκαεπτά",
    "δεκαοκτώ", "δεκαεννέα",
)
_TENS = ("", "", "είκοσι", "τριάντα", "σαράντα", "πενήντα", "εξήντα", "εβδομήντα", "ογδόντα", "ενενήντα")
_HUNDREDS_NOM = (
    "", "εκατό", "διακόσια", "τριακόσια", "τετρακόσια", "πεντακόσια",
    "εξακόσια", "επτακόσια", "οκτακόσια", "εννιακόσια",
)
_HUNDREDS_GEN = (
    "", "εκατό", "διακοσίων", "τριακοσίων", "τετρακοσίων", "πεντακοσίων",
    "εξακοσίων", "επτακοσίων", "οκτακοσίων", "εννιακοσίων",
)


def _under_thousand_nominative(number: int) -> str:
    if number < 20:
        return _ONES[number]

    result = ""
    hundred, remainder = divmod(number, 100)
    if hundred:
        result = _HUNDREDS_NOM[hundred]

    if remainder:
        tens, one = divmod(remainder, 10)
        if tens == 1:
            word = _ONES[10 + one]
        elif tens:
            word = _TENS[tens] + ((" " + _ONES[one]) if one else "")
        else:
            word = _ONES[one]
        result = (result + " " if result else "") + word

    return result


def _under_thousand_genitive(number: int) -> str:
    if number == 0:
        return "μηδέν"
    if number < 20:
        forms = (
            "μηδέν", "ενός", "δύο", "τριών", "τεσσάρων", "πέντε",
            "έξι", "επτά", "οκτώ", "εννέα", "δέκα", "ένδεκα", "δώδεκα",
            "δεκατριών", "δεκατεσσάρων", "δεκαπέντε", "δεκαέξι", "δεκαεπτά",
            "δεκαοκτώ", "δεκαεννέα",
        )
        return forms[number]

    result = ""
    hundred, remainder = divmod(number, 100)
    if hundred:
        result = _HUNDREDS_GEN[hundred]

    if remainder:
        tens, one = divmod(remainder, 10)
        if tens:
            if tens == 1:
                under_twenty = 10 + one
                word = {
                    11: "ένδεκα", 12: "δώδεκα", 13: "δεκατριών",
                    14: "δεκατεσσάρων", 15: "δεκαπέντε", 16: "δεκαέξι",
                    17: "δεκαεπτά", 18: "δεκαοκτώ", 19: "δεκαεννέα",
                }[under_twenty]
            else:
                word = {
                    2: "είκοσι", 3: "τριάντα", 4: "σαράντα", 5: "πενήντα",
                    6: "εξήντα", 7: "εβδομήντα", 8: "ογδόντα", 9: "ενενήντα",
                }[tens]
                if one:
                    word += " " + (
                        "ενός" if one == 1 else "δύο" if one == 2 else "τριών"
                        if one == 3 else "τεσσάρων" if one == 4 else _ONES[one]
                    )
        else:
            word = "ενός" if one == 1 else "δύο" if one == 2 else "τριών" if one == 3 else "τεσσάρων" if one == 4 else _ONES[one]
        result = (result + " " if result else "") + word

    return result


def _integer_to_words(number: int, case: str) -> str:
    if number == 0:
        return "μηδέν"

    if case == "genitive":
        scales = (
            (10**12, "τρισεκατομμύριο", "τρισεκατομμυρίων"),
            (10**9, "δισεκατομμύριο", "δισεκατομμυρίων"),
            (10**6, "εκατομμύριο", "εκατομμυρίων"),
            (10**3, "χιλιάδα", "χιλιάδων"),
        )
    else:
        scales = (
            (10**12, "τρισεκατομμύριο", "τρισεκατομμύρια"),
            (10**9, "δισεκατομμύριο", "δισεκατομμυρίων"),
            (10**6, "εκατομμύριο", "εκατομμυρίες"),
            (10**3, "χιλιάδα", "χιλιάδες"),
        )

    parts = []
    remaining = number
    for scale, singular, plural in scales:
        if remaining >= scale:
            quotient, remaining = divmod(remaining, scale)
            prefix = _under_thousand_genitive(quotient) if case == "genitive" else _under_thousand_nominative(quotient)
            scale_word = singular if quotient == 1 else plural
            parts.append((prefix + " " if prefix else "") + scale_word)

    if remaining:
        words = _under_thousand_genitive(remaining) if case == "genitive" else _under_thousand_nominative(remaining)
        parts.append(words)

    return " ".join(part for part in parts if part)


def amount_to_greek_words(amount: float | Decimal, case: str = "nominative") -> str:
    """Convert an amount into Greek words, including cents when present."""
    if case not in ("nominative", "genitive"):
        raise ValueError("case must be 'nominative' or 'genitive'")

    if isinstance(amount, bool):
        raise TypeError("amount must be a number")
    try:
        decimal_amount = Decimal(str(amount))
        if not decimal_amount.is_finite():
            raise InvalidOperation
        decimal_amount = abs(decimal_amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError) as exc:
        raise TypeError("amount must be a finite number") from exc

    euros = int(decimal_amount)
    cents = int((decimal_amount - Decimal(euros)) * 100)

    integer_words = _integer_to_words(euros, case)
    if cents:
        cents_words = _integer_to_words(cents, case)
        euro_unit = "ευρώ"
        cents_unit = "λεπτά" if case == "nominative" else "λεπτών"
        text = f"{integer_words} {euro_unit} και {cents_words} {cents_unit}"
    else:
        text = integer_words

    if decimal_amount != abs(Decimal(str(amount))):
        text = text
    negative = Decimal(str(amount)) < 0
    return ("μείον " if negative else "") + text


def format_doorbell_label(tenant_name: str, extra_name: str | None, floor_name: str, is_closed: bool) -> str:
    """Format the text used on a doorbell label."""
    if is_closed:
        return ""

    total_name = str(tenant_name)
    if extra_name:
        total_name += "\n" + str(extra_name)

    short_floor = str(floor_name)[:6] if len(str(floor_name)) > 12 else str(floor_name)
    separator = " " if len(total_name) > 15 else "\n"
    return f"{total_name}{separator}{short_floor}"
