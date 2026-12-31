"""FastAPI v2 Data I/O (XLSX Export, Standard/Smart Import) & PDF Endpoints.

All endpoints are synchronous `def` routes executed in FastAPI's threadpool and
enforce 3-Silo RBAC + Zero Enumeration (HTTP 404) via `SiloPolicyEngine`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.engines._common import EngineError
from app.exporter import ExcelExporter, ThemeValidationError
from app.iam.crypto import CryptoConfigurationError, FieldCryptoService, get_field_crypto_service
from app.iam.dependencies import (
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_rent_repository,
    get_silo_policy_engine,
    require_silo_access,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyDecision, SiloPolicyEngine
from app.iam.subscription_guard import SubscriptionPolicyGuard, SubscriptionRequiredError
from app.importer import (
    PREVIEW_TOKEN_TTL_SECONDS,
    CanonicalExcelAdapter,
    ImporterError,
    ImportScope,
    PreviewTokenError,
    PreviewTokenStore,
    SmartHeuristicAdapter,
    WorkbookImportService,
    read_spreadsheet,
)
from app.importer._service_guards import authorize_import_actor
from app.pdf_generator import (
    render_doorbells_html,
    render_doorbells_pdf,
    render_notice_html,
    render_notice_pdf,
    render_receipt_html,
    render_receipt_pdf,
    render_utilities_table_html,
    render_utilities_table_pdf,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.repositories.rent_interfaces import RentRepositoryPort
from app.routers._data_io_helpers import (
    ImportCommitRequest,
    ImportCommitResponse,
    ImportPreviewResponse,
    StagedPreviewEntry,
    StagedPreviewStore,
    WorkbookScopeOptions,
    commit_result_to_response,
    importer_http_exception,
    is_iban_step_up_warning,
    parse_mapping_overrides_json,
    parse_sections_param,
    preview_to_response,
    resolve_commit_step_up,
    resolve_export_scope_for_actor,
    resolve_theme_param,
    workbook_scope_options,
)
from app.routers._data_io_pdf import (
    load_common_charge_notice_document,
    load_doorbells_document,
    load_lease_notice_document,
    load_lease_receipt_document,
    load_utilities_table_document,
    render_pdf_or_html,
    resolve_org_id_or_404,
)

router = APIRouter(prefix="/api/v2", tags=["data-io-v2"])

_DEFAULT_PREVIEW_STORE = PreviewTokenStore(PREVIEW_TOKEN_TTL_SECONDS)
_DEFAULT_STAGED_STORE = StagedPreviewStore(max_entries=64)


def get_ledger_repository(db: Session = Depends(get_db)) -> LedgerRepositoryPort:
    """Provide a request-scoped `LedgerRepositoryPort` backed by SQLAlchemy."""
    return SQLAlchemyLedgerRepository(db)


def get_optional_crypto_service() -> FieldCryptoService | None:
    """Return `FieldCryptoService` when configured via env, or `None` otherwise."""
    try:
        return get_field_crypto_service()
    except CryptoConfigurationError:
        return None


def get_preview_token_store() -> PreviewTokenStore:
    """Return the shared TTL-enforced dry-run `PreviewTokenStore`."""
    return _DEFAULT_PREVIEW_STORE


def get_staged_preview_store() -> StagedPreviewStore:
    """Return the shared TTL-enforced `StagedPreviewStore`."""
    return _DEFAULT_STAGED_STORE


@router.get("/data-exchange/options")
def get_workbook_options(
    response: Response,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    building_uuid: str | None = Query(default=None),
) -> dict[Literal["organization", "building"], WorkbookScopeOptions]:
    """Return workbook options for the active role and the requested workspace building."""
    response.headers["Cache-Control"] = "no-store"
    scopes = {"organization": None}
    if building_uuid:
        scopes["building"] = building_uuid
    now = datetime.now(timezone.utc)
    return {
        key: workbook_scope_options(
            actor, building_uuid=target, building_repo=building_repo, iam_repo=iam_repo, policy=policy, now=now,
        )
        for key, target in scopes.items()
    }


@router.get("/export/xlsx")
def export_xlsx(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    policy: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    crypto: Annotated[FieldCryptoService | None, Depends(get_optional_crypto_service)],
    theme: str | None = Query(default=None),
    building_uuid: str | None = Query(default=None),
    apartment_uuid: str | None = Query(default=None),
    lease_uuid: str | None = Query(default=None),
    sections: list[str] | None = Query(default=None),
    year: int | None = Query(default=None, ge=1900, le=2200),
    month: int | None = Query(default=None, ge=1, le=12),
    include_inactive: bool = Query(default=True),
    lang: str = Query(default="el"),
) -> Response:
    """Export Silo-scoped organization/building/unit data as a canonical styled `.xlsx` workbook."""
    try:
        resolved_theme = resolve_theme_param(theme)
        parsed_sections = parse_sections_param(sections)
    except (ThemeValidationError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    try:
        org_id, org_uuid, scope = resolve_export_scope_for_actor(
            actor,
            iam_repo=iam_repo,
            building_repo=building_repo,
            policy=policy,
            building_uuid=building_uuid,
            apartment_uuid=apartment_uuid,
            lease_uuid=lease_uuid,
            sections=parsed_sections,
            include_inactive=include_inactive,
            year=year,
            month=month,
        )
    except SiloAccessDeniedError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if not scope.effective_sheets():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    exporter = ExcelExporter(theme=resolved_theme, crypto_service=crypto)
    xlsx_bytes = exporter.export_organization_to_xlsx(
        building_repo,
        ledger_repo,
        org_id,
        rent_repo=rent_repo,
        scope=scope,
        theme=resolved_theme,
        crypto_service=crypto,
        organization_uuid=org_uuid,
        lang=lang,
    )
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="koinohrista_export.xlsx"'},
    )


@router.post("/import/preview", response_model=ImportPreviewResponse)
def import_preview(
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    crypto: Annotated[FieldCryptoService | None, Depends(get_optional_crypto_service)],
    preview_store: Annotated[PreviewTokenStore, Depends(get_preview_token_store)],
    staged_store: Annotated[StagedPreviewStore, Depends(get_staged_preview_store)],
    file: UploadFile = File(...),
    mode: str = Form("standard"),
    import_strategy: str = Form("append_upsert"),
    building_uuid: str | None = Form(default=None),
    default_building_address: str | None = Form(default=None),
    mapping_overrides: str | None = Form(default=None),
    create_owner_users: bool = Form(default=False),
) -> ImportPreviewResponse:
    """Parse an uploaded `.xlsx`/`.ods`/`.xls` file (10MB guard) and return a 10-min TTL Dry-Run Preview."""
    eff_mode = (request.query_params.get("mode") or mode).strip().lower()
    if eff_mode not in {"standard", "smart"}:
        raise HTTPException(status_code=400, detail="Το mode πρέπει να είναι 'standard' ή 'smart'.")

    eff_strategy = (request.query_params.get("import_strategy") or import_strategy).strip()
    eff_bld_uuid = request.query_params.get("building_uuid") or building_uuid
    eff_default_addr = request.query_params.get("default_building_address") or default_building_address
    eff_overrides_raw = request.query_params.get("mapping_overrides") or mapping_overrides

    try:
        overrides_dict = parse_mapping_overrides_json(eff_overrides_raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    now = datetime.now(timezone.utc)
    try:
        scope = ImportScope(
            import_strategy=eff_strategy,
            target_building_uuid=eff_bld_uuid,
            step_up_2fa_verified=False,
            create_owner_users=create_owner_users,
        )
        auth_ctx = authorize_import_actor(actor, scope, iam_repo=iam_repo, building_repo=building_repo, now=now)
        raw_wb = read_spreadsheet(file.file, filename=file.filename or "workbook.xlsx")
        if eff_mode == "standard":
            parsed = CanonicalExcelAdapter().parse_workbook(raw_wb)
            parse_has_errors = parsed.has_errors
        else:
            parsed = SmartHeuristicAdapter().parse_workbook(
                raw_wb,
                default_building_address=eff_default_addr,
                mapping_overrides=overrides_dict,
            )
            parse_has_errors = not parsed.can_commit

        service = WorkbookImportService(db, crypto_service=crypto, preview_store=preview_store)
        preview = service.preview(
            parsed.bundle,
            actor,
            scope=scope,
            mode=eff_mode,
            source_filename=raw_wb.filename,
            existing_warnings=parsed.warnings,
            sheet_previews=parsed.sheet_previews,
            as_of=now,
        )
    except ImporterError as exc:
        raise importer_http_exception(exc) from exc

    staged_store.put(
        StagedPreviewEntry(
            preview_token=preview.preview_token,
            raw_workbook=raw_wb,
            bundle=parsed.bundle,
            mode=eff_mode,
            parse_has_errors=parse_has_errors,
            parse_warnings=parsed.warnings,
            default_building_address=eff_default_addr,
            expires_at=preview.expires_at,
        ),
        now=now,
    )
    iban_change_detected = any(is_iban_step_up_warning(w) for w in preview.warnings)
    requires_totp = iban_change_detected and bool(auth_ctx.user.totp_secret_enc)
    has_non_step_up_errors = any(
        w.severity == "error" and not is_iban_step_up_warning(w) for w in preview.warnings
    )
    response = preview_to_response(
        preview,
        iban_change_detected=iban_change_detected,
        requires_totp=requires_totp,
    )
    response.can_commit = (not has_non_step_up_errors) and (not parse_has_errors)
    return response


@router.post("/import/commit", response_model=ImportCommitResponse)
def import_commit(
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    crypto: Annotated[FieldCryptoService | None, Depends(get_optional_crypto_service)],
    preview_store: Annotated[PreviewTokenStore, Depends(get_preview_token_store)],
    staged_store: Annotated[StagedPreviewStore, Depends(get_staged_preview_store)],
    payload: ImportCommitRequest | None = Body(default=None),
    preview_token: str | None = Query(default=None),
    mode: Literal["standard", "smart"] = Query(default="standard"),
    import_strategy: Literal["append_upsert", "replace_scope"] = Query(default="append_upsert"),
    building_uuid: str | None = Query(default=None),
    default_building_address: str | None = Query(default=None),
    totp_code: str | None = Query(default=None, max_length=16),
    current_password: str | None = Query(default=None, max_length=256),
) -> ImportCommitResponse:
    """Commit a dry-run previewed workbook in 1 atomic DB transaction with Silo, subscription & IBAN step-up checks."""
    eff_token = payload.preview_token if payload is not None else (preview_token or "")
    eff_mode = payload.mode if payload is not None else mode
    eff_strategy = payload.import_strategy if payload is not None else import_strategy
    eff_bld_uuid = payload.building_uuid if payload is not None else building_uuid
    create_owner_users = payload.create_owner_users if payload is not None else False
    eff_default_addr = payload.default_building_address if payload is not None else default_building_address
    eff_overrides = payload.mapping_overrides if payload is not None else None
    eff_totp = payload.totp_code if (payload is not None and payload.totp_code is not None) else totp_code
    eff_pwd = payload.current_password if (payload is not None and payload.current_password is not None) else current_password

    if not eff_token.strip():
        raise HTTPException(status_code=400, detail="Απαιτείται έγκυρο preview_token.")

    now = datetime.now(timezone.utc)
    try:
        initial_scope = ImportScope(
            import_strategy=eff_strategy,
            target_building_uuid=eff_bld_uuid,
            step_up_2fa_verified=False,
            create_owner_users=create_owner_users,
        )
        auth_ctx = authorize_import_actor(actor, initial_scope, iam_repo=iam_repo, building_repo=building_repo, now=now)
        SubscriptionPolicyGuard().check_write_access(auth_ctx.org, as_of=now)

        staged = staged_store.get(eff_token, now=now)
        if staged is None:
            raise PreviewTokenError("Μη έγκυρο, ληγμένο ή ήδη χρησιμοποιημένο preview_token.")

        bundle = staged.bundle
        parse_has_errors = staged.parse_has_errors
        parse_warnings = staged.parse_warnings

        if eff_mode == "smart" and (
            eff_overrides is not None
            or (eff_default_addr and eff_default_addr != staged.default_building_address)
        ):
            smart_res = SmartHeuristicAdapter().parse_workbook(
                staged.raw_workbook,
                default_building_address=eff_default_addr or staged.default_building_address,
                mapping_overrides=eff_overrides,
            )
            bundle = smart_res.bundle
            parse_has_errors = not smart_res.can_commit
            parse_warnings = smart_res.warnings

        if parse_has_errors:
            err_msgs = [w.message for w in parse_warnings if w.severity == "error"]
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="; ".join(err_msgs) if err_msgs else "Το αρχείο περιέχει σφάλματα ανάλυσης.",
            )

        commit_scope = resolve_commit_step_up(
            bundle,
            auth_ctx,
            initial_scope,
            building_repo=building_repo,
            crypto_service=crypto,
            totp_code=eff_totp,
            current_password=eff_pwd,
            now=now,
        )
        service = WorkbookImportService(db, crypto_service=crypto, preview_store=preview_store)
        result = service.commit(
            bundle,
            actor,
            scope=commit_scope,
            preview_token=eff_token,
            mode=eff_mode,
            ip_address=request.client.host if request.client else None,
            as_of=now,
        )
    except SubscriptionRequiredError as exc:
        raise HTTPException(status_code=status.HTTP_402_PAYMENT_REQUIRED, detail=str(exc)) from exc
    except ImporterError as exc:
        raise importer_http_exception(exc) from exc
    except EngineError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc

    staged_store.pop(eff_token)
    return commit_result_to_response(result)


@router.get("/buildings/{building_uuid}/pdf/utilities-table")
def get_building_utilities_table_pdf(
    building_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    _decision: Annotated[PolicyDecision, Depends(require_silo_access(DataSilo.BUILDING_SILO, AccessMode.READ))],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    year: int | None = Query(default=None, ge=1900, le=2200),
    month: int | None = Query(default=None, ge=1, le=12),
    lang: str = Query(default="el"),
    format: Literal["pdf", "html"] = Query(default="pdf"),
) -> Response:
    """Render the building-wide monthly utilities summary table as PDF (or HTML)."""
    org_id = resolve_org_id_or_404(iam_repo, actor)
    try:
        doc_data = load_utilities_table_document(
            building_uuid=building_uuid, org_id=org_id,
            building_repo=building_repo, ledger_repo=ledger_repo,
            year=year, month=month, lang=lang,
        )
    except SiloAccessDeniedError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found") from exc
    except EngineError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc

    return render_pdf_or_html(
        fmt=format,
        html_renderer=render_utilities_table_html,
        pdf_renderer=render_utilities_table_pdf,
        doc_data=doc_data,
        filename=f"utilities_table_{doc_data.statement.statement.year}_{doc_data.statement.statement.month:02d}.pdf",
    )


@router.get("/buildings/{building_uuid}/pdf/doorbells")
def get_building_doorbells_pdf(
    building_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    _decision: Annotated[PolicyDecision, Depends(require_silo_access(DataSilo.BUILDING_SILO, AccessMode.READ))],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    year: int | None = Query(default=None, ge=1900, le=2200),
    month: int | None = Query(default=None, ge=1, le=12),
    lang: str = Query(default="el"),
    include_closed: bool = Query(default=False),
    format: Literal["pdf", "html"] = Query(default="pdf"),
) -> Response:
    """Render building doorbell nameplates (§2.6) as PDF (or HTML)."""
    org_id = resolve_org_id_or_404(iam_repo, actor)
    try:
        doc_data = load_doorbells_document(
            building_uuid=building_uuid, org_id=org_id,
            building_repo=building_repo, ledger_repo=ledger_repo,
            year=year, month=month, lang=lang, include_closed=include_closed,
        )
    except SiloAccessDeniedError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found") from exc

    return render_pdf_or_html(
        fmt=format,
        html_renderer=render_doorbells_html,
        pdf_renderer=render_doorbells_pdf,
        doc_data=doc_data,
        filename=f"doorbells_{doc_data.year}_{doc_data.month:02d}.pdf",
    )


@router.get("/leases/{lease_uuid}/pdf/receipt")
def get_lease_receipt_pdf(
    lease_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    year: int | None = Query(default=None, ge=1900, le=2200),
    month: int | None = Query(default=None, ge=1, le=12),
    lang: str = Query(default="el"),
    format: Literal["pdf", "html"] = Query(default="pdf"),
) -> Response:
    """Render a tenant/lease payment receipt as PDF (or HTML)."""
    org_id = resolve_org_id_or_404(iam_repo, actor)
    try:
        doc_data = load_lease_receipt_document(
            lease_uuid=lease_uuid, org_id=org_id, actor=actor,
            iam_repo=iam_repo, building_repo=building_repo, ledger_repo=ledger_repo,
            rent_repo=rent_repo, policy_engine=policy_engine,
            year=year, month=month, lang=lang,
        )
    except SiloAccessDeniedError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found") from exc

    return render_pdf_or_html(
        fmt=format,
        html_renderer=render_receipt_html,
        pdf_renderer=render_receipt_pdf,
        doc_data=doc_data,
        filename=f"receipt_{doc_data.year}_{doc_data.month:02d}.pdf",
    )


@router.get("/buildings/{building_uuid}/common-charge-notices/{assessment_uuid}")
def get_common_charge_notice_pdf(
    building_uuid: str,
    assessment_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    year: int = Query(ge=1900, le=2200),
    month: int = Query(ge=1, le=12),
    lang: str = Query(default="el"),
    format: Literal["pdf", "html"] = Query(default="pdf"),
) -> Response:
    """Render a building-silo notice with the persisted issued assessment."""
    org_id = resolve_org_id_or_404(iam_repo, actor)
    try:
        doc_data = load_common_charge_notice_document(
            building_uuid=building_uuid, assessment_uuid=assessment_uuid,
            year=year, month=month, org_id=org_id, actor=actor, iam_repo=iam_repo,
            building_repo=building_repo, ledger_repo=ledger_repo, policy_engine=policy_engine, lang=lang,
        )
    except SiloAccessDeniedError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found") from exc
    response = render_pdf_or_html(
        fmt=format,
        html_renderer=render_notice_html,
        pdf_renderer=render_notice_pdf,
        doc_data=doc_data,
        filename=f"notice_{year}_{month:02d}.pdf",
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.get("/leases/{lease_uuid}/pdf/notice")
def get_lease_notice_pdf(
    lease_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    _decision: Annotated[PolicyDecision, Depends(require_silo_access(DataSilo.TENANCY_SILO, AccessMode.READ))],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    year: int | None = Query(default=None, ge=1900, le=2200),
    month: int | None = Query(default=None, ge=1, le=12),
    lang: str = Query(default="el"),
    format: Literal["pdf", "html"] = Query(default="pdf"),
) -> Response:
    """Render a tenant/lease common-charges notice as PDF (or HTML)."""
    org_id = resolve_org_id_or_404(iam_repo, actor)
    try:
        doc_data = load_lease_notice_document(
            lease_uuid=lease_uuid, org_id=org_id, actor=actor,
            iam_repo=iam_repo, building_repo=building_repo, ledger_repo=ledger_repo,
            year=year, month=month, lang=lang,
        )
    except SiloAccessDeniedError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found") from exc

    return render_pdf_or_html(
        fmt=format,
        html_renderer=render_notice_html,
        pdf_renderer=render_notice_pdf,
        doc_data=doc_data,
        filename=f"notice_{doc_data.year}_{doc_data.month:02d}.pdf",
    )
