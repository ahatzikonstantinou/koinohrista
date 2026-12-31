"""Allow building-silo credit sources addressed to the apartment."""

from alembic import context, op
import sqlalchemy as sa

revision = "0023_apartment_credits"
down_revision = "0022_occupancy_multirole_linking"
branch_labels = None
depends_on = None

_CONSTRAINT = "ck_credit_sources_relationship_payer_target"
_PREVIOUS = (
    "(payer_responsibility = 'tenant' AND lease_id IS NOT NULL AND "
    "lease_payer_id IS NOT NULL AND unit_owner_id IS NULL) OR "
    "(payer_responsibility = 'owner' AND unit_owner_id IS NOT NULL AND "
    "lease_id IS NULL AND lease_payer_id IS NULL)"
)
_APARTMENT = (
    "silo = 'building' AND beneficiary_type = 'building' AND "
    "lease_id IS NULL AND lease_payer_id IS NULL AND unit_owner_id IS NULL"
)


def _replace_constraint(condition: str) -> None:
    with op.batch_alter_table("credit_sources") as batch:
        batch.drop_constraint(op.f(_CONSTRAINT), type_="check")
        batch.create_check_constraint(op.f(_CONSTRAINT), condition)


def _rebuild(condition: str) -> None:
    if context.is_offline_mode():
        _replace_constraint(condition)
        return
    connection = op.get_bind()
    if connection.dialect.name != "sqlite":
        _replace_constraint(condition)
        return

    # SQLite requires external and self-referencing FKs to be disabled outside
    # the transaction while the parent table is rebuilt, then checked before commit.
    with op.get_context().autocommit_block():
        foreign_keys_enabled = bool(connection.exec_driver_sql("PRAGMA foreign_keys").scalar())
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                _replace_constraint(condition)
                if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
                    raise RuntimeError("Foreign key check failed after rebuilding credit_sources.")
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                connection.exec_driver_sql("ROLLBACK")
                raise
        finally:
            if foreign_keys_enabled:
                connection.exec_driver_sql("PRAGMA foreign_keys=ON")


def upgrade() -> None:
    _rebuild(f"{_PREVIOUS} OR ({_APARTMENT})")


def downgrade() -> None:
    if not context.is_offline_mode():
        sources = sa.table("credit_sources", sa.column("id"))
        apartment_source = op.get_bind().scalar(
            sa.select(sources.c.id).where(sa.text(_APARTMENT)).limit(1)
        )
        if apartment_source is not None:
            raise RuntimeError("Cannot downgrade while apartment-level credit sources exist.")
    _rebuild(_PREVIOUS)
