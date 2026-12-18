"""Hexagonal service for Expense Bills (CRUD, future/recurring, 1-to-N split & Silo-guarded receipts).

Enforces 3-Silo RBAC + Zero Enumeration:
- ``BUILDING_SILO`` for building-level common-charge bills (``include_in_monthly_sheet=True``).
- ``OWNERSHIP_SILO`` for apartment-targeted ``specific_bill`` rows (``track_settlement=True``).
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.domain.building import AllocationProfileRecord, ApartmentRecord, BuildingRecord
from app.domain.iam import IamAuditLogRecord, IamOrganizationRecord, IamUserRecord
from app.domain.ledger import ExpenseBillRecord
from app.engines._billing_rules import validate_expense_bill
from app.engines._common import EngineValidationError
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.services import _expense_files as _f
from app.services._expense_files import (
    ExpenseConflictError,
    ExpenseReceiptDownload,
    ExpenseSplitLineSpec,
    ExpenseSplitResult,
    ExpenseValidationError,
    ExpenseView,
)
from app.services._property_auth import ensure_utc, normalize_uuid_or_404, resolve_org_and_user
from app.services._property_helpers import UNSET

_ZERO_MONEY = Decimal("0.00")


class ExpenseService:
    """Hexagonal service for expense bill CRUD, recurring generation, 1-to-N split & receipts."""

    def __init__(
        self,
        *,
        ledger_repo: LedgerRepositoryPort,
        building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort,
        policy_engine: SiloPolicyEngine | None = None,
        data_dir: Path | str | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._ledger_repo = ledger_repo
        self._building_repo = building_repo
        self._iam_repo = iam_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
        self._data_dir = Path(data_dir) if data_dir is not None else _f.default_receipts_data_dir()
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utcnow

    def _now(self) -> datetime:
        return ensure_utc(self._now_fn())

    def _audit(
        self, *, org_id: int, user_id: int | None, action: str, entity_uuid: str,
        ip: str | None = None, old_val: dict[str, Any] | None = None, new_val: dict[str, Any] | None = None,
    ) -> None:
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org_id, actor_user_id=user_id, ip_address=ip, action=action,
                entity_type="expense_bill", entity_uuid=entity_uuid, old_value_json=old_val, new_value_json=new_val,
            )
        )

    def _require_building(self, org_id: int, building_uuid: str) -> BuildingRecord:
        bld = self._building_repo.get_building_by_uuid(normalize_uuid_or_404(building_uuid), organization_id=org_id)
        if bld is None or bld.id is None or not bld.is_active:
            raise SiloAccessDeniedError("Target not found.")
        return bld

    def _require_apartment(self, org_id: int, building: BuildingRecord, apartment_uuid: str) -> ApartmentRecord:
        apt = self._building_repo.get_apartment_by_uuid(normalize_uuid_or_404(apartment_uuid), organization_id=org_id)
        if apt is None or apt.id is None or not apt.is_active or apt.building_id != building.id:
            raise SiloAccessDeniedError("Target not found.")
        return apt

    def _require_profile(self, org_id: int, building: BuildingRecord, profile_uuid: str) -> AllocationProfileRecord:
        prof = self._building_repo.get_allocation_profile_by_uuid(normalize_uuid_or_404(profile_uuid), organization_id=org_id)
        if prof is None or prof.id is None or prof.building_id != building.id:
            raise SiloAccessDeniedError("Target not found.")
        return prof

    def _profile_uuid(self, org_id: int, building_id: int, profile_id: int | None) -> str | None:
        if profile_id is None:
            return None
        for prof in self._building_repo.list_allocation_profiles_for_building(building_id, organization_id=org_id):
            if prof.id == profile_id:
                return prof.public_uuid
        return None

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

        silo = DataSilo.BUILDING_SILO if (bill.include_in_monthly_sheet or apt is None) else DataSilo.OWNERSHIP_SILO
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
        if bill.include_in_monthly_sheet:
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
        bill_type: str | None = None, future_only: bool = False, unpaid_provider_only: bool = False,
        apartment_uuid: str | None = None, ip_address: str | None = None,
    ) -> list[ExpenseView]:
        """List Silo-filtered expense bills for a building."""
        if bill_type is not None and bill_type not in ("common_charge", "specific_bill"):
            raise ExpenseValidationError(f"Unsupported bill_type filter {bill_type!r}.")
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
        return _f.filter_and_project_expenses(
            raw_bills=raw_bills, building_uuid=bld.public_uuid, year=year, month=month,
            filter_apt_id=filter_apt.id if filter_apt is not None else None, bill_type=bill_type,
            unpaid_provider_only=unpaid_provider_only, has_building_read=has_building_read,
            ownership_apt_ids=ownership_apt_ids, apt_uuid_by_id=apt_uuid_by_id, prof_uuid_by_id=prof_uuid_by_id,
        )

    def get_expense(self, actor: ActorContext, expense_uuid: str, *, ip_address: str | None = None) -> ExpenseView:
        """Fetch a single expense bill within its Silo."""
        org, _, bill, bld, apt, _, _ = self._load_bill_context(actor, expense_uuid, mode=AccessMode.READ, ip_address=ip_address)
        assert org.id is not None and bld.id is not None
        return ExpenseView(
            bill=bill, building_uuid=bld.public_uuid,
            apartment_uuid=apt.public_uuid if apt is not None else None,
            allocation_profile_uuid=self._profile_uuid(org.id, bld.id, bill.allocation_profile_id),
        )

    def create_expense(
        self, actor: ActorContext, *, building_uuid: str, title: str, billing_year: int, billing_month: int,
        amount_base: Decimal | int | str | float, category: str = "general", currency: str | None = None,
        payer_responsibility: str = "tenant", bill_type: str = "common_charge", include_in_monthly_sheet: bool | None = None,
        apartment_uuid: str | None = None, allocation_profile_uuid: str | None = None,
        bill_date: date | None = None, due_date: date | None = None, reminder_start_date: date | None = None,
        provider_paid_date: date | None = None, notes: str | None = None, ip_address: str | None = None,
    ) -> ExpenseView:
        """Create a common-charge (``BUILDING_SILO``) or specific-bill (``OWNERSHIP_SILO``) expense."""
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        now = self._now()
        bld = self._require_building(org.id, building_uuid)
        assert bld.id is not None

        apt = self._require_apartment(org.id, bld, apartment_uuid) if apartment_uuid is not None else None
        prof = self._require_profile(org.id, bld, allocation_profile_uuid) if allocation_profile_uuid is not None else None
        inc_sheet, track = _f.resolve_bill_mode(
            bill_type=bill_type, include_in_monthly_sheet=include_in_monthly_sheet,
            apartment_id=apt.id if apt else None, allocation_profile_id=prof.id if prof else None,
        )
        silo = DataSilo.BUILDING_SILO if inc_sheet else DataSilo.OWNERSHIP_SILO
        target = PolicyTarget(building_uuid=bld.public_uuid) if silo == DataSilo.BUILDING_SILO else PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid if apt else None)
        _f.authorize_expense_silo(
            actor=actor, org=org, user=user, role=role, silo=silo, target=target, mode=AccessMode.WRITE,
            iam_repo=self._iam_repo, policy_engine=self._policy_engine, now=now, ip_address=ip_address,
        )

        parsed_amount = _f.parse_positive_money(amount_base, field_name="amount_base")
        base_curr = _f.normalize_currency(currency, default=bld.base_currency, field_name="currency")
        candidate = ExpenseBillRecord(
            organization_id=org.id, building_id=bld.id,
            apartment_id=apt.id if apt else None, allocation_profile_id=prof.id if prof else None,
            title=_f.clean_required_str(title, max_len=200, field_name="title"),
            category=_f.clean_required_str(category, max_len=64, field_name="category"),
            payer_responsibility=payer_responsibility, include_in_monthly_sheet=inc_sheet, track_settlement=track,
            billing_year=billing_year, billing_month=billing_month,
            bill_date=bill_date, due_date=due_date, reminder_start_date=reminder_start_date, provider_paid_date=provider_paid_date,
            currency_original=base_curr, amount_original=parsed_amount, base_currency=base_curr, amount_base=parsed_amount,
            notes=_f.clean_optional_str(notes, max_len=2000, field_name="notes"),
        )
        created = self._ledger_repo.create_expense_bill(self._validate_and_attach_statement(bill=candidate, ref_date=now.date(), org_id=org.id, building_id=bld.id))
        self._audit(
            org_id=org.id, user_id=user.id, action="expense_bill_created", entity_uuid=created.public_uuid, ip=ip_address,
            new_val={"building_uuid": bld.public_uuid, "bill_type": bill_type, "amount_base": f"{created.amount_base:.2f}"},
        )
        return ExpenseView(bill=created, building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid if apt else None, allocation_profile_uuid=prof.public_uuid if prof else None)

    def update_expense(
        self, actor: ActorContext, expense_uuid: str, *, apartment_uuid: str | None | object = UNSET,
        allocation_profile_uuid: str | None | object = UNSET, title: str | object = UNSET, category: str | object = UNSET,
        billing_year: int | object = UNSET, billing_month: int | object = UNSET,
        amount_base: Decimal | int | str | float | object = UNSET, payer_responsibility: str | object = UNSET,
        bill_type: str | object = UNSET, include_in_monthly_sheet: bool | object = UNSET,
        bill_date: date | None | object = UNSET, due_date: date | None | object = UNSET,
        reminder_start_date: date | None | object = UNSET, provider_paid_date: date | None | object = UNSET,
        notes: str | None | object = UNSET, ip_address: str | None = None,
    ) -> ExpenseView:
        """Update an existing expense bill within its Silo."""
        org, user, bill, bld, current_apt, silo, now = self._load_bill_context(actor, expense_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None and bld.id is not None and bill.id is not None

        current_type = "common_charge" if bill.include_in_monthly_sheet else "specific_bill"
        if (bill_type is not UNSET and bill_type != current_type) or (
            include_in_monthly_sheet is not UNSET and include_in_monthly_sheet != bill.include_in_monthly_sheet
        ):
            raise ExpenseValidationError("Cannot change bill_type or include_in_monthly_sheet of an existing expense bill.")

        next_apt = current_apt
        if apartment_uuid is not UNSET:
            if apartment_uuid is None:
                if silo == DataSilo.OWNERSHIP_SILO:
                    raise ExpenseValidationError("specific_bill requires an apartment_uuid.")
                next_apt = None
            else:
                next_apt = self._require_apartment(org.id, bld, str(apartment_uuid))
                if silo == DataSilo.OWNERSHIP_SILO and next_apt.id != bill.apartment_id:
                    raise ExpenseValidationError("Cannot reassign a specific_bill to a different apartment.")

        next_prof_id = bill.allocation_profile_id
        if allocation_profile_uuid is not UNSET:
            if allocation_profile_uuid is None:
                next_prof_id = None
            elif silo == DataSilo.OWNERSHIP_SILO:
                raise ExpenseValidationError("specific_bill cannot specify an allocation_profile_uuid.")
            else:
                next_prof_id = self._require_profile(org.id, bld, str(allocation_profile_uuid)).id

        next_amount = bill.amount_base if amount_base is UNSET else _f.parse_positive_money(amount_base)  # type: ignore[arg-type]
        if bill.track_settlement:
            allocated = sum((a.allocated_amount for a in self._ledger_repo.list_allocations_for_target(expense_bill_id=bill.id, organization_id=org.id)), _ZERO_MONEY)
            if next_amount < allocated:
                raise ExpenseConflictError("Cannot reduce amount_base below already-allocated payments.")

        candidate = replace(
            bill,
            apartment_id=next_apt.id if next_apt else None, allocation_profile_id=next_prof_id,
            title=bill.title if title is UNSET else _f.clean_required_str(title, max_len=200, field_name="title"),  # type: ignore[arg-type]
            category=bill.category if category is UNSET else _f.clean_required_str(category, max_len=64, field_name="category"),  # type: ignore[arg-type]
            billing_year=bill.billing_year if billing_year is UNSET else billing_year,  # type: ignore[arg-type]
            billing_month=bill.billing_month if billing_month is UNSET else billing_month,  # type: ignore[arg-type]
            amount_base=next_amount,
            amount_original=next_amount if bill.currency_original == bill.base_currency else bill.amount_original,
            payer_responsibility=bill.payer_responsibility if payer_responsibility is UNSET else payer_responsibility,  # type: ignore[arg-type]
            bill_date=bill.bill_date if bill_date is UNSET else bill_date,  # type: ignore[arg-type]
            due_date=bill.due_date if due_date is UNSET else due_date,  # type: ignore[arg-type]
            reminder_start_date=bill.reminder_start_date if reminder_start_date is UNSET else reminder_start_date,  # type: ignore[arg-type]
            provider_paid_date=bill.provider_paid_date if provider_paid_date is UNSET else provider_paid_date,  # type: ignore[arg-type]
            notes=bill.notes if notes is UNSET else _f.clean_optional_str(notes, max_len=2000, field_name="notes"),  # type: ignore[arg-type]
        )
        updated = self._ledger_repo.update_expense_bill(
            self._validate_and_attach_statement(bill=candidate, ref_date=now.date(), org_id=org.id, building_id=bld.id),
            organization_id=org.id,
        )
        if updated is None:
            raise SiloAccessDeniedError("Target not found.")
        self._audit(
            org_id=org.id, user_id=user.id, action="expense_bill_updated", entity_uuid=updated.public_uuid, ip=ip_address,
            old_val={"amount_base": f"{bill.amount_base:.2f}", "title": bill.title},
            new_val={"amount_base": f"{updated.amount_base:.2f}", "title": updated.title},
        )
        return ExpenseView(
            bill=updated, building_uuid=bld.public_uuid, apartment_uuid=next_apt.public_uuid if next_apt else None,
            allocation_profile_uuid=self._profile_uuid(org.id, bld.id, updated.allocation_profile_id),
        )

    def delete_expense(self, actor: ActorContext, expense_uuid: str, *, ip_address: str | None = None) -> bool:
        """Delete an expense bill when no payment allocations reference it."""
        org, user, bill, bld, _, _, _ = self._load_bill_context(actor, expense_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None and bld.id is not None and bill.id is not None
        if self._ledger_repo.list_allocations_for_target(expense_bill_id=bill.id, organization_id=org.id):
            raise ExpenseConflictError("Cannot delete an expense bill that has payment allocations.")
        if not self._ledger_repo.delete_expense_bill(bill.public_uuid, organization_id=org.id):
            raise SiloAccessDeniedError("Target not found.")
        _f.cleanup_unreferenced_receipt(data_dir=self._data_dir, ledger_repo=self._ledger_repo, organization_id=org.id, building_id=bld.id, receipt_rel_path=bill.receipt_document_path)
        self._audit(org_id=org.id, user_id=user.id, action="expense_bill_deleted", entity_uuid=bill.public_uuid, ip=ip_address, old_val={"title": bill.title, "amount_base": f"{bill.amount_base:.2f}"})
        return True

    def generate_recurring(
        self, actor: ActorContext, *, source_expense_uuid: str, interval_months: int = 1,
        end_year: int, end_month: int, ip_address: str | None = None,
    ) -> list[ExpenseView]:
        """Batch-generate future recurring expense bills from a source bill via ``generate_recurring_expenses``."""
        org, user, source_bill, bld, source_apt, _, now = self._load_bill_context(
            actor, source_expense_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert org.id is not None and user.id is not None and bld.id is not None
        generated = _f.build_recurring_occurrences(
            source_bill=source_bill, interval_months=interval_months, end_year=end_year, end_month=end_month,
            ref_date=now.date(), existing_bills=self._ledger_repo.list_expense_bills(bld.id, organization_id=org.id),
        )
        prof_uuid_by_id = {
            p.id: p.public_uuid for p in self._building_repo.list_allocation_profiles_for_building(bld.id, organization_id=org.id) if p.id is not None
        }
        created_views: list[ExpenseView] = []
        for candidate in generated:
            created = self._ledger_repo.create_expense_bill(self._validate_and_attach_statement(bill=candidate, ref_date=now.date(), org_id=org.id, building_id=bld.id))
            created_views.append(
                ExpenseView(
                    bill=created, building_uuid=bld.public_uuid, apartment_uuid=source_apt.public_uuid if source_apt else None,
                    allocation_profile_uuid=prof_uuid_by_id.get(created.allocation_profile_id) if created.allocation_profile_id else None,
                )
            )
        self._audit(org_id=org.id, user_id=user.id, action="expense_recurring_generated", entity_uuid=source_bill.public_uuid, ip=ip_address, new_val={"created_count": len(created_views), "created_uuids": [v.bill.public_uuid for v in created_views]})
        return created_views

    def split_expense(
        self, actor: ActorContext, *, expense_uuid: str,
        lines: Sequence[ExpenseSplitLineSpec | Mapping[str, Any]], ip_address: str | None = None,
    ) -> ExpenseSplitResult:
        """Split an existing expense bill 1-to-N strictly within the same Silo and exact Decimal sum."""
        if len(lines) < 2 or len(lines) > 50:
            raise ExpenseValidationError("Splitting an expense requires between 2 and 50 target lines.")
        org, user, source_bill, bld, source_apt, silo, now = self._load_bill_context(
            actor, expense_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        assert org.id is not None and user.id is not None and bld.id is not None and source_bill.id is not None
        if self._ledger_repo.list_allocations_for_target(expense_bill_id=source_bill.id, organization_id=org.id):
            raise ExpenseConflictError("Cannot split an expense bill that has payment allocations.")

        expected_total, prepared_records = _f.prepare_split_records(
            org_id=org.id, building=bld, source_bill=source_bill, source_apt=source_apt, silo=silo,
            lines=lines, ref_date=now.date(), require_apartment_fn=self._require_apartment, require_profile_fn=self._require_profile,
        )
        created_views: list[ExpenseView] = []
        created_uuids: list[str] = []
        try:
            for candidate, apt_uuid, prof_uuid in prepared_records:
                created = self._ledger_repo.create_expense_bill(candidate)
                created_uuids.append(created.public_uuid)
                created_views.append(ExpenseView(bill=created, building_uuid=bld.public_uuid, apartment_uuid=apt_uuid, allocation_profile_uuid=prof_uuid))
            if not self._ledger_repo.delete_expense_bill(source_bill.public_uuid, organization_id=org.id):
                raise SiloAccessDeniedError("Target not found.")
        except Exception:
            for uuid_to_clean in created_uuids:
                self._ledger_repo.delete_expense_bill(uuid_to_clean, organization_id=org.id)
            raise

        self._audit(
            org_id=org.id, user_id=user.id, action="expense_bill_split", entity_uuid=source_bill.public_uuid, ip=ip_address,
            old_val={"title": source_bill.title, "amount_base": f"{expected_total:.2f}"},
            new_val={"created_uuids": created_uuids, "total_amount": f"{expected_total:.2f}"},
        )
        return ExpenseSplitResult(source_expense_uuid=source_bill.public_uuid, source_deleted=True, created_expenses=tuple(created_views))

    def upload_receipt(
        self, actor: ActorContext, *, expense_uuid: str, file_bytes: bytes,
        filename: str | None = None, declared_content_type: str | None = None, ip_address: str | None = None,
    ) -> ExpenseView:
        """Sanitize and attach a receipt (PDF/JPEG/PNG <= 5 MB) to an expense bill within its Silo."""
        org, user, bill, bld, apt, _, _ = self._load_bill_context(actor, expense_uuid, mode=AccessMode.WRITE, ip_address=ip_address)
        assert org.id is not None and user.id is not None and bld.id is not None
        old_path = bill.receipt_document_path
        rel_path, guard = _f.store_expense_receipt(
            data_dir=self._data_dir, organization_id=org.id, building_id=bld.id, expense_uuid=bill.public_uuid,
            file_bytes=file_bytes, filename=filename, declared_content_type=declared_content_type,
        )
        updated = self._ledger_repo.update_expense_bill(replace(bill, receipt_document_path=rel_path), organization_id=org.id)
        if updated is None:
            raise SiloAccessDeniedError("Target not found.")
        if old_path and old_path != rel_path:
            _f.cleanup_unreferenced_receipt(data_dir=self._data_dir, ledger_repo=self._ledger_repo, organization_id=org.id, building_id=bld.id, receipt_rel_path=old_path)
        self._audit(org_id=org.id, user_id=user.id, action="expense_receipt_uploaded", entity_uuid=updated.public_uuid, ip=ip_address, new_val={"file_type": guard.file_type, "file_sha256": guard.file_sha256, "receipt_file_metadata_flag": guard.receipt_file_metadata_flag})
        return ExpenseView(bill=updated, building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid if apt else None, allocation_profile_uuid=self._profile_uuid(org.id, bld.id, updated.allocation_profile_id))

    def download_receipt(self, actor: ActorContext, *, expense_uuid: str, ip_address: str | None = None) -> ExpenseReceiptDownload:
        """Read and return a Silo-authorized receipt document with path-traversal protection."""
        _, _, bill, _, _, _, _ = self._load_bill_context(actor, expense_uuid, mode=AccessMode.READ, ip_address=ip_address)
        return _f.load_expense_receipt(data_dir=self._data_dir, bill=bill)
