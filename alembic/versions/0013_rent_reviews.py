"""Store public indicator revisions and organization-scoped rent reviews."""

import sqlalchemy as sa
from alembic import op

revision = "0013_rent_reviews"
down_revision = "0012_rent_payments"
branch_labels = None
depends_on = None


def _term_reference(column: str, name: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column, "organization_id", "lease_id"],
        ["lease_rent_terms.id", "lease_rent_terms.organization_id", "lease_rent_terms.lease_id"],
        name=name, ondelete="RESTRICT",
    )


def upgrade() -> None:
    op.create_index(
        "ux_lease_rent_terms_scope", "lease_rent_terms",
        ["id", "organization_id", "lease_id"], unique=True,
    )
    op.create_table(
        "indicator_observations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("public_uuid", sa.String(36), nullable=False, unique=True, index=True),
        sa.Column("series_code", sa.String(128), nullable=False),
        sa.Column("reference_year", sa.Integer(), nullable=False),
        sa.Column("reference_month", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("published_on", sa.Date(), nullable=False),
        sa.Column("application_year", sa.Integer(), nullable=False),
        sa.Column("application_month", sa.Integer(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("document_hash", sa.String(128), nullable=False),
        sa.Column("parser_version", sa.String(64), nullable=False),
        sa.Column("value", sa.Numeric(18, 8), nullable=False),
        sa.Column("unit", sa.String(32), nullable=False),
        sa.Column("validated_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "series_code", "reference_year", "reference_month", "version",
            name="uq_indicator_observations_version",
        ),
        sa.UniqueConstraint(
            "series_code", "reference_year", "reference_month", "document_hash",
            name="uq_indicator_observations_document",
        ),
        sa.CheckConstraint("version > 0", name="positive_version"),
        sa.CheckConstraint(
            "reference_year BETWEEN 1 AND 9999 AND reference_month BETWEEN 1 AND 12 "
            "AND application_year BETWEEN 1 AND 9999 AND application_month BETWEEN 1 AND 12",
            name="valid_months",
        ),
        sa.CheckConstraint(
            "length(trim(series_code)) > 0 AND length(trim(source_url)) > 0 "
            "AND length(trim(document_hash)) > 0 AND length(trim(parser_version)) > 0 "
            "AND length(trim(unit)) > 0",
            name="required_source",
        ),
    )
    op.create_table(
        "rent_review_proposals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("public_uuid", sa.String(36), nullable=False, unique=True, index=True),
        sa.Column(
            "organization_id", sa.Integer(), sa.ForeignKey("iam_organizations.id", ondelete="RESTRICT"),
            nullable=False, index=True,
        ),
        sa.Column("lease_id", sa.Integer(), nullable=False),
        sa.Column("rent_term_id", sa.Integer(), nullable=False),
        sa.Column("review_date", sa.Date(), nullable=False),
        sa.Column("policy_version", sa.String(128), nullable=False),
        sa.Column("data_version", sa.String(128), nullable=False),
        sa.Column(
            "observation_id", sa.Integer(),
            sa.ForeignKey("indicator_observations.id", ondelete="RESTRICT"), index=True,
        ),
        sa.Column("calculation_snapshot", sa.JSON(), nullable=False),
        sa.Column("proposed_amount", sa.Numeric(14, 4)),
        sa.Column("effective_from", sa.Date()),
        sa.Column("decision", sa.String(32), nullable=False),
        sa.Column(
            "decided_by_user_id", sa.Integer(),
            sa.ForeignKey("iam_users.id", ondelete="RESTRICT"), index=True,
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decision_reason", sa.Text()),
        sa.Column("new_term_id", sa.Integer(), unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        _term_reference("rent_term_id", "fk_rent_review_proposals_term_scope"),
        _term_reference("new_term_id", "fk_rent_review_proposals_new_term_scope"),
        sa.UniqueConstraint(
            "organization_id", "rent_term_id", "review_date", "data_version",
            name="uq_rent_review_proposals_event_version",
        ),
        sa.CheckConstraint(
            "length(trim(data_version)) > 0 AND length(trim(policy_version)) > 0",
            name="required_versions",
        ),
        sa.CheckConstraint("proposed_amount >= 0", name="non_negative_amount"),
        sa.CheckConstraint(
            "decision IN ('pending', 'deferred', 'rejected', 'approved', 'stale')",
            name="valid_decision",
        ),
        sa.CheckConstraint(
            "(decision IN ('pending', 'stale') AND decided_at IS NULL AND decided_by_user_id IS NULL) "
            "OR (decision <> 'pending' AND decided_at IS NOT NULL AND decided_by_user_id IS NOT NULL)",
            name="decision_audit",
        ),
        sa.CheckConstraint(
            "(decision = 'approved' AND new_term_id IS NOT NULL AND new_term_id <> rent_term_id "
            "AND effective_from IS NOT NULL AND proposed_amount IS NOT NULL) "
            "OR (decision <> 'approved' AND new_term_id IS NULL)",
            name="approved_term",
        ),
    )
    op.create_index(
        "ix_rent_review_proposals_org_lease", "rent_review_proposals", ["organization_id", "lease_id"],
    )


def downgrade() -> None:
    # Check both tables before the first DROP, including on non-transactional DDL.
    if not op.get_context().as_sql:
        for name in ("rent_review_proposals", "indicator_observations"):
            table = sa.table(name, sa.column("id"))
            if op.get_bind().scalar(sa.select(table.c.id).limit(1)) is not None:
                raise RuntimeError(f"Downgrade from {revision} requires an empty {name} table")
    op.drop_table("rent_review_proposals")
    op.drop_table("indicator_observations")
    op.drop_index("ux_lease_rent_terms_scope", table_name="lease_rent_terms")
