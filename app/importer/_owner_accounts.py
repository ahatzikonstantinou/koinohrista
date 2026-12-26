"""Provision passwordless accounts for the current owners in a reviewed import."""

from collections import defaultdict
from dataclasses import replace
from datetime import datetime
from unicodedata import normalize
from uuid import NAMESPACE_URL, uuid5

from app.domain.building import UnitOwnerRecord
from app.domain.iam import IamOrganizationRecord, IamUserRecord, IamUserRoleRecord
from app.importer._service_guards import ImportValidationError
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort


def provision_owner_accounts(
    owners: tuple[UnitOwnerRecord, ...],
    *,
    org: IamOrganizationRecord,
    actor_user_id: int,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    now: datetime,
) -> int:
    """Link imported current ownerships and grant only their unit roles."""
    assert org.id is not None
    groups: dict[str, list[UnitOwnerRecord]] = defaultdict(list)
    for owner in owners:
        assert owner.organization_id == org.id
        if owner.is_current and (owner.valid_from is None or owner.valid_from <= now.date()):
            key = normalize("NFC", " ".join(owner.owner_name.split()).casefold())
            if not key:
                raise ImportValidationError("Το όνομα ιδιοκτήτη είναι υποχρεωτικό.")
            groups[key].append(owner)

    created = 0
    for name, group in groups.items():
        unlinked = [owner for owner in group if owner.user_id is None]
        if not unlinked:
            continue

        # Use the same portable account identity as the personal CLI.
        uid = str(uuid5(NAMESPACE_URL, repr(("koinohrista/personal", "owner-account", org.public_uuid, name))))
        email = f"owner-{uid}@example.invalid"
        user = iam_repo.get_user_by_uuid(uid)
        if any(owner.user_id is not None and (user is None or owner.user_id != user.id) for owner in group):
            raise ImportValidationError(
                "Ο ιδιοκτήτης έχει ήδη συνδεδεμένο λογαριασμό. Συνδέστε χειροκίνητα τις υπόλοιπες ιδιοκτησίες."
            )
        if user is None:
            user = iam_repo.create_user(IamUserRecord(public_uuid=uid, email=email, is_active=True))
            created += 1
        elif not user.is_active or user.email != email or user.password_hash or user.webauthn_json:
            raise ImportValidationError(
                "Ο υπάρχων λογαριασμός ιδιοκτήτη απαιτεί χειροκίνητη σύνδεση."
            )

        assert user.id is not None
        existing_scopes = {
            role.scope_id for role in iam_repo.list_active_user_roles(user.id, organization_id=org.id, as_of=now)
            if role.role == "unit_owner" and role.scope_type == "unit"
        }
        for owner in unlinked:
            updated = building_repo.update_unit_owner(replace(owner, user_id=user.id), organization_id=org.id)
            if updated is None:
                raise ImportValidationError("Η εγγραφή ιδιοκτησίας άλλαξε κατά την εισαγωγή.")
            if owner.apartment_id not in existing_scopes:
                iam_repo.grant_user_role(IamUserRoleRecord(
                    user_id=user.id, organization_id=org.id, role="unit_owner",
                    scope_type="unit", scope_id=owner.apartment_id, granted_by_user_id=actor_user_id,
                ))
                existing_scopes.add(owner.apartment_id)
    return created
