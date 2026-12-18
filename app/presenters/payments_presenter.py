"""PaymentsPresenter — Silo-scoped Payments & Allocations History ViewModel.

Depends exclusively on repository ports (``IAMRepositoryPort``, ``BuildingRepositoryPort``,
``LedgerRepositoryPort``), ``SiloPolicyEngine``, ``CountryRegistry``, and Pydantic v2 —
zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.domain.building import LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.ledger import ExpenseBillRecord, PaymentAllocationRecord, PaymentRecord
from app.engines._common import EngineValidationError, quantize_money
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.presenters._helpers import (
    normalize_utc_datetime,
    resolve_building_effective_config,
    resolve_building_in_org,
    resolve_org_and_user,
    resolve_period_bounds,
    resolve_user_locale_inputs,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort

_ZERO = Decimal("0.00")
_BLOCKED_ROLES: frozenset[str] = frozenset({"tenant", "co_tenant", "magic_link", "field_staff", "agent"})
_OWNERSHIP_FOCUSED_ROLES: frozenset[str] = frozenset({"unit_owner", "co_owner", "property_manager"})
_READ_ONLY_ROLES: frozenset[str] = frozenset({"accountant"})
_VALID_VERIFICATION_STATUSES: frozenset[str] = frozenset({"verified", "pending_review", "rejected"})

__all__ = [
    "PaymentAllocationItemViewModel",
    "PaymentApartmentOption",
    "PaymentItemViewModel",
    "PaymentPayerOption",
    "PaymentsPresenter",
    "PaymentsViewModel",
]


class PaymentAllocationItemViewModel(BaseModel):
    """Single allocation line attached to a payment."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    public_uuid: str
    target_type: str
    common_charge_assessment_uuid: str | None = None
    expense_bill_uuid: str | None = None
    expense_bill_title: str | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    allocated_amount: Decimal
    notes: str | None = None


class PaymentItemViewModel(BaseModel):
    """Single Silo-scoped payment projection with allocations and receipt PDF URL."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    public_uuid: str
    building_uuid: str
    apartment_uuid: str
    apartment_name: str
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    payer_type: str
    payer_name: str | None = None
    payment_date: date
    payment_method: str
    currency_original: str = "EUR"
    amount_original: Decimal
    exchange_rate_to_base: Decimal = Decimal("1.000000")
    base_currency: str = "EUR"
    amount_base: Decimal
    withholding_tax_amount: Decimal = _ZERO
    verification_status: str = "verified"
    reference_code: str | None = None
    notes: str | None = None
    receipt_pdf_url: str
    can_verify: bool = False
    allocations: tuple[PaymentAllocationItemViewModel, ...] = ()


class PaymentPayerOption(BaseModel):
    """Selectable payer (tenant, co-tenant, third-party, or owner) for recording a payment."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    payer_type: Literal["tenant", "co_tenant", "third_party", "owner"]
    payer_name: str
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    is_primary: bool = False


class PaymentApartmentOption(BaseModel):
    """Silo-visible apartment option with selectable payers for recording payments."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    public_uuid: str
    name: str
    floor: str | None = None
    can_write: bool = False
    payers: tuple[PaymentPayerOption, ...] = ()


class PaymentsViewModel(BaseModel):
    """Top-level Silo-scoped Payments ViewModel for a building."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    organization_uuid: str
    building_uuid: str
    building_name: str
    active_role: str
    effective_role: str
    billing_year: int
    billing_month: int | None = None
    scope: Literal["period", "year", "range", "all"] = "period"
    date_from: date | None = None
    date_to: date | None = None
    verification_status_filter: str | None = None
    base_currency: str = "EUR"
    can_write: bool = False
    can_verify: bool = False
    total_verified_amount: Decimal = _ZERO
    total_pending_amount: Decimal = _ZERO
    pending_review_count: int = 0
    apartments: tuple[PaymentApartmentOption, ...] = ()
    items: tuple[PaymentItemViewModel, ...] = ()


class PaymentsPresenter:
    """Pure hexagonal presenter assembling the Silo-scoped Payments ViewModel."""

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

    def _eval_silo(
        self, actor: ActorContext, silo: DataSilo, target: PolicyTarget, mode: AccessMode, as_of: datetime
    ) -> tuple[bool, str | None]:
        try:
            dec = self._policy_engine.evaluate(actor, silo, target, mode, as_of=as_of)
            if mode is AccessMode.WRITE and dec.is_read_only:
                return False, dec.effective_role
            return True, dec.effective_role
        except SiloAccessDeniedError:
            return False, None

    @staticmethod
    def _matches_scope(
        payment: PaymentRecord,
        allocs: list[PaymentAllocationRecord],
        *,
        scope: Literal["period", "year", "range", "all"],
        target_year: int,
        target_month: int | None,
        date_from: date | None,
        date_to: date | None,
    ) -> bool:
        if scope == "all":
            return True
        if scope == "range":
            if date_from is not None and payment.payment_date < date_from:
                return False
            if date_to is not None and payment.payment_date > date_to:
                return False
            return True
        if target_month is None:
            return payment.payment_date.year == target_year or any(a.billing_year == target_year for a in allocs)
        return (payment.payment_date.year == target_year and payment.payment_date.month == target_month) or any(
            a.billing_year == target_year and a.billing_month == target_month for a in allocs
        )


    @staticmethod
    def _classify_payment_silo(
        payment: PaymentRecord, allocs: list[PaymentAllocationRecord], bills_by_id: dict[int, ExpenseBillRecord]
    ) -> Literal["OWNERSHIP_SILO", "BUILDING_SILO"]:
        if any(a.target_type == "rent" for a in allocs):
            return "OWNERSHIP_SILO"
        for alloc in allocs:
            if alloc.target_type == "specific_bill" and alloc.expense_bill_id is not None:
                bill = bills_by_id.get(alloc.expense_bill_id)
                if bill is None or not bill.include_in_monthly_sheet:
                    return "OWNERSHIP_SILO"
        if not allocs and payment.lease_id is not None and payment.payer_type != "owner":
            return "OWNERSHIP_SILO"
        return "BUILDING_SILO"

    @staticmethod
    def _resolve_payer_name(
        payment: PaymentRecord,
        leases_by_id: dict[int, LeaseRecord],
        payers_by_id: dict[int, LeasePayerRecord],
        owners_by_id: dict[int, UnitOwnerRecord],
    ) -> str | None:
        if payment.lease_payer_id is not None and payment.lease_payer_id in payers_by_id:
            return payers_by_id[payment.lease_payer_id].payer_name
        if payment.unit_owner_id is not None and payment.unit_owner_id in owners_by_id:
            return owners_by_id[payment.unit_owner_id].owner_name
        if payment.lease_id is not None and payment.lease_id in leases_by_id:
            return leases_by_id[payment.lease_id].tenant_name
        return None

    @staticmethod
    def _build_payer_options(
        apt_owners: list[UnitOwnerRecord],
        apt_leases: list[LeaseRecord],
        payers_by_lease: dict[int, list[LeasePayerRecord]],
    ) -> tuple[PaymentPayerOption, ...]:
        options: list[PaymentPayerOption] = []
        for lease in apt_leases:
            if not lease.is_active or lease.id is None:
                continue
            lease_payers = [p for p in payers_by_lease.get(lease.id, []) if p.is_active]
            if lease_payers:
                for lp in lease_payers:
                    role_l = lp.payer_role.strip().lower()
                    ptype: Literal["tenant", "co_tenant", "third_party", "owner"] = (
                        "co_tenant" if role_l == "co_tenant" else ("third_party" if "third_party" in role_l else "tenant")
                    )
                    options.append(
                        PaymentPayerOption(
                            payer_type=ptype,
                            payer_name=lp.payer_name,
                            lease_uuid=lease.public_uuid,
                            lease_payer_uuid=lp.public_uuid,
                            is_primary=(role_l == "primary_tenant"),
                        )
                    )
            else:
                options.append(
                    PaymentPayerOption(
                        payer_type="tenant", payer_name=lease.tenant_name, lease_uuid=lease.public_uuid, is_primary=True
                    )
                )
        for owner in apt_owners:
            if owner.ownership_type != "bare_ownership":
                options.append(
                    PaymentPayerOption(payer_type="owner", payer_name=owner.owner_name, unit_owner_uuid=owner.public_uuid)
                )
        return tuple(options)

    def present(
        self,
        actor: ActorContext,
        *,
        building_uuid: str,
        year: int | None = None,
        month: int | None = None,
        scope: Literal["period", "year", "range", "all"] = "period",
        date_from: date | None = None,
        date_to: date | None = None,
        verification_status: str | None = None,
        apartment_uuid: str | None = None,
        as_of: datetime | None = None,
    ) -> PaymentsViewModel:
        """Assemble the Silo-filtered ``PaymentsViewModel`` for ``building_uuid``."""
        now = normalize_utc_datetime(as_of)
        normalized_role = actor.active_role.strip().lower()
        if actor.is_magic_link or normalized_role in _BLOCKED_ROLES:
            raise SiloAccessDeniedError("Target not found.")
        if scope not in ("period", "year", "range", "all"):
            raise EngineValidationError(f"Unsupported scope {scope!r}.")
        if date_from is not None and date_to is not None and date_from > date_to:
            raise EngineValidationError("date_from must not be after date_to.")

        status_filter: str | None = None
        if verification_status is not None:
            cleaned = verification_status.strip().lower()
            if cleaned not in _VALID_VERIFICATION_STATUSES:
                raise EngineValidationError(f"Invalid verification_status {verification_status!r}.")
            status_filter = cleaned

        target_year, target_month, period_start, _ = resolve_period_bounds(
            year=year, month=month, reference_date=now.date()
        )
        effective_month = target_month if scope == "period" else None

        org, user = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        building = resolve_building_in_org(building_repo=self._building_repo, org_id=org.id, building_uuid=building_uuid)
        assert building.id is not None

        _, user_locale = resolve_user_locale_inputs(actor=actor, user=user)
        eff_cfg = resolve_building_effective_config(building=building, user_locale_input=user_locale)

        all_apts = [
            a
            for a in self._building_repo.list_apartments_for_building(building.id, organization_id=org.id, active_only=True)
            if a.id is not None
        ]
        apt_by_id = {a.id: a for a in all_apts if a.id is not None}

        bld_target = PolicyTarget(building_uuid=building.public_uuid)
        is_owner_focused = normalized_role in _OWNERSHIP_FOCUSED_ROLES
        has_bld_read, bld_eff_role = (False, None) if is_owner_focused else self._eval_silo(actor, DataSilo.BUILDING_SILO, bld_target, AccessMode.READ, now)
        has_bld_write, _ = (False, None) if is_owner_focused else self._eval_silo(actor, DataSilo.BUILDING_SILO, bld_target, AccessMode.WRITE, now)

        ownership_read_ids: set[int] = set()
        ownership_write_ids: set[int] = set()
        own_eff_role: str | None = None
        for apt in all_apts:
            assert apt.id is not None
            tgt = PolicyTarget(building_uuid=building.public_uuid, apartment_uuid=apt.public_uuid)
            can_r, r_role = self._eval_silo(actor, DataSilo.OWNERSHIP_SILO, tgt, AccessMode.READ, now)
            if can_r:
                ownership_read_ids.add(apt.id)
                if own_eff_role is None and r_role is not None:
                    own_eff_role = r_role
                if self._eval_silo(actor, DataSilo.OWNERSHIP_SILO, tgt, AccessMode.WRITE, now)[0]:
                    ownership_write_ids.add(apt.id)

        if not has_bld_read and not ownership_read_ids:
            raise SiloAccessDeniedError("Target not found.")
        effective_role = bld_eff_role or own_eff_role or normalized_role
        is_ro_role = normalized_role in _READ_ONLY_ROLES
        can_write_building = has_bld_write and not is_ro_role
        can_write_ownership = bool(ownership_write_ids) and not is_ro_role
        is_org_admin = effective_role == "org_admin" and can_write_building

        filter_apt_id: int | None = None
        if apartment_uuid is not None:
            matched = next((a for a in all_apts if a.public_uuid == apartment_uuid.strip()), None)
            if matched is None or matched.id is None or (not has_bld_read and matched.id not in ownership_read_ids):
                raise SiloAccessDeniedError("Target not found.")
            filter_apt_id = matched.id

        owners_by_apt: dict[int, list[UnitOwnerRecord]] = {}
        leases_by_apt: dict[int, list[LeaseRecord]] = {}
        payers_by_lease: dict[int, list[LeasePayerRecord]] = {}
        leases_by_id, payers_by_id, owners_by_id = {}, {}, {}
        visible_apts = [a for a in all_apts if a.id is not None and (has_bld_read or a.id in ownership_read_ids)]
        for apt in visible_apts:
            assert apt.id is not None
            apt_owners = self._building_repo.list_unit_owners_for_apartment(apt.id, organization_id=org.id, on_date=period_start)
            owners_by_apt[apt.id] = apt_owners
            for own in apt_owners:
                if own.id is not None:
                    owners_by_id[own.id] = own
            apt_leases = self._building_repo.list_leases_for_apartment(apt.id, organization_id=org.id)
            leases_by_apt[apt.id] = apt_leases
            for ls in apt_leases:
                if ls.id is not None:
                    leases_by_id[ls.id] = ls
                    lps = self._building_repo.list_lease_payers(ls.id, organization_id=org.id, active_only=False)
                    payers_by_lease[ls.id] = lps
                    for lp in lps:
                        if lp.id is not None:
                            payers_by_id[lp.id] = lp

        assess_uuid_by_id: dict[int, str] = {}
        for stmt in self._ledger_repo.list_statements_for_building(building.id, organization_id=org.id):
            if stmt.id is not None:
                for assess in self._ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org.id):
                    if assess.id is not None:
                        assess_uuid_by_id[assess.id] = assess.public_uuid

        bills_by_id = {
            b.id: b for b in self._ledger_repo.list_expense_bills(building.id, organization_id=org.id) if b.id is not None
        }

        period_payments: list[tuple[PaymentRecord, list[PaymentAllocationRecord], Literal["OWNERSHIP_SILO", "BUILDING_SILO"]]] = []
        for pmt in self._ledger_repo.list_payments(building.id, apartment_id=filter_apt_id, organization_id=org.id):
            if pmt.id is None or pmt.apartment_id not in apt_by_id:
                continue
            allocs = self._ledger_repo.list_allocations_for_payment(pmt.id, organization_id=org.id)
            if not self._matches_scope(
                pmt,
                allocs,
                scope=scope,
                target_year=target_year,
                target_month=effective_month,
                date_from=date_from,
                date_to=date_to,
            ):
                continue
            pmt_silo = self._classify_payment_silo(pmt, allocs, bills_by_id)
            if pmt_silo == "OWNERSHIP_SILO":
                if not (is_org_admin or pmt.apartment_id in ownership_read_ids):
                    continue
            elif not (has_bld_read or pmt.apartment_id in ownership_read_ids):
                continue
            period_payments.append((pmt, allocs, pmt_silo))

        pending_review_count = sum(1 for pmt, _, _ in period_payments if pmt.verification_status == "pending_review")
        items: list[PaymentItemViewModel] = []
        total_verified = _ZERO
        total_pending = _ZERO

        alloc_items: tuple[PaymentAllocationItemViewModel, ...]
        for pmt, allocs, pmt_silo in period_payments:
            if status_filter is not None and pmt.verification_status != status_filter:
                continue
            apt = apt_by_id[pmt.apartment_id]
            amt_base = quantize_money(pmt.amount_base, decimals=2)
            amt_orig = quantize_money(pmt.amount_original if pmt.amount_original is not None else pmt.amount_base, decimals=2)
            if pmt.verification_status == "verified":
                total_verified += amt_base
            elif pmt.verification_status == "pending_review":
                total_pending += amt_base
            can_ver_silo = (
                (is_org_admin or (not is_ro_role and pmt.apartment_id in ownership_write_ids))
                if pmt_silo == "OWNERSHIP_SILO"
                else (can_write_building or (not is_ro_role and pmt.apartment_id in ownership_write_ids))
            )
            lease_rec = leases_by_id.get(pmt.lease_id) if pmt.lease_id is not None else None
            lp_rec = payers_by_id.get(pmt.lease_payer_id) if pmt.lease_payer_id is not None else None
            owner_rec = owners_by_id.get(pmt.unit_owner_id) if pmt.unit_owner_id is not None else None
            alloc_items = tuple(
                PaymentAllocationItemViewModel(
                    public_uuid=a.public_uuid, target_type=a.target_type,
                    common_charge_assessment_uuid=assess_uuid_by_id.get(a.common_charge_assessment_id) if a.common_charge_assessment_id else None,
                    expense_bill_uuid=bills_by_id[a.expense_bill_id].public_uuid if a.expense_bill_id in bills_by_id else None,
                    expense_bill_title=bills_by_id[a.expense_bill_id].title if a.expense_bill_id in bills_by_id else None,
                    billing_year=a.billing_year, billing_month=a.billing_month,
                    allocated_amount=quantize_money(a.allocated_amount, decimals=2), notes=a.notes,
                )
                for a in allocs
            )
            items.append(
                PaymentItemViewModel(
                    public_uuid=pmt.public_uuid, building_uuid=building.public_uuid,
                    apartment_uuid=apt.public_uuid, apartment_name=apt.name,
                    lease_uuid=lease_rec.public_uuid if lease_rec else None,
                    lease_payer_uuid=lp_rec.public_uuid if lp_rec else None,
                    unit_owner_uuid=owner_rec.public_uuid if owner_rec else None,
                    payer_type=pmt.payer_type,
                    payer_name=self._resolve_payer_name(pmt, leases_by_id, payers_by_id, owners_by_id),
                    payment_date=pmt.payment_date, payment_method=pmt.payment_method,
                    currency_original=pmt.currency_original, amount_original=amt_orig,
                    exchange_rate_to_base=pmt.exchange_rate_to_base,
                    base_currency=pmt.base_currency or eff_cfg.base_currency, amount_base=amt_base,
                    withholding_tax_amount=quantize_money(pmt.withholding_tax_amount, decimals=2),
                    verification_status=pmt.verification_status, reference_code=pmt.reference_code, notes=pmt.notes,
                    receipt_pdf_url=f"/api/v2/payments/{pmt.public_uuid}/pdf/receipt",
                    can_verify=(pmt.verification_status == "pending_review" and can_ver_silo),
                    allocations=alloc_items,
                )
            )

        apt_options = tuple(
            PaymentApartmentOption(
                public_uuid=a.public_uuid, name=a.name, floor=a.floor,
                can_write=can_write_building or (not is_ro_role and a.id in ownership_write_ids),
                payers=self._build_payer_options(owners_by_apt.get(a.id, []), leases_by_apt.get(a.id, []), payers_by_lease),
            )
            for a in visible_apts if a.id is not None
        )
        return PaymentsViewModel(
            organization_uuid=org.public_uuid, building_uuid=building.public_uuid, building_name=building.name,
            active_role=normalized_role, effective_role=effective_role, billing_year=target_year,
            billing_month=effective_month, scope=scope,
            date_from=date_from if scope == "range" else None,
            date_to=date_to if scope == "range" else None,
            verification_status_filter=status_filter,
            base_currency=eff_cfg.base_currency, can_write=can_write_building or can_write_ownership,
            can_verify=can_write_building or can_write_ownership,
            total_verified_amount=quantize_money(total_verified, decimals=2),
            total_pending_amount=quantize_money(total_pending, decimals=2),
            pending_review_count=pending_review_count, apartments=apt_options, items=tuple(items),
        )
