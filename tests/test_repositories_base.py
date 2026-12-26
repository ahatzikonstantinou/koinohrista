from __future__ import annotations

import subprocess
import sys
from datetime import date
from typing import Protocol

from sqlalchemy.orm import Session

from app.db.models import Building, IamOrganization
from app.repositories import BaseRepository, BuildingRepositoryPort, LedgerRepositoryPort


def test_repository_interfaces_have_zero_framework_dependencies() -> None:
    """Importing app.repositories.interfaces must not load SQLAlchemy, FastAPI, or Pydantic."""
    code = (
        "import sys, app.repositories.interfaces; "
        "forbidden = [m for m in ('sqlalchemy', 'fastapi', 'pydantic') if m in sys.modules]; "
        "assert not forbidden, f'Forbidden imports loaded: {forbidden}'; "
        "print('CLEAN_PORT_IMPORTS')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CLEAN_PORT_IMPORTS" in result.stdout


def test_repository_ports_are_runtime_checkable_protocols() -> None:
    assert issubclass(BuildingRepositoryPort, Protocol)
    assert issubclass(LedgerRepositoryPort, Protocol)
    assert getattr(BuildingRepositoryPort, "_is_runtime_protocol", False) is True
    assert getattr(LedgerRepositoryPort, "_is_runtime_protocol", False) is True


def test_base_repository_crud_and_tenant_isolation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = BaseRepository(db_session, Building)

    jurisdiction = {
        "country_code": "GR",
        "time_zone": "Europe/Athens",
        "jurisdiction_source": "organization",
        "jurisdiction_effective_from": date(2026, 1, 1),
        "policy_version": "gr-residential-v1",
    }
    b1 = repo.add(Building(name="Ευδόξου 26", organization_id=default_org.id, **jurisdiction), flush=True)
    b2 = repo.add(Building(name="Ποσειδώνος 65", organization_id=second_org.id, **jurisdiction), flush=True)
    db_session.commit()

    assert b1.id is not None
    assert b2.id is not None

    # Unrestricted lookup
    assert repo.get_by_id(b1.id) is not None
    assert repo.get_by_uuid(b2.public_uuid) is not None
    assert len(repo.list_all()) == 2
    assert len(repo.list_all(limit=1, offset=1)) == 1

    # Tenant-isolated lookup (zero enumeration across organizations)
    assert repo.get_by_id(b1.id, organization_id=default_org.id) is not None
    assert repo.get_by_id(b1.id, organization_id=second_org.id) is None
    assert repo.get_by_uuid(b2.public_uuid, organization_id=second_org.id) is not None
    assert repo.get_by_uuid(b2.public_uuid, organization_id=default_org.id) is None
    assert [b.name for b in repo.list_all(organization_id=default_org.id)] == ["Ευδόξου 26"]

    # Custom select() builder respects organization_id
    stmt = repo.select(organization_id=second_org.id).where(Building.name == "Ποσειδώνος 65")
    fetched = db_session.scalar(stmt)
    assert fetched is not None
    assert fetched.id == b2.id

    # Delete + flush
    repo.delete(b1, flush=True)
    db_session.commit()
    assert repo.get_by_id(b1.id) is None
    assert len(repo.list_all()) == 1
