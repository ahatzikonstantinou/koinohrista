"""PaymentsPresenter — Silo-scoped Payer Ledger, Credits, Earmarked Advances & History ViewModel.

Depends exclusively on repository ports (``IAMRepositoryPort``, ``BuildingRepositoryPort``,
``LedgerRepositoryPort``, optional ``FinanceLedgerRepositoryPort``), ``SiloPolicyEngine``,
and Pydantic v2 — zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.domain.ledger import CommonChargeAssessmentRecord, ExpenseBillRecord, PaymentAllocationRecord, PaymentRecord
from app.engines._common import EngineValidationError, quantize_money
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.presenters._helpers import (
    normalize_utc_datetime, resolve_building_effective_config, resolve_building_in_org,
    resolve_org_and_user, resolve_period_bounds, resolve_user_locale_inputs,
)
from app.presenters._payment_parties import (
    PaymentPayerOption, build_payer_options, common_charge_tenant_name, load_visible_parties,
    reissue_credit_payments, resolve_payer_name,
)
from app.presenters._report_ledger import (
    EarmarkedCurrencyTotalViewModel, LedgerProjectionScope, OpenReceivableItemViewModel,
    PayerCreditBeneficiarySummaryViewModel, PayerEarmarkedAdvanceItemViewModel, PayerInterSiloItemViewModel,
    PaymentCurrencyTotalViewModel, compute_currency_totals, project_credit_summaries,
    project_earmarked_advances, project_inter_silo_settlements, project_open_receivables,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort

_ZERO = Decimal("0.00")
_BLOCKED_ROLES: frozenset[str] = frozenset({"tenant", "co_tenant", "magic_link", "field_staff", "agent"})
_OWNERSHIP_FOCUSED_ROLES: frozenset[str] = frozenset({"unit_owner", "co_owner", "property_manager"})
_READ_ONLY_ROLES: frozenset[str] = frozenset({"accountant"})
_VALID_VERIFICATION_STATUSES: frozenset[str] = frozenset({"verified", "pending_review", "rejected"})
_VALID_PAYMENT_DOMAINS: frozenset[str] = frozenset({"common_charges", "private_bill", "rent", "combined"})
_FrozenModel = ConfigDict(frozen=True, extra="forbid")
__all__ = [
    "PaymentAllocationItemViewModel", "PaymentApartmentOption", "PaymentCapabilitiesViewModel",
    "PaymentItemViewModel", "PaymentPayerOption", "PaymentsPresenter", "PaymentsViewModel",
]


class PaymentAllocationItemViewModel(BaseModel):
    model_config = _FrozenModel
    public_uuid: str
    payment_domain: Literal["common_charges", "private_bill", "rent"]
    target_type: str
    target_uuid: str | None = None
    common_charge_assessment_uuid: str | None = None
    expense_bill_uuid: str | None = None
    expense_bill_title: str | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    allocated_amount: Decimal
    notes: str | None = None


class PaymentCapabilitiesViewModel(BaseModel):
    model_config = _FrozenModel
    can_verify: bool = False
    can_edit: bool = False
    can_unlink: bool = False
    can_delete: bool = False
    can_reverse: bool = False
    can_print_receipt: bool = False


class PaymentItemViewModel(PaymentCapabilitiesViewModel):
    model_config = _FrozenModel
    public_uuid: str
    payment_domain: Literal["common_charges", "private_bill", "rent", "combined"]
    building_uuid: str
    apartment_uuid: str
    apartment_name: str
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    payer_type: str
    payer_name: str | None = None
    actual_payer_kind: str | None = None
    actual_payer_name: str | None = None
    beneficiary_type: Literal["building", "unit_owner"] = "building"
    beneficiary_uuid: str | None = None
    beneficiary_name: str | None = None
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
    receipt_pdf_url: str | None = None
    is_pending: bool = False
    is_reversal: bool = False
    is_reversed: bool = False
    has_linked_records: bool = False
    capabilities: PaymentCapabilitiesViewModel = PaymentCapabilitiesViewModel()
    allocations: tuple[PaymentAllocationItemViewModel, ...] = ()


class PaymentApartmentOption(BaseModel):
    model_config = _FrozenModel
    public_uuid: str
    name: str
    floor: str | None = None
    can_write: bool = False
    payers: tuple[PaymentPayerOption, ...] = ()


class PaymentsViewModel(BaseModel):
    model_config = _FrozenModel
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
    billing_year_filter: int | None = None
    billing_month_filter: int | None = None
    verification_status_filter: str | None = None
    lease_payer_uuid_filter: str | None = None
    unit_owner_uuid_filter: str | None = None
    payment_domain_filter: str | None = None
    base_currency: str = "EUR"
    can_write: bool = False
    can_verify: bool = False
    total_verified_amount: Decimal = _ZERO
    total_pending_amount: Decimal = _ZERO
    pending_review_count: int = 0
    totals_by_currency: tuple[PaymentCurrencyTotalViewModel, ...] = ()
    earmarked_totals_by_currency: tuple[EarmarkedCurrencyTotalViewModel, ...] = ()
    credit_summaries: tuple[PayerCreditBeneficiarySummaryViewModel, ...] = ()
    earmarked_advances: tuple[PayerEarmarkedAdvanceItemViewModel, ...] = ()
    open_receivables: tuple[OpenReceivableItemViewModel, ...] = ()
    inter_silo_settlements: tuple[PayerInterSiloItemViewModel, ...] = ()
    apartments: tuple[PaymentApartmentOption, ...] = ()
    items: tuple[PaymentItemViewModel, ...] = ()


class PaymentsPresenter:
    """Pure hexagonal presenter assembling the Silo-scoped Payer Ledger & Payments ViewModel."""

    def __init__(
        self, *, iam_repo: IAMRepositoryPort, building_repo: BuildingRepositoryPort,
        ledger_repo: LedgerRepositoryPort, policy_engine: SiloPolicyEngine,
        finance_repo: FinanceLedgerRepositoryPort | None = None,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._ledger_repo = ledger_repo
        self._policy_engine = policy_engine
        self._finance_repo = finance_repo

    def _eval_silo(self, actor: ActorContext, silo: DataSilo, target: PolicyTarget, mode: AccessMode, as_of: datetime) -> tuple[bool, str | None]:
        try:
            dec = self._policy_engine.evaluate(actor, silo, target, mode, as_of=as_of)
            return (False, dec.effective_role) if mode is AccessMode.WRITE and dec.is_read_only else (True, dec.effective_role)
        except SiloAccessDeniedError:
            return False, None

    def _eval_dual_silo(
        self, actor: ActorContext, bld_uuid: str, apt_uuid: str, ben_uuid: str | None,
        write: bool, as_of: datetime, *, session_roles_only: bool = False,
    ) -> bool:
        try:
            dec = self._policy_engine.evaluate_dual_silo(
                actor, PolicyTarget(building_uuid=bld_uuid, apartment_uuid=apt_uuid),
                AccessMode.WRITE if write else AccessMode.READ, beneficiary_uuid=ben_uuid, as_of=as_of,
                session_roles_only=session_roles_only,
            )
            return not (write and dec.is_read_only)
        except SiloAccessDeniedError:
            return False

    @staticmethod
    def _matches_scope(
        payment: PaymentRecord, allocs: list[PaymentAllocationRecord], *, scope: str,
        target_year: int, target_month: int | None, date_from: date | None, date_to: date | None,
        billing_year: int | None, billing_month: int | None,
    ) -> bool:
        if (date_from is not None and payment.payment_date < date_from) or (date_to is not None and payment.payment_date > date_to):
            return False
        if billing_year is not None or billing_month is not None:
            return any((billing_year is None or a.billing_year == billing_year) and (billing_month is None or a.billing_month == billing_month) for a in allocs)
        if scope in {"all", "range"} or date_from is not None or date_to is not None:
            return True
        if target_month is None:
            return payment.payment_date.year == target_year or any(a.billing_year == target_year for a in allocs)
        return (payment.payment_date.year == target_year and payment.payment_date.month == target_month) or any(a.billing_year == target_year and a.billing_month == target_month for a in allocs)

    @staticmethod
    def _resolve_payment_silo(pmt: PaymentRecord, allocs: list[PaymentAllocationRecord], bills_by_id: dict[int, ExpenseBillRecord]) -> Literal["BUILDING_SILO", "OWNERSHIP_SILO", "DUAL_SILO"]:
        if pmt.payment_domain == "combined":
            return "DUAL_SILO"
        if pmt.payment_domain == "common_charges":
            return "BUILDING_SILO"
        if pmt.payment_domain == "rent" or pmt.beneficiary_type == "unit_owner":
            return "OWNERSHIP_SILO"
        linked = [bills_by_id[a.expense_bill_id] for a in allocs if a.expense_bill_id in bills_by_id]
        if any(b.silo == "ownership" for b in linked):
            return "OWNERSHIP_SILO"
        if linked and all(b.silo == "building" for b in linked):
            return "BUILDING_SILO"
        return "OWNERSHIP_SILO" if pmt.unit_owner_id is not None else "BUILDING_SILO"

    @staticmethod
    def _validate_filter_choice(value: str | None, valid: frozenset[str], name: str) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().lower()
        if cleaned not in valid:
            raise EngineValidationError(f"Invalid {name} {value!r}.")
        return cleaned

    @staticmethod
    def _resolve_uuid_filter(value: str | None, records: dict, attr: str = "public_uuid") -> int | None:
        if value is None:
            return None
        matched = next((r for r in records.values() if getattr(r, attr) == value.strip()), None)
        if matched is None or matched.id is None:
            raise SiloAccessDeniedError("Target not found.")
        return matched.id

    def present(
        self, actor: ActorContext, *, building_uuid: str, year: int | None = None, month: int | None = None,
        scope: Literal["period", "year", "range", "all"] = "period", date_from: date | None = None,
        date_to: date | None = None, billing_year: int | None = None, billing_month: int | None = None,
        verification_status: str | None = None, apartment_uuid: str | None = None,
        lease_payer_uuid: str | None = None, unit_owner_uuid: str | None = None,
        payment_domain: str | None = None, as_of: datetime | None = None,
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
        status_filter = self._validate_filter_choice(verification_status, _VALID_VERIFICATION_STATUSES, "verification_status")
        domain_filter = self._validate_filter_choice(payment_domain, _VALID_PAYMENT_DOMAINS, "payment_domain")
        target_year, target_month, period_start, _ = resolve_period_bounds(year=year, month=month, reference_date=now.date())
        effective_month = target_month if scope == "period" else None
        org, user = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        building = resolve_building_in_org(building_repo=self._building_repo, org_id=org.id, building_uuid=building_uuid)
        assert building.id is not None
        _, user_locale = resolve_user_locale_inputs(actor=actor, user=user)
        eff_cfg = resolve_building_effective_config(building=building, user_locale_input=user_locale)
        all_apts = [a for a in self._building_repo.list_apartments_for_building(building.id, organization_id=org.id, active_only=True) if a.id is not None]
        apt_by_id = {a.id: a for a in all_apts if a.id is not None}
        bld_target = PolicyTarget(building_uuid=building.public_uuid)
        building_roles = (
            tuple(role for role in actor.active_roles if role in {"org_admin", "building_admin"})
            if normalized_role in _OWNERSHIP_FOCUSED_ROLES
            else actor.active_roles
        )
        has_bld_read = has_bld_write = False
        bld_eff_role = None
        if building_roles:
            building_actor = actor.model_copy(update={"active_roles": building_roles})
            has_bld_read, bld_eff_role = self._eval_silo(
                building_actor, DataSilo.BUILDING_SILO, bld_target, AccessMode.READ, now,
            )
            has_bld_write, _ = self._eval_silo(
                building_actor, DataSilo.BUILDING_SILO, bld_target, AccessMode.WRITE, now,
            )
        ownership_read_ids: set[int] = set()
        ownership_write_ids: set[int] = set()
        own_eff_role: str | None = None
        for apt in all_apts:
            tgt = PolicyTarget(building_uuid=building.public_uuid, apartment_uuid=apt.public_uuid)
            can_r, r_role = self._eval_silo(actor, DataSilo.OWNERSHIP_SILO, tgt, AccessMode.READ, now)
            if can_r:
                ownership_read_ids.add(apt.id)
                own_eff_role = own_eff_role or r_role
                if self._eval_silo(actor, DataSilo.OWNERSHIP_SILO, tgt, AccessMode.WRITE, now)[0]:
                    ownership_write_ids.add(apt.id)
        if not has_bld_read and not ownership_read_ids:
            raise SiloAccessDeniedError("Target not found.")
        effective_role = bld_eff_role or own_eff_role or normalized_role
        is_ro_role = normalized_role in _READ_ONLY_ROLES
        can_write_building = has_bld_write and not is_ro_role
        can_write_ownership = bool(ownership_write_ids) and not is_ro_role
        filter_apt_id: int | None = None
        if apartment_uuid is not None:
            matched = next((a for a in all_apts if a.public_uuid == apartment_uuid.strip()), None)
            if matched is None or matched.id is None or (not has_bld_read and matched.id not in ownership_read_ids):
                raise SiloAccessDeniedError("Target not found.")
            filter_apt_id = matched.id
        visible_apts = [a for a in all_apts if a.id is not None and (has_bld_read or a.id in ownership_read_ids)]
        owners_by_apt, leases_by_apt, payers_by_lease, leases_by_id, payers_by_id, owners_by_id = load_visible_parties(self._building_repo, org.id, visible_apts, period_start)
        filter_lp_id = self._resolve_uuid_filter(lease_payer_uuid, payers_by_id)
        filter_owner_id = self._resolve_uuid_filter(unit_owner_uuid, owners_by_id)
        statements = self._ledger_repo.list_statements_for_building(building.id, organization_id=org.id)
        assessments_by_stmt: dict[int, list[CommonChargeAssessmentRecord]] = {}
        assess_uuid_by_id: dict[int, str] = {}
        for stmt in statements:
            if stmt.id is not None:
                a_list = self._ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org.id)
                assessments_by_stmt[stmt.id] = a_list
                assess_uuid_by_id.update({a.id: a.public_uuid for a in a_list if a.id is not None})
        bills_by_id = {b.id: b for b in self._ledger_repo.list_expense_bills(building.id, organization_id=org.id) if b.id is not None}
        all_bld_payments = self._ledger_repo.list_payments(building.id, organization_id=org.id)
        payments_by_id = {p.id: p for p in all_bld_payments if p.id is not None}
        payment_status_by_id = {p_id: p.verification_status for p_id, p in payments_by_id.items()}
        reversed_pmt_ids = {p.reverses_payment_id for p in all_bld_payments if p.reverses_payment_id is not None}
        if self._finance_repo is not None:
            reversed_pmt_ids |= {r.original_entity_id for r in self._finance_repo.list_reversal_entries(organization_id=org.id, original_entity_type="payment")}
        def dual_check(apt_id, apt_uuid, ben_uuid, write, *, session_roles_only=False):
            return self._eval_dual_silo(
                actor, building.public_uuid, apt_uuid, ben_uuid, write, now, session_roles_only=session_roles_only,
            )

        def can_see_payment(pmt, pmt_silo):
            if pmt_silo == "DUAL_SILO":
                apt = apt_by_id[pmt.apartment_id]
                ben_own = owners_by_id.get(pmt.beneficiary_unit_owner_id)
                return dual_check(pmt.apartment_id, apt.public_uuid, ben_own.public_uuid if ben_own else None, False)
            if pmt_silo == "OWNERSHIP_SILO":
                return pmt.apartment_id in ownership_read_ids
            return has_bld_read or pmt.apartment_id in ownership_read_ids

        allocations_by_payment: dict[int, list[PaymentAllocationRecord]] = {}

        def payment_allocations(payment_id: int) -> list[PaymentAllocationRecord]:
            if payment_id not in allocations_by_payment:
                allocations_by_payment[payment_id] = self._ledger_repo.list_allocations_for_payment(payment_id, organization_id=org.id)
            return allocations_by_payment[payment_id]

        period_payments: list[tuple[PaymentRecord, list[PaymentAllocationRecord], str]] = []
        for pmt in all_bld_payments:
            if pmt.id is None or pmt.apartment_id not in apt_by_id or (filter_apt_id is not None and pmt.apartment_id != filter_apt_id):
                continue
            if (filter_lp_id is not None and pmt.lease_payer_id != filter_lp_id) or (filter_owner_id is not None and pmt.unit_owner_id != filter_owner_id) or (domain_filter is not None and pmt.payment_domain != domain_filter):
                continue
            allocs = payment_allocations(pmt.id)
            if not self._matches_scope(pmt, allocs, scope=scope, target_year=target_year, target_month=effective_month, date_from=date_from, date_to=date_to, billing_year=billing_year, billing_month=billing_month):
                continue
            pmt_silo = self._resolve_payment_silo(pmt, allocs, bills_by_id)
            if not can_see_payment(pmt, pmt_silo):
                continue
            period_payments.append((pmt, allocs, pmt_silo))
        pending_review_count = sum(1 for pmt, _, _ in period_payments if pmt.verification_status == "pending_review")
        rent_payer_ids = {a.rent_charge_payer_id for _, allocs, _ in period_payments for a in allocs if a.rent_charge_payer_id is not None}
        rent_targets = self._ledger_repo.rent_targets(sorted(rent_payer_ids), organization_id=org.id) if rent_payer_ids else {}
        items: list[PaymentItemViewModel] = []
        total_verified = total_pending = _ZERO
        currency_rows: list[tuple[str, Decimal, str]] = []
        for pmt, allocs, pmt_silo in period_payments:
            if status_filter is not None and pmt.verification_status != status_filter:
                continue
            apt = apt_by_id[pmt.apartment_id]
            amt_base = quantize_money(pmt.amount_base, currency=pmt.base_currency)
            amt_orig = quantize_money(pmt.amount_original if pmt.amount_original is not None else pmt.amount_base, currency=pmt.currency_original)
            currency_rows.append((pmt.base_currency, amt_base, pmt.verification_status))
            if pmt.base_currency == eff_cfg.base_currency:
                if pmt.verification_status == "verified":
                    total_verified += amt_base
                elif pmt.verification_status == "pending_review":
                    total_pending += amt_base
            ben_own = owners_by_id.get(pmt.beneficiary_unit_owner_id) if pmt.beneficiary_type == "unit_owner" and pmt.beneficiary_unit_owner_id else None
            ownership_write = not is_ro_role and pmt.apartment_id in ownership_write_ids
            if pmt_silo == "DUAL_SILO":
                can_ver_silo = not is_ro_role and dual_check(
                    pmt.apartment_id, apt.public_uuid, ben_own.public_uuid if ben_own else None, True,
                    session_roles_only=True,
                )
            elif pmt.payment_domain == "common_charges":
                can_ver_silo = can_write_building
            elif pmt_silo == "OWNERSHIP_SILO":
                can_ver_silo = ownership_write
            else:
                can_ver_silo = can_write_building or ownership_write
            alloc_items = tuple(
                PaymentAllocationItemViewModel(
                    public_uuid=a.public_uuid, payment_domain=a.payment_domain, target_type=a.target_type,
                    target_uuid=rent_targets.get(a.rent_charge_payer_id) or assess_uuid_by_id.get(a.common_charge_assessment_id) or (b.public_uuid if b_vis and b else None),
                    common_charge_assessment_uuid=assess_uuid_by_id.get(a.common_charge_assessment_id) if a.common_charge_assessment_id else None,
                    expense_bill_uuid=b.public_uuid if b_vis and b else None, expense_bill_title=b.title if b_vis and b else None,
                    billing_year=a.billing_year, billing_month=a.billing_month, allocated_amount=quantize_money(a.allocated_amount, currency=pmt.base_currency), notes=a.notes,
                )
                for a in allocs
                for b in (bills_by_id.get(a.expense_bill_id) if a.expense_bill_id else None,)
                for b_vis in (b is not None and ((has_bld_read or pmt.apartment_id in ownership_read_ids) if b.silo == "building" else pmt.apartment_id in ownership_read_ids),)
            )
            has_linked = any(a.common_charge_assessment_id or a.expense_bill_id or a.rent_charge_payer_id for a in allocs)
            is_pending, is_rev, is_revd = pmt.verification_status == "pending_review", pmt.reverses_payment_id is not None, pmt.id in reversed_pmt_ids
            can_edit = can_ver_silo and not (pmt.verification_status == "rejected" or pmt.receipt_document_path or pmt.receipt_file_metadata_flag or is_rev or is_revd)
            caps = PaymentCapabilitiesViewModel(
                can_verify=is_pending and can_ver_silo and not is_rev, can_edit=can_edit, can_unlink=has_linked and can_edit,
                can_delete=can_edit and not has_linked, can_reverse=can_ver_silo and pmt.verification_status == "verified" and not is_rev and not is_revd,
                can_print_receipt=pmt.verification_status == "verified",
            )
            payer_name = resolve_payer_name(pmt, leases_by_id, payers_by_id, owners_by_id)
            if payer_name is None and pmt.actual_payer is None:
                payer_name = common_charge_tenant_name(pmt, allocs, leases_by_apt.get(pmt.apartment_id, []))
            items.append(PaymentItemViewModel(
                public_uuid=pmt.public_uuid, building_uuid=building.public_uuid, payment_domain=pmt.payment_domain,
                apartment_uuid=apt.public_uuid, apartment_name=apt.name,
                lease_uuid=leases_by_id[pmt.lease_id].public_uuid if pmt.lease_id in leases_by_id else None,
                lease_payer_uuid=payers_by_id[pmt.lease_payer_id].public_uuid if pmt.lease_payer_id in payers_by_id else None,
                unit_owner_uuid=owners_by_id[pmt.unit_owner_id].public_uuid if pmt.unit_owner_id in owners_by_id else None,
                payer_type=pmt.payer_type, payer_name=payer_name,
                actual_payer_kind=pmt.actual_payer.party_kind if pmt.actual_payer else None, actual_payer_name=pmt.actual_payer.display_name if pmt.actual_payer else None,
                beneficiary_type=pmt.beneficiary_type, beneficiary_uuid=ben_own.public_uuid if ben_own else building.public_uuid,
                beneficiary_name=ben_own.owner_name if ben_own else building.name,
                payment_date=pmt.payment_date, payment_method=pmt.payment_method, currency_original=pmt.currency_original, amount_original=amt_orig,
                exchange_rate_to_base=pmt.exchange_rate_to_base, base_currency=pmt.base_currency or eff_cfg.base_currency, amount_base=amt_base,
                withholding_tax_amount=quantize_money(pmt.withholding_tax_amount, currency=pmt.base_currency), verification_status=pmt.verification_status,
                reference_code=pmt.reference_code, notes=pmt.notes,
                receipt_pdf_url=f"/api/v2/payments/{pmt.public_uuid}/pdf/receipt" if pmt.verification_status == "verified" else None,
                is_pending=is_pending, is_reversal=is_rev, is_reversed=is_revd, has_linked_records=has_linked,
                capabilities=caps, allocations=alloc_items, **caps.model_dump(),
            ))
        proj_ctx = LedgerProjectionScope(
            org_id=org.id, building_id=building.id, building_uuid=building.public_uuid, building_name=building.name,
            apts_by_id=apt_by_id, leases=leases_by_id, payers=payers_by_id, owners=owners_by_id,
            has_bld_read=has_bld_read, can_write_building=can_write_building,
            ownership_read_ids=frozenset(ownership_read_ids), ownership_write_ids=frozenset(ownership_write_ids),
            is_ro_role=is_ro_role, dual_silo_check=dual_check,
            filter_apt_id=filter_apt_id, filter_lp_id=filter_lp_id, filter_owner_id=filter_owner_id, filter_domain=domain_filter,
        )
        keyed_rec, open_rec = project_open_receivables(proj_ctx, statements=statements, assessments_by_stmt=assessments_by_stmt, bills_by_id=bills_by_id, ledger_repo=self._ledger_repo)
        assessments_by_uuid = {
            (stmt.public_uuid, assess.public_uuid): assess
            for stmt in statements for assess in assessments_by_stmt.get(stmt.id, ())
        }

        def credit_receipt_payer_name(pmt, source):
            if pmt is None or pmt.id is None or pmt.apartment_id != source.relationship.apartment_id:
                return None
            allocs = payment_allocations(pmt.id)
            if not can_see_payment(pmt, self._resolve_payment_silo(pmt, allocs, bills_by_id)):
                return None
            if pmt.actual_payer is not None:
                return pmt.actual_payer.display_name
            return resolve_payer_name(pmt, leases_by_id, payers_by_id, owners_by_id) or common_charge_tenant_name(
                pmt, allocs, leases_by_apt.get(pmt.apartment_id, []), import_reference_only=True,
            )

        def credit_payment_payer_name(source, credited_assessment_ids):
            if source.source_type not in {"overpayment", "prepayment"}:
                return None
            if source.payment_id is not None:
                return credit_receipt_payer_name(payments_by_id.get(source.payment_id), source)
            contributors = reissue_credit_payments(
                source, assessments=assessments_by_uuid, credited_assessment_ids=credited_assessment_ids,
                payments=payments_by_id, reversed_payment_ids=reversed_pmt_ids, ledger_repo=self._ledger_repo,
            )
            names = {credit_receipt_payer_name(pmt, source) for pmt in contributors}
            return names.pop() if len(names) == 1 else None

        credits = project_credit_summaries(
            proj_ctx, payment_status_by_id=payment_status_by_id, keyed_receivables=keyed_rec,
            finance_repo=self._finance_repo, payment_payer_name=credit_payment_payer_name,
        )
        advances, adv_totals = project_earmarked_advances(proj_ctx, finance_repo=self._finance_repo)
        inter_silo = project_inter_silo_settlements(proj_ctx, finance_repo=self._finance_repo)
        apt_options = tuple(
            PaymentApartmentOption(
                public_uuid=a.public_uuid, name=a.name, floor=a.floor,
                can_write=can_write_building or (not is_ro_role and a.id in ownership_write_ids),
                payers=build_payer_options(owners_by_apt.get(a.id, []), leases_by_apt.get(a.id, []), payers_by_lease),
            )
            for a in visible_apts if a.id is not None
        )
        return PaymentsViewModel(
            organization_uuid=org.public_uuid, building_uuid=building.public_uuid, building_name=building.name,
            active_role=normalized_role, effective_role=effective_role, billing_year=target_year, billing_month=effective_month,
            scope=scope, date_from=date_from, date_to=date_to, billing_year_filter=billing_year, billing_month_filter=billing_month,
            verification_status_filter=status_filter, lease_payer_uuid_filter=lease_payer_uuid, unit_owner_uuid_filter=unit_owner_uuid,
            payment_domain_filter=domain_filter, base_currency=eff_cfg.base_currency,
            can_write=can_write_building or can_write_ownership, can_verify=can_write_building or can_write_ownership,
            total_verified_amount=quantize_money(total_verified, currency=eff_cfg.base_currency),
            total_pending_amount=quantize_money(total_pending, currency=eff_cfg.base_currency),
            pending_review_count=pending_review_count, totals_by_currency=compute_currency_totals(currency_rows),
            earmarked_totals_by_currency=adv_totals, credit_summaries=credits, earmarked_advances=advances,
            open_receivables=open_rec, inter_silo_settlements=inter_silo, apartments=apt_options, items=tuple(items),
        )
