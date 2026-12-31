from __future__ import annotations

import io
import json
import subprocess
import sys
from datetime import date, datetime, timezone
from decimal import Decimal

import openpyxl
import pytest
from sqlalchemy.orm import Session

from app.db.models import IamOrganization, IamUser
from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.domain.rent import (
    DepositMovementRecord,
    LeaseRentTermRecord,
    RentChargeBeneficiaryRecord,
    RentChargePayerRecord,
    RentChargeRecord,
    RentSettlementRecord,
)
from app.exporter import (
    BUILTIN_THEMES,
    ExcelExporter,
    ExcelTheme,
    ExportScope,
    ThemeValidationError,
    export_bundle_to_xlsx,
    export_organization_to_xlsx,
    mask_tax_id,
    resolve_theme,
    sanitize_formula_cell,
    sanitize_iban_value,
)
from app.iam.crypto import FieldCryptoService
from app.importer import (
    CANONICAL_SHEETS,
    META_SHEET_NAME,
    SCHEMA_VERSION,
    SHEET_ALLOCATION_PROFILES,
    SHEET_APARTMENTS_OWNERS,
    SHEET_BUILDINGS,
    SHEET_CARRYOVERS,
    SHEET_EXPENSE_BILLS,
    SHEET_LEASES,
    SHEET_OIL_PURCHASES,
    SHEET_OIL_MEASUREMENTS,
    SHEET_PAYMENTS,
    AllocationShareRow,
    ApartmentRow,
    BuildingRow,
    CanonicalExcelAdapter,
    CarryoverRow,
    ExpenseBillRow,
    LeaseRow,
    OilPurchaseRow,
    OilTankBalanceRow,
    OwnerRow,
    PaymentRow,
    WorkbookBundle,
    read_spreadsheet,
)
from app.importer import schema
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyLedgerRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository


def test_exporter_package_has_zero_framework_dependencies() -> None:
    """Importing app.exporter in a fresh interpreter must not load SQLAlchemy, FastAPI, or Pydantic."""
    code = (
        "import sys, app.exporter; "
        "forbidden = [m for m in ('sqlalchemy', 'fastapi', 'pydantic') if m in sys.modules]; "
        "assert not forbidden, f'Forbidden imports loaded: {forbidden}'; "
        "print('CLEAN_EXPORTER_IMPORTS')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CLEAN_EXPORTER_IMPORTS" in result.stdout


def test_theme_presets_json_roundtrip_and_strict_hex_validation() -> None:
    assert set(BUILTIN_THEMES) == {"corporate_navy", "emerald_clean", "warm_minimal", "high_contrast"}

    for name, preset in BUILTIN_THEMES.items():
        assert resolve_theme(name) == preset
        roundtripped = ExcelTheme.from_json(preset.to_json())
        assert roundtripped == preset

    custom = resolve_theme(
        {
            "preset": "emerald_clean",
            "name": "admin_custom",
            "header_bg": "#1a2b3c",
            "sheet_tab_colors": {SHEET_BUILDINGS: "#ff00aa"},
        }
    )
    assert custom.name == "admin_custom"
    assert custom.header_bg == "#1A2B3C"
    assert custom.tab_color_for_sheet(SHEET_BUILDINGS) == "#FF00AA"
    assert custom.tab_color_for_sheet(SHEET_LEASES) == BUILTIN_THEMES["emerald_clean"].tab_color_tenancy

    for bad_hex in ("#FFF", "1B365D", "#GGGGGG", "#12345678", "red", "", None, 123456):
        with pytest.raises(ThemeValidationError):
            ExcelTheme(header_bg=bad_hex)  # type: ignore[arg-type]

    with pytest.raises(ThemeValidationError):
        ExcelTheme(sheet_tab_colors={SHEET_BUILDINGS: "#12345"})
    with pytest.raises(ThemeValidationError):
        ExcelTheme(header_font_size=4)
    with pytest.raises(ThemeValidationError):
        resolve_theme("nonexistent_theme")
    with pytest.raises(ThemeValidationError):
        ExcelTheme.from_dict({"unknown_field": "#112233"})


@pytest.mark.parametrize("language", ["el", "en"])
def test_manual_expense_amounts_survive_workbook_export(language: str) -> None:
    first = "11111111-1111-4111-8111-111111111111"
    second = "22222222-2222-4222-8222-222222222222"
    amounts = {first: "60.00", second: "90.00"}
    bundle = WorkbookBundle(
        buildings=(BuildingRow(name="Building", address="Street 1"),),
        apartments=(
            ApartmentRow(building_address="Street 1", name="A1", public_uuid=first),
            ApartmentRow(building_address="Street 1", name="A2", public_uuid=second),
        ),
        expense_bills=(ExpenseBillRow(
            building_address="Street 1", title="Shared repair", billing_year=2026, billing_month=12,
            amount_base=Decimal("150.00"), collection_mode="standalone", status="draft",
            include_in_monthly_sheet=False, manual_amounts=amounts,
        ),),
    )
    workbook = ExcelExporter().export_bundle_to_xlsx(bundle, lang=language)
    parsed = CanonicalExcelAdapter().parse_file(workbook, filename="manual.xlsx")
    assert not parsed.has_errors, parsed.warnings
    bill, = parsed.bundle.expense_bills
    assert bill.manual_amounts == amounts


def test_bundle_export_styling_validations_and_security_sanitization() -> None:
    bundle = WorkbookBundle(
        buildings=(
            BuildingRow(
                name="=CMD|'/C calc'!A0",
                address="Ευδόξου 26",
                city="Αθήνα",
                rent_period_type="mid_month_15",
                includes_utilities=False,
                has_oil_tank=True,
                oil_cm_to_liters=Decimal("20.0000"),
                initial_reserve_fund=Decimal("500.00"),
                beneficiary_name="+Malicious Beneficiary",
                iban_masked="GR1601101250000000012300695",  # raw IBAN must be masked!
            ),
        ),
        apartments=(
            ApartmentRow(
                building_address="Ευδόξου 26",
                name="1ος εξωτερικό",
                floor="1",
                sqm=Decimal("78.50"),
                property_identifiers={"kaek": "050123456789", "afm": "123456789"},
            ),
        ),
        owners=(
            OwnerRow(
                building_address="Ευδόξου 26",
                apartment_name="1ος εξωτερικό",
                owner_name="Συνιδιοκτήτης Α",
                ownership_share_pct=Decimal("60.0000"),
                payout_iban_masked="GR16 0110 1250 0000 0001 2300 695",
            ),
            OwnerRow(
                building_address="Ευδόξου 26",
                apartment_name="1ος εξωτερικό",
                owner_name="Συνιδιοκτήτης Β",
                ownership_share_pct=Decimal("40.0000"),
                ownership_type="usufruct",
            ),
        ),
        allocation_shares=(
            AllocationShareRow(
                building_address="Ευδόξου 26",
                profile_name="Γενικά",
                apartment_name="1ος εξωτερικό",
                share_value=Decimal("120.0000"),
                is_default=True,
            ),
        ),
        leases=(
            LeaseRow(
                building_address="Ευδόξου 26",
                apartment_name="1ος εξωτερικό",
                tenant_name="@TenantName",
                start_date=date(2026, 1, 1),
                monthly_rent=Decimal("650.00"),
                opening_balance=Decimal("-45.20"),  # numeric negative MUST stay numeric!
                notes="\t=HYPERLINK(\"http://evil\")",
            ),
        ),
        expense_bills=(
            ExpenseBillRow(
                building_address="Ευδόξου 26",
                title="-2+3",
                billing_year=2026,
                billing_month=12,
                amount_base=Decimal("140.50"),
                bill_date=date(2026, 12, 5),
                category="heating_oil",
            ),
        ),
        payments=(
            PaymentRow(
                building_address="Ευδόξου 26",
                apartment_name="1ος εξωτερικό",
                payment_date=date(2026, 12, 10),
                amount_base=Decimal("650.00"),
                target_type="common_charge_assessment",
                receipt_printed=True,
            ),
        ),
        oil_purchases=(
            OilPurchaseRow(
                building_address="Ευδόξου 26",
                purchase_date=date(2026, 11, 20),
                liters=Decimal("700.0000"),
                price_per_liter=Decimal("1.1400"),
                total_cost=Decimal("798.00"),
            ),
        ),
        oil_tank_balances=(
            OilTankBalanceRow(
                building_address="Ευδόξου 26",
                measured_at=datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc),
                level_cm=Decimal("42.5000"),
                liters=Decimal("850.0000"),
                unit_price=Decimal("1.1400"),
                estimated_value=Decimal("969.00"),
            ),
        ),
        carryovers=(
            CarryoverRow(
                building_address="Ευδόξου 26",
                apartment_name="1ος εξωτερικό",
                billing_year=2026,
                billing_month=11,
                tenant_name="Tenant",
                carryover_balance=Decimal("-12.30"),
            ),
        ),
    )

    xlsx_bytes = export_bundle_to_xlsx(bundle, theme="corporate_navy", organization_uuid="org-uuid-1")
    raw_wb = read_spreadsheet(xlsx_bytes, filename="roundtrip.xlsx")
    assert raw_wb.sheet_names == CANONICAL_SHEETS + (META_SHEET_NAME,)

    meta_sheet = raw_wb.get_sheet(META_SHEET_NAME)
    assert meta_sheet is not None and meta_sheet.is_hidden is True
    meta_dict = dict(meta_sheet.rows)
    assert meta_dict["schema_version"] == SCHEMA_VERSION
    assert meta_dict["source_format"] == "canonical_xlsx"
    assert meta_dict["theme"] == "corporate_navy"
    assert meta_dict["organization_uuid"] == "org-uuid-1"

    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    try:
        # Check hidden meta sheet & openpyxl visual properties on canonical sheets
        assert wb[META_SHEET_NAME].sheet_state == "hidden"
        b_ws = wb[SHEET_BUILDINGS]
        assert b_ws.freeze_panes == "A2"
        assert b_ws.auto_filter.ref is not None
        assert b_ws.sheet_properties.tabColor is not None
        assert b_ws.page_setup.orientation == b_ws.ORIENTATION_LANDSCAPE
        assert b_ws.sheet_properties.pageSetUpPr.fitToPage is True
        assert b_ws.print_title_rows == "1:1"
        assert b_ws.column_dimensions["A"].width >= 12
        building_cells = {header.value: row.value for header, row in zip(b_ws[1], b_ws[2], strict=True)}
        assert building_cells["Συντελεστής (L/cm)"] == 20
        assert building_cells["Τύπος Περιόδου Ενοικίου"] == "mid_month_15"
        assert building_cells["Περιλαμβάνει Κοινόχρηστα"] == "Όχι"
        validated_columns = {
            b_ws.cell(row=1, column=cell_range.min_col).value
            for validation in b_ws.data_validations.dataValidation
            for cell_range in validation.sqref.ranges
        }
        assert validated_columns == {
            "Μοντέλο Χρέωσης", "Δεξαμενή Πετρελαίου", "Ενεργό",
            "Τύπος Περιόδου Ενοικίου", "Περιλαμβάνει Κοινόχρηστα",
            "Πολιτική Διόρθωσης μετά την Έκδοση",
        }
        assert b_ws["A1"].fill.fgColor.rgb.endswith("1B365D")
        assert b_ws["A2"].fill.fgColor.rgb.endswith("F4F7FA")

        # Formula injection neutralization (must stay string 's', never formula 'f', prefixed with ')
        assert b_ws["A2"].data_type == "s"
        assert b_ws["A2"].value == "'=CMD|'/C calc'!A0"

        apt_ws = wb[SHEET_APARTMENTS_OWNERS]
        # 2 co-owners -> 2 rows (rows 2 and 3), zebra striping alternates
        assert apt_ws.max_row == 3
        assert apt_ws["A2"].fill.fgColor.rgb.endswith("F4F7FA")
        assert apt_ws["A3"].fill.fgColor.rgb.endswith("FFFFFF")
        assert not any(
            "Χιλιοστά" in str(cell.value)
            for row in apt_ws.iter_rows(values_only=False)
            for cell in row
        )
        # IBAN masking on Owner (column T = 20 after removing Αιτία Κτήσης)
        assert apt_ws["T2"].value == "GR16*******************0695"
        assert "GR1601101250000000012300695" not in str(apt_ws["T2"].value)
        apt_identifiers = json.loads(apt_ws["J2"].value)
        assert apt_identifiers["kaek"] == "050123456789"
        assert apt_identifiers["afm"] == "******789"

        profile_ws = wb[SHEET_ALLOCATION_PROFILES]
        profile_headers = [profile_ws.cell(row=1, column=column).value for column in range(1, profile_ws.max_column + 1)]
        assert "Τιμή Μεριδίου" in profile_headers
        assert profile_ws["A2"].value == "Ευδόξου 26"
        assert profile_ws["B2"].value == "Γενικά"
        assert profile_ws["G2"].value == "1ος εξωτερικό"
        assert profile_ws["H2"].value == Decimal("120.0000")

        lease_ws = wb[SHEET_LEASES]
        assert lease_ws["C2"].value == "'@TenantName"
        assert lease_ws["M2"].value == "'\t=HYPERLINK(\"http://evil\")"
        # Numeric negative opening_balance stays numeric!
        assert lease_ws["H2"].data_type == "n"
        assert float(lease_ws["H2"].value) == pytest.approx(-45.20)

        bill_ws = wb[SHEET_EXPENSE_BILLS]
        bill_cells = {header.value: row.value for header, row in zip(bill_ws[1], bill_ws[2], strict=True)}
        assert bill_cells["Κατηγορία"] == "heating_oil"
        assert bill_ws["C2"].value == "'-2+3"

        oil_p_ws = wb[SHEET_OIL_PURCHASES]
        assert oil_p_ws["A2"].value == "Ευδόξου 26"
        assert oil_p_ws["E2"].value == Decimal("700.0000")

        oil_m_ws = wb[SHEET_OIL_MEASUREMENTS]
        assert oil_m_ws["A2"].value == "Ευδόξου 26"
        assert isinstance(oil_m_ws["B2"].value, datetime)
        assert oil_m_ws["B2"].value.tzinfo is None
    finally:
        wb.close()

    # Unit helper sanity checks
    assert sanitize_formula_cell(" =1+1") == "' =1+1"
    assert sanitize_formula_cell("Κανονικό") == "Κανονικό"
    assert mask_tax_id("098765432") == "******432"
    assert sanitize_iban_value("GR16****1234") == "GR16****1234"


def test_organization_export_repositories_silo_isolation_and_crypto(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    bld_repo = SQLAlchemyBuildingRepository(db_session)
    led_repo = SQLAlchemyLedgerRepository(db_session)
    rent_repo = SQLAlchemyRentRepository(db_session)
    crypto = FieldCryptoService("test-master-key-for-exporter-2026")

    raw_bld_iban = "GR1601101250000000012300695"
    raw_owner_iban = "GR9601101250000000099988877"

    bld1 = bld_repo.create_building(
        BuildingRecord(
            organization_id=default_org.id,
            name="Ευδόξου 26",
            address="Ευδόξου 26",
            city="Αθήνα",
            beneficiary_name="Διαχείριση Ευδόξου",
            iban_encrypted=crypto.encrypt_iban(raw_bld_iban),
            iban_hmac=crypto.compute_iban_hmac(raw_bld_iban),
        )
    )
    org2_bld = bld_repo.create_building(
        BuildingRecord(organization_id=second_org.id, name="Ξένο Κτήριο", address="Ερμού 99")
    )
    assert bld1.id is not None and org2_bld.id is not None

    apt1 = bld_repo.create_apartment(
        ApartmentRecord(organization_id=default_org.id, building_id=bld1.id, name="Α1")
    )
    apt2 = bld_repo.create_apartment(
        ApartmentRecord(organization_id=default_org.id, building_id=bld1.id, name="Α2")
    )
    assert apt1.id is not None and apt2.id is not None

    owner1 = bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            owner_name="Ιδιοκτήτης Α1",
            payout_iban_encrypted=crypto.encrypt_iban(raw_owner_iban),
            payout_iban_hmac=crypto.compute_iban_hmac(raw_owner_iban),
        )
    )
    bld_repo.create_unit_owner(
        UnitOwnerRecord(organization_id=default_org.id, apartment_id=apt2.id, owner_name="Ιδιοκτήτης Α2")
    )

    bld_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id,
            building_id=bld1.id,
            name="Γενικά",
            code="general",
            is_default=True,
            shares=(
                AllocationProfileShareRecord(apartment_id=apt1.id, share_value=Decimal("500")),
                AllocationProfileShareRecord(apartment_id=apt2.id, share_value=Decimal("500")),
            ),
        )
    )

    lease1 = bld_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            tenant_name="Ένοικος Α1",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("600.125"),
            currency="KWD",
        )
    )
    lease2 = bld_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id,
            apartment_id=apt2.id,
            tenant_name="Ένοικος Α2",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("700.00"),
        )
    )
    assert lease1.id is not None and lease2.id is not None
    lp1 = bld_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=lease1.id, payer_name="Ένοικος Α1",
            preferred_currency="KWD", split_type="fixed_amount", split_value=Decimal("450.124"),
        )
    )
    lp2 = bld_repo.create_lease_payer(LeasePayerRecord(
        organization_id=default_org.id, lease_id=lease1.id, payer_name="Συνυπόχρεος Α1",
        preferred_currency="KWD", split_value=Decimal("25"),
    ))

    # Monthly common-charge bill + private owner repair bill for Α2
    led_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld1.id,
            title="ΔΕΗ Κοινοχρήστων",
            billing_year=2026,
            billing_month=12,
            amount_base=Decimal("100.00"),
            include_in_monthly_sheet=True,
            payer_responsibility="tenant",
        )
    )
    led_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld1.id,
            apartment_id=apt2.id,
            title="Ιδιωτική Επισκευή Α2",
            billing_year=2026,
            billing_month=12,
            amount_base=Decimal("250.00"),
            include_in_monthly_sheet=False,
            track_settlement=True,
            payer_responsibility="owner",
        )
    )

    term = rent_repo.create_rent_term(LeaseRentTermRecord(
        organization_id=default_org.id, lease_id=lease1.id, monthly_amount=Decimal("600.125"),
        valid_from=date(2026, 1, 1), currency="KWD",
        snapshot={"policy_version": "test", "nested": [{"payment_profile_uuid": "secret-profile"}]},
    ))
    other_term = rent_repo.create_rent_term(LeaseRentTermRecord(
        organization_id=default_org.id, lease_id=lease2.id, monthly_amount=Decimal("700"),
        valid_from=date(2026, 1, 1), currency="EUR",
    ))
    period = date(2026, 12, 1)
    now = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)
    charge = rent_repo.create_rent_charge(RentChargeRecord(
        organization_id=default_org.id, lease_id=lease1.id, rent_term_id=term.id,
        period_start=period, period_end=date(2027, 1, 1),
        contractual_amount=Decimal("600.125"), amount_due=Decimal("600.125"),
        currency="KWD", issued_at=now,
    ))
    payer_shares = [
        rent_repo.create_charge_payer(RentChargePayerRecord(
            organization_id=default_org.id, rent_charge_id=charge.id, payer_id=payer.id,
            amount_responsible=Decimal(amount), allocation_type=payer.split_type,
            allocation_value=payer.split_value, due_date=period,
        ))
        for payer, amount in ((lp1, "450.124"), (lp2, "150.001"))
    ]
    rent_repo.create_charge_beneficiary(RentChargeBeneficiaryRecord(
        organization_id=default_org.id, rent_charge_id=charge.id, beneficiary_id=owner1.id,
        amount_expected=Decimal("600.125"), ownership_right=owner1.ownership_type,
    ))
    rent_payments = []
    for payer, share, status, amount in (
        (lp1, payer_shares[0], "verified", "22.013"),
        (lp1, payer_shares[0], "pending_review", "10.002"),
        (lp2, payer_shares[1], "verified", "30.003"),
        (lp2, None, "verified", "1.001"),
    ):
        payment = led_repo.create_payment(PaymentRecord(
            organization_id=default_org.id, building_id=bld1.id, apartment_id=apt1.id,
            lease_id=lease1.id, lease_payer_id=payer.id, payment_domain="rent", payment_date=date(2027, 1, 5),
            currency_original="KWD", base_currency="KWD", amount_original=Decimal(amount),
            amount_base=Decimal(amount), verification_status=status, notes="=1+1",
        ))
        rent_payments.append(payment)
        if share is not None:
            led_repo.create_payment_allocation(PaymentAllocationRecord(
                organization_id=default_org.id, payment_id=payment.id, payment_domain="rent",
                target_type="rent", rent_charge_payer_id=share.id, lease_payer_id=payer.id,
                allocated_amount=Decimal(amount), billing_year=2026, billing_month=12,
            ))
    led_repo.create_payment(PaymentRecord(
        organization_id=default_org.id, building_id=bld1.id, apartment_id=apt2.id,
        lease_id=lease2.id, payment_date=date(2026, 12, 6), amount_base=Decimal("50.00"),
    ))

    actor = IamUser(email="exports@example.com")
    db_session.add(actor)
    db_session.flush()
    rent_repo.create_deposit_movement(DepositMovementRecord(
        organization_id=default_org.id, lease_id=lease1.id, movement_type="receipt",
        amount=Decimal("200.003"), currency="KWD", reason="Deposit", effective_at=now,
        actor_user_id=actor.id,
    ))
    settlement, offset = rent_repo.create_deposit_offset(RentSettlementRecord(
        organization_id=default_org.id, rent_charge_payer_id=payer_shares[0].id,
        amount=Decimal("7.001"), settlement_type="deposit_offset", reason="Closeout",
        effective_at=now, actor_user_id=actor.id,
    ), lease_id=lease1.id)

    stmt = led_repo.get_or_create_statement(bld1.id, 2026, 11, organization_id=default_org.id)
    assert stmt.id is not None
    led_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=default_org.id,
            statement_id=stmt.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
            lease_payer_id=lp1.id,
            amount_due=Decimal("45.00"),
        )
    )
    led_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=default_org.id,
            statement_id=stmt.id,
            apartment_id=apt2.id,
            lease_id=lease2.id,
            amount_due=Decimal("55.00"),
        )
    )

    op = bld_repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=default_org.id,
            building_id=bld1.id,
            purchase_date=date(2026, 11, 10),
            liters=Decimal("500"),
            price_per_liter=Decimal("1.20"),
            total_cost=Decimal("600.00"),
        )
    )
    bld_repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=default_org.id,
            building_id=bld1.id,
            measured_at=datetime(2026, 11, 15, 10, 0, tzinfo=timezone.utc),
            liters=Decimal("400"),
            reference_purchase_id=op.id,
        )
    )
    db_session.commit()

    # 1. Full org export (ALL) with crypto_service -> masked IBANs, zero org2 data
    full_xlsx = export_organization_to_xlsx(
        bld_repo,
        led_repo,
        default_org.id,
        rent_repo=rent_repo,
        theme="emerald_clean",
        crypto_service=crypto,
        organization_uuid=default_org.public_uuid,
    )
    full_raw = read_spreadsheet(full_xlsx, filename="full.xlsx")
    assert full_raw.sheet_names == (*CANONICAL_SHEETS, *schema.RENT_LEDGER_SHEETS, META_SHEET_NAME)
    parsed = CanonicalExcelAdapter().parse_workbook(full_raw)
    assert parsed.bundle.rent_ledger_row_count == 18
    assert {row.public_uuid for row in parsed.bundle.lease_rent_terms} == {term.public_uuid, other_term.public_uuid}
    assert parsed.bundle.lease_rent_terms[0].snapshot == {"policy_version": "test", "nested": [{}]}
    assert parsed.bundle.rent_charges[0].rent_term_uuid == term.public_uuid
    assert parsed.bundle.rent_charge_beneficiaries[0].beneficiary_uuid == owner1.public_uuid
    assert parsed.bundle.rent_settlements[0].public_uuid == settlement.public_uuid
    assert parsed.bundle.rent_settlements[0].target_uuid == charge.public_uuid
    assert parsed.bundle.deposit_movements[-1].public_uuid == offset.public_uuid
    assert parsed.bundle.deposit_movements[-1].rent_settlement_uuid == settlement.public_uuid
    assert {row.public_uuid for row in parsed.bundle.rent_payments} == {p.public_uuid for p in rent_payments}
    assert {row.rent_charge_payer_uuid for row in parsed.bundle.rent_payment_allocations} == {
        share.public_uuid for share in payer_shares
    }
    bld_rows = full_raw.get_sheet(SHEET_BUILDINGS).rows  # type: ignore[union-attr]
    assert len(bld_rows) == 2  # header + 1 org1 building (org2 excluded!)
    assert bld_rows[1][0] == "Ευδόξου 26"
    assert raw_bld_iban not in str(bld_rows)

    apt_rows = full_raw.get_sheet(SHEET_APARTMENTS_OWNERS).rows  # type: ignore[union-attr]
    assert any(row[12] == "Ιδιοκτήτης Α1" and row[19] == "GR96*******************8877" for row in apt_rows[1:])
    assert raw_owner_iban not in str(apt_rows)

    profile_rows = full_raw.get_sheet(SHEET_ALLOCATION_PROFILES).rows  # type: ignore[union-attr]
    assert len(profile_rows) == 3
    assert {row[6] for row in profile_rows[1:]} == {"Α1", "Α2"}
    assert {row[7] for row in profile_rows[1:]} == {Decimal("500"), Decimal("500")}

    # Without crypto_service, encrypted IBAN must fall back to "****" and never leak ciphertext
    no_crypto_xlsx = export_organization_to_xlsx(bld_repo, led_repo, default_org.id)
    no_crypto_raw = read_spreadsheet(no_crypto_xlsx, filename="no_crypto.xlsx")
    assert any(row[19] == "****" for row in no_crypto_raw.get_sheet(SHEET_APARTMENTS_OWNERS).rows[1:])  # type: ignore[union-attr]

    # 2. BUILDING_SILO: no Μισθωτήρια, no owners, no rent payments, no private owner repair bill
    bld_silo_xlsx = export_organization_to_xlsx(
        bld_repo,
        led_repo,
        default_org.id,
        rent_repo=rent_repo,
        scope=ExportScope(silo="BUILDING_SILO"),
        crypto_service=crypto,
    )
    bld_silo_raw = read_spreadsheet(bld_silo_xlsx, filename="bld_silo.xlsx")
    assert SHEET_LEASES not in bld_silo_raw.sheet_names
    assert not set(bld_silo_raw.sheet_names).intersection(schema.RENT_LEDGER_SHEETS)
    apt_silo_rows = bld_silo_raw.get_sheet(SHEET_APARTMENTS_OWNERS).rows  # type: ignore[union-attr]
    assert all(len(r) <= 12 for r in apt_silo_rows[1:])  # owner columns blank/excluded
    bill_silo_rows = bld_silo_raw.get_sheet(SHEET_EXPENSE_BILLS).rows  # type: ignore[union-attr]
    assert [r[2] for r in bill_silo_rows[1:]] == ["ΔΕΗ Κοινοχρήστων"]
    pmt_silo_rows = bld_silo_raw.get_sheet(SHEET_PAYMENTS).rows  # type: ignore[union-attr]
    assert len(pmt_silo_rows) == 2  # header + common_charge_assessment only (rent excluded)
    assert pmt_silo_rows[1][6] == "common_charge_assessment"

    # 3. OWNERSHIP_SILO scoped to apt1: excludes apt2's owner/lease/payments/carryover/private bill
    owner_silo_xlsx = export_organization_to_xlsx(
        bld_repo,
        led_repo,
        default_org.id,
        rent_repo=rent_repo,
        scope=ExportScope(silo="OWNERSHIP_SILO", apartment_uuids=frozenset({apt1.public_uuid})),
        crypto_service=crypto,
    )
    owner_silo_raw = read_spreadsheet(owner_silo_xlsx, filename="owner_silo.xlsx")
    assert [r[2] for r in owner_silo_raw.get_sheet(SHEET_LEASES).rows[1:]] == ["Ένοικος Α1"]  # type: ignore[union-attr]
    assert [r[12] for r in owner_silo_raw.get_sheet(SHEET_APARTMENTS_OWNERS).rows[1:]] == ["Ιδιοκτήτης Α1"]  # type: ignore[union-attr]
    assert [r[4] for r in owner_silo_raw.get_sheet(SHEET_CARRYOVERS).rows[1:]] == ["Ένοικος Α1"]  # type: ignore[union-attr]
    assert owner_silo_raw.get_sheet(schema.SHEET_LEASE_RENT_TERMS).rows[1][0] == term.public_uuid
    assert owner_silo_raw.get_sheet(schema.SHEET_LEASE_RENT_TERMS).row_count == 2

    # 4. TENANCY_SILO scoped to lease1: no AllocationProfiles, no Oil, no OwnerRows, no lease2 data
    tenancy_xlsx = export_organization_to_xlsx(
        bld_repo,
        led_repo,
        default_org.id,
        rent_repo=rent_repo,
        scope=ExportScope(
            silo="TENANCY_SILO", lease_uuids=frozenset({lease1.public_uuid}),
            lease_payer_uuids=frozenset({lp1.public_uuid}),
        ),
    )
    tenancy_raw = read_spreadsheet(tenancy_xlsx, filename="tenancy_silo.xlsx")
    assert SHEET_ALLOCATION_PROFILES not in tenancy_raw.sheet_names
    assert SHEET_OIL_PURCHASES not in tenancy_raw.sheet_names
    assert SHEET_OIL_MEASUREMENTS not in tenancy_raw.sheet_names
    assert [r[2] for r in tenancy_raw.get_sheet(SHEET_LEASES).rows[1:]] == ["Ένοικος Α1"]  # type: ignore[union-attr]
    assert [r[4] for r in tenancy_raw.get_sheet(SHEET_CARRYOVERS).rows[1:]] == ["Ένοικος Α1"]  # type: ignore[union-attr]
    tenant_bundle = CanonicalExcelAdapter().parse_workbook(tenancy_raw).bundle
    assert [row.public_uuid for row in tenant_bundle.lease_payers] == [lp1.public_uuid]
    assert [row.public_uuid for row in tenant_bundle.rent_charge_payers] == [payer_shares[0].public_uuid]
    assert [row.public_uuid for row in tenant_bundle.rent_payments] == [rent_payments[0].public_uuid]
    assert len(tenant_bundle.rent_payment_allocations) == 1
    assert schema.SHEET_RENT_CHARGE_BENEFICIARIES not in tenancy_raw.sheet_names
    assert schema.SHEET_DEPOSIT_MOVEMENTS not in tenancy_raw.sheet_names
    assert schema.SHEET_RENT_CHARGES not in tenancy_raw.sheet_names

    december = export_organization_to_xlsx(
        bld_repo, led_repo, default_org.id, rent_repo=rent_repo, lang="en",
        scope=ExportScope(
            silo="OWNERSHIP_SILO", lease_uuids=frozenset({lease1.public_uuid}), year=2026, month=12,
            sections=frozenset({"rent_payments", "Rent Payment Allocations"}),
        ),
    )
    wb = openpyxl.load_workbook(io.BytesIO(december))
    try:
        assert wb.sheetnames == ["Rent Payments", "Rent Payment Allocations", META_SHEET_NAME]
        payments = wb["Rent Payments"]
        assert payments["H1"].value == "Original Amount"
        assert payments["H2"].data_type == "n"
        assert Decimal(str(payments["H2"].value)) == Decimal("22.013")
        assert payments["H2"].number_format == "#,##0.000"
        assert payments["K2"].number_format == "#,##0.000"
        assert payments["P2"].value == "'=1+1"
        assert wb["Rent Payment Allocations"]["D2"].number_format == "#,##0.000"
    finally:
        wb.close()
    parsed_december = CanonicalExcelAdapter().parse_file(december, filename="december.xlsx")
    assert len(parsed_december.bundle.rent_payment_allocations) == 3
    assert {row.public_uuid for row in parsed_december.bundle.rent_payments} == {
        row.public_uuid for row in rent_payments[:-1]
    }

    # 5. Section filter
    sec_xlsx = export_organization_to_xlsx(
        bld_repo,
        led_repo,
        default_org.id,
        scope=ExportScope(sections=frozenset({SHEET_BUILDINGS, SHEET_OIL_PURCHASES, SHEET_OIL_MEASUREMENTS})),
    )
    sec_raw = read_spreadsheet(sec_xlsx, filename="sections.xlsx")
    assert sec_raw.sheet_names == (SHEET_BUILDINGS, SHEET_OIL_PURCHASES, SHEET_OIL_MEASUREMENTS, META_SHEET_NAME)
    assert len(sec_raw.get_sheet(SHEET_OIL_PURCHASES).rows) == 2  # type: ignore[union-attr]
    assert len(sec_raw.get_sheet(SHEET_OIL_MEASUREMENTS).rows) == 2  # type: ignore[union-attr]
    assert owner1.owner_name == "Ιδιοκτήτης Α1"


def test_export_scope_validation_and_empty_sections() -> None:
    with pytest.raises(ValueError):
        ExportScope(silo="INVALID_SILO")
    with pytest.raises(ValueError):
        ExportScope(sections=frozenset({"Άγνωστο Φύλλο"}))
    with pytest.raises(ValueError):
        ExportScope(month=13)

    # BUILDING_SILO + sections={SHEET_LEASES} leaves 0 effective sheets -> ValueError
    scope = ExportScope(silo="BUILDING_SILO", sections=frozenset({SHEET_LEASES}))
    assert scope.effective_sheets() == ()
    with pytest.raises(ValueError, match="nothing to export"):
        export_bundle_to_xlsx(WorkbookBundle(), scope=scope)


def test_finance_submeter_credits_advances_silo_isolation_and_roundtrip(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    from app.domain.building import (
        MeterReadingSnapshotRecord,
        SubmeterParticipantRecord,
        SubmeterRecord,
    )
    from app.domain.ledger import (
        AdvanceRequestRecord,
        AdvanceSettlementRecord,
        CreditEntryRecord,
        CreditSourceRecord,
        FinancialRelationshipKey,
        InterSiloSettlementRecord,
        ReceivableTargetRef,
    )
    from app.repositories.finance_repo import SQLAlchemyFinanceRepository

    bld_repo = SQLAlchemyBuildingRepository(db_session)
    led_repo = SQLAlchemyLedgerRepository(db_session)
    rent_repo = SQLAlchemyRentRepository(db_session)
    fin_repo = SQLAlchemyFinanceRepository(db_session)

    bld = bld_repo.create_building(
        BuildingRecord(organization_id=default_org.id, name="Φυσικό Αέριο", address="Αμαλίας 10", city="Αθήνα")
    )
    org2_bld = bld_repo.create_building(
        BuildingRecord(organization_id=second_org.id, name="Ξένο", address="Ξένη 99")
    )
    assert bld.id is not None and org2_bld.id is not None

    apt1 = bld_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="4ος"))
    apt2 = bld_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Γκαρσονιέρα"))
    org2_apt = bld_repo.create_apartment(ApartmentRecord(organization_id=second_org.id, building_id=org2_bld.id, name="Ξ1"))
    assert apt1.id is not None and apt2.id is not None and org2_apt.id is not None

    owner1 = bld_repo.create_unit_owner(
        UnitOwnerRecord(organization_id=default_org.id, apartment_id=apt1.id, owner_name="Ιδιοκτήτης 4ου")
    )
    owner2 = bld_repo.create_unit_owner(
        UnitOwnerRecord(organization_id=default_org.id, apartment_id=apt2.id, owner_name="Ιδιοκτήτης Γκ.")
    )
    org2_owner = bld_repo.create_unit_owner(
        UnitOwnerRecord(organization_id=second_org.id, apartment_id=org2_apt.id, owner_name="Ξένος Ιδιοκτήτης")
    )
    assert owner1.id is not None and owner2.id is not None and org2_owner.id is not None

    lease1 = bld_repo.create_lease(
        LeaseRecord(organization_id=default_org.id, apartment_id=apt1.id, tenant_name="Μισθωτής 4ου", start_date=date(2026, 1, 1))
    )
    assert lease1.id is not None
    lp1 = bld_repo.create_lease_payer(
        LeasePayerRecord(organization_id=default_org.id, lease_id=lease1.id, payer_name="Συγκάτοικος Α", split_value=Decimal("50"))
    )
    lp2 = bld_repo.create_lease_payer(
        LeasePayerRecord(organization_id=default_org.id, lease_id=lease1.id, payer_name="Συγκάτοικος Β", split_value=Decimal("50"))
    )
    assert lp1.id is not None and lp2.id is not None

    # Submeter profile with participants and physical submeters
    sub_profile = bld_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            name="Φυσικό Αέριο",
            code="natural_gas",
            allocation_method="submeter",
            default_collection_mode="standalone",
            participants=(
                SubmeterParticipantRecord(apartment_id=apt1.id, is_active=True),
                SubmeterParticipantRecord(apartment_id=apt2.id, is_active=True),
            ),
        )
    )
    assert sub_profile.id is not None

    sm1 = bld_repo.create_submeter(
        SubmeterRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=apt1.id,
            profile_id=sub_profile.id,
            meter_code="GAS-4",
            unit="m3",
            initial_reading=Decimal("100.5000"),
            initial_reading_date=date(2026, 1, 1),
        )
    )
    sm2 = bld_repo.create_submeter(
        SubmeterRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=apt2.id,
            profile_id=sub_profile.id,
            meter_code="GAS-G",
            unit="m3",
            initial_reading=Decimal("50.0000"),
            initial_reading_date=date(2026, 1, 1),
        )
    )
    assert sm1.id is not None and sm2.id is not None

    # Expense bills: one building standalone metered bill + one ownership-silo bill
    gas_bill = led_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            allocation_profile_id=sub_profile.id,
            title="Αέριο Δεκεμβρίου",
            billing_year=2026,
            billing_month=12,
            amount_base=Decimal("120.00"),
            collection_mode="standalone",
            status="issued",
            silo="building",
            beneficiary_type="building",
        )
    )
    own_bill = led_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=apt1.id,
            title="Επισκευή Ιδιοκτήτη 4ου",
            billing_year=2026,
            billing_month=12,
            amount_base=Decimal("200.00"),
            collection_mode="standalone",
            status="issued",
            silo="ownership",
            beneficiary_type="unit_owner",
            beneficiary_unit_owner_id=owner1.id,
            payer_responsibility="owner",
        )
    )
    assert gas_bill.id is not None and own_bill.id is not None

    # Baseline reading (no bill) + December bill reading
    baseline_snap = bld_repo.create_meter_reading_snapshot(
        MeterReadingSnapshotRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=apt1.id,
            meter_id=sm1.id,
            reading_date=date(2026, 1, 1),
            current_reading=Decimal("100.5000"),
            reading_type="initial",
            unit="m3",
        )
    )
    dec_snap = bld_repo.create_meter_reading_snapshot(
        MeterReadingSnapshotRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=apt1.id,
            meter_id=sm1.id,
            expense_bill_id=gas_bill.id,
            reading_date=date(2026, 12, 15),
            current_reading=Decimal("140.2500"),
            reading_type="settlement",
            unit="m3",
        )
    )

    # Credit sources: roommate A (building), roommate B (building), owner1 (ownership), org2 (foreign)
    rel_lp1_bld = FinancialRelationshipKey(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt1.id,
        payer_responsibility="tenant", payer_role="primary_tenant",
        silo="building", beneficiary_type="building", beneficiary_id=bld.id,
        lease_id=lease1.id, lease_payer_id=lp1.id, currency="EUR",
    )
    rel_lp2_bld = FinancialRelationshipKey(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt1.id,
        payer_responsibility="tenant", payer_role="co_tenant",
        silo="building", beneficiary_type="building", beneficiary_id=bld.id,
        lease_id=lease1.id, lease_payer_id=lp2.id, currency="EUR",
    )
    rel_own1 = FinancialRelationshipKey(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt1.id,
        payer_responsibility="owner", payer_role="owner",
        silo="ownership", beneficiary_type="unit_owner",
        unit_owner_id=owner1.id, beneficiary_id=owner1.id, currency="EUR",
    )
    rel_org2 = FinancialRelationshipKey(
        organization_id=second_org.id, building_id=org2_bld.id, apartment_id=org2_apt.id,
        payer_responsibility="owner", payer_role="owner",
        silo="ownership", beneficiary_type="unit_owner",
        unit_owner_id=org2_owner.id, beneficiary_id=org2_owner.id, currency="EUR",
    )
    cs_lp1 = fin_repo.create_credit_source(CreditSourceRecord(
        organization_id=default_org.id, relationship=rel_lp1_bld, source_type="overpayment",
        original_amount=Decimal("50.00"), effective_date=date(2026, 11, 20), currency="EUR",
    ))
    cs_lp2 = fin_repo.create_credit_source(CreditSourceRecord(
        organization_id=default_org.id, relationship=rel_lp2_bld, source_type="prepayment",
        original_amount=Decimal("80.00"), effective_date=date(2026, 11, 21), currency="EUR",
        is_restricted=True,
    ))
    cs_own1 = fin_repo.create_credit_source(CreditSourceRecord(
        organization_id=default_org.id, relationship=rel_own1, source_type="correction",
        original_amount=Decimal("30.00"), effective_date=date(2026, 12, 1), currency="EUR",
    ))
    cs_org2 = fin_repo.create_credit_source(CreditSourceRecord(
        organization_id=second_org.id, relationship=rel_org2, source_type="opening_balance",
        original_amount=Decimal("999.00"), effective_date=date(2026, 12, 1), currency="EUR",
    ))
    assert cs_lp1.id is not None and cs_lp2.id is not None and cs_own1.id is not None

    # Real ownership-silo rent target for lp1 so inter-silo credit entry passes strict FK validation
    term_lp = rent_repo.create_rent_term(LeaseRentTermRecord(
        organization_id=default_org.id, lease_id=lease1.id, monthly_amount=Decimal("500.00"),
        valid_from=date(2026, 1, 1), currency="EUR",
    ))
    rc_lp = rent_repo.create_rent_charge(RentChargeRecord(
        organization_id=default_org.id, lease_id=lease1.id, rent_term_id=term_lp.id,
        period_start=date(2026, 12, 1), period_end=date(2027, 1, 1),
        contractual_amount=Decimal("500.00"), amount_due=Decimal("500.00"),
        currency="EUR", issued_at=datetime(2026, 12, 1, 9, tzinfo=timezone.utc),
    ))
    rcp_lp1 = rent_repo.create_charge_payer(RentChargePayerRecord(
        organization_id=default_org.id, rent_charge_id=rc_lp.id, payer_id=lp1.id,
        amount_responsible=Decimal("250.00"), allocation_type="percentage",
        allocation_value=Decimal("50"), due_date=date(2026, 12, 1),
    ))
    assert rcp_lp1.id is not None

    ce_lp1 = fin_repo.create_credit_entry(
        CreditEntryRecord(
            organization_id=default_org.id, credit_source_id=cs_lp1.id, entry_type="application",
            amount=Decimal("20.00"), effective_date=date(2026, 12, 5), currency="EUR",
            target=ReceivableTargetRef(
                target_type="rent_charge_payer", target_id=rcp_lp1.id, target_uuid=rcp_lp1.public_uuid,
                currency="EUR",
            ),
        ),
        allow_inter_silo=True,
    )
    assert ce_lp1.id is not None

    inter_silo = fin_repo.create_inter_silo_settlement(
        InterSiloSettlementRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt1.id,
            payer_responsibility="tenant", from_silo="building", to_silo="ownership",
            from_beneficiary_type="building", to_beneficiary_type="unit_owner",
            to_beneficiary_unit_owner_id=owner1.id, credit_entry_id=ce_lp1.id,
            amount=Decimal("20.00"), effective_date=date(2026, 12, 5), currency="EUR",
            lease_id=lease1.id, lease_payer_id=lp1.id,
        )
    )

    # Advance request in Nov, settled against oil purchase in Dec
    oil_purchase = bld_repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=default_org.id, building_id=bld.id, purchase_date=date(2026, 12, 10),
            liters=Decimal("500"), price_per_liter=Decimal("1.20"), total_cost=Decimal("600.00"),
        )
    )
    assert oil_purchase.id is not None
    adv_req = fin_repo.create_advance_request(
        AdvanceRequestRecord(
            organization_id=default_org.id, building_id=bld.id, title="Προκαταβολή Πετρελαίου",
            total_requested=Decimal("700.00"), status="settled", currency="EUR",
            issued_at=datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc),
            due_date=date(2026, 11, 15),
            settled_at=datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc),
            oil_purchase_id=oil_purchase.id,
        )
    )
    assert adv_req.id is not None
    adv_settle = fin_repo.create_advance_settlement(
        AdvanceSettlementRecord(
            organization_id=default_org.id, building_id=bld.id, advance_request_id=adv_req.id,
            oil_purchase_id=oil_purchase.id, actual_total_amount=Decimal("600.00"),
            collected_total_amount=Decimal("650.00"), currency="EUR",
            settled_at=datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc),
        )
    )
    db_session.commit()

    # 1. ALL export: all 7 finance sheets, zero second_org leakage, clean roundtrip parse
    all_xlsx = export_organization_to_xlsx(
        bld_repo, led_repo, default_org.id, finance_repo=fin_repo, lang="el",
    )
    all_raw = read_spreadsheet(all_xlsx, filename="all_finance.xlsx")
    for sheet in schema.FINANCE_LEDGER_SHEETS:
        assert sheet in all_raw.sheet_names
    parsed_all = CanonicalExcelAdapter().parse_workbook(all_raw)
    all_b = parsed_all.bundle
    assert all_b.finance_ledger_row_count > 0
    assert {r.apartment_uuid for r in all_b.submeter_participants} == {apt1.public_uuid, apt2.public_uuid}
    assert {r.public_uuid for r in all_b.meter_readings} == {baseline_snap.public_uuid, dec_snap.public_uuid}
    assert {r.public_uuid for r in all_b.credit_sources} == {
        cs_lp1.public_uuid, cs_lp2.public_uuid, cs_own1.public_uuid,
    }
    assert cs_org2.public_uuid not in {r.public_uuid for r in all_b.credit_sources}
    assert {r.public_uuid for r in all_b.credit_entries} == {ce_lp1.public_uuid}
    assert {r.public_uuid for r in all_b.inter_silo_settlements} == {inter_silo.public_uuid}
    assert {r.public_uuid for r in all_b.advance_requests} == {adv_req.public_uuid}
    assert {r.public_uuid for r in all_b.advance_settlements} == {adv_settle.public_uuid}
    assert any(
        s.allocation_method == "submeter"
        and s.default_collection_mode == "standalone"
        and s.submeter_uuid == sm1.public_uuid
        and s.initial_reading == Decimal("100.5000")
        for s in all_b.allocation_shares
    )

    # 2. BUILDING_SILO: submeters + building credits (UUIDs masked) + advances; NO ownership bill/credits/inter-silo
    bld_xlsx = export_organization_to_xlsx(
        bld_repo, led_repo, default_org.id, finance_repo=fin_repo,
        scope=ExportScope(silo="BUILDING_SILO"),
    )
    bld_raw = read_spreadsheet(bld_xlsx, filename="bld_finance.xlsx")
    assert schema.SHEET_INTER_SILO_SETTLEMENTS not in bld_raw.sheet_names
    bld_b = CanonicalExcelAdapter().parse_workbook(bld_raw).bundle
    assert {eb.public_uuid for eb in bld_b.expense_bills} == {gas_bill.public_uuid}
    assert {cs.public_uuid for cs in bld_b.credit_sources} == {cs_lp1.public_uuid, cs_lp2.public_uuid}
    assert all(cs.lease_uuid is None and cs.lease_payer_uuid is None and cs.unit_owner_uuid is None for cs in bld_b.credit_sources)
    assert all(cs.beneficiary_unit_owner_uuid is None for cs in bld_b.credit_sources)
    assert {r.public_uuid for r in bld_b.advance_settlements} == {adv_settle.public_uuid}

    # 3. OWNERSHIP_SILO scoped to apt1: ONLY ownership credits for owner1; NO submeter/advances/inter-silo
    own_xlsx = export_organization_to_xlsx(
        bld_repo, led_repo, default_org.id, finance_repo=fin_repo,
        scope=ExportScope(silo="OWNERSHIP_SILO", apartment_uuids=frozenset({apt1.public_uuid})),
    )
    own_raw = read_spreadsheet(own_xlsx, filename="own_finance.xlsx")
    for forbidden in (
        schema.SHEET_SUBMETER_PARTICIPANTS,
        schema.SHEET_METER_READINGS,
        schema.SHEET_ADVANCE_REQUESTS,
        schema.SHEET_ADVANCE_SETTLEMENTS,
        schema.SHEET_INTER_SILO_SETTLEMENTS,
    ):
        assert forbidden not in own_raw.sheet_names
    own_b = CanonicalExcelAdapter().parse_workbook(own_raw).bundle
    assert {cs.public_uuid for cs in own_b.credit_sources} == {cs_own1.public_uuid}

    # 4. TENANCY_SILO scoped to (lease1, lp1): roommate lp2 excluded; fail-closed if lease_payer_uuids is None
    ten_xlsx = export_organization_to_xlsx(
        bld_repo, led_repo, default_org.id, finance_repo=fin_repo,
        scope=ExportScope(
            silo="TENANCY_SILO",
            lease_uuids=frozenset({lease1.public_uuid}),
            lease_payer_uuids=frozenset({lp1.public_uuid}),
        ),
    )
    ten_raw = read_spreadsheet(ten_xlsx, filename="ten_finance.xlsx")
    ten_b = CanonicalExcelAdapter().parse_workbook(ten_raw).bundle
    assert {cs.public_uuid for cs in ten_b.credit_sources} == {cs_lp1.public_uuid}
    assert all(cs.beneficiary_unit_owner_uuid is None for cs in ten_b.credit_sources)
    assert own_bill.public_uuid not in {eb.public_uuid for eb in ten_b.expense_bills}

    ten_fail_closed = export_organization_to_xlsx(
        bld_repo, led_repo, default_org.id, finance_repo=fin_repo,
        scope=ExportScope(silo="TENANCY_SILO", lease_uuids=frozenset({lease1.public_uuid})),
    )
    assert CanonicalExcelAdapter().parse_workbook(read_spreadsheet(ten_fail_closed, filename="fc.xlsx")).bundle.credit_sources == ()

    # 5. Period filter (Dec 2026) keeps Dec advance settlement whose request was in Nov, with EN headers
    dec_en_xlsx = export_organization_to_xlsx(
        bld_repo, led_repo, default_org.id, finance_repo=fin_repo, lang="en",
        scope=ExportScope(
            silo="ALL", year=2026, month=12,
            sections=frozenset({"meter_readings", "advance_settlements", "inter_silo_settlements"}),
        ),
    )
    wb_en = openpyxl.load_workbook(io.BytesIO(dec_en_xlsx))
    try:
        assert wb_en.sheetnames == ["Submeter Readings", "Inter-Silo Settlements", "Advance Settlements", META_SHEET_NAME]
        assert wb_en["Submeter Readings"]["G2"].number_format == "#,##0.0000"
    finally:
        wb_en.close()
    dec_b = CanonicalExcelAdapter().parse_file(dec_en_xlsx, filename="dec_en.xlsx").bundle
    assert {r.public_uuid for r in dec_b.meter_readings} == {dec_snap.public_uuid}
    assert {r.public_uuid for r in dec_b.advance_settlements} == {adv_settle.public_uuid}
    assert {r.public_uuid for r in dec_b.inter_silo_settlements} == {inter_silo.public_uuid}
