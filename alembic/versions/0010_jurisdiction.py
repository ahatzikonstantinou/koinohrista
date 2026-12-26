"""Store organization property defaults and the jurisdiction applied to each building."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op

revision = "0010_jurisdiction"
down_revision = "0009_building_tasks"
branch_labels = None
depends_on = None

_ORG_CHECKS = {
    "property_country_code": (
        "length(property_country_code) BETWEEN 2 AND 4 "
        "AND property_country_code = upper(trim(property_country_code))"
    ),
    "property_subdivision": "property_subdivision IS NULL OR length(trim(property_subdivision)) > 0",
    "property_time_zone": "length(trim(property_time_zone)) > 0",
}
_BUILDING_CHECKS = {
    "country_code": "length(country_code) BETWEEN 2 AND 4 AND country_code = upper(trim(country_code))",
    "subdivision": "subdivision IS NULL OR length(trim(subdivision)) > 0",
    "locality": "locality IS NULL OR length(trim(locality)) > 0",
    "time_zone": "length(trim(time_zone)) > 0",
    "jurisdiction_source": "jurisdiction_source IN ('organization', 'address', 'override')",
    "policy_version": "length(trim(policy_version)) > 0",
}


def upgrade() -> None:
    # Refuse populated installations before any batch DDL. Jurisdictions cannot be inferred.
    if not context.is_offline_mode():
        for table in ("iam_organizations", "buildings"):
            query = sa.select(1).select_from(sa.table(table)).limit(1)
            if op.get_bind().scalar(query) is not None:
                raise RuntimeError(f"0010_jurisdiction requires an empty {table} table")

    with op.batch_alter_table("iam_organizations") as batch:
        batch.add_column(sa.Column("property_country_code", sa.String(4), nullable=False))
        batch.add_column(sa.Column("property_subdivision", sa.String(64), nullable=True))
        batch.add_column(sa.Column("property_time_zone", sa.String(128), nullable=False))
        batch.add_column(sa.Column(
            "allow_multi_country",
            sa.Boolean(create_constraint=True, name=op.f("ck_iam_organizations_allow_multi_country")),
            nullable=False,
            server_default=sa.false(),
        ))
        for name, condition in _ORG_CHECKS.items():
            batch.create_check_constraint(op.f(f"ck_iam_organizations_{name}"), condition)

    with op.batch_alter_table("buildings") as batch:
        batch.add_column(sa.Column("subdivision", sa.String(64), nullable=True))
        batch.add_column(sa.Column("locality", sa.String(128), nullable=True))
        batch.add_column(sa.Column("time_zone", sa.String(128), nullable=False))
        batch.add_column(sa.Column("jurisdiction_source", sa.String(24), nullable=False))
        batch.add_column(sa.Column("jurisdiction_effective_from", sa.Date(), nullable=False))
        batch.add_column(sa.Column("policy_version", sa.String(128), nullable=False))
        for name, condition in _BUILDING_CHECKS.items():
            batch.create_check_constraint(op.f(f"ck_buildings_{name}"), condition)


def downgrade() -> None:
    with op.batch_alter_table("buildings") as batch:
        for name in _BUILDING_CHECKS:
            batch.drop_constraint(op.f(f"ck_buildings_{name}"), type_="check")
        for column in (
            "policy_version", "jurisdiction_effective_from", "jurisdiction_source",
            "time_zone", "locality", "subdivision",
        ):
            batch.drop_column(column)

    with op.batch_alter_table("iam_organizations") as batch:
        for name in _ORG_CHECKS:
            batch.drop_constraint(op.f(f"ck_iam_organizations_{name}"), type_="check")
        batch.drop_column(
            "allow_multi_country",
            existing_type=sa.Boolean(
                create_constraint=True, name=op.f("ck_iam_organizations_allow_multi_country")
            ),
        )
        batch.drop_column("property_time_zone")
        batch.drop_column("property_subdivision")
        batch.drop_column("property_country_code")
