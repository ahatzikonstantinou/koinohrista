"""Targeted tests for Step 7: PDF context preparation and notice/receipt templates."""

from decimal import Decimal
from pathlib import Path

from app.pdf_generator import (
    DEFAULT_NOTICE_HTML,
    jinja_env,
    prepare_context,
)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates" / "pdf"


def test_prepare_context_populates_and_formats_supply_charges():
    ctx = prepare_context(
        {
            "currency_symbol": "€",
            "row": {
                "general_tenant_charge": Decimal("45.50"),
                "heating_tenant_charge": Decimal("30.00"),
                "supply_charges": [
                    {
                        "supply_id": 1,
                        "supply_name": "ΔΕΗ Κοινοχρήστων",
                        "is_oil": False,
                        "tenant_charge": Decimal("45.50"),
                        "owner_charge": Decimal("0.00"),
                    },
                    {
                        "supply_id": 2,
                        "supply_name": "Πετρέλαιο",
                        "is_oil": True,
                        "tenant_charge": Decimal("30.00"),
                        "owner_charge": Decimal("5.00"),
                    },
                ],
            },
            "utility_bills": [{"description": "ΔΕΗ", "amount": Decimal("120.00")}],
        }
    )

    assert ctx["general_tenant_charge"] == Decimal("45.50")
    assert ctx["heating_tenant_charge"] == Decimal("30.00")
    assert ctx["utility_bills"][0]["amount"] == "120,00 €"
    assert len(ctx["supply_charges"]) == 2
    assert ctx["supply_charges"][0]["supply_name"] == "ΔΕΗ Κοινοχρήστων"
    assert ctx["supply_charges"][0]["tenant_charge"] == "45,50 €"
    assert ctx["supply_charges"][0]["amount"] == "45,50 €"
    assert ctx["supply_charges"][1]["owner_charge"] == "5,00 €"


def test_prepare_context_clears_supply_charges_when_no_utilities():
    ctx = prepare_context(
        {
            "includes_utilities": False,
            "supply_charges": [{"supply_name": "ΔΕΗ", "tenant_charge": Decimal("10.00")}],
            "utility_bills": [{"description": "ΔΕΗ", "amount": Decimal("10.00")}],
            "general_tenant_charge": Decimal("10.00"),
            "heating_tenant_charge": Decimal("20.00"),
        }
    )

    assert ctx["supply_charges"] == []
    assert ctx["utility_bills"] == []
    assert ctx["utility_rows"] == []
    assert ctx["general_tenant_charge"] == Decimal("0.00")
    assert ctx["heating_tenant_charge"] == Decimal("0.00")


def test_notice_and_receipt_templates_have_no_reference_codes():
    assert "notice_ref_block" not in DEFAULT_NOTICE_HTML
    assert "notice_reference_code" not in DEFAULT_NOTICE_HTML
    assert "KOIN-" not in DEFAULT_NOTICE_HTML

    notice_src = (TEMPLATES_DIR / "notice.html").read_text(encoding="utf-8")
    receipt_src = (TEMPLATES_DIR / "receipt.html").read_text(encoding="utf-8")

    for src in (notice_src, receipt_src):
        assert "notice_reference_code" not in src
        assert "rent_reference_code" not in src
        assert "KOIN-" not in src
        assert "RENT-" not in src


def test_notice_template_renders_supply_charges():
    data = prepare_context(
        {
            "tenant_name": "Γιώργος Παπαδόπουλος",
            "apartment_name": "Α1",
            "period_text": "Οκτώβριος 2026",
            "amount": Decimal("75.50"),
            "supply_charges": [
                {"supply_name": "ΔΕΗ Κοινοχρήστων", "tenant_charge": Decimal("45.50")},
                {"supply_name": "Πετρέλαιο", "tenant_charge": Decimal("30.00")},
            ],
        }
    )
    html = jinja_env.get_template("notice.html").render(**data)
    assert "ΔΕΗ Κοινοχρήστων" in html
    assert "45,50 €" in html
    assert "Πετρέλαιο" in html
    assert "30,00 €" in html
    assert "75,50 €" in html


def test_prepare_context_propagates_previous_balance_and_special_tracking():
    ctx = prepare_context(
        {
            "currency_symbol": "€",
            "row": {
                "previous_balance": Decimal("25.40"),
                "monthly_charge": Decimal("60.00"),
                "paid_amount": Decimal("50.00"),
                "next_month_balance": Decimal("35.40"),
                "special_tracking": {
                    "charged": Decimal("120.00"),
                    "collected": Decimal("80.00"),
                    "balance": Decimal("40.00"),
                    "advances": Decimal("15.00"),
                    "items": [
                        {
                            "bill_id": 10,
                            "title": "Πετρέλαιο Δεκεμβρίου",
                            "period": "2026-12",
                            "charged": Decimal("120.00"),
                            "collected": Decimal("80.00"),
                            "balance": Decimal("40.00"),
                        }
                    ],
                    "advance_items": [
                        {
                            "supply_id": 2,
                            "supply_name": "Πετρέλαιο",
                            "total_paid": Decimal("15.00"),
                            "absorbed": Decimal("0.00"),
                            "available": Decimal("15.00"),
                        }
                    ],
                },
            },
        }
    )

    assert ctx["previous_balance"] == Decimal("25.40")
    assert ctx["special_tracking"]["charged"] == "120,00 €"
    assert ctx["special_tracking"]["balance"] == "40,00 €"
    assert ctx["special_tracking"]["advances"] == "15,00 €"
    assert len(ctx["special_tracking_items"]) == 1
    assert ctx["special_tracking_items"][0]["title"] == "Πετρέλαιο Δεκεμβρίου"
    assert ctx["special_tracking_items"][0]["balance"] == "40,00 €"
    assert ctx["special_tracking"]["advance_items"][0]["available"] == "15,00 €"

    ctx_no_util = prepare_context({"includes_utilities": False, "previous_balance": Decimal("25.40")})
    assert ctx_no_util["previous_balance"] == Decimal("0.00")
    assert ctx_no_util["special_tracking_items"] == []
