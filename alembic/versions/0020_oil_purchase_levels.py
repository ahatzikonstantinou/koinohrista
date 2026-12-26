"""Link oil tank level measurements to oil purchases (purchase_before / purchase_after)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import context, op

revision = "0020_oil_purchase_levels"
down_revision = "0019_advances"
branch_labels = None
depends_on = None

_MEASUREMENT_TYPE_0019 = (
    "measurement_type IN ('periodic', 'move_out', 'move_in', 'handover', 'initial')"
)
_MEASUREMENT_TYPE_0020 = (
    "measurement_type IN ("
    "'periodic', 'move_out', 'move_in', 'handover', 'initial', "
    "'purchase_before', 'purchase_after'"
    ")"
)
_SOURCE_PURCHASE_TYPE_0020 = (
    "(measurement_type IN ('purchase_before', 'purchase_after')) = (source_purchase_id IS NOT NULL)"
)


@contextmanager
def _sqlite_fk_off_for_rebuild(*table_names: str) -> Iterator[None]:
    """Follow SQLite's documented 12-step table-rebuild procedure for referenced parent tables."""
    if context.is_offline_mode():
        yield
        return
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        yield
        return
    fk_was_on = bool(bind.exec_driver_sql("PRAGMA foreign_keys").scalar())
    if not fk_was_on:
        yield
        return
    has_rows = any(
        bind.scalar(sa.select(1).select_from(sa.table(name)).limit(1)) is not None
        for name in table_names
    )
    if not has_rows:
        yield
        return
    with op.get_context().autocommit_block():
        bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            yield
        finally:
            violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            bind.exec_driver_sql("PRAGMA foreign_keys=ON")
            if violations:
                raise RuntimeError(f"Foreign key check failed after table rebuild: {violations}")


def upgrade() -> None:
    with _sqlite_fk_off_for_rebuild("oil_tank_balances"):
        with op.batch_alter_table("oil_tank_balances") as batch:
            batch.add_column(sa.Column("source_purchase_id", sa.Integer(), nullable=True))
            batch.create_index("ix_oil_tank_balances_source_purchase_id", ["source_purchase_id"])
            batch.create_foreign_key(
                "fk_oil_tank_balances_source_purchase_scope",
                "oil_purchases",
                ["source_purchase_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="CASCADE",
            )
            batch.drop_constraint(op.f("ck_oil_tank_balances_measurement_type"), type_="check")
            batch.create_check_constraint(
                op.f("ck_oil_tank_balances_measurement_type"),
                _MEASUREMENT_TYPE_0020,
            )
            batch.create_check_constraint(
                op.f("ck_oil_tank_balances_source_purchase_measurement_type"),
                _SOURCE_PURCHASE_TYPE_0020,
            )

    op.create_index(
        "ux_oil_tank_balances_source_purchase_type",
        "oil_tank_balances",
        ["source_purchase_id", "measurement_type"],
        unique=True,
        sqlite_where=sa.text("source_purchase_id IS NOT NULL"),
        postgresql_where=sa.text("source_purchase_id IS NOT NULL"),
    )


def downgrade() -> None:
    if not context.is_offline_mode():
        bind = op.get_bind()
        otb = sa.table(
            "oil_tank_balances",
            sa.column("source_purchase_id"),
            sa.column("measurement_type"),
        )
        if (
            bind.scalar(
                sa.select(1)
                .select_from(otb)
                .where(
                    sa.or_(
                        otb.c.source_purchase_id.is_not(None),
                        otb.c.measurement_type.in_(("purchase_before", "purchase_after")),
                    )
                )
                .limit(1)
            )
            is not None
        ):
            raise RuntimeError(
                "Downgrade requires no oil_tank_balances linked to oil_purchases "
                "or using purchase_before/purchase_after measurement_type"
            )

    op.drop_index("ux_oil_tank_balances_source_purchase_type", table_name="oil_tank_balances")

    with _sqlite_fk_off_for_rebuild("oil_tank_balances"):
        with op.batch_alter_table("oil_tank_balances") as batch:
            batch.drop_constraint(
                op.f("ck_oil_tank_balances_source_purchase_measurement_type"),
                type_="check",
            )
            batch.drop_constraint(op.f("ck_oil_tank_balances_measurement_type"), type_="check")
            batch.create_check_constraint(
                op.f("ck_oil_tank_balances_measurement_type"),
                _MEASUREMENT_TYPE_0019,
            )
            batch.drop_constraint("fk_oil_tank_balances_source_purchase_scope", type_="foreignkey")
            batch.drop_index("ix_oil_tank_balances_source_purchase_id")
            batch.drop_column("source_purchase_id")
