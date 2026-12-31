"""Sample/demo domain data loader for ``TemplateService.render_template_preview``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app._pdf_blocks import PaymentTargetItem
from app._pdf_i18n import PLACEHOLDER_CATALOG, base_lang, format_period_text
from app.domain.building import (
    ApartmentOccupancyPeriodRecord,
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import DocumentTemplateRecord, IamUserRecord, IamUserRoleRecord
from app.domain.ledger import ExpenseBillRecord
from app.engines.billing_cycle_engine import ApartmentMonthlyBreakdown, build_monthly_actual_statement
from app.engines.split_ledger_engine import calculate_period_balance
from app.iam.interfaces import SiloAccessDeniedError
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort

VALID_TEMPLATE_KEYS: frozenset[str] = frozenset({"receipt", "notice"})
VALID_SCOPE_TYPES: frozenset[str] = frozenset({"organization", "building", "owner"})
VALID_PREVIEW_FORMATS: frozenset[str] = frozenset({"html", "pdf"})
MAX_TITLE_LENGTH = 300
MAX_BODY_LENGTH = 50_000
MAX_CSS_LENGTH = 20_000


class TemplateError(Exception):
    """Base application error for customizable PDF template operations."""

    http_status: int = 400
    error_key: str = "errors.template_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class TemplateNotFoundError(TemplateError):
    """Raised when a requested template target is not found in scope (HTTP 404)."""

    http_status = 404
    error_key = "errors.not_found"


class TemplateValidationError(TemplateError):
    """Raised when template inputs fail validation (HTTP 422)."""

    http_status = 422
    error_key = "errors.template_validation_failed"


@dataclass(frozen=True, slots=True)
class TemplateView:
    """Resolved template view including cascade source and placeholder catalog."""

    template_key: str
    lang: str
    scope_type: str
    scope_uuid: str | None
    is_customized: bool
    custom_title: str | None
    custom_body: str
    custom_css: str | None
    default_body: str
    placeholder_catalog: tuple[dict[str, str], ...] = PLACEHOLDER_CATALOG
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class TemplatePreviewResult:
    """Rendered HTML or PDF preview output."""

    template_key: str
    lang: str
    fmt: str
    media_type: str
    filename: str
    content: bytes | str
    used_demo_data: bool = False


def resolve_effective_document_template(
    iam_repo: IAMRepositoryPort,
    *,
    organization_id: int,
    template_key: str,
    lang: str = "el",
    building_id: int | None = None,
    owner_user_id: int | None = None,
) -> DocumentTemplateRecord | None:
    """Resolve customized ``DocumentTemplateRecord`` via Silo cascade.

    Order:
    - ``receipt``: ``owner -> building -> organization -> None``
    - ``notice``: ``building -> organization -> None``
    """
    norm_lang = base_lang(lang)
    if template_key == "receipt" and owner_user_id is not None:
        rec = iam_repo.get_document_template(
            organization_id, template_key, scope_type="owner", scope_id=owner_user_id, lang=norm_lang
        )
        if rec is not None:
            return rec
    if building_id is not None:
        rec = iam_repo.get_document_template(
            organization_id, template_key, scope_type="building", scope_id=building_id, lang=norm_lang
        )
        if rec is not None:
            return rec
    return iam_repo.get_document_template(
        organization_id, template_key, scope_type="organization", scope_id=None, lang=norm_lang
    )


def normalize_template_key(value: str) -> str:
    key = value.strip().lower() if isinstance(value, str) else ""
    if key not in VALID_TEMPLATE_KEYS:
        raise TemplateValidationError("template_key must be 'receipt' or 'notice'.")
    return key


def normalize_scope_type(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().lower()
    if cleaned not in VALID_SCOPE_TYPES:
        raise TemplateValidationError("scope_type must be 'organization', 'building', or 'owner'.")
    return cleaned


def validate_optional_text(value: str | None, *, max_len: int, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TemplateValidationError(f"{field} must be a string.")
    stripped = value.strip()
    if not stripped:
        return None
    if len(stripped) > max_len:
        raise TemplateValidationError(f"{field} exceeds maximum length of {max_len} characters.")
    return stripped


def matching_building_admin_roles(
    roles: list[IamUserRoleRecord], *, building: BuildingRecord | None
) -> list[IamUserRoleRecord]:
    admin_roles = [r for r in roles if r.role == "building_admin"]
    if building is None:
        return [r for r in admin_roles if r.scope_type in {"organization", "building"}]
    return [
        r
        for r in admin_roles
        if r.scope_type == "organization" or (r.scope_type == "building" and r.scope_id == building.id)
    ]


def resolve_org_admin_scope(scope_type: str | None, *, building: BuildingRecord | None) -> str:
    target_scope = scope_type or ("building" if building is not None else "organization")
    if target_scope == "building" and building is None:
        raise TemplateValidationError("building_uuid is required for building-scoped templates.")
    return "owner" if target_scope == "owner" else target_scope


def resolve_building_admin_scope(
    scope_type: str | None,
    *,
    matched: list[IamUserRoleRecord],
    building: BuildingRecord | None,
) -> str:
    has_org_scope = any(r.scope_type == "organization" for r in matched)
    target_scope = scope_type or ("building" if building is not None else "organization")
    if target_scope == "owner":
        raise SiloAccessDeniedError("Target not found.")
    if target_scope == "building" and building is None:
        raise TemplateValidationError("building_uuid is required for building-scoped templates.")
    if target_scope == "organization" and not has_org_scope:
        raise SiloAccessDeniedError("Target required for write access.")
    return target_scope


def resolve_owner_scope(scope_type: str | None, *, building: BuildingRecord | None) -> str:
    target_scope = scope_type or "owner"
    if target_scope == "organization":
        raise SiloAccessDeniedError("Only org_admin can modify organization-wide receipt templates.")
    if target_scope == "building" and building is None:
        raise TemplateValidationError("building_uuid is required for building-scoped templates.")
    return target_scope


def resolve_scope_id_and_uuid(
    scope_type: str, *, user: IamUserRecord, building: BuildingRecord | None
) -> tuple[int | None, str | None]:
    if scope_type == "building":
        assert building is not None and building.id is not None
        return building.id, building.public_uuid
    if scope_type == "owner":
        assert user.id is not None
        return user.id, user.public_uuid
    return None, None


def load_preview_sample(
    *,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    building: BuildingRecord | None,
    lang: str,
    combined_mode: bool,
) -> dict[str, Any]:
    """Load real building/lease/bill records for preview, or synthesize demo records if empty."""
    bld = building
    if bld is None:
        buildings = building_repo.list_buildings(organization_id=org_id, active_only=True)
        bld = buildings[0] if buildings else None

    if bld is not None and bld.id is not None:
        apts = building_repo.list_apartments_for_building(
            bld.id, organization_id=org_id, active_only=True
        )
        if apts:
            apt = apts[0]
            assert apt.id is not None
            leases = building_repo.list_leases_for_apartment(apt.id, organization_id=org_id)
            active_lease = next((ls for ls in leases if ls.is_active), leases[0] if leases else None)
            owners = building_repo.list_unit_owners_for_apartment(
                apt.id, organization_id=org_id, active_only=True
            )
            unit_owner = owners[0] if owners else None

            today = date.today()
            stmts = ledger_repo.list_statements_for_building(bld.id, organization_id=org_id)
            active_stmts = [s for s in stmts if s.status != "void"]
            if active_stmts:
                latest = max(active_stmts, key=lambda s: (s.year, s.month))
                year, month = latest.year, latest.month
            else:
                year, month = today.year, today.month

            bills = ledger_repo.list_expense_bills(
                bld.id,
                billing_year=year,
                billing_month=month,
                collection_mode="common_charges",
                status="issued",
                silo="building",
                organization_id=org_id,
            )
            breakdown: ApartmentMonthlyBreakdown | None = None
            if bills:
                profiles = building_repo.list_allocation_profiles_for_building(bld.id, organization_id=org_id)
                if not profiles:
                    active_apartment_ids = [
                        apt.id
                        for apt in apts
                        if apt.id is not None and apt.is_active
                    ]
                    if active_apartment_ids:
                        share_value = Decimal("1000.0000") / Decimal(len(active_apartment_ids))
                        profiles = [
                            AllocationProfileRecord(
                                organization_id=org_id,
                                building_id=bld.id,
                                name="general",
                                code="general",
                                allocation_method="per_mill",
                                is_default=True,
                                shares=tuple(
                                    AllocationProfileShareRecord(
                                        apartment_id=apartment_id,
                                        share_value=share_value,
                                    )
                                    for apartment_id in active_apartment_ids
                                ),
                            )
                        ]
                stmt_res = build_monthly_actual_statement(
                    building=bld,
                    apartments=apts,
                    occupancy_periods=building_repo.list_occupancy_periods_for_building(
                        bld.id, organization_id=org_id
                    ),
                    bills=bills,
                    year=year,
                    month=month,
                    profiles=profiles,
                )
                breakdown = stmt_res.by_apartment().get(apt.id)
            if breakdown is None and combined_mode:
                breakdown = _demo_statement_breakdown(bld, apt, year, month, lang)

            cur_charges = breakdown.total_tenant_charge if breakdown is not None else Decimal("45.00")
            balance = calculate_period_balance(
                previous_carryover=Decimal("0.00"),
                current_period_charges=cur_charges,
                verified_payments=Decimal("0.00"),
            )
            used_demo = active_lease is None or not bills
            return {
                "building": bld,
                "apartment": apt,
                "lease": active_lease or _demo_lease(org_id, apt.id, lang),
                "unit_owner": unit_owner,
                "apartment_breakdown": breakdown,
                "period_balance": balance,
                "year": year,
                "month": month,
                "used_demo_data": used_demo,
                "credit_applied_amount": Decimal("10.00") if used_demo else Decimal("0.00"),
                "surplus_credit_amount": Decimal("15.00") if used_demo else Decimal("0.00"),
                "payment_targets": (
                    _demo_payment_targets(bld, year, month, lang, cur_charges, combined_mode)
                    if used_demo
                    else ()
                ),
            }

    return _build_full_demo_sample(org_id=org_id, lang=lang)


def _demo_lease(org_id: int, apartment_id: int, lang: str) -> LeaseRecord:
    is_el = lang == "el"
    return LeaseRecord(
        id=1,
        organization_id=org_id,
        apartment_id=apartment_id,
        tenant_name="Μαρία Παπαδοπούλου" if is_el else "Maria Papadopoulou",
        start_date=date(2025, 1, 1),
        monthly_rent=Decimal("550.00"),
        salutation_gender="κυρία" if is_el else "ms",
        is_active=True,
    )


def _demo_payment_targets(
    bld: BuildingRecord,
    year: int,
    month: int,
    lang: str,
    charges_amount: Decimal,
    combined_mode: bool,
) -> tuple[PaymentTargetItem, ...]:
    is_el = lang == "el"
    period_label = format_period_text(year, month, bld.rent_period_type, lang)
    targets = [
        PaymentTargetItem(
            target_type="rent",
            description="Μηνιαίο ενοίκιο" if is_el else "Monthly rent",
            period_text=period_label,
            applied_amount=Decimal("550.00"),
            currency=bld.base_currency,
        ),
    ]
    if combined_mode and charges_amount > Decimal("0.00"):
        targets.append(
            PaymentTargetItem(
                target_type="common_charges",
                description="Κοινόχρηστα περιόδου" if is_el else "Common charges",
                period_text=period_label,
                applied_amount=charges_amount,
                currency=bld.base_currency,
            )
        )
    return tuple(targets)


def _demo_statement_breakdown(
    bld: BuildingRecord,
    apt: ApartmentRecord,
    year: int,
    month: int,
    lang: str,
) -> ApartmentMonthlyBreakdown:
    is_el = lang == "el"
    bills = [
        ExpenseBillRecord(
            id=1,
            organization_id=bld.organization_id,
            building_id=bld.id or 1,
            title="Καθαρισμός & Φωτισμός Κοινοχρήστων" if is_el else "Common Area Cleaning & Lighting",
            billing_year=year,
            billing_month=month,
            amount_base=Decimal("120.00"),
            collection_mode="common_charges",
            status="issued",
            silo="building",
        ),
        ExpenseBillRecord(
            id=2,
            organization_id=bld.organization_id,
            building_id=bld.id or 1,
            title="Συντήρηση Ανελκυστήρα" if is_el else "Elevator Maintenance",
            billing_year=year,
            billing_month=month,
            amount_base=Decimal("80.00"),
            collection_mode="common_charges",
            status="issued",
            silo="building",
        ),
    ]
    stmt = build_monthly_actual_statement(
        building=bld,
        apartments=[apt],
        occupancy_periods=[ApartmentOccupancyPeriodRecord(
            organization_id=bld.organization_id, building_id=bld.id or 1,
            apartment_id=apt.id, valid_from=date(year, month, 1),
        )],
        bills=bills,
        year=year,
        month=month,
        profiles=[
            AllocationProfileRecord(
                organization_id=bld.organization_id,
                building_id=bld.id or 1,
                name="general",
                code="general",
                allocation_method="per_mill",
                is_default=True,
                shares=(
                    AllocationProfileShareRecord(
                        apartment_id=apt.id,
                        share_value=Decimal("1000.0000"),
                    ),
                ),
            )
        ],
    )
    assert apt.id is not None
    return stmt.by_apartment()[apt.id]


def _build_full_demo_sample(*, org_id: int, lang: str) -> dict[str, Any]:
    is_el = lang == "el"
    today = date.today()
    bld = BuildingRecord(
        id=1,
        organization_id=org_id,
        name="Πολυκατοικία Παραδείγματος" if is_el else "Sample Residence",
        address="Ακαδημίας 42" if is_el else "42 Akadimias St",
        city="Αθήνα" if is_el else "Athens",
        country_code="GR",
        base_currency="EUR",
        billing_model="monthly_actual",
        includes_utilities=True,
        beneficiary_name="Γεώργιος Νικολάου" if is_el else "George Nikolaou",
    )
    apt = ApartmentRecord(
        id=1,
        organization_id=org_id,
        building_id=1,
        name="Β1" if is_el else "B1",
        floor="2ος" if is_el else "2nd",
    )
    lease = _demo_lease(org_id, 1, lang)
    owner = UnitOwnerRecord(
        id=1,
        organization_id=org_id,
        apartment_id=1,
        owner_name="Γεώργιος Νικολάου" if is_el else "George Nikolaou",
        ownership_share_pct=Decimal("100.00"),
        ownership_type="full_ownership",
    )
    breakdown = _demo_statement_breakdown(bld, apt, today.year, today.month, lang)
    balance = calculate_period_balance(
        previous_carryover=Decimal("0.00"),
        current_period_charges=breakdown.total_tenant_charge,
        verified_payments=Decimal("0.00"),
    )
    return {
        "building": bld,
        "apartment": apt,
        "lease": lease,
        "unit_owner": owner,
        "apartment_breakdown": breakdown,
        "period_balance": balance,
        "year": today.year,
        "month": today.month,
        "used_demo_data": True,
        "credit_applied_amount": Decimal("10.00"),
        "surplus_credit_amount": Decimal("15.00"),
        "payment_targets": _demo_payment_targets(
            bld, today.year, today.month, lang, breakdown.total_tenant_charge, True
        ),
    }
