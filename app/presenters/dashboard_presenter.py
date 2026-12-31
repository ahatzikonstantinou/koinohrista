"""DashboardPresenter — Silo-scoped Bento KPIs, Pending Actions & Oil Summary.

Uses repository ports, the Silo policy engine, the shared rent projection, and pure domain engines.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from app.countries import EffectiveConfig
from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines import quantize_money, resolve_apartment_occupancy, resolve_payment_credit
from app.iam.interfaces import ActorContext
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters._dashboard_actions import (
    build_upcoming_reminders,
    evaluate_assessments,
    evaluate_pending_review_payments,
    evaluate_specific_bills,
    filter_visible_assessments,
    filter_visible_specific_bills,
)
from app.presenters._dashboard_kpis import (
    build_oil_summary_card,
    build_rent_kpis,
    compose_dashboard_kpis,
    evaluate_credit_and_advance_totals,
    evaluate_unpaid_provider_bills,
)
from app.presenters._dashboard_lease_reminders import build_lease_reminders
from app.presenters._dashboard_models import (
    ActionSeverity,
    DashboardKpiCard,
    DashboardViewModel,
    KpiTone,
    KpiValueType,
    OilSummaryCard,
    PendingActionItem,
    PendingActionType,
)
from app.presenters._helpers import (
    BuildingSiloScope,
    normalize_utc_datetime,
    resolve_building_effective_config,
    resolve_building_in_org,
    resolve_building_silo_scope,
    resolve_org_and_user,
    resolve_period_bounds,
    resolve_screen_density,
    resolve_user_locale_inputs,
)
from app.presenters.rent_presenter import RentPresenter
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.repositories.rent_interfaces import RentRepositoryPort
from app.schemas.rent import RentWindow

_SEVERITY_RANK: dict[ActionSeverity, int] = {"danger": 0, "warning": 1, "info": 2}
_ACTION_RANK: dict[PendingActionType, int] = {
    "overdue_assessment": 0,
    "pending_review_payment": 1,
    "unpaid_specific_bill": 2,
    "upcoming_reminder": 3,
}

__all__ = [
    "ActionSeverity",
    "DashboardKpiCard",
    "DashboardPresenter",
    "DashboardViewModel",
    "KpiTone",
    "KpiValueType",
    "OilSummaryCard",
    "PendingActionItem",
    "PendingActionType",
]


class DashboardPresenter:
    """Pure hexagonal presenter building Silo-scoped Bento KPIs, pending actions & oil card."""

    def __init__(
        self,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        ledger_repo: LedgerRepositoryPort,
        policy_engine: SiloPolicyEngine,
        rent_repo: RentRepositoryPort,
        finance_repo: FinanceLedgerRepositoryPort | None = None,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._ledger_repo = ledger_repo
        self._policy_engine = policy_engine
        self._rent = RentPresenter(rent_repo, building_repo)
        self._finance_repo = finance_repo

    def present(
        self,
        actor: ActorContext,
        *,
        building_uuid: str,
        year: int | None = None,
        month: int | None = None,
        as_of: datetime | None = None,
    ) -> DashboardViewModel:
        """Assemble the Silo-filtered ``DashboardViewModel`` for ``(building_uuid, year, month)``."""
        now = normalize_utc_datetime(as_of)
        ref_date = now.date()
        target_year, target_month, period_start, period_end = resolve_period_bounds(
            year=year, month=month, reference_date=ref_date
        )

        org, user = resolve_org_and_user(iam_repo=self._iam_repo, actor=actor)
        assert org.id is not None
        building = resolve_building_in_org(
            building_repo=self._building_repo, org_id=org.id, building_uuid=building_uuid
        )
        assert building.id is not None

        scope = resolve_building_silo_scope(
            actor=actor,
            org_id=org.id,
            user=user,
            building=building,
            iam_repo=self._iam_repo,
            building_repo=self._building_repo,
            policy_engine=self._policy_engine,
            as_of=now,
        )

        ui_prefs, user_locale_input = resolve_user_locale_inputs(actor=actor, user=user)
        effective_config = resolve_building_effective_config(
            building=building, user_locale_input=user_locale_input
        )
        density = resolve_screen_density(
            apartment_count=len(scope.visible_apartments),
            ui_prefs=ui_prefs,
            screen="dashboard",
            building_uuid=building.public_uuid,
        )

        occ_leases = self._load_occupancy_leases(scope=scope, org_id=org.id)
        occ_periods = (
            self._building_repo.list_occupancy_periods_for_building(building.id, organization_id=org.id)
            if scope.visible_apartments
            else []
        )
        occupied_count = self._count_occupied_apartments(
            apartments=scope.visible_apartments, occupancy_periods=occ_periods, year=target_year, month=target_month
        )

        has_oil_tank = effective_config.has_oil_tank
        oil_summary = (
            build_oil_summary_card(
                building=building,
                effective_config=effective_config,
                scope=scope,
                balances=self._building_repo.list_oil_tank_balances(building.id, organization_id=org.id),
                purchases=self._building_repo.list_oil_purchases(building.id, organization_id=org.id),
                year=target_year,
                month=target_month,
                period_end=period_end,
            )
            if has_oil_tank and scope.effective_role not in ("field_staff", "agent")
            else None
        )

        if scope.effective_role in ("field_staff", "agent"):
            kpis = self._build_non_financial_kpis(scope=scope, occupied_count=occupied_count)
            pending_actions: tuple[PendingActionItem, ...] = ()
        else:
            kpis, pending_actions = self._build_financial_dashboard(
                org_id=org.id,
                user=user,
                building=building,
                scope=scope,
                occ_leases=occ_leases,
                effective_config=effective_config,
                year=target_year,
                month=target_month,
                period_start=period_start,
                period_end=period_end,
                ref_date=ref_date,
            )

        ordered_silos = tuple(
            silo for silo in ("BUILDING_SILO", "OWNERSHIP_SILO", "TENANCY_SILO") if silo in scope.allowed_silos
        )
        lease_reminders, expiry_reminders = build_lease_reminders(
            actor=actor, org_id=org.id, building=building, building_repo=self._building_repo,
            policy_engine=self._policy_engine, iam_repo=self._iam_repo, now=now,
        )
        return DashboardViewModel(
            organization_uuid=org.public_uuid,
            building_uuid=building.public_uuid,
            building_name=building.name,
            active_role=actor.active_role,
            effective_role=scope.effective_role,
            is_magic_link=actor.is_magic_link,
            year=target_year,
            month=target_month,
            reference_date=ref_date,
            density=density,
            apartment_count=len(scope.visible_apartments),
            occupied_apartment_count=occupied_count,
            country_code=effective_config.country_code,
            base_currency=effective_config.base_currency,
            reporting_currency=effective_config.reporting_currency,
            billing_model=effective_config.billing_model,
            has_oil_tank=has_oil_tank,
            visible_silos=ordered_silos,  # type: ignore[arg-type]
            kpis=kpis,
            pending_actions=pending_actions,
            pending_actions_count=len(pending_actions),
            lease_filing_reminders=lease_reminders,
            lease_expiry_reminders=expiry_reminders,
            oil_summary=oil_summary,
        )

    def _load_occupancy_leases(self, *, scope: BuildingSiloScope, org_id: int) -> tuple[LeaseRecord, ...]:
        if scope.accessible_leases or scope.effective_role == "tenant":
            return scope.accessible_leases
        leases: list[LeaseRecord] = []
        for apt in scope.visible_apartments:
            if apt.id is not None:
                leases.extend(self._building_repo.list_leases_for_apartment(apt.id, organization_id=org_id))
        return tuple(leases)

    @staticmethod
    def _count_occupied_apartments(
        *, apartments: tuple[ApartmentRecord, ...], occupancy_periods: list, year: int, month: int
    ) -> int:
        if not apartments:
            return 0
        occ = resolve_apartment_occupancy(apartments, occupancy_periods, year, month)
        return sum(1 for item in occ.values() if item.is_open)

    @staticmethod
    def _build_non_financial_kpis(
        *, scope: BuildingSiloScope, occupied_count: int
    ) -> tuple[DashboardKpiCard, ...]:
        total_units = Decimal(len(scope.visible_apartments))
        if scope.effective_role == "field_staff":
            return (
                DashboardKpiCard(
                    id="assigned_units",
                    label_key="dashboard.kpi.assigned_units",
                    silo="BUILDING_SILO",
                    value=total_units,
                    value_type="count",
                    is_read_only=scope.is_read_only,
                    route="/portal/field",
                    guide_id="kpi-assigned-units",
                ),
                DashboardKpiCard(
                    id="occupied_units",
                    label_key="dashboard.kpi.occupied_units",
                    silo="BUILDING_SILO",
                    value=Decimal(occupied_count),
                    value_type="count",
                    is_read_only=True,
                    route="/portal/field",
                    guide_id="kpi-occupied-units",
                ),
            )
        vacant_units = Decimal(max(0, len(scope.visible_apartments) - occupied_count))
        return (
            DashboardKpiCard(
                id="delegated_units",
                label_key="dashboard.kpi.delegated_units",
                silo="OWNERSHIP_SILO",
                value=total_units,
                value_type="count",
                is_read_only=True,
                route="/portal/agent",
                guide_id="kpi-delegated-units",
            ),
            DashboardKpiCard(
                id="vacant_units",
                label_key="dashboard.kpi.vacant_units",
                silo="OWNERSHIP_SILO",
                value=vacant_units,
                value_type="count",
                tone="warning" if vacant_units > 0 else "success",
                is_read_only=True,
                route="/portal/agent",
                guide_id="kpi-vacant-units",
            ),
        )

    def _build_financial_dashboard(
        self,
        *,
        org_id: int,
        user: IamUserRecord | None,
        building: BuildingRecord,
        scope: BuildingSiloScope,
        occ_leases: tuple[LeaseRecord, ...],
        effective_config: EffectiveConfig,
        year: int,
        month: int,
        period_start: date,
        period_end: date,
        ref_date: date,
    ) -> tuple[tuple[DashboardKpiCard, ...], tuple[PendingActionItem, ...]]:
        assert building.id is not None
        currency = effective_config.base_currency
        apt_by_id = {apt.id: apt for apt in scope.visible_apartments if apt.id is not None}
        leases_by_id = {ls.id: ls for ls in occ_leases if ls.id is not None}

        owners_by_apt: dict[int, list[UnitOwnerRecord]] = {}
        owners_by_id: dict[int, UnitOwnerRecord] = {}
        for apt_id in apt_by_id:
            apt_owners = self._building_repo.list_unit_owners_for_apartment(
                apt_id, organization_id=org_id, active_only=False
            )
            owners_by_apt[apt_id] = apt_owners
            for own in apt_owners:
                if own.id is not None:
                    owners_by_id[own.id] = own

        payers_by_lease: dict[int, list[LeasePayerRecord]] = {}
        payers_by_id: dict[int, LeasePayerRecord] = {}
        for ls in occ_leases:
            if ls.id is not None:
                lps = self._building_repo.list_lease_payers(ls.id, organization_id=org_id, active_only=False)
                payers_by_lease[ls.id] = lps
                for lp in lps:
                    if lp.id is not None:
                        payers_by_id[lp.id] = lp

        my_payer_ids = frozenset(
            lp.id
            for lp in payers_by_id.values()
            if lp.id is not None and user is not None and user.id is not None and lp.user_id == user.id
        )

        statements = [
            s
            for s in self._ledger_repo.list_statements_for_building(building.id, organization_id=org_id)
            if s.status != "void" and (s.year, s.month) <= (year, month)
        ]
        stmt_by_id = {s.id: s for s in statements if s.id is not None}

        all_assessments: list[CommonChargeAssessmentRecord] = []
        for stmt in statements:
            if stmt.id is not None:
                all_assessments.extend(
                    self._ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org_id)
                )

        all_bills = self._ledger_repo.list_expense_bills(building.id, organization_id=org_id)
        bill_by_id = {b.id: b for b in all_bills if b.id is not None}
        all_payments = self._ledger_repo.list_payments(building.id, organization_id=org_id)
        payment_by_id = {p.id: p for p in all_payments if p.id is not None}
        rent_kpis, base_rent_due = self._build_rent_kpis(
            org_id=org_id, scope=scope, currency=currency,
            period_start=period_start, period_end=period_end, ref_date=ref_date,
            payers_by_id=payers_by_id, my_payer_ids=my_payer_ids, all_payments=all_payments,
        )

        allocs_by_payment: dict[int, list[PaymentAllocationRecord]] = defaultdict(list)
        all_allocations: list[PaymentAllocationRecord] = []
        for pmt in all_payments:
            if pmt.id is not None:
                pmt_allocs = self._ledger_repo.list_allocations_for_payment(pmt.id, organization_id=org_id)
                allocs_by_payment[pmt.id] = pmt_allocs
                all_allocations.extend(pmt_allocs)

        verified_allocs_by_assessment: dict[int, Decimal] = defaultdict(Decimal)
        for alloc in all_allocations:
            if alloc.target_type != "common_charge_assessment" or alloc.common_charge_assessment_id is None:
                continue
            pmt = payment_by_id.get(alloc.payment_id)
            if pmt is not None and resolve_payment_credit(pmt).is_verified:
                verified_allocs_by_assessment[alloc.common_charge_assessment_id] += quantize_money(
                    alloc.allocated_amount, decimals=2
                )

        visible_assessments = filter_visible_assessments(
            assessments=all_assessments, scope=scope, my_payer_ids=my_payer_ids
        )
        unpaid_cc_total, unpaid_cc_count, overdue_actions = evaluate_assessments(
            assessments=visible_assessments,
            stmt_by_id=stmt_by_id,
            verified_allocs_by_assessment=verified_allocs_by_assessment,
            apt_by_id=apt_by_id,
            leases_by_id=leases_by_id,
            payers_by_id=payers_by_id,
            owners_by_id=owners_by_id,
            scope=scope,
            currency=currency,
            ref_date=ref_date,
        )

        visible_specific_bills = filter_visible_specific_bills(
            all_bills=all_bills, scope=scope, year=year, month=month
        )
        unpaid_spec_total, unpaid_spec_count, spec_actions = evaluate_specific_bills(
            bills=visible_specific_bills,
            apt_by_id=apt_by_id,
            leases_by_id=leases_by_id,
            owners_by_apt=owners_by_apt,
            payers_by_lease=payers_by_lease,
            all_payments=all_payments,
            all_allocations=all_allocations,
            my_payer_ids=my_payer_ids,
            scope=scope,
            ledger_repo=self._ledger_repo,
            currency=currency,
            ref_date=ref_date,
        )

        reminder_actions = build_upcoming_reminders(
            all_bills=all_bills,
            apt_by_id=apt_by_id,
            scope=scope,
            currency=currency,
            year=year,
            month=month,
            ref_date=ref_date,
        )

        pending_pmt_total, pending_pmt_count, pending_pmt_actions = evaluate_pending_review_payments(
            all_payments=all_payments,
            allocs_by_payment=allocs_by_payment,
            bill_by_id=bill_by_id,
            apt_by_id=apt_by_id,
            leases_by_id=leases_by_id,
            payers_by_id=payers_by_id,
            owners_by_id=owners_by_id,
            scope=scope,
            currency=currency,
        )

        bill_ids = [b.id for b in all_bills if b.id is not None]
        provider_payments = (
            self._ledger_repo.list_provider_payments(
                organization_id=org_id, building_id=building.id, expense_bill_ids=bill_ids
            )
            if bill_ids
            else []
        )
        unpaid_provider_total, unpaid_provider_count = evaluate_unpaid_provider_bills(
            all_bills=all_bills,
            provider_payments=provider_payments,
            scope=scope,
            year=year,
            month=month,
            currency=currency,
        )
        free_credit_total, earmarked_advance_total, earmarked_advance_count = (
            evaluate_credit_and_advance_totals(
                finance_repo=self._finance_repo,
                org_id=org_id,
                building_id=building.id,
                scope=scope,
                my_payer_ids=my_payer_ids,
                payment_by_id=payment_by_id,
                currency=currency,
            )
        )

        kpis = compose_dashboard_kpis(
            scope=scope,
            currency=currency,
            year=year,
            month=month,
            all_bills=all_bills,
            stmt_by_id=stmt_by_id,
            rent_kpis=rent_kpis,
            base_rent_due=base_rent_due,
            unpaid_cc_total=unpaid_cc_total,
            unpaid_cc_count=unpaid_cc_count,
            unpaid_spec_total=unpaid_spec_total,
            unpaid_spec_count=unpaid_spec_count,
            pending_pmt_total=pending_pmt_total,
            pending_pmt_count=pending_pmt_count,
            unpaid_provider_total=unpaid_provider_total,
            unpaid_provider_count=unpaid_provider_count,
            free_credit_total=free_credit_total,
            earmarked_advance_total=earmarked_advance_total,
            earmarked_advance_count=earmarked_advance_count,
        )

        all_actions = [*overdue_actions, *pending_pmt_actions, *spec_actions, *reminder_actions]
        all_actions.sort(
            key=lambda item: (
                _SEVERITY_RANK[item.severity],
                _ACTION_RANK[item.action_type],
                -(item.days_overdue or 0),
                item.due_date or date.max,
                item.id,
            )
        )
        return kpis, tuple(all_actions)

    def _build_rent_kpis(
        self,
        *,
        org_id: int,
        scope: BuildingSiloScope,
        currency: str,
        period_start: date,
        period_end: date,
        ref_date: date,
        payers_by_id: dict[int, LeasePayerRecord],
        my_payer_ids: frozenset[int],
        all_payments: list[PaymentRecord],
    ) -> tuple[tuple[DashboardKpiCard, ...], Decimal]:
        is_tenant = "TENANCY_SILO" in scope.allowed_silos and "BUILDING_SILO" not in scope.allowed_silos and "OWNERSHIP_SILO" not in scope.allowed_silos
        if not is_tenant and "OWNERSHIP_SILO" not in scope.allowed_silos:
            return (), Decimal(0)

        lease_ids = {lease.id for lease in scope.accessible_leases if lease.id is not None}
        visible_payers = {
            pid: payer for pid, payer in payers_by_id.items()
            if payer.lease_id in lease_ids and (not is_tenant or pid in my_payer_ids)
        }
        charges, _, totals = self._rent.project(
            organization_id=org_id, lease_ids=sorted(lease_ids), payers=visible_payers,
            as_of=ref_date, can_pay=False,
            window=RentWindow(window_start=period_start, window_end=period_end + timedelta(days=1)),
        )
        cash: dict[str, Decimal] = defaultdict(Decimal)
        for payment in all_payments:
            if (
                payment.payment_domain == "rent"
                and payment.verification_status == "verified"
                and payment.lease_id in lease_ids
                and period_start <= payment.payment_date <= period_end
                and (not is_tenant or payment.lease_payer_id in visible_payers)
            ):
                amount = payment.amount_original if payment.amount_original is not None else payment.amount_base
                cash[payment.currency_original] += quantize_money(amount, currency=payment.currency_original)
        return build_rent_kpis(scope=scope, currency=currency, charges=charges, totals=totals, cash=cash)
