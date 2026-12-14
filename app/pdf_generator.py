"""Clean-slate v2 PDF & HTML document generator for receipts, notices, tables, and doorbells.

Built directly on pure v2 domain records, ``app/engines/`` results,
``app/greek_utils.py``, and ``app/i18n_loader.py`` (zero v1, SQLAlchemy, or
FastAPI dependencies).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from jinja2 import FileSystemLoader, select_autoescape
from jinja2.sandbox import SandboxedEnvironment

from app import greek_utils
from app._pdf_blocks import OilSettlementItem, OilTankChargeItem, build_common_context
from app._pdf_building_docs import build_doorbell_labels, build_utilities_table_data
from app._pdf_i18n import (
    EN_MONTHS,
    PDF_LABELS,
    PLACEHOLDER_CATALOG,
    base_lang,
    currency_symbol,
    format_date,
    get_default_template_body,
    get_placeholder_catalog,
    render_placeholder_template,
    sanitize_css,
)
from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import CommonChargeAssessmentRecord
from app.engines._common import quantize_money
from app.engines._split_ledger_payers import PayerLiabilityShare
from app.engines.billing_cycle_engine import (
    ApartmentMonthlyBreakdown,
    MonthlyActualStatementResult,
)
from app.engines.split_ledger_engine import (
    AssessmentReconciliationResult,
    PeriodAssessmentsResult,
    PeriodBalanceResult,
    RentInstallmentResult,
    resolve_rent_installment_label,
)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates" / "pdf"

_ZERO = Decimal("0.00")


class PdfRenderError(RuntimeError):
    """Raised when PDF generation fails (e.g., missing system WeasyPrint libs)."""


@dataclass(frozen=True, slots=True)
class ReceiptDocumentData:
    """Pure domain inputs required to render a v2 Receipt HTML/PDF document."""

    building: BuildingRecord
    apartment: ApartmentRecord
    year: int
    month: int
    lease: LeaseRecord | None = None
    lease_payer: LeasePayerRecord | None = None
    unit_owner: UnitOwnerRecord | None = None
    payer_share: PayerLiabilityShare | None = None
    apartment_breakdown: ApartmentMonthlyBreakdown | None = None
    assessment: CommonChargeAssessmentRecord | None = None
    period_balance: PeriodBalanceResult | None = None
    rent_paid_amount: Decimal | None = None
    previous_rent_paid: Decimal = _ZERO
    rent_installment: RentInstallmentResult | None = None
    issue_date: date | None = None
    lang: str = "el"
    currency: str | None = None
    custom_title: str | None = None
    custom_body: str | None = None
    custom_css: str | None = None
    include_utilities_on_first_month: bool = False
    oil_settlements: Sequence[OilSettlementItem] = ()
    oil_tank_charge: OilTankChargeItem | None = None


@dataclass(frozen=True, slots=True)
class NoticeDocumentData:
    """Pure domain inputs required to render a v2 Common-Charge Notice HTML/PDF."""

    building: BuildingRecord
    apartment: ApartmentRecord
    year: int
    month: int
    lease: LeaseRecord | None = None
    lease_payer: LeasePayerRecord | None = None
    unit_owner: UnitOwnerRecord | None = None
    payer_share: PayerLiabilityShare | None = None
    apartment_breakdown: ApartmentMonthlyBreakdown | None = None
    assessment: CommonChargeAssessmentRecord | None = None
    period_balance: PeriodBalanceResult | None = None
    issue_date: date | None = None
    due_date: date | None = None
    lang: str = "el"
    currency: str | None = None
    custom_title: str | None = None
    custom_body: str | None = None
    custom_css: str | None = None
    oil_settlements: Sequence[OilSettlementItem] = ()
    oil_tank_charge: OilTankChargeItem | None = None


@dataclass(frozen=True, slots=True)
class UtilitiesTableDocumentData:
    """Pure domain inputs required to render a building-wide v2 Utilities Table."""

    building: BuildingRecord
    statement: MonthlyActualStatementResult
    assessments: Sequence[CommonChargeAssessmentRecord] | PeriodAssessmentsResult = ()
    reconciliation: AssessmentReconciliationResult | None = None
    period_balances: Mapping[int, PeriodBalanceResult] | None = None
    oil_purchase_balances: Mapping[int, Decimal] | None = None
    unit_owners: Sequence[UnitOwnerRecord] = ()
    issue_date: date | None = None
    lang: str = "el"
    currency: str | None = None
    custom_title: str | None = None
    custom_css: str | None = None


@dataclass(frozen=True, slots=True)
class DoorbellsDocumentData:
    """Pure domain inputs required to render building doorbell nameplates."""

    building: BuildingRecord
    apartments: Sequence[ApartmentRecord]
    leases: Sequence[LeaseRecord]
    year: int
    month: int
    lang: str = "el"
    include_inactive_apartments: bool = False
    include_closed: bool = False
    custom_title: str | None = None
    custom_css: str | None = None


def _jinja_env() -> SandboxedEnvironment:
    return SandboxedEnvironment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(enabled_extensions=("html", "xml"), default_for_string=True),
    )


def _resolved_currency_symbol(
    currency_override: str | None,
    assessment: CommonChargeAssessmentRecord | None,
    lease: LeaseRecord | None,
    building: BuildingRecord,
) -> str:
    code = (
        currency_override
        or (assessment.currency if assessment is not None else None)
        or (lease.currency if lease is not None else None)
        or building.base_currency
    ).upper()
    return currency_symbol(code)


def build_receipt_context(data: ReceiptDocumentData) -> dict[str, Any]:
    """Build complete template context for a v2 payment receipt."""
    base = base_lang(data.lang)
    rent_inst = data.rent_installment
    if rent_inst is None:
        monthly_rent = quantize_money(data.lease.monthly_rent, decimals=2) if data.lease is not None else _ZERO
        paid_rent = (
            quantize_money(data.rent_paid_amount, decimals=2)
            if data.rent_paid_amount is not None
            else monthly_rent
        )
        if paid_rent > _ZERO:
            rent_inst = resolve_rent_installment_label(
                monthly_rent,
                data.previous_rent_paid,
                paid_rent,
                lang=base,
            )

    is_first_month = (
        data.apartment_breakdown is not None
        and data.apartment_breakdown.occupancy.is_first_month
    )
    hide_utilities = (
        not data.building.includes_utilities
        or (is_first_month and not data.include_utilities_on_first_month and data.assessment is None)
    )
    ctx = build_common_context(
        building=data.building,
        apartment=data.apartment,
        year=data.year,
        month=data.month,
        lease=data.lease,
        lease_payer=data.lease_payer,
        unit_owner=data.unit_owner,
        payer_share=data.payer_share,
        apartment_breakdown=data.apartment_breakdown,
        assessment=data.assessment,
        period_balance=data.period_balance,
        issue_date=data.issue_date,
        due_date=data.assessment.due_date if data.assessment is not None else None,
        base=base,
        labels=PDF_LABELS[base],
        currency_sym=_resolved_currency_symbol(data.currency, data.assessment, data.lease, data.building),
        currency_override=data.currency,
        rent_installment=rent_inst,
        hide_utilities=hide_utilities,
        oil_settlements=data.oil_settlements,
        oil_tank_charge=data.oil_tank_charge,
    )
    ctx["title"] = data.custom_title or ctx["labels"]["receipt_heading"]
    ctx["doc_title"] = data.custom_title or ctx["labels"]["receipt_doc_title"]
    ctx["custom_css"] = sanitize_css(data.custom_css)
    ctx["template_body"] = render_placeholder_template(data.custom_body, ctx) if data.custom_body else None
    return ctx


def build_notice_context(data: NoticeDocumentData) -> dict[str, Any]:
    """Build complete template context for a v2 common-charges notice."""
    base = base_lang(data.lang)
    ctx = build_common_context(
        building=data.building,
        apartment=data.apartment,
        year=data.year,
        month=data.month,
        lease=data.lease,
        lease_payer=data.lease_payer,
        unit_owner=data.unit_owner,
        payer_share=data.payer_share,
        apartment_breakdown=data.apartment_breakdown,
        assessment=data.assessment,
        period_balance=data.period_balance,
        issue_date=data.issue_date,
        due_date=data.due_date,
        base=base,
        labels=PDF_LABELS[base],
        currency_sym=_resolved_currency_symbol(data.currency, data.assessment, data.lease, data.building),
        currency_override=data.currency,
        rent_installment=None,
        hide_utilities=not data.building.includes_utilities,
        oil_settlements=data.oil_settlements,
        oil_tank_charge=data.oil_tank_charge,
    )
    ctx["title"] = data.custom_title or ctx["labels"]["notice_heading"]
    ctx["doc_title"] = data.custom_title or ctx["labels"]["notice_doc_title"]
    ctx["custom_css"] = sanitize_css(data.custom_css)
    ctx["template_body"] = render_placeholder_template(data.custom_body, ctx) if data.custom_body else None
    return ctx


def build_utilities_table_context(data: UtilitiesTableDocumentData) -> dict[str, Any]:
    """Build complete template context for a building-wide v2 Utilities Table."""
    base = base_lang(data.lang)
    labels = PDF_LABELS[base]
    year = data.statement.statement.year
    month = data.statement.statement.month
    currency = (
        data.currency or data.statement.statement.currency or data.building.base_currency
    ).upper()
    building_display = data.building.address or data.building.name
    month_label = greek_utils.month_name_nominative(month) if base == "el" else EN_MONTHS[month]
    table_data = build_utilities_table_data(
        building=data.building,
        statement=data.statement,
        assessments=data.assessments,
        reconciliation=data.reconciliation,
        period_balances=data.period_balances,
        oil_purchase_balances=data.oil_purchase_balances,
        unit_owners=data.unit_owners,
        currency=currency,
        lang=base,
        labels=labels,
    )
    return {
        "lang": base,
        "labels": labels,
        "currency": currency,
        "currency_symbol": currency_symbol(currency),
        "building_name": data.building.name,
        "building_street": building_display,
        "building_city": data.building.city,
        "period_text": f"{month_label} {year}",
        "issue_date": format_date(data.issue_date or date.today(), base),
        "title": data.custom_title or f"{labels['utilities_table_heading']} — {building_display}",
        "doc_title": data.custom_title or f"{labels['utilities_table_doc_title']} — {building_display}",
        "custom_css": sanitize_css(data.custom_css),
        **table_data,
    }


def build_doorbells_context(data: DoorbellsDocumentData) -> dict[str, Any]:
    """Build complete template context for building doorbell nameplates (§2.6)."""
    base = base_lang(data.lang)
    labels = PDF_LABELS[base]
    building_display = data.building.address or data.building.name
    month_label = greek_utils.month_name_nominative(data.month) if base == "el" else EN_MONTHS[data.month]
    entries = build_doorbell_labels(
        apartments=data.apartments,
        leases=data.leases,
        year=data.year,
        month=data.month,
        include_inactive_apartments=data.include_inactive_apartments,
    )
    title = data.custom_title or f"{labels['doorbells_doc_title']} — {building_display}"
    return {
        "lang": base,
        "labels": labels,
        "doc_title": title,
        "title": title,
        "building_name": data.building.name,
        "building_street": building_display,
        "period_text": f"{month_label} {data.year}",
        "doorbells": entries,
        "include_closed": data.include_closed,
        "custom_css": sanitize_css(data.custom_css),
    }


def render_receipt_html(data: ReceiptDocumentData) -> str:
    """Render a v2 payment receipt to HTML using ``templates/pdf/receipt.html``."""
    return _jinja_env().get_template("receipt.html").render(**build_receipt_context(data))


def render_notice_html(data: NoticeDocumentData) -> str:
    """Render a v2 common-charges notice to HTML using ``templates/pdf/notice.html``."""
    return _jinja_env().get_template("notice.html").render(**build_notice_context(data))


def render_utilities_table_html(data: UtilitiesTableDocumentData) -> str:
    """Render a building-wide v2 utilities summary table using ``templates/pdf/utilities_table.html``."""
    return _jinja_env().get_template("utilities_table.html").render(**build_utilities_table_context(data))


def render_doorbells_html(data: DoorbellsDocumentData) -> str:
    """Render building doorbell nameplates using ``templates/pdf/doorbells.html``."""
    return _jinja_env().get_template("doorbells.html").render(**build_doorbells_context(data))


def html_to_pdf_bytes(html: str, *, base_url: str | Path | None = None) -> bytes:
    """Convert rendered HTML into PDF bytes using WeasyPrint."""
    try:
        import weasyprint
    except (ImportError, OSError) as exc:
        raise PdfRenderError(f"WeasyPrint PDF backend is unavailable: {exc}") from exc

    resolved_base = str(base_url or TEMPLATES_DIR)
    try:
        return weasyprint.HTML(string=html, base_url=resolved_base).write_pdf()
    except OSError as exc:
        raise PdfRenderError(f"WeasyPrint PDF rendering failed: {exc}") from exc


def render_receipt_pdf(data: ReceiptDocumentData) -> bytes:
    """Render a v2 payment receipt directly to PDF bytes."""
    return html_to_pdf_bytes(render_receipt_html(data))


def render_notice_pdf(data: NoticeDocumentData) -> bytes:
    """Render a v2 common-charges notice directly to PDF bytes."""
    return html_to_pdf_bytes(render_notice_html(data))


def render_utilities_table_pdf(data: UtilitiesTableDocumentData) -> bytes:
    """Render a building-wide v2 utilities summary table directly to PDF bytes."""
    return html_to_pdf_bytes(render_utilities_table_html(data))


def render_doorbells_pdf(data: DoorbellsDocumentData) -> bytes:
    """Render building doorbell nameplates directly to PDF bytes."""
    return html_to_pdf_bytes(render_doorbells_html(data))


__all__ = [
    "DoorbellsDocumentData",
    "NoticeDocumentData",
    "OilSettlementItem",
    "OilTankChargeItem",
    "PLACEHOLDER_CATALOG",
    "PdfRenderError",
    "ReceiptDocumentData",
    "TEMPLATES_DIR",
    "UtilitiesTableDocumentData",
    "build_doorbells_context",
    "build_notice_context",
    "build_receipt_context",
    "build_utilities_table_context",
    "get_default_template_body",
    "get_placeholder_catalog",
    "html_to_pdf_bytes",
    "render_doorbells_html",
    "render_doorbells_pdf",
    "render_notice_html",
    "render_notice_pdf",
    "render_placeholder_template",
    "render_receipt_html",
    "render_receipt_pdf",
    "render_utilities_table_html",
    "render_utilities_table_pdf",
]
