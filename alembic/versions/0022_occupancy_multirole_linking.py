"""Add apartment occupancy periods, contact fields, statement revisions, multi-role sessions, and unit linking."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import context, op

revision = "0022_occupancy_multirole_linking"
down_revision = "0021_oil_purchase_single_bill"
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
    with _sqlite_fk_off_for_rebuild("buildings"):
        with op.batch_alter_table("buildings") as batch:
            batch.add_column(
                sa.Column(
                    "post_issue_correction_mode",
                    sa.String(length=24),
                    nullable=False,
                    server_default="reissue",
                )
            )
            batch.add_column(
                sa.Column("normalized_address_key", sa.String(length=255), nullable=True)
            )
            batch.create_index(
                op.f("ix_buildings_normalized_address_key"),
                ["normalized_address_key"],
                unique=False,
            )
            batch.create_check_constraint(
                op.f("ck_buildings_post_issue_correction_mode"),
                "post_issue_correction_mode IN ('reissue', 'carryover_adjustment')",
            )
            batch.create_check_constraint(
                op.f("ck_buildings_normalized_address_key"),
                "normalized_address_key IS NULL OR length(trim(normalized_address_key)) > 0",
            )

    with _sqlite_fk_off_for_rebuild("unit_owners"):
        with op.batch_alter_table("unit_owners") as batch:
            batch.add_column(sa.Column("contact_email", sa.String(length=320), nullable=True))
            batch.add_column(sa.Column("contact_phone", sa.String(length=40), nullable=True))
            batch.add_column(sa.Column("postal_address", sa.String(length=255), nullable=True))
            batch.add_column(
                sa.Column(
                    "preferred_delivery",
                    sa.String(length=20),
                    nullable=False,
                    server_default="print",
                )
            )
            batch.create_check_constraint(
                op.f("ck_unit_owners_preferred_delivery"),
                "preferred_delivery IN ('email', 'print', 'messaging')",
            )

    with _sqlite_fk_off_for_rebuild("common_charge_statements"):
        with op.batch_alter_table("common_charge_statements") as batch:
            batch.add_column(
                sa.Column(
                    "revision_number",
                    sa.Integer(),
                    nullable=False,
                    server_default=sa.text("1"),
                )
            )
            batch.create_check_constraint(
                op.f("ck_common_charge_statements_positive_revision_number"),
                "revision_number >= 1",
            )

    with _sqlite_fk_off_for_rebuild("iam_organizations"):
        with op.batch_alter_table("iam_organizations") as batch:
            batch.add_column(
                sa.Column(
                    "allow_address_discovery",
                    sa.Boolean(
                        create_constraint=True,
                        name=op.f("ck_iam_organizations_allow_address_discovery"),
                    ),
                    nullable=False,
                    server_default=sa.false(),
                )
            )

    with _sqlite_fk_off_for_rebuild("iam_sessions"):
        with op.batch_alter_table("iam_sessions") as batch:
            batch.add_column(
                sa.Column(
                    "active_roles_json",
                    sa.JSON(),
                    nullable=False,
                    server_default=sa.text("'[]'"),
                )
            )

    if not context.is_offline_mode():
        bind = op.get_bind()
        sessions_tbl = sa.table(
            "iam_sessions",
            sa.column("id", sa.Integer),
            sa.column("active_role", sa.String),
            sa.column("active_roles_json", sa.JSON),
        )
        rows = bind.execute(
            sa.select(sessions_tbl.c.id, sessions_tbl.c.active_role, sessions_tbl.c.active_roles_json)
        ).all()
        for row in rows:
            if not row.active_roles_json and row.active_role:
                bind.execute(
                    sessions_tbl.update()
                    .where(sessions_tbl.c.id == row.id)
                    .values(active_roles_json=[row.active_role])
                )

    op.create_table(
        "apartment_occupancy_periods",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("public_uuid", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("building_id", sa.Integer(), nullable=False),
        sa.Column("apartment_id", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default="occupied",
        ),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_to", sa.Date(), nullable=True),
        sa.Column("occupant_display_name", sa.String(length=200), nullable=True),
        sa.Column("contact_email", sa.String(length=320), nullable=True),
        sa.Column("contact_phone", sa.String(length=40), nullable=True),
        sa.Column("postal_address", sa.String(length=255), nullable=True),
        sa.Column(
            "preferred_delivery",
            sa.String(length=20),
            nullable=False,
            server_default="print",
        ),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('occupied', 'vacant', 'owner_occupied')",
            name=op.f("ck_apartment_occupancy_periods_status"),
        ),
        sa.CheckConstraint(
            "valid_to IS NULL OR valid_to >= valid_from",
            name=op.f("ck_apartment_occupancy_periods_valid_occupancy_dates"),
        ),
        sa.CheckConstraint(
            "preferred_delivery IN ('email', 'print', 'messaging')",
            name=op.f("ck_apartment_occupancy_periods_preferred_delivery"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["iam_organizations.id"],
            name=op.f("fk_apartment_occupancy_periods_organization_id_iam_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_apartment_occupancy_periods_building_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_apartment_occupancy_periods_apartment_scope",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_apartment_occupancy_periods")),
    )
    op.create_index(
        op.f("ix_apartment_occupancy_periods_public_uuid"),
        "apartment_occupancy_periods",
        ["public_uuid"],
        unique=True,
    )
    op.create_index(
        op.f("ix_apartment_occupancy_periods_organization_id"),
        "apartment_occupancy_periods",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_apartment_occupancy_periods_building_id"),
        "apartment_occupancy_periods",
        ["building_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_apartment_occupancy_periods_apartment_id"),
        "apartment_occupancy_periods",
        ["apartment_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_apartment_occupancy_periods_valid_from"),
        "apartment_occupancy_periods",
        ["valid_from"],
        unique=False,
    )
    op.create_index(
        op.f("ix_apartment_occupancy_periods_valid_to"),
        "apartment_occupancy_periods",
        ["valid_to"],
        unique=False,
    )
    op.create_index(
        "ix_apartment_occupancy_periods_org_apt_dates",
        "apartment_occupancy_periods",
        ["organization_id", "apartment_id", "valid_from", "valid_to"],
        unique=False,
    )

    op.create_table(
        "unit_join_codes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("public_uuid", sa.String(length=36), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("building_id", sa.Integer(), nullable=False),
        sa.Column("apartment_id", sa.Integer(), nullable=False),
        sa.Column(
            "target_role",
            sa.String(length=32),
            nullable=False,
            server_default="unit_owner",
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("used_by_user_id", sa.Integer(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "target_role IN ('unit_owner')",
            name=op.f("ck_unit_join_codes_target_role"),
        ),
        sa.CheckConstraint(
            "length(trim(code_hash)) = 64",
            name=op.f("ck_unit_join_codes_code_hash_length"),
        ),
        sa.CheckConstraint(
            "NOT (used_at IS NOT NULL AND revoked_at IS NOT NULL)",
            name=op.f("ck_unit_join_codes_used_or_revoked"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["iam_organizations.id"],
            name=op.f("fk_unit_join_codes_organization_id_iam_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["used_by_user_id"],
            ["iam_users.id"],
            name=op.f("fk_unit_join_codes_used_by_user_id_iam_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["iam_users.id"],
            name=op.f("fk_unit_join_codes_created_by_user_id_iam_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_unit_join_codes_building_scope",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_unit_join_codes_apartment_scope",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_unit_join_codes")),
    )
    op.create_index(
        op.f("ix_unit_join_codes_public_uuid"),
        "unit_join_codes",
        ["public_uuid"],
        unique=True,
    )
    op.create_index(
        op.f("ix_unit_join_codes_code_hash"),
        "unit_join_codes",
        ["code_hash"],
        unique=True,
    )
    op.create_index(
        op.f("ix_unit_join_codes_organization_id"),
        "unit_join_codes",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_unit_join_codes_building_id"),
        "unit_join_codes",
        ["building_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_unit_join_codes_apartment_id"),
        "unit_join_codes",
        ["apartment_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_unit_join_codes_expires_at"),
        "unit_join_codes",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_unit_join_codes_used_by_user_id"),
        "unit_join_codes",
        ["used_by_user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_unit_join_codes_created_by_user_id"),
        "unit_join_codes",
        ["created_by_user_id"],
        unique=False,
    )

    op.create_table(
        "building_link_requests",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("public_uuid", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("building_id", sa.Integer(), nullable=False),
        sa.Column("apartment_label", sa.String(length=120), nullable=False),
        sa.Column("requester_user_id", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("decided_by_user_id", sa.Integer(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "length(trim(apartment_label)) > 0",
            name=op.f("ck_building_link_requests_required_apartment_label"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'cancelled')",
            name=op.f("ck_building_link_requests_status"),
        ),
        sa.CheckConstraint(
            "(status = 'pending' AND decided_at IS NULL) OR "
            "(status IN ('approved', 'rejected') AND decided_at IS NOT NULL) OR "
            "(status = 'cancelled')",
            name=op.f("ck_building_link_requests_decision_timestamp_consistency"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["iam_organizations.id"],
            name=op.f("fk_building_link_requests_organization_id_iam_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["requester_user_id"],
            ["iam_users.id"],
            name=op.f("fk_building_link_requests_requester_user_id_iam_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by_user_id"],
            ["iam_users.id"],
            name=op.f("fk_building_link_requests_decided_by_user_id_iam_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_building_link_requests_building_scope",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_building_link_requests")),
    )
    op.create_index(
        op.f("ix_building_link_requests_public_uuid"),
        "building_link_requests",
        ["public_uuid"],
        unique=True,
    )
    op.create_index(
        op.f("ix_building_link_requests_organization_id"),
        "building_link_requests",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_building_link_requests_building_id"),
        "building_link_requests",
        ["building_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_building_link_requests_requester_user_id"),
        "building_link_requests",
        ["requester_user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_building_link_requests_status"),
        "building_link_requests",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_building_link_requests_decided_by_user_id"),
        "building_link_requests",
        ["decided_by_user_id"],
        unique=False,
    )


def downgrade() -> None:
    if not context.is_offline_mode():
        bind = op.get_bind()
        for table_name in (
            "apartment_occupancy_periods",
            "unit_join_codes",
            "building_link_requests",
        ):
            if bind.scalar(sa.select(1).select_from(sa.table(table_name)).limit(1)) is not None:
                raise RuntimeError(f"Downgrade requires an empty {table_name} table")

        bldg_tbl = sa.table(
            "buildings",
            sa.column("post_issue_correction_mode"),
            sa.column("normalized_address_key"),
        )
        if (
            bind.scalar(
                sa.select(1)
                .select_from(bldg_tbl)
                .where(
                    sa.or_(
                        bldg_tbl.c.post_issue_correction_mode != "reissue",
                        bldg_tbl.c.normalized_address_key.is_not(None),
                    )
                )
                .limit(1)
            )
            is not None
        ):
            raise RuntimeError(
                "Downgrade requires default buildings.post_issue_correction_mode ('reissue') "
                "and NULL normalized_address_key"
            )

        owner_tbl = sa.table(
            "unit_owners",
            sa.column("contact_email"),
            sa.column("contact_phone"),
            sa.column("postal_address"),
            sa.column("preferred_delivery"),
        )
        if (
            bind.scalar(
                sa.select(1)
                .select_from(owner_tbl)
                .where(
                    sa.or_(
                        owner_tbl.c.contact_email.is_not(None),
                        owner_tbl.c.contact_phone.is_not(None),
                        owner_tbl.c.postal_address.is_not(None),
                        owner_tbl.c.preferred_delivery != "print",
                    )
                )
                .limit(1)
            )
            is not None
        ):
            raise RuntimeError("Downgrade requires no populated unit_owners contact fields")

        stmt_tbl = sa.table("common_charge_statements", sa.column("revision_number"))
        if (
            bind.scalar(
                sa.select(1)
                .select_from(stmt_tbl)
                .where(stmt_tbl.c.revision_number != 1)
                .limit(1)
            )
            is not None
        ):
            raise RuntimeError("Downgrade requires all common_charge_statements.revision_number = 1")

        org_tbl = sa.table("iam_organizations", sa.column("allow_address_discovery"))
        if (
            bind.scalar(
                sa.select(1)
                .select_from(org_tbl)
                .where(org_tbl.c.allow_address_discovery.is_(True))
                .limit(1)
            )
            is not None
        ):
            raise RuntimeError("Downgrade requires iam_organizations.allow_address_discovery = False")

        sessions_tbl = sa.table(
            "iam_sessions",
            sa.column("active_role", sa.String),
            sa.column("active_roles_json", sa.JSON),
        )
        for row in bind.execute(
            sa.select(sessions_tbl.c.active_role, sessions_tbl.c.active_roles_json)
        ).all():
            roles = row.active_roles_json or []
            if len(roles) > 1 or (len(roles) == 1 and roles[0] != row.active_role):
                raise RuntimeError("Downgrade requires no multi-role iam_sessions.active_roles_json")

    op.drop_table("building_link_requests")
    op.drop_table("unit_join_codes")
    op.drop_table("apartment_occupancy_periods")

    with _sqlite_fk_off_for_rebuild("iam_sessions"):
        with op.batch_alter_table("iam_sessions") as batch:
            batch.drop_column("active_roles_json")

    with _sqlite_fk_off_for_rebuild("iam_organizations"):
        with op.batch_alter_table("iam_organizations") as batch:
            batch.drop_column(
                "allow_address_discovery",
                existing_type=sa.Boolean(
                    create_constraint=True,
                    name=op.f("ck_iam_organizations_allow_address_discovery"),
                ),
            )

    with _sqlite_fk_off_for_rebuild("common_charge_statements"):
        with op.batch_alter_table("common_charge_statements") as batch:
            batch.drop_constraint(
                op.f("ck_common_charge_statements_positive_revision_number"),
                type_="check",
            )
            batch.drop_column("revision_number")

    with _sqlite_fk_off_for_rebuild("unit_owners"):
        with op.batch_alter_table("unit_owners") as batch:
            batch.drop_constraint(op.f("ck_unit_owners_preferred_delivery"), type_="check")
            batch.drop_column("preferred_delivery")
            batch.drop_column("postal_address")
            batch.drop_column("contact_phone")
            batch.drop_column("contact_email")

    with _sqlite_fk_off_for_rebuild("buildings"):
        with op.batch_alter_table("buildings") as batch:
            batch.drop_constraint(op.f("ck_buildings_normalized_address_key"), type_="check")
            batch.drop_constraint(op.f("ck_buildings_post_issue_correction_mode"), type_="check")
            batch.drop_index(op.f("ix_buildings_normalized_address_key"))
            batch.drop_column("normalized_address_key")
            batch.drop_column("post_issue_correction_mode")
