"""Helper operations for ``DocumentTemplate`` persistence in ``SQLAlchemyIAMRepository``."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.templates import DocumentTemplate
from app.domain.iam import DocumentTemplateRecord
from app.repositories._iam_mappers import (
    DOCUMENT_TEMPLATE_FIELDS,
    to_document_template_record,
)
from app.repositories.base import extract_fields


def _find_document_template_orm(
    session: Session,
    organization_id: int,
    template_key: str,
    *,
    scope_type: str = "organization",
    scope_id: int | None = None,
    lang: str = "el",
) -> DocumentTemplate | None:
    stmt = select(DocumentTemplate).where(
        DocumentTemplate.organization_id == organization_id,
        DocumentTemplate.scope_type == scope_type,
        DocumentTemplate.template_key == template_key,
        DocumentTemplate.lang == lang,
    )
    if scope_id is None:
        stmt = stmt.where(DocumentTemplate.scope_id.is_(None))
    else:
        stmt = stmt.where(DocumentTemplate.scope_id == scope_id)
    return session.scalar(stmt)


def get_document_template_impl(
    session: Session,
    organization_id: int,
    template_key: str,
    *,
    scope_type: str = "organization",
    scope_id: int | None = None,
    lang: str = "el",
) -> DocumentTemplateRecord | None:
    orm = _find_document_template_orm(
        session,
        organization_id,
        template_key,
        scope_type=scope_type,
        scope_id=scope_id,
        lang=lang,
    )
    return None if orm is None else to_document_template_record(orm)


def upsert_document_template_impl(
    session: Session,
    record: DocumentTemplateRecord,
) -> DocumentTemplateRecord:
    existing = _find_document_template_orm(
        session,
        record.organization_id,
        record.template_key,
        scope_type=record.scope_type,
        scope_id=record.scope_id,
        lang=record.lang,
    )
    if existing is not None:
        existing.custom_title = record.custom_title
        existing.custom_body = record.custom_body
        existing.custom_css = record.custom_css
        existing.updated_by_user_id = record.updated_by_user_id
        session.flush()
        return to_document_template_record(existing)

    kwargs = extract_fields(record, DOCUMENT_TEMPLATE_FIELDS)
    kwargs["public_uuid"] = record.public_uuid
    kwargs["organization_id"] = record.organization_id
    orm = DocumentTemplate(**kwargs)
    session.add(orm)
    session.flush()
    return to_document_template_record(orm)


def delete_document_template_impl(
    session: Session,
    organization_id: int,
    template_key: str,
    *,
    scope_type: str = "organization",
    scope_id: int | None = None,
    lang: str = "el",
) -> bool:
    existing = _find_document_template_orm(
        session,
        organization_id,
        template_key,
        scope_type=scope_type,
        scope_id=scope_id,
        lang=lang,
    )
    if existing is None:
        return False
    session.delete(existing)
    session.flush()
    return True


def list_document_templates_impl(
    session: Session,
    organization_id: int,
    *,
    scope_type: str | None = None,
    scope_id: int | None = None,
) -> list[DocumentTemplateRecord]:
    stmt = select(DocumentTemplate).where(DocumentTemplate.organization_id == organization_id)
    if scope_type is not None:
        stmt = stmt.where(DocumentTemplate.scope_type == scope_type)
    if scope_id is not None:
        stmt = stmt.where(DocumentTemplate.scope_id == scope_id)
    stmt = stmt.order_by(DocumentTemplate.id.asc())
    return [to_document_template_record(orm) for orm in session.scalars(stmt).all()]
