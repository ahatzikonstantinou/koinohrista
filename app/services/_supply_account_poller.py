"""Connector polling execution, state machine, Silo notifications, and ``run_due_connector_polls(...)``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette top-level imports.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from app.domain.building import BuildingRecord
from app.domain.ingestion import (
    AUTO_PAUSE_FAILURE_THRESHOLD,
    BillIngestionJobRecord,
    UtilitySupplyAccountRecord,
)
from app.iam.crypto import CryptoError, FieldCryptoService
from app.ingestion import (
    IngestionDuplicateError,
    IngestionGuardError,
    IngestionService,
    IngestionServiceError,
)
from app.ingestion._service_helpers import utc_now
from app.plugins.bill_connectors import (
    BaseBillConnector,
    BillConnectorRegistry,
    ConnectorConfigError,
    ConnectorResult,
    SsrfBlockedError,
)
from app.plugins.ocr import BaseOcrProvider
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.ingestion_interfaces import IngestionRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.services._supply_account_helpers import (
    DEFAULT_MAX_POLLING_JITTER_MINUTES,
    DuePollingRunReport,
    NotificationEvent,
    SupplyAccountCryptoError,
    SupplyAccountNotFoundError,
    SupplyAccountNotification,
    SupplyAccountSyncResult,
    SupplyAccountView,
    compute_account_jitter_seconds,
    ensure_utc,
    is_supply_account_due,
    resolve_silo_and_notify_role,
)


def resolve_silo_recipients(
    *,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    organization_id: int,
    building: BuildingRecord,
    account: UtilitySupplyAccountRecord,
    target_role: str,
    now: datetime,
) -> tuple[int, ...]:
    """Resolve active user IDs in the account's Silo eligible to receive polling notifications."""
    if account.notify_user_id is not None:
        return (account.notify_user_id,)

    recipients: set[int] = set()
    for r in iam_repo.list_user_roles_for_organization(organization_id, include_revoked=False):
        if r.revoked_at is not None or (r.expires_at is not None and ensure_utc(r.expires_at) <= now):
            continue
        r_name = r.role.strip().lower()
        if account.scope_type == "building":
            if target_role == "org_admin":
                if r_name in ("org_admin", "building_admin") and r.scope_type == "organization":
                    recipients.add(r.user_id)
            elif r_name in ("building_admin", "org_admin") and (
                r.scope_type == "organization" or (r.scope_type == "building" and r.scope_id == building.id)
            ):
                recipients.add(r.user_id)
        else:
            role_matches = r_name == target_role or (target_role == "org_admin" and r_name in ("org_admin", "building_admin"))
            if role_matches and (
                (r.scope_type in ("unit", "apartment") and r.scope_id == account.scope_id)
                or (r.scope_type == "building" and r.scope_id == building.id)
                or r.scope_type == "organization"
            ):
                recipients.add(r.user_id)

    if account.scope_type == "apartment" and target_role in ("unit_owner", "co_owner"):
        for owner in building_repo.list_unit_owners_for_apartment(
            account.scope_id, organization_id=organization_id, active_only=True, on_date=now.date()
        ):
            if owner.user_id is not None and owner.ownership_type in ("full_ownership", "usufruct"):
                recipients.add(owner.user_id)

    return tuple(sorted(recipients))


def build_and_emit_notifications(
    *,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    building: BuildingRecord,
    account: UtilitySupplyAccountRecord,
    ingested_jobs: tuple[BillIngestionJobRecord, ...],
    auto_paused: bool,
    error_msg: str | None,
    now: datetime,
    notify_callback: Callable[[SupplyAccountNotification], None] | None,
) -> tuple[SupplyAccountNotification, ...]:
    """Build Silo-scoped notifications and invoke ``notify_callback`` if configured."""
    silo, target_role = resolve_silo_and_notify_role(account.scope_type, account.notify_target_role)
    recipients = resolve_silo_recipients(
        iam_repo=iam_repo,
        building_repo=building_repo,
        organization_id=account.organization_id,
        building=building,
        account=account,
        target_role=target_role,
        now=now,
    )

    events: list[tuple[NotificationEvent, str, dict[str, Any]]] = []
    if ingested_jobs:
        events.append(("new_bill_pending_review", "ingestion.notifications.new_bill_pending_review", {"jobs_count": len(ingested_jobs)}))
    if account.last_status == "blocked_captcha":
        events.append(("blocked_captcha", "ingestion.notifications.supply_blocked_captcha", {"fallback": "email_or_photo_upload"}))
    elif auto_paused:
        events.append(("auto_paused", "ingestion.notifications.supply_auto_paused", {"consecutive_failures": account.consecutive_failures}))
    elif account.last_status == "parse_error":
        events.append(("poll_error", "ingestion.notifications.supply_poll_error", {"consecutive_failures": account.consecutive_failures}))

    emitted: list[SupplyAccountNotification] = []
    job_uuids = tuple(j.public_uuid for j in ingested_jobs)
    for event_type, msg_key, extra_details in events:
        details = dict(extra_details)
        if error_msg:
            details["error_message"] = error_msg
        notif = SupplyAccountNotification(
            organization_id=account.organization_id,
            account_uuid=account.public_uuid,
            scope_type=account.scope_type,
            scope_id=account.scope_id,
            silo=silo,
            provider_code=account.provider_code,
            event_type=event_type,
            target_role=target_role,
            target_user_id=account.notify_user_id,
            recipient_user_ids=recipients,
            created_job_uuids=job_uuids,
            status=account.last_status,
            consecutive_failures=account.consecutive_failures,
            message_key=msg_key,
            details=details,
        )
        emitted.append(notif)
        if notify_callback is not None:
            notify_callback(notif)
    return tuple(emitted)


def execute_account_poll(
    *,
    account: UtilitySupplyAccountRecord,
    building: BuildingRecord,
    country_code: str,
    connector: BaseBillConnector,
    crypto: FieldCryptoService,
    ingestion_service: IngestionService,
    ingestion_repo: IngestionRepositoryPort,
    building_repo: BuildingRepositoryPort,
    iam_repo: IAMRepositoryPort,
    append_audit_fn: Callable[..., None],
    manual: bool,
    now: datetime,
    actor_user_id: int | None,
    ip_address: str | None,
    notify_callback: Callable[[SupplyAccountNotification], None] | None,
) -> SupplyAccountSyncResult:
    """Decrypt credentials, execute connector, forward attachments to IngestionService, and persist state."""
    organization_id = account.organization_id
    assert account.identifier_config_enc is not None
    try:
        decrypted_cfg = crypto.decrypt_supply_config(account.identifier_config_enc)
    except CryptoError as exc:
        raise SupplyAccountCryptoError(f"Failed to decrypt credentials for supply account {account.public_uuid}.") from exc

    masked_cfg = connector.mask_config(decrypted_cfg)
    append_audit_fn(
        organization_id=organization_id,
        action="supply_account_credentials_decrypted",
        entity_uuid=account.public_uuid,
        actor_user_id=actor_user_id,
        ip_address=ip_address,
        new_value_json={"trigger": "manual" if manual else "scheduled", "provider_code": account.provider_code},
    )

    try:
        conn_res = connector.fetch_bills(decrypted_cfg, last_external_bill_id=account.last_external_bill_id)
    except (SsrfBlockedError, ConnectorConfigError) as exc:
        conn_res = ConnectorResult(status="parse_error", error_message=f"{type(exc).__name__}: {exc}")
    except Exception as exc:
        conn_res = ConnectorResult(status="parse_error", error_message=f"Unexpected connector error ({type(exc).__name__}).")

    ingested_jobs: list[BillIngestionJobRecord] = []
    duplicate_count = 0
    failed_attachments = 0
    error_msg = conn_res.error_message
    effective_status = conn_res.status

    if conn_res.status == "ok":
        for attachment in conn_res.attachments:
            try:
                up = ingestion_service.upload_and_extract(
                    organization_id=organization_id,
                    scope_type=account.scope_type,
                    scope_id=account.scope_id,
                    file_bytes=attachment.content,
                    source_type=connector.source_type,
                    country_code=country_code,
                    filename=attachment.filename,
                    declared_content_type=attachment.content_type,
                    created_by_user_id=actor_user_id,
                    ip_address=ip_address,
                )
                ingested_jobs.append(up.job)
            except IngestionDuplicateError:
                duplicate_count += 1
            except (IngestionGuardError, IngestionServiceError) as exc:
                failed_attachments += 1
                error_msg = str(exc)

        if not ingested_jobs and duplicate_count == 0 and failed_attachments > 0:
            effective_status = "parse_error"
        elif not ingested_jobs and duplicate_count > 0 and failed_attachments == 0:
            effective_status = "no_new_bill"

    new_polling_enabled = account.polling_enabled
    new_last_ext_id = account.last_external_bill_id
    auto_paused = False

    if effective_status in ("ok", "no_new_bill"):
        new_failures, new_status = 0, effective_status
        if conn_res.external_bill_id:
            new_last_ext_id = conn_res.external_bill_id
    elif effective_status == "blocked_captcha":
        new_failures, new_status, new_polling_enabled, auto_paused = account.consecutive_failures + 1, "blocked_captcha", False, True
    elif effective_status == "disabled":
        new_failures, new_status, new_polling_enabled, auto_paused = account.consecutive_failures, "disabled", False, True
    else:
        new_failures, new_status = account.consecutive_failures + 1, "parse_error"
        if new_failures >= AUTO_PAUSE_FAILURE_THRESHOLD:
            new_polling_enabled, auto_paused = False, True

    updated = ingestion_repo.update_supply_account(
        replace(
            account,
            polling_enabled=new_polling_enabled,
            last_checked_at=now,
            last_external_bill_id=new_last_ext_id,
            last_status=new_status,
            consecutive_failures=new_failures,
        ),
        organization_id=organization_id,
    )
    if updated is None:
        raise SupplyAccountNotFoundError("Supply account not found.")

    jobs_tuple = tuple(ingested_jobs)
    if manual:
        append_audit_fn(
            organization_id=organization_id,
            action="supply_account_manual_sync",
            entity_uuid=updated.public_uuid,
            actor_user_id=actor_user_id,
            ip_address=ip_address,
            old_value_json={
                "last_status": account.last_status,
                "consecutive_failures": account.consecutive_failures,
                "last_external_bill_id": account.last_external_bill_id,
            },
            new_value_json={
                "last_status": updated.last_status,
                "consecutive_failures": updated.consecutive_failures,
                "polling_enabled": updated.polling_enabled,
                "last_external_bill_id": updated.last_external_bill_id,
                "ingested_job_uuids": [j.public_uuid for j in jobs_tuple],
                "duplicate_count": duplicate_count,
                "failed_attachment_count": failed_attachments,
            },
        )
    if auto_paused:
        append_audit_fn(
            organization_id=organization_id,
            action="supply_account_auto_paused",
            entity_uuid=updated.public_uuid,
            actor_user_id=actor_user_id,
            ip_address=ip_address,
            old_value_json={
                "polling_enabled": account.polling_enabled,
                "last_status": account.last_status,
                "consecutive_failures": account.consecutive_failures,
            },
            new_value_json={
                "polling_enabled": updated.polling_enabled,
                "last_status": updated.last_status,
                "consecutive_failures": updated.consecutive_failures,
                "reason": new_status,
            },
        )

    notifications = build_and_emit_notifications(
        iam_repo=iam_repo,
        building_repo=building_repo,
        building=building,
        account=updated,
        ingested_jobs=jobs_tuple,
        auto_paused=auto_paused,
        error_msg=error_msg,
        now=now,
        notify_callback=notify_callback,
    )
    return SupplyAccountSyncResult(
        view=SupplyAccountView(account=updated, masked_config=masked_cfg, country_code=country_code),
        connector_status=new_status,
        ingested_jobs=jobs_tuple,
        duplicate_count=duplicate_count,
        failed_attachment_count=failed_attachments,
        auto_paused=auto_paused,
        error_message=error_msg,
        notifications=notifications,
    )


def run_due_connector_polls_impl(
    session_factory: Callable[[], Any],
    *,
    service_cls: type[Any],
    now: datetime | None = None,
    crypto_service: FieldCryptoService | None = None,
    connector_registry: BillConnectorRegistry | None = None,
    ocr_provider: BaseOcrProvider | None = None,
    data_dir: Path | str | None = None,
    max_jitter_minutes: int = DEFAULT_MAX_POLLING_JITTER_MINUTES,
    jitter_fn: Callable[[UtilitySupplyAccountRecord], int] | None = None,
    notify_callback: Callable[[SupplyAccountNotification], None] | None = None,
) -> DuePollingRunReport:
    """Deterministically poll all mature utility supply accounts across active organizations."""
    from app.repositories import (
        SQLAlchemyBuildingRepository,
        SQLAlchemyIAMRepository,
        SQLAlchemyIngestionRepository,
        SQLAlchemyLedgerRepository,
    )

    eval_time = ensure_utc(now) if now is not None else utc_now()
    due_targets: list[tuple[int, str]] = []
    orgs_scanned = accounts_evaluated = skipped_not_due = 0

    scan_session = session_factory()
    try:
        iam_repo = SQLAlchemyIAMRepository(scan_session)
        ing_repo = SQLAlchemyIngestionRepository(scan_session)
        orgs = iam_repo.list_organizations(active_only=True)
        orgs_scanned = len(orgs)
        for org in orgs:
            if org.id is None:
                continue
            for acc in ing_repo.list_supply_accounts(org.id, polling_enabled=True):
                accounts_evaluated += 1
                jitter_sec = (
                    jitter_fn(acc)
                    if jitter_fn is not None
                    else compute_account_jitter_seconds(
                        acc.public_uuid, last_checked_at=acc.last_checked_at, max_jitter_minutes=max_jitter_minutes
                    )
                )
                if is_supply_account_due(acc, now=eval_time, jitter_seconds=jitter_sec, max_jitter_minutes=max_jitter_minutes):
                    due_targets.append((org.id, acc.public_uuid))
                else:
                    skipped_not_due += 1
    finally:
        scan_session.close()

    results: list[SupplyAccountSyncResult] = []
    notifications: list[SupplyAccountNotification] = []
    ingested_jobs_count = auto_paused_count = error_count = 0

    for org_id, acc_uuid in due_targets:
        poll_session = session_factory()
        try:
            p_ing_repo = SQLAlchemyIngestionRepository(poll_session)
            p_bld_repo = SQLAlchemyBuildingRepository(poll_session)
            p_led_repo = SQLAlchemyLedgerRepository(poll_session)
            p_iam_repo = SQLAlchemyIAMRepository(poll_session)
            ing_service = IngestionService(
                ingestion_repo=p_ing_repo,
                ledger_repo=p_led_repo,
                iam_repo=p_iam_repo,
                building_repo=p_bld_repo,
                ocr_provider=ocr_provider,
                data_dir=data_dir,
                now_fn=lambda: eval_time,
            )
            svc = service_cls(
                ingestion_repo=p_ing_repo,
                building_repo=p_bld_repo,
                iam_repo=p_iam_repo,
                crypto_service=crypto_service,
                ingestion_service=ing_service,
                connector_registry=connector_registry,
                now_fn=lambda: eval_time,
                notify_callback=notify_callback,
            )
            sync_res = svc.sync_supply_account(organization_id=org_id, account_uuid=acc_uuid, manual=False)
            poll_session.commit()
            results.append(sync_res)
            notifications.extend(sync_res.notifications)
            ingested_jobs_count += len(sync_res.ingested_jobs)
            if sync_res.auto_paused:
                auto_paused_count += 1
            if sync_res.connector_status in ("parse_error", "blocked_captcha"):
                error_count += 1
        except Exception:
            poll_session.rollback()
            error_count += 1
        finally:
            poll_session.close()

    return DuePollingRunReport(
        evaluated_at=eval_time,
        organizations_scanned=orgs_scanned,
        accounts_evaluated=accounts_evaluated,
        due_accounts_polled=len(due_targets),
        skipped_not_due=skipped_not_due,
        ingested_jobs_count=ingested_jobs_count,
        auto_paused_count=auto_paused_count,
        error_count=error_count,
        results=tuple(results),
        notifications=tuple(notifications),
    )
