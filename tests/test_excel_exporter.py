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

from app.db.models import IamOrganization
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
    SHEET_OIL,
    SHEET_PAYMENTS,
    AllocationShareRow,
    ApartmentRow,
    BuildingRow,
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
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyLedgerRepository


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


def test_bundle_export_styling_validations_and_security_sanitization() -> None:
    bundle = WorkbookBundle(
        buildings=(
            BuildingRow(
                name="=CMD|'/C calc'!A0",
                address="Ευδόξου 26",
                city="Αθήνα",
                has_oil_tank=True,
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
            ),
        ),
        payments=(
            PaymentRow(
                building_address="Ευδόξου 26",
                apartment_name="1ος εξωτερικό",
                payment_date=date(2026, 12, 10),
                amount_base=Decimal("650.00"),
                target_type="rent",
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
        assert len(b_ws.data_validations.dataValidation) >= 4
        assert b_ws["A1"].fill.fgColor.rgb.endswith("1B365D")
        assert b_ws["A2"].fill.fgColor.rgb.endswith("F4F7FA")

        # Formula injection neutralization (must stay string 's', never formula 'f', prefixed with ')
        assert b_ws["A2"].data_type == "s"
        assert b_ws["A2"].value == "'=CMD|'/C calc'!A0"
        assert b_ws["O2"].value == "'+Malicious Beneficiary"

        # IBAN masking on Building & Owner
        assert b_ws["P2"].value == "GR16*******************0695"
        assert "GR1601101250000000012300695" not in str(b_ws["P2"].value)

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
        assert apt_ws["U2"].value == "GR16*******************0695"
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
        assert lease_ws["N2"].value == "'\t=HYPERLINK(\"http://evil\")"
        # Numeric negative opening_balance stays numeric!
        assert lease_ws["H2"].data_type == "n"
        assert float(lease_ws["H2"].value) == pytest.approx(-45.20)

        bill_ws = wb[SHEET_EXPENSE_BILLS]
        assert bill_ws["C2"].value == "'-2+3"

        oil_ws = wb[SHEET_OIL]
        assert oil_ws["A2"].value == "Αγορά"
        assert oil_ws["A3"].value == "Μέτρηση"
        assert isinstance(oil_ws["C3"].value, datetime)
        assert oil_ws["C3"].value.tzinfo is None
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
            monthly_rent=Decimal("600.00"),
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
        LeasePayerRecord(organization_id=default_org.id, lease_id=lease1.id, payer_name="Ένοικος Α1")
    )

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

    # Rent payment on lease1 + Common-charge payment on lease2
    pmt_rent = led_repo.create_payment(
        PaymentRecord(
            organization_id=default_org.id,
            building_id=bld1.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
            lease_payer_id=lp1.id,
            payment_date=date(2026, 12, 5),
            amount_base=Decimal("600.00"),
        )
    )
    assert pmt_rent.id is not None
    led_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=default_org.id,
            payment_id=pmt_rent.id,
            allocated_amount=Decimal("600.00"),
            target_type="rent",
            billing_year=2026,
            billing_month=12,
        )
    )

    pmt_cc = led_repo.create_payment(
        PaymentRecord(
            organization_id=default_org.id,
            building_id=bld1.id,
            apartment_id=apt2.id,
            lease_id=lease2.id,
            payment_date=date(2026, 12, 6),
            amount_base=Decimal("50.00"),
        )
    )
    assert pmt_cc.id is not None
    led_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=default_org.id,
            payment_id=pmt_cc.id,
            allocated_amount=Decimal("50.00"),
            target_type="common_charge_assessment",
            billing_year=2026,
            billing_month=12,
        )
    )

    stmt = led_repo.get_or_create_statement(bld1.id, 2026, 11, organization_id=default_org.id)
    assert stmt.id is not None
    led_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=default_org.id,
            statement_id=stmt.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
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
        theme="emerald_clean",
        crypto_service=crypto,
        organization_uuid=default_org.public_uuid,
    )
    full_raw = read_spreadsheet(full_xlsx, filename="full.xlsx")
    assert full_raw.sheet_names == CANONICAL_SHEETS + (META_SHEET_NAME,)
    bld_rows = full_raw.get_sheet(SHEET_BUILDINGS).rows  # type: ignore[union-attr]
    assert len(bld_rows) == 2  # header + 1 org1 building (org2 excluded!)
    assert bld_rows[1][0] == "Ευδόξου 26"
    assert bld_rows[1][15] == "GR16*******************0695"
    assert raw_bld_iban not in str(bld_rows)

    apt_rows = full_raw.get_sheet(SHEET_APARTMENTS_OWNERS).rows  # type: ignore[union-attr]
    assert any(row[12] == "Ιδιοκτήτης Α1" and row[20] == "GR96*******************8877" for row in apt_rows[1:])
    assert raw_owner_iban not in str(apt_rows)

    profile_rows = full_raw.get_sheet(SHEET_ALLOCATION_PROFILES).rows  # type: ignore[union-attr]
    assert len(profile_rows) == 3
    assert {row[6] for row in profile_rows[1:]} == {"Α1", "Α2"}
    assert {row[7] for row in profile_rows[1:]} == {Decimal("500"), Decimal("500")}

    # Without crypto_service, encrypted IBAN must fall back to "****" and never leak ciphertext
    no_crypto_xlsx = export_organization_to_xlsx(bld_repo, led_repo, default_org.id)
    no_crypto_raw = read_spreadsheet(no_crypto_xlsx, filename="no_crypto.xlsx")
    assert no_crypto_raw.get_sheet(SHEET_BUILDINGS).rows[1][15] == "****"  # type: ignore[union-attr]

    # 2. BUILDING_SILO: no Μισθωτήρια, no owners, no rent payments, no private owner repair bill
    bld_silo_xlsx = export_organization_to_xlsx(
        bld_repo,
        led_repo,
        default_org.id,
        scope=ExportScope(silo="BUILDING_SILO"),
        crypto_service=crypto,
    )
    bld_silo_raw = read_spreadsheet(bld_silo_xlsx, filename="bld_silo.xlsx")
    assert SHEET_LEASES not in bld_silo_raw.sheet_names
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
        scope=ExportScope(silo="OWNERSHIP_SILO", apartment_uuids=frozenset({apt1.public_uuid})),
        crypto_service=crypto,
    )
    owner_silo_raw = read_spreadsheet(owner_silo_xlsx, filename="owner_silo.xlsx")
    assert [r[2] for r in owner_silo_raw.get_sheet(SHEET_LEASES).rows[1:]] == ["Ένοικος Α1"]  # type: ignore[union-attr]
    assert [r[12] for r in owner_silo_raw.get_sheet(SHEET_APARTMENTS_OWNERS).rows[1:]] == ["Ιδιοκτήτης Α1"]  # type: ignore[union-attr]
    assert [r[4] for r in owner_silo_raw.get_sheet(SHEET_CARRYOVERS).rows[1:]] == ["Ένοικος Α1"]  # type: ignore[union-attr]

    # 4. TENANCY_SILO scoped to lease1: no AllocationProfiles, no Oil, no OwnerRows, no lease2 data
    tenancy_xlsx = export_organization_to_xlsx(
        bld_repo,
        led_repo,
        default_org.id,
        scope=ExportScope(silo="TENANCY_SILO", lease_uuids=frozenset({lease1.public_uuid})),
    )
    tenancy_raw = read_spreadsheet(tenancy_xlsx, filename="tenancy_silo.xlsx")
    assert SHEET_ALLOCATION_PROFILES not in tenancy_raw.sheet_names
    assert SHEET_OIL not in tenancy_raw.sheet_names
    assert [r[2] for r in tenancy_raw.get_sheet(SHEET_LEASES).rows[1:]] == ["Ένοικος Α1"]  # type: ignore[union-attr]
    assert [r[4] for r in tenancy_raw.get_sheet(SHEET_CARRYOVERS).rows[1:]] == ["Ένοικος Α1"]  # type: ignore[union-attr]
    assert len(tenancy_raw.get_sheet(SHEET_PAYMENTS).rows) == 2  # type: ignore[union-attr]

    # 5. Section filter
    sec_xlsx = export_organization_to_xlsx(
        bld_repo,
        led_repo,
        default_org.id,
        scope=ExportScope(sections=frozenset({SHEET_BUILDINGS, SHEET_OIL})),
    )
    sec_raw = read_spreadsheet(sec_xlsx, filename="sections.xlsx")
    assert sec_raw.sheet_names == (SHEET_BUILDINGS, SHEET_OIL, META_SHEET_NAME)
    assert len(sec_raw.get_sheet(SHEET_OIL).rows) == 3  # type: ignore[union-attr]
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
