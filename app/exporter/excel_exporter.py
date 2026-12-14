"""Human-readable roundtrip Excel (.xlsx) exporter with Silo scoping and security guardrails.

Zero SQLAlchemy or FastAPI imports (operates strictly via Repository Ports and pure domain/schema DTOs).
"""

from __future__ import annotations

import io
import json
from collections.abc import Mapping
from datetime import datetime, timezone
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import openpyxl

from app.domain.building import BuildingRecord, LeaseRecord, UnitOwnerRecord
from app.exporter._scope import (
    ExportScope,
    IbanCryptoPort,
    decrypt_and_mask_iban,
    filter_bundle_by_scope,
    mask_tax_id,
    sanitize_iban_value,
)
from app.exporter._styles import ExcelTheme, build_workbook_styles, resolve_theme
from app.exporter._worksheet_writer import (
    FORMULA_INJECTION_PREFIXES,
    SHEET_COLUMNS,
    build_sheet_rows,
    populate_worksheet,
    sanitize_formula_cell,
)
from app.importer.schema import (
    CANONICAL_SHEETS,
    META_SHEET_NAME,
    SCHEMA_VERSION,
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
)
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort

if TYPE_CHECKING:
    from app.iam.crypto import FieldCryptoService


def _building_key(building: BuildingRecord) -> str:
    return building.address.strip() or building.name.strip()


class ExcelExporter:
    """Renders domain repositories or `WorkbookBundle` into styled, Silo-safe `.xlsx` workbooks."""

    def __init__(
        self,
        *,
        theme: ExcelTheme | str | Mapping[str, Any] | None = None,
        crypto_service: IbanCryptoPort | None = None,
    ) -> None:
        self._default_theme = resolve_theme(theme)
        self._crypto_service = crypto_service

    def build_bundle_from_repositories(
        self,
        building_repo: BuildingRepositoryPort,
        ledger_repo: LedgerRepositoryPort,
        organization_id: int,
        *,
        scope: ExportScope | None = None,
        crypto_service: IbanCryptoPort | None = None,
    ) -> WorkbookBundle:
        """Load organization data via Repository Ports into a Silo-scoped `WorkbookBundle`."""
        effective_crypto = crypto_service or self._crypto_service
        include_inactive = True if scope is None else scope.include_inactive
        lease_uuid_filter = scope.lease_uuids if scope else None
        silo = (scope.silo or "ALL") if scope else "ALL"

        buildings = building_repo.list_buildings(
            organization_id=organization_id, active_only=not include_inactive
        )
        if scope and scope.building_uuids is not None:
            buildings = [b for b in buildings if b.public_uuid in scope.building_uuids]

        building_rows: list[BuildingRow] = []
        apartment_rows: list[ApartmentRow] = []
        owner_rows: list[OwnerRow] = []
        share_rows: list[AllocationShareRow] = []
        lease_rows: list[LeaseRow] = []
        bill_rows: list[ExpenseBillRow] = []
        payment_rows: list[PaymentRow] = []
        oil_purchase_rows: list[OilPurchaseRow] = []
        oil_balance_rows: list[OilTankBalanceRow] = []
        carryover_rows: list[CarryoverRow] = []

        for bld in buildings:
            assert bld.id is not None
            b_key = _building_key(bld)
            building_rows.append(
                BuildingRow(
                    name=bld.name, address=bld.address or bld.name, city=bld.city,
                    country_code=bld.country_code, base_currency=bld.base_currency,
                    billing_model=bld.billing_model, rent_period_type=bld.rent_period_type,
                    includes_utilities=bld.includes_utilities, has_oil_tank=bld.has_oil_tank,
                    initial_reserve_fund=bld.initial_reserve_fund,
                    oil_tank_length_cm=bld.oil_tank_length_cm, oil_tank_width_cm=bld.oil_tank_width_cm,
                    oil_tank_height_cm=bld.oil_tank_height_cm, oil_cm_to_liters=bld.oil_cm_to_liters,
                    beneficiary_name=bld.beneficiary_name,
                    iban_masked=decrypt_and_mask_iban(bld.iban_encrypted, effective_crypto),
                    is_active=bld.is_active, public_uuid=bld.public_uuid,
                )
            )

            apartments = building_repo.list_apartments_for_building(
                bld.id, organization_id=organization_id, active_only=not include_inactive
            )
            apts_by_id = {a.id: a for a in apartments if a.id is not None}
            leases_by_id: dict[int, LeaseRecord] = {}
            owners_by_id: dict[int, UnitOwnerRecord] = {}
            payers_by_id: dict[int, str] = {}

            for apt in apartments:
                assert apt.id is not None
                apartment_rows.append(
                    ApartmentRow(
                        building_address=b_key, name=apt.name, floor=apt.floor, sqm=apt.sqm,
                        general_mills=apt.general_mills, heating_mills=apt.heating_mills,
                        elevator_mills=apt.elevator_mills, unit_mode=apt.unit_mode,
                        occupant_count=apt.occupant_count, str_night_cap=apt.str_night_cap,
                        str_license_number=apt.str_license_number, ical_import_url=apt.ical_import_url,
                        property_identifiers=apt.property_identifiers, utility_meters=apt.utility_meters,
                        is_active=apt.is_active, public_uuid=apt.public_uuid,
                    )
                )

                for owner in building_repo.list_unit_owners_for_apartment(
                    apt.id, organization_id=organization_id, active_only=not include_inactive
                ):
                    if owner.id is not None:
                        owners_by_id[owner.id] = owner
                    owner_rows.append(
                        OwnerRow(
                            building_address=b_key, apartment_name=apt.name, owner_name=owner.owner_name,
                            ownership_share_pct=owner.ownership_share_pct, ownership_type=owner.ownership_type,
                            valid_from=owner.valid_from, valid_to=owner.valid_to,
                            acquisition_reason=owner.acquisition_reason, deed_reference=owner.deed_reference,
                            preferred_currency=owner.preferred_currency,
                            payout_iban_masked=decrypt_and_mask_iban(
                                owner.payout_iban_encrypted, effective_crypto
                            ),
                            is_active=owner.is_active, public_uuid=owner.public_uuid,
                        )
                    )

                for lease in building_repo.list_leases_for_apartment(apt.id, organization_id=organization_id):
                    if not include_inactive and not lease.is_active:
                        continue
                    if lease.id is not None:
                        leases_by_id[lease.id] = lease
                        for lp in building_repo.list_lease_payers(
                            lease.id, organization_id=organization_id, active_only=False
                        ):
                            if lp.id is not None:
                                payers_by_id[lp.id] = lp.payer_name
                    lease_rows.append(
                        LeaseRow(
                            building_address=b_key, apartment_name=apt.name, tenant_name=lease.tenant_name,
                            start_date=lease.start_date, end_date=lease.end_date,
                            monthly_rent=lease.monthly_rent, currency=lease.currency,
                            opening_balance=lease.opening_balance, deposit_amount=lease.deposit_amount,
                            salutation_gender=lease.salutation_gender,
                            extra_doorbell_name=lease.extra_doorbell_name,
                            is_owner_occupied=lease.is_owner_occupied, is_active=lease.is_active,
                            notes=lease.notes, public_uuid=lease.public_uuid,
                        )
                    )

            profiles = building_repo.list_allocation_profiles_for_building(bld.id, organization_id=organization_id)
            profiles_by_id = {p.id: p.name for p in profiles if p.id is not None}
            for prof in profiles:
                for share in prof.shares:
                    apt_obj = apts_by_id.get(share.apartment_id)
                    if apt_obj is None:
                        continue
                    share_rows.append(
                        AllocationShareRow(
                            building_address=b_key, profile_name=prof.name, apartment_name=apt_obj.name,
                            share_value=share.share_value, profile_code=prof.code,
                            allocation_method=prof.allocation_method,
                            closed_unit_owner_pct=prof.closed_unit_owner_pct,
                            is_default=prof.is_default, profile_public_uuid=prof.public_uuid,
                        )
                    )

            for bill in ledger_repo.list_expense_bills(bld.id, organization_id=organization_id):
                apt_name = apts_by_id[bill.apartment_id].name if bill.apartment_id in apts_by_id else None
                prof_name = profiles_by_id.get(bill.allocation_profile_id) if bill.allocation_profile_id else None
                bill_rows.append(
                    ExpenseBillRow(
                        building_address=b_key, title=bill.title, billing_year=bill.billing_year,
                        billing_month=bill.billing_month, amount_base=bill.amount_base,
                        apartment_name=apt_name, allocation_profile_name=prof_name,
                        category=bill.category, payer_responsibility=bill.payer_responsibility,
                        include_in_monthly_sheet=bill.include_in_monthly_sheet,
                        track_settlement=bill.track_settlement, bill_date=bill.bill_date,
                        due_date=bill.due_date, reminder_start_date=bill.reminder_start_date,
                        provider_name=bill.provider_name, provider_paid_date=bill.provider_paid_date,
                        currency_original=bill.currency_original, amount_original=bill.amount_original,
                        exchange_rate_to_base=bill.exchange_rate_to_base,
                        base_currency=bill.base_currency, notes=bill.notes, public_uuid=bill.public_uuid,
                    )
                )

            for pmt in ledger_repo.list_payments(bld.id, organization_id=organization_id):
                if pmt.apartment_id not in apts_by_id:
                    continue
                if lease_uuid_filter is not None:
                    lease_obj = leases_by_id.get(pmt.lease_id) if pmt.lease_id else None
                    if lease_obj is None or lease_obj.public_uuid not in lease_uuid_filter:
                        continue
                if silo == "TENANCY_SILO" and pmt.payer_type == "owner":
                    continue

                apt_name = apts_by_id[pmt.apartment_id].name
                payer_name = (
                    payers_by_id.get(pmt.lease_payer_id) if pmt.lease_payer_id
                    else owners_by_id[pmt.unit_owner_id].owner_name if pmt.unit_owner_id in owners_by_id
                    else leases_by_id[pmt.lease_id].tenant_name if pmt.lease_id in leases_by_id
                    else None
                )
                allocs = (
                    ledger_repo.list_allocations_for_payment(pmt.id, organization_id=organization_id)
                    if pmt.id is not None else []
                )
                if not allocs:
                    payment_rows.append(
                        PaymentRow(
                            building_address=b_key, apartment_name=apt_name, payment_date=pmt.payment_date,
                            amount_base=pmt.amount_base, payer_name=payer_name, payer_type=pmt.payer_type,
                            payment_method=pmt.payment_method, target_type="common_charge_assessment",
                            billing_year=pmt.payment_date.year, billing_month=pmt.payment_date.month,
                            currency_original=pmt.currency_original, amount_original=pmt.amount_original,
                            exchange_rate_to_base=pmt.exchange_rate_to_base, base_currency=pmt.base_currency,
                            withholding_tax_amount=pmt.withholding_tax_amount,
                            verification_status=pmt.verification_status, reference_code=pmt.reference_code,
                            receipt_printed=(pmt.receipt_file_metadata_flag == "printed"),
                            notes=pmt.notes, public_uuid=pmt.public_uuid,
                        )
                    )
                else:
                    for alloc in allocs:
                        payment_rows.append(
                            PaymentRow(
                                building_address=b_key, apartment_name=apt_name, payment_date=pmt.payment_date,
                                amount_base=(pmt.amount_base if len(allocs) == 1 else alloc.allocated_amount),
                                payer_name=payer_name, payer_type=pmt.payer_type,
                                payment_method=pmt.payment_method, target_type=alloc.target_type,
                                billing_year=alloc.billing_year, billing_month=alloc.billing_month,
                                currency_original=pmt.currency_original,
                                amount_original=pmt.amount_original if len(allocs) == 1 else None,
                                exchange_rate_to_base=pmt.exchange_rate_to_base, base_currency=pmt.base_currency,
                                withholding_tax_amount=(
                                    pmt.withholding_tax_amount if len(allocs) == 1 else Decimal("0.0000")
                                ),
                                verification_status=pmt.verification_status, reference_code=pmt.reference_code,
                                receipt_printed=(pmt.receipt_file_metadata_flag == "printed"),
                                notes=alloc.notes or pmt.notes, public_uuid=pmt.public_uuid,
                            )
                        )

            oil_purchases = building_repo.list_oil_purchases(bld.id, organization_id=organization_id)
            purchases_by_id = {op.id: op for op in oil_purchases if op.id is not None}
            for op in oil_purchases:
                oil_purchase_rows.append(
                    OilPurchaseRow(
                        building_address=b_key, purchase_date=op.purchase_date, liters=op.liters,
                        price_per_liter=op.price_per_liter, total_cost=op.total_cost,
                        supplier_name=op.supplier_name, invoice_number=op.invoice_number,
                        billing_year=op.billing_year, billing_month=op.billing_month,
                        remaining_liters=op.remaining_liters, provider_paid_date=op.provider_paid_date,
                        notes=op.notes, public_uuid=op.public_uuid,
                    )
                )

            for ot in building_repo.list_oil_tank_balances(bld.id, organization_id=organization_id):
                if lease_uuid_filter is not None and ot.lease_id is not None:
                    lease_obj = leases_by_id.get(ot.lease_id)
                    if lease_obj is None or lease_obj.public_uuid not in lease_uuid_filter:
                        continue
                oil_balance_rows.append(
                    OilTankBalanceRow(
                        building_address=b_key, measured_at=ot.measured_at, level_cm=ot.level_cm,
                        liters=ot.liters, unit_price=ot.unit_price, estimated_value=ot.estimated_value,
                        measurement_type=ot.measurement_type,
                        apartment_name=apts_by_id[ot.apartment_id].name if ot.apartment_id in apts_by_id else None,
                        tenant_name=leases_by_id[ot.lease_id].tenant_name if ot.lease_id in leases_by_id else None,
                        reference_purchase_date=(
                            purchases_by_id[ot.reference_purchase_id].purchase_date
                            if ot.reference_purchase_id in purchases_by_id else None
                        ),
                        notes=ot.notes, public_uuid=ot.public_uuid,
                    )
                )

            for stmt in ledger_repo.list_statements_for_building(bld.id, organization_id=organization_id):
                if stmt.id is None or stmt.status == "void":
                    continue
                for assess in ledger_repo.list_assessments_for_statement(stmt.id, organization_id=organization_id):
                    if assess.balance_due == Decimal("0.0000") and assess.status == "paid":
                        continue
                    if assess.apartment_id not in apts_by_id:
                        continue
                    if lease_uuid_filter is not None:
                        lease_obj = leases_by_id.get(assess.lease_id) if assess.lease_id else None
                        if lease_obj is None or lease_obj.public_uuid not in lease_uuid_filter:
                            continue
                    if silo == "TENANCY_SILO" and assess.payer_responsibility == "owner":
                        continue
                    t_name = ""
                    if assess.lease_id and assess.lease_id in leases_by_id:
                        t_name = leases_by_id[assess.lease_id].tenant_name
                    elif assess.unit_owner_id and assess.unit_owner_id in owners_by_id:
                        t_name = owners_by_id[assess.unit_owner_id].owner_name
                    carryover_rows.append(
                        CarryoverRow(
                            building_address=b_key, apartment_name=apts_by_id[assess.apartment_id].name,
                            billing_year=stmt.year, billing_month=stmt.month, tenant_name=t_name,
                            carryover_balance=assess.balance_due,
                            issued_date=stmt.issued_at.date() if stmt.issued_at else None,
                            notes=stmt.notes, public_uuid=assess.public_uuid,
                        )
                    )

        raw_bundle = WorkbookBundle(
            schema_version=SCHEMA_VERSION,
            source_format="canonical_xlsx",
            exported_at=datetime.now(timezone.utc).isoformat(),
            buildings=tuple(building_rows),
            apartments=tuple(apartment_rows),
            owners=tuple(owner_rows),
            allocation_shares=tuple(share_rows),
            leases=tuple(lease_rows),
            expense_bills=tuple(bill_rows),
            payments=tuple(payment_rows),
            oil_purchases=tuple(oil_purchase_rows),
            oil_tank_balances=tuple(oil_balance_rows),
            carryovers=tuple(carryover_rows),
        )
        return filter_bundle_by_scope(raw_bundle, scope)

    def export_bundle_to_xlsx(
        self,
        bundle: WorkbookBundle,
        *,
        scope: ExportScope | None = None,
        theme: ExcelTheme | str | Mapping[str, Any] | None = None,
        organization_uuid: str | None = None,
    ) -> bytes:
        """Render a `WorkbookBundle` into styled, Silo-filtered, formula-safe `.xlsx` bytes."""
        resolved_theme = resolve_theme(theme) if theme is not None else self._default_theme
        styles = build_workbook_styles(resolved_theme)
        scoped_bundle = filter_bundle_by_scope(bundle, scope)
        effective_sheets = scope.effective_sheets() if scope is not None else CANONICAL_SHEETS
        if not effective_sheets:
            raise ValueError("ExportScope excludes all canonical sheets; nothing to export")

        sheet_rows = build_sheet_rows(scoped_bundle)
        wb = openpyxl.Workbook()
        first = True
        for sheet_name in effective_sheets:
            ws = wb.active if first else wb.create_sheet(title=sheet_name)
            first = False
            populate_worksheet(
                ws=ws,
                sheet_name=sheet_name,
                columns=SHEET_COLUMNS[sheet_name],
                raw_rows=sheet_rows[sheet_name],
                styles=styles,
            )

        meta_ws = wb.create_sheet(title=META_SHEET_NAME)
        meta_ws.sheet_state = "hidden"
        exported_at = scoped_bundle.exported_at or datetime.now(timezone.utc).isoformat()
        meta_entries = (
            ("key", "value"),
            ("schema_version", SCHEMA_VERSION),
            ("source_format", "canonical_xlsx"),
            ("exported_at", exported_at),
            ("organization_uuid", organization_uuid or ""),
            ("silo_scope", (scope.silo if scope and scope.silo else "ALL")),
            ("theme", resolved_theme.name),
            ("included_sheets", json.dumps(list(effective_sheets), ensure_ascii=False)),
        )
        for row in meta_entries:
            meta_ws.append(list(row))

        buf = io.BytesIO()
        wb.save(buf)
        wb.close()
        return buf.getvalue()

    def export_organization_to_xlsx(
        self,
        building_repo: BuildingRepositoryPort,
        ledger_repo: LedgerRepositoryPort,
        organization_id: int,
        *,
        scope: ExportScope | None = None,
        theme: ExcelTheme | str | Mapping[str, Any] | None = None,
        crypto_service: IbanCryptoPort | None = None,
        organization_uuid: str | None = None,
    ) -> bytes:
        """Query repositories for `organization_id` and export a Silo-scoped `.xlsx` workbook."""
        bundle = self.build_bundle_from_repositories(
            building_repo=building_repo,
            ledger_repo=ledger_repo,
            organization_id=organization_id,
            scope=scope,
            crypto_service=crypto_service,
        )
        return self.export_bundle_to_xlsx(
            bundle,
            scope=scope,
            theme=theme,
            organization_uuid=organization_uuid,
        )


def export_bundle_to_xlsx(
    bundle: WorkbookBundle,
    *,
    scope: ExportScope | None = None,
    theme: ExcelTheme | str | Mapping[str, Any] | None = None,
    organization_uuid: str | None = None,
) -> bytes:
    """Convenience function to render a `WorkbookBundle` into styled `.xlsx` bytes."""
    return ExcelExporter(theme=theme).export_bundle_to_xlsx(
        bundle, scope=scope, organization_uuid=organization_uuid
    )


def export_organization_to_xlsx(
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    organization_id: int,
    *,
    scope: ExportScope | None = None,
    theme: ExcelTheme | str | Mapping[str, Any] | None = None,
    crypto_service: FieldCryptoService | IbanCryptoPort | None = None,
    organization_uuid: str | None = None,
) -> bytes:
    """Convenience function to export an organization's Silo-scoped data to `.xlsx` bytes."""
    return ExcelExporter(theme=theme, crypto_service=crypto_service).export_organization_to_xlsx(
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        organization_id=organization_id,
        scope=scope,
        organization_uuid=organization_uuid,
    )
