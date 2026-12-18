"""Hexagonal service for Common Charge Statement calculation, issuance & adjustment transfers.

Enforces ``BUILDING_SILO`` write authorization with Zero Enumeration, Decimal precision via
``billing_cycle_engine`` & ``split_ledger_engine``, protection of issued/paid statements (HTTP 409),
automatic transfer of debit/credit adjustment deltas into the open target month, and append-only
``IamAuditLog`` entries.
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from app.domain.building import ApartmentRecord, BuildingRecord
from app.domain.iam import IamAuditLogRecord
from app.engines._common import EngineValidationError, quantize_money
from app.engines.billing_cycle_engine import build_monthly_actual_statement
from app.engines.split_ledger_engine import build_period_assessments
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.services import _common_charges_adjustments as _adj
from app.services import _common_charges_helpers as _h
from app.services._common_charges_helpers import (
    CommonChargesConflictError,
    CommonChargesNotFoundError,
    CommonChargesValidationError,
    ManualAdjustmentResult,
    RecalculateAdjustmentResult,
    StatementCalculationView,
)
from app.services._property_auth import ensure_utc, resolve_org_and_user
from app.services._property_helpers import clean_optional_text

_ZERO_MONEY = Decimal("0.00")


class CommonChargesService:
    """Hexagonal application service for monthly common-charge statements & adjustments."""

    def __init__(
        self,
        *,
        ledger_repo: LedgerRepositoryPort,
        building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort,
        policy_engine: SiloPolicyEngine | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._ledger_repo = ledger_repo
        self._building_repo = building_repo
        self._iam_repo = iam_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utcnow

    def _now(self) -> datetime:
        return ensure_utc(self._now_fn())

    def _audit(
        self,
        *,
        org_id: int,
        user_id: int | None,
        action: str,
        entity_uuid: str,
        ip: str | None = None,
        old_val: dict[str, Any] | None = None,
        new_val: dict[str, Any] | None = None,
    ) -> None:
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org_id,
                actor_user_id=user_id,
                ip_address=ip,
                action=action,
                entity_type="common_charge_statement",
                entity_uuid=entity_uuid,
                old_value_json=old_val,
                new_value_json=new_val,
            )
        )

    def _require_building(self, org_id: int, building_uuid: str) -> BuildingRecord:
        bld = self._building_repo.get_building_by_uuid(_h.parse_uuid_or_404(building_uuid), organization_id=org_id)
        if bld is None or bld.id is None or not bld.is_active:
            raise SiloAccessDeniedError("Target not found.")
        return bld

    def _require_building_by_id(self, org_id: int, building_id: int) -> BuildingRecord:
        bld = self._building_repo.get_building_by_id(building_id, organization_id=org_id)
        if bld is None or bld.id is None or not bld.is_active:
            raise SiloAccessDeniedError("Target not found.")
        return bld

    def _require_apartment(self, org_id: int, building: BuildingRecord, apartment_uuid: str) -> ApartmentRecord:
        apt = self._building_repo.get_apartment_by_uuid(_h.parse_uuid_or_404(apartment_uuid), organization_id=org_id)
        if apt is None or apt.id is None or not apt.is_active or apt.building_id != building.id:
            raise SiloAccessDeniedError("Target not found.")
        return apt

    def calculate_statement(
        self,
        actor: ActorContext,
        *,
        building_uuid: str,
        year: int,
        month: int,
        due_date: date | None = None,
        notes: str | None = None,
        ip_address: str | None = None,
    ) -> StatementCalculationView:
        """Calculate or refresh a ``draft`` common-charge statement and its per-payer assessments."""
        _h.validate_period(year, month, label="billing")
        cleaned_notes = clean_optional_text(notes, field_name="notes", max_length=2000)
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        bld = self._require_building(org.id, building_uuid)
        assert bld.id is not None
        _h.authorize_building_charges_write(
            actor=actor, org=org, user=user, role=role, building=bld,
            iam_repo=self._iam_repo, policy_engine=self._policy_engine, now=now, ip_address=ip_address,
        )

        existing = self._ledger_repo.get_statement_by_period(bld.id, year, month, organization_id=org.id)
        if existing is not None and existing.status != "draft":
            raise CommonChargesConflictError(
                f"Statement for {year:04d}-{month:02d} is already {existing.status} and cannot be recalculated directly."
            )

        inputs = _h.load_building_calculation_inputs(
            org_id=org.id, building=bld, user=user, year=year, month=month,
            building_repo=self._building_repo, ledger_repo=self._ledger_repo,
        )
        try:
            stmt_res = build_monthly_actual_statement(
                bld, inputs.apartments, inputs.leases, inputs.bills, year, month,
                profiles=inputs.profiles, country_config=inputs.effective_config,
                due_date=due_date, notes=cleaned_notes, statement_status="draft", reference_date=None,
            )
        except EngineValidationError as exc:
            raise CommonChargesValidationError(str(exc)) from exc

        stmt_rec = existing or self._ledger_repo.get_or_create_statement(
            bld.id, year, month, organization_id=org.id, currency=stmt_res.statement.currency, due_date=due_date
        )
        assert stmt_rec.id is not None

        for bill in inputs.bills:
            if bill.common_charge_statement_id != stmt_rec.id:
                self._ledger_repo.update_expense_bill(
                    replace(bill, common_charge_statement_id=stmt_rec.id), organization_id=org.id
                )

        try:
            assess_res = build_period_assessments(
                stmt_res, inputs.unit_owners, inputs.lease_payers,
                statement_id=stmt_rec.id, on_date=date(year, month, 1),
            )
        except EngineValidationError as exc:
            raise CommonChargesValidationError(str(exc)) from exc

        self._ledger_repo.delete_assessments_for_statement(stmt_rec.id, organization_id=org.id)
        created_assessments = [self._ledger_repo.create_assessment(a) for a in assess_res.assessments]
        reconciled_assessments = _adj.apply_verified_period_credits(
            ledger_repo=self._ledger_repo, building_id=bld.id, org_id=org.id,
            year=year, month=month, assessments=created_assessments,
        )
        updated_stmt = self._ledger_repo.update_statement_status(
            stmt_rec.public_uuid, "draft", total_amount=stmt_res.total_amount, organization_id=org.id
        )
        final_stmt = updated_stmt or replace(stmt_rec, total_amount=stmt_res.total_amount)
        self._audit(
            org_id=org.id, user_id=user.id, action="common_charges_statement_calculated",
            entity_uuid=final_stmt.public_uuid, ip=ip_address,
            new_val={
                "building_uuid": bld.public_uuid, "year": year, "month": month,
                "total_amount": str(stmt_res.total_amount), "assessments_count": len(reconciled_assessments),
            },
        )
        return StatementCalculationView(
            statement=final_stmt,
            building_uuid=bld.public_uuid,
            assessments=_h.build_assessment_views(
                assessments=reconciled_assessments,
                apt_uuid_by_id=inputs.apt_uuid_by_id,
                lease_uuid_by_id=inputs.lease_uuid_by_id,
                payer_uuid_by_id=inputs.payer_uuid_by_id,
                owner_uuid_by_id=inputs.owner_uuid_by_id,
            ),
            total_amount=stmt_res.total_amount,
            total_tenant_charge=stmt_res.total_tenant_charge,
            total_owner_charge=stmt_res.total_owner_charge,
            bill_count=len(inputs.bills),
        )

    def issue_statement(
        self,
        actor: ActorContext,
        *,
        statement_uuid: str,
        notes: str | None = None,
        ip_address: str | None = None,
    ) -> StatementCalculationView:
        """Transition a ``draft`` common-charge statement to ``issued`` with timestamp & audit log."""
        cleaned_notes = clean_optional_text(notes, field_name="notes", max_length=2000)
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        stmt = self._ledger_repo.get_statement_by_uuid(_h.parse_uuid_or_404(statement_uuid), organization_id=org.id)
        if stmt is None or stmt.id is None:
            raise SiloAccessDeniedError("Target not found.")
        bld = self._require_building_by_id(org.id, stmt.building_id)
        assert bld.id is not None
        _h.authorize_building_charges_write(
            actor=actor, org=org, user=user, role=role, building=bld,
            iam_repo=self._iam_repo, policy_engine=self._policy_engine, now=now, ip_address=ip_address,
        )
        if stmt.status != "draft":
            raise CommonChargesConflictError(f"Only draft statements can be issued (current status: {stmt.status}).")

        updated = self._ledger_repo.update_statement_status(
            stmt.public_uuid, "issued", total_amount=stmt.total_amount, issued_at=now, organization_id=org.id
        )
        final_stmt = updated or replace(stmt, status="issued", issued_at=now)
        assessments = self._ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org.id)
        inputs = _h.load_building_calculation_inputs(
            org_id=org.id, building=bld, user=user, year=stmt.year, month=stmt.month,
            building_repo=self._building_repo, ledger_repo=self._ledger_repo,
        )
        self._audit(
            org_id=org.id, user_id=user.id, action="common_charges_statement_issued",
            entity_uuid=final_stmt.public_uuid, ip=ip_address,
            old_val={"status": "draft"},
            new_val={"status": "issued", "issued_at": now.isoformat(), **({"notes": cleaned_notes} if cleaned_notes else {})},
        )
        total_tenant = quantize_money(sum((a.amount_due for a in assessments if a.payer_responsibility == "tenant"), _ZERO_MONEY), decimals=2)
        total_owner = quantize_money(sum((a.amount_due for a in assessments if a.payer_responsibility == "owner"), _ZERO_MONEY), decimals=2)
        return StatementCalculationView(
            statement=final_stmt,
            building_uuid=bld.public_uuid,
            assessments=_h.build_assessment_views(
                assessments=assessments,
                apt_uuid_by_id=inputs.apt_uuid_by_id,
                lease_uuid_by_id=inputs.lease_uuid_by_id,
                payer_uuid_by_id=inputs.payer_uuid_by_id,
                owner_uuid_by_id=inputs.owner_uuid_by_id,
            ),
            total_amount=quantize_money(final_stmt.total_amount, decimals=2),
            total_tenant_charge=total_tenant,
            total_owner_charge=total_owner,
            bill_count=len(inputs.bills),
        )

    def recalculate_adjustment(
        self,
        actor: ActorContext,
        *,
        building_uuid: str,
        source_year: int,
        source_month: int,
        target_year: int,
        target_month: int,
        ip_address: str | None = None,
    ) -> RecalculateAdjustmentResult:
        """Compute per-payer deltas on an issued/paid period and transfer debit/credit lines to an open month."""
        _h.validate_period(source_year, source_month, label="source")
        _h.validate_period(target_year, target_month, label="target")
        if (source_year, source_month) == (target_year, target_month):
            raise CommonChargesValidationError("target period must differ from source period.")

        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        bld = self._require_building(org.id, building_uuid)
        assert bld.id is not None
        _h.authorize_building_charges_write(
            actor=actor, org=org, user=user, role=role, building=bld,
            iam_repo=self._iam_repo, policy_engine=self._policy_engine, now=now, ip_address=ip_address,
        )

        source_stmt = self._ledger_repo.get_statement_by_period(bld.id, source_year, source_month, organization_id=org.id)
        if source_stmt is None or source_stmt.id is None:
            raise CommonChargesNotFoundError(f"Source statement for {source_year:04d}-{source_month:02d} not found.")
        if source_stmt.status not in ("issued", "partially_paid", "paid"):
            raise CommonChargesConflictError(
                f"Source statement {source_year:04d}-{source_month:02d} has status {source_stmt.status!r}; "
                "recalculate-adjustment only applies to issued or paid statements."
            )

        existing_target = self._ledger_repo.get_statement_by_period(bld.id, target_year, target_month, organization_id=org.id)
        if existing_target is not None and existing_target.status != "draft":
            raise CommonChargesConflictError(
                f"Target period {target_year:04d}-{target_month:02d} is not open (status: {existing_target.status})."
            )
        target_stmt = existing_target or self._ledger_repo.get_or_create_statement(
            bld.id, target_year, target_month, organization_id=org.id, currency=source_stmt.currency
        )

        result = _adj.execute_recalculate_adjustment(
            org_id=org.id, user=user, building=bld, source_stmt=source_stmt, target_stmt=target_stmt,
            source_year=source_year, source_month=source_month, target_year=target_year, target_month=target_month,
            ref_date=now.date(), building_repo=self._building_repo, ledger_repo=self._ledger_repo,
        )
        self._audit(
            org_id=org.id, user_id=user.id, action="common_charges_adjustment_transferred",
            entity_uuid=source_stmt.public_uuid, ip=ip_address,
            new_val={
                "building_uuid": bld.public_uuid,
                "source_period": f"{source_year:04d}-{source_month:02d}",
                "target_period": f"{target_year:04d}-{target_month:02d}",
                "transferred_count": result.transferred_count,
                "lines": [
                    {
                        "apartment_uuid": ln.apartment_uuid, "payer_responsibility": ln.payer_responsibility,
                        "delta": str(ln.delta), "transfer_kind": ln.transfer_kind,
                        "created_record_uuid": ln.created_record_uuid,
                    }
                    for ln in result.lines if ln.transfer_kind != "unchanged"
                ],
            },
        )
        return result

    def manual_adjustment(
        self,
        actor: ActorContext,
        *,
        building_uuid: str,
        apartment_uuid: str,
        year: int,
        month: int,
        payer_responsibility: str,
        amount: Decimal | int | str | float,
        reason: str,
        ip_address: str | None = None,
    ) -> ManualAdjustmentResult:
        """Apply a targeted +/- adjustment to one apartment/payer in an open month without full recalc."""
        _h.validate_period(year, month, label="billing")
        resp_raw = (payer_responsibility or "").strip().lower()
        if resp_raw not in ("tenant", "owner"):
            raise CommonChargesValidationError("payer_responsibility must be 'tenant' or 'owner'.")
        resp: Literal["tenant", "owner"] = "owner" if resp_raw == "owner" else "tenant"
        parsed_amount = _h.parse_non_zero_money(amount, field_name="amount")
        cleaned_reason = _h.clean_required_reason(reason)

        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        bld = self._require_building(org.id, building_uuid)
        assert bld.id is not None
        _h.authorize_building_charges_write(
            actor=actor, org=org, user=user, role=role, building=bld,
            iam_repo=self._iam_repo, policy_engine=self._policy_engine, now=now, ip_address=ip_address,
        )
        apt = self._require_apartment(org.id, bld, apartment_uuid)

        existing_stmt = self._ledger_repo.get_statement_by_period(bld.id, year, month, organization_id=org.id)
        if existing_stmt is not None and existing_stmt.status != "draft":
            raise CommonChargesConflictError(
                f"Period {year:04d}-{month:02d} is already {existing_stmt.status}; manual adjustment requires an open draft period."
            )
        target_stmt = existing_stmt or self._ledger_repo.get_or_create_statement(
            bld.id, year, month, organization_id=org.id, currency=bld.base_currency
        )

        result = _adj.execute_manual_adjustment(
            org_id=org.id, building=bld, apartment=apt, target_stmt=target_stmt,
            year=year, month=month, resp=resp, parsed_amount=parsed_amount,
            cleaned_reason=cleaned_reason, ref_date=now.date(),
            building_repo=self._building_repo, ledger_repo=self._ledger_repo,
        )
        self._audit(
            org_id=org.id, user_id=user.id, action="common_charges_manual_adjustment_created",
            entity_uuid=target_stmt.public_uuid, ip=ip_address,
            new_val={
                "building_uuid": bld.public_uuid, "apartment_uuid": apt.public_uuid,
                "period": f"{year:04d}-{month:02d}", "payer_responsibility": resp,
                "amount": str(parsed_amount), "transfer_kind": result.transfer_kind,
                "created_record_uuid": result.created_record_uuid, "reason": cleaned_reason,
            },
        )
        return result
