"""Human-readable roundtrip Excel (.xlsx) exporter with Silo scoping and security guardrails.

Zero SQLAlchemy or FastAPI imports (operates strictly via Repository Ports and pure domain/schema DTOs).
"""

from __future__ import annotations

import io
import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import openpyxl

from app.domain.building import (
    AllocationProfileRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    MeterReadingSnapshotRecord,
    SubmeterRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import ExpenseBillRecord, PaymentAllocationRecord, PaymentRecord
from app.exporter._finance_rows import load_finance_rows
from app.exporter._rent_rows import lease_payer_rows, load_rent_rows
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
    resolve_sheet_columns,
    resolve_sheet_title,
    sanitize_formula_cell,
)
from app.importer.schema import (
    FINANCE_LEDGER_SHEETS,
    META_SHEET_NAME,
    SHEET_OCCUPANCY_PERIODS,
    OccupancyPeriodRow,
    OIL_LEDGER_SHEETS,
    RENT_LEDGER_SHEETS,
    TYPED_LEDGER_SHEETS,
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
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.repositories.rent_interfaces import RentRepositoryPort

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
        rent_repo: RentRepositoryPort | None = None,
        finance_repo: FinanceLedgerRepositoryPort | None = None,
        scope: ExportScope | None = None,
        crypto_service: IbanCryptoPort | None = None,
    ) -> WorkbookBundle:
        """Load organization data via Repository Ports into a Silo-scoped `WorkbookBundle`."""
        effective_crypto = crypto_service or self._crypto_service
        include_inactive = True if scope is None else scope.include_inactive
        lease_uuid_filter = scope.lease_uuids if scope else None
        silo = (scope.silo or "ALL") if scope else "ALL"
        effective_set = set((scope or ExportScope()).effective_sheets())
        export_oil = bool(effective_set.intersection(OIL_LEDGER_SHEETS))
        export_rent = rent_repo is not None and bool(effective_set.intersection(RENT_LEDGER_SHEETS))
        export_finance = bool(effective_set.intersection(FINANCE_LEDGER_SHEETS))

        buildings = building_repo.list_buildings(
            organization_id=organization_id, active_only=not include_inactive
        )
        if scope and scope.building_uuids is not None:
            buildings = [b for b in buildings if b.public_uuid in scope.building_uuids]

        building_rows: list[BuildingRow] = []
        apartment_rows: list[ApartmentRow] = []
        owner_rows: list[OwnerRow] = []
        occupancy_rows: list[OccupancyPeriodRow] = []
        share_rows: list[AllocationShareRow] = []
        lease_rows: list[LeaseRow] = []
        bill_rows: list[ExpenseBillRow] = []
        payment_rows: list[PaymentRow] = []
        oil_purchase_rows: list[OilPurchaseRow] = []
        oil_balance_rows: list[OilTankBalanceRow] = []
        carryover_rows: list[CarryoverRow] = []
        all_buildings: dict[int, BuildingRecord] = {}
        all_apartments: dict[int, ApartmentRecord] = {}
        all_profiles: dict[int, AllocationProfileRecord] = {}
        all_submeters: dict[int, SubmeterRecord] = {}
        all_readings: list[MeterReadingSnapshotRecord] = []
        all_bills: dict[int, ExpenseBillRecord] = {}
        all_oil_purchases: dict[int, Any] = {}
        all_leases: dict[int, LeaseRecord] = {}
        all_payers: dict[int, LeasePayerRecord] = {}
        all_owners: dict[int, UnitOwnerRecord] = {}
        rent_leases: dict[int, LeaseRecord] = {}
        rent_payers: dict[int, LeasePayerRecord] = {}
        rent_owners: dict[int, UnitOwnerRecord] = {}
        rent_payments: list[tuple[PaymentRecord, list[PaymentAllocationRecord]]] = []

        for bld in buildings:
            assert bld.id is not None
            apartments = building_repo.list_apartments_for_building(
                bld.id, organization_id=organization_id, active_only=not include_inactive
            )
            if scope and scope.apartment_uuids is not None:
                apartments = [apt for apt in apartments if apt.public_uuid in scope.apartment_uuids]
                if not apartments:
                    continue
            leases_by_apartment = {
                apt.id: [
                    lease for lease in building_repo.list_leases_for_apartment(apt.id, organization_id=organization_id)
                    if (include_inactive or lease.is_active)
                    and (lease_uuid_filter is None or lease.public_uuid in lease_uuid_filter)
                ]
                for apt in apartments
            }
            if lease_uuid_filter is not None:
                apartments = [apt for apt in apartments if leases_by_apartment[apt.id]]
                if not apartments:
                    continue

            b_key = _building_key(bld)
            all_buildings[bld.id] = bld
            building_rows.append(
                BuildingRow(
                    name=bld.name, address=bld.address or bld.name, city=bld.city,
                    country_code=bld.country_code, base_currency=bld.base_currency,
                    billing_model=bld.billing_model, rent_period_type=bld.rent_period_type,
                    includes_utilities=bld.includes_utilities, has_oil_tank=bld.has_oil_tank,
                    post_issue_correction_mode=bld.post_issue_correction_mode,
                    initial_reserve_fund=bld.initial_reserve_fund,
                    oil_tank_length_cm=bld.oil_tank_length_cm, oil_tank_width_cm=bld.oil_tank_width_cm,
                    oil_tank_height_cm=bld.oil_tank_height_cm, oil_cm_to_liters=bld.oil_cm_to_liters,
                    beneficiary_name=bld.beneficiary_name,
                    iban_masked=decrypt_and_mask_iban(bld.iban_encrypted, effective_crypto),
                    is_active=bld.is_active, public_uuid=bld.public_uuid,
                )
            )

            apts_by_id = {a.id: a for a in apartments if a.id is not None}
            all_apartments.update(apts_by_id)
            if SHEET_OCCUPANCY_PERIODS in effective_set:
                occupancy_rows.extend(
                    OccupancyPeriodRow(
                        building_address=b_key, apartment_name=apts_by_id[period.apartment_id].name,
                        valid_from=period.valid_from, valid_to=period.valid_to, status=period.status,
                        occupant_display_name=period.occupant_display_name, contact_email=period.contact_email,
                        contact_phone=period.contact_phone, postal_address=period.postal_address,
                        preferred_delivery=period.preferred_delivery, notes=period.notes,
                        public_uuid=period.public_uuid,
                    )
                    for period in building_repo.list_occupancy_periods_for_building(
                        bld.id, organization_id=organization_id,
                    )
                    if period.apartment_id in apts_by_id
                )
            leases_by_id: dict[int, LeaseRecord] = {}
            owners_by_id: dict[int, UnitOwnerRecord] = {}
            payers_by_id: dict[int, LeasePayerRecord] = {}

            for apt in apartments:
                assert apt.id is not None
                apartment_rows.append(
                    ApartmentRow(
                        building_address=b_key, name=apt.name, floor=apt.floor, sqm=apt.sqm,
                        unit_mode=apt.unit_mode,
                        occupant_count=apt.occupant_count, str_night_cap=apt.str_night_cap,
                        str_license_number=apt.str_license_number, ical_import_url=apt.ical_import_url,
                        property_identifiers=apt.property_identifiers,
                        is_active=apt.is_active, public_uuid=apt.public_uuid,
                    )
                )

                for owner in building_repo.list_unit_owners_for_apartment(
                    apt.id, organization_id=organization_id, active_only=not include_inactive
                ):
                    if owner.id is not None:
                        owners_by_id[owner.id] = owner
                        all_owners[owner.id] = owner
                        if export_rent:
                            rent_owners[owner.id] = owner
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
                            contact_email=owner.contact_email, contact_phone=owner.contact_phone,
                            postal_address=owner.postal_address, preferred_delivery=owner.preferred_delivery,
                        )
                    )

                for lease in leases_by_apartment[apt.id]:
                    if lease.id is not None:
                        leases_by_id[lease.id] = lease
                        all_leases[lease.id] = lease
                        if export_rent or export_oil:
                            rent_leases[lease.id] = lease
                        for lp in building_repo.list_lease_payers(
                            lease.id, organization_id=organization_id, active_only=False
                        ):
                            if lp.id is not None:
                                payers_by_id[lp.id] = lp
                                all_payers[lp.id] = lp
                                if export_rent or export_oil:
                                    rent_payers[lp.id] = lp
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
            profile_uuids_by_id = {p.id: p.public_uuid for p in profiles if p.id is not None}
            for prof in profiles:
                if prof.id is not None:
                    all_profiles[prof.id] = prof
            bld_submeters = building_repo.list_submeters_for_building(
                bld.id, organization_id=organization_id, active_only=not include_inactive
            )
            submeters_by_id = {sm.id: sm for sm in bld_submeters if sm.id is not None}
            submeters_by_prof_apt = {
                (sm.profile_id, sm.apartment_id): sm for sm in bld_submeters if sm.profile_id is not None
            }
            if export_finance:
                all_submeters.update(submeters_by_id)
                all_readings.extend(
                    building_repo.list_meter_readings_for_building(
                        bld.id, organization_id=organization_id
                    )
                )
            for prof in profiles:
                if prof.allocation_method == "submeter" and prof.participants:
                    for participant in prof.participants:
                        apt_obj = apts_by_id.get(participant.apartment_id)
                        if apt_obj is None:
                            continue
                        sm = (
                            submeters_by_id.get(participant.meter_id)
                            if participant.meter_id is not None
                            else submeters_by_prof_apt.get((prof.id, participant.apartment_id))
                        )
                        share_rows.append(
                            AllocationShareRow(
                                building_address=b_key, profile_name=prof.name, apartment_name=apt_obj.name,
                                share_value=Decimal("0.0000"), profile_code=prof.code,
                                allocation_method=prof.allocation_method,
                                closed_unit_owner_pct=prof.closed_unit_owner_pct,
                                is_default=prof.is_default, profile_public_uuid=prof.public_uuid,
                                default_collection_mode=prof.default_collection_mode,
                                is_submeter_participant=participant.is_active,
                                submeter_uuid=(sm.public_uuid if sm is not None else None),
                                submeter_label=(sm.meter_code if sm is not None else None),
                                initial_reading=(sm.initial_reading if sm is not None else None),
                            )
                        )
                    continue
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
                            default_collection_mode=prof.default_collection_mode,
                        )
                    )

            bills_list = ledger_repo.list_expense_bills(bld.id, organization_id=organization_id)
            bill_uuids_by_id = {b.id: b.public_uuid for b in bills_list if b.id is not None}
            visible_apartment_uuids = {apt.public_uuid for apt in apts_by_id.values()}
            for bill in bills_list:
                if bill.manual_amounts and (silo == "TENANCY_SILO" or bill.manual_amounts.keys() - visible_apartment_uuids):
                    continue
                if bill.apartment_id is not None and bill.apartment_id not in apts_by_id:
                    continue
                if silo in ("BUILDING_SILO", "TENANCY_SILO") and bill.silo == "ownership":
                    continue
                if bill.id is not None:
                    all_bills[bill.id] = bill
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
                        lease_uuid=(leases_by_id[bill.lease_id].public_uuid
                                    if silo == "ALL" and bill.lease_id in leases_by_id else None),
                        entry_direction=bill.entry_direction if silo == "ALL" else "charge",
                        origin_type=bill.origin_type if silo == "ALL" else "manual",
                        manual_override=bill.manual_override if silo == "ALL" else False,
                        manual_amounts=bill.manual_amounts,
                        collection_mode=bill.collection_mode,
                        status=bill.status,
                        silo=bill.silo,
                        beneficiary_type=bill.beneficiary_type,
                        beneficiary_unit_owner_uuid=(
                            owners_by_id[bill.beneficiary_unit_owner_id].public_uuid
                            if silo in ("ALL", "OWNERSHIP_SILO")
                            and bill.beneficiary_unit_owner_id in owners_by_id
                            else None
                        ),
                        allocation_profile_uuid=(
                            profile_uuids_by_id.get(bill.allocation_profile_id)
                            if bill.allocation_profile_id else None
                        ),
                        apartment_uuid=(
                            apts_by_id[bill.apartment_id].public_uuid
                            if bill.apartment_id in apts_by_id else None
                        ),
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
                if pmt.payment_domain == "rent":
                    if export_rent and pmt.id is not None and pmt.lease_id in leases_by_id:
                        rent_payments.append((
                            pmt, ledger_repo.list_allocations_for_payment(pmt.id, organization_id=organization_id),
                        ))
                    continue
                if silo == "ALL" and pmt.payment_domain == "private_bill":
                    continue
                if scope and scope.lease_payer_uuids is not None and (
                    pmt.lease_payer_id not in payers_by_id
                    or payers_by_id[pmt.lease_payer_id].public_uuid not in scope.lease_payer_uuids
                    or pmt.verification_status != "verified"
                ):
                    continue

                apt_name = apts_by_id[pmt.apartment_id].name
                payer_name = (
                    payers_by_id[pmt.lease_payer_id].payer_name if pmt.lease_payer_id in payers_by_id
                    else owners_by_id[pmt.unit_owner_id].owner_name if pmt.unit_owner_id in owners_by_id
                    else leases_by_id[pmt.lease_id].tenant_name if pmt.lease_id in leases_by_id
                    else pmt.actual_payer.display_name if pmt.payment_domain == "common_charges" and pmt.actual_payer
                    else None
                )
                allocs = (
                    ledger_repo.list_allocations_for_payment(pmt.id, organization_id=organization_id)
                    if pmt.id is not None else []
                )
                pmt_benef_owner_uuid = (
                    owners_by_id[pmt.beneficiary_unit_owner_id].public_uuid
                    if silo in ("ALL", "OWNERSHIP_SILO")
                    and pmt.beneficiary_unit_owner_id in owners_by_id
                    else None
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
                            beneficiary_type=pmt.beneficiary_type,
                            beneficiary_unit_owner_uuid=pmt_benef_owner_uuid,
                        )
                    )
                else:
                    for alloc in allocs:
                        target_uuid = (
                            bill_uuids_by_id.get(alloc.expense_bill_id)
                            if alloc.expense_bill_id is not None else None
                        )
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
                                allocation_target_uuid=target_uuid,
                                beneficiary_type=pmt.beneficiary_type,
                                beneficiary_unit_owner_uuid=pmt_benef_owner_uuid,
                            )
                        )

            oil_purchases = building_repo.list_oil_purchases(bld.id, organization_id=organization_id)
            purchases_by_id = {op.id: op for op in oil_purchases if op.id is not None}
            all_oil_purchases.update(purchases_by_id)
            for op in oil_purchases:
                oil_purchase_rows.append(
                    OilPurchaseRow(
                        building_address=b_key, purchase_date=op.purchase_date,
                        level_before_cm=getattr(op, "level_before_cm", None),
                        level_after_cm=getattr(op, "level_after_cm", None),
                        liters=op.liters, price_per_liter=op.price_per_liter, total_cost=op.total_cost,
                        supplier_name=op.supplier_name, invoice_number=op.invoice_number,
                        billing_year=op.billing_year, billing_month=op.billing_month,
                        notes=op.notes, public_uuid=op.public_uuid,
                    )
                )

            for ot in building_repo.list_oil_tank_balances(bld.id, organization_id=organization_id):
                if ot.apartment_id is not None and ot.apartment_id not in apts_by_id:
                    continue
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
                        lease_uuid=(leases_by_id[ot.lease_id].public_uuid
                                    if silo == "ALL" and ot.lease_id in leases_by_id else None),
                        reference_purchase_uuid=(purchases_by_id[ot.reference_purchase_id].public_uuid
                                                 if ot.reference_purchase_id in purchases_by_id else None),
                        source_purchase_uuid=(purchases_by_id[ot.source_purchase_id].public_uuid
                                              if ot.source_purchase_id in purchases_by_id else None),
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
                    if scope and scope.lease_payer_uuids is not None and (
                        assess.lease_payer_id not in payers_by_id
                        or payers_by_id[assess.lease_payer_id].public_uuid not in scope.lease_payer_uuids
                    ):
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
                            payer_responsibility=assess.payer_responsibility,
                            unit_owner_uuid=(
                                owners_by_id[assess.unit_owner_id].public_uuid
                                if assess.unit_owner_id in owners_by_id else None
                            ),
                        )
                    )

        rent_rows = load_rent_rows(
            rent_repo, organization_id, leases=rent_leases, payers=rent_payers,
            owners=rent_owners, payments=rent_payments, ownership_details=silo != "TENANCY_SILO",
        ) if export_rent else {}
        finance_rows = load_finance_rows(
            finance_repo, organization_id,
            buildings=all_buildings, apartments=all_apartments, profiles=all_profiles,
            submeters=all_submeters, readings=all_readings, bills=all_bills,
            oil_purchases=all_oil_purchases, leases=all_leases, payers=all_payers,
            owners=all_owners, silo=silo,
        ) if export_finance else {}
        raw_bundle = WorkbookBundle(
            schema_version=SCHEMA_VERSION,
            source_format="canonical_xlsx",
            exported_at=datetime.now(timezone.utc).isoformat(),
            buildings=tuple(building_rows),
            apartments=tuple(apartment_rows),
            owners=tuple(owner_rows),
            occupancy_periods=tuple(occupancy_rows),
            allocation_shares=tuple(share_rows),
            leases=tuple(lease_rows),
            expense_bills=tuple(bill_rows),
            payments=tuple(payment_rows),
            oil_purchases=tuple(oil_purchase_rows),
            oil_tank_balances=tuple(oil_balance_rows),
            carryovers=tuple(carryover_rows),
            **rent_rows,
            **finance_rows,
        )
        if export_oil:
            raw_bundle = replace(raw_bundle, **ledger_repo.load_oil_workbook_rows(organization_id, raw_bundle))
            if not export_rent and raw_bundle.oil_ledger_row_count:
                raw_bundle = replace(raw_bundle, lease_payers=lease_payer_rows(
                    rent_leases, rent_payers, include_contacts=silo in {"ALL", "OWNERSHIP_SILO"},
                ))
        if export_finance and not export_rent and silo == "TENANCY_SILO" and raw_bundle.credit_sources and all_payers:
            raw_bundle = replace(raw_bundle, lease_payers=lease_payer_rows(all_leases, all_payers))
        return filter_bundle_by_scope(raw_bundle, scope)

    def export_bundle_to_xlsx(
        self,
        bundle: WorkbookBundle,
        *,
        scope: ExportScope | None = None,
        theme: ExcelTheme | str | Mapping[str, Any] | None = None,
        organization_uuid: str | None = None,
        lang: str = "el",
    ) -> bytes:
        """Render a `WorkbookBundle` into styled, Silo-filtered, formula-safe `.xlsx` bytes."""
        return self._render_xlsx(
            filter_bundle_by_scope(bundle, scope), scope=scope, theme=theme,
            organization_uuid=organization_uuid, lang=lang,
        )

    def _render_xlsx(
        self,
        scoped_bundle: WorkbookBundle,
        *,
        scope: ExportScope | None,
        theme: ExcelTheme | str | Mapping[str, Any] | None,
        organization_uuid: str | None,
        lang: str,
    ) -> bytes:
        norm_lang = "en" if (lang or "").strip().lower().startswith("en") else "el"
        resolved_theme = resolve_theme(theme) if theme is not None else self._default_theme
        styles = build_workbook_styles(resolved_theme)
        sheet_rows = build_sheet_rows(scoped_bundle, lang=norm_lang)
        effective_sheets = (scope or ExportScope()).effective_sheets()
        optional_sheets = {**TYPED_LEDGER_SHEETS, **FINANCE_LEDGER_SHEETS}
        if scope is None or scope.sections is None:
            effective_sheets = tuple(
                sheet for sheet in effective_sheets if sheet not in optional_sheets or sheet_rows[sheet]
            )
        if not effective_sheets:
            raise ValueError("ExportScope excludes all canonical sheets; nothing to export")

        wb = openpyxl.Workbook()
        first = True
        for sheet_name in effective_sheets:
            display_title = resolve_sheet_title(sheet_name, lang=norm_lang)
            ws = wb.active if first else wb.create_sheet(title=display_title)
            first = False
            populate_worksheet(
                ws=ws,
                sheet_name=sheet_name,
                columns=resolve_sheet_columns(sheet_name, lang=norm_lang),
                raw_rows=sheet_rows[sheet_name],
                styles=styles,
                display_title=display_title,
                lang=norm_lang,
            )

        meta_ws = wb.create_sheet(title=META_SHEET_NAME)
        meta_ws.sheet_state = "hidden"
        exported_at = scoped_bundle.exported_at or datetime.now(timezone.utc).isoformat()
        meta_entries = (
            ("key", "value"),
            ("schema_version", SCHEMA_VERSION),
            ("source_format", "canonical_xlsx"),
            ("lang", norm_lang),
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
        rent_repo: RentRepositoryPort | None = None,
        finance_repo: FinanceLedgerRepositoryPort | None = None,
        scope: ExportScope | None = None,
        theme: ExcelTheme | str | Mapping[str, Any] | None = None,
        crypto_service: IbanCryptoPort | None = None,
        organization_uuid: str | None = None,
        lang: str = "el",
    ) -> bytes:
        """Load an organization's ledger & property graph via repositories and export `.xlsx` bytes."""
        bundle = self.build_bundle_from_repositories(
            building_repo,
            ledger_repo,
            organization_id,
            rent_repo=rent_repo,
            finance_repo=finance_repo,
            scope=scope,
            crypto_service=crypto_service,
        )
        return self._render_xlsx(
            bundle,
            scope=scope,
            theme=theme,
            organization_uuid=organization_uuid,
            lang=lang,
        )


def export_bundle_to_xlsx(
    bundle: WorkbookBundle,
    *,
    scope: ExportScope | None = None,
    theme: ExcelTheme | str | Mapping[str, Any] | None = None,
    organization_uuid: str | None = None,
    lang: str = "el",
) -> bytes:
    """Convenience function to render a `WorkbookBundle` into styled `.xlsx` bytes."""
    return ExcelExporter(theme=theme).export_bundle_to_xlsx(
        bundle, scope=scope, organization_uuid=organization_uuid, lang=lang
    )


def export_organization_to_xlsx(
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    organization_id: int,
    *,
    rent_repo: RentRepositoryPort | None = None,
    finance_repo: FinanceLedgerRepositoryPort | None = None,
    scope: ExportScope | None = None,
    theme: ExcelTheme | str | Mapping[str, Any] | None = None,
    crypto_service: FieldCryptoService | IbanCryptoPort | None = None,
    organization_uuid: str | None = None,
    lang: str = "el",
) -> bytes:
    """Convenience function to export an organization's Silo-scoped data to `.xlsx` bytes."""
    return ExcelExporter(theme=theme, crypto_service=crypto_service).export_organization_to_xlsx(
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        organization_id=organization_id,
        rent_repo=rent_repo,
        finance_repo=finance_repo,
        scope=scope,
        organization_uuid=organization_uuid,
        lang=lang,
    )
