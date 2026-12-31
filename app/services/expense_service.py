"""Hexagonal service for unified Expense Bills (CRUD, draft/issue, recurring, 1-to-N split & Silo-guarded receipts).

Enforces 3-Silo RBAC + Zero Enumeration:
- ``BUILDING_SILO`` for building-silo expenses (common charges, profiles, tenant oil).
- ``OWNERSHIP_SILO`` for ownership-silo standalone expenses tied to a unit owner.
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services import _expense_manual as _manual
from app.domain.building import AllocationProfileRecord, ApartmentRecord, BuildingRecord, MeterReadingSnapshotRecord
from app.domain.iam import IamAuditLogRecord, IamOrganizationRecord, IamUserRecord
from app.domain.ledger import ExpenseBillRecord, FinancialRelationshipKey
from app.engines._billing_rules import validate_expense_bill
from app.engines._common import EngineValidationError
from app.engines.allocation_engine import MeterReplacement
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort
from app.services import _expense_allocations as _ea, _expense_files as _f, provider_payments as _pp
from app.services._expense_files import (
    ExpenseConflictError, ExpenseReceiptDownload, ExpenseSplitLineSpec,
    ExpenseSplitResult, ExpenseValidationError, ExpenseView,
)
from app.services._property_auth import ensure_utc, normalize_uuid_or_404, resolve_org_and_user
from app.services._property_helpers import UNSET
from app.services.meter_service import (
    MeteredAllocationPreview, MeterService, authorize_building_meter_op, create_and_snapshot_metered_expense,
)
from app.services.provider_payments import ProviderPaymentSummary, ProviderPaymentView

_ZERO_MONEY = Decimal("0.00")


class ExpenseService:
    """Hexagonal service for expense bill CRUD, recurring generation, 1-to-N split & receipts."""

    def __init__(
        self, *, ledger_repo: LedgerRepositoryPort, building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort, finance_repo: FinanceLedgerRepositoryPort | None = None,
        policy_engine: SiloPolicyEngine | None = None, data_dir: Path | str | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._ledger_repo = ledger_repo
        self._building_repo = building_repo
        self._iam_repo = iam_repo
        self._finance_repo = finance_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
        self._data_dir = Path(data_dir) if data_dir is not None else _f.default_receipts_data_dir()
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utcnow
        self._meter_service = MeterService(building_repo=building_repo)

    def _now(self) -> datetime: return ensure_utc(self._now_fn())

    def _audit(self, *, org_id: int, user_id: int | None, action: str, entity_uuid: str, ip: str | None = None, old_val: dict[str, Any] | None = None, new_val: dict[str, Any] | None = None) -> None:
        self._iam_repo.append_audit_log(IamAuditLogRecord(organization_id=org_id, actor_user_id=user_id, ip_address=ip, action=action, entity_type="expense_bill", entity_uuid=entity_uuid, old_value_json=old_val, new_value_json=new_val))

    def _require_building(self, org_id: int, building_uuid: str) -> BuildingRecord:
        bld = self._building_repo.get_building_by_uuid(normalize_uuid_or_404(building_uuid), organization_id=org_id)
        if bld is None or bld.id is None or not bld.is_active: raise SiloAccessDeniedError("Target not found.")
        return bld

    def _require_apartment(self, org_id: int, building: BuildingRecord, apartment_uuid: str) -> ApartmentRecord:
        apt = self._building_repo.get_apartment_by_uuid(normalize_uuid_or_404(apartment_uuid), organization_id=org_id)
        if apt is None or apt.id is None or not apt.is_active or apt.building_id != building.id: raise SiloAccessDeniedError("Target not found.")
        return apt

    def _require_profile(self, org_id: int, building: BuildingRecord, profile_uuid: str) -> AllocationProfileRecord:
        prof = self._building_repo.get_allocation_profile_by_uuid(normalize_uuid_or_404(profile_uuid), organization_id=org_id)
        if prof is None or prof.id is None or prof.building_id != building.id: raise SiloAccessDeniedError("Target not found.")
        return prof

    def _profile_uuid(self, org_id: int, building_id: int, profile_id: int | None) -> str | None:
        return None if profile_id is None else next((p.public_uuid for p in self._building_repo.list_allocation_profiles_for_building(building_id, organization_id=org_id) if p.id == profile_id), None)

    def _load_bill_context(
        self, actor: ActorContext, expense_uuid: str, *, mode: AccessMode, ip_address: str | None
    ) -> tuple[IamOrganizationRecord, IamUserRecord, ExpenseBillRecord, BuildingRecord, ApartmentRecord | None, DataSilo, datetime]:
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        bill = self._ledger_repo.get_expense_bill_by_uuid(normalize_uuid_or_404(expense_uuid), organization_id=org.id)
        if bill is None or bill.id is None:
            raise SiloAccessDeniedError("Target not found.")
        bld = self._building_repo.get_building_by_id(bill.building_id, organization_id=org.id)
        if bld is None or bld.id is None or not bld.is_active:
            raise SiloAccessDeniedError("Target not found.")
        apt = self._building_repo.get_apartment_by_id(bill.apartment_id, organization_id=org.id) if bill.apartment_id is not None else None
        if bill.apartment_id is not None and (apt is None or apt.id is None or apt.building_id != bld.id):
            raise SiloAccessDeniedError("Target not found.")

        silo = DataSilo.BUILDING_SILO if _f.is_building_silo_bill(bill) else DataSilo.OWNERSHIP_SILO
        target = PolicyTarget(building_uuid=bld.public_uuid) if silo == DataSilo.BUILDING_SILO else PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid if apt else None)
        _f.authorize_expense_silo(
            actor=actor, org=org, user=user, role=role, silo=silo, target=target, mode=mode,
            iam_repo=self._iam_repo, policy_engine=self._policy_engine, now=now, ip_address=ip_address,
        )
        return org, user, bill, bld, apt, silo, now

    def _validate_and_attach_statement(self, *, bill: ExpenseBillRecord, ref_date: date, org_id: int, building_id: int) -> ExpenseBillRecord:
        try:
            validate_expense_bill(bill, reference_date=ref_date)
        except EngineValidationError as exc:
            raise ExpenseValidationError(str(exc)) from exc
        if bill.collection_mode == "common_charges":
            stmt = self._ledger_repo.get_or_create_statement(
                building_id, bill.billing_year, bill.billing_month, organization_id=org_id, currency=bill.base_currency
            )
            return replace(bill, common_charge_statement_id=stmt.id)
        return replace(bill, common_charge_statement_id=None)

    def _can_read_silo(
        self, actor: ActorContext, org: IamOrganizationRecord, user: IamUserRecord, role: str,
        silo: DataSilo, target: PolicyTarget, now: datetime, ip_address: str | None,
    ) -> bool:
        try:
            _f.authorize_expense_silo(
                actor=actor, org=org, user=user, role=role, silo=silo, target=target, mode=AccessMode.READ,
                iam_repo=self._iam_repo, policy_engine=self._policy_engine, now=now, ip_address=ip_address,
            )
            return True
        except SiloAccessDeniedError:
            return False

    def list_expenses(
        self, actor: ActorContext, *, building_uuid: str, year: int | None = None, month: int | None = None,
        bill_type: str | None = None, collection_mode: str | None = None, future_only: bool = False,
        unpaid_provider_only: bool = False, apartment_uuid: str | None = None, ip_address: str | None = None,
    ) -> list[ExpenseView]:
        """List Silo-filtered expense bills for a building."""
        if bill_type is not None and bill_type not in ("common_charge", "specific_bill"):
            raise ExpenseValidationError(f"Unsupported bill_type filter {bill_type!r}.")
        if collection_mode is not None and collection_mode not in ("common_charges", "standalone"):
            raise ExpenseValidationError(f"Unsupported collection_mode filter {collection_mode!r}.")
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        bld = self._require_building(org.id, building_uuid)
        assert bld.id is not None

        apartments = self._building_repo.list_apartments_for_building(bld.id, organization_id=org.id, active_only=False)
        profiles = self._building_repo.list_allocation_profiles_for_building(bld.id, organization_id=org.id)
        apt_uuid_by_id = {a.id: a.public_uuid for a in apartments if a.id is not None}
        prof_uuid_by_id = {p.id: p.public_uuid for p in profiles if p.id is not None}
        filter_apt = self._require_apartment(org.id, bld, apartment_uuid) if apartment_uuid is not None else None

        has_building_read = self._can_read_silo(
            actor, org, user, role, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld.public_uuid), now, ip_address
        )
        ownership_apt_ids = {
            apt.id for apt in ([filter_apt] if filter_apt is not None else [a for a in apartments if a.is_active])
            if apt.id is not None and self._can_read_silo(
                actor, org, user, role, DataSilo.OWNERSHIP_SILO,
                PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid), now, ip_address,
            )
        }
        if not has_building_read and not ownership_apt_ids:
            raise SiloAccessDeniedError("Target not found.")

        raw_bills = (
            self._ledger_repo.list_future_expense_bills(bld.id, as_of_date=now.date(), organization_id=org.id)
            if future_only
            else self._ledger_repo.list_expense_bills(
                bld.id, billing_year=year, billing_month=month,
                apartment_id=filter_apt.id if filter_apt is not None else None, organization_id=org.id,
            )
        )
        views = _f.filter_and_project_expenses(
            raw_bills=raw_bills, building_uuid=bld.public_uuid, year=year, month=month,
            filter_apt_id=filter_apt.id if filter_apt is not None else None, bill_type=bill_type,
            collection_mode=collection_mode, unpaid_provider_only=unpaid_provider_only,
            has_building_read=has_building_read, ownership_apt_ids=ownership_apt_ids,
            apt_uuid_by_id=apt_uuid_by_id, prof_uuid_by_id=prof_uuid_by_id,
        )
        return _ea.enrich_expense_views(views=views, ledger_repo=self._ledger_repo, building_repo=self._building_repo, org_id=org.id)

    def get_expense(self, actor: ActorContext, expense_uuid: str, *, ip_address: str | None = None) -> ExpenseView:
        """Fetch a single expense bill within its Silo."""
        org, _, bill, bld, apt, _, _ = self._load_bill_context(actor, expense_uuid, mode=AccessMode.READ, ip_address=ip_address)
        assert org.id is not None and bld.id is not None
        view = ExpenseView(
            bill=bill, building_uuid=bld.public_uuid,
            apartment_uuid=apt.public_uuid if apt is not None else None,
            allocation_profile_uuid=self._profile_uuid(org.id, bld.id, bill.allocation_profile_id),
        )
        return _ea.enrich_expense_views(views=[view], ledger_repo=self._ledger_repo, building_repo=self._building_repo, org_id=org.id)[0]

    def create_expense(
        self, actor: ActorContext, *, building_uuid: str, title: str, billing_year: int, billing_month: int,
        amount_base: Decimal | int | str | float, currency: str | None = None, payer_responsibility: str = "tenant",
        collection_mode: str | None = None, status: str = "issued", silo: str | None = None,
        beneficiary_unit_owner_uuid: str | None = None, category: str | None = None,
        bill_type: str | None = None, include_in_monthly_sheet: bool | None = None,
        apartment_uuid: str | None = None, allocation_profile_uuid: str | None = None, lease_uuid: str | None = None,
        bill_date: date | None = None, due_date: date | None = None, reminder_start_date: date | None = None,
        provider_paid_date: date | None = None, notes: str | None = None, ip_address: str | None = None,
        manual_amounts: Mapping[str, Decimal] | None = None,
    ) -> ExpenseView:
        """Create a unified expense bill (draft or issued) in ``BUILDING_SILO`` or ``OWNERSHIP_SILO``."""
        del category  # Removed from unified schema; accepted only for router compatibility until Step 35.
        if status not in ("draft", "issued"):
            raise ExpenseValidationError(f"Unsupported expense status {status!r}; expected 'draft' or 'issued'.")
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        now = self._now()
        bld = self._require_building(org.id, building_uuid)
        assert bld.id is not None
        apt = self._require_apartment(org.id, bld, apartment_uuid) if apartment_uuid is not None else None
        prof = self._require_profile(org.id, bld, allocation_profile_uuid) if allocation_profile_uuid is not None else None
        mode, resolved_silo = _f.resolve_bill_collection_mode(
            collection_mode=collection_mode, bill_type=bill_type, include_in_monthly_sheet=include_in_monthly_sheet,
            profile=prof, apartment=apt, silo=silo, has_manual_amounts=manual_amounts is not None,
        )
        if mode == "common_charges" and lease_uuid is not None:
            raise ExpenseValidationError("common_charges bills cannot specify a lease_uuid.")
        silo_enum = DataSilo.BUILDING_SILO if resolved_silo == "building" else DataSilo.OWNERSHIP_SILO
        target = PolicyTarget(building_uuid=bld.public_uuid) if silo_enum == DataSilo.BUILDING_SILO else PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid if apt else None)
        _f.authorize_expense_silo(actor=actor, org=org, user=user, role=role, silo=silo_enum, target=target, mode=AccessMode.WRITE, iam_repo=self._iam_repo, policy_engine=self._policy_engine, now=now, ip_address=ip_address)
        ben_type, ben_owner_id = _manual.resolve_expense_beneficiary(self._building_repo, org_id=org.id, apartment=apt, resolved_silo=resolved_silo, beneficiary_unit_owner_uuid=beneficiary_unit_owner_uuid)
        parsed_amount = _f.parse_positive_money(amount_base, field_name="amount_base")
        base_curr = _f.normalize_currency(currency, default=bld.base_currency, field_name="currency")
        manual_amounts = _manual.validate_manual_amounts(
            manual_amounts, apartments=self._building_repo.list_apartments_for_building(bld.id, organization_id=org.id)
            if manual_amounts is not None else (), mode=mode, silo=resolved_silo,
            has_target=any(value is not None for value in (apt, prof, lease_uuid)), total=parsed_amount, currency=base_curr,
        )
        lease = _ea.resolve_bill_lease(building_repo=self._building_repo, org_id=org.id, apartment=apt, payer_responsibility=payer_responsibility, bill_date=bill_date, billing_year=billing_year, billing_month=billing_month, lease_uuid=lease_uuid) if (mode == "standalone" and apt is not None) else None
        candidate = ExpenseBillRecord(
            organization_id=org.id, building_id=bld.id, apartment_id=apt.id if apt else None,
            lease_id=lease.id if lease else None, allocation_profile_id=prof.id if prof else None,
            title=_f.clean_required_str(title, max_len=200, field_name="title"),
            payer_responsibility=payer_responsibility, collection_mode=mode, status=status,
            issued_at=now if status == "issued" else None, silo=resolved_silo,
            beneficiary_type=ben_type, beneficiary_unit_owner_id=ben_owner_id,
            billing_year=billing_year, billing_month=billing_month, bill_date=bill_date, due_date=due_date,
            reminder_start_date=reminder_start_date, provider_paid_date=provider_paid_date,
            currency_original=base_curr, amount_original=parsed_amount, base_currency=base_curr, amount_base=parsed_amount,
            notes=_f.clean_optional_str(notes, max_len=2000, field_name="notes"), manual_amounts=manual_amounts,
        )
        prepared = self._validate_and_attach_statement(bill=candidate, ref_date=now.date(), org_id=org.id, building_id=bld.id)
        if status == "draft":
            prepared = replace(prepared, common_charge_statement_id=None)
        created = self._ledger_repo.create_expense_bill(prepared)
        allocs = _ea.sync_bill_expense_allocations(ledger_repo=self._ledger_repo, building_repo=self._building_repo, org_id=org.id, bill=created, explicit_lease_requested=lease_uuid is not None) if (status == "issued" and mode == "standalone") else ()
        self._audit(org_id=org.id, user_id=user.id, action="expense_bill_created", entity_uuid=created.public_uuid, ip=ip_address, new_val={"building_uuid": bld.public_uuid, "collection_mode": mode, "status": status, "amount_base": f"{created.amount_base:.2f}"})
        return ExpenseView(bill=created, building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid if apt else None, allocation_profile_uuid=prof.public_uuid if prof else None, lease_uuid=lease.public_uuid if lease else None, allocations=allocs)

    def issue_expense(self, actor: ActorContext, expense_uuid: str, *, ip_address: str | None = None) -> ExpenseView:
        """Issue a draft expense bill, locking its ``collection_mode`` and creating receivables/statement link."""
        org, user, bill, bld, apt, _, now = self._load_bill_context(actor, expense_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None and bld.id is not None and bill.id is not None
        if bill.status != "draft":
            raise ExpenseConflictError(f"Cannot issue expense bill in status {bill.status!r}.")
        _ea.guard_advance_link(self._ledger_repo, bill)
        issued_candidate = self._validate_and_attach_statement(bill=replace(bill, status="issued", issued_at=now), ref_date=now.date(), org_id=org.id, building_id=bld.id)
        updated = self._ledger_repo.update_expense_bill(issued_candidate, organization_id=org.id)
        if updated is None: raise SiloAccessDeniedError("Target not found.")
        allocs = _ea.sync_bill_expense_allocations(ledger_repo=self._ledger_repo, building_repo=self._building_repo, org_id=org.id, bill=updated) if updated.collection_mode == "standalone" else ()
        self._audit(org_id=org.id, user_id=user.id, action="expense_bill_issued", entity_uuid=updated.public_uuid, ip=ip_address, old_val={"status": "draft"}, new_val={"status": "issued", "collection_mode": updated.collection_mode, "amount_base": f"{updated.amount_base:.2f}"})
        view = ExpenseView(bill=updated, building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid if apt else None, allocation_profile_uuid=self._profile_uuid(org.id, bld.id, updated.allocation_profile_id), allocations=allocs)
        return _ea.enrich_expense_views(views=[view], ledger_repo=self._ledger_repo, building_repo=self._building_repo, org_id=org.id)[0]

    def update_expense(
        self, actor: ActorContext, expense_uuid: str, *, apartment_uuid: str | None | object = UNSET,
        allocation_profile_uuid: str | None | object = UNSET, lease_uuid: str | None | object = UNSET,
        title: str | object = UNSET, category: str | object = UNSET, collection_mode: str | object = UNSET,
        billing_year: int | object = UNSET, billing_month: int | object = UNSET,
        amount_base: Decimal | int | str | float | object = UNSET, payer_responsibility: str | object = UNSET,
        bill_type: str | object = UNSET, include_in_monthly_sheet: bool | object = UNSET,
        bill_date: date | None | object = UNSET, due_date: date | None | object = UNSET,
        reminder_start_date: date | None | object = UNSET, provider_paid_date: date | None | object = UNSET,
        notes: str | None | object = UNSET, manual_override: bool | object = UNSET, ip_address: str | None = None,
        manual_amounts: Mapping[str, Decimal] | None | object = UNSET,
    ) -> ExpenseView:
        """Update an existing expense bill within its Silo; ``collection_mode`` may only change while ``draft``."""
        del category
        org, user, bill, bld, current_apt, silo, now = self._load_bill_context(actor, expense_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        _ea.guard_advance_link(self._ledger_repo, bill)
        assert org.id is not None and user.id is not None and bld.id is not None and bill.id is not None
        is_oil_linked = _ea.guard_linked_oil_purchase_update(building_repo=self._building_repo, org_id=org.id, bld=bld, bill=bill, collection_mode=collection_mode, amount_base=amount_base, apartment_uuid=apartment_uuid, allocation_profile_uuid=allocation_profile_uuid, require_apartment_fn=self._require_apartment, require_profile_fn=self._require_profile)
        next_mode = bill.collection_mode
        if collection_mode is not UNSET and collection_mode != bill.collection_mode:
            if bill.status != "draft":
                raise ExpenseValidationError("Cannot change collection_mode after issuance.")
            if collection_mode not in ("common_charges", "standalone"):
                raise ExpenseValidationError(f"Unsupported collection_mode {collection_mode!r}.")
            if bill.silo == "ownership" and collection_mode != "standalone":
                raise ExpenseValidationError("Ownership-silo expenses must use collection_mode='standalone'.")
            next_mode = str(collection_mode)
        next_apt, next_prof_id, next_amount = _ea.resolve_updated_bill_targets(
            ledger_repo=self._ledger_repo, org_id=org.id, bld=bld, bill=bill, current_apt=current_apt, silo=silo,
            apartment_uuid=apartment_uuid, allocation_profile_uuid=allocation_profile_uuid, amount_base=amount_base,
            bill_type=bill_type, include_in_monthly_sheet=include_in_monthly_sheet,
            require_apartment_fn=self._require_apartment, require_profile_fn=self._require_profile,
        )
        next_manual = bill.manual_amounts if manual_amounts is UNSET else manual_amounts
        if next_manual is not None and bill.origin_type != "manual":
            raise ExpenseValidationError("This expense has a dedicated allocation workflow.")
        next_manual = _manual.validate_manual_amounts(
            next_manual, apartments=self._building_repo.list_apartments_for_building(bld.id, organization_id=org.id, active_only=False)
            if next_manual is not None else (), mode=next_mode, silo=bill.silo,
            has_target=next_apt is not None or next_prof_id is not None, total=next_amount, currency=bill.base_currency,
        )
        candidate = _ea.build_updated_bill_candidate(
            building_repo=self._building_repo, org_id=org.id, bill=bill, next_apt=next_apt, next_prof_id=next_prof_id,
            next_mode=next_mode, next_amount=next_amount, lease_uuid=lease_uuid, title=title,
            billing_year=billing_year, billing_month=billing_month, payer_responsibility=payer_responsibility,
            bill_date=bill_date, due_date=due_date, reminder_start_date=reminder_start_date,
            provider_paid_date=provider_paid_date, notes=notes, manual_override=manual_override, manual_amounts=next_manual,
        )
        prepared = self._validate_and_attach_statement(bill=candidate, ref_date=now.date(), org_id=org.id, building_id=bld.id)
        if prepared.status == "draft":
            prepared = replace(prepared, common_charge_statement_id=None)
        updated = self._ledger_repo.update_expense_bill(prepared, organization_id=org.id)
        if updated is None: raise SiloAccessDeniedError("Target not found.")
        if not is_oil_linked and updated.collection_mode == "standalone" and (updated.status == "issued" or updated.origin_type in _ea.OIL_ORIGIN_TYPES):
            _ea.sync_bill_expense_allocations(ledger_repo=self._ledger_repo, building_repo=self._building_repo, org_id=org.id, bill=updated, explicit_lease_requested=(lease_uuid is not UNSET and lease_uuid is not None))
        new_audit: dict[str, Any] = {"amount_base": f"{updated.amount_base:.2f}", "title": updated.title, "collection_mode": updated.collection_mode, "status": updated.status}
        if updated.manual_override and updated.origin_type in _ea.OIL_ORIGIN_TYPES:
            new_audit.update({"manual_override": True, "warning": _ea.DESYNC_WARNING})
        self._audit(org_id=org.id, user_id=user.id, action="expense_bill_updated", entity_uuid=updated.public_uuid, ip=ip_address, old_val={"amount_base": f"{bill.amount_base:.2f}", "title": bill.title}, new_val=new_audit)
        view = ExpenseView(bill=updated, building_uuid=bld.public_uuid, apartment_uuid=next_apt.public_uuid if next_apt else None, allocation_profile_uuid=self._profile_uuid(org.id, bld.id, updated.allocation_profile_id))
        return _ea.enrich_expense_views(views=[view], ledger_repo=self._ledger_repo, building_repo=self._building_repo, org_id=org.id)[0]

    def delete_expense(self, actor: ActorContext, expense_uuid: str, *, ip_address: str | None = None) -> bool:
        """Delete an expense bill when no payment allocations reference it."""
        org, user, bill, bld, _, _, _ = self._load_bill_context(actor, expense_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None and bld.id is not None and bill.id is not None
        _ea.guard_advance_link(self._ledger_repo, bill)
        _ea.check_bill_delete_allowed(ledger_repo=self._ledger_repo, org_id=org.id, bill=bill, building_repo=self._building_repo)
        if not self._ledger_repo.delete_expense_bill(bill.public_uuid, organization_id=org.id):
            raise SiloAccessDeniedError("Target not found.")
        _f.cleanup_unreferenced_receipt(data_dir=self._data_dir, ledger_repo=self._ledger_repo, organization_id=org.id, building_id=bld.id, receipt_rel_path=bill.receipt_document_path)
        self._audit(org_id=org.id, user_id=user.id, action="expense_bill_deleted", entity_uuid=bill.public_uuid, ip=ip_address, old_val={"title": bill.title, "amount_base": f"{bill.amount_base:.2f}"})
        return True

    def generate_recurring(self, actor: ActorContext, *, source_expense_uuid: str, interval_months: int = 1, end_year: int, end_month: int, ip_address: str | None = None) -> list[ExpenseView]:
        """Batch-generate future recurring expense bills from a source bill via ``generate_recurring_expenses``."""
        org, user, source_bill, bld, source_apt, _, now = self._load_bill_context(actor, source_expense_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None and bld.id is not None
        generated = _f.build_recurring_occurrences(source_bill=source_bill, interval_months=interval_months, end_year=end_year, end_month=end_month, ref_date=now.date(), existing_bills=self._ledger_repo.list_expense_bills(bld.id, organization_id=org.id))
        prof_uuid_by_id = {p.id: p.public_uuid for p in self._building_repo.list_allocation_profiles_for_building(bld.id, organization_id=org.id) if p.id is not None}
        created_views: list[ExpenseView] = []
        for candidate in generated:
            created = self._ledger_repo.create_expense_bill(self._validate_and_attach_statement(bill=candidate, ref_date=now.date(), org_id=org.id, building_id=bld.id))
            created_views.append(ExpenseView(bill=created, building_uuid=bld.public_uuid, apartment_uuid=source_apt.public_uuid if source_apt else None, allocation_profile_uuid=prof_uuid_by_id.get(created.allocation_profile_id) if created.allocation_profile_id else None))
        self._audit(org_id=org.id, user_id=user.id, action="expense_recurring_generated", entity_uuid=source_bill.public_uuid, ip=ip_address, new_val={"created_count": len(created_views), "created_uuids": [v.bill.public_uuid for v in created_views]})
        return created_views

    def split_expense(self, actor: ActorContext, *, expense_uuid: str, lines: Sequence[ExpenseSplitLineSpec | Mapping[str, Any]], ip_address: str | None = None) -> ExpenseSplitResult:
        """Split an existing expense bill 1-to-N strictly within the same Silo and exact Decimal sum."""
        if len(lines) < 2 or len(lines) > 50:
            raise ExpenseValidationError("Splitting an expense requires between 2 and 50 target lines.")
        org, user, source_bill, bld, source_apt, silo, now = self._load_bill_context(actor, expense_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        if source_bill.manual_amounts is not None:
            raise ExpenseValidationError("Edit the manual allocation on the existing expense.")
        _ea.guard_advance_link(self._ledger_repo, source_bill)
        assert org.id is not None and user.id is not None and bld.id is not None and source_bill.id is not None
        if self._ledger_repo.list_allocations_for_target(expense_bill_id=source_bill.id, organization_id=org.id):
            raise ExpenseConflictError("Cannot split an expense bill that has payment allocations.")
        _ea.guard_oil_bill_immutable(source_bill, action="split")
        expected_total, prepared_records = _f.prepare_split_records(org_id=org.id, building=bld, source_bill=source_bill, source_apt=source_apt, silo=silo, lines=lines, ref_date=now.date(), require_apartment_fn=self._require_apartment, require_profile_fn=self._require_profile)
        created_views: list[ExpenseView] = []
        created_uuids: list[str] = []
        try:
            for candidate, apt_uuid, prof_uuid in prepared_records:
                if candidate.collection_mode == "standalone" and source_bill.lease_id is not None:
                    candidate = replace(candidate, lease_id=source_bill.lease_id)
                created = self._ledger_repo.create_expense_bill(candidate)
                created_uuids.append(created.public_uuid)
                allocs = _ea.sync_bill_expense_allocations(ledger_repo=self._ledger_repo, building_repo=self._building_repo, org_id=org.id, bill=created) if (created.collection_mode == "standalone" and created.status == "issued") else ()
                created_views.append(ExpenseView(bill=created, building_uuid=bld.public_uuid, apartment_uuid=apt_uuid, allocation_profile_uuid=prof_uuid, allocations=allocs))
            if not self._ledger_repo.delete_expense_bill(source_bill.public_uuid, organization_id=org.id):
                raise SiloAccessDeniedError("Target not found.")
        except Exception:
            for uuid_to_clean in created_uuids: self._ledger_repo.delete_expense_bill(uuid_to_clean, organization_id=org.id)
            raise
        self._audit(org_id=org.id, user_id=user.id, action="expense_bill_split", entity_uuid=source_bill.public_uuid, ip=ip_address, old_val={"title": source_bill.title, "amount_base": f"{expected_total:.2f}"}, new_val={"created_uuids": created_uuids, "total_amount": f"{expected_total:.2f}"})
        return ExpenseSplitResult(source_expense_uuid=source_bill.public_uuid, source_deleted=True, created_expenses=tuple(created_views))

    def upload_receipt(self, actor: ActorContext, *, expense_uuid: str, file_bytes: bytes, filename: str | None = None, declared_content_type: str | None = None, ip_address: str | None = None) -> ExpenseView:
        """Sanitize and attach a receipt (PDF/JPEG/PNG <= 5 MB) to an expense bill within its Silo."""
        org, user, bill, bld, apt, _, _ = self._load_bill_context(actor, expense_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None and bld.id is not None
        old_path = bill.receipt_document_path
        rel_path, guard = _f.store_expense_receipt(data_dir=self._data_dir, organization_id=org.id, building_id=bld.id, expense_uuid=bill.public_uuid, file_bytes=file_bytes, filename=filename, declared_content_type=declared_content_type)
        updated = self._ledger_repo.update_expense_bill(replace(bill, receipt_document_path=rel_path), organization_id=org.id)
        if updated is None: raise SiloAccessDeniedError("Target not found.")
        if old_path and old_path != rel_path:
            _f.cleanup_unreferenced_receipt(data_dir=self._data_dir, ledger_repo=self._ledger_repo, organization_id=org.id, building_id=bld.id, receipt_rel_path=old_path)
        self._audit(org_id=org.id, user_id=user.id, action="expense_receipt_uploaded", entity_uuid=updated.public_uuid, ip=ip_address, new_val={"file_type": guard.file_type, "file_sha256": guard.file_sha256, "receipt_file_metadata_flag": guard.receipt_file_metadata_flag})
        return ExpenseView(bill=updated, building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid if apt else None, allocation_profile_uuid=self._profile_uuid(org.id, bld.id, updated.allocation_profile_id))

    def download_receipt(self, actor: ActorContext, *, expense_uuid: str, ip_address: str | None = None) -> ExpenseReceiptDownload:
        """Read and return a Silo-authorized receipt document with path-traversal protection."""
        _, _, bill, _, _, _, _ = self._load_bill_context(actor, expense_uuid, mode=AccessMode.READ, ip_address=ip_address)
        return _f.load_expense_receipt(data_dir=self._data_dir, bill=bill)

    def preview_metered_expense(self, actor: ActorContext, *, building_uuid: str, allocation_profile_uuid: str, bill_type: str, reading_date: date, amount_base: Decimal | int | str | float, readings_by_apartment_uuid: Mapping[str, Decimal | int | str | float], currency: str | None = None, period_start: date | None = None, period_end: date | None = None, replacements_by_apartment_uuid: Mapping[str, MeterReplacement] | None = None, exclude_expense_uuid: str | None = None, ip_address: str | None = None) -> MeteredAllocationPreview:
        org, _, bld, prof = authorize_building_meter_op(actor=actor, iam_repo=self._iam_repo, building_repo=self._building_repo, policy_engine=self._policy_engine, now=self._now(), building_uuid=building_uuid, profile_uuid=allocation_profile_uuid, mode=AccessMode.READ, ip_address=ip_address)
        assert org.id is not None
        orig = self._ledger_repo.get_expense_bill_by_uuid(normalize_uuid_or_404(exclude_expense_uuid), organization_id=org.id) if exclude_expense_uuid is not None else None
        if exclude_expense_uuid is not None and (orig is None or orig.id is None or orig.building_id != bld.id):
            raise SiloAccessDeniedError("Target not found.")
        return self._meter_service.preview_metered_expense(organization_id=org.id, building=bld, profile=prof, bill_type=bill_type, reading_date=reading_date, amount=amount_base, currency=_f.normalize_currency(currency, default=bld.base_currency), readings_by_apartment_uuid=readings_by_apartment_uuid, period_start=period_start, period_end=period_end, replacements_by_apartment_uuid=replacements_by_apartment_uuid, exclude_expense_bill_id=orig.id if orig else None)

    def issue_metered_expense(self, actor: ActorContext, *, building_uuid: str, allocation_profile_uuid: str, title: str, billing_year: int, billing_month: int, amount_base: Decimal | int | str | float, reading_bill_type: str, reading_date: date, readings_by_apartment_uuid: Mapping[str, Decimal | int | str | float], currency: str | None = None, payer_responsibility: str = "tenant", period_start: date | None = None, period_end: date | None = None, due_date: date | None = None, replacements_by_apartment_uuid: Mapping[str, MeterReplacement] | None = None, preview_fingerprint: str | None = None, notes: str | None = None, origin_type: str = "manual", collection_mode: str | None = None, ip_address: str | None = None) -> tuple[ExpenseView, MeteredAllocationPreview, tuple[MeterReadingSnapshotRecord, ...]]:
        now = self._now()
        org, user, bld, prof = authorize_building_meter_op(actor=actor, iam_repo=self._iam_repo, building_repo=self._building_repo, policy_engine=self._policy_engine, now=now, building_uuid=building_uuid, profile_uuid=allocation_profile_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None
        return create_and_snapshot_metered_expense(meter_service=self._meter_service, ledger_repo=self._ledger_repo, attach_statement_fn=self._validate_and_attach_statement, audit_fn=self._audit, org_id=org.id, user_id=user.id, bld=bld, prof=prof, now=now, title=title, billing_year=billing_year, billing_month=billing_month, amount_base=amount_base, currency=_f.normalize_currency(currency, default=bld.base_currency), payer_responsibility=payer_responsibility, reading_bill_type=reading_bill_type, reading_date=reading_date, readings_by_apartment_uuid=readings_by_apartment_uuid, period_start=period_start, period_end=period_end, due_date=due_date, replacements_by_apartment_uuid=replacements_by_apartment_uuid, preview_fingerprint=preview_fingerprint, notes=_f.clean_optional_str(notes, max_len=2000, field_name="notes"), origin_type=origin_type, collection_mode=collection_mode, audit_extra={"profile_uuid": prof.public_uuid}, ip_address=ip_address)

    def correct_metered_expense(self, actor: ActorContext, *, original_expense_uuid: str, reason: str, reading_bill_type: str, reading_date: date, amount_base: Decimal | int | str | float, readings_by_apartment_uuid: Mapping[str, Decimal | int | str | float], period_start: date | None = None, period_end: date | None = None, preview_fingerprint: str | None = None, ip_address: str | None = None) -> tuple[ExpenseView, MeteredAllocationPreview, tuple[MeterReadingSnapshotRecord, ...]]:
        clean_reason = _f.clean_required_str(reason, max_len=500, field_name="reason")
        org, user, orig, bld, _, _, now = self._load_bill_context(actor, original_expense_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None and bld.id is not None and orig.id is not None
        prof_uuid = self._profile_uuid(org.id, bld.id, orig.allocation_profile_id) if orig.allocation_profile_id is not None else None
        if prof_uuid is None:
            raise ExpenseValidationError("Original expense bill is not linked to a submeter allocation profile.")
        return create_and_snapshot_metered_expense(meter_service=self._meter_service, ledger_repo=self._ledger_repo, attach_statement_fn=self._validate_and_attach_statement, audit_fn=self._audit, org_id=org.id, user_id=user.id, bld=bld, prof=self._require_profile(org.id, bld, prof_uuid), now=now, title=orig.title, billing_year=orig.billing_year, billing_month=orig.billing_month, amount_base=amount_base, currency=orig.base_currency, payer_responsibility=orig.payer_responsibility, reading_bill_type=reading_bill_type, reading_date=reading_date, readings_by_apartment_uuid=readings_by_apartment_uuid, period_start=period_start, period_end=period_end, due_date=orig.due_date, preview_fingerprint=preview_fingerprint, notes=f"correction_of={orig.public_uuid}; reason={clean_reason}", origin_type="correction", collection_mode=orig.collection_mode, audit_action="metered_expense_corrected", audit_extra={"original_expense_uuid": orig.public_uuid, "reason": clean_reason}, exclude_bill_id=orig.id, ip_address=ip_address)

    def list_provider_payments(self, actor: ActorContext, expense_uuid: str, *, ip_address: str | None = None) -> ProviderPaymentSummary:
        """List reconciled provider payments for an authorized expense bill."""
        org, _, bill, bld, _, _, _ = self._load_bill_context(actor, expense_uuid, mode=AccessMode.READ, ip_address=ip_address)
        assert org.id is not None and bill.id is not None
        payments = self._ledger_repo.list_provider_payments(organization_id=org.id, expense_bill_id=bill.id)
        return _pp.summarize_provider_payments(bill=bill, building_uuid=bld.public_uuid, payments=payments)

    def record_provider_payment(self, actor: ActorContext, expense_uuid: str, *, payment_date: date, amount: Decimal | int | str | float, funding_source: str = "building_bank", payment_method: str = "bank_transfer", payer_name: str | None = None, paid_by_user_id: int | None = None, reference_code: str | None = None, idempotency_key: str | None = None, notes: str | None = None, credit_relationship: FinancialRelationshipKey | None = None, ip_address: str | None = None) -> ProviderPaymentView:
        """Record a partial/full provider payment separately from tenant/owner collections."""
        org, user, bill, bld, _, _, _ = self._load_bill_context(actor, expense_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None
        return _pp.record_bill_provider_payment(ledger_repo=self._ledger_repo, finance_repo=self._finance_repo, audit_fn=self._audit, org_id=org.id, user_id=user.id, bill=bill, building_uuid=bld.public_uuid, payment_date=payment_date, amount=amount, funding_source=funding_source, payment_method=payment_method, payer_name=payer_name, paid_by_user_id=paid_by_user_id, reference_code=reference_code, idempotency_key=idempotency_key, notes=notes, credit_relationship=credit_relationship, ip_address=ip_address)

    def reverse_provider_payment(self, actor: ActorContext, expense_uuid: str, provider_payment_uuid: str, *, reason: str, payment_date: date | None = None, amount: Decimal | int | str | float | None = None, idempotency_key: str | None = None, reverse_credit_source_uuid: str | None = None, ip_address: str | None = None) -> ProviderPaymentView:
        """Reverse an existing provider payment via an append-only compensating entry."""
        org, user, bill, bld, _, _, now = self._load_bill_context(actor, expense_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None
        return _pp.reverse_bill_provider_payment(ledger_repo=self._ledger_repo, finance_repo=self._finance_repo, audit_fn=self._audit, org_id=org.id, user_id=user.id, bill=bill, building_uuid=bld.public_uuid, provider_payment_uuid=provider_payment_uuid, reason=reason, now=now, payment_date=payment_date, amount=amount, idempotency_key=idempotency_key, reverse_credit_source_uuid=reverse_credit_source_uuid, ip_address=ip_address)
