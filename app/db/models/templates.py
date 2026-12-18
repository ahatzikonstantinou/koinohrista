"""DB-agnostic SQLAlchemy 2.0 ORM model for Silo-scoped customizable PDF document templates."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.db.models.building import new_uuid, utcnow
from app.db.types import UTCDateTime, UUIDString

if TYPE_CHECKING:
    from app.db.models.iam import IamOrganization, IamUser


class DocumentTemplate(Base):
    """Customizable PDF template (receipt or notice) scoped by organization, building, or owner."""

    __tablename__ = "document_templates"
    __table_args__ = (
        CheckConstraint(
            "scope_type IN ('organization', 'building', 'owner')",
            name="scope_type",
        ),
        CheckConstraint(
            "template_key IN ('receipt', 'notice')",
            name="template_key",
        ),
        Index(
            "ix_document_templates_lookup",
            "organization_id",
            "scope_type",
            "scope_id",
            "template_key",
            "lang",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    public_uuid: Mapped[str] = mapped_column(
        UUIDString(),
        unique=True,
        index=True,
        nullable=False,
        default=new_uuid,
    )
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("iam_organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    scope_type: Mapped[str] = mapped_column(String(24), nullable=False, default="organization")
    scope_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    template_key: Mapped[str] = mapped_column(String(32), nullable=False)
    lang: Mapped[str] = mapped_column(String(10), nullable=False, default="el")
    custom_title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    custom_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    custom_css: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    organization: Mapped[IamOrganization] = relationship()
    updated_by_user: Mapped[IamUser | None] = relationship()
