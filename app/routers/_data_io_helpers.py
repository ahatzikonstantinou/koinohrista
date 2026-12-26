"""Pydantic DTOs, staged preview store, and Silo export scope resolver for data_io."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import HTTPException, status
from pydantic import BaseModel, Field

from app.exporter import ExportScope, resolve_theme
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.importer import ZERO_ENUMERATION_ERROR_MSG, ImportAuthorizationError, ImporterError, ImportScope
from app.importer._service_guards import AuthorizedImportContext, authorize_import_actor, validate_bundle_silo_and_iban
from app.importer._smart_synonyms import FIELD_SYNONYMS
from app.importer.readers import RawWorkbook
from app.importer.schema import ImportCommitResult, ImportPreview, ImportWarning, WorkbookBundle
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.iam._auth_helpers import Argon2PasswordService
from app.iam.crypto import FieldCryptoService
from app.iam.step_up import StepUpCryptoError, StepUpRequiredError, verify_step_up_auth


class ImportWarningOut(BaseModel):
    sheet_name: str
    message: str
    row_number: int | None = None
    column_name: str | None = None
    code: str = "warning"
    severity: str = "warning"


class WorkbookScopeOptions(BaseModel):
    export_sections: tuple[str, ...] = ()
    import_strategies: tuple[Literal["append_upsert", "replace_scope"], ...] = ()
    smart_entities: tuple[str, ...] = ()
    can_create_owner_users: bool = False


class ColumnMappingSuggestionOut(BaseModel):
    source_column_index: int
    source_header: str
    target_field: str | None = None
    confidence: float = 0.0
    sample_values: list[str] = Field(default_factory=list)
    is_ignored: bool = False


class SheetMappingPreviewOut(BaseModel):
    source_sheet_name: str
    target_entity: str | None = None
    confidence: float = 0.0
    header_row_index: int | None = None
    data_row_count: int = 0
    is_ignored: bool = False
    ignore_reason: str | None = None
    column_mappings: list[ColumnMappingSuggestionOut] = Field(default_factory=list)
    sample_rows: list[list[str]] = Field(default_factory=list)


class ImportPreviewResponse(BaseModel):
    preview_token: str
    state_hash: str
    expires_at: datetime
    mode: str
    import_strategy: str
    source_filename: str = ""
    source_format: str = ""
    can_commit: bool
    counts: dict[str, int] = Field(default_factory=dict)
    warnings: list[ImportWarningOut] = Field(default_factory=list)
    sheet_previews: list[SheetMappingPreviewOut] = Field(default_factory=list)
    iban_change_detected: bool = False
    requires_totp: bool = False


class ImportCommitRequest(BaseModel):
    preview_token: str = Field(..., min_length=1)
    mode: Literal["standard", "smart"] = "standard"
    import_strategy: Literal["append_upsert", "replace_scope"] = "append_upsert"
    building_uuid: str | None = None
    create_owner_users: bool = False
    default_building_address: str | None = None
    mapping_overrides: dict[str, Any] | None = None
    totp_code: str | None = Field(default=None, max_length=16)
    current_password: str | None = Field(default=None, max_length=256)


class ImportCommitResponse(BaseModel):
    import_strategy: str
    mode: str
    oil_ledger_created: dict[str, int] = Field(default_factory=dict)
    buildings_created: int = 0
    buildings_updated: int = 0
    apartments_created: int = 0
    apartments_updated: int = 0
    owners_created: int = 0
    owners_updated: int = 0
    owner_users_created: int = 0
    allocation_shares_written: int = 0
    leases_created: int = 0
    leases_updated: int = 0
    expense_bills_created: int = 0
    expense_bills_updated: int = 0
    payments_created: int = 0
    payments_updated: int = 0
    oil_purchases_created: int = 0
    oil_purchases_updated: int = 0
    oil_tank_balances_created: int = 0
    oil_tank_balances_updated: int = 0
    carryovers_recorded: int = 0
    statements_recalculated: int = 0
    warnings: list[ImportWarningOut] = Field(default_factory=list)


def _warnings_out(warnings: tuple[ImportWarning, ...]) -> list[ImportWarningOut]:
    result = []
    for w in warnings:
        needs_confirmation = is_iban_step_up_warning(w)
        result.append(ImportWarningOut(
            sheet_name=w.sheet_name,
            message=w.message,
            row_number=w.row_number,
            column_name=w.column_name,
            code="iban_confirmation_required" if needs_confirmation else w.code,
            severity="warning" if needs_confirmation else w.severity,
        ))
    return result


def workbook_scope_options(
    actor: ActorContext,
    *,
    building_uuid: str | None,
    building_repo: BuildingRepositoryPort,
    iam_repo: IAMRepositoryPort,
    policy: SiloPolicyEngine,
    now: datetime,
) -> WorkbookScopeOptions:
    options = WorkbookScopeOptions()
    try:
        _, _, scope = resolve_export_scope_for_actor(
            actor, iam_repo=iam_repo, building_repo=building_repo, policy=policy, building_uuid=building_uuid,
        )
    except SiloAccessDeniedError:
        pass
    else:
        if scope.building_uuids != frozenset():
            options.export_sections = scope.effective_section_ids()

    for strategy in ("append_upsert", "replace_scope"):
        try:
            auth = authorize_import_actor(
                actor, ImportScope(import_strategy=strategy, target_building_uuid=building_uuid),
                iam_repo=iam_repo, building_repo=building_repo, now=now,
            )
        except ImportAuthorizationError:
            continue
        if auth.allowed_building_uuids == frozenset():
            continue
        options.import_strategies += (strategy,)
        if strategy == "append_upsert" and auth.role == "org_admin" and building_uuid is None:
            options.can_create_owner_users = True
        excluded = {"buildings", "allocation_shares", "oil"} if auth.ownership_silo_only else set()
        options.smart_entities = tuple(entity for entity in FIELD_SYNONYMS if entity not in excluded)
    return options


def preview_to_response(
    preview: ImportPreview,
    *,
    iban_change_detected: bool = False,
    requires_totp: bool = False,
) -> ImportPreviewResponse:
    """Serialize `ImportPreview` dataclass into `ImportPreviewResponse`."""
    return ImportPreviewResponse(
        preview_token=preview.preview_token,
        state_hash=preview.state_hash,
        expires_at=preview.expires_at,
        mode=preview.mode,
        import_strategy=preview.import_strategy,
        source_filename=preview.source_filename,
        source_format=preview.source_format,
        can_commit=preview.can_commit,
        counts=dict(preview.counts),
        warnings=_warnings_out(preview.warnings),
        sheet_previews=[
            SheetMappingPreviewOut(
                source_sheet_name=sp.source_sheet_name,
                target_entity=sp.target_entity,
                confidence=sp.confidence,
                header_row_index=sp.header_row_index,
                data_row_count=sp.data_row_count,
                is_ignored=sp.is_ignored,
                ignore_reason=sp.ignore_reason,
                column_mappings=[
                    ColumnMappingSuggestionOut(
                        source_column_index=cm.source_column_index,
                        source_header=cm.source_header,
                        target_field=cm.target_field,
                        confidence=cm.confidence,
                        sample_values=list(cm.sample_values),
                        is_ignored=cm.is_ignored,
                    )
                    for cm in sp.column_mappings
                ],
                sample_rows=[list(r) for r in sp.sample_rows],
            )
            for sp in preview.sheet_previews
        ],
        iban_change_detected=iban_change_detected,
        requires_totp=requires_totp,
    )


def commit_result_to_response(result: ImportCommitResult) -> ImportCommitResponse:
    """Serialize `ImportCommitResult` dataclass into `ImportCommitResponse`."""
    return ImportCommitResponse(
        import_strategy=result.import_strategy,
        mode=result.mode,
        buildings_created=result.buildings_created,
        buildings_updated=result.buildings_updated,
        apartments_created=result.apartments_created,
        apartments_updated=result.apartments_updated,
        owners_created=result.owners_created,
        owners_updated=result.owners_updated,
        owner_users_created=result.owner_users_created,
        allocation_shares_written=result.allocation_shares_written,
        leases_created=result.leases_created,
        leases_updated=result.leases_updated,
        expense_bills_created=result.expense_bills_created,
        expense_bills_updated=result.expense_bills_updated,
        payments_created=result.payments_created,
        payments_updated=result.payments_updated,
        oil_purchases_created=result.oil_purchases_created,
        oil_purchases_updated=result.oil_purchases_updated,
        oil_tank_balances_created=result.oil_tank_balances_created,
        oil_tank_balances_updated=result.oil_tank_balances_updated,
        oil_ledger_created=result.oil_ledger_created,
        carryovers_recorded=result.carryovers_recorded,
        statements_recalculated=result.statements_recalculated,
        warnings=_warnings_out(result.warnings),
    )


@dataclass(frozen=True, slots=True)
class StagedPreviewEntry:
    """Parsed spreadsheet staged between dry-run `/preview` and atomic `/commit`."""

    preview_token: str
    raw_workbook: RawWorkbook
    bundle: WorkbookBundle
    mode: str
    parse_has_errors: bool
    parse_warnings: tuple[ImportWarning, ...]
    default_building_address: str | None
    expires_at: datetime


class StagedPreviewStore:
    """Bounded, TTL-enforced in-memory store for staged preview workbooks."""

    def __init__(self, *, max_entries: int = 64) -> None:
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: dict[str, StagedPreviewEntry] = {}

    def put(self, entry: StagedPreviewEntry, *, now: datetime | None = None) -> None:
        ref = now or datetime.now(timezone.utc)
        with self._lock:
            self._prune_locked(ref)
            while len(self._entries) >= self._max_entries:
                self._entries.pop(next(iter(self._entries)), None)
            self._entries[entry.preview_token] = entry

    def get(self, token: str, *, now: datetime | None = None) -> StagedPreviewEntry | None:
        ref = now or datetime.now(timezone.utc)
        with self._lock:
            self._prune_locked(ref)
            return self._entries.get(token)

    def pop(self, token: str) -> None:
        with self._lock:
            self._entries.pop(token, None)

    def _prune_locked(self, now: datetime) -> None:
        for tok in [t for t, item in self._entries.items() if now > item.expires_at]:
            self._entries.pop(tok, None)


def is_iban_step_up_warning(warning: ImportWarning) -> bool:
    """Return True when a warning flags an IBAN change awaiting server-side 2FA/password step-up."""
    return warning.code == "iban_step_up_required" and "2FA step-up" in warning.message


def resolve_commit_step_up(
    bundle: WorkbookBundle,
    auth_ctx: AuthorizedImportContext,
    initial_scope: ImportScope,
    *,
    building_repo: BuildingRepositoryPort,
    crypto_service: FieldCryptoService | None,
    totp_code: str | None,
    current_password: str | None,
    now: datetime,
) -> ImportScope:
    """Enforce server-side 2FA/password verification only when the bundle changes an IBAN."""
    guard_warnings = validate_bundle_silo_and_iban(
        bundle, auth_ctx, initial_scope, building_repo=building_repo, crypto_service=crypto_service
    )
    if not any(is_iban_step_up_warning(w) for w in guard_warnings):
        return initial_scope
    if auth_ctx.user.totp_secret_enc and crypto_service is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Απαιτείται ενεργή υπηρεσία κρυπτογράφησης (FieldCryptoService) για επαλήθευση 2FA.",
        )
    try:
        verify_step_up_auth(
            auth_ctx.user,
            crypto_service=crypto_service,
            password_service=Argon2PasswordService(),
            totp_code=totp_code,
            current_password=current_password,
            now=now,
        )
    except StepUpRequiredError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except StepUpCryptoError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc
    return ImportScope(
        import_strategy=initial_scope.import_strategy,
        target_building_uuid=initial_scope.target_building_uuid,
        create_owner_users=initial_scope.create_owner_users,
        step_up_2fa_verified=True,
    )


def importer_http_exception(exc: ImporterError) -> HTTPException:
    """Translate importer exceptions to HTTP status codes with 404 Zero Enumeration."""
    if isinstance(exc, ImportAuthorizationError) and str(exc) == ZERO_ENUMERATION_ERROR_MSG:
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return HTTPException(status_code=getattr(exc, "http_status", 400), detail=str(exc))


def resolve_theme_param(theme: str | None):
    """Resolve a built-in ExcelTheme preset name or JSON override string."""
    if theme is None or not theme.strip():
        return None
    stripped = theme.strip()
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"Μη έγκυρο JSON theme: {exc.msg}") from exc
        if not isinstance(parsed, dict):
            raise HTTPException(status_code=400, detail="Το theme JSON πρέπει να είναι object.")
        return resolve_theme(parsed)
    return resolve_theme(stripped)


def parse_sections_param(sections: list[str] | None) -> frozenset[str] | None:
    """Parse repeated or comma-separated section names into a frozenset."""
    if not sections:
        return None
    cleaned = {part.strip() for item in sections for part in item.split(",") if part.strip()}
    return frozenset(cleaned) if cleaned else None


def parse_mapping_overrides_json(raw: str | None) -> dict[str, Any] | None:
    """Parse optional JSON string for `mapping_overrides` form parameter."""
    if raw is None or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Μη έγκυρο JSON στο πεδίο mapping_overrides: {exc.msg}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("Το mapping_overrides πρέπει να είναι JSON object.")
    return parsed


def _tenant_export_scope(
    actor: ActorContext,
    policy: SiloPolicyEngine,
    building_repo: BuildingRepositoryPort,
    org_id: int,
    all_buildings: list[Any],
    *,
    target: PolicyTarget,
    user_id: int | None,
    **options: Any,
) -> ExportScope:
    from app.presenters._portal_payments import resolve_tenant_payer_ids

    lease_uuids: set[str] = set()
    payer_uuids: set[str] = set()
    for bld in all_buildings:
        if target.building_uuid and bld.public_uuid != target.building_uuid:
            continue
        assert bld.id is not None
        for apt in building_repo.list_apartments_for_building(bld.id, organization_id=org_id, active_only=False):
            if target.apartment_uuid and apt.public_uuid != target.apartment_uuid:
                continue
            assert apt.id is not None
            for ls in building_repo.list_leases_for_apartment(apt.id, organization_id=org_id):
                if target.lease_uuid and ls.public_uuid != target.lease_uuid:
                    continue
                try:
                    policy.evaluate(actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=ls.public_uuid), AccessMode.READ)
                except SiloAccessDeniedError:
                    continue
                lease_uuids.add(ls.public_uuid)
                payers = building_repo.list_lease_payers(ls.id, organization_id=org_id, active_only=False)
                try:
                    payer_ids = resolve_tenant_payer_ids(actor, payers, user_id=user_id)
                except SiloAccessDeniedError:
                    continue
                payer_uuids.update(payer.public_uuid for payer in payers if payer.id in payer_ids)
    if not lease_uuids:
        raise SiloAccessDeniedError("Target not found.")
    return ExportScope(
        building_uuids=frozenset({target.building_uuid}) if target.building_uuid else None,
        apartment_uuids=frozenset({target.apartment_uuid}) if target.apartment_uuid else None,
        lease_uuids=frozenset(lease_uuids),
        lease_payer_uuids=frozenset(payer_uuids),
        silo="TENANCY_SILO",
        **options,
    )


def resolve_export_scope_for_actor(
    actor: ActorContext,
    *,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    policy: SiloPolicyEngine,
    building_uuid: str | None = None,
    apartment_uuid: str | None = None,
    lease_uuid: str | None = None,
    sections: frozenset[str] | None = None,
    include_inactive: bool = True,
    year: int | None = None,
    month: int | None = None,
) -> tuple[int, str, ExportScope]:
    """Resolve organization ID, org UUID, and Silo-scoped `ExportScope` with 404 Zero Enumeration."""
    org = iam_repo.get_organization_by_uuid(actor.organization_uuid)
    if org is None or org.id is None or not org.is_active:
        raise SiloAccessDeniedError("Target not found.")
    org_id = org.id
    target = PolicyTarget(building_uuid=building_uuid, apartment_uuid=apartment_uuid, lease_uuid=lease_uuid)
    all_buildings = building_repo.list_buildings(organization_id=org_id, active_only=False)
    common_kw = dict(sections=sections, include_inactive=include_inactive, year=year, month=month)

    if actor.is_magic_link:
        linked_user = iam_repo.get_user_by_uuid(actor.user_uuid) if actor.user_uuid is not None else None
        return org_id, org.public_uuid, _tenant_export_scope(
            actor, policy, building_repo, org_id, all_buildings,
            target=target, user_id=linked_user.id if linked_user is not None else None, **common_kw,
        )

    if not actor.user_uuid:
        raise SiloAccessDeniedError("Target not found.")
    user = iam_repo.get_user_by_uuid(actor.user_uuid)
    if user is None or user.id is None or not user.is_active:
        raise SiloAccessDeniedError("Target not found.")

    role = actor.active_role.strip().lower()
    active_roles = [r for r in iam_repo.list_active_user_roles(user.id, organization_id=org_id) if r.role == role]
    if not active_roles and role != "emergency_delegate":
        raise SiloAccessDeniedError("Target not found.")

    is_org_level_admin = (
        role == "org_admin" and any(r.scope_type == "organization" for r in active_roles)
    )
    if is_org_level_admin:
        if lease_uuid is not None:
            policy.evaluate(actor, DataSilo.TENANCY_SILO, target, AccessMode.READ)
        elif apartment_uuid is not None:
            policy.evaluate(actor, DataSilo.OWNERSHIP_SILO, target, AccessMode.READ)
        elif building_uuid is not None:
            policy.evaluate(actor, DataSilo.BUILDING_SILO, target, AccessMode.READ)
        return org_id, org.public_uuid, ExportScope(
            building_uuids=frozenset({building_uuid}) if building_uuid else None,
            apartment_uuids=frozenset({apartment_uuid}) if apartment_uuid else None,
            lease_uuids=frozenset({lease_uuid}) if lease_uuid else None,
            silo="ALL",
            **common_kw,
        )

    is_building_silo_accountant = role == "accountant" and any(
        r.scope_type in {"organization", "building"} or r.granted_by_user_id is None for r in active_roles
    )
    if role in {"building_admin", "field_staff"} or is_building_silo_accountant:
        if lease_uuid is not None:
            raise SiloAccessDeniedError("Target not found.")
        if building_uuid or apartment_uuid:
            policy.evaluate(actor, DataSilo.BUILDING_SILO, target, AccessMode.READ)
        permitted_blds: set[str] = set()
        for bld in all_buildings:
            try:
                policy.evaluate(actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld.public_uuid), AccessMode.READ)
                permitted_blds.add(bld.public_uuid)
            except SiloAccessDeniedError:
                continue
        return org_id, org.public_uuid, ExportScope(
            building_uuids=frozenset({building_uuid}) if building_uuid else frozenset(permitted_blds),
            apartment_uuids=frozenset({apartment_uuid}) if apartment_uuid else None,
            silo="BUILDING_SILO",
            **common_kw,
        )

    if role in {"unit_owner", "co_owner", "property_manager", "accountant", "agent"}:
        if lease_uuid is not None:
            policy.evaluate(actor, DataSilo.TENANCY_SILO, target, AccessMode.READ)
        elif apartment_uuid is not None:
            policy.evaluate(actor, DataSilo.OWNERSHIP_SILO, target, AccessMode.READ)
        elif building_uuid is not None:
            policy.evaluate(actor, DataSilo.BUILDING_SILO, target, AccessMode.READ)

        permitted_apts: set[str] = set()
        for bld in all_buildings:
            assert bld.id is not None
            if building_uuid and bld.public_uuid != building_uuid:
                continue
            for apt in building_repo.list_apartments_for_building(bld.id, organization_id=org_id, active_only=False):
                try:
                    policy.evaluate(
                        actor,
                        DataSilo.OWNERSHIP_SILO,
                        PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid),
                        AccessMode.READ,
                    )
                    permitted_apts.add(apt.public_uuid)
                except SiloAccessDeniedError:
                    continue
        if not permitted_apts:
            raise SiloAccessDeniedError("Target not found.")
        return org_id, org.public_uuid, ExportScope(
            building_uuids=frozenset({building_uuid}) if building_uuid else None,
            apartment_uuids=frozenset({apartment_uuid}) if apartment_uuid else frozenset(permitted_apts),
            lease_uuids=frozenset({lease_uuid}) if lease_uuid else None,
            silo="OWNERSHIP_SILO",
            **common_kw,
        )

    if role in {"tenant", "co_tenant"}:
        return org_id, org.public_uuid, _tenant_export_scope(
            actor, policy, building_repo, org_id, all_buildings, target=target, user_id=user.id, **common_kw,
        )

    raise SiloAccessDeniedError("Target not found.")
