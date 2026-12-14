"""DB-agnostic SQLAlchemy 2.0 generic BaseRepository."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Generic, TypeVar

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.database import Base

ModelT = TypeVar("ModelT", bound=Base)
AnyModelT = TypeVar("AnyModelT", bound=Base)
RecordT = TypeVar("RecordT")


def extract_fields(record: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    """Extract named attributes from a domain record or ORM entity into a dict."""
    return {field: getattr(record, field) for field in fields}


def apply_fields(orm: Any, record: Any, fields: tuple[str, ...]) -> None:
    """Copy mutable domain fields onto an existing ORM entity."""
    for field in fields:
        setattr(orm, field, getattr(record, field))


class BaseRepository(Generic[ModelT]):
    """Generic SQLAlchemy 2.0 repository using typed ``select()`` statements (no ``db.query()``)."""

    def __init__(self, session: Session, model: type[ModelT]) -> None:
        self.session = session
        self.model = model

    def select(
        self,
        model: type[Any] | None = None,
        *,
        organization_id: int | None = None,
    ) -> Select[Any]:
        """Build a DB-agnostic ``select()`` statement with optional tenant isolation."""
        target = self.model if model is None else model
        stmt: Select[Any] = select(target)
        if organization_id is not None and hasattr(target, "organization_id"):
            stmt = stmt.where(target.organization_id == organization_id)
        return stmt

    def get_by_id(
        self,
        entity_id: int,
        *,
        organization_id: int | None = None,
    ) -> ModelT | None:
        """Fetch a single ORM entity by integer primary key."""
        id_col = getattr(self.model, "id")
        stmt = self.select(self.model, organization_id=organization_id).where(id_col == entity_id)
        return self.session.scalar(stmt)

    def get_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> ModelT | None:
        """Fetch a single ORM entity by its ``public_uuid`` column."""
        uuid_col = getattr(self.model, "public_uuid")
        stmt = self.select(self.model, organization_id=organization_id).where(uuid_col == public_uuid)
        return self.session.scalar(stmt)

    def list_all(
        self,
        *,
        organization_id: int | None = None,
        offset: int = 0,
        limit: int | None = None,
    ) -> list[ModelT]:
        """Return ordered ORM entities with optional tenant isolation and pagination."""
        stmt = self.select(self.model, organization_id=organization_id)
        if hasattr(self.model, "id"):
            stmt = stmt.order_by(getattr(self.model, "id"))
        if offset > 0:
            stmt = stmt.offset(offset)
        if limit is not None:
            stmt = stmt.limit(limit)
        return list(self.session.scalars(stmt).all())

    def add(self, entity: ModelT, *, flush: bool = False) -> ModelT:
        """Stage a new ORM entity in the session and optionally flush to obtain generated PKs."""
        self.session.add(entity)
        if flush:
            self.session.flush()
        return entity

    def flush(self) -> None:
        """Flush pending unit-of-work changes to the database."""
        self.session.flush()

    def delete(self, entity: ModelT, *, flush: bool = False) -> None:
        """Mark an ORM entity for deletion and optionally flush."""
        self.session.delete(entity)
        if flush:
            self.session.flush()

    # --- Shared protected ORM <-> domain helpers for concrete repository adapters ---

    def _get_orm(
        self,
        model: type[AnyModelT],
        *,
        entity_id: int | None = None,
        public_uuid: str | None = None,
        organization_id: int | None = None,
        options: tuple[Any, ...] = (),
    ) -> AnyModelT | None:
        stmt = self.select(model, organization_id=organization_id)
        if entity_id is not None:
            stmt = stmt.where(getattr(model, "id") == entity_id)
        elif public_uuid is not None:
            stmt = stmt.where(getattr(model, "public_uuid") == public_uuid)
        else:
            return None
        if options:
            stmt = stmt.options(*options)
        return self.session.scalar(stmt)

    def _get_record(
        self,
        model: type[AnyModelT],
        to_record: Callable[[AnyModelT], RecordT],
        *,
        entity_id: int | None = None,
        public_uuid: str | None = None,
        organization_id: int | None = None,
        options: tuple[Any, ...] = (),
    ) -> RecordT | None:
        orm = self._get_orm(
            model,
            entity_id=entity_id,
            public_uuid=public_uuid,
            organization_id=organization_id,
            options=options,
        )
        return None if orm is None else to_record(orm)

    def _list_records(
        self,
        model: type[AnyModelT],
        to_record: Callable[[AnyModelT], RecordT],
        *criteria: Any,
        organization_id: int | None = None,
        order_by: tuple[Any, ...] = (),
        options: tuple[Any, ...] = (),
    ) -> list[RecordT]:
        stmt = self.select(model, organization_id=organization_id)
        if criteria:
            stmt = stmt.where(*criteria)
        if options:
            stmt = stmt.options(*options)
        stmt = stmt.order_by(*(order_by or (getattr(model, "id"),)))
        return [to_record(orm) for orm in self.session.scalars(stmt).all()]

    def _create_entity(
        self,
        model: type[AnyModelT],
        record: Any,
        fields: tuple[str, ...],
        to_record: Callable[[AnyModelT], RecordT],
        *,
        extra_kwargs: dict[str, Any] | None = None,
    ) -> RecordT:
        kwargs = extract_fields(record, fields)
        kwargs["public_uuid"] = record.public_uuid
        kwargs["organization_id"] = record.organization_id
        if extra_kwargs:
            kwargs.update(extra_kwargs)
        orm = model(**kwargs)
        self.session.add(orm)
        self.session.flush()
        return to_record(orm)

    def _update_entity(
        self,
        model: type[AnyModelT],
        record: Any,
        fields: tuple[str, ...],
        to_record: Callable[[AnyModelT], RecordT],
        *,
        organization_id: int | None = None,
        extra_assign: Callable[[AnyModelT, Any], None] | None = None,
    ) -> RecordT | None:
        orm = self._get_orm(
            model,
            entity_id=record.id,
            public_uuid=record.public_uuid,
            organization_id=organization_id,
        )
        if orm is None:
            return None
        apply_fields(orm, record, fields)
        if extra_assign is not None:
            extra_assign(orm, record)
        self.session.flush()
        return to_record(orm)

    def _delete_by_uuid(
        self,
        model: type[AnyModelT],
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool:
        orm = self._get_orm(model, public_uuid=public_uuid, organization_id=organization_id)
        if orm is None:
            return False
        self.session.delete(orm)
        self.session.flush()
        return True
