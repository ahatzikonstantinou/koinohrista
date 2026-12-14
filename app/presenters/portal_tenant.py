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

from app.domain.building import ApartmentRecord, BuildingRecord, LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.ledger import PaymentAllocationRecord, PaymentRecord
from app.engines import quantize_money
from app.iam.crypto import CryptoConfigurationError, CryptoDecryptionError, FieldCryptoService, get_field_crypto_service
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
from app.presenters._units_assessments import is_owner_active_on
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
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort

_ZERO = Decimal("0.00")

__all__ = [
    "CopyHelpersViewModel",
    "TenantPortalPresenter",
    "TenantPortalViewModel",
    "TrustBannerViewModel",
]


class TrustBannerViewModel(BaseModel):
    """Anti-phishing trust verification banner for the Tenant Portal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    beneficiary_name: str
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
    beneficiary_name: str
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
    receipt_pdf_url: str
    notice_pdf_url: str | None = None
    rent_summary: UnitRentSummaryViewModel | None = None
    unpaid_period_assessments: tuple[UnpaidPeriodAssessmentItem, ...] = ()
    settled_period_assessments: tuple[UnpaidPeriodAssessmentItem, ...] = ()
    specific_bills: tuple[SpecificBillDueItem, ...] = ()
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
        crypto_service: FieldCryptoService | None = None,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._ledger_repo = ledger_repo
        self._policy_engine = policy_engine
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
    ) -> TenantPortalViewModel:
        """Build the ``TENANCY_SILO`` ViewModel with Trust Banner & Copy-Helpers."""
        shell_type, _ = resolve_shell_for_role(actor.active_role, magic_link_scope=actor.magic_link_scope)
        if shell_type != "tenant_portal":
            raise SiloAccessDeniedError("Target not found.")

        now = normalize_utc_datetime(as_of)
        ref_date = now.date()
        target_year, target_month, period_start, period_end = resolve_period_bounds(
            year=year, month=month, reference_date=ref_date
        )

        org, user = resolve_org_and_user(iam_repo=self._iam_repo, actor=actor)
        assert org.id is not None

        building, apt, lease, is_read_only = self._resolve_authorized_tenancy(
            actor=actor, org_id=org.id, building_uuid=building_uuid, lease_uuid=lease_uuid,
            period_start=period_start, period_end=period_end, as_of=now,
        )
        assert building.id is not None and apt.id is not None and lease.id is not None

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
            building_repo=self._building_repo, ledger_repo=self._ledger_repo, org_id=org.id, user=user,
            building=building, effective_config=effective_config, scope=scope, apartments=(apt,),
            all_apartments=all_building_apts, all_leases=all_building_leases, leases_by_apt={apt.id: [lease]},
            profiles=profiles, year=target_year, month=target_month, period_start=period_start,
            period_end=period_end, ref_date=ref_date, currency=currency,
        )

        lease_payers = bundle.payers_by_lease.get(lease.id, [])
        my_payer_ids = self._resolve_my_payer_ids(actor=actor, base_payer_ids=bundle.my_payer_ids, lease_payers=lease_payers)
        if my_payer_ids != bundle.my_payer_ids:
            bundle.my_payer_ids = my_payer_ids

        snap = evaluate_unit_financials(
            apt=apt, apt_leases=(lease,), ctx=bundle, has_unit_ownership=False,
            ledger_repo=self._ledger_repo, include_breakdown=True,
        )

        unpaid_cc = snap.unpaid_assessments if common_charges_enabled else ()
        settled_cc = snap.settled_assessments if common_charges_enabled else ()
        cc_due = snap.common_charges_due if common_charges_enabled else _ZERO
        sb_due = snap.specific_bills_due
        rent_due = snap.rent_due if snap.rent_due is not None else _ZERO
        total_due = quantize_money(cc_due + sb_due + rent_due, decimals=2)

        overdue_cc = sum((a.balance_due for a in unpaid_cc if a.is_overdue), _ZERO) if common_charges_enabled else _ZERO
        overdue_sb = sum((b.balance_due for b in snap.specific_bills if b.is_overdue), _ZERO)
        rent_is_overdue = (
            snap.rent_summary is not None
            and snap.rent_summary.balance_due > _ZERO
            and (target_year, target_month) < (ref_date.year, ref_date.month)
        )
        overdue_rent = snap.rent_summary.balance_due if (rent_is_overdue and snap.rent_summary is not None) else _ZERO
        overdue_amount = quantize_money(overdue_cc + overdue_sb + overdue_rent, decimals=2)

        owner_ref_date = period_end if period_end < ref_date else ref_date
        active_owners = [
            o for o in bundle.owners_by_apt.get(apt.id, ())
            if is_owner_active_on(o, owner_ref_date) and o.ownership_type != "bare_ownership"
        ]
        beneficiary_name = self._resolve_beneficiary_name(building=building, active_owners=active_owners)
        iban_lock_verified, iban_masked, iban_display = self._resolve_iban_state(
            building=building, active_owners=active_owners, crypto_service=self._resolve_crypto(crypto_service)
        )
        last_amount, last_date, last_curr, is_first_payment = self._resolve_last_payment(
            apt_id=apt.id, lease_id=lease.id, lease_payers=lease_payers, my_payer_ids=my_payer_ids,
            all_payments=bundle.all_payments, all_allocations=bundle.all_allocations, default_currency=currency,
        )

        display_payer_name = self._resolve_tenant_display_name(lease=lease, lease_payers=lease_payers, my_payer_ids=my_payer_ids)
        payment_reference = f"{building.name} - {apt.name} - {target_year:04d}-{target_month:02d}"
        if my_payer_ids and display_payer_name != lease.tenant_name:
            payment_reference = f"{payment_reference} ({display_payer_name})"

        lang = ui_ctx.accessibility.ui_language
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
                iban_lock_verified=iban_lock_verified,
                iban_masked=iban_masked,
                last_payment_amount=last_amount,
                last_payment_date=last_date,
                last_payment_currency=last_curr,
                is_first_payment=is_first_payment,
            ),
            copy_helpers=CopyHelpersViewModel(
                iban_display=iban_display,
                amount_due=total_due,
                currency=currency,
                payment_reference=payment_reference,
                beneficiary_name=beneficiary_name,
                can_copy_iban=(iban_display is not None),
                can_copy_amount=(total_due > _ZERO),
            ),
            receipt_pdf_url=receipt_pdf_url,
            notice_pdf_url=notice_pdf_url,
            rent_summary=snap.rent_summary,
            unpaid_period_assessments=unpaid_cc,
            settled_period_assessments=settled_cc,
            specific_bills=snap.specific_bills,
            common_charges_balance_due=cc_due,
            specific_bills_balance_due=sb_due,
            rent_balance_due=rent_due,
            total_balance_due=total_due,
            pending_review_amount=snap.pending_review_amount,
            overdue_amount=overdue_amount,
            has_overdue=any(a.is_overdue for a in unpaid_cc) or any(b.is_overdue for b in snap.specific_bills) or rent_is_overdue,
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
    def _resolve_my_payer_ids(
        *, actor: ActorContext, base_payer_ids: frozenset[int], lease_payers: list[LeasePayerRecord]
    ) -> frozenset[int]:
        if base_payer_ids or not actor.is_magic_link or not isinstance(actor.magic_link_scope, Mapping):
            return base_payer_ids
        perms = actor.magic_link_scope.get("permissions")
        if not isinstance(perms, Mapping):
            return base_payer_ids
        lp_id, lp_uuid = perms.get("lease_payer_id"), perms.get("lease_payer_uuid")
        matched = {
            lp.id for lp in lease_payers
            if lp.id is not None and lp.is_active
            and ((isinstance(lp_id, int) and lp.id == lp_id) or (isinstance(lp_uuid, str) and lp.public_uuid == lp_uuid))
        }
        return frozenset(matched) if matched else base_payer_ids

    @staticmethod
    def _resolve_beneficiary_name(*, building: BuildingRecord, active_owners: list[UnitOwnerRecord]) -> str:
        if building.beneficiary_name and building.beneficiary_name.strip():
            return building.beneficiary_name.strip()
        owner_names = [o.owner_name.strip() for o in active_owners if o.owner_name and o.owner_name.strip()]
        return ", ".join(dict.fromkeys(owner_names)) if owner_names else building.name

    @staticmethod
    def _resolve_iban_state(
        *, building: BuildingRecord, active_owners: list[UnitOwnerRecord], crypto_service: FieldCryptoService | None
    ) -> tuple[bool, str | None, str | None]:
        enc_token, expected_hmac = building.iban_encrypted, building.iban_hmac
        if not enc_token and not expected_hmac:
            owner_pairs = [
                (o.payout_iban_encrypted, o.payout_iban_hmac)
                for o in active_owners
                if o.payout_iban_encrypted or o.payout_iban_hmac
            ]
            if len(owner_pairs) == 1:
                enc_token, expected_hmac = owner_pairs[0]
        if not enc_token or not expected_hmac or crypto_service is None:
            return False, None, None
        try:
            plaintext = crypto_service.decrypt_iban(enc_token)
            if not crypto_service.verify_iban_hmac(plaintext, expected_hmac):
                return False, None, None
            normalized = crypto_service.normalize_iban(plaintext)
            return True, crypto_service.mask_iban(normalized), normalized
        except (CryptoDecryptionError, ValueError):
            return False, None, None

    @staticmethod
    def _resolve_last_payment(
        *, apt_id: int, lease_id: int, lease_payers: list[LeasePayerRecord], my_payer_ids: frozenset[int],
        all_payments: list[PaymentRecord], all_allocations: list[PaymentAllocationRecord], default_currency: str,
    ) -> tuple[Decimal | None, date | None, str | None, bool]:
        alloc_payer_by_pmt: dict[int, set[int]] = {}
        for alloc in all_allocations:
            if alloc.lease_payer_id is not None:
                alloc_payer_by_pmt.setdefault(alloc.payment_id, set()).add(alloc.lease_payer_id)

        active_payers = [p for p in lease_payers if p.is_active]
        restrict = bool(my_payer_ids) and any(p.id in my_payer_ids for p in active_payers if p.id is not None)
        single_payer = len(active_payers) == 1
        eligible: list[PaymentRecord] = []
        for pmt in all_payments:
            if pmt.apartment_id != apt_id or pmt.lease_id != lease_id or pmt.payer_type == "owner" or pmt.verification_status != "verified":
                continue
            if restrict:
                if pmt.lease_payer_id is not None:
                    if pmt.lease_payer_id not in my_payer_ids:
                        continue
                else:
                    alloc_payers = alloc_payer_by_pmt.get(pmt.id, set()) if pmt.id is not None else set()
                    if alloc_payers:
                        if not (alloc_payers & my_payer_ids):
                            continue
                    elif not single_payer:
                        continue
            eligible.append(pmt)
        if not eligible:
            return None, None, None, True
        latest = max(eligible, key=lambda p: (p.payment_date, p.id or 0))
        return quantize_money(latest.amount_base, decimals=2), latest.payment_date, latest.base_currency or default_currency, False

    @staticmethod
    def _resolve_tenant_display_name(
        *, lease: LeaseRecord, lease_payers: list[LeasePayerRecord], my_payer_ids: frozenset[int]
    ) -> str:
        if my_payer_ids:
            names = [p.payer_name.strip() for p in lease_payers if p.is_active and p.id in my_payer_ids and p.payer_name and p.payer_name.strip()]
            if names:
                return ", ".join(dict.fromkeys(names))
        return lease.tenant_name
