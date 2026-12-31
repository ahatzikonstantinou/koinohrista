"""Link each oil purchase to a single standalone expense bill (1-to-1, ON DELETE RESTRICT)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import context, op

revision = "0021_oil_purchase_single_bill"
down_revision = "0020_oil_purchase_levels"
branch_labels = None
depends_on = None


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
    with _sqlite_fk_off_for_rebuild("oil_purchases"):
        with op.batch_alter_table("oil_purchases") as batch:
            batch.add_column(sa.Column("expense_bill_id", sa.Integer(), nullable=True))
            batch.create_index("ix_oil_purchases_expense_bill_id", ["expense_bill_id"])
            batch.create_foreign_key(
                "fk_oil_purchases_expense_bill_scope",
                "expense_bills",
                ["expense_bill_id", "organization_id"],
                ["id", "organization_id"],
                ondelete="RESTRICT",
            )

    op.create_index(
        "ux_oil_purchases_expense_bill",
        "oil_purchases",
        ["expense_bill_id"],
        unique=True,
        sqlite_where=sa.text("expense_bill_id IS NOT NULL"),
        postgresql_where=sa.text("expense_bill_id IS NOT NULL"),
    )


def downgrade() -> None:
    if not context.is_offline_mode():
        bind = op.get_bind()
        op_tbl = sa.table(
            "oil_purchases",
            sa.column("expense_bill_id"),
        )
        if (
            bind.scalar(
                sa.select(1)
                .select_from(op_tbl)
                .where(op_tbl.c.expense_bill_id.is_not(None))
                .limit(1)
            )
            is not None
        ):
            raise RuntimeError(
                "Downgrade requires no oil_purchases linked to expense_bills "
                "(expense_bill_id IS NOT NULL)"
            )

    op.drop_index("ux_oil_purchases_expense_bill", table_name="oil_purchases")

    with _sqlite_fk_off_for_rebuild("oil_purchases"):
        with op.batch_alter_table("oil_purchases") as batch:
            batch.drop_constraint("fk_oil_purchases_expense_bill_scope", type_="foreignkey")
            batch.drop_index("ix_oil_purchases_expense_bill_id")
            batch.drop_column("expense_bill_id")
