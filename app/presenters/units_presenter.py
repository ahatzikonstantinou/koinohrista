"""UnitsPresenter — Adaptive Units List & Tenant / Co-Owner Unit Card.

Depends exclusively on repository ports (``IAMRepositoryPort``, ``BuildingRepositoryPort``,
``LedgerRepositoryPort``), ``SiloPolicyEngine``, ``CountryRegistry``, pure domain
engines (``app/engines/``), and Pydantic v2 — zero SQLAlchemy or FastAPI imports.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.domain.building import ApartmentRecord, BuildingRecord, LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.engines import EngineValidationError, quantize_money, resolve_apartment_occupancy
from app.engines.allocation_engine import ApartmentOccupancy
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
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
from app.presenters._units_assessments import is_owner_active_on
from app.presenters._units_loader import (
    BuildingLedgerBundle,
    load_building_ledger_bundle,
    load_visible_leases,
    resolve_unit_ownership_apt_ids,
)
from app.presenters._units_models import (
    OccupancyStatus,
    QuickActionTargetType,
    RentStatus,
    SettlementStatus,
    SpecificBillDueItem,
    SpecificBillPayerSettlementItem,
    StatementExpenseBreakdownLine,
    UnitCardViewModel,
    UnitCapabilitiesViewModel,
    UnitCategoryBreakdownItem,
    UnitOwnerSummaryItem,
    UnitPayerBalanceSummary,
    UnitQuickActionViewModel,
    UnitRentSummaryViewModel,
    UnitRentCycleViewModel,
    UnitsListViewModel,
    UnitSortMode,
    UnitSummaryItem,
    UnpaidPeriodAssessmentItem,
)
from app.presenters._units_settlements import UnitFinancialSnapshot, evaluate_unit_financials
from app.presenters.context import SiloName
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.repositories.rent_interfaces import RentRepositoryPort

_ZERO = Decimal("0.00")
_VALID_SORTS: frozenset[str] = frozenset({"default", "overdue_first", "balance_desc", "name"})
_NON_FINANCIAL_ROLES: frozenset[str] = frozenset({"field_staff", "agent"})

__all__ = [
    "OccupancyStatus",
    "QuickActionTargetType",
    "RentStatus",
    "SettlementStatus",
    "SpecificBillDueItem",
    "SpecificBillPayerSettlementItem",
    "StatementExpenseBreakdownLine",
    "UnitCardViewModel",
    "UnitCapabilitiesViewModel",
    "UnitCategoryBreakdownItem",
    "UnitOwnerSummaryItem",
    "UnitPayerBalanceSummary",
    "UnitQuickActionViewModel",
    "UnitRentSummaryViewModel",
    "UnitRentCycleViewModel",
    "UnitSortMode",
    "UnitSummaryItem",
    "UnitsListViewModel",
    "UnitsPresenter",
    "UnpaidPeriodAssessmentItem",
]


class UnitsPresenter:
    """Pure hexagonal presenter for the Adaptive Units List and Unit Card."""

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
        self._rent_repo = rent_repo
        self._finance_repo = finance_repo

    def present_units_list(
        self,
        actor: ActorContext,
        *,
        building_uuid: str,
        year: int | None = None,
        month: int | None = None,
        sort: UnitSortMode = "default",
        overdue_only: bool = False,
        as_of: datetime | None = None,
    ) -> UnitsListViewModel:
        """Build the Silo-scoped ``UnitsListViewModel`` with Adaptive Density & Smart Quick Actions."""
        if sort not in _VALID_SORTS:
            raise EngineValidationError(
                f"Unsupported sort mode {sort!r}; expected one of {sorted(_VALID_SORTS)}"
            )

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
        ownership_apt_ids = (
            frozenset(a.id for a in scope.visible_apartments if a.id is not None)
            if scope.effective_role == "org_admin"
            else resolve_unit_ownership_apt_ids(
                actor=actor, scope=scope, policy_engine=self._policy_engine, as_of=now
            )
        )

        ui_prefs, user_locale_input = resolve_user_locale_inputs(actor=actor, user=user)
        effective_config = resolve_building_effective_config(
            building=building, user_locale_input=user_locale_input
        )
        density = resolve_screen_density(
            apartment_count=len(scope.visible_apartments),
            ui_prefs=ui_prefs,
            screen="units",
            building_uuid=building.public_uuid,
        )
        currency = effective_config.base_currency
        show_financials = scope.effective_role not in _NON_FINANCIAL_ROLES

        leases_by_apt, all_occ_leases = load_visible_leases(
            building_repo=self._building_repo, scope=scope, org_id=org.id
        )
        occ_map = (
            resolve_apartment_occupancy(scope.visible_apartments, all_occ_leases, target_year, target_month)
            if scope.visible_apartments
            else {}
        )
        occupied_count = sum(1 for item in occ_map.values() if item.is_open)

        items: list[UnitSummaryItem] = []
        if not show_financials:
            route = "/portal/field" if scope.effective_role == "field_staff" else "/portal/agent"
            for apt in scope.visible_apartments:
                assert apt.id is not None
                occ = occ_map[apt.id]
                is_ro = True if scope.effective_role == "agent" else (apt.id not in scope.writable_apartment_ids)
                items.append(
                    UnitSummaryItem(
                        apartment_uuid=apt.public_uuid,
                        apartment_name=apt.name,
                        floor=apt.floor,
                        sqm=apt.sqm,
                        unit_mode=apt.unit_mode,
                        occupancy_status="Α" if occ.is_open else "Κ",
                        is_occupied=occ.is_open,
                        is_first_month=occ.is_first_month,
                        show_financials=False,
                        is_read_only=is_ro,
                        route=route,
                    )
                )
        else:
            bundle = load_building_ledger_bundle(
                building_repo=self._building_repo,
                ledger_repo=self._ledger_repo,
                rent_repo=self._rent_repo,
                org_id=org.id,
                user=user,
                building=building,
                effective_config=effective_config,
                scope=scope,
                apartments=scope.visible_apartments,
                all_apartments=scope.visible_apartments,
                all_leases=all_occ_leases,
                leases_by_apt=leases_by_apt,
                ownership_apt_ids=ownership_apt_ids,
                profiles=(),
                year=target_year,
                month=target_month,
                period_start=period_start,
                period_end=period_end,
                ref_date=ref_date,
                currency=currency,
            )
            owner_ref_date = period_end if period_end < ref_date else ref_date
            for apt in scope.visible_apartments:
                assert apt.id is not None
                has_unit_ownership = apt.id in ownership_apt_ids
                active_owners = [
                    o for o in bundle.owners_by_apt.get(apt.id, ()) if is_owner_active_on(o, owner_ref_date)
                ]
                snap = evaluate_unit_financials(
                    apt=apt,
                    apt_leases=leases_by_apt.get(apt.id, ()),
                    ctx=bundle,
                    has_unit_ownership=has_unit_ownership,
                    ledger_repo=self._ledger_repo,
                    include_breakdown=False,
                )
                items.append(
                    self._build_summary_item(
                        apt=apt,
                        occ=occ_map[apt.id],
                        snap=snap,
                        active_owners=active_owners,
                        bundle=bundle,
                        has_unit_ownership=has_unit_ownership,
                    )
                )

        overdue_units_count = sum(1 for it in items if it.has_overdue)
        if overdue_only:
            items = [it for it in items if it.has_overdue]
        items = self._sort_items(items, sort=sort)

        total_cc = total_sb = total_rent = total_bal = None
        if show_financials:
            total_cc = quantize_money(sum((it.common_charges_balance_due or _ZERO for it in items), _ZERO), decimals=2)
            total_sb = quantize_money(sum((it.specific_bills_balance_due or _ZERO for it in items), _ZERO), decimals=2)
            rent_vals = [it.rent_balance_due for it in items if it.rent_balance_due is not None]
            if rent_vals:
                total_rent = quantize_money(sum(rent_vals, _ZERO), currency=currency)
            total_bal = quantize_money(sum((it.total_balance_due or _ZERO for it in items), _ZERO), currency=currency)

        return UnitsListViewModel(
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
            sort=sort,
            overdue_only=overdue_only,
            apartment_count=len(scope.visible_apartments),
            displayed_count=len(items),
            occupied_apartment_count=occupied_count,
            overdue_units_count=overdue_units_count,
            show_financials=show_financials,
            country_code=effective_config.country_code,
            base_currency=currency,
            reporting_currency=effective_config.reporting_currency,
            visible_silos=self._ordered_silos(scope),
            total_common_charges_due=total_cc,
            total_specific_bills_due=total_sb,
            total_rent_due=total_rent,
            total_balance_due=total_bal,
            items=tuple(items),
        )

    def present_unit_card(
        self,
        actor: ActorContext,
        *,
        apartment_uuid: str,
        year: int | None = None,
        month: int | None = None,
        as_of: datetime | None = None,
    ) -> UnitCardViewModel:
        """Build the detailed Tenant / Co-Owner Unit Card with strict Period vs Specific Bill split."""
        now = normalize_utc_datetime(as_of)
        ref_date = now.date()
        target_year, target_month, period_start, period_end = resolve_period_bounds(
            year=year, month=month, reference_date=ref_date
        )

        org, user = resolve_org_and_user(iam_repo=self._iam_repo, actor=actor)
        assert org.id is not None

        try:
            normalized_apt_uuid = str(uuid.UUID(apartment_uuid.strip()))
        except (ValueError, AttributeError, TypeError) as exc:
            raise SiloAccessDeniedError("Target not found.") from exc

        apt = self._building_repo.get_apartment_by_uuid(normalized_apt_uuid, organization_id=org.id)
        if apt is None or apt.id is None or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")
        building = self._building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
        if building is None or building.id is None or not building.is_active:
            raise SiloAccessDeniedError("Target not found.")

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
        if apt.id not in scope.visible_apartment_ids:
            raise SiloAccessDeniedError("Target not found.")

        has_unit_ownership = scope.effective_role == "org_admin" or (
            apt.id
            in resolve_unit_ownership_apt_ids(
                actor=actor, scope=scope, policy_engine=self._policy_engine, as_of=now, target_apartment=apt
            )
        )
        _, user_locale_input = resolve_user_locale_inputs(actor=actor, user=user)
        effective_config = resolve_building_effective_config(
            building=building, user_locale_input=user_locale_input
        )
        currency = effective_config.base_currency
        show_financials = scope.effective_role not in _NON_FINANCIAL_ROLES

        apt_leases = (
            [ls for ls in scope.accessible_leases if ls.apartment_id == apt.id]
            if scope.effective_role == "tenant"
            else self._building_repo.list_leases_for_apartment(apt.id, organization_id=org.id)
        )
        occ = resolve_apartment_occupancy([apt], apt_leases, target_year, target_month)[apt.id]
        prop_ids = dict(apt.property_identifiers) if (has_unit_ownership or scope.effective_role == "agent") else {}

        base_card_kwargs: dict[str, Any] = {
            "organization_uuid": org.public_uuid,
            "building_uuid": building.public_uuid,
            "building_name": building.name,
            "apartment_uuid": apt.public_uuid,
            "apartment_name": apt.name,
            "floor": apt.floor,
            "sqm": apt.sqm,
            "unit_mode": apt.unit_mode,
            "occupant_count": apt.occupant_count,
            "property_identifiers": prop_ids,
            "active_role": actor.active_role,
            "effective_role": scope.effective_role,
            "is_magic_link": actor.is_magic_link,
            "year": target_year,
            "month": target_month,
            "reference_date": ref_date,
            "occupancy_status": "Α" if occ.is_open else "Κ",
            "is_occupied": occ.is_open,
            "is_first_month": occ.is_first_month,
            "show_financials": show_financials,
            "country_code": effective_config.country_code,
            "base_currency": currency,
            "reporting_currency": effective_config.reporting_currency,
            "billing_model": effective_config.billing_model,
            "visible_silos": self._ordered_silos(scope, has_unit_ownership=has_unit_ownership),
            "is_read_only": self._is_unit_read_only(apt=apt, scope=scope),
        }
        if not show_financials:
            return UnitCardViewModel(**base_card_kwargs)

        all_building_apts = [
            a
            for a in self._building_repo.list_apartments_for_building(building.id, organization_id=org.id, active_only=True)
            if a.id is not None
        ]
        all_building_leases: list[LeaseRecord] = []
        for b_apt in all_building_apts:
            assert b_apt.id is not None
            all_building_leases.extend(self._building_repo.list_leases_for_apartment(b_apt.id, organization_id=org.id))
        profiles = self._building_repo.list_allocation_profiles_for_building(building.id, organization_id=org.id)

        bundle = load_building_ledger_bundle(
            building_repo=self._building_repo,
            ledger_repo=self._ledger_repo,
            rent_repo=self._rent_repo,
            org_id=org.id,
            user=user,
            building=building,
            effective_config=effective_config,
            scope=scope,
            apartments=(apt,),
            all_apartments=all_building_apts,
            all_leases=all_building_leases,
            leases_by_apt={apt.id: apt_leases},
            ownership_apt_ids=frozenset({apt.id}) if has_unit_ownership else frozenset(),
            profiles=profiles,
            year=target_year,
            month=target_month,
            period_start=period_start,
            period_end=period_end,
            ref_date=ref_date,
            currency=currency,
            finance_repo=self._finance_repo,
        )

        owner_ref_date = period_end if period_end < ref_date else ref_date
        active_owners = [o for o in bundle.owners_by_apt.get(apt.id, ()) if is_owner_active_on(o, owner_ref_date)]
        bare_excluded = any(o.ownership_type == "bare_ownership" for o in active_owners)
        actor_is_bare = False
        if user is not None and user.id is not None and has_unit_ownership:
            my_owners = [o for o in active_owners if o.user_id == user.id]
            if my_owners and all(o.ownership_type == "bare_ownership" for o in my_owners):
                actor_is_bare = True

        owner_items = (
            tuple(
                UnitOwnerSummaryItem(
                    unit_owner_uuid=o.public_uuid,
                    owner_name=o.owner_name,
                    ownership_type=o.ownership_type,
                    ownership_share_pct=quantize_money(o.ownership_share_pct, decimals=2),
                    is_operational=(o.ownership_type != "bare_ownership"),
                    valid_from=o.valid_from,
                    valid_to=o.valid_to,
                    preferred_currency=o.preferred_currency,
                    can_manage_payment_profile=(
                        not actor.is_magic_link and not base_card_kwargs["is_read_only"] and o.is_active
                        and (
                            actor.active_role in {"org_admin", "property_manager"}
                            or (actor.active_role in {"unit_owner", "co_owner"} and user is not None
                                and o.user_id == user.id)
                        )
                    ),
                )
                for o in active_owners
            )
            if has_unit_ownership
            else ()
        )

        snap = evaluate_unit_financials(
            apt=apt,
            apt_leases=apt_leases,
            ctx=bundle,
            has_unit_ownership=has_unit_ownership,
            ledger_repo=self._ledger_repo,
            include_breakdown=True,
            can_pay_rent=(
                not base_card_kwargs["is_read_only"] and not actor.is_magic_link
                and (scope.effective_role == "tenant" or (has_unit_ownership and not actor_is_bare))
            ),
        )
        display_payer = self._resolve_display_payer_name(
            occ=occ,
            active_owners=active_owners,
            payers_by_lease=bundle.payers_by_lease,
            my_payer_ids=bundle.my_payer_ids,
            building=building,
            scope=scope,
        )
        return UnitCardViewModel(
            **base_card_kwargs,
            display_payer_name=display_payer,
            actor_is_bare_owner=actor_is_bare,
            bare_ownership_excluded=bare_excluded,
            owners=owner_items,
            rent_summary=snap.rent_summary,
            rent_cycles=snap.rent_summary.cycles if snap.rent_summary is not None else (),
            category_breakdown=self._category_breakdown(snap=snap, currency=currency),
            capabilities=self._capabilities(scope=scope, has_unit_ownership=has_unit_ownership, snap=snap),
            quick_rent_targets=snap.quick_rent_targets,
            payer_balances=snap.payer_balances,
            unpaid_period_assessments=snap.unpaid_assessments,
            settled_period_assessments=snap.settled_assessments,
            specific_bills=snap.specific_bills,
            common_charges_balance_due=snap.common_charges_due,
            specific_bills_balance_due=snap.specific_bills_due,
            rent_balance_due=snap.rent_due,
            total_balance_due=snap.total_balance_due,
            pending_review_amount=snap.pending_review_amount,
            overdue_amount=snap.overdue_amount,
            has_overdue=snap.has_overdue,
            quick_action=snap.quick_action,
        )

    def _build_summary_item(
        self,
        *,
        apt: ApartmentRecord,
        occ: ApartmentOccupancy,
        snap: UnitFinancialSnapshot,
        active_owners: list[UnitOwnerRecord],
        bundle: BuildingLedgerBundle,
        has_unit_ownership: bool,
    ) -> UnitSummaryItem:
        can_expose_lease = bundle.scope.effective_role == "tenant" or has_unit_ownership
        lease_uuid = occ.active_lease.public_uuid if (can_expose_lease and occ.active_lease is not None) else None
        status: SettlementStatus = (
            "paid" if snap.total_balance_due <= _ZERO else ("partially_paid" if snap.any_paid_on_unpaid else "unpaid")
        )
        display_payer = self._resolve_display_payer_name(
            occ=occ,
            active_owners=active_owners,
            payers_by_lease=bundle.payers_by_lease,
            my_payer_ids=bundle.my_payer_ids,
            building=bundle.building,
            scope=bundle.scope,
        )
        route = "/portal/tenant" if bundle.scope.effective_role == "tenant" else f"#units/{apt.public_uuid}"

        return UnitSummaryItem(
            apartment_uuid=apt.public_uuid,
            apartment_name=apt.name,
            floor=apt.floor,
            sqm=apt.sqm,
            unit_mode=apt.unit_mode,
            occupancy_status="Α" if occ.is_open else "Κ",
            is_occupied=occ.is_open,
            is_first_month=occ.is_first_month,
            display_payer_name=display_payer,
            lease_uuid=lease_uuid,
            show_financials=True,
            currency=bundle.currency,
            common_charges_balance_due=snap.common_charges_due,
            specific_bills_balance_due=snap.specific_bills_due,
            rent_balance_due=snap.rent_due,
            total_balance_due=snap.total_balance_due,
            pending_review_amount=snap.pending_review_amount,
            overdue_amount=snap.overdue_amount,
            has_overdue=snap.has_overdue,
            max_days_overdue=snap.max_days_overdue,
            unpaid_assessments_count=len(snap.unpaid_assessments),
            unpaid_specific_bills_count=sum(1 for b in snap.specific_bills if b.balance_due > _ZERO),
            status=status,
            is_read_only=self._is_unit_read_only(apt=apt, scope=bundle.scope),
            quick_action=snap.quick_action,
            category_breakdown=self._category_breakdown(snap=snap, currency=bundle.currency),
            capabilities=self._capabilities(
                scope=bundle.scope, has_unit_ownership=has_unit_ownership, snap=snap
            ),
            route=route,
        )

    @staticmethod
    def _category_breakdown(
        *, snap: UnitFinancialSnapshot, currency: str
    ) -> tuple[UnitCategoryBreakdownItem, ...]:
        common = (*snap.unpaid_assessments, *snap.settled_assessments)
        common_due = sum((item.amount_due for item in common), _ZERO)
        common_paid = sum((item.amount_paid for item in common), _ZERO)
        common_pending = sum((item.pending_review_amount for item in common), _ZERO)
        bills = snap.specific_bills
        bill_due = sum((item.amount_due for item in bills), _ZERO)
        bill_paid = sum((item.amount_paid for item in bills), _ZERO)
        bill_pending = sum((item.pending_review_amount for item in bills), _ZERO)
        rent = snap.rent_summary
        rent_item = UnitCategoryBreakdownItem(
            category="rent",
            amount_due=rent.amount_due if rent else _ZERO,
            amount_paid=rent.amount_paid if rent else _ZERO,
            pending_review_amount=rent.pending_review_amount if rent else _ZERO,
            balance_due=snap.rent_due or _ZERO,
            item_count=len(rent.cycles) if rent else 0,
            can_record_payment=bool(rent and rent.can_record_payment),
            currency=rent.currency if rent else currency,
        )
        return (
            rent_item,
            UnitCategoryBreakdownItem(
                category="common_charges", amount_due=common_due, amount_paid=common_paid,
                pending_review_amount=common_pending, balance_due=snap.common_charges_due,
                item_count=len(common), can_record_payment=any(i.can_record_payment for i in common),
                currency=currency,
            ),
            UnitCategoryBreakdownItem(
                category="specific_bills", amount_due=bill_due, amount_paid=bill_paid,
                pending_review_amount=bill_pending, balance_due=snap.specific_bills_due,
                item_count=len(bills), can_record_payment=any(i.can_record_payment for i in bills),
                currency=currency,
            ),
        )

    @staticmethod
    def _capabilities(
        *, scope: BuildingSiloScope, has_unit_ownership: bool, snap: UnitFinancialSnapshot
    ) -> UnitCapabilitiesViewModel:
        can_record = bool(
            snap.quick_action is not None
            or (snap.rent_summary is not None and snap.rent_summary.can_record_payment)
        )
        return UnitCapabilitiesViewModel(
            can_record_payment=can_record and not scope.is_read_only,
            can_view_lease=snap.rent_summary is not None,
            can_view_ownership=has_unit_ownership,
        )

    @staticmethod
    def _resolve_display_payer_name(
        *,
        occ: ApartmentOccupancy,
        active_owners: list[UnitOwnerRecord],
        payers_by_lease: dict[int, list[LeasePayerRecord]],
        my_payer_ids: frozenset[int],
        building: BuildingRecord,
        scope: BuildingSiloScope,
    ) -> str | None:
        if scope.effective_role in _NON_FINANCIAL_ROLES:
            return None
        if scope.effective_role == "tenant" and occ.active_lease is not None and occ.active_lease.id is not None:
            if my_payer_ids:
                lps = [
                    p.payer_name
                    for p in payers_by_lease.get(occ.active_lease.id, ())
                    if p.is_active and p.id in my_payer_ids
                ]
                if lps:
                    return ", ".join(lps)
            return occ.tenant_name
        if occ.is_open and occ.tenant_name:
            return occ.tenant_name
        op_names = [o.owner_name for o in active_owners if o.ownership_type != "bare_ownership" and o.owner_name]
        if op_names:
            return ", ".join(dict.fromkeys(op_names))
        return building.beneficiary_name

    @staticmethod
    def _is_unit_read_only(*, apt: ApartmentRecord, scope: BuildingSiloScope) -> bool:
        if scope.effective_role in ("agent", "accountant"):
            return True
        if scope.effective_role == "tenant":
            return scope.is_read_only
        if scope.effective_role in ("building_admin", "org_admin", "magic_link"):
            return not scope.building_silo_write
        return apt.id not in scope.writable_apartment_ids

    @staticmethod
    def _ordered_silos(
        scope: BuildingSiloScope, *, has_unit_ownership: bool | None = None
    ) -> tuple[SiloName, ...]:
        silos: list[SiloName] = []
        for s in ("BUILDING_SILO", "OWNERSHIP_SILO", "TENANCY_SILO"):
            if s not in scope.allowed_silos:
                continue
            if has_unit_ownership is False and scope.effective_role == "accountant" and s == "OWNERSHIP_SILO":
                continue
            silos.append(s)  # type: ignore[arg-type]
        return tuple(silos)

    @staticmethod
    def _sort_items(items: list[UnitSummaryItem], *, sort: UnitSortMode) -> list[UnitSummaryItem]:
        if sort == "default":
            return items
        if sort == "name":
            return sorted(items, key=lambda it: (it.apartment_name.casefold(), it.apartment_uuid))
        if sort == "balance_desc":
            return sorted(
                items,
                key=lambda it: (-(it.total_balance_due or _ZERO), it.apartment_name.casefold(), it.apartment_uuid),
            )
        return sorted(
            items,
            key=lambda it: (
                0 if it.has_overdue else 1,
                -(it.overdue_amount or _ZERO),
                -(it.max_days_overdue or 0),
                -(it.total_balance_due or _ZERO),
                it.apartment_name.casefold(),
                it.apartment_uuid,
            ),
        )
