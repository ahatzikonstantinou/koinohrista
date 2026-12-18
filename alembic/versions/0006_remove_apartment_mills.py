"""remove_apartment_mills

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-16 03:20:00.000000

"""
from datetime import datetime, timezone
from decimal import Decimal
from typing import Sequence, Union
import uuid

from alembic import op
import sqlalchemy as sa


revision: str = "0006"
down_revision: Union[str, Sequence[str], None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_MILL_PROFILES = (
    ("general_mills", "general", "General"),
    ("heating_mills", "heating", "Heating"),
    ("elevator_mills", "elevator", "Elevator"),
)
_TARGET_MILL_UNITS = 10_000_000


def _normalize_mill_units(values: Sequence[Decimal]) -> list[Decimal]:
    """Normalize legacy mill ratios to an exact 1000.0000‰ total."""
    units = [int(value * Decimal("10000")) for value in values]
    total = sum(units)
    if total <= 0:
        return [Decimal("0.0000") for _ in values]

    base: list[int] = []
    remainders: list[int] = []
    for value_units in units:
        numerator = value_units * _TARGET_MILL_UNITS
        base.append(numerator // total)
        remainders.append(numerator % total)

    missing = _TARGET_MILL_UNITS - sum(base)
    for index in sorted(range(len(base)), key=lambda i: (-remainders[i], i))[:missing]:
        base[index] += 1
    return [Decimal(unit) / Decimal("10000") for unit in base]


def upgrade() -> None:
    bind = op.get_bind()

    apartments = sa.table(
        "apartments",
        sa.column("id", sa.Integer()),
        sa.column("building_id", sa.Integer()),
        sa.column("general_mills", sa.Numeric()),
        sa.column("heating_mills", sa.Numeric()),
        sa.column("elevator_mills", sa.Numeric()),
    )
    profiles = sa.table(
        "allocation_profiles",
        sa.column("id", sa.Integer()),
        sa.column("public_uuid", sa.String()),
        sa.column("organization_id", sa.Integer()),
        sa.column("building_id", sa.Integer()),
        sa.column("name", sa.String()),
        sa.column("code", sa.String()),
        sa.column("allocation_method", sa.String()),
        sa.column("closed_unit_owner_pct", sa.Numeric()),
        sa.column("is_default", sa.Boolean()),
        sa.column("created_at", sa.DateTime()),
        sa.column("updated_at", sa.DateTime()),
    )
    shares = sa.table(
        "allocation_profile_shares",
        sa.column("profile_id", sa.Integer()),
        sa.column("apartment_id", sa.Integer()),
        sa.column("share_value", sa.Numeric()),
    )

    buildings = bind.execute(
        sa.text("SELECT id, organization_id FROM buildings")
    ).fetchall()

    legacy_by_building: dict[int, list[tuple[int, Decimal, Decimal, Decimal]]] = {}
    preserved_shares: dict[int, list[tuple[int, Decimal]]] = {}
    for building in buildings:
        building_id = int(building[0])
        building_apartments = list(bind.execute(
            sa.select(
                apartments.c.id,
                apartments.c.general_mills,
                apartments.c.heating_mills,
                apartments.c.elevator_mills,
            ).where(apartments.c.building_id == building_id).order_by(apartments.c.id)
        ))
        if not building_apartments:
            continue
        legacy_by_building[building_id] = [
            (
                int(row[0]),
                Decimal(str(row[1])) if row[1] is not None else Decimal("0"),
                Decimal(str(row[2])) if row[2] is not None else Decimal("0"),
                Decimal(str(row[3])) if row[3] is not None else Decimal("0"),
            )
            for row in building_apartments
        ]

        profile_ids = bind.execute(
            sa.select(profiles.c.id).where(profiles.c.building_id == building_id)
        ).fetchall()
        for profile_id_row in profile_ids:
            profile_id = int(profile_id_row[0])
            preserved_shares[profile_id] = [
                (int(row[0]), Decimal(str(row[1])))
                for row in bind.execute(
                    sa.select(shares.c.apartment_id, shares.c.share_value).where(
                        shares.c.profile_id == profile_id
                    )
                ).fetchall()
            ]

    with op.batch_alter_table("apartments", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_apartments_non_negative_mills"), type_="check")
        batch_op.drop_column("elevator_mills")
        batch_op.drop_column("heating_mills")
        batch_op.drop_column("general_mills")

    now = datetime.now(timezone.utc)
    for building in buildings:
        building_id = int(building[0])
        organization_id = int(building[1])
        legacy_apartments = legacy_by_building.get(building_id)
        if not legacy_apartments:
            continue

        for mill_column, profile_code, profile_name in _MILL_PROFILES:
            existing_profile = bind.execute(
                sa.select(profiles.c.id).where(
                    profiles.c.building_id == building_id,
                    profiles.c.code == profile_code,
                ).limit(1)
            ).first()

            if existing_profile is not None:
                profile_id = int(existing_profile[0])
                has_shares = bind.execute(
                    sa.select(shares.c.profile_id).where(shares.c.profile_id == profile_id).limit(1)
                ).first()
                if has_shares is not None:
                    continue
                existing_preserved = preserved_shares.get(profile_id, [])
                if existing_preserved:
                    bind.execute(sa.insert(shares), [
                        {
                            "profile_id": profile_id,
                            "apartment_id": apartment_id,
                            "share_value": share_value,
                        }
                        for apartment_id, share_value in existing_preserved
                    ])
                    continue
            else:
                profile_uuid = str(uuid.uuid4())
                bind.execute(sa.insert(profiles).values(
                    public_uuid=profile_uuid,
                    organization_id=organization_id,
                    building_id=building_id,
                    name=profile_name,
                    code=profile_code,
                    allocation_method="per_mill",
                    closed_unit_owner_pct=Decimal("100.0000"),
                    is_default=False,
                    created_at=now,
                    updated_at=now,
                ))
                profile_id_row = bind.execute(
                    sa.select(profiles.c.id).where(profiles.c.public_uuid == profile_uuid)
                ).first()
                if profile_id_row is None:
                    raise RuntimeError("Failed to resolve newly-created allocation profile")
                profile_id = int(profile_id_row[0])

            mill_index = {"general_mills": 1, "heating_mills": 2, "elevator_mills": 3}[mill_column]
            values = [legacy_row[mill_index] for legacy_row in legacy_apartments]
            normalized = _normalize_mill_units(values)
            bind.execute(sa.insert(shares), [
                {
                    "profile_id": profile_id,
                    "apartment_id": int(legacy_apartments[index][0]),
                    "share_value": normalized[index],
                }
                for index in range(len(legacy_apartments))
            ])


def downgrade() -> None:
    bind = op.get_bind()
    apartments = sa.table(
        "apartments",
        sa.column("id", sa.Integer()),
        sa.column("building_id", sa.Integer()),
    )
    profiles = sa.table(
        "allocation_profiles",
        sa.column("id", sa.Integer()),
        sa.column("building_id", sa.Integer()),
        sa.column("code", sa.String()),
    )
    shares = sa.table(
        "allocation_profile_shares",
        sa.column("profile_id", sa.Integer()),
        sa.column("apartment_id", sa.Integer()),
        sa.column("share_value", sa.Numeric()),
    )

    restored_values: dict[int, dict[str, Decimal]] = {}
    apartment_rows = bind.execute(sa.select(apartments.c.id, apartments.c.building_id)).fetchall()
    for apartment_row in apartment_rows:
        apartment_id = int(apartment_row[0])
        building_id = int(apartment_row[1])
        values = {
            "general_mills": Decimal("0"),
            "heating_mills": Decimal("0"),
            "elevator_mills": Decimal("0"),
        }
        for mill_column, profile_code, _ in _MILL_PROFILES:
            profile_row = bind.execute(
                sa.select(profiles.c.id).where(
                    profiles.c.building_id == building_id,
                    profiles.c.code == profile_code,
                ).limit(1)
            ).first()
            if profile_row is not None:
                share_row = bind.execute(
                    sa.select(shares.c.share_value).where(
                        shares.c.profile_id == int(profile_row[0]),
                        shares.c.apartment_id == apartment_id,
                    ).limit(1)
                ).first()
                if share_row is not None:
                    values[mill_column] = Decimal(str(share_row[0]))
        restored_values[apartment_id] = values

    with op.batch_alter_table("apartments", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "general_mills",
                sa.Numeric(precision=10, scale=4),
                nullable=False,
                server_default=sa.text("0"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "heating_mills",
                sa.Numeric(precision=10, scale=4),
                nullable=False,
                server_default=sa.text("0"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "elevator_mills",
                sa.Numeric(precision=10, scale=4),
                nullable=False,
                server_default=sa.text("0"),
            )
        )
        batch_op.create_check_constraint(
            op.f("ck_apartments_non_negative_mills"),
            "general_mills >= 0 AND heating_mills >= 0 AND elevator_mills >= 0",
        )

    apartments = sa.table(
        "apartments",
        sa.column("id", sa.Integer()),
        sa.column("building_id", sa.Integer()),
        sa.column("general_mills", sa.Numeric()),
        sa.column("heating_mills", sa.Numeric()),
        sa.column("elevator_mills", sa.Numeric()),
    )
    for apartment_id, values in restored_values.items():
        bind.execute(
            sa.update(apartments).where(apartments.c.id == apartment_id).values(**values)
        )
