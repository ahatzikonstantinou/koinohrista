"""Unit tests for the clean-slate v2 PDF generator (receipts & notices)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
import subprocess
import sys
from types import ModuleType

import pytest

from app.domain.building import (
    ApartmentOccupancyPeriodRecord,
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import CommonChargeAssessmentRecord, ExpenseBillRecord
from app.engines.billing_cycle_engine import build_monthly_actual_statement
from app.engines.split_ledger_engine import build_period_assessments, calculate_period_balance
from app.pdf_generator import (
    DoorbellsDocumentData,
    NoticeDocumentData,
    OilSettlementItem,
    OilTankChargeLayer,
    OilTankChargeItem,
    PaymentTargetItem,
    PdfRenderError,
    ReceiptDocumentData,
    RentReceiptAllocation,
    UtilitiesTableDocumentData,
    build_doorbells_context,
    build_receipt_context,
    build_utilities_table_context,
    get_default_template_body,
    get_placeholder_catalog,
    html_to_pdf_bytes,
    render_doorbells_html,
    render_doorbells_pdf,
    render_notice_html,
    render_notice_pdf,
    render_placeholder_template,
    render_receipt_html,
    render_receipt_pdf,
    render_utilities_table_html,
    render_utilities_table_pdf,
)


def _sample_building(*, includes_utilities: bool = True, rent_period_type: str = "calendar_month") -> BuildingRecord:
    return BuildingRecord(
        id=1,
        organization_id=1,
        name="Ευδόξου 26" if includes_utilities else "Ποσειδώνος 65",
        address="Ευδόξου 26" if includes_utilities else "Ποσειδώνος 65",
        city="Αθήνα",
        country_code="GR",
        base_currency="EUR",
        billing_model="monthly_actual",
        rent_period_type=rent_period_type,
        includes_utilities=includes_utilities,
        beneficiary_name="Χατζηκωνσταντίνου Αντώνης",
    )


def _sample_statement():
    bldg = _sample_building()
    apts = [
        ApartmentRecord(
            id=10,
            organization_id=1,
            building_id=1,
            name="1ος εξωτερικό",
            floor="1ος",
        ),
        ApartmentRecord(
            id=11,
            organization_id=1,
            building_id=1,
            name="Γκαρσονιέρα",
            floor="Δώμα",
        ),
    ]
    leases = [
        LeaseRecord(
            id=100,
            organization_id=1,
            apartment_id=10,
            tenant_name="Κοσσίδας Γιώργος",
            start_date=date(2025, 1, 1),
            monthly_rent=Decimal("450.00"),
            salutation_gender="κύριος",
        ),
        LeaseRecord(
            id=101,
            organization_id=1,
            apartment_id=11,
            tenant_name="Παπαγεωργίου Σόνια",
            start_date=date(2025, 3, 1),
            monthly_rent=Decimal("320.00"),
            salutation_gender="κυρία",
        ),
    ]
    profiles = [
        AllocationProfileRecord(
            id=1,
            organization_id=1,
            building_id=1,
            name="Γενικό",
            code="general",
            shares=(
                AllocationProfileShareRecord(apartment_id=10, share_value=Decimal("50.00")),
                AllocationProfileShareRecord(apartment_id=11, share_value=Decimal("50.00")),
            ),
        ),
        AllocationProfileRecord(
            id=2,
            organization_id=1,
            building_id=1,
            name="Πετρελαίου",
            code="heating",
            shares=(
                AllocationProfileShareRecord(apartment_id=10, share_value=Decimal("100.00")),
                AllocationProfileShareRecord(apartment_id=11, share_value=Decimal("0.00")),
            ),
        ),
    ]
    # Intentionally pass heating bill BEFORE general bill to verify §2.3.3 ordering
    bills = [
        ExpenseBillRecord(
            id=201,
            organization_id=1,
            building_id=1,
            title="Συντήρηση καυστήρα",
            billing_year=2026,
            billing_month=11,
            amount_base=Decimal("40.00"),
            allocation_profile_id=2,
            category="heating",
        ),
        ExpenseBillRecord(
            id=202,
            organization_id=1,
            building_id=1,
            title="Καθαρισμός κτηρίου",
            billing_year=2026,
            billing_month=11,
            amount_base=Decimal("60.00"),
            allocation_profile_id=1,
            category="general",
        ),
    ]
    occupancy = [
        ApartmentOccupancyPeriodRecord(
            organization_id=1, building_id=bldg.id, apartment_id=lease.apartment_id,
            valid_from=lease.start_date, occupant_display_name=lease.tenant_name,
        )
        for lease in leases
    ]
    stmt = build_monthly_actual_statement(bldg, apts, occupancy, bills, 2026, 11, profiles=profiles)
    return bldg, apts, leases, stmt


def test_pdf_generator_has_zero_db_or_framework_dependencies() -> None:
    code = (
        "import sys, app.pdf_generator; "
        "forbidden = [m for m in sys.modules if m.startswith(('sqlalchemy', 'fastapi', 'app.db', 'app.repositories', 'app.iam'))]; "
        "assert not forbidden, f'Forbidden imports: {forbidden}'; "
        "print('CLEAN_PDF_GENERATOR')"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "CLEAN_PDF_GENERATOR" in res.stdout


@pytest.mark.parametrize(
    ("currency", "lang", "unit", "display", "label"),
    [
        ("JPY", "en", "1", "3 JPY", "as 1st installment towards rent"),
        ("EUR", "el", "0.01", "0,03 €", "ως 1η δόση έναντι ενοικίου"),
        ("KWD", "en", "0.001", "0.003 KWD", "as 1st installment towards rent"),
    ],
)
def test_rent_receipt_uses_issued_cycles_and_minor_units(currency, lang, unit, display, label):
    building, apartments, leases, statement = _sample_statement()
    minor = Decimal(unit)
    october = RentReceiptAllocation(date(2026, 10, 1), date(2026, 11, 1), 8 * minor, 3 * minor,
                                    2 * minor, minor, currency, "october-share")
    november = RentReceiptAllocation(date(2026, 11, 15), date(2026, 12, 15), 10 * minor, 5 * minor,
                                     Decimal(0), 2 * minor, currency, "november-share")
    data = ReceiptDocumentData(
        building, apartments[0], 2026, 10, lease=leases[0], rent_allocations=(october, november),
        apartment_breakdown=statement.by_apartment()[apartments[0].id], lang=lang,
        custom_body="<p>Custom receipt {{rent_paid_amount}}</p>",
    )
    context = build_receipt_context(data)
    html = render_receipt_html(data)
    assert context["rent_paid_amount"] == display
    assert context["rent_payment_kind_text"] == ""
    assert html.count('class="utilities rent-allocations"') == 1
    october_text, november_text = october.period_text(lang), november.period_text(lang)
    table = html.split('class="utilities rent-allocations"', 1)[1].split("</table>", 1)[0]
    assert table.index(october_text) < table.index(october.installment(lang).label) < table.index(november_text)
    assert label in table.split(november_text, 1)[1]
    assert context["rent_period_text"] == f"{october_text}, {november_text}"
    assert not context["has_utilities"]
    explicit_table = render_receipt_html(replace(data, custom_body="{{ rent_breakdown_table }}"))
    assert explicit_table.count('class="utilities rent-allocations"') == 1
    notice = render_notice_html(NoticeDocumentData(building, apartments[0], 2026, 10, lease=leases[0]))
    assert "rent-allocations" not in notice


def test_rent_receipt_totals_count_each_payer_share_once_even_with_shared_cycle_start():
    building, apartments, leases, _ = _sample_statement()
    start = date(2026, 10, 1)
    first = RentReceiptAllocation(
        start, date(2026, 11, 1), Decimal("130.000"), Decimal("100.000"),
        Decimal("20.001"), Decimal("30.002"), "KWD", "first-share",
    )
    final = replace(first, previous_paid=Decimal("50.003"), current_payment=Decimal("49.997"))
    other = RentReceiptAllocation(
        start, date(2026, 10, 8), Decimal("70.000"), Decimal("60.000"),
        Decimal("0"), Decimal("15.004"), "KWD", "other-share",
    )
    data = ReceiptDocumentData(
        building, apartments[0], 2026, 10, lease=leases[0], lang="en",
        rent_allocations=(first, final, other),
        oil_settlements=(OilSettlementItem("Private oil settlement", Decimal("80")),),
    )

    context = build_receipt_context(data)
    assert context["rent_monthly_amount"] == "160.000 KWD"
    assert context["rent_previous_payments"] == "20.001 KWD"
    assert context["rent_paid_amount"] == "95.003 KWD"
    assert context["rent_remaining_balance"] == "44.996 KWD"
    assert context["total_payable_amount"] == "95.003 KWD"
    assert "first-share" not in render_receipt_html(data)
    assert "Private oil settlement" not in render_receipt_html(data)
    table = context["rent_breakdown_table"]
    assert table.count('<th scope="row">') == 3
    assert "49.997 KWD" in table
    assert "for final settlement" in table
    assert "as additional installment" in table
    assert "as 1st installment" in table

    with pytest.raises(ValueError, match="requires a single currency"):
        build_receipt_context(replace(data, rent_allocations=(first, replace(other, currency="EUR"))))


def test_oil_tank_pdf_renders_layered_move_out_and_offset_summary():
    building, apartments, leases, _ = _sample_statement()
    data = NoticeDocumentData(
        building=building,
        apartment=apartments[0],
        year=2026,
        month=11,
        lease=leases[0],
        lang="en",
        oil_tank_charge=OilTankChargeItem(
            measurement_date=date(2026, 11, 20),
            level_cm=Decimal("24"),
            liters=Decimal("900"),
            unit_price=Decimal("1.20"),
            share_pct=Decimal("50"),
            charge_amount=Decimal("420"),
            settlement_type="move_out",
            gross_amount=Decimal("600"),
            offset_amount=Decimal("180"),
            layers=(
                OilTankChargeLayer("N", date(2026, 11, 20), Decimal("500"), Decimal("1.25"), Decimal("50"), Decimal("312.50")),
                OilTankChargeLayer("N-1", date(2026, 10, 4), Decimal("400"), Decimal("1.10"), Decimal("50"), Decimal("220.00")),
            ),
        ),
    )
    html = render_notice_html(data)
    assert 'class="utilities oil-tank-layers"' in html
    assert "N-1" in html
    assert "500.00" in html
    assert "600.00" in html
    assert "180.00" in html
    assert "420.00" in html


def test_render_greek_receipt_with_engines_and_zero_percent_hiding() -> None:
    bldg, apts, leases, stmt = _sample_statement()
    by_apt = stmt.by_apartment()

    # Γκαρσονιέρα (apt_id=11) has 0% heating share -> Συντήρηση καυστήρα must be hidden (§2.3.3)
    garcon_html = render_receipt_html(
        ReceiptDocumentData(
            building=bldg,
            apartment=apts[1],
            year=2026,
            month=11,
            lease=leases[1],
            apartment_breakdown=by_apt[11],
            rent_paid_amount=Decimal("320.00"),
            issue_date=date(2026, 11, 5),
            lang="el",
        )
    )
    assert "ΑΠΟΔΕΙΞΗ ΕΙΣΠΡΑΞΗΣ ΕΝΟΙΚΙΟΥ &amp; ΚΟΙΝΟΧΡΗΣΤΩΝ" in garcon_html
    assert "την κυρία Παπαγεωργίου Σόνια" in garcon_html
    assert "για εξόφληση ενοικίου" in garcon_html
    assert "τον μήνα Νοέμβριο 2026" in garcon_html
    assert "Καθαρισμός κτηρίου" in garcon_html
    assert "Συντήρηση καυστήρα" not in garcon_html

    # 1ος εξωτερικό (apt_id=10): general appears before heating, installment wording & carryover
    balance = calculate_period_balance(
        previous_carryover=Decimal("-5.00"),
        current_period_charges=by_apt[10].total_tenant_charge,
        verified_payments=Decimal("20.00"),
    )
    first_html = render_receipt_html(
        ReceiptDocumentData(
            building=bldg,
            apartment=apts[0],
            year=2026,
            month=11,
            lease=leases[0],
            apartment_breakdown=by_apt[10],
            period_balance=balance,
            rent_paid_amount=Decimal("200.00"),
            previous_rent_paid=Decimal("100.00"),
            issue_date=date(2026, 11, 6),
            lang="el",
        )
    )
    assert "τον κύριο Κοσσίδα Γιώργο" in first_html
    assert "ως επιπλέον δόση έναντι ενοικίου" in first_html
    assert "διακοσίων ευρώ" in first_html
    assert first_html.index("Καθαρισμός κτηρίου") < first_html.index("Συντήρηση καυστήρα")
    assert "45,00 €" in first_html  # next_carryover = 70 - 5 - 20


def test_render_english_receipt_and_mid_month_15_period() -> None:
    bldg = _sample_building(includes_utilities=False, rent_period_type="mid_month_15")
    apt = ApartmentRecord(id=20, organization_id=1, building_id=2, name="2nd Floor", floor="2nd")
    lease = LeaseRecord(
        id=200,
        organization_id=1,
        apartment_id=20,
        tenant_name="Nikos Papadopoulos",
        start_date=date(2025, 1, 1),
        monthly_rent=Decimal("500.00"),
        salutation_gender="mr",
    )

    html = render_receipt_html(
        ReceiptDocumentData(
            building=bldg,
            apartment=apt,
            year=2026,
            month=11,
            lease=lease,
            rent_paid_amount=Decimal("500.00"),
            issue_date=date(2026, 11, 15),
            lang="en",
        )
    )
    assert "RENT &amp; COMMON CHARGES RECEIPT" in html
    assert "Mr. Nikos Papadopoulos" in html
    assert "τον κύριο" not in html
    assert "15 October - 15 November 2026" in html
    assert "for full rent settlement" in html
    assert "Period Common Charges Breakdown" not in html


def test_first_month_new_tenant_hides_utilities_on_receipt_only() -> None:
    bldg = _sample_building()
    apt = ApartmentRecord(
        id=30,
        organization_id=1,
        building_id=1,
        name="3ος",
    )
    lease = LeaseRecord(
        id=300,
        organization_id=1,
        apartment_id=30,
        tenant_name="Μαρία Ιωάννου",
        start_date=date(2026, 11, 1),
        monthly_rent=Decimal("600.00"),
        salutation_gender="κυρία",
    )
    bills = [
        ExpenseBillRecord(
            id=301,
            organization_id=1,
            building_id=1,
            title="ΔΕΗ Κοινοχρήστων",
            billing_year=2026,
            billing_month=11,
            amount_base=Decimal("50.00"),
        )
    ]
    profile = AllocationProfileRecord(
        organization_id=1,
        building_id=1,
        name="general",
        code="general",
        allocation_method="per_mill",
        is_default=True,
        shares=(AllocationProfileShareRecord(apartment_id=30, share_value=Decimal("1000.0000")),),
    )
    stmt = build_monthly_actual_statement(
        bldg,
        [apt],
        [ApartmentOccupancyPeriodRecord(
            organization_id=1, building_id=bldg.id, apartment_id=apt.id,
            valid_from=date(2026, 11, 1), occupant_display_name="Μαρία Ιωάννου",
        )],
        bills,
        2026,
        11,
        profiles=[profile],
    )
    breakdown = stmt.by_apartment()[30]
    assert breakdown.occupancy.is_first_month is True

    receipt_html = render_receipt_html(
        ReceiptDocumentData(
            building=bldg,
            apartment=apt,
            year=2026,
            month=11,
            lease=lease,
            apartment_breakdown=breakdown,
            lang="el",
        )
    )
    assert "ΔΕΗ Κοινοχρήστων" not in receipt_html

    notice_html = render_notice_html(
        NoticeDocumentData(
            building=bldg,
            apartment=apt,
            year=2026,
            month=11,
            lease=lease,
            apartment_breakdown=breakdown,
            due_date=date(2026, 11, 20),
            lang="el",
        )
    )
    assert "ΔΕΗ Κοινοχρήστων" in notice_html
    assert "20/11/2026" in notice_html


def test_cotenant_and_closed_coowner_notices() -> None:
    bldg, apts, leases, stmt = _sample_statement()
    by_apt = stmt.by_apartment()

    # Co-tenant 50% share on 1ος εξωτερικό (total tenant charge = 70.00 -> 35.00 share)
    cotenant = LeasePayerRecord(
        id=501,
        organization_id=1,
        lease_id=100,
        payer_name="Άννα Δημητρίου",
        payer_role="co_tenant",
        split_type="percentage",
        split_value=Decimal("50.00"),
    )
    assessment = CommonChargeAssessmentRecord(
        id=901,
        organization_id=1,
        statement_id=1,
        apartment_id=10,
        lease_id=100,
        lease_payer_id=501,
        payer_responsibility="tenant",
        amount_due=Decimal("35.00"),
        amount_paid=Decimal("10.00"),
        status="partially_paid",
    )
    cotenant_notice = render_notice_html(
        NoticeDocumentData(
            building=bldg,
            apartment=apts[0],
            year=2026,
            month=11,
            lease=leases[0],
            lease_payer=cotenant,
            apartment_breakdown=by_apt[10],
            assessment=assessment,
            oil_settlements=(
                OilSettlementItem(
                    description="Αγορά πετρελαίου 10/11/2026",
                    charge_amount=Decimal("120.00"),
                    paid_amount=Decimal("40.00"),
                    balance_amount=Decimal("80.00"),
                ),
            ),
            oil_tank_charge=OilTankChargeItem(
                measurement_date=date(2026, 11, 1),
                level_cm=Decimal("25.00"),
                liters=Decimal("500.00"),
                unit_price=Decimal("1.25"),
                share_pct=Decimal("14.00"),
                charge_amount=Decimal("87.50"),
            ),
            lang="el",
        )
    )
    assert "Άννα Δημητρίου" in cotenant_notice
    assert "Συγκάτοικος" in cotenant_notice
    assert "50,00%" in cotenant_notice
    assert "35,00 €" in cotenant_notice
    assert "Αγορά πετρελαίου 10/11/2026" in cotenant_notice
    assert "500,00" in cotenant_notice
    assert "87,50 €" in cotenant_notice

    # Closed apartment -> co-owner usufruct notice
    closed_apt = apts[0]
    closed_stmt = build_monthly_actual_statement(
        bldg,
        [closed_apt],
        [],
        [
            ExpenseBillRecord(
                id=205,
                organization_id=1,
                building_id=1,
                title="Αποχέτευση",
                billing_year=2026,
                billing_month=11,
                amount_base=Decimal("100.00"),
            )
        ],
        2026,
        11,
        profiles=[
            AllocationProfileRecord(
                organization_id=1,
                building_id=1,
                name="general",
                code="general",
                allocation_method="per_mill",
                is_default=True,
                shares=(AllocationProfileShareRecord(apartment_id=10, share_value=Decimal("1000.0000")),),
            )
        ],
    )
    owner = UnitOwnerRecord(
        id=801,
        organization_id=1,
        apartment_id=10,
        owner_name="Αχιλλέας Χατζηκωνσταντίνου",
        ownership_share_pct=Decimal("50.00"),
        ownership_type="usufruct",
    )
    owner_notice = render_notice_html(
        NoticeDocumentData(
            building=bldg,
            apartment=closed_apt,
            year=2026,
            month=11,
            lease=None,
            unit_owner=owner,
            apartment_breakdown=closed_stmt.by_apartment()[10],
            assessment=CommonChargeAssessmentRecord(
                id=902,
                organization_id=1,
                statement_id=2,
                apartment_id=10,
                unit_owner_id=801,
                payer_responsibility="owner",
                amount_due=Decimal("15.00"),
                status="unpaid",
            ),
            lang="en",
        )
    )
    assert "1ος εξωτερικό (vacant)" in owner_notice
    assert "Αχιλλέας Χατζηκωνσταντίνου" in owner_notice
    assert "Usufruct" in owner_notice
    assert "50.00%" in owner_notice
    assert "15.00 €" in owner_notice


def test_custom_placeholders_and_ssti_xss_safety() -> None:
    bldg, apts, leases, stmt = _sample_statement()
    by_apt = stmt.by_apartment()

    # Verify placeholder catalog & default bodies exist
    keys = {item["key"] for item in get_placeholder_catalog()}
    assert {"salutation_accusative", "utilities_bills_table", "rent_paid_amount_words"}.issubset(keys)
    assert "{{salutation_accusative}}" in get_default_template_body("receipt", lang="el")
    assert "{{utilities_summary_line}}" in get_default_template_body("notice", lang="en")
    with pytest.raises(ValueError, match="Unknown template_key"):
        get_default_template_body("other")

    # Malicious tenant name + malicious custom template body (SSTI & XSS vectors)
    xss_lease = LeaseRecord(
        id=199,
        organization_id=1,
        apartment_id=10,
        tenant_name='<script>alert(1)</script>Γιώργος',
        start_date=date(2025, 1, 1),
        monthly_rent=Decimal("400.00"),
    )
    custom_body = (
        '<p onclick="evil()">Tenant: {{tenant_name}} | Eval: {{ 7*7 }} | '
        'Dunder: {{ "".__class__ }} | Unknown: {{does_not_exist}}</p>'
        '<script>steal()</script>'
        '{{utilities_bills_table}}'
    )
    html = render_receipt_html(
        ReceiptDocumentData(
            building=bldg,
            apartment=apts[0],
            year=2026,
            month=11,
            lease=xss_lease,
            apartment_breakdown=by_apt[10],
            custom_title="Custom Receipt Title",
            custom_body=custom_body,
            custom_css="body { color: #222; } </style><script>bad()</script>",
            lang="en",
        )
    )
    assert "Custom Receipt Title" in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<script>steal()</script>" not in html
    assert "onclick=" not in html
    assert "Eval: 49" not in html  # {{ 7*7 }} must NOT be evaluated
    assert "__class__" not in html
    assert "</style><script>" not in html
    assert "Καθαρισμός κτηρίου" in html

    # Direct render_placeholder_template check
    rendered = str(render_placeholder_template("<b>{{a}}</b>{{missing}}", {"a": "x<y>"}))
    assert rendered == "<b>x&lt;y&gt;</b>"


def test_pdf_rendering_with_mocked_weasyprint_and_missing_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    bldg, apts, leases, stmt = _sample_statement()
    by_apt = stmt.by_apartment()

    captured: list[tuple[str, str | None]] = []

    class _FakeHTML:
        def __init__(self, string: str, base_url: str | None = None):
            captured.append((string, base_url))

        def write_pdf(self) -> bytes:
            return b"%PDF-1.4\n%fake-pdf\n"

    fake_weasy = ModuleType("weasyprint")
    fake_weasy.HTML = _FakeHTML
    monkeypatch.setitem(sys.modules, "weasyprint", fake_weasy)

    receipt_pdf = render_receipt_pdf(
        ReceiptDocumentData(
            building=bldg,
            apartment=apts[0],
            year=2026,
            month=11,
            lease=leases[0],
            apartment_breakdown=by_apt[10],
        )
    )
    notice_pdf = render_notice_pdf(
        NoticeDocumentData(
            building=bldg,
            apartment=apts[0],
            year=2026,
            month=11,
            lease=leases[0],
            apartment_breakdown=by_apt[10],
        )
    )
    assert receipt_pdf.startswith(b"%PDF-1.4")
    assert notice_pdf.startswith(b"%PDF-1.4")
    assert len(captured) == 2
    assert "Κοσσίδα Γιώργο" in captured[0][0]
    assert "ΕΙΔΟΠΟΙΗΣΗ ΚΟΙΝΟΧΡΗΣΤΩΝ" in captured[1][0]

    # When WeasyPrint backend raises OSError (e.g. missing libgobject on Windows), wrap cleanly
    class _BrokenHTML:
        def __init__(self, *args, **kwargs):
            raise OSError("cannot load library 'libgobject-2.0-0'")

    fake_weasy.HTML = _BrokenHTML
    with pytest.raises(PdfRenderError, match="WeasyPrint"):
        html_to_pdf_bytes("<html></html>")


def test_utilities_table_dynamic_building_assessments_and_zero_percent_rules() -> None:
    # Dynamic building (NOT Ευδόξου 26) without oil tank
    bldg = BuildingRecord(
        id=9,
        organization_id=1,
        name="Ακροπόλεως 12",
        address="Ακροπόλεως 12",
        city="Θεσσαλονίκη",
        includes_utilities=True,
        module_overrides={"has_oil_tank": False},
        beneficiary_name="Ελένη Μάρκου",
    )
    apts = [
        ApartmentRecord(
            id=1,
            organization_id=1,
            building_id=9,
            name="1ος",
        ),
        ApartmentRecord(
            id=2,
            organization_id=1,
            building_id=9,
            name="2ος",
        ),
    ]
    occupancy = [
        ApartmentOccupancyPeriodRecord(
            organization_id=1,
            building_id=9,
            apartment_id=1,
            occupant_display_name="Δημήτρης Πέτρου",
            valid_from=date(2025, 1, 1),
        )
    ]
    # Apt 2 is closed -> owner resolution excludes bare_ownership
    owners = [
        UnitOwnerRecord(
            id=1,
            organization_id=1,
            apartment_id=2,
            owner_name="Νικόλαος Ψιλός",
            ownership_type="bare_ownership",
            ownership_share_pct=Decimal("50.00"),
        ),
        UnitOwnerRecord(
            id=2,
            organization_id=1,
            apartment_id=2,
            owner_name="Σοφία Επικαρπίας",
            ownership_type="usufruct",
            ownership_share_pct=Decimal("100.00"),
        ),
    ]
    profiles = [
        AllocationProfileRecord(
            id=1,
            organization_id=1,
            building_id=9,
            name="Γενικό",
            code="general",
            shares=(
                AllocationProfileShareRecord(apartment_id=1, share_value=Decimal("60.00")),
                AllocationProfileShareRecord(apartment_id=2, share_value=Decimal("40.00")),
            ),
        ),
        AllocationProfileRecord(
            id=2,
            organization_id=1,
            building_id=9,
            name="Θέρμανση",
            code="heating",
            shares=(
                AllocationProfileShareRecord(apartment_id=1, share_value=Decimal("100.00")),
                AllocationProfileShareRecord(apartment_id=2, share_value=Decimal("0.00")),
            ),
        ),
    ]
    # Heating bill listed first + zero-amount bill that should be hidden (§2.3.3)
    bills = [
        ExpenseBillRecord(
            id=1,
            organization_id=1,
            building_id=9,
            title="Φυσικό Αέριο Κεντρικό",
            billing_year=2026,
            billing_month=11,
            amount_base=Decimal("50.00"),
            allocation_profile_id=2,
            category="heating",
        ),
        ExpenseBillRecord(
            id=2,
            organization_id=1,
            building_id=9,
            title="Καθαρισμός Κτηρίου",
            billing_year=2026,
            billing_month=11,
            amount_base=Decimal("100.00"),
            allocation_profile_id=1,
            category="general",
        ),
        ExpenseBillRecord(
            id=3,
            organization_id=1,
            building_id=9,
            title="Μηδενικός Λογαριασμός",
            billing_year=2026,
            billing_month=11,
            amount_base=Decimal("0.00"),
            allocation_profile_id=1,
            category="general",
        ),
    ]
    stmt = build_monthly_actual_statement(bldg, apts, occupancy, bills, 2026, 11, profiles=profiles)
    period_assessments = build_period_assessments(stmt, owners, statement_id=50)
    by_apt = stmt.by_apartment()
    pb1 = calculate_period_balance(
        previous_carryover=Decimal("10.00"),
        current_period_charges=by_apt[1].total_tenant_charge,
        verified_payments=Decimal("50.00"),
    )

    data = UtilitiesTableDocumentData(
        building=bldg,
        statement=stmt,
        assessments=period_assessments,
        period_balances={1: pb1},
        unit_owners=owners,
        issue_date=date(2026, 11, 5),
        lang="el",
    )
    ctx = build_utilities_table_context(data)
    assert ctx["show_oil_purchase"] is False
    assert len(ctx["rows"]) == 2
    assert ctx["rows"][1]["is_closed"] is True
    assert ctx["rows"][1]["tenant_name"] == "Σοφία Επικαρπίας"
    assert "Νικόλαος Ψιλός" not in ctx["rows"][1]["tenant_name"]

    html = render_utilities_table_html(data)
    assert "ΠΙΝΑΚΑΣ ΚΟΙΝΟΧΡΗΣΤΩΝ — Ακροπόλεως 12" in html
    assert "ΕΥΔΟΞΟΥ 26" not in html
    assert "Δημήτρης Πέτρου" in html
    assert "2ος (κλειστό)" in html
    assert "Αγορά πετρελαίου" not in html
    assert "Μηδενικός Λογαριασμός" not in html
    assert html.index("Καθαρισμός Κτηρίου") < html.index("Φυσικό Αέριο Κεντρικό")
    assert "10,00" in html  # previous_carryover on apt 1

    # English rendering + explicit oil purchase balances shows oil column
    en_html = render_utilities_table_html(
        UtilitiesTableDocumentData(
            building=bldg,
            statement=stmt,
            assessments=period_assessments,
            oil_purchase_balances={1: Decimal("25.50")},
            unit_owners=owners,
            lang="en",
        )
    )
    assert "COMMON CHARGES TABLE — Ακροπόλεως 12" in en_html
    assert "Oil Purchase" in en_html
    assert "25.50" in en_html
    assert "2ος (vacant)" in en_html


def test_doorbells_nameplate_formatting_and_pdf_wrappers(monkeypatch: pytest.MonkeyPatch) -> None:
    bldg = _sample_building()
    apts = [
        ApartmentRecord(id=1, organization_id=1, building_id=1, name="1ος εξωτερικό"),  # len=14 -> "1ος εξ"
        ApartmentRecord(id=2, organization_id=1, building_id=1, name="Γκαρσονιέρα"),     # len=11 -> "Γκαρσονιέρα"
        ApartmentRecord(id=3, organization_id=1, building_id=1, name="2ος εσωτερικό"),  # closed
        ApartmentRecord(id=4, organization_id=1, building_id=1, name="4ος", is_active=False),
    ]
    occupancy = [
        ApartmentOccupancyPeriodRecord(
            id=11,
            organization_id=1,
            building_id=1,
            apartment_id=1,
            occupant_display_name="Κοσσίδας Γιώργος\nΙατρείο",
            valid_from=date(2025, 1, 1),
        ),
        ApartmentOccupancyPeriodRecord(
            id=12,
            organization_id=1,
            building_id=1,
            apartment_id=2,
            occupant_display_name="Σόνια Π.",
            valid_from=date(2025, 1, 1),
        ),
    ]
    data = DoorbellsDocumentData(
        building=bldg,
        apartments=apts,
        occupancy_periods=occupancy,
        year=2026,
        month=11,
        lang="el",
    )
    ctx = build_doorbells_context(data)
    assert len(ctx["doorbells"]) == 3  # inactive apt 4 excluded
    assert ctx["doorbells"][0]["text"] == "Κοσσίδας Γιώργος\nΙατρείο 1ος εξ"
    assert ctx["doorbells"][1]["text"] == "Σόνια Π.\nΓκαρσονιέρα"
    assert ctx["doorbells"][2]["closed"] is True

    html = render_doorbells_html(data)
    assert "Κοσσίδας Γιώργος\nΙατρείο 1ος εξ" in html
    assert "Σόνια Π.\nΓκαρσονιέρα" in html
    assert html.count('<div class="label">') == 2

    # With include_closed=True, closed apartment emits an empty nameplate slot
    html_with_closed = render_doorbells_html(
        DoorbellsDocumentData(
            building=bldg,
            apartments=apts,
            occupancy_periods=occupancy,
            year=2026,
            month=11,
            include_closed=True,
        )
    )
    assert html_with_closed.count('<div class="label">') == 3

    # Verify PDF wrappers for utilities table and doorbells
    captured: list[str] = []

    class _FakeHTML:
        def __init__(self, string: str, base_url: str | None = None):
            captured.append(string)

        def write_pdf(self) -> bytes:
            return b"%PDF-1.4\n%fake-pdf\n"

    fake_weasy = ModuleType("weasyprint")
    fake_weasy.HTML = _FakeHTML
    monkeypatch.setitem(sys.modules, "weasyprint", fake_weasy)

    bldg2, _, _, stmt2 = _sample_statement()
    table_pdf = render_utilities_table_pdf(
        UtilitiesTableDocumentData(building=bldg2, statement=stmt2)
    )
    bells_pdf = render_doorbells_pdf(data)
    assert table_pdf.startswith(b"%PDF-1.4")
    assert bells_pdf.startswith(b"%PDF-1.4")
    assert len(captured) == 2
    assert "ΠΙΝΑΚΑΣ ΚΟΙΝΟΧΡΗΣΤΩΝ — Ευδόξου 26" in captured[0]
    assert "Σόνια Π." in captured[1]


def test_separate_catalogs_credit_offset_notice_and_targets_receipt() -> None:
    notice_keys = {item["key"] for item in get_placeholder_catalog("notice")}
    receipt_keys = {item["key"] for item in get_placeholder_catalog("receipt")}
    statement_keys = {item["key"] for item in get_placeholder_catalog("statement")}
    assert "credit_applied_amount" in notice_keys
    assert "rent_monthly_amount" not in notice_keys
    assert "surplus_credit_amount" not in notice_keys
    assert "payment_targets_table" in receipt_keys
    assert "surplus_credit_amount" in receipt_keys
    assert "utilities_current_charges" in statement_keys
    assert "signatures_block" not in statement_keys

    bldg, apts, leases, stmt = _sample_statement()
    by_apt = stmt.by_apartment()

    # Notice custom body hides disallowed rent/surplus placeholders and shows applied credit
    notice_html = render_notice_html(
        NoticeDocumentData(
            building=bldg,
            apartment=apts[0],
            year=2026,
            month=11,
            lease=leases[0],
            apartment_breakdown=by_apt[10],
            credit_applied_amount=Decimal("10.00"),
            custom_body="<p>Credit={{credit_applied_amount}}|Rent={{rent_monthly_amount}}|Surplus={{surplus_credit_amount}}</p>",
            lang="el",
        )
    )
    assert "Credit=10,00 €" in notice_html
    assert "Rent=|" in notice_html
    assert "Surplus=</p>" in notice_html
    assert "60,00 €" in notice_html  # 70 - 10 net payable

    # Receipt renders payment targets and surplus credit block
    receipt_html = render_receipt_html(
        ReceiptDocumentData(
            building=bldg,
            apartment=apts[0],
            year=2026,
            month=11,
            lease=leases[0],
            payment_targets=(
                PaymentTargetItem(
                    target_type="standalone",
                    description="Υδραυλικές εργασίες",
                    period_text="Νοέμβριος 2026",
                    applied_amount=Decimal("80.00"),
                    currency="EUR",
                ),
            ),
            surplus_credit_amount=Decimal("20.00"),
            lang="el",
        )
    )
    assert "payment-targets" in receipt_html
    assert "Υδραυλικές εργασίες" in receipt_html
    assert "80,00 €" in receipt_html
    assert "20,00 €" in receipt_html
    assert "100,00 €" in receipt_html  # payment_amount_received = 80 + 20
