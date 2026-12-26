"""Pure hexagonal TemplateService for Silo-scoped PDF templates and previews.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from app._pdf_i18n import base_lang, get_default_template_body, get_placeholder_catalog, sanitize_css
from app.domain.building import BuildingRecord
from app.domain.iam import (
    DocumentTemplateRecord,
    IamAuditLogRecord,
    IamOrganizationRecord,
    IamUserRecord,
    IamUserRoleRecord,
)
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import DataSilo, PolicyTarget, SiloPolicyEngine
from app.iam.subscription_guard import check_write_access
from app.pdf_generator import (
    NoticeDocumentData,
    ReceiptDocumentData,
    render_notice_html,
    render_notice_pdf,
    render_receipt_html,
    render_receipt_pdf,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.services._template_preview import (
    MAX_BODY_LENGTH,
    MAX_CSS_LENGTH,
    MAX_TITLE_LENGTH,
    VALID_PREVIEW_FORMATS,
    TemplateError,
    TemplateNotFoundError,
    TemplatePreviewResult,
    TemplateValidationError,
    TemplateView,
    load_preview_sample,
    matching_building_admin_roles,
    normalize_scope_type,
    normalize_template_key,
    resolve_building_admin_scope,
    resolve_effective_document_template,
    resolve_org_admin_scope,
    resolve_owner_scope,
    resolve_scope_id_and_uuid,
    validate_optional_text,
)


class TemplateService:
    """Pure hexagonal service for Silo-scoped PDF templates and live previews."""

    def __init__(
        self,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        ledger_repo: LedgerRepositoryPort,
        policy_engine: SiloPolicyEngine | None = None,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._ledger_repo = ledger_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(iam_repo, building_repo)

    def get_template(
        self,
        actor: ActorContext,
        template_key: str,
        *,
        lang: str = "el",
        building_uuid: str | None = None,
    ) -> TemplateView:
        """Load effective template via cascade (building/owner -> organization -> default)."""
        key = normalize_template_key(template_key)
        norm_lang = base_lang(lang)
        org, user, bld, _ = self._authorize(
            actor,
            key,
            write=False,
            building_uuid=building_uuid,
            scope_type=None,
        )
        assert org.id is not None and user.id is not None

        owner_user_id = user.id if key == "receipt" else None
        rec = resolve_effective_document_template(
            self._iam_repo,
            organization_id=org.id,
            template_key=key,
            lang=norm_lang,
            building_id=bld.id if bld is not None else None,
            owner_user_id=owner_user_id,
        )
        default_body = get_default_template_body(key, norm_lang)
        catalog = get_placeholder_catalog(key)
        if rec is None:
            return TemplateView(
                template_key=key,
                lang=norm_lang,
                scope_type="default",
                scope_uuid=None,
                is_customized=False,
                custom_title=None,
                custom_body=default_body,
                custom_css=None,
                default_body=default_body,
                placeholder_catalog=catalog,
                updated_at=None,
            )

        scope_uuid: str | None = None
        if rec.scope_type == "building" and bld is not None and rec.scope_id == bld.id:
            scope_uuid = bld.public_uuid
        elif rec.scope_type == "owner" and rec.scope_id == user.id:
            scope_uuid = user.public_uuid

        return TemplateView(
            template_key=key,
            lang=norm_lang,
            scope_type=rec.scope_type,
            scope_uuid=scope_uuid,
            is_customized=True,
            custom_title=rec.custom_title,
            custom_body=rec.custom_body or default_body,
            custom_css=rec.custom_css,
            default_body=default_body,
            placeholder_catalog=catalog,
            updated_at=rec.updated_at,
        )

    def save_template(
        self,
        actor: ActorContext,
        template_key: str,
        *,
        lang: str = "el",
        building_uuid: str | None = None,
        scope_type: str | None = None,
        custom_title: str | None = None,
        custom_body: str | None = None,
        custom_css: str | None = None,
        ip_address: str | None = None,
    ) -> TemplateView:
        """Create or update a Silo-scoped custom PDF template and emit an audit log."""
        key = normalize_template_key(template_key)
        norm_lang = base_lang(lang)
        req_scope = normalize_scope_type(scope_type)
        clean_title = validate_optional_text(custom_title, max_len=MAX_TITLE_LENGTH, field="custom_title")
        clean_body = validate_optional_text(custom_body, max_len=MAX_BODY_LENGTH, field="custom_body")
        clean_css_raw = validate_optional_text(custom_css, max_len=MAX_CSS_LENGTH, field="custom_css")
        clean_css = sanitize_css(clean_css_raw) if clean_css_raw is not None else None
        if clean_css == "":
            clean_css = None

        org, user, bld, resolved_scope = self._authorize(
            actor,
            key,
            write=True,
            building_uuid=building_uuid,
            scope_type=req_scope,
        )
        assert org.id is not None and user.id is not None
        check_write_access(org, as_of=utcnow())

        scope_id, scope_uuid = resolve_scope_id_and_uuid(resolved_scope, user=user, building=bld)
        saved = self._iam_repo.upsert_document_template(
            DocumentTemplateRecord(
                public_uuid=str(uuid.uuid4()),
                organization_id=org.id,
                scope_type=resolved_scope,
                scope_id=scope_id,
                template_key=key,
                lang=norm_lang,
                custom_title=clean_title,
                custom_body=clean_body,
                custom_css=clean_css,
                updated_by_user_id=user.id,
            )
        )
        self._record_audit(
            org_id=org.id,
            user_id=user.id,
            action="document_template_saved",
            target_uuid=saved.public_uuid,
            details={
                "template_key": key,
                "lang": norm_lang,
                "scope_type": resolved_scope,
                "scope_uuid": scope_uuid,
            },
            ip_address=ip_address,
        )
        default_body = get_default_template_body(key, norm_lang)
        return TemplateView(
            template_key=key,
            lang=norm_lang,
            scope_type=saved.scope_type,
            scope_uuid=scope_uuid,
            is_customized=True,
            custom_title=saved.custom_title,
            custom_body=saved.custom_body or default_body,
            custom_css=saved.custom_css,
            default_body=default_body,
            placeholder_catalog=get_placeholder_catalog(key),
            updated_at=saved.updated_at,
        )

    def reset_template(
        self,
        actor: ActorContext,
        template_key: str,
        *,
        lang: str = "el",
        building_uuid: str | None = None,
        scope_type: str | None = None,
        ip_address: str | None = None,
    ) -> TemplateView:
        """Delete a custom template override (reverting to cascade/default) and emit audit log."""
        key = normalize_template_key(template_key)
        norm_lang = base_lang(lang)
        req_scope = normalize_scope_type(scope_type)
        org, user, bld, resolved_scope = self._authorize(
            actor,
            key,
            write=True,
            building_uuid=building_uuid,
            scope_type=req_scope,
        )
        assert org.id is not None and user.id is not None
        check_write_access(org, as_of=utcnow())

        scope_id, scope_uuid = resolve_scope_id_and_uuid(resolved_scope, user=user, building=bld)
        deleted = self._iam_repo.delete_document_template(
            org.id,
            key,
            scope_type=resolved_scope,
            scope_id=scope_id,
            lang=norm_lang,
        )
        if deleted:
            self._record_audit(
                org_id=org.id,
                user_id=user.id,
                action="document_template_reset",
                target_uuid=scope_uuid or org.public_uuid,
                details={
                    "template_key": key,
                    "lang": norm_lang,
                    "scope_type": resolved_scope,
                    "scope_uuid": scope_uuid,
                },
                ip_address=ip_address,
            )
        return self.get_template(actor, key, lang=norm_lang, building_uuid=building_uuid)

    def render_template_preview(
        self,
        actor: ActorContext,
        template_key: str,
        *,
        custom_title: str | None = None,
        custom_body: str | None = None,
        custom_css: str | None = None,
        lang: str = "el",
        building_uuid: str | None = None,
        combined_mode: bool = True,
        fmt: str = "pdf",
    ) -> TemplatePreviewResult:
        """Render 1-page A4 Receipt (Part A Rent + Part B Common Charges) or Notice preview."""
        key = normalize_template_key(template_key)
        norm_lang = base_lang(lang)
        norm_fmt = fmt.strip().lower() if isinstance(fmt, str) else ""
        if norm_fmt not in VALID_PREVIEW_FORMATS:
            raise TemplateValidationError("fmt must be 'pdf' or 'html'.")

        clean_title = validate_optional_text(custom_title, max_len=MAX_TITLE_LENGTH, field="custom_title")
        clean_body = validate_optional_text(custom_body, max_len=MAX_BODY_LENGTH, field="custom_body")
        clean_css_raw = validate_optional_text(custom_css, max_len=MAX_CSS_LENGTH, field="custom_css")
        clean_css = sanitize_css(clean_css_raw) if clean_css_raw is not None else None

        org, _, bld, _ = self._authorize(
            actor,
            key,
            write=False,
            building_uuid=building_uuid,
            scope_type=None,
        )
        assert org.id is not None

        sample = load_preview_sample(
            building_repo=self._building_repo,
            ledger_repo=self._ledger_repo,
            org_id=org.id,
            building=bld,
            lang=norm_lang,
            combined_mode=combined_mode,
        )
        if key == "receipt":
            doc_data = ReceiptDocumentData(
                building=sample["building"],
                apartment=sample["apartment"],
                year=sample["year"],
                month=sample["month"],
                lease=sample["lease"],
                unit_owner=sample["unit_owner"],
                apartment_breakdown=sample["apartment_breakdown"] if combined_mode else None,
                period_balance=sample["period_balance"] if combined_mode else None,
                rent_paid_amount=sample["lease"].monthly_rent if sample["lease"] is not None else Decimal("550.00"),
                issue_date=date.today(),
                lang=norm_lang,
                custom_title=clean_title,
                custom_body=clean_body,
                custom_css=clean_css,
                include_utilities_on_first_month=True,
                credit_applied_amount=sample.get("credit_applied_amount", Decimal("0.00")),
                surplus_credit_amount=sample.get("surplus_credit_amount", Decimal("0.00")),
                payment_targets=sample.get("payment_targets", ()),
            )
            content: bytes | str = render_receipt_pdf(doc_data) if norm_fmt == "pdf" else render_receipt_html(doc_data)
        else:
            notice_data = NoticeDocumentData(
                building=sample["building"],
                apartment=sample["apartment"],
                year=sample["year"],
                month=sample["month"],
                lease=sample["lease"],
                unit_owner=sample["unit_owner"],
                apartment_breakdown=sample["apartment_breakdown"],
                period_balance=sample["period_balance"],
                issue_date=date.today(),
                due_date=date.today(),
                lang=norm_lang,
                custom_title=clean_title,
                custom_body=clean_body,
                custom_css=clean_css,
                credit_applied_amount=sample.get("credit_applied_amount", Decimal("0.00")),
            )
            content = render_notice_pdf(notice_data) if norm_fmt == "pdf" else render_notice_html(notice_data)

        ext = "pdf" if norm_fmt == "pdf" else "html"
        media_type = "application/pdf" if norm_fmt == "pdf" else "text/html; charset=utf-8"
        return TemplatePreviewResult(
            template_key=key,
            lang=norm_lang,
            fmt=norm_fmt,
            media_type=media_type,
            filename=f"preview_{key}_{norm_lang}.{ext}",
            content=content,
            used_demo_data=sample["used_demo_data"],
        )

    # --- Authorization & Scope Helpers ---

    def _authorize(
        self,
        actor: ActorContext,
        template_key: str,
        *,
        write: bool,
        building_uuid: str | None,
        scope_type: str | None,
    ) -> tuple[IamOrganizationRecord, IamUserRecord, BuildingRecord | None, str]:
        if actor.is_magic_link or actor.active_role.strip().lower() == "emergency_delegate":
            raise SiloAccessDeniedError("Target not found.")
        org = self._iam_repo.get_organization_by_uuid(actor.organization_uuid)
        if org is None or org.id is None or not org.is_active:
            raise SiloAccessDeniedError("Target not found.")
        user = self._iam_repo.get_user_by_uuid(actor.user_uuid or "")
        if user is None or user.id is None or not user.is_active:
            raise SiloAccessDeniedError("Target not found.")

        now = utcnow()
        roles = self._iam_repo.list_active_user_roles(user.id, organization_id=org.id, as_of=now)
        bld: BuildingRecord | None = None
        if building_uuid is not None:
            bld = self._building_repo.get_building_by_uuid(building_uuid, organization_id=org.id)
            if bld is None or bld.id is None:
                raise SiloAccessDeniedError("Target not found.")

        active_role = actor.active_role.strip().lower()
        org_admin_roles = [r for r in roles if r.role == "org_admin" and r.scope_type == "organization"]
        if active_role == "org_admin" and org_admin_roles:
            if write and all(r.is_read_only for r in org_admin_roles):
                raise SiloAccessDeniedError("Read-only access cannot perform write operations.")
            resolved_scope = resolve_org_admin_scope(scope_type, building=bld)
            return org, user, bld, resolved_scope

        if active_role not in {"building_admin", "unit_owner"}:
            raise SiloAccessDeniedError("Target not found.")

        if template_key == "notice":
            matched = matching_building_admin_roles(roles, building=bld)
            if not matched:
                raise SiloAccessDeniedError("Target not found.")
            if write and all(r.is_read_only for r in matched):
                raise SiloAccessDeniedError("Read-only access cannot perform write operations.")
            resolved_scope = resolve_building_admin_scope(scope_type, matched=matched, building=bld)
            return org, user, bld, resolved_scope

        # template_key == "receipt" -> OWNERSHIP_SILO (unit_owner)
        owner_roles = [r for r in roles if r.role == "unit_owner"]
        if not owner_roles:
            raise SiloAccessDeniedError("Target not found.")
        if bld is not None and bld.id is not None:
            owner_actor = actor if active_role == "unit_owner" else actor.model_copy(update={"active_role": "unit_owner"})
            self._policy_engine.evaluate(
                owner_actor,
                DataSilo.OWNERSHIP_SILO,
                PolicyTarget(building_uuid=bld.public_uuid),
                as_of=now,
            )
        if write and all(r.is_read_only for r in owner_roles):
            raise SiloAccessDeniedError("Read-only access cannot perform write operations.")
        resolved_scope = resolve_owner_scope(scope_type, building=bld)
        return org, user, bld, resolved_scope

    def _record_audit(
        self,
        *,
        org_id: int,
        user_id: int,
        action: str,
        target_uuid: str,
        details: dict[str, Any],
        ip_address: str | None,
    ) -> None:
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org_id,
                actor_user_id=user_id,
                action=action,
                entity_type="document_template",
                entity_uuid=target_uuid,
                new_value_json=details,
                ip_address=ip_address,
            )
        )


__all__ = [
    "TemplateError",
    "TemplateNotFoundError",
    "TemplatePreviewResult",
    "TemplateService",
    "TemplateValidationError",
    "TemplateView",
    "resolve_effective_document_template",
]
