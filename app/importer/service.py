"""Atomic workbook import service with Dry-Run Preview TTL, Silo guardrails, and engine recalculation.

Coordinates `SQLAlchemyBuildingRepository`, `SQLAlchemyLedgerRepository`, `SQLAlchemyIAMRepository`,
and pure calculation engines (`app/engines/`) inside a single atomic database transaction.
"""

from __future__ import annotations

from collections import defaultdict
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.importer._owner_accounts import provision_owner_accounts
from app.importer._replace_ledger import clear_organization_ledgers, replacement_state_hash

from app.db.models.building import (
    AllocationProfile,
    AllocationProfileShare,
    Apartment,
    Building,
    Lease,
    LeasePayer,
    OilPurchase,
    OilTankBalance,
    UnitOwner,
)
from app.db.models.iam import IamUserRole
from app.db.models.ledger import (
    CommonChargeAssessment,
    CommonChargeStatement,
    ExpenseBill,
    Payment,
    PaymentAllocation,
)
from app.db.models.rent import DepositMovement, LeaseRentTerm, RentCharge
from app.domain.iam import IamAuditLogRecord
from app.iam.crypto import FieldCryptoService
from app.iam.interfaces import ActorContext
from app.importer._service_building_upserts import (
    upsert_allocation_profiles,
    upsert_apartments,
    upsert_buildings,
    upsert_leases,
    upsert_oil_balances,
    upsert_oil_purchases,
    upsert_owners,
    upsert_occupancy_periods,
)
from app.importer._service_guards import (
    PREVIEW_TOKEN_TTL_SECONDS,
    ZERO_ENUMERATION_ERROR_MSG,
    AuthorizedImportContext,
    ImportAuthorizationError,
    ImportScope,
    ImportSecurityError,
    ImportValidationError,
    PreviewTokenError,
    PreviewTokenStore,
    StalePreviewTokenError,
    authorize_import_actor,
    compute_scope_state_hash,
    validate_bundle_silo_and_iban,
)
from app.importer._service_ledger_upserts import (
    recalculate_statements,
    record_carryovers,
    upsert_expense_bills,
    upsert_payments,
)
from app.importer._service_rent_upserts import RentWorkbookImport, protect_replace_scope
from app.importer._service_oil_upserts import OilWorkbookImport, protect_oil_replace_scope
from app.importer._service_finance_upserts import FinanceWorkbookImport, protect_finance_replace_scope
from app.importer.schema import (
    FINANCE_LEDGER_SHEETS,
    OIL_LEDGER_SHEETS,
    TYPED_LEDGER_SHEETS,
    ImportCommitResult,
    ImportPreview,
    ImportWarning,
    SheetMappingPreview,
    WorkbookBundle,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.finance_repo import SQLAlchemyFinanceRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _bundle_counts(bundle: WorkbookBundle) -> dict[str, int]:
    return {
        "buildings": len(bundle.buildings),
        "apartments": len(bundle.apartments),
        "owners": len(bundle.owners),
        "occupancy_periods": len(bundle.occupancy_periods),
        "allocation_shares": len(bundle.allocation_shares),
        "leases": len(bundle.leases),
        "expense_bills": len(bundle.expense_bills),
        "payments": len(bundle.payments),
        "oil_purchases": len(bundle.oil_purchases),
        "oil_tank_balances": len(bundle.oil_tank_balances),
        "carryovers": len(bundle.carryovers),
        **{field: len(getattr(bundle, field)) for field, _ in TYPED_LEDGER_SHEETS.values()},
        **{field: len(getattr(bundle, field)) for field, _ in FINANCE_LEDGER_SHEETS.values()},
    }


class WorkbookImportService:
    """Executes dry-run preview and single-transaction atomic commit for `WorkbookBundle` imports."""

    def __init__(
        self,
        session: Session,
        *,
        crypto_service: FieldCryptoService | None = None,
        preview_store: PreviewTokenStore | None = None,
    ) -> None:
        self._session = session
        self._building_repo = SQLAlchemyBuildingRepository(session)
        self._ledger_repo = SQLAlchemyLedgerRepository(session)
        self._finance_repo = SQLAlchemyFinanceRepository(session)
        self._iam_repo = SQLAlchemyIAMRepository(session)
        self._crypto_service = crypto_service
        self._preview_store = preview_store or PreviewTokenStore(PREVIEW_TOKEN_TTL_SECONDS)

    def preview(
        self,
        bundle: WorkbookBundle,
        actor: ActorContext,
        *,
        scope: ImportScope | None = None,
        mode: str = "standard",
        source_filename: str = "",
        existing_warnings: tuple[ImportWarning, ...] = (),
        sheet_previews: tuple[SheetMappingPreview, ...] = (),
        as_of: datetime | None = None,
    ) -> ImportPreview:
        """Validate authorization, Silo bounds, and IBAN rules without mutating the database."""
        effective_scope = scope or ImportScope()
        now = as_of or _utcnow()

        if effective_scope.create_owner_users and mode != "standard":
            raise ImportValidationError("Η δημιουργία λογαριασμών ιδιοκτητών απαιτεί τυπική εισαγωγή.")
        auth_ctx = authorize_import_actor(
            actor,
            effective_scope,
            iam_repo=self._iam_repo,
            building_repo=self._building_repo,
            now=now,
        )
        assert auth_ctx.org.id is not None

        guard_warnings = validate_bundle_silo_and_iban(
            bundle,
            auth_ctx,
            effective_scope,
            building_repo=self._building_repo,
            crypto_service=self._crypto_service,
        )
        if not any(w.severity == "error" for w in (*existing_warnings, *guard_warnings)):
            try:
                self._validate_ledger_import(bundle, auth_ctx, effective_scope)
            except ImportAuthorizationError:
                code, message = "unauthorized_scope", ZERO_ENUMERATION_ERROR_MSG
                if (
                    effective_scope.import_strategy == "replace_scope" and effective_scope.target_building_uuid is None
                    and auth_ctx.role == "building_admin" and (bundle.rent_ledger_row_count or bundle.oil_ledger_row_count)
                ):
                    code = "ledger_replace_requires_org_admin"
                    message = "Η αντικατάσταση όλων των ακινήτων με αυτό το αρχείο απαιτεί ενεργό ρόλο διαχειριστή οργανισμού."
                guard_warnings.append(ImportWarning(sheet_name="", code=code, severity="error", message=message))
            except ImportValidationError as exc:
                guard_warnings.append(ImportWarning(
                    sheet_name="", code="invalid_ledger_import", severity="error", message=str(exc),
                ))
        all_warnings = tuple(existing_warnings) + tuple(guard_warnings)
        can_commit = not any(w.severity == "error" for w in all_warnings)

        state_hash = self._state_hash(bundle, auth_ctx, effective_scope)
        token_rec = self._preview_store.issue(
            state_hash=state_hash,
            actor=actor,
            scope=effective_scope,
            now=now,
        )
        return ImportPreview(
            preview_token=token_rec.token,
            state_hash=token_rec.state_hash,
            expires_at=token_rec.expires_at,
            mode=mode,
            import_strategy=effective_scope.import_strategy,
            source_filename=source_filename,
            source_format=bundle.source_format,
            sheet_previews=sheet_previews,
            warnings=all_warnings,
            counts=_bundle_counts(bundle),
            can_commit=can_commit,
            bundle=bundle,
        )

    def commit(
        self,
        bundle: WorkbookBundle,
        actor: ActorContext,
        *,
        scope: ImportScope | None = None,
        preview_token: str | None = None,
        mode: str = "standard",
        skip_preview_token: bool = False,
        ip_address: str | None = None,
        as_of: datetime | None = None,
    ) -> ImportCommitResult:
        """Persist `bundle` in 1 atomic DB transaction, recalculate statements, and write IamAuditLog."""
        effective_scope = scope or ImportScope()
        now = as_of or _utcnow()

        if effective_scope.create_owner_users and mode != "standard":
            raise ImportValidationError("Η δημιουργία λογαριασμών ιδιοκτητών απαιτεί τυπική εισαγωγή.")
        auth_ctx = authorize_import_actor(
            actor,
            effective_scope,
            iam_repo=self._iam_repo,
            building_repo=self._building_repo,
            now=now,
        )
        assert auth_ctx.org.id is not None
        if not skip_preview_token and not preview_token:
            raise PreviewTokenError("Απαιτείται έγκυρο preview_token από το dry-run preview.")

        try:
            ledger_lock = (
                self._ledger_repo.payment_transaction(auth_ctx.org.public_uuid)
                if bundle.rent_ledger_row_count or bundle.oil_ledger_row_count
                or bundle.finance_ledger_row_count
                or bundle.occupancy_periods
                or effective_scope.import_strategy == "replace_scope"
                or effective_scope.create_owner_users
                else nullcontext()
            )
            with ledger_lock:
                if not skip_preview_token:
                    current_state_hash = self._state_hash(bundle, auth_ctx, effective_scope)
                    self._preview_store.validate(
                        preview_token, current_state_hash=current_state_hash, actor=actor,
                        scope=effective_scope, now=now,
                    )
                guard_warnings = validate_bundle_silo_and_iban(
                    bundle, auth_ctx, effective_scope, building_repo=self._building_repo,
                    crypto_service=self._crypto_service,
                )
                error = next((w for w in guard_warnings if w.severity == "error"), None)
                if error is not None:
                    if error.code == "iban_step_up_required":
                        raise ImportSecurityError(error.message)
                    if error.code == "unauthorized_scope":
                        raise ImportAuthorizationError(error.message)
                    raise ImportValidationError(error.message)
                self._validate_ledger_import(bundle, auth_ctx, effective_scope, lock=True)
                result = self._execute_atomic_write(
                    bundle=bundle,
                    auth_ctx=auth_ctx,
                    scope=effective_scope,
                    mode=mode,
                    ip_address=ip_address,
                    now=now,
                )
            self._session.flush()
            self._session.commit()
        except IntegrityError as exc:
            self._session.rollback()
            if (
                bundle.rent_ledger_row_count
                or bundle.oil_ledger_row_count
                or bundle.finance_ledger_row_count
                or bundle.occupancy_periods
                or effective_scope.create_owner_users
            ):
                raise ImportValidationError(
                    "Το αρχείο περιέχει διπλό UUID, διπλό κύκλο χρέωσης ή ασύμβατη σύνδεση.",
                ) from exc
            raise
        except Exception:
            self._session.rollback()
            raise

        if preview_token:
            self._preview_store.consume(preview_token)
        return result

    @staticmethod
    def _replaces_organization_ledgers(bundle, auth, scope) -> bool:
        return (
            scope.import_strategy == "replace_scope" and scope.target_building_uuid is None
            and auth.role == "org_admin" and bool(bundle.buildings)
        )

    def _state_hash(self, bundle, auth, scope) -> str:
        property_hash = compute_scope_state_hash(
            self._building_repo, self._ledger_repo, auth.org.id,
            target_building_uuid=scope.target_building_uuid, finance_repo=self._finance_repo,
        )
        if self._replaces_organization_ledgers(bundle, auth, scope):
            return replacement_state_hash(self._session, auth.org.id, property_hash)
        return property_hash

    def _validate_ledger_import(
        self, bundle: WorkbookBundle, auth: AuthorizedImportContext, scope: ImportScope,
        *, lock: bool = False,
    ) -> None:
        active_role = auth.role
        if bundle.rent_ledger_row_count:
            RentWorkbookImport(self._session, auth).validate_references(
                bundle, active_role=active_role, lock=lock,
            )
        if active_role != "org_admin" and any(
            row.lease_uuid or row.origin_type != "manual" or row.entry_direction != "charge" or row.manual_override
            for row in bundle.expense_bills
        ):
            raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)
        if bundle.oil_ledger_row_count:
            OilWorkbookImport(self._session, auth).validate(bundle, active_role)
        if bundle.finance_ledger_row_count:
            FinanceWorkbookImport(self._session, auth).validate(bundle, active_role)
        if scope.import_strategy == "replace_scope" and not self._replaces_organization_ledgers(bundle, auth, scope):
            protect_replace_scope(self._session, auth.org.id, scope.target_building_uuid, lock=lock)
            protect_oil_replace_scope(self._session, auth.org.id, scope.target_building_uuid)
            protect_finance_replace_scope(self._session, auth.org.id, scope.target_building_uuid)

    def _execute_atomic_write(
        self,
        *,
        bundle: WorkbookBundle,
        auth_ctx: AuthorizedImportContext,
        scope: ImportScope,
        mode: str,
        ip_address: str | None,
        now: datetime,
    ) -> ImportCommitResult:
        assert auth_ctx.org.id is not None
        assert auth_ctx.user.id is not None
        org_id = auth_ctx.org.id

        preserved_bld_ibans: dict[str, tuple[str | None, str | None]] = {}
        preserved_owner_ibans: dict[str, tuple[str | None, str | None]] = {}
        preserved_owner_user_ids: dict[str, int | None] = {}
        preserved_apt_meta: dict[str, dict[str, Any]] = {}
        old_bld_ids: dict[str, int] = {}
        old_apt_ids: dict[str, int] = {}

        if scope.import_strategy == "replace_scope":
            if self._replaces_organization_ledgers(bundle, auth_ctx, scope):
                clear_organization_ledgers(self._session, org_id)
            self._snapshot_and_clear_scope(
                org_id=org_id,
                target_building_uuid=scope.target_building_uuid,
                preserved_bld_ibans=preserved_bld_ibans,
                preserved_owner_ibans=preserved_owner_ibans,
                preserved_owner_user_ids=preserved_owner_user_ids,
                preserved_apt_meta=preserved_apt_meta,
                old_bld_ids=old_bld_ids,
                old_apt_ids=old_apt_ids,
            )

        counts: dict[str, int] = defaultdict(int)
        warnings: list[ImportWarning] = []

        # 1. Buildings
        bld_by_key = upsert_buildings(
            self._building_repo,
            bundle,
            org_id,
            scope,
            preserved_bld_ibans,
            self._crypto_service,
            counts,
        )
        if old_bld_ids:
            self._rebind_role_scope_ids(
                org_id=org_id,
                scope_type="building",
                old_ids=old_bld_ids,
                new_items={
                    **{b.public_uuid: b.id for b in bld_by_key.values() if b.id is not None},
                    **{f"key:{k}": b.id for k, b in bld_by_key.items() if b.id is not None},
                },
            )

        # 2. Apartments
        apt_by_key = upsert_apartments(
            self._building_repo, bundle, org_id, bld_by_key, preserved_apt_meta, counts
        )
        if old_apt_ids:
            self._rebind_role_scope_ids(
                org_id=org_id,
                scope_type="unit",
                old_ids=old_apt_ids,
                new_items={
                    **{a.public_uuid: a.id for a in apt_by_key.values() if a.id is not None},
                    **{
                        f"key:{bk}|{an}": a.id
                        for (bk, an), a in apt_by_key.items()
                        if a.id is not None
                    },
                },
            )

        upsert_occupancy_periods(self._building_repo, bundle, org_id, apt_by_key, counts)

        # 3. Owners
        owners_by_apt, imported_owners = upsert_owners(
            self._building_repo,
            bundle,
            org_id,
            apt_by_key,
            scope,
            preserved_owner_ibans,
            preserved_owner_user_ids,
            self._crypto_service,
            counts,
        )

        # 4. Allocation Profiles & Shares
        profiles_by_key = upsert_allocation_profiles(
            self._building_repo, bundle, org_id, bld_by_key, apt_by_key, counts
        )

        # 5. Leases and the explicit rent ledger before shared payments and assessments.
        protected = set()
        if bundle.leases:
            lease_ids = select(LeaseRentTerm.lease_id).where(LeaseRentTerm.organization_id == org_id).union(
                select(RentCharge.lease_id).where(RentCharge.organization_id == org_id),
                select(DepositMovement.lease_id).where(DepositMovement.organization_id == org_id),
                select(Payment.lease_id).where(Payment.organization_id == org_id, Payment.payment_domain == "rent"),
            )
            protected.update(self._session.scalars(lease_ids))
        leases_by_apt = upsert_leases(
            self._building_repo, bundle, org_id, apt_by_key, counts, protected_lease_ids=protected,
        )
        if bundle.rent_ledger_row_count:
            try:
                RentWorkbookImport(self._session, auth_ctx).write(bundle, counts)
            except ValueError as exc:
                raise ImportValidationError(str(exc)) from exc

        # 6. Expense Bills
        affected_periods = upsert_expense_bills(
            self._ledger_repo,
            bundle,
            org_id,
            bld_by_key,
            apt_by_key,
            profiles_by_key,
            leases_by_apt,
            counts,
            owners_by_apt=owners_by_apt,
        )

        # 7. Oil Purchases & Oil Tank Balances
        oil_purchases_by_key = upsert_oil_purchases(
            self._building_repo, bundle, org_id, bld_by_key, counts
        )
        upsert_oil_balances(
            self._building_repo,
            bundle,
            org_id,
            bld_by_key,
            apt_by_key,
            leases_by_apt,
            oil_purchases_by_key,
            counts,
        )

        # 8. Payments & Allocations
        pending_allocations = upsert_payments(
            self._building_repo,
            self._ledger_repo,
            bundle,
            org_id,
            bld_by_key,
            apt_by_key,
            leases_by_apt,
            owners_by_apt,
            counts,
        )

        # 9. Recalculate monthly statements & assessments via app/engines/
        counts["statements_recalculated"] = recalculate_statements(
            self._session,
            self._building_repo,
            self._ledger_repo,
            org_id,
            bld_by_key,
            affected_periods,
            pending_allocations,
        )

        # 10. Record Carryovers
        record_carryovers(
            self._ledger_repo,
            bundle,
            org_id,
            bld_by_key,
            apt_by_key,
            owners_by_apt,
            counts,
        )
        if bundle.oil_ledger_row_count:
            OilWorkbookImport(self._session, auth_ctx).write(bundle, counts)
        if bundle.finance_ledger_row_count:
            FinanceWorkbookImport(self._session, auth_ctx).write(bundle, counts)

        if scope.create_owner_users:
            counts["owner_users_created"] = provision_owner_accounts(
                imported_owners, org=auth_ctx.org, actor_user_id=auth_ctx.user.id,
                iam_repo=self._iam_repo, building_repo=self._building_repo, now=now,
            )

        # 11. Append-Only IAM Audit Log
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org_id,
                actor_user_id=auth_ctx.user.id,
                ip_address=ip_address,
                action="workbook_import_commit",
                entity_type="building" if scope.target_building_uuid else "organization",
                entity_uuid=scope.target_building_uuid or auth_ctx.org.public_uuid,
                new_value_json={
                    "mode": mode,
                    "import_strategy": scope.import_strategy,
                    "create_owner_users": scope.create_owner_users,
                    "counts": dict(counts),
                },
            )
        )

        return ImportCommitResult(
            import_strategy=scope.import_strategy,
            mode=mode,
            oil_ledger_created={field: counts[field + "_created"] for field, _ in OIL_LEDGER_SHEETS.values()},
            buildings_created=counts["buildings_created"],
            buildings_updated=counts["buildings_updated"],
            apartments_created=counts["apartments_created"],
            apartments_updated=counts["apartments_updated"],
            owners_created=counts["owners_created"],
            owners_updated=counts["owners_updated"],
            owner_users_created=counts["owner_users_created"],
            allocation_shares_written=counts["allocation_shares_written"],
            leases_created=counts["leases_created"],
            leases_updated=counts["leases_updated"],
            expense_bills_created=counts["expense_bills_created"],
            expense_bills_updated=counts["expense_bills_updated"],
            payments_created=counts["payments_created"],
            payments_updated=counts["payments_updated"],
            oil_purchases_created=counts["oil_purchases_created"],
            oil_purchases_updated=counts["oil_purchases_updated"],
            oil_tank_balances_created=counts["oil_tank_balances_created"],
            oil_tank_balances_updated=counts["oil_tank_balances_updated"],
            carryovers_recorded=counts["carryovers_recorded"],
            statements_recalculated=counts["statements_recalculated"],
            warnings=tuple(warnings),
        )

    def _rebind_role_scope_ids(
        self,
        *,
        org_id: int,
        scope_type: str,
        old_ids: dict[str, int],
        new_items: dict[str, int],
    ) -> None:
        rebound: set[int] = set()
        for key, old_id in old_ids.items():
            if old_id in rebound:
                continue
            new_id = new_items.get(key)
            if new_id is not None and new_id != old_id:
                self._session.execute(
                    update(IamUserRole)
                    .where(
                        IamUserRole.organization_id == org_id,
                        IamUserRole.scope_type == scope_type,
                        IamUserRole.scope_id == old_id,
                    )
                    .values(scope_id=new_id)
                )
                rebound.add(old_id)

    def _snapshot_and_clear_scope(
        self,
        *,
        org_id: int,
        target_building_uuid: str | None,
        preserved_bld_ibans: dict[str, tuple[str | None, str | None]],
        preserved_owner_ibans: dict[str, tuple[str | None, str | None]],
        preserved_owner_user_ids: dict[str, int | None],
        preserved_apt_meta: dict[str, dict[str, Any]],
        old_bld_ids: dict[str, int],
        old_apt_ids: dict[str, int],
    ) -> None:
        existing_blds = self._building_repo.list_buildings(organization_id=org_id, active_only=False)
        if target_building_uuid is not None:
            existing_blds = [b for b in existing_blds if b.public_uuid == target_building_uuid]
        if not existing_blds:
            return

        target_bld_ids: list[int] = []
        target_apt_ids: list[int] = []
        for bld in existing_blds:
            assert bld.id is not None
            target_bld_ids.append(bld.id)
            b_key = bld.address.strip() or bld.name.strip()
            preserved_bld_ibans[bld.public_uuid] = (bld.iban_encrypted, bld.iban_hmac)
            preserved_bld_ibans[f"key:{b_key}"] = (bld.iban_encrypted, bld.iban_hmac)
            old_bld_ids[bld.public_uuid] = bld.id
            old_bld_ids[f"key:{b_key}"] = bld.id
            for apt in self._building_repo.list_apartments_for_building(
                bld.id, organization_id=org_id, active_only=False
            ):
                assert apt.id is not None
                target_apt_ids.append(apt.id)
                preserved_apt_meta[apt.public_uuid] = dict(apt.property_identifiers)
                preserved_apt_meta[f"key:{b_key}|{apt.name}"] = dict(apt.property_identifiers)
                old_apt_ids[apt.public_uuid] = apt.id
                old_apt_ids[f"key:{b_key}|{apt.name}"] = apt.id
                for own in self._building_repo.list_unit_owners_for_apartment(
                    apt.id, organization_id=org_id, active_only=False
                ):
                    preserved_owner_ibans[own.public_uuid] = (
                        own.payout_iban_encrypted,
                        own.payout_iban_hmac,
                    )
                    preserved_owner_ibans[f"key:{b_key}|{apt.name}|{own.owner_name}"] = (
                        own.payout_iban_encrypted,
                        own.payout_iban_hmac,
                    )
                    preserved_owner_user_ids[own.public_uuid] = own.user_id
                    preserved_owner_user_ids[f"key:{b_key}|{apt.name}|{own.owner_name}"] = (
                        own.user_id
                    )

        # FK-safe reverse-dependency deletion within organization_id and target_bld_ids
        pmt_ids = [
            p.id
            for bid in target_bld_ids
            for p in self._ledger_repo.list_payments(bid, organization_id=org_id)
            if p.id is not None
        ]
        if pmt_ids:
            self._session.execute(
                delete(PaymentAllocation).where(
                    PaymentAllocation.organization_id == org_id,
                    PaymentAllocation.payment_id.in_(pmt_ids),
                )
            )
        self._session.execute(
            delete(Payment).where(
                Payment.organization_id == org_id, Payment.building_id.in_(target_bld_ids)
            )
        )
        stmt_ids = [
            s.id
            for bid in target_bld_ids
            for s in self._ledger_repo.list_statements_for_building(bid, organization_id=org_id)
            if s.id is not None
        ]
        if stmt_ids:
            self._session.execute(
                delete(CommonChargeAssessment).where(
                    CommonChargeAssessment.organization_id == org_id,
                    CommonChargeAssessment.statement_id.in_(stmt_ids),
                )
            )
        self._session.execute(
            delete(ExpenseBill).where(
                ExpenseBill.organization_id == org_id, ExpenseBill.building_id.in_(target_bld_ids)
            )
        )
        self._session.execute(
            delete(CommonChargeStatement).where(
                CommonChargeStatement.organization_id == org_id,
                CommonChargeStatement.building_id.in_(target_bld_ids),
            )
        )
        self._session.execute(
            delete(OilTankBalance).where(
                OilTankBalance.organization_id == org_id,
                OilTankBalance.building_id.in_(target_bld_ids),
            )
        )
        self._session.execute(
            delete(OilPurchase).where(
                OilPurchase.organization_id == org_id, OilPurchase.building_id.in_(target_bld_ids)
            )
        )
        if target_apt_ids:
            lease_ids = [
                ls.id
                for aid in target_apt_ids
                for ls in self._building_repo.list_leases_for_apartment(aid, organization_id=org_id)
                if ls.id is not None
            ]
            if lease_ids:
                self._session.execute(
                    delete(LeasePayer).where(
                        LeasePayer.organization_id == org_id, LeasePayer.lease_id.in_(lease_ids)
                    )
                )
            self._session.execute(
                delete(Lease).where(
                    Lease.organization_id == org_id, Lease.apartment_id.in_(target_apt_ids)
                )
            )
            self._session.execute(
                delete(UnitOwner).where(
                    UnitOwner.organization_id == org_id, UnitOwner.apartment_id.in_(target_apt_ids)
                )
            )
        prof_ids = [
            p.id
            for bid in target_bld_ids
            for p in self._building_repo.list_allocation_profiles_for_building(
                bid, organization_id=org_id
            )
            if p.id is not None
        ]
        if prof_ids:
            self._session.execute(
                delete(AllocationProfileShare).where(
                    AllocationProfileShare.profile_id.in_(prof_ids)
                )
            )
        self._session.execute(
            delete(AllocationProfile).where(
                AllocationProfile.organization_id == org_id,
                AllocationProfile.building_id.in_(target_bld_ids),
            )
        )
        self._session.execute(
            delete(Apartment).where(
                Apartment.organization_id == org_id, Apartment.building_id.in_(target_bld_ids)
            )
        )
        self._session.execute(
            delete(Building).where(
                Building.organization_id == org_id, Building.id.in_(target_bld_ids)
            )
        )
        self._session.flush()


__all__ = [
    "PREVIEW_TOKEN_TTL_SECONDS",
    "ZERO_ENUMERATION_ERROR_MSG",
    "AuthorizedImportContext",
    "ImportAuthorizationError",
    "ImportScope",
    "ImportSecurityError",
    "ImportValidationError",
    "PreviewTokenError",
    "PreviewTokenStore",
    "StalePreviewTokenError",
    "WorkbookImportService",
]
