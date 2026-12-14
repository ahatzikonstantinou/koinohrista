from __future__ import annotations

import ast
import inspect
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import IamOrganization, IamUser, OcrMonthlyQuota
from app.domain.ingestion import (
    APARTMENT_OCR_MONTHLY_LIMIT,
    BUILDING_OCR_MONTHLY_LIMIT,
    BillIngestionJobRecord,
    OcrQuotaStatus,
    UtilitySupplyAccountRecord,
)
from app.repositories import IngestionRepositoryPort, SQLAlchemyIngestionRepository


def test_ingestion_interfaces_have_zero_framework_dependencies() -> None:
    """Importing ingestion_interfaces (and app.repositories port) must not load SQLAlchemy/FastAPI/Pydantic."""
    code = (
        "import sys, app.repositories.ingestion_interfaces, app.repositories; "
        "from app.repositories import IngestionRepositoryPort; "
        "forbidden = [m for m in ('sqlalchemy', 'fastapi', 'pydantic') if m in sys.modules]; "
        "assert not forbidden, f'Forbidden imports loaded: {forbidden}'; "
        "print('CLEAN_INGESTION_PORT_IMPORTS')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CLEAN_INGESTION_PORT_IMPORTS" in result.stdout

    source = Path("app/repositories/ingestion_interfaces.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".")[0])
    assert imported_roots.isdisjoint({"sqlalchemy", "fastapi", "pydantic"})


def test_ingestion_repository_conforms_to_port_and_method_signatures(db_session: Session) -> None:
    repo = SQLAlchemyIngestionRepository(db_session)
    assert issubclass(IngestionRepositoryPort, Protocol)
    assert getattr(IngestionRepositoryPort, "_is_runtime_protocol", False) is True
    assert isinstance(repo, IngestionRepositoryPort)

    protocol_methods = {
        name
        for name, value in IngestionRepositoryPort.__dict__.items()
        if not name.startswith("_") and callable(value)
    }
    assert len(protocol_methods) == 17

    for method_name in sorted(protocol_methods):
        port_sig = inspect.signature(getattr(IngestionRepositoryPort, method_name))
        impl_sig = inspect.signature(getattr(SQLAlchemyIngestionRepository, method_name))
        assert list(impl_sig.parameters.keys()) == list(port_sig.parameters.keys()), method_name
        for param_name, port_param in port_sig.parameters.items():
            impl_param = impl_sig.parameters[param_name]
            assert impl_param.kind == port_param.kind, f"{method_name}.{param_name}"
            assert impl_param.default == port_param.default, f"{method_name}.{param_name}"


def test_utility_supply_accounts_crud_filters_and_tenant_isolation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIngestionRepository(db_session)
    user = IamUser(email="admin.ingestion@example.com")
    db_session.add(user)
    db_session.flush()

    acc_building = repo.create_supply_account(
        UtilitySupplyAccountRecord(
            organization_id=default_org.id,
            scope_type="building",
            scope_id=10,
            provider_code=" gr_dei_common ",
            supply_category="electricity",
            identifier_config_enc="gAAAAAB-enc-dei",
            polling_enabled=True,
            polling_interval_hours=48,
            notify_target_role="building_admin",
            notify_user_id=user.id,
        )
    )
    acc_apartment = repo.create_supply_account(
        UtilitySupplyAccountRecord(
            organization_id=default_org.id,
            scope_type="apartment",
            scope_id=22,
            provider_code="gr_eydap_common",
            supply_category="water",
            polling_enabled=False,
            polling_interval_hours=24,
        )
    )
    acc_other_org = repo.create_supply_account(
        UtilitySupplyAccountRecord(
            organization_id=second_org.id,
            scope_type="building",
            scope_id=10,
            provider_code="gr_dei_common",
        )
    )
    db_session.commit()

    assert acc_building.id is not None
    assert acc_building.provider_code == "gr_dei_common"
    assert acc_building.polling_interval_hours == 48
    assert acc_building.notify_user_id == user.id
    assert acc_building.created_at is not None

    with pytest.raises(FrozenInstanceError):
        acc_building.last_status = "disabled"  # type: ignore[misc]

    # Strict tenant isolation on lookup by id/uuid
    assert repo.get_supply_account_by_id(acc_building.id, organization_id=default_org.id) == acc_building
    assert repo.get_supply_account_by_id(acc_building.id, organization_id=second_org.id) is None
    assert repo.get_supply_account_by_uuid(acc_building.public_uuid, organization_id=second_org.id) is None
    assert repo.get_supply_account_by_uuid(acc_other_org.public_uuid, organization_id=second_org.id) == acc_other_org

    # Filtered list queries
    assert len(repo.list_supply_accounts(default_org.id)) == 2
    assert [a.public_uuid for a in repo.list_supply_accounts(default_org.id, scope_type="apartment")] == [
        acc_apartment.public_uuid
    ]
    assert [a.public_uuid for a in repo.list_supply_accounts(default_org.id, scope_type="building", scope_id=10)] == [
        acc_building.public_uuid
    ]
    assert [a.public_uuid for a in repo.list_supply_accounts(default_org.id, provider_code="gr_dei_common")] == [
        acc_building.public_uuid
    ]
    assert [a.public_uuid for a in repo.list_supply_accounts(default_org.id, polling_enabled=False)] == [
        acc_apartment.public_uuid
    ]
    with pytest.raises(ValueError):
        repo.list_supply_accounts(default_org.id, scope_type="lease")

    # Tenant-isolated update & auto-pause property
    checked_at = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)
    cross_tenant_update = repo.update_supply_account(
        replace(acc_building, last_status="blocked_captcha", consecutive_failures=5),
        organization_id=second_org.id,
    )
    assert cross_tenant_update is None

    updated = repo.update_supply_account(
        replace(
            acc_building,
            last_checked_at=checked_at,
            last_external_bill_id="BILL-2026-12",
            last_status="blocked_captcha",
            consecutive_failures=5,
            polling_enabled=False,
        ),
        organization_id=default_org.id,
    )
    db_session.commit()
    assert updated is not None
    assert updated.last_checked_at == checked_at
    assert updated.last_external_bill_id == "BILL-2026-12"
    assert updated.last_status == "blocked_captcha"
    assert updated.consecutive_failures == 5
    assert updated.is_auto_paused is True
    assert updated.polling_enabled is False

    # Tenant-isolated delete
    assert repo.delete_supply_account(acc_building.public_uuid, organization_id=second_org.id) is False
    assert repo.delete_supply_account(acc_building.public_uuid, organization_id=default_org.id) is True
    db_session.commit()
    assert repo.get_supply_account_by_uuid(acc_building.public_uuid) is None


def test_monthly_ocr_quota_defaults_caps_validation_and_isolation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIngestionRepository(db_session)

    # Default quota status when no DB row exists yet
    b_default = repo.get_monthly_quota(default_org.id, "building", 1, 2026, 12)
    a_default = repo.get_monthly_quota(default_org.id, "apartment", 1, 2026, 12)
    assert b_default == OcrQuotaStatus(
        used_count=0,
        limit_count=BUILDING_OCR_MONTHLY_LIMIT,
        remaining_count=25,
        organization_id=default_org.id,
        scope_type="building",
        scope_id=1,
        year=2026,
        month=12,
    )
    assert a_default.limit_count == APARTMENT_OCR_MONTHLY_LIMIT == 15
    assert a_default.remaining_count == 15

    # Parameter validation
    for bad_call in (
        lambda: repo.get_monthly_quota(default_org.id, "unit", 1, 2026, 12),
        lambda: repo.get_monthly_quota(default_org.id, "building", 1, 1899, 12),
        lambda: repo.get_monthly_quota(default_org.id, "building", 1, 2026, 13),
        lambda: repo.consume_monthly_quota(default_org.id, "building", 1, 2026, 12, units=0),
        lambda: repo.consume_monthly_quota(default_org.id, "building", 1, 2026, 12, limit_count=-1),
        lambda: repo.set_monthly_quota_limit(default_org.id, "building", 1, 2026, 12, limit_count=-1),
    ):
        with pytest.raises(ValueError):
            bad_call()

    # Building cap: 25 calls succeed, 26th returns None
    for expected_used in range(1, BUILDING_OCR_MONTHLY_LIMIT + 1):
        status = repo.consume_monthly_quota(default_org.id, "building", 1, 2026, 12)
        assert status is not None
        assert status.used_count == expected_used
        assert status.limit_count == 25
        assert status.remaining_count == 25 - expected_used
    assert repo.consume_monthly_quota(default_org.id, "building", 1, 2026, 12) is None
    assert repo.get_monthly_quota(default_org.id, "building", 1, 2026, 12).is_exhausted is True

    # Apartment cap: 15 calls succeed, 16th returns None
    for expected_used in range(1, APARTMENT_OCR_MONTHLY_LIMIT + 1):
        status = repo.consume_monthly_quota(default_org.id, "apartment", 1, 2026, 12)
        assert status is not None
        assert status.used_count == expected_used
        assert status.limit_count == 15
    assert repo.consume_monthly_quota(default_org.id, "apartment", 1, 2026, 12) is None

    # Tenant, scope_id, and month isolation remain untouched
    assert repo.get_monthly_quota(second_org.id, "building", 1, 2026, 12).remaining_count == 25
    assert repo.get_monthly_quota(default_org.id, "building", 2, 2026, 12).remaining_count == 25
    assert repo.get_monthly_quota(default_org.id, "building", 1, 2026, 11).remaining_count == 25

    # Multi-unit consumption cannot overshoot limit_count
    assert repo.consume_monthly_quota(default_org.id, "building", 9, 2026, 12, units=5, limit_count=3) is None
    assert repo.get_monthly_quota(default_org.id, "building", 9, 2026, 12).used_count == 0

    assert repo.consume_monthly_quota(default_org.id, "building", 9, 2026, 12, units=2, limit_count=3) is not None
    assert repo.consume_monthly_quota(default_org.id, "building", 9, 2026, 12, units=2) is None
    assert repo.get_monthly_quota(default_org.id, "building", 9, 2026, 12).remaining_count == 1

    # Explicit limit adjustment (both cold start and existing row)
    new_cap = repo.set_monthly_quota_limit(default_org.id, "building", 9, 2026, 12, limit_count=5)
    assert new_cap.used_count == 2 and new_cap.limit_count == 5 and new_cap.remaining_count == 3
    cold_cap = repo.set_monthly_quota_limit(default_org.id, "apartment", 77, 2026, 12, limit_count=2)
    assert cold_cap.used_count == 0 and cold_cap.limit_count == 2 and cold_cap.remaining_count == 2
    assert repo.consume_monthly_quota(default_org.id, "apartment", 77, 2026, 12, units=2) is not None
    assert repo.consume_monthly_quota(default_org.id, "apartment", 77, 2026, 12) is None


def test_consume_monthly_quota_insert_race_recovery(
    db_session: Session,
    default_org: IamOrganization,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When a concurrent writer inserts the quota row before our INSERT, savepoint recovery increments atomically."""
    repo = SQLAlchemyIngestionRepository(db_session)
    org_id = default_org.id
    original_query = repo._query_quota_orm
    injected = False

    def race_once(*args, **kwargs):
        nonlocal injected
        res = original_query(*args, **kwargs)
        if not injected and res is None:
            injected = True
            # Simulate a concurrent writer having inserted the row right before our INSERT.
            db_session.add(
                OcrMonthlyQuota(
                    organization_id=org_id,
                    scope_type="building",
                    scope_id=55,
                    year=2026,
                    month=12,
                    used_count=1,
                    limit_count=3,
                )
            )
            db_session.flush()
            return None
        return res

    monkeypatch.setattr(repo, "_query_quota_orm", race_once)
    recovered = repo.consume_monthly_quota(org_id, "building", 55, 2026, 12, limit_count=3)
    db_session.commit()
    monkeypatch.undo()

    assert injected is True
    assert recovered is not None
    assert recovered.used_count == 2
    assert recovered.limit_count == 3
    assert recovered.remaining_count == 1


def test_consume_monthly_quota_multithreaded_atomic_cap(
    db_engine: Engine,
    db_session: Session,
    default_org: IamOrganization,
) -> None:
    """Multiple concurrent threads cannot exceed the monthly quota cap."""
    repo = SQLAlchemyIngestionRepository(db_session)
    org_id = default_org.id
    repo.set_monthly_quota_limit(org_id, "building", 88, 2026, 12, limit_count=3)
    db_session.commit()

    TestingSessionLocal = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    def worker(scope_id: int) -> int | None:
        with TestingSessionLocal() as thread_session:
            thread_repo = SQLAlchemyIngestionRepository(thread_session)
            res = thread_repo.consume_monthly_quota(
                org_id, "building", scope_id, 2026, 12, limit_count=3
            )
            thread_session.commit()
            return None if res is None else res.used_count

    with ThreadPoolExecutor(max_workers=6) as pool:
        seeded_results = list(pool.map(lambda _: worker(88), range(6)))

    assert sorted(r for r in seeded_results if r is not None) == [1, 2, 3]
    assert seeded_results.count(None) == 3
    final_seeded = repo.get_monthly_quota(org_id, "building", 88, 2026, 12)
    assert final_seeded.used_count == 3
    assert final_seeded.remaining_count == 0

    # Cold-start contention when no row exists initially
    with ThreadPoolExecutor(max_workers=6) as pool:
        cold_results = list(pool.map(lambda _: worker(89), range(6)))

    assert sorted(r for r in cold_results if r is not None) == [1, 2, 3]
    assert cold_results.count(None) == 3
    final_cold = repo.get_monthly_quota(org_id, "building", 89, 2026, 12)
    assert final_cold.used_count == 3
    assert final_cold.remaining_count == 0


def test_bill_ingestion_jobs_crud_scoped_sha256_dedup_retry_and_ttl(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyIngestionRepository(db_session)
    sha_1 = "A" * 64
    sha_2 = "b" * 64
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)

    payload = {"provider": "DEI", "lines": [{"amount": "120.50"}]}
    warnings = [{"code": "rf_unverified", "severity": "warning"}]

    job_pending = repo.create_ingestion_job(
        BillIngestionJobRecord(
            organization_id=default_org.id,
            scope_type="building",
            scope_id=10,
            source_type="camera_ocr",
            file_sha256=sha_1,
            staging_file_path="staging/2026/12/job1.jpg",
            parser_tier="ai_ocr",
            extracted_payload_json=payload,
            validation_warnings_json=warnings,
            status="pending_review",
            expires_at=now - timedelta(hours=1),
        )
    )
    # Caller mutation after create must not leak
    payload["lines"].append({"amount": "999.99"})
    warnings[0]["severity"] = "error"

    job_confirmed = repo.create_ingestion_job(
        BillIngestionJobRecord(
            organization_id=default_org.id,
            scope_type="building",
            scope_id=10,
            source_type="provider_api",
            file_sha256=sha_2,
            staging_file_path=None,
            parser_tier="deterministic",
            status="confirmed",
            expires_at=now - timedelta(hours=2),
        )
    )
    job_other_scope_same_sha = repo.create_ingestion_job(
        BillIngestionJobRecord(
            organization_id=default_org.id,
            scope_type="apartment",
            scope_id=10,
            source_type="email_inbox",
            file_sha256=sha_1.lower(),
            staging_file_path="staging/2026/12/apt10.pdf",
            status="pending_review",
            expires_at=now - timedelta(minutes=10),
        )
    )
    job_other_org_same_sha = repo.create_ingestion_job(
        BillIngestionJobRecord(
            organization_id=second_org.id,
            scope_type="building",
            scope_id=10,
            source_type="camera_ocr",
            file_sha256=sha_1.lower(),
            staging_file_path="staging/2026/12/org2.jpg",
            status="pending_review",
            expires_at=now + timedelta(hours=12),
        )
    )
    db_session.commit()

    assert job_pending.id is not None
    assert job_pending.file_sha256 == "a" * 64
    assert job_pending.extracted_payload_json == {"provider": "DEI", "lines": [{"amount": "120.50"}]}
    assert job_pending.validation_warnings_json == [{"code": "rf_unverified", "severity": "warning"}]

    # Returned JSON containers must be isolated copies
    job_pending.extracted_payload_json["lines"].append({"amount": "1.00"})
    job_pending.validation_warnings_json.append({"code": "tampered"})
    fetched = repo.get_ingestion_job_by_uuid(job_pending.public_uuid, organization_id=default_org.id)
    assert fetched is not None
    assert fetched.extracted_payload_json == {"provider": "DEI", "lines": [{"amount": "120.50"}]}
    assert fetched.validation_warnings_json == [{"code": "rf_unverified", "severity": "warning"}]
    assert repo.get_ingestion_job_by_id(job_pending.id, organization_id=default_org.id) == fetched

    # Tenant isolation on lookup/list/update/delete
    assert repo.get_ingestion_job_by_id(job_pending.id, organization_id=second_org.id) is None
    assert repo.get_ingestion_job_by_uuid(job_pending.public_uuid, organization_id=second_org.id) is None
    assert len(repo.list_ingestion_jobs(default_org.id)) == 3
    assert [j.public_uuid for j in repo.list_ingestion_jobs(default_org.id, status="confirmed")] == [
        job_confirmed.public_uuid
    ]
    assert [j.public_uuid for j in repo.list_ingestion_jobs(default_org.id, source_type="email_inbox")] == [
        job_other_scope_same_sha.public_uuid
    ]
    assert len(repo.list_ingestion_jobs(default_org.id, limit=2)) == 2
    assert repo.list_ingestion_jobs(default_org.id, limit=0) == []
    with pytest.raises(ValueError):
        repo.list_ingestion_jobs(default_org.id, limit=-1)

    # Scoped active-only SHA-256 deduplication
    assert repo.find_active_job_by_sha256(default_org.id, "building", 10, sha_1) == fetched
    assert repo.find_active_job_by_sha256(default_org.id, "building", 10, sha_2) == job_confirmed
    assert (
        repo.find_active_job_by_sha256(default_org.id, "apartment", 10, sha_1)
        == job_other_scope_same_sha
    )
    assert repo.find_active_job_by_sha256(default_org.id, "building", 999, sha_1) is None
    assert (
        repo.find_active_job_by_sha256(second_org.id, "building", 10, sha_1)
        == job_other_org_same_sha
    )

    # Cross-tenant update returns None
    assert (
        repo.update_ingestion_job(replace(fetched, status="failed"), organization_id=second_org.id)
        is None
    )

    # Transitioning to 'failed' or 'discarded' allows retry with the exact same file_sha256
    failed_job = repo.update_ingestion_job(
        replace(fetched, status="failed"),
        organization_id=default_org.id,
    )
    db_session.commit()
    assert failed_job is not None and failed_job.status == "failed"
    assert repo.find_active_job_by_sha256(default_org.id, "building", 10, sha_1) is None

    retry_job = repo.create_ingestion_job(
        BillIngestionJobRecord(
            organization_id=default_org.id,
            scope_type="building",
            scope_id=10,
            source_type="camera_ocr",
            file_sha256=sha_1,
            staging_file_path="staging/2026/12/job1_retry.jpg",
            status="pending_review",
            expires_at=now + timedelta(hours=24),
        )
    )
    db_session.commit()
    assert repo.find_active_job_by_sha256(default_org.id, "building", 10, sha_1) == retry_job

    discarded_job = repo.update_ingestion_job(
        replace(retry_job, status="discarded", staging_file_path=None),
        organization_id=default_org.id,
    )
    db_session.commit()
    assert discarded_job is not None
    assert repo.find_active_job_by_sha256(default_org.id, "building", 10, sha_1) is None

    # Expired staging TTL queries (oldest-expired first; excludes cleared staging_file_path by default)
    expired_with_file = repo.list_expired_staging_jobs(as_of=now, organization_id=default_org.id)
    assert [j.public_uuid for j in expired_with_file] == [
        failed_job.public_uuid,
        job_other_scope_same_sha.public_uuid,
    ]
    expired_all = repo.list_expired_staging_jobs(
        as_of=now,
        organization_id=default_org.id,
        only_with_staging_path=False,
    )
    assert [j.public_uuid for j in expired_all] == [
        job_confirmed.public_uuid,
        failed_job.public_uuid,
        job_other_scope_same_sha.public_uuid,
    ]

    # Tenant-isolated delete
    assert repo.delete_ingestion_job(failed_job.public_uuid, organization_id=second_org.id) is False
    assert repo.delete_ingestion_job(failed_job.public_uuid, organization_id=default_org.id) is True
    db_session.commit()
    assert repo.get_ingestion_job_by_uuid(failed_job.public_uuid) is None
