"""Frozen Pydantic v2 ViewModel schemas for ``DashboardPresenter``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.presenters.context import DensityMode, SiloName

KpiTone = Literal["neutral", "success", "warning", "danger"]
KpiValueType = Literal["currency", "count", "percentage", "liters"]
PendingActionType = Literal[
    "overdue_assessment",
    "unpaid_specific_bill",
    "upcoming_reminder",
    "pending_review_payment",
]
ActionSeverity = Literal["info", "warning", "danger"]

_ZERO = Decimal("0.00")


class DashboardKpiCard(BaseModel):
    """Single Bento KPI card on the dashboard with strict Silo & Decimal precision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    label_key: str
    silo: SiloName
    value: Decimal
    value_type: KpiValueType = "currency"
    currency: str | None = None
    secondary_value: Decimal | None = None
    secondary_label_key: str | None = None
    count: int | None = None
    tone: KpiTone = "neutral"
    is_read_only: bool = True
    route: str | None = None
    guide_id: str | None = None


class PendingActionItem(BaseModel):
    """Actionable or informational pending item filtered by role Silo boundaries."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    action_type: PendingActionType
    silo: SiloName
    severity: ActionSeverity
    title_key: str
    title: str | None = None
    subtitle_key: str | None = None
    entity_type: Literal["assessment", "expense_bill", "payment"]
    entity_uuid: str
    apartment_uuid: str | None = None
    apartment_name: str | None = None
    lease_uuid: str | None = None
    payer_name: str | None = None
    payer_responsibility: Literal["tenant", "owner", "shared"] | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    amount: Decimal = _ZERO
    currency: str = "EUR"
    due_date: date | None = None
    reminder_start_date: date | None = None
    days_overdue: int | None = None
    is_read_only: bool = False
    action_label_key: str | None = None
    route: str | None = None
    guide_id: str | None = None


class OilSummaryCard(BaseModel):
    """Heating-oil summary card rendered ONLY when ``has_oil_tank == True``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    silo: SiloName = "BUILDING_SILO"
    currency: str = "EUR"
    remaining_liters: Decimal = _ZERO
    estimated_value: Decimal = _ZERO
    effective_unit_price: Decimal | None = None
    level_cm: Decimal | None = None
    capacity_liters: Decimal | None = None
    fill_pct: Decimal | None = None
    last_measured_at: datetime | None = None
    period_purchases_liters: Decimal = _ZERO
    period_purchases_cost: Decimal = _ZERO
    is_read_only: bool = True
    route: str = "#heating-oil"
    guide_id: str = "dashboard-oil-summary"


class LeaseFilingReminder(BaseModel):
    change_uuid: str
    lease_uuid: str
    apartment_name: str
    effective_from: date
    action: str
    authority: str | None


class LeaseExpiryReminder(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lease_uuid: str
    apartment_name: str
    end_date: date
    days_remaining: int


class DashboardViewModel(BaseModel):
    """Top-level Silo-scoped dashboard ViewModel for ``(building_uuid, year, month)``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    building_uuid: str
    building_name: str
    active_role: str
    effective_role: str
    is_magic_link: bool = False
    year: int
    month: int
    reference_date: date
    density: DensityMode = "bento_cards"
    apartment_count: int = 0
    occupied_apartment_count: int = 0
    country_code: str = "GR"
    base_currency: str = "EUR"
    reporting_currency: str = "EUR"
    billing_model: str = "monthly_actual"
    has_oil_tank: bool = False
    visible_silos: tuple[SiloName, ...] = ()
    kpis: tuple[DashboardKpiCard, ...] = ()
    pending_actions: tuple[PendingActionItem, ...] = ()
    pending_actions_count: int = 0
    lease_filing_reminders: tuple[LeaseFilingReminder, ...] = ()
    lease_expiry_reminders: tuple[LeaseExpiryReminder, ...] = ()
    oil_summary: OilSummaryCard | None = None
