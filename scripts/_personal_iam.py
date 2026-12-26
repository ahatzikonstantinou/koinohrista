"""One-off owner account provisioning, outside the standard workbook format."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from unicodedata import normalize

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.building import UnitOwner
from app.db.models.iam import IamOrganization
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam.interfaces import ActorContext
from app.importer import WorkbookBundle
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from scripts._personal_ledger import identity


def bootstrap_cli_actor(
    session: Session, *, organization_name: str = "Default Organization",
    actor_email: str | None = None,
) -> tuple[IamOrganization, ActorContext]:
    """Never grant import rights to an existing account found by email alone."""
    org = session.execute(
        select(IamOrganization).where(IamOrganization.name == organization_name)
    ).scalar_one_or_none()
    if org is None:
        org = IamOrganization(name=organization_name, subscription_tier="pro")
        session.add(org)
        session.flush()

    repo = SQLAlchemyIAMRepository(session)
    if actor_email:
        user = repo.get_user_by_email(actor_email)
        if not user or not user.is_active or not any(
            role.role == "org_admin" and role.scope_type == "organization" and not role.is_read_only
            for role in repo.list_active_user_roles(user.id, organization_id=org.id)
        ):
            raise ValueError("An existing writable organization administrator is required")
    else:
        uid = identity("cli", org.public_uuid)
        user = repo.get_user_by_uuid(uid)
        if user is None:
            user = repo.create_user(IamUserRecord(
                public_uuid=uid, email=f"migration-{uid}@example.invalid",
            ))
        else:
            if user.is_active or user.password_hash or user.email != f"migration-{uid}@example.invalid":
                raise ValueError("Conflicting migration account")
            user = repo.update_user(replace(user, is_active=True))
        repo.grant_user_role(IamUserRoleRecord(
            user_id=user.id, organization_id=org.id, role="org_admin", scope_type="organization",
        ))
    return org, ActorContext(
        user_uuid=user.public_uuid, organization_uuid=org.public_uuid, active_role="org_admin",
    )


def finish_cli_import(session: Session, org: IamOrganization, actor: ActorContext,
                      bundle: WorkbookBundle) -> None:
    repo = SQLAlchemyIAMRepository(session)
    actor_user = repo.get_user_by_uuid(actor.user_uuid)
    wanted = {row.public_uuid for row in bundle.owners}
    owners = session.scalars(select(UnitOwner).where(
        UnitOwner.organization_id == org.id, UnitOwner.public_uuid.in_(wanted),
    )).all()
    if len(owners) != len(wanted):
        raise ValueError("Imported owner identity conflict")
    grouped = defaultdict(list)
    for owner in owners:
        key = normalize("NFC", " ".join(owner.owner_name.split()).casefold())
        grouped[key].append(owner)

    for name, units in grouped.items():
        linked = {unit.user_id for unit in units if unit.user_id is not None}
        if len(linked) > 1:
            raise ValueError("Same owner name linked to different accounts")
        uid = identity("owner-account", org.public_uuid, name)
        user = repo.get_user_by_uuid(uid)
        if linked:
            if user and user.id not in linked:
                raise ValueError("Owner account conflict")
            user = repo.get_user_by_id(next(iter(linked)))
            if not user or not user.is_active:
                raise ValueError("Linked owner account is inactive")
        if user is None:
            user = repo.create_user(IamUserRecord(
                public_uuid=uid, email=f"owner-{uid}@example.invalid", is_active=True,
            ))
        if not user.is_active:
            raise ValueError("Owner account has been disabled")
        granted = {role.scope_id for role in repo.list_active_user_roles(user.id, organization_id=org.id)
                   if role.scope_type == "unit" and role.role == "unit_owner"}
        for unit in units:
            unit.user_id = user.id
            if unit.is_active and unit.apartment_id not in granted:
                repo.grant_user_role(IamUserRoleRecord(
                    user_id=user.id, organization_id=org.id, role="unit_owner",
                    scope_type="unit", scope_id=unit.apartment_id, granted_by_user_id=actor_user.id,
                ))
                granted.add(unit.apartment_id)
    if actor.user_uuid == identity("cli", org.public_uuid):
        repo.revoke_all_user_roles(actor_user.id, organization_id=org.id)
        repo.update_user(replace(actor_user, is_active=False))
    session.flush()
