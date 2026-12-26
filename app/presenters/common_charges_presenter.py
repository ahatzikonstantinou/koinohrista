"""CommonChargesPresenter — Silo-scoped Monthly Common-Charges ViewModel.

Projects live & persisted ``MonthlyActualStatement`` + ``PeriodAssessments`` (30%/70% closed-unit
split, Α/Κ occupancy, heating, reserve fund, previous balances, owner vs tenant responsibility,
single period settlement status, adjustment delta preview & PDF URLs).
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.domain.building import ApartmentRecord, LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.ledger import CommonChargeAssessmentRecord, CommonChargeStatementRecord
from app.engines._common import EngineValidationError, currency_minor_units, quantize_money, zero_if_dust
from app.engines.allocation_engine import resolve_apartment_occupancy
from app.engines.billing_cycle_engine import MonthlyActualStatementResult, build_monthly_actual_statement
from app.engines.split_ledger_engine import build_period_assessments
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters._helpers import (
    normalize_utc_datetime,
    resolve_building_effective_config,
    resolve_building_in_org,
    resolve_building_silo_scope,
    resolve_org_and_user,
    resolve_period_bounds,
    resolve_user_locale_inputs,
)
from app.presenters._units_assessments import derive_settlement_status
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort

_ZERO = Decimal("0.00")
_BLOCKED_ROLES: frozenset[str] = frozenset({"tenant", "co_tenant", "magic_link", "field_staff", "agent"})
_READ_ONLY_ROLES: frozenset[str] = frozenset(
    {"unit_owner", "co_owner", "property_manager", "accountant", "emergency_delegate"}
)

__all__ = [
    "AdjustmentPreviewItem",
    "CommonChargeApartmentRow",
    "CommonChargeAssessmentItem",
    "CommonChargeBillLine",
    "CommonChargesPresenter",
    "CommonChargesViewModel",
]


class CommonChargeBillLine(BaseModel):
    """Single issued ``common_charges`` expense bill included in the monthly sheet."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bill_uuid: str
    title: str
    allocation_profile_uuid: str | None = None
    allocation_profile_name: str | None = None
    display_group: Literal["general", "heating"]
    collection_mode: Literal["common_charges"] = "common_charges"
    origin_type: str = "manual"
    status: str = "issued"
    payer_responsibility: str
    allocation_method: str
    amount_base: Decimal
    currency: str = "EUR"
    bill_date: date | None = None
    is_adjustment_debit: bool = False


class CommonChargeAssessmentItem(BaseModel):
    """Per-payer consolidated period assessment (single period settlement status)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    assessment_uuid: str | None = None
    apartment_uuid: str
    apartment_name: str
    payer_responsibility: Literal["tenant", "owner"]
    payer_name: str | None = None
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    amount_due: Decimal
    amount_paid: Decimal = _ZERO
    balance: Decimal
    previous_balance: Decimal = _ZERO
    status: Literal["unpaid", "partially_paid", "paid"] = "unpaid"
    notice_pdf_url: str | None = None


class CommonChargeApartmentRow(BaseModel):
    """Apartment-level breakdown row (Α/Κ, 30%/70%, heating, reserve fund, owner vs tenant)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str
    apartment_name: str
    display_name: str
    occupancy_code: Literal["Α", "Κ"]
    is_closed_owner_30pct: bool = False
    general_tenant_charge: Decimal = _ZERO
    heating_tenant_charge: Decimal = _ZERO
    total_tenant_charge: Decimal = _ZERO
    general_owner_charge: Decimal = _ZERO
    heating_owner_charge: Decimal = _ZERO
    total_owner_charge: Decimal = _ZERO
    reserve_fund_charge: Decimal = _ZERO
    total_charge: Decimal = _ZERO
    previous_balance: Decimal = _ZERO
    amount_paid: Decimal = _ZERO
    balance: Decimal = _ZERO
    settlement_status: Literal["unpaid", "partially_paid", "paid"] = "unpaid"
    lease_uuid: str | None = None
    notice_pdf_url: str | None = None


class AdjustmentPreviewItem(BaseModel):
    """Preview of a delta to be transferred from an issued/paid period to the open month."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str
    apartment_name: str
    payer_responsibility: Literal["tenant", "owner"]
    old_amount: Decimal
    new_amount: Decimal
    delta: Decimal
    transfer_kind: Literal["debit_expense", "credit_payment"]


class CommonChargesViewModel(BaseModel):
    """Top-level Silo-scoped Common Charges ViewModel for a building period."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    building_uuid: str
    building_name: str
    active_role: str
    effective_role: str
    billing_year: int
    billing_month: int
    statement_uuid: str | None = None
    statement_status: str = "preview"
    is_persisted: bool = False
    issued_at: datetime | None = None
    due_date: date | None = None
    base_currency: str = "EUR"
    can_write: bool = False
    total_amount: Decimal = _ZERO
    total_tenant_charge: Decimal = _ZERO
    total_owner_charge: Decimal = _ZERO
    total_paid: Decimal = _ZERO
    total_balance: Decimal = _ZERO
    has_adjustment_deltas: bool = False
    utilities_table_pdf_url: str
    bill_lines: tuple[CommonChargeBillLine, ...] = ()
    apartments: tuple[CommonChargeApartmentRow, ...] = ()
    assessments: tuple[CommonChargeAssessmentItem, ...] = ()
    adjustment_preview: tuple[AdjustmentPreviewItem, ...] = ()


class CommonChargesPresenter:
    """Pure hexagonal presenter assembling the Silo-scoped Common Charges ViewModel."""

    def __init__(
        self,
        *,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        ledger_repo: LedgerRepositoryPort,
        policy_engine: SiloPolicyEngine,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._ledger_repo = ledger_repo
        self._policy_engine = policy_engine

    def _compute_previous_balances(
        self,
        *,
        org_id: int,
        building_id: int,
        target_year: int,
        target_month: int,
        visible_apt_ids: frozenset[int],
    ) -> dict[int, Decimal]:
        prev_by_apt: dict[int, Decimal] = {}
        for st in self._ledger_repo.list_statements_for_building(building_id, organization_id=org_id):
            if st.id is None or (st.year, st.month) >= (target_year, target_month) or st.status == "void":
                continue
            for assess in self._ledger_repo.list_assessments_for_statement(st.id, organization_id=org_id):
                if assess.apartment_id not in visible_apt_ids:
                    continue
                rem = quantize_money(assess.amount_due - assess.amount_paid, decimals=2)
                if rem > _ZERO:
                    prev_by_apt[assess.apartment_id] = quantize_money(
                        prev_by_apt.get(assess.apartment_id, _ZERO) + rem, decimals=2
                    )
        return prev_by_apt

    def _resolve_payer_name(
        self,
        assess: CommonChargeAssessmentRecord,
        leases_by_id: dict[int, LeaseRecord],
        payers_by_id: dict[int, LeasePayerRecord],
        owners_by_id: dict[int, UnitOwnerRecord],
    ) -> str | None:
        if assess.lease_payer_id is not None and assess.lease_payer_id in payers_by_id:
            return payers_by_id[assess.lease_payer_id].payer_name
        if assess.unit_owner_id is not None and assess.unit_owner_id in owners_by_id:
            return owners_by_id[assess.unit_owner_id].owner_name
        if assess.lease_id is not None and assess.lease_id in leases_by_id:
            return leases_by_id[assess.lease_id].tenant_name
        return None

    def _build_adjustment_preview(
        self,
        *,
        persisted_assessments: list[CommonChargeAssessmentRecord],
        live_assessments: list[CommonChargeAssessmentRecord],
        apt_by_id: dict[int, ApartmentRecord],
    ) -> tuple[AdjustmentPreviewItem, ...]:
        old_totals: dict[tuple[int, str], Decimal] = {}
        new_totals: dict[tuple[int, str], Decimal] = {}
        for a in persisted_assessments:
            key = (a.apartment_id, a.payer_responsibility)
            old_totals[key] = quantize_money(old_totals.get(key, _ZERO) + a.amount_due, decimals=2)
        for a in live_assessments:
            key = (a.apartment_id, a.payer_responsibility)
            new_totals[key] = quantize_money(new_totals.get(key, _ZERO) + a.amount_due, decimals=2)

        preview: list[AdjustmentPreviewItem] = []
        all_keys = sorted(set(old_totals) | set(new_totals))
        for apt_id, resp in all_keys:
            apt = apt_by_id.get(apt_id)
            if apt is None:
                continue
            old_amt = old_totals.get((apt_id, resp), _ZERO)
            new_amt = new_totals.get((apt_id, resp), _ZERO)
            delta = zero_if_dust(quantize_money(new_amt - old_amt, decimals=2))
            if delta == _ZERO:
                continue
            resp_lit: Literal["tenant", "owner"] = "owner" if resp == "owner" else "tenant"
            preview.append(
                AdjustmentPreviewItem(
                    apartment_uuid=apt.public_uuid,
                    apartment_name=apt.name,
                    payer_responsibility=resp_lit,
                    old_amount=old_amt,
                    new_amount=new_amt,
                    delta=delta,
                    transfer_kind="debit_expense" if delta > _ZERO else "credit_payment",
                )
            )
        return tuple(preview)

    def present(
        self,
        actor: ActorContext,
        *,
        building_uuid: str,
        year: int | None = None,
        month: int | None = None,
        as_of: datetime | None = None,
    ) -> CommonChargesViewModel:
        """Assemble the Silo-scoped ``CommonChargesViewModel`` for ``building_uuid``."""
        now = normalize_utc_datetime(as_of)
        ref_date = now.date()
        normalized_role = actor.active_role.strip().lower()
        if actor.is_magic_link or normalized_role in _BLOCKED_ROLES:
            raise SiloAccessDeniedError("Target not found.")

        target_year, target_month, period_start, _ = resolve_period_bounds(
            year=year, month=month, reference_date=ref_date
        )
        org, user = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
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
        _, user_locale = resolve_user_locale_inputs(actor=actor, user=user)
        eff_cfg = resolve_building_effective_config(building=building, user_locale_input=user_locale)
        can_write = (
            (not scope.is_read_only)
            and scope.building_silo_write
            and normalized_role not in _READ_ONLY_ROLES
            and scope.effective_role in {"org_admin", "building_admin"}
        )

        all_apts = [
            a
            for a in self._building_repo.list_apartments_for_building(
                building.id, organization_id=org.id, active_only=True
            )
            if a.id is not None
        ]
        apt_by_id = {a.id: a for a in all_apts if a.id is not None}
        profiles = self._building_repo.list_allocation_profiles_for_building(building.id, organization_id=org.id)
        prof_by_id = {p.id: p for p in profiles if p.id is not None}
        all_leases: list[LeaseRecord] = []
        all_owners: list[UnitOwnerRecord] = []
        all_payers: list[LeasePayerRecord] = []
        for apt in all_apts:
            assert apt.id is not None
            all_owners.extend(self._building_repo.list_unit_owners_for_apartment(apt.id, organization_id=org.id, on_date=period_start))
            for lease in self._building_repo.list_leases_for_apartment(apt.id, organization_id=org.id):
                all_leases.append(lease)
                if lease.id is not None:
                    all_payers.extend(self._building_repo.list_lease_payers(lease.id, organization_id=org.id, active_only=False))

        leases_by_id = {ls.id: ls for ls in all_leases if ls.id is not None}
        payers_by_id = {p.id: p for p in all_payers if p.id is not None}
        owners_by_id = {o.id: o for o in all_owners if o.id is not None}

        persisted_stmt = self._ledger_repo.get_statement_by_period(
            building.id, target_year, target_month, organization_id=org.id
        )
        period_bills = [
            b
            for b in self._ledger_repo.list_expense_bills(
                building.id,
                billing_year=target_year,
                billing_month=target_month,
                collection_mode="common_charges",
                organization_id=org.id,
            )
            if (
                b.status == "issued"
                and b.silo == "building"
                and b.beneficiary_type == "building"
                and b.verification_status != "rejected"
            )
        ]

        stmt_res: MonthlyActualStatementResult | None = None
        if period_bills and all_apts and eff_cfg.billing_model == "monthly_actual":
            valid_statuses = {"draft", "issued", "partially_paid", "paid", "void"}
            st_status = persisted_stmt.status if persisted_stmt and persisted_stmt.status in valid_statuses else "draft"
            try:
                stmt_res = build_monthly_actual_statement(
                    building=building,
                    apartments=all_apts,
                    leases=all_leases,
                    bills=period_bills,
                    year=target_year,
                    month=target_month,
                    profiles=profiles,
                    country_config=eff_cfg,
                    due_date=persisted_stmt.due_date if persisted_stmt else None,
                    statement_status=st_status,
                    reference_date=None,
                )
            except EngineValidationError:
                stmt_res = None

        live_assessments: list[CommonChargeAssessmentRecord] = []
        if stmt_res is not None:
            try:
                live_assessments = list(
                    build_period_assessments(
                        stmt_res,
                        all_owners,
                        all_payers,
                        statement_id=persisted_stmt.id if persisted_stmt and persisted_stmt.id else 0,
                        on_date=period_start,
                    ).assessments
                )
            except EngineValidationError:
                live_assessments = []

        persisted_assessments: list[CommonChargeAssessmentRecord] = (
            self._ledger_repo.list_assessments_for_statement(persisted_stmt.id, organization_id=org.id)
            if persisted_stmt is not None and persisted_stmt.id is not None
            else []
        )
        effective_assessments = persisted_assessments if persisted_assessments else live_assessments

        prev_by_apt = self._compute_previous_balances(
            org_id=org.id,
            building_id=building.id,
            target_year=target_year,
            target_month=target_month,
            visible_apt_ids=scope.visible_apartment_ids,
        )

        # Build bill lines
        base_decimals = currency_minor_units(eff_cfg.base_currency)
        bill_lines = tuple(
            CommonChargeBillLine(
                bill_uuid=ln.bill.public_uuid,
                title=ln.bill.title,
                allocation_profile_uuid=(
                    prof_by_id[ln.bill.allocation_profile_id].public_uuid
                    if ln.bill.allocation_profile_id is not None and ln.bill.allocation_profile_id in prof_by_id
                    else None
                ),
                allocation_profile_name=(
                    prof_by_id[ln.bill.allocation_profile_id].name
                    if ln.bill.allocation_profile_id is not None and ln.bill.allocation_profile_id in prof_by_id
                    else None
                ),
                display_group=ln.display_group,
                collection_mode="common_charges",
                origin_type=ln.bill.origin_type,
                status=ln.bill.status,
                payer_responsibility=ln.bill.payer_responsibility,
                allocation_method=ln.allocation.allocation_method,
                amount_base=quantize_money(ln.bill.amount_base, decimals=currency_minor_units(ln.bill.base_currency or eff_cfg.base_currency)),
                currency=ln.bill.base_currency or eff_cfg.base_currency,
                bill_date=ln.bill.bill_date,
                is_adjustment_debit=ln.bill.origin_type == "correction",
            )
            for ln in (stmt_res.bill_lines if stmt_res is not None else ())
        )

        # Map assessments by apartment (Silo-filtered)
        assess_items: list[CommonChargeAssessmentItem] = []
        paid_by_apt: dict[int, Decimal] = {}
        due_by_apt: dict[int, Decimal] = {}
        lease_by_apt: dict[int, LeaseRecord] = {}
        occ_by_apt = resolve_apartment_occupancy(all_apts, all_leases, target_year, target_month)
        for apt in scope.visible_apartments:
            if apt.id is None:
                continue
            occ = occ_by_apt[apt.id]
            if occ.active_lease is not None:
                lease_by_apt[apt.id] = occ.active_lease

        for assess in effective_assessments:
            if assess.apartment_id not in scope.visible_apartment_ids:
                continue
            apt = apt_by_id.get(assess.apartment_id)
            if apt is None:
                continue
            amt_due = quantize_money(assess.amount_due, decimals=2)
            amt_paid = quantize_money(assess.amount_paid, decimals=2)
            bal = max(_ZERO, quantize_money(amt_due - amt_paid, decimals=2))
            due_by_apt[assess.apartment_id] = quantize_money(due_by_apt.get(assess.apartment_id, _ZERO) + amt_due, decimals=2)
            paid_by_apt[assess.apartment_id] = quantize_money(paid_by_apt.get(assess.apartment_id, _ZERO) + amt_paid, decimals=2)

            lease_rec = leases_by_id.get(assess.lease_id) if assess.lease_id is not None else None
            lp_rec = payers_by_id.get(assess.lease_payer_id) if assess.lease_payer_id is not None else None
            owner_rec = owners_by_id.get(assess.unit_owner_id) if assess.unit_owner_id is not None else None
            lease_uuid = lease_rec.public_uuid if lease_rec is not None else None
            resp_lit: Literal["tenant", "owner"] = "owner" if assess.payer_responsibility == "owner" else "tenant"

            assess_items.append(
                CommonChargeAssessmentItem(
                    assessment_uuid=assess.public_uuid if persisted_assessments else None,
                    apartment_uuid=apt.public_uuid,
                    apartment_name=apt.name,
                    payer_responsibility=resp_lit,
                    payer_name=self._resolve_payer_name(assess, leases_by_id, payers_by_id, owners_by_id),
                    lease_uuid=lease_uuid,
                    lease_payer_uuid=lp_rec.public_uuid if lp_rec is not None else None,
                    unit_owner_uuid=owner_rec.public_uuid if owner_rec is not None else None,
                    amount_due=amt_due,
                    amount_paid=amt_paid,
                    balance=bal,
                    previous_balance=prev_by_apt.get(assess.apartment_id, _ZERO),
                    status=derive_settlement_status(amt_due, amt_paid, bal),
                    notice_pdf_url=(
                        f"/api/v2/leases/{lease_uuid}/pdf/notice?year={target_year}&month={target_month}"
                        if lease_uuid is not None
                        else None
                    ),
                )
            )

        apt_stmt_by_id = stmt_res.by_apartment() if stmt_res is not None else {}
        apt_rows: list[CommonChargeApartmentRow] = []
        for apt in scope.visible_apartments:
            if apt.id is None:
                continue
            apt_stmt = apt_stmt_by_id.get(apt.id)
            occ = apt_stmt.occupancy if apt_stmt is not None else occ_by_apt[apt.id]
            occ_code: Literal["Α", "Κ"] = "Α" if occ.status == "Α" else "Κ"
            reserve_amt = _ZERO
            if apt_stmt is not None:
                reserve_amt = quantize_money(
                    sum((ln.total_charge for ln in apt_stmt.visible_lines if ln.bill.origin_type == "reserve_fund"), _ZERO),
                    decimals=base_decimals,
                )
            total_due = due_by_apt.get(apt.id, apt_stmt.total_charge if apt_stmt is not None else _ZERO)
            total_paid = paid_by_apt.get(apt.id, _ZERO)
            bal = max(_ZERO, quantize_money(total_due - total_paid, decimals=2))
            active_lease = lease_by_apt.get(apt.id)
            lease_uuid = active_lease.public_uuid if active_lease is not None else None

            apt_rows.append(
                CommonChargeApartmentRow(
                    apartment_uuid=apt.public_uuid,
                    apartment_name=apt.name,
                    display_name=apt_stmt.display_name if apt_stmt is not None else (active_lease.tenant_name if active_lease else apt.name),
                    occupancy_code=occ_code,
                    is_closed_owner_30pct=(occ_code == "Κ"),
                    general_tenant_charge=apt_stmt.general_tenant_charge if apt_stmt is not None else _ZERO,
                    heating_tenant_charge=apt_stmt.heating_tenant_charge if apt_stmt is not None else _ZERO,
                    total_tenant_charge=apt_stmt.total_tenant_charge if apt_stmt is not None else _ZERO,
                    general_owner_charge=apt_stmt.general_owner_charge if apt_stmt is not None else _ZERO,
                    heating_owner_charge=apt_stmt.heating_owner_charge if apt_stmt is not None else _ZERO,
                    total_owner_charge=apt_stmt.total_owner_charge if apt_stmt is not None else _ZERO,
                    reserve_fund_charge=reserve_amt,
                    total_charge=total_due,
                    previous_balance=prev_by_apt.get(apt.id, _ZERO),
                    amount_paid=total_paid,
                    balance=bal,
                    settlement_status=derive_settlement_status(total_due, total_paid, bal),
                    lease_uuid=lease_uuid,
                    notice_pdf_url=(
                        f"/api/v2/leases/{lease_uuid}/pdf/notice?year={target_year}&month={target_month}"
                        if lease_uuid is not None
                        else None
                    ),
                )
            )

        adj_preview: tuple[AdjustmentPreviewItem, ...] = ()
        if (
            persisted_stmt is not None
            and persisted_stmt.status in ("issued", "partially_paid", "paid")
            and live_assessments
        ):
            raw_preview = self._build_adjustment_preview(
                persisted_assessments=persisted_assessments,
                live_assessments=live_assessments,
                apt_by_id=apt_by_id,
            )
            visible_uuids = {a.public_uuid for a in scope.visible_apartments}
            adj_preview = tuple(p for p in raw_preview if p.apartment_uuid in visible_uuids)

        tot_amt = quantize_money(sum((r.total_charge for r in apt_rows), _ZERO), decimals=2)
        tot_tenant = quantize_money(sum((r.total_tenant_charge for r in apt_rows), _ZERO), decimals=2)
        tot_owner = quantize_money(sum((r.total_owner_charge for r in apt_rows), _ZERO), decimals=2)
        tot_paid = quantize_money(sum((r.amount_paid for r in apt_rows), _ZERO), decimals=2)
        tot_bal = quantize_money(sum((r.balance for r in apt_rows), _ZERO), decimals=2)

        return CommonChargesViewModel(
            organization_uuid=org.public_uuid,
            building_uuid=building.public_uuid,
            building_name=building.name,
            active_role=normalized_role,
            effective_role=scope.effective_role,
            billing_year=target_year,
            billing_month=target_month,
            statement_uuid=persisted_stmt.public_uuid if persisted_stmt is not None else None,
            statement_status=persisted_stmt.status if persisted_stmt is not None else "preview",
            is_persisted=persisted_stmt is not None,
            issued_at=persisted_stmt.issued_at if persisted_stmt is not None else None,
            due_date=persisted_stmt.due_date if persisted_stmt is not None else None,
            base_currency=eff_cfg.base_currency,
            can_write=can_write,
            total_amount=tot_amt,
            total_tenant_charge=tot_tenant,
            total_owner_charge=tot_owner,
            total_paid=tot_paid,
            total_balance=tot_bal,
            has_adjustment_deltas=bool(adj_preview),
            utilities_table_pdf_url=f"/api/v2/buildings/{building.public_uuid}/pdf/utilities-table?year={target_year}&month={target_month}",
            bill_lines=bill_lines,
            apartments=tuple(apt_rows),
            assessments=tuple(assess_items),
            adjustment_preview=adj_preview,
        )
