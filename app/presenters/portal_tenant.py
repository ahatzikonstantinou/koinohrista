"""TenantPortalPresenter — Minimal Tenant Portal ViewModel with Anti-Phishing Trust Banner.

Enforces strict ``TENANCY_SILO`` isolation, Zero Enumeration (``SiloAccessDeniedError``),
HMAC-SHA256 IBAN integrity verification, personalized last-payment anti-phishing proof,
one-tap Copy-Helpers, read-only period assessment breakdown, and multi-role return link.

Zero SQLAlchemy, zero FastAPI, and zero Starlette dependencies.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.building import ApartmentRecord, BuildingRecord, LeasePayerRecord, LeaseRecord
from app.engines import quantize_money
from app.engines._billing_rules import property_local_date, resolve_property_time_zone
from app.iam.crypto import CryptoConfigurationError, FieldCryptoService, get_field_crypto_service
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.presenters._helpers import (
    BuildingSiloScope,
    normalize_utc_datetime,
    resolve_building_effective_config,
    resolve_building_in_org,
    resolve_org_and_user,
    resolve_period_bounds,
    resolve_user_locale_inputs,
)
from app.presenters._portal_payments import (
    PaymentInstructionPreview,
    TenantCreditSummaryItem,
    TenantEarmarkedAdvanceItem,
    TenantOilSettlementItem,
    TenantPaymentReceipt,
    build_payment_instructions,
    load_tenant_oil_settlements,
    payment_receipts,
    project_tenant_credits_and_advances,
    resolve_last_payment,
    resolve_tenant_payer_ids,
)
from app.presenters._units_loader import load_building_ledger_bundle
from app.presenters._units_models import SpecificBillDueItem, UnitRentSummaryViewModel, UnpaidPeriodAssessmentItem
from app.presenters._units_settlements import evaluate_unit_financials
from app.presenters.context import (
    AccessibilityPreferencesViewModel,
    SiloName,
    UIContextPresenter,
    WorkspaceSwitcherViewModel,
    resolve_shell_for_role,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.repositories.rent_interfaces import RentRepositoryPort
from app.services.payment_instructions import PaymentInstruction

_ZERO = Decimal("0.00")


__all__ = [
    "CopyHelpersViewModel",
    "TenantCreditSummaryItem",
    "TenantEarmarkedAdvanceItem",
    "TenantOilSettlementItem",
    "TenantPortalPresenter",
    "TenantPortalViewModel",
    "TrustBannerViewModel",
]


class TrustBannerViewModel(BaseModel):
    """Anti-phishing trust verification banner for the Tenant Portal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    beneficiary_name: str | None = None
    building_name: str
    iban_lock_verified: bool = False
    iban_masked: str | None = None
    last_payment_amount: Decimal | None = None
    last_payment_date: date | None = None
    last_payment_currency: str | None = None
    is_first_payment: bool = True


class CopyHelpersViewModel(BaseModel):
    """One-tap copy-to-clipboard payment helpers (IBAN exposed only when HMAC-verified)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    iban_display: str | None = None
    amount_due: Decimal = _ZERO
    currency: str = "EUR"
    payment_reference: str
    beneficiary_name: str | None = None
    can_copy_iban: bool = False
    can_copy_amount: bool = False


class TenantPortalViewModel(BaseModel):
    """Complete ``TENANCY_SILO`` ViewModel for ``/portal/tenant``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    building_uuid: str
    building_name: str
    apartment_uuid: str
    apartment_name: str
    floor: str | None = None
    lease_uuid: str
    tenant_name: str
    active_role: str
    effective_role: str = "tenant"
    is_magic_link: bool = False
    is_read_only: bool = True
    year: int
    month: int
    reference_date: date
    country_code: str = "GR"
    base_currency: str = "EUR"
    reporting_currency: str = "EUR"
    billing_model: str = "monthly_actual"
    includes_utilities: bool = True
    has_oil_tank: bool = False
    visible_silos: tuple[SiloName, ...] = ("TENANCY_SILO",)
    trust_banner: TrustBannerViewModel
    copy_helpers: CopyHelpersViewModel
    payment_instructions: tuple[PaymentInstruction, ...] = ()
    payment_receipts: tuple[TenantPaymentReceipt, ...] = ()
    writable_payer_uuids: tuple[str, ...] = ()
    receipt_pdf_url: str
    notice_pdf_url: str | None = None
    rent_summary: UnitRentSummaryViewModel | None = None
    unpaid_period_assessments: tuple[UnpaidPeriodAssessmentItem, ...] = ()
    settled_period_assessments: tuple[UnpaidPeriodAssessmentItem, ...] = ()
    specific_bills: tuple[SpecificBillDueItem, ...] = ()
    oil_settlements: tuple[TenantOilSettlementItem, ...] = ()
    credit_summaries: tuple[TenantCreditSummaryItem, ...] = ()
    earmarked_advances: tuple[TenantEarmarkedAdvanceItem, ...] = ()
    free_credit_total: Decimal = _ZERO
    restricted_credit_total: Decimal = _ZERO
    earmarked_advance_collected_total: Decimal = _ZERO
    common_charges_balance_due: Decimal = _ZERO
    specific_bills_balance_due: Decimal = _ZERO
    rent_balance_due: Decimal = _ZERO
    total_balance_due: Decimal = _ZERO
    pending_review_amount: Decimal = _ZERO
    overdue_amount: Decimal = _ZERO
    has_overdue: bool = False
    workspace_switcher: WorkspaceSwitcherViewModel
    accessibility: AccessibilityPreferencesViewModel = Field(default_factory=AccessibilityPreferencesViewModel)


class TenantPortalPresenter:
    """Pure hexagonal presenter assembling the ``TENANCY_SILO`` Tenant Portal ViewModel."""

    def __init__(
        self,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        ledger_repo: LedgerRepositoryPort,
        policy_engine: SiloPolicyEngine,
        *,
        rent_repo: RentRepositoryPort,
        finance_repo: FinanceLedgerRepositoryPort | None = None,
        crypto_service: FieldCryptoService | None = None,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._ledger_repo = ledger_repo
        self._policy_engine = policy_engine
        self._rent_repo = rent_repo
        self._finance_repo = finance_repo
        self._crypto_service = crypto_service

    def present(
        self,
        actor: ActorContext,
        *,
        building_uuid: str | None = None,
        lease_uuid: str | None = None,
        year: int | None = None,
        month: int | None = None,
        as_of: datetime | None = None,
        crypto_service: FieldCryptoService | None = None,
        payment_preview: PaymentInstructionPreview | None = None,
    ) -> TenantPortalViewModel:
        """Build the ``TENANCY_SILO`` ViewModel with Trust Banner & Copy-Helpers."""
        shell_type, _ = resolve_shell_for_role(actor.active_role, magic_link_scope=actor.magic_link_scope)
        if shell_type != "tenant_portal":
            raise SiloAccessDeniedError("Target not found.")

        now = normalize_utc_datetime(as_of)
        _, _, period_start, period_end = resolve_period_bounds(
            year=year, month=month, reference_date=now.date()
        )

        org, user = resolve_org_and_user(iam_repo=self._iam_repo, actor=actor)
        assert org.id is not None

        building, apt, lease, is_read_only = self._resolve_authorized_tenancy(
            actor=actor, org_id=org.id, building_uuid=building_uuid, lease_uuid=lease_uuid,
            period_start=period_start, period_end=period_end, as_of=now,
        )
        assert building.id is not None and apt.id is not None and lease.id is not None
        ref_date = property_local_date(now, resolve_property_time_zone({"time_zone": building.time_zone}))
        target_year, target_month, period_start, period_end = resolve_period_bounds(
            year=year, month=month, reference_date=ref_date,
        )
        lease_payers = self._building_repo.list_lease_payers(lease.id, organization_id=org.id, active_only=False)
        my_payer_ids = resolve_tenant_payer_ids(actor, lease_payers, user_id=user.id if user else None)

        _, user_locale_input = resolve_user_locale_inputs(actor=actor, user=user)
        effective_config = resolve_building_effective_config(building=building, user_locale_input=user_locale_input)
        currency = effective_config.base_currency
        common_charges_enabled = building.includes_utilities and effective_config.is_module_enabled("common_charges")

        ui_ctx = UIContextPresenter(
            iam_repo=self._iam_repo, building_repo=self._building_repo, policy_engine=self._policy_engine
        ).present(actor, building_uuid=building.public_uuid, screen="portal_tenant", as_of=now)

        scope = BuildingSiloScope(
            effective_role="tenant",
            allowed_silos=frozenset({"TENANCY_SILO"}),
            visible_apartments=(apt,),
            visible_apartment_ids=frozenset({apt.id}),
            writable_apartment_ids=frozenset() if is_read_only else frozenset({apt.id}),
            building_silo_write=False,
            accessible_leases=(lease,),
            accessible_lease_ids=frozenset({lease.id}),
            is_read_only=is_read_only,
        )

        all_building_apts = [
            a for a in self._building_repo.list_apartments_for_building(building.id, organization_id=org.id, active_only=True)
            if a.id is not None
        ]
        all_building_leases = [
            ls
            for b_apt in all_building_apts
            if b_apt.id is not None
            for ls in self._building_repo.list_leases_for_apartment(b_apt.id, organization_id=org.id)
        ]
        profiles = self._building_repo.list_allocation_profiles_for_building(building.id, organization_id=org.id)

        bundle = load_building_ledger_bundle(
            building_repo=self._building_repo, ledger_repo=self._ledger_repo, rent_repo=self._rent_repo,
            org_id=org.id, user=user,
            building=building, effective_config=effective_config, scope=scope, apartments=(apt,),
            all_apartments=all_building_apts, all_leases=all_building_leases, leases_by_apt={apt.id: [lease]},
            ownership_apt_ids=frozenset(), profiles=profiles, year=target_year, month=target_month, period_start=period_start,
            period_end=period_end, ref_date=ref_date, currency=currency,
            tenant_payer_ids=my_payer_ids, include_foreign_rent=True,
        )
        rent_shares = bundle.rent_shares_by_apt.get(apt.id, [])
        bundle.rent_shares_by_apt[apt.id] = [row for row in rent_shares if row.charge.currency == currency]

        snap = evaluate_unit_financials(
            apt=apt, apt_leases=(lease,), ctx=bundle, has_unit_ownership=False,
            ledger_repo=self._ledger_repo, include_breakdown=True,
        )

        bills_by_uuid = {b.public_uuid: b for b in bundle.all_bills}
        issued_specific_bills = tuple(
            bill for bill in snap.specific_bills
            if (rec := bills_by_uuid.get(bill.bill_uuid)) is not None
            and rec.status == "issued"
            and rec.collection_mode == "standalone"
        )
        unpaid_cc = snap.unpaid_assessments if common_charges_enabled else ()
        settled_cc = snap.settled_assessments if common_charges_enabled else ()
        cc_due = snap.common_charges_due if common_charges_enabled else _ZERO
        sb_due = quantize_money(
            sum(
                (b.balance_due for b in issued_specific_bills if b.entry_direction != "refund" and b.balance_due > _ZERO),
                _ZERO,
            ),
            currency=currency,
        )
        rent_due = snap.rent_due if snap.rent_due is not None else _ZERO
        total_due = quantize_money(cc_due + sb_due + rent_due, currency=currency)
        overdue_amount = snap.overdue_amount
        if not common_charges_enabled:
            overdue_amount -= sum((row.balance_due for row in snap.unpaid_assessments if row.is_overdue), _ZERO)
        hidden_sb_overdue = sum(
            (
                b.balance_due for b in snap.specific_bills
                if b not in issued_specific_bills and b.entry_direction != "refund" and b.is_overdue
            ),
            _ZERO,
        )
        if hidden_sb_overdue:
            overdue_amount = max(_ZERO, quantize_money(overdue_amount - hidden_sb_overdue, currency=currency))
        instructions = build_payment_instructions(
            self._rent_repo,
            apt, lease, bundle, rent_shares, unpaid_cc, issued_specific_bills, self._resolve_crypto(crypto_service),
            preview=payment_preview,
        )
        copy = instructions[0] if (
            len(instructions) == 1 and instructions[0].status == "ready"
            and instructions[0].currency == currency and instructions[0].amount_due == total_due
        ) else None
        beneficiary_name = copy.beneficiary_name if copy else None
        iban_display = copy.iban_display if copy else None
        iban_masked = copy.iban_masked if copy else None
        payment_reference = (copy.rf_reference or copy.payment_reference) if copy else ""
        last_amount, last_date, last_curr, is_first_payment = resolve_last_payment(
            apt_id=apt.id, lease_id=lease.id, lease_payers=lease_payers, my_payer_ids=my_payer_ids,
            all_payments=bundle.all_payments, all_allocations=bundle.all_allocations, default_currency=currency,
        )

        display_payer_name = self._resolve_tenant_display_name(lease=lease, lease_payers=lease_payers, my_payer_ids=my_payer_ids)

        lang = ui_ctx.accessibility.ui_language
        receipts = (
            payment_receipts(self._ledger_repo, lease, bundle, target_year, target_month, lang)
            if payment_preview is None else ()
        )
        oil_settlements = load_tenant_oil_settlements(
            self._building_repo,
            org_id=org.id,
            building_id=building.id,
            lease_id=lease.id,
            my_payer_ids=my_payer_ids,
            bill_uuid_by_id={b.id: b.public_uuid for b in bundle.all_bills if b.id is not None},
        )
        credit_summaries, earmarked_advances, free_credit_total, restricted_credit_total, earmarked_collected_total = (
            project_tenant_credits_and_advances(
                finance_repo=self._finance_repo,
                rent_repo=self._rent_repo,
                bundle=bundle,
                apt=apt,
                lease=lease,
                my_payer_ids=my_payer_ids,
                unpaid_cc=unpaid_cc,
                specific_bills=issued_specific_bills,
                rent_shares=rent_shares,
                base_currency=currency,
            )
            if payment_preview is None
            else ((), (), quantize_money(_ZERO, currency=currency), quantize_money(_ZERO, currency=currency), quantize_money(_ZERO, currency=currency))
        )
        receipt_pdf_url = f"/api/v2/leases/{lease.public_uuid}/pdf/receipt?year={target_year}&month={target_month}&lang={lang}"
        notice_pdf_url = (
            f"/api/v2/leases/{lease.public_uuid}/pdf/notice?year={target_year}&month={target_month}&lang={lang}"
            if common_charges_enabled
            else None
        )

        return TenantPortalViewModel(
            organization_uuid=org.public_uuid,
            building_uuid=building.public_uuid,
            building_name=building.name,
            apartment_uuid=apt.public_uuid,
            apartment_name=apt.name,
            floor=apt.floor,
            lease_uuid=lease.public_uuid,
            tenant_name=display_payer_name,
            active_role=actor.active_role,
            effective_role="tenant",
            is_magic_link=actor.is_magic_link,
            is_read_only=is_read_only,
            year=target_year,
            month=target_month,
            reference_date=ref_date,
            country_code=effective_config.country_code,
            base_currency=currency,
            reporting_currency=effective_config.reporting_currency,
            billing_model=effective_config.billing_model,
            includes_utilities=building.includes_utilities,
            has_oil_tank=effective_config.has_oil_tank,
            visible_silos=("TENANCY_SILO",),
            trust_banner=TrustBannerViewModel(
                beneficiary_name=beneficiary_name,
                building_name=building.name,
                iban_lock_verified=iban_display is not None,
                iban_masked=iban_masked,
                last_payment_amount=last_amount,
                last_payment_date=last_date,
                last_payment_currency=last_curr,
                is_first_payment=is_first_payment,
            ),
            copy_helpers=CopyHelpersViewModel(
                iban_display=iban_display,
                amount_due=copy.amount_due if copy else _ZERO,
                currency=currency,
                payment_reference=payment_reference,
                beneficiary_name=beneficiary_name,
                can_copy_iban=(iban_display is not None),
                can_copy_amount=copy is not None,
            ),
            payment_instructions=instructions,
            payment_receipts=receipts,
            writable_payer_uuids=tuple(
                payer.public_uuid for payer in lease_payers
                if user is not None and payer.user_id == user.id and payer.id in my_payer_ids
                and not is_read_only and not actor.is_magic_link
            ),
            receipt_pdf_url=receipt_pdf_url,
            notice_pdf_url=notice_pdf_url,
            rent_summary=snap.rent_summary,
            unpaid_period_assessments=unpaid_cc,
            settled_period_assessments=settled_cc,
            specific_bills=issued_specific_bills,
            oil_settlements=oil_settlements,
            credit_summaries=credit_summaries,
            earmarked_advances=earmarked_advances,
            free_credit_total=free_credit_total,
            restricted_credit_total=restricted_credit_total,
            earmarked_advance_collected_total=earmarked_collected_total,
            common_charges_balance_due=cc_due,
            specific_bills_balance_due=sb_due,
            rent_balance_due=rent_due,
            total_balance_due=total_due,
            pending_review_amount=snap.pending_review_amount,
            overdue_amount=overdue_amount,
            has_overdue=overdue_amount > _ZERO or any(
                row.charge.currency != currency and row.balance > _ZERO and row.days_overdue > 0 for row in rent_shares
            ),
            workspace_switcher=ui_ctx.workspace_switcher,
            accessibility=ui_ctx.accessibility,
        )

    def _authorize_single_lease(
        self, *, actor: ActorContext, org_id: int, lease: LeaseRecord | None, building_uuid: str | None, as_of: datetime
    ) -> tuple[BuildingRecord, ApartmentRecord, LeaseRecord, bool]:
        if lease is None or lease.id is None or not lease.is_active:
            raise SiloAccessDeniedError("Target not found.")
        decision = self._policy_engine.evaluate(
            actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease.public_uuid), AccessMode.READ, as_of=as_of
        )
        apt = self._building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org_id)
        if apt is None or apt.id is None or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")
        building = self._building_repo.get_building_by_id(apt.building_id, organization_id=org_id)
        if building is None or building.id is None or not building.is_active:
            raise SiloAccessDeniedError("Target not found.")
        if building_uuid is not None:
            expected = resolve_building_in_org(building_repo=self._building_repo, org_id=org_id, building_uuid=building_uuid)
            if expected.id != building.id:
                raise SiloAccessDeniedError("Target not found.")
        return building, apt, lease, decision.is_read_only

    def _resolve_authorized_tenancy(
        self, *, actor: ActorContext, org_id: int, building_uuid: str | None, lease_uuid: str | None,
        period_start: date, period_end: date, as_of: datetime,
    ) -> tuple[BuildingRecord, ApartmentRecord, LeaseRecord, bool]:
        if lease_uuid is not None:
            try:
                norm_lease_uuid = str(uuid.UUID(lease_uuid.strip()))
            except (ValueError, AttributeError, TypeError) as exc:
                raise SiloAccessDeniedError("Target not found.") from exc
            lease = self._building_repo.get_lease_by_uuid(norm_lease_uuid, organization_id=org_id)
            return self._authorize_single_lease(actor=actor, org_id=org_id, lease=lease, building_uuid=building_uuid, as_of=as_of)

        if actor.is_magic_link and isinstance(actor.magic_link_scope, Mapping):
            ml_type, ml_id = actor.magic_link_scope.get("scope_type"), actor.magic_link_scope.get("scope_id")
            if ml_type == "lease" and isinstance(ml_id, int) and ml_id > 0:
                lease = self._building_repo.get_lease_by_id(ml_id, organization_id=org_id)
                return self._authorize_single_lease(actor=actor, org_id=org_id, lease=lease, building_uuid=building_uuid, as_of=as_of)

        candidate_buildings = (
            [resolve_building_in_org(building_repo=self._building_repo, org_id=org_id, building_uuid=building_uuid)]
            if building_uuid is not None
            else self._building_repo.list_buildings(organization_id=org_id, active_only=True)
        )
        candidates: list[tuple[bool, date, int, BuildingRecord, ApartmentRecord, LeaseRecord, bool]] = []
        for bld in candidate_buildings:
            if bld.id is None or not bld.is_active:
                continue
            for apt in self._building_repo.list_apartments_for_building(bld.id, organization_id=org_id, active_only=True):
                if apt.id is None:
                    continue
                for ls in self._building_repo.list_leases_for_apartment(apt.id, organization_id=org_id):
                    if not ls.is_active or ls.id is None:
                        continue
                    try:
                        dec = self._policy_engine.evaluate(
                            actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=ls.public_uuid), AccessMode.READ, as_of=as_of
                        )
                    except SiloAccessDeniedError:
                        continue
                    overlaps = ls.start_date <= period_end and (ls.end_date is None or ls.end_date >= period_start)
                    candidates.append((overlaps, ls.start_date, ls.id, bld, apt, ls, dec.is_read_only))

        if not candidates:
            raise SiloAccessDeniedError("Target not found.")
        candidates.sort(key=lambda item: (0 if item[0] else 1, -item[1].toordinal(), item[2]))
        _, _, _, best_bld, best_apt, best_lease, best_ro = candidates[0]
        return best_bld, best_apt, best_lease, best_ro

    def _resolve_crypto(self, override: FieldCryptoService | None) -> FieldCryptoService | None:
        if override is not None:
            return override
        if self._crypto_service is not None:
            return self._crypto_service
        try:
            return get_field_crypto_service()
        except CryptoConfigurationError:
            return None

    @staticmethod
    def _resolve_tenant_display_name(
        *, lease: LeaseRecord, lease_payers: list[LeasePayerRecord], my_payer_ids: frozenset[int]
    ) -> str:
        if my_payer_ids:
            active_names = [
                p.payer_name.strip() for p in lease_payers
                if p.is_active and p.id in my_payer_ids and p.payer_name and p.payer_name.strip()
            ]
            if active_names:
                return ", ".join(dict.fromkeys(active_names))
            any_names = [
                p.payer_name.strip() for p in lease_payers
                if p.id in my_payer_ids and p.payer_name and p.payer_name.strip()
            ]
            if any_names:
                return ", ".join(dict.fromkeys(any_names))
        if len(lease_payers) <= 1:
            return lease.tenant_name
        return ""
