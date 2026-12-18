"""FastAPI v2 Settings, Profile, 2FA TOTP & PDF Templates Router (``/api/v2/settings/*``).

All routes are synchronous ``def`` endpoints executed in FastAPI's threadpool,
enforcing 3-Silo RBAC + Zero Enumeration (HTTP 404) via ``SiloPolicyEngine``
and ``SubscriptionPolicyGuard`` (HTTP 402 in SaaS mode).
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.iam.dependencies import (
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.iam.subscription_guard import SubscriptionRequiredError
from app.pdf_generator import PdfRenderError
from app.presenters import SettingsContextViewModel, SettingsPresenter
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.routers._ingestion_deps import get_ledger_repository
from app.schemas.settings import (
    SettingsPasswordChangeRequest,
    SettingsPasswordChangeResponse,
    SettingsProfileOut,
    SettingsProfileUpdateRequest,
    TemplateDeleteResponse,
    TemplateOut,
    TemplatePlaceholderOut,
    TemplatePreviewRequest,
    TemplateUpdateRequest,
    TotpConfirmRequest,
    TotpDisableRequest,
    TotpSetupResponse,
    TotpStatusResponse,
)
from app.services import AccountError, AccountService, TemplateError, TemplateService
from app.services._template_preview import TemplateView

router = APIRouter(prefix="/api/v2/settings", tags=["settings-v2"])


def _client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host
    return None


def _handle_settings_error(exc: Exception) -> HTTPException:
    if isinstance(exc, SiloAccessDeniedError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    if isinstance(exc, SubscriptionRequiredError):
        return HTTPException(status_code=status.HTTP_402_PAYMENT_REQUIRED, detail=str(exc))
    if isinstance(exc, PdfRenderError):
        return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    if isinstance(exc, (AccountError, TemplateError)):
        return HTTPException(status_code=exc.http_status, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _template_view_to_out(view: TemplateView) -> TemplateOut:
    return TemplateOut(
        template_key=view.template_key,  # type: ignore[arg-type]
        lang=view.lang,
        scope_type=view.scope_type,  # type: ignore[arg-type]
        scope_uuid=view.scope_uuid,
        is_customized=view.is_customized,
        custom_title=view.custom_title,
        custom_body=view.custom_body,
        custom_css=view.custom_css,
        default_body=view.default_body,
        placeholder_catalog=[
            TemplatePlaceholderOut(key=item["key"], group=item["group"])
            for item in view.placeholder_catalog
        ],
        updated_at=view.updated_at,
    )


@router.get("/context", response_model=SettingsContextViewModel)
def get_settings_context(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    building_uuid: str | None = Query(default=None),
) -> SettingsContextViewModel:
    """Return Silo-scoped settings context, capabilities, and masked IBAN summaries."""
    presenter = SettingsPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        policy_engine=policy_engine,
    )
    try:
        return presenter.present(actor, building_uuid=building_uuid)
    except Exception as exc:
        raise _handle_settings_error(exc) from exc


@router.patch("/profile", response_model=SettingsProfileOut)
def update_settings_profile(
    request: Request,
    payload: SettingsProfileUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
) -> SettingsProfileOut:
    """Update user profile, locale pack, and accessibility preferences."""
    kwargs: dict[str, object] = {}
    fields = payload.model_fields_set
    if payload.clear_phone:
        kwargs["phone_e164"] = None
    elif "phone_e164" in fields:
        kwargs["phone_e164"] = payload.phone_e164

    for key in (
        "ui_language",
        "reporting_currency",
        "locale_country_code",
        "tax_residence_country",
        "preferred_messaging",
        "font_scale_pct",
        "theme_mode",
        "accent_preset",
    ):
        if key in fields:
            val = getattr(payload, key)
            if val is not None:
                kwargs[key] = val

    if "accent_custom_hex" in fields:
        kwargs["accent_custom_hex"] = payload.accent_custom_hex

    try:
        res = AccountService(iam_repo).update_profile(
            actor,
            ip_address=_client_ip(request),
            **kwargs,  # type: ignore[arg-type]
        )
        db.commit()
    except Exception as exc:
        raise _handle_settings_error(exc) from exc

    u = res.user
    return SettingsProfileOut(
        public_uuid=u.public_uuid,
        email=u.email,
        phone_e164=u.phone_e164,
        ui_language=u.ui_language,
        reporting_currency=u.reporting_currency,
        locale_country_code=u.locale_country_code,
        tax_residence_country=u.tax_residence_country,
        preferred_messaging=u.preferred_messaging,
        font_scale_pct=u.font_scale_pct,
        theme_mode=u.theme_mode,
        accent_preset=res.accent_preset,
        accent_custom_hex=res.accent_custom_hex,
        totp_enabled=res.totp_enabled,
        is_platform_admin=u.is_platform_admin,
    )


@router.post("/password", response_model=SettingsPasswordChangeResponse)
def change_settings_password(
    request: Request,
    payload: SettingsPasswordChangeRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
) -> SettingsPasswordChangeResponse:
    """Verify current Argon2id password and rotate to a new password."""
    try:
        res = AccountService(iam_repo).change_password(
            actor,
            current_password=payload.current_password,
            new_password=payload.new_password,
            revoke_other_sessions=payload.revoke_other_sessions,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_settings_error(exc) from exc
    return SettingsPasswordChangeResponse(
        changed=True,
        revoked_sessions_count=res.revoked_sessions_count,
    )


@router.post("/2fa/setup", response_model=TotpSetupResponse)
def setup_settings_2fa(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
) -> TotpSetupResponse:
    """Generate an ephemeral TOTP secret, ``otpauth://`` URI, and pure-Python SVG QR."""
    try:
        challenge = AccountService(iam_repo).begin_totp_setup(actor)
    except Exception as exc:
        raise _handle_settings_error(exc) from exc
    return TotpSetupResponse(
        secret_b32=challenge.secret_b32,
        otpauth_uri=challenge.otpauth_uri,
        qr_svg=challenge.qr_svg,
        issuer=challenge.issuer,
        account_name=challenge.account_name,
    )


@router.post("/2fa/confirm", response_model=TotpStatusResponse)
def confirm_settings_2fa(
    request: Request,
    payload: TotpConfirmRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
) -> TotpStatusResponse:
    """Verify a 6-digit TOTP code and persist encrypted 2FA secret."""
    try:
        res = AccountService(iam_repo).confirm_totp_setup(
            actor,
            secret_b32=payload.secret_b32,
            totp_code=payload.totp_code,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_settings_error(exc) from exc
    return TotpStatusResponse(totp_enabled=res.totp_enabled)


@router.post("/2fa/disable", response_model=TotpStatusResponse)
def disable_settings_2fa(
    request: Request,
    payload: TotpDisableRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
) -> TotpStatusResponse:
    """Disable 2FA TOTP after verifying current password and valid TOTP code."""
    try:
        res = AccountService(iam_repo).disable_totp(
            actor,
            current_password=payload.current_password,
            totp_code=payload.totp_code,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_settings_error(exc) from exc
    return TotpStatusResponse(totp_enabled=res.totp_enabled)


@router.get("/templates/{template_key}", response_model=TemplateOut)
def get_settings_template(
    template_key: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    lang: str = Query(default="el"),
    building_uuid: str | None = Query(default=None),
) -> TemplateOut:
    """Load effective Silo-scoped PDF template via cascade."""
    svc = TemplateService(iam_repo, building_repo, ledger_repo, policy_engine=policy_engine)
    try:
        view = svc.get_template(actor, template_key, lang=lang, building_uuid=building_uuid)
    except Exception as exc:
        raise _handle_settings_error(exc) from exc
    return _template_view_to_out(view)


@router.put("/templates/{template_key}", response_model=TemplateOut)
def update_settings_template(
    request: Request,
    template_key: str,
    payload: TemplateUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> TemplateOut:
    """Create or update a Silo-scoped custom PDF template."""
    svc = TemplateService(iam_repo, building_repo, ledger_repo, policy_engine=policy_engine)
    try:
        view = svc.save_template(
            actor,
            template_key,
            lang=payload.lang,
            building_uuid=payload.building_uuid,
            scope_type=payload.scope_type,
            custom_title=payload.custom_title,
            custom_body=payload.custom_body,
            custom_css=payload.custom_css,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_settings_error(exc) from exc
    return _template_view_to_out(view)


@router.delete("/templates/{template_key}", response_model=TemplateDeleteResponse)
def delete_settings_template(
    request: Request,
    template_key: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    lang: str = Query(default="el"),
    building_uuid: str | None = Query(default=None),
    scope_type: Literal["organization", "building", "owner"] | None = Query(default=None),
) -> TemplateDeleteResponse:
    """Reset a Silo-scoped custom PDF template back to cascade/default."""
    svc = TemplateService(iam_repo, building_repo, ledger_repo, policy_engine=policy_engine)
    try:
        view = svc.reset_template(
            actor,
            template_key,
            lang=lang,
            building_uuid=building_uuid,
            scope_type=scope_type,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_settings_error(exc) from exc
    return TemplateDeleteResponse(
        deleted=True,
        template_key=view.template_key,  # type: ignore[arg-type]
        scope_type=scope_type or view.scope_type,
    )


@router.post("/templates/{template_key}/preview")
def preview_settings_template(
    template_key: str,
    payload: TemplatePreviewRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> Response:
    """Render live 1-page A4 Receipt (Combined Mode) or Notice preview in PDF or HTML."""
    svc = TemplateService(iam_repo, building_repo, ledger_repo, policy_engine=policy_engine)
    try:
        res = svc.render_template_preview(
            actor,
            template_key,
            custom_title=payload.custom_title,
            custom_body=payload.custom_body,
            custom_css=payload.custom_css,
            lang=payload.lang,
            building_uuid=payload.building_uuid,
            combined_mode=payload.combined_mode,
            fmt=payload.fmt,
        )
    except Exception as exc:
        raise _handle_settings_error(exc) from exc

    if res.fmt == "html":
        return HTMLResponse(content=str(res.content))
    return Response(
        content=res.content,
        media_type=res.media_type,
        headers={"Content-Disposition": f'inline; filename="{res.filename}"'},
    )
