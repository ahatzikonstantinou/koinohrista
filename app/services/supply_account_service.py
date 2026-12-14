"""Hexagonal service for UtilitySupplyAccount CRUD, encrypted config, manual/scheduled polling & Silo notifications."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from app.domain.iam import IamAuditLogRecord
from app.domain.ingestion import (
    AUTO_PAUSE_FAILURE_THRESHOLD,
    DEFAULT_POLLING_INTERVAL_HOURS,
    UtilitySupplyAccountRecord,
)
from app.iam.crypto import CryptoError, FieldCryptoService, get_field_crypto_service
from app.ingestion import IngestionService
from app.ingestion._service_helpers import utc_now
from app.plugins.bill_connectors import (
    DEFAULT_CONNECTOR_REGISTRY,
    BaseBillConnector,
    BillConnectorRegistry,
    ConnectorConfigError,
    UnknownBillConnectorError,
)
from app.plugins.ocr import BaseOcrProvider
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.ingestion_interfaces import IngestionRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.services import _supply_account_helpers as _h
from app.services._supply_account_helpers import (
    DEFAULT_MAX_POLLING_JITTER_MINUTES,
    MANUAL_SYNC_COOLDOWN_MINUTES,
    MANUAL_SYNC_COOLDOWN_SECONDS,
    DuePollingRunReport,
    SupplyAccountConflictError,
    SupplyAccountCooldownError,
    SupplyAccountCountryMismatchError,
    SupplyAccountCryptoError,
    SupplyAccountError,
    SupplyAccountNotFoundError,
    SupplyAccountNotification,
    SupplyAccountSyncResult,
    SupplyAccountValidationError,
    SupplyAccountView,
    compute_account_jitter_seconds,
    is_supply_account_due,
)
from app.services._supply_account_poller import execute_account_poll, run_due_connector_polls_impl

_UNSET: Any = object()


def _encrypt_validated_config(
    connector: BaseBillConnector, crypto: FieldCryptoService, config: Mapping[str, Any]
) -> tuple[str, dict[str, Any]]:
    try:
        normalized = connector.validate_config(config)
    except ConnectorConfigError as exc:
        raise SupplyAccountValidationError(str(exc)) from exc
    try:
        encrypted = crypto.encrypt_supply_config(normalized)
    except CryptoError as exc:
        raise SupplyAccountCryptoError(str(exc)) from exc
    return encrypted, connector.mask_config(normalized)


def _state_snapshot(acc: UtilitySupplyAccountRecord) -> dict[str, Any]:
    return {
        "supply_category": acc.supply_category,
        "polling_enabled": acc.polling_enabled,
        "polling_interval_hours": acc.polling_interval_hours,
        "last_status": acc.last_status,
        "consecutive_failures": acc.consecutive_failures,
        "notify_target_role": acc.notify_target_role,
        "notify_user_id": acc.notify_user_id,
    }


class SupplyAccountService:
    """Manages utility supply accounts, credential encryption, connector polling, and Silo notifications."""

    def __init__(
        self,
        *,
        ingestion_repo: IngestionRepositoryPort,
        building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort,
        crypto_service: FieldCryptoService | None = None,
        ingestion_service: IngestionService | None = None,
        connector_registry: BillConnectorRegistry | None = None,
        now_fn: Callable[[], datetime] | None = None,
        cooldown_seconds: int = MANUAL_SYNC_COOLDOWN_SECONDS,
        notify_callback: Callable[[SupplyAccountNotification], None] | None = None,
    ) -> None:
        self._ingestion_repo = ingestion_repo
        self._building_repo = building_repo
        self._iam_repo = iam_repo
        self._crypto = crypto_service
        self._ingestion_service = ingestion_service
        self._registry = connector_registry if connector_registry is not None else DEFAULT_CONNECTOR_REGISTRY
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utc_now
        self._cooldown_seconds = max(0, int(cooldown_seconds))
        self._notify_callback = notify_callback

    def _now(self) -> datetime:
        return _h.ensure_utc(self._now_fn())

    def _get_crypto(self) -> FieldCryptoService:
        if self._crypto is None:
            try:
                self._crypto = get_field_crypto_service()
            except CryptoError as exc:
                raise SupplyAccountCryptoError(str(exc)) from exc
        return self._crypto

    def _decrypt_and_mask(
        self, account: UtilitySupplyAccountRecord, *, connector: BaseBillConnector | None = None
    ) -> dict[str, Any]:
        if not account.identifier_config_enc:
            return {}
        resolved_connector = connector
        if resolved_connector is None:
            try:
                resolved_connector = self._registry.get(account.provider_code)
            except (UnknownBillConnectorError, ValueError):
                return {}
        try:
            decrypted = self._get_crypto().decrypt_supply_config(account.identifier_config_enc)
        except CryptoError as exc:
            raise SupplyAccountCryptoError(f"Failed to decrypt credentials for supply account {account.public_uuid}.") from exc
        return resolved_connector.mask_config(decrypted)

    def _to_view(
        self, account: UtilitySupplyAccountRecord, *, country_code: str, connector: BaseBillConnector | None = None
    ) -> SupplyAccountView:
        return SupplyAccountView(
            account=account, masked_config=self._decrypt_and_mask(account, connector=connector), country_code=country_code
        )

    def _append_audit(
        self,
        *,
        organization_id: int,
        action: str,
        entity_uuid: str,
        actor_user_id: int | None = None,
        ip_address: str | None = None,
        old_value_json: dict[str, Any] | None = None,
        new_value_json: dict[str, Any] | None = None,
    ) -> None:
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=organization_id,
                actor_user_id=actor_user_id,
                ip_address=ip_address,
                action=action,
                entity_type="utility_supply_account",
                entity_uuid=entity_uuid,
                old_value_json=old_value_json,
                new_value_json=new_value_json,
            )
        )

    def _get_or_404(self, organization_id: int, account_uuid: str) -> UtilitySupplyAccountRecord:
        cleaned = account_uuid.strip() if isinstance(account_uuid, str) else ""
        acc = self._ingestion_repo.get_supply_account_by_uuid(cleaned, organization_id=organization_id) if cleaned else None
        if acc is None:
            raise SupplyAccountNotFoundError("Supply account not found.")
        return acc

    def create_supply_account(
        self,
        *,
        organization_id: int,
        scope_type: str,
        scope_id: int,
        provider_code: str,
        config: Mapping[str, Any],
        supply_category: str | None = None,
        polling_enabled: bool = True,
        polling_interval_hours: int = DEFAULT_POLLING_INTERVAL_HOURS,
        notify_target_role: str | None = None,
        notify_user_id: int | None = None,
        actor_user_id: int | None = None,
        ip_address: str | None = None,
    ) -> SupplyAccountView:
        """Validate country/config, encrypt credentials with ``FieldCryptoService``, persist & audit."""
        clean_scope_type, clean_scope_id = _h.validate_scope_target(scope_type, scope_id)
        if not isinstance(polling_enabled, bool):
            raise SupplyAccountValidationError("polling_enabled must be a boolean.")
        interval = _h.validate_polling_interval(polling_interval_hours)
        _, resolved_role = _h.resolve_silo_and_notify_role(clean_scope_type, notify_target_role)

        building, country_code = _h.resolve_scope_building_and_country(
            building_repo=self._building_repo, organization_id=organization_id, scope_type=clean_scope_type, scope_id=clean_scope_id
        )
        connector = _h.resolve_connector_for_country(self._registry, provider_code, country_code=country_code)
        encrypted_cfg, masked = _encrypt_validated_config(connector, self._get_crypto(), config)
        category = _h.validate_supply_category(supply_category, default_category=connector.default_supply_category)
        validated_user_id = _h.validate_notify_user_in_silo(
            iam_repo=self._iam_repo, building_repo=self._building_repo, organization_id=organization_id,
            building=building, scope_type=clean_scope_type, scope_id=clean_scope_id,
            target_role=resolved_role, notify_user_id=notify_user_id, now=self._now(),
        )

        created = self._ingestion_repo.create_supply_account(
            UtilitySupplyAccountRecord(
                organization_id=organization_id, scope_type=clean_scope_type, scope_id=clean_scope_id,
                provider_code=connector.provider_code, supply_category=category, identifier_config_enc=encrypted_cfg,
                polling_enabled=polling_enabled, polling_interval_hours=interval,
                last_status="ok" if polling_enabled else "disabled", consecutive_failures=0,
                notify_target_role=resolved_role, notify_user_id=validated_user_id,
            )
        )
        self._append_audit(
            organization_id=organization_id, action="supply_account_created", entity_uuid=created.public_uuid,
            actor_user_id=actor_user_id, ip_address=ip_address,
            new_value_json={
                **_state_snapshot(created), "scope_type": created.scope_type, "scope_id": created.scope_id,
                "provider_code": created.provider_code, "country_code": country_code, "masked_config": masked,
            },
        )
        return SupplyAccountView(account=created, masked_config=masked, country_code=country_code)

    def get_supply_account(self, *, organization_id: int, account_uuid: str) -> SupplyAccountView:
        """Fetch a single supply account with masked configuration (never plaintext)."""
        acc = self._get_or_404(organization_id, account_uuid)
        _, country_code = _h.resolve_scope_building_and_country(
            building_repo=self._building_repo, organization_id=organization_id, scope_type=acc.scope_type, scope_id=acc.scope_id
        )
        return self._to_view(acc, country_code=country_code)

    def list_supply_accounts(
        self,
        *,
        organization_id: int,
        scope_type: str | None = None,
        scope_id: int | None = None,
        provider_code: str | None = None,
        polling_enabled: bool | None = None,
    ) -> list[SupplyAccountView]:
        """List supply accounts for an organization/scope with masked configurations."""
        if scope_id is not None and scope_type is None:
            raise SupplyAccountValidationError("scope_type is required when filtering by scope_id.")
        if scope_type is not None and scope_id is not None:
            _h.validate_scope_target(scope_type, scope_id)

        records = self._ingestion_repo.list_supply_accounts(
            organization_id, scope_type=scope_type, scope_id=scope_id, provider_code=provider_code, polling_enabled=polling_enabled
        )
        country_cache: dict[tuple[str, int], str] = {}
        views: list[SupplyAccountView] = []
        for rec in records:
            key = (rec.scope_type, rec.scope_id)
            if key not in country_cache:
                try:
                    _, country_cache[key] = _h.resolve_scope_building_and_country(
                        building_repo=self._building_repo, organization_id=organization_id, scope_type=rec.scope_type, scope_id=rec.scope_id
                    )
                except SupplyAccountError:
                    country_cache[key] = "GR"
            views.append(self._to_view(rec, country_code=country_cache[key]))
        return views

    def update_supply_account(
        self,
        *,
        organization_id: int,
        account_uuid: str,
        config: Mapping[str, Any] | None = None,
        supply_category: str | None = None,
        polling_enabled: bool | None = None,
        polling_interval_hours: int | None = None,
        notify_target_role: str | None = _UNSET,
        notify_user_id: int | None = _UNSET,
        actor_user_id: int | None = None,
        ip_address: str | None = None,
    ) -> SupplyAccountView:
        """Update supply account settings/credentials with country guard, encryption & audit logs."""
        existing = self._get_or_404(organization_id, account_uuid)
        building, country_code = _h.resolve_scope_building_and_country(
            building_repo=self._building_repo, organization_id=organization_id, scope_type=existing.scope_type, scope_id=existing.scope_id
        )
        connector = _h.resolve_connector_for_country(self._registry, existing.provider_code, country_code=country_code)

        new_enc, credentials_rotated, new_masked = existing.identifier_config_enc, False, None
        if config is not None:
            new_enc, new_masked = _encrypt_validated_config(connector, self._get_crypto(), config)
            credentials_rotated = True

        new_category = (
            _h.validate_supply_category(supply_category, default_category=connector.default_supply_category)
            if supply_category is not None
            else existing.supply_category
        )
        if polling_enabled is not None and not isinstance(polling_enabled, bool):
            raise SupplyAccountValidationError("polling_enabled must be a boolean.")
        new_polling_enabled = existing.polling_enabled if polling_enabled is None else polling_enabled
        new_interval = _h.validate_polling_interval(polling_interval_hours) if polling_interval_hours is not None else existing.polling_interval_hours

        role_input = existing.notify_target_role if notify_target_role is _UNSET else notify_target_role
        _, new_role = _h.resolve_silo_and_notify_role(existing.scope_type, role_input)
        user_input = existing.notify_user_id if notify_user_id is _UNSET else notify_user_id
        new_notify_user = _h.validate_notify_user_in_silo(
            iam_repo=self._iam_repo, building_repo=self._building_repo, organization_id=organization_id,
            building=building, scope_type=existing.scope_type, scope_id=existing.scope_id,
            target_role=new_role, notify_user_id=user_input, now=self._now(),
        )

        new_status, new_failures = existing.last_status, existing.consecutive_failures
        if not new_polling_enabled:
            new_status = "disabled"
        elif not existing.polling_enabled and new_polling_enabled:
            if new_status in ("disabled", "blocked_captcha") or new_failures >= AUTO_PAUSE_FAILURE_THRESHOLD:
                new_status = "ok"
            new_failures = 0

        updated = self._ingestion_repo.update_supply_account(
            replace(
                existing, supply_category=new_category, identifier_config_enc=new_enc,
                polling_enabled=new_polling_enabled, polling_interval_hours=new_interval,
                last_status=new_status, consecutive_failures=new_failures,
                notify_target_role=new_role, notify_user_id=new_notify_user,
            ),
            organization_id=organization_id,
        )
        if updated is None:
            raise SupplyAccountNotFoundError("Supply account not found.")

        resolved_masked = new_masked if new_masked is not None else self._decrypt_and_mask(updated, connector=connector)
        self._append_audit(
            organization_id=organization_id, action="supply_account_updated", entity_uuid=updated.public_uuid,
            actor_user_id=actor_user_id, ip_address=ip_address,
            old_value_json=_state_snapshot(existing),
            new_value_json={**_state_snapshot(updated), "credentials_rotated": credentials_rotated, "masked_config": resolved_masked},
        )
        if credentials_rotated:
            self._append_audit(
                organization_id=organization_id, action="supply_account_credentials_rotated", entity_uuid=updated.public_uuid,
                actor_user_id=actor_user_id, ip_address=ip_address, new_value_json={"masked_config": resolved_masked},
            )
        if existing.polling_enabled and not updated.polling_enabled:
            self._append_audit(
                organization_id=organization_id, action="supply_account_disabled", entity_uuid=updated.public_uuid,
                actor_user_id=actor_user_id, ip_address=ip_address,
                old_value_json={"polling_enabled": True, "last_status": existing.last_status},
                new_value_json={"polling_enabled": False, "last_status": updated.last_status},
            )
        return SupplyAccountView(account=updated, masked_config=resolved_masked, country_code=country_code)

    def unpause_supply_account(
        self, *, organization_id: int, account_uuid: str, actor_user_id: int | None = None, ip_address: str | None = None
    ) -> SupplyAccountView:
        """Re-enable a paused/blocked supply account, resetting ``consecutive_failures=0`` & auditing."""
        existing = self._get_or_404(organization_id, account_uuid)
        _, country_code = _h.resolve_scope_building_and_country(
            building_repo=self._building_repo, organization_id=organization_id, scope_type=existing.scope_type, scope_id=existing.scope_id
        )
        connector = _h.resolve_connector_for_country(self._registry, existing.provider_code, country_code=country_code)
        updated = self._ingestion_repo.update_supply_account(
            replace(existing, polling_enabled=True, last_status="ok", consecutive_failures=0), organization_id=organization_id
        )
        if updated is None:
            raise SupplyAccountNotFoundError("Supply account not found.")

        self._append_audit(
            organization_id=organization_id, action="supply_account_unpaused", entity_uuid=updated.public_uuid,
            actor_user_id=actor_user_id, ip_address=ip_address,
            old_value_json={"polling_enabled": existing.polling_enabled, "last_status": existing.last_status, "consecutive_failures": existing.consecutive_failures},
            new_value_json={"polling_enabled": True, "last_status": "ok", "consecutive_failures": 0},
        )
        return self._to_view(updated, country_code=country_code, connector=connector)

    def delete_supply_account(
        self, *, organization_id: int, account_uuid: str, actor_user_id: int | None = None, ip_address: str | None = None
    ) -> bool:
        """Delete a supply account within the organization and record an immutable audit entry."""
        existing = self._get_or_404(organization_id, account_uuid)
        if not self._ingestion_repo.delete_supply_account(existing.public_uuid, organization_id=organization_id):
            raise SupplyAccountNotFoundError("Supply account not found.")

        self._append_audit(
            organization_id=organization_id, action="supply_account_deleted", entity_uuid=existing.public_uuid,
            actor_user_id=actor_user_id, ip_address=ip_address,
            old_value_json={
                "scope_type": existing.scope_type, "scope_id": existing.scope_id,
                "provider_code": existing.provider_code, "supply_category": existing.supply_category,
            },
        )
        return True

    def sync_supply_account(
        self,
        *,
        organization_id: int,
        account_uuid: str,
        manual: bool = True,
        actor_user_id: int | None = None,
        ip_address: str | None = None,
    ) -> SupplyAccountSyncResult:
        """Poll a supply account, enforce 15m manual cooldown, ingest attachments & apply state machine."""
        if self._ingestion_service is None:
            raise SupplyAccountError("IngestionService is required to sync supply accounts.")

        account = self._get_or_404(organization_id, account_uuid)
        if not account.polling_enabled or account.last_status in ("disabled", "blocked_captcha") or account.is_auto_paused:
            raise SupplyAccountConflictError(f"Supply account {account.public_uuid} is paused or disabled; unpause before syncing.")

        now = self._now()
        if manual:
            _h.check_manual_sync_cooldown(account.last_checked_at, now=now, cooldown_seconds=self._cooldown_seconds)

        building, country_code = _h.resolve_scope_building_and_country(
            building_repo=self._building_repo, organization_id=organization_id, scope_type=account.scope_type, scope_id=account.scope_id
        )
        connector = _h.resolve_connector_for_country(self._registry, account.provider_code, country_code=country_code)
        if not account.identifier_config_enc:
            raise SupplyAccountValidationError("Supply account has no encrypted credentials configured.")

        return execute_account_poll(
            account=account, building=building, country_code=country_code, connector=connector,
            crypto=self._get_crypto(), ingestion_service=self._ingestion_service,
            ingestion_repo=self._ingestion_repo, building_repo=self._building_repo, iam_repo=self._iam_repo,
            append_audit_fn=self._append_audit, manual=manual, now=now,
            actor_user_id=actor_user_id, ip_address=ip_address, notify_callback=self._notify_callback,
        )


def run_due_connector_polls(
    session_factory: Callable[[], Any],
    *,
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
    return run_due_connector_polls_impl(
        session_factory, service_cls=SupplyAccountService, now=now, crypto_service=crypto_service,
        connector_registry=connector_registry, ocr_provider=ocr_provider, data_dir=data_dir,
        max_jitter_minutes=max_jitter_minutes, jitter_fn=jitter_fn, notify_callback=notify_callback,
    )


__all__ = [
    "DEFAULT_MAX_POLLING_JITTER_MINUTES",
    "DuePollingRunReport",
    "MANUAL_SYNC_COOLDOWN_MINUTES",
    "MANUAL_SYNC_COOLDOWN_SECONDS",
    "SupplyAccountConflictError",
    "SupplyAccountCooldownError",
    "SupplyAccountCountryMismatchError",
    "SupplyAccountCryptoError",
    "SupplyAccountError",
    "SupplyAccountNotFoundError",
    "SupplyAccountNotification",
    "SupplyAccountService",
    "SupplyAccountSyncResult",
    "SupplyAccountValidationError",
    "SupplyAccountView",
    "compute_account_jitter_seconds",
    "is_supply_account_due",
    "run_due_connector_polls",
]
