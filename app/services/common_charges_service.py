"""Hexagonal service for Common Charge Statement calculation, issuance & adjustment transfers.

Enforces ``BUILDING_SILO`` write authorization with Zero Enumeration, Decimal precision via
``billing_cycle_engine`` & ``split_ledger_engine``, protection of issued/paid statements (HTTP 409),
automatic FIFO free common-charges credit offsets on issuance, adjustment delta transfers, and
append-only ``IamAuditLog`` entries.
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from app.domain.building import ApartmentRecord, BuildingRecord
from app.domain.iam import IamAuditLogRecord
from app.domain.ledger import CommonChargeAssessmentRecord, CommonChargeStatementRecord
from app.engines._common import EngineValidationError
from app.engines.billing_cycle_engine import MonthlyActualStatementResult, build_monthly_actual_statement
from app.engines.split_ledger_engine import build_period_assessments
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort
from app.services import (
    _common_charges_adjustments as _adj,
    _common_charges_credits as _cc_credits,
    _common_charges_helpers as _h,
)
from app.services._common_charges_helpers import (
    CommonChargesConflictError, CommonChargesNotFoundError, CommonChargesValidationError,
    ManualAdjustmentResult, RecalculateAdjustmentResult, StatementCalculationView,
)
from app.services._property_auth import ensure_utc, resolve_org_and_user
from app.services._property_helpers import clean_optional_text

_ZERO_MONEY = Decimal("0.00")


class CommonChargesService:
    """Hexagonal application service for monthly common-charge statements & adjustments."""

    def __init__(
        self, *, ledger_repo: LedgerRepositoryPort, building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort, finance_repo: FinanceLedgerRepositoryPort | None = None,
        policy_engine: SiloPolicyEngine | None = None, now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._ledger_repo, self._building_repo, self._iam_repo, self._finance_repo = ledger_repo, building_repo, iam_repo, finance_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utcnow

    def _now(self) -> datetime: return ensure_utc(self._now_fn())

    def _audit(
        self, *, org_id: int, user_id: int | None, action: str, entity_uuid: str,
        entity_type: str = "common_charge_statement", ip: str | None = None,
        old_val: dict[str, Any] | None = None, new_val: dict[str, Any] | None = None,
    ) -> None:
        self._iam_repo.append_audit_log(IamAuditLogRecord(
            organization_id=org_id, actor_user_id=user_id, ip_address=ip, action=action,
            entity_type=entity_type, entity_uuid=entity_uuid, old_value_json=old_val, new_value_json=new_val,
        ))

    def _require_building(self, org_id: int, building_uuid: str) -> BuildingRecord:
        bld = self._building_repo.get_building_by_uuid(_h.parse_uuid_or_404(building_uuid), organization_id=org_id)
        if bld is None or bld.id is None or not bld.is_active: raise SiloAccessDeniedError("Target not found.")
        return bld

    def _require_building_by_id(self, org_id: int, building_id: int) -> BuildingRecord:
        bld = self._building_repo.get_building_by_id(building_id, organization_id=org_id)
        if bld is None or bld.id is None or not bld.is_active: raise SiloAccessDeniedError("Target not found.")
        return bld

    def _require_apartment(self, org_id: int, building: BuildingRecord, apartment_uuid: str) -> ApartmentRecord:
        apt = self._building_repo.get_apartment_by_uuid(_h.parse_uuid_or_404(apartment_uuid), organization_id=org_id)
        if apt is None or apt.id is None or not apt.is_active or apt.building_id != building.id:
            raise SiloAccessDeniedError("Target not found.")
        return apt

    def _recompute_statement_assessments(
        self, *, org_id: int, building: BuildingRecord, stmt: CommonChargeStatementRecord,
        inputs: _h.BuildingCalculationInputs, statement_status: str, statement_revision: int | None = None,
        due_date: date | None, notes: str | None, issued_at: datetime | None = None,
    ) -> tuple[MonthlyActualStatementResult, list[CommonChargeAssessmentRecord]]:
        assert building.id is not None and stmt.id is not None
        try:
            stmt_res = build_monthly_actual_statement(
                building, inputs.apartments, inputs.occupancy_periods, inputs.bills, stmt.year, stmt.month,
                profiles=inputs.profiles, country_config=inputs.effective_config,
                due_date=due_date, notes=notes, statement_status=statement_status,
                issued_at=issued_at, reference_date=None,
            )
        except EngineValidationError as exc:
            raise CommonChargesValidationError(str(exc)) from exc
        for bill in inputs.bills:
            if bill.common_charge_statement_id != stmt.id:
                self._ledger_repo.update_expense_bill(
                    replace(bill, common_charge_statement_id=stmt.id), organization_id=org_id
                )
        try:
            assess_res = build_period_assessments(
                stmt_res, inputs.unit_owners,
                statement_id=stmt.id, on_date=date(stmt.year, stmt.month, 1),
            )
        except EngineValidationError as exc:
            raise CommonChargesValidationError(str(exc)) from exc
        reconciled = self._ledger_repo.refresh_draft_assessments(
            stmt.id, assess_res.assessments, organization_id=org_id,
        )
        _adj.persist_cost_breakdown_lines(
            org_id=org_id, building_id=building.id, cost_breakdown_lines=assess_res.cost_breakdown_lines,
            categories_by_bill={line.bill.id: line.category_key for line in stmt_res.bill_lines if line.bill.id is not None},
            statement_revision=statement_revision, reconciled_assessments=reconciled, ledger_repo=self._ledger_repo,
        )
        return stmt_res, reconciled

    def calculate_statement(
        self, actor: ActorContext, *, building_uuid: str, year: int, month: int,
        due_date: date | None = None, notes: str | None = None, ip_address: str | None = None,
    ) -> StatementCalculationView:
        """Calculate or refresh a ``draft`` common-charge statement and its per-apartment assessments."""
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

        inputs = _adj.load_monthly_calculation_inputs(
            org_id=org.id, building=bld, user=user, year=year, month=month,
            building_repo=self._building_repo, ledger_repo=self._ledger_repo,
        )
        stmt_rec = existing or self._ledger_repo.get_or_create_statement(
            bld.id, year, month, organization_id=org.id, currency=bld.base_currency, due_date=due_date
        )
        stmt_res, reconciled_assessments = self._recompute_statement_assessments(
            org_id=org.id, building=bld, stmt=stmt_rec, inputs=inputs,
            statement_status="draft", due_date=due_date, notes=cleaned_notes,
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
        return _h.build_statement_view(
            statement=final_stmt, building=bld, assessments=reconciled_assessments, inputs=inputs,
            total_amount=stmt_res.total_amount, total_tenant_charge=stmt_res.total_tenant_charge,
            total_owner_charge=stmt_res.total_owner_charge,
        )

    def issue_statement(
        self, actor: ActorContext, *, statement_uuid: str,
        notes: str | None = None, ip_address: str | None = None,
    ) -> StatementCalculationView:
        """Transition a ``draft`` common-charge statement to ``issued`` (v1) and apply FIFO credits."""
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
        tx = self._finance_repo.finance_transaction(org.id) if self._finance_repo is not None else nullcontext()
        with tx:
            fresh_stmt = self._ledger_repo.get_statement_by_uuid(stmt.public_uuid, organization_id=org.id)
            if fresh_stmt is None or fresh_stmt.id is None:
                raise SiloAccessDeniedError("Target not found.")
            if fresh_stmt.status != "draft":
                raise CommonChargesConflictError(f"Only draft statements can be issued (current status: {fresh_stmt.status}).")
            inputs = _adj.load_monthly_calculation_inputs(
                org_id=org.id, building=bld, user=user, year=fresh_stmt.year, month=fresh_stmt.month,
                building_repo=self._building_repo, ledger_repo=self._ledger_repo,
            )
            statement_result, _ = self._recompute_statement_assessments(
                org_id=org.id, building=bld, stmt=fresh_stmt, inputs=inputs, statement_status="issued",
                statement_revision=1, due_date=fresh_stmt.due_date, notes=cleaned_notes or fresh_stmt.notes, issued_at=now,
            )
            updated = self._ledger_repo.update_statement_status(
                fresh_stmt.public_uuid, "issued", total_amount=statement_result.total_amount,
                issued_at=now, revision_number=1, organization_id=org.id,
            )
            final_stmt = updated or replace(
                fresh_stmt, status="issued", total_amount=statement_result.total_amount, issued_at=now, revision_number=1,
            )
            if self._finance_repo is not None:
                self._apply_fifo_common_charge_credits(
                    org_id=org.id, building_id=bld.id, user_id=user.id, effective_date=now.date(), ip_address=ip_address
                )
                final_stmt = self._ledger_repo.get_statement_by_uuid(fresh_stmt.public_uuid, organization_id=org.id) or final_stmt
            assessments = self._ledger_repo.list_assessments_for_statement(fresh_stmt.id, organization_id=org.id)
            self._audit(
                org_id=org.id, user_id=user.id, action="common_charges_statement_issued",
                entity_uuid=final_stmt.public_uuid, ip=ip_address, old_val={"status": "draft", "revision_number": fresh_stmt.revision_number},
                new_val={"status": final_stmt.status, "revision_number": final_stmt.revision_number, "issued_at": now.isoformat(), **({"notes": cleaned_notes} if cleaned_notes else {})},
            )
        return _h.build_statement_view(statement=final_stmt, building=bld, assessments=assessments, inputs=inputs)

    def reissue_statement(
        self, actor: ActorContext, *, statement_uuid: str,
        notes: str | None = None, ip_address: str | None = None,
    ) -> StatementCalculationView:
        """Reissue an issued statement (``revision_number += 1``) when ``post_issue_correction_mode == 'reissue'``."""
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
        with self._ledger_repo.payment_transaction(org.public_uuid):
            fresh_stmt = self._ledger_repo.get_statement_by_uuid(stmt.public_uuid, organization_id=org.id)
            if fresh_stmt is None or fresh_stmt.id is None:
                raise SiloAccessDeniedError("Target not found.")
            if fresh_stmt.status not in ("issued", "partially_paid", "paid"):
                raise CommonChargesConflictError(
                    f"Only issued statements can be reissued (current status: {fresh_stmt.status})."
                )
            if bld.post_issue_correction_mode != "reissue":
                raise CommonChargesConflictError(
                    "Building post_issue_correction_mode is 'carryover_adjustment'; "
                    "use recalculate-adjustment to transfer deltas to an open period instead of reissuing."
                )
            inputs = _adj.load_monthly_calculation_inputs(
                org_id=org.id, building=bld, user=user, year=fresh_stmt.year, month=fresh_stmt.month,
                building_repo=self._building_repo, ledger_repo=self._ledger_repo,
            )
            next_revision = fresh_stmt.revision_number + 1
            self._ledger_repo.archive_confirmed_lines(fresh_stmt.id, organization_id=org.id)
            stmt_res, refreshed = self._recompute_statement_assessments(
                org_id=org.id, building=bld, stmt=fresh_stmt, inputs=inputs, statement_status="issued",
                due_date=fresh_stmt.due_date, notes=cleaned_notes if cleaned_notes is not None else fresh_stmt.notes,
                issued_at=now, statement_revision=next_revision,
            )
            reconciled, overpayment_credits, next_stmt_status = _cc_credits.reconcile_reissued_assessments(
                org_id=org.id, building=bld, user_id=user.id, statement=fresh_stmt,
                next_revision=next_revision, effective_date=now.date(), assessments=refreshed,
                ledger_repo=self._ledger_repo, finance_repo=self._finance_repo,
            )
            updated_stmt = self._ledger_repo.update_statement_status(
                fresh_stmt.public_uuid, next_stmt_status, total_amount=stmt_res.total_amount,
                issued_at=now, revision_number=next_revision, organization_id=org.id,
            )
            final_stmt = updated_stmt or replace(
                fresh_stmt, status=next_stmt_status, total_amount=stmt_res.total_amount,
                issued_at=now, revision_number=next_revision,
            )
            if self._finance_repo is not None:
                self._apply_fifo_common_charge_credits(
                    org_id=org.id, building_id=bld.id, user_id=user.id, effective_date=now.date(), ip_address=ip_address
                )
                final_stmt = self._ledger_repo.get_statement_by_uuid(fresh_stmt.public_uuid, organization_id=org.id) or final_stmt
                reconciled = self._ledger_repo.list_assessments_for_statement(fresh_stmt.id, organization_id=org.id)
            self._audit(
                org_id=org.id, user_id=user.id, action="common_charges_statement_reissued",
                entity_uuid=final_stmt.public_uuid, ip=ip_address,
                old_val={
                    "status": fresh_stmt.status, "revision_number": fresh_stmt.revision_number,
                    "total_amount": str(fresh_stmt.total_amount),
                },
                new_val={
                    "status": final_stmt.status, "revision_number": final_stmt.revision_number,
                    "total_amount": str(final_stmt.total_amount), "issued_at": now.isoformat(),
                    "overpayment_credits": overpayment_credits,
                    **({"notes": cleaned_notes} if cleaned_notes else {}),
                },
            )
        return _h.build_statement_view(statement=final_stmt, building=bld, assessments=reconciled, inputs=inputs)

    def _apply_fifo_common_charge_credits(
        self, *, org_id: int, building_id: int, user_id: int | None, effective_date: date, ip_address: str | None
    ) -> None:
        assert self._finance_repo is not None
        _cc_credits.apply_fifo_common_charge_credits(
            ledger_repo=self._ledger_repo, finance_repo=self._finance_repo, audit_fn=self._audit,
            org_id=org_id, building_id=building_id, user_id=user_id,
            effective_date=effective_date, ip_address=ip_address,
        )

    def recalculate_adjustment(
        self, actor: ActorContext, *, building_uuid: str, source_year: int, source_month: int,
        target_year: int, target_month: int, ip_address: str | None = None,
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
            ref_date=now.date(), issued_at=now, building_repo=self._building_repo, ledger_repo=self._ledger_repo,
        )
        self._audit(
            org_id=org.id, user_id=user.id, action="common_charges_adjustment_transferred",
            entity_uuid=source_stmt.public_uuid, ip=ip_address,
            new_val={
                "building_uuid": bld.public_uuid, "source_period": f"{source_year:04d}-{source_month:02d}",
                "target_period": f"{target_year:04d}-{target_month:02d}", "transferred_count": result.transferred_count,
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
        self, actor: ActorContext, *, building_uuid: str, apartment_uuid: str, year: int, month: int,
        payer_responsibility: str, amount: Decimal | int | str | float, reason: str, ip_address: str | None = None,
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
            cleaned_reason=cleaned_reason, ref_date=now.date(), issued_at=now,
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
