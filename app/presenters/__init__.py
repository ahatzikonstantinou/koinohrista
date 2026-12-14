"""Pure Hexagonal UI Presenters (ViewModel Layer) for Koinohrista v2.

Zero SQLAlchemy, zero FastAPI, and zero Starlette dependencies.
"""

from __future__ import annotations

from app.presenters.context import (
    AccessibilityPreferencesViewModel,
    NavItemViewModel,
    UIContextPresenter,
    UIContextViewModel,
    WorkspaceOption,
    WorkspaceSwitcherViewModel,
)
from app.presenters.dashboard_presenter import (
    DashboardKpiCard,
    DashboardPresenter,
    DashboardViewModel,
    OilSummaryCard,
    PendingActionItem,
)
from app.presenters.heating_oil_whatif import (
    ComputedOilField,
    HeatingOilWhatIfPresenter,
    OilWhatIfApartmentShare,
    OilWhatIfRequest,
    OilWhatIfViewModel,
)
from app.presenters.ingestion import (
    OCR_QUOTA_WARNING_THRESHOLD,
    IngestionAllocationProfileOption,
    IngestionApartmentOption,
    IngestionContextViewModel,
    IngestionPresenter,
    IngestionScopeTargetOption,
    IngestionScopeType,
    OcrQuotaBadgeViewModel,
    OcrQuotaState,
    resolve_ocr_quota_state,
)
from app.presenters.portal_tenant import (
    CopyHelpersViewModel,
    TenantPortalPresenter,
    TenantPortalViewModel,
    TrustBannerViewModel,
)
from app.presenters.units_presenter import (
    OccupancyStatus,
    QuickActionTargetType,
    RentStatus,
    SettlementStatus,
    SpecificBillDueItem,
    SpecificBillPayerSettlementItem,
    StatementExpenseBreakdownLine,
    UnitCardViewModel,
    UnitOwnerSummaryItem,
    UnitQuickActionViewModel,
    UnitRentSummaryViewModel,
    UnitsListViewModel,
    UnitSortMode,
    UnitsPresenter,
    UnitSummaryItem,
    UnpaidPeriodAssessmentItem,
)

__all__ = [
    "AccessibilityPreferencesViewModel",
    "ComputedOilField",
    "CopyHelpersViewModel",
    "DashboardKpiCard",
    "DashboardPresenter",
    "DashboardViewModel",
    "HeatingOilWhatIfPresenter",
    "IngestionAllocationProfileOption",
    "IngestionApartmentOption",
    "IngestionContextViewModel",
    "IngestionPresenter",
    "IngestionScopeTargetOption",
    "IngestionScopeType",
    "NavItemViewModel",
    "OCR_QUOTA_WARNING_THRESHOLD",
    "OccupancyStatus",
    "OcrQuotaBadgeViewModel",
    "OcrQuotaState",
    "OilSummaryCard",
    "OilWhatIfApartmentShare",
    "OilWhatIfRequest",
    "OilWhatIfViewModel",
    "PendingActionItem",
    "QuickActionTargetType",
    "RentStatus",
    "SettlementStatus",
    "SpecificBillDueItem",
    "SpecificBillPayerSettlementItem",
    "StatementExpenseBreakdownLine",
    "TenantPortalPresenter",
    "TenantPortalViewModel",
    "TrustBannerViewModel",
    "UIContextPresenter",
    "UIContextViewModel",
    "UnitCardViewModel",
    "UnitOwnerSummaryItem",
    "UnitQuickActionViewModel",
    "UnitRentSummaryViewModel",
    "UnitSortMode",
    "UnitSummaryItem",
    "UnitsListViewModel",
    "UnitsPresenter",
    "UnpaidPeriodAssessmentItem",
    "WorkspaceOption",
    "WorkspaceSwitcherViewModel",
    "resolve_ocr_quota_state",
]
