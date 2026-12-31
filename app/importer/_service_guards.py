"""Security guardrails, Silo authorization, IBAN roundtrip protection, and Preview TTL store.

Used by `WorkbookImportService` to enforce:
- `Org_Admin` vs `Building_Admin` (Single-Building Replace only) vs `Unit_Owner`/`Property_Manager` (`OWNERSHIP_SILO`) vs `Tenant` (blocked)
- Zero Enumeration error messages for unauthorized/missing building or apartment keys
- IBAN / ΑΦΜ round-trip protection (masked values preserve DB ciphertext; real changes require 2FA step-up)
- Dry-Run Preview Token (10-minute TTL) + deterministic DB State Hash
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from app.domain.iam import IamOrganizationRecord, IamUserRecord
from app.iam.crypto import FieldCryptoService, normalize_iban
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.importer.readers import ImporterError
from app.importer.schema import (
    AMBIGUOUS_RENT_TARGET_MESSAGE,
    SHEET_ALLOCATION_PROFILES,
    SHEET_APARTMENTS_OWNERS,
    SHEET_BUILDINGS,
    SHEET_CARRYOVERS,
    SHEET_EXPENSE_BILLS,
    SHEET_LEASES,
    SHEET_OCCUPANCY_PERIODS,
    SHEET_OIL_MEASUREMENTS,
    SHEET_OIL_PURCHASES,
    SHEET_OIL_SETTLEMENTS,
    SHEET_PAYMENTS,
    ImportWarning,
    WorkbookBundle,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort

ZERO_ENUMERATION_ERROR_MSG = "Μη έγκυρος ή μη εξουσιοδοτημένος κωδικός διαμερίσματος/κτηρίου"
PREVIEW_TOKEN_TTL_SECONDS = 600  # 10 minutes
VALID_IMPORT_STRATEGIES: frozenset[str] = frozenset({"append_upsert", "replace_scope"})
OWNER_IMPORT_ROLES: frozenset[str] = frozenset({"unit_owner", "co_owner", "property_manager"})
FORBIDDEN_IMPORT_ROLES: frozenset[str] = frozenset(
    {"tenant", "co_tenant", "accountant", "agent", "field_staff"}
)
_SENSITIVE_ID_KEYS: tuple[str, ...] = ("afm", "αφμ", "tax_id", "tin", "vat", "iban")


class ImportAuthorizationError(ImporterError):
    """Raised when an actor is not permitted to perform the requested import operation."""

    http_status: int = 403


class ImportSecurityError(ImporterError):
    """Raised when a security guardrail (e.g. 2FA step-up for IBAN change) blocks the import."""

    http_status: int = 403


class ImportValidationError(ImporterError):
    """Raised when the workbook fails structural, scope, or referential validation."""

    http_status: int = 400


class PreviewTokenError(ImporterError):
    """Raised when a dry-run preview token is missing, unknown, expired, or mismatched."""

    http_status: int = 400


class StalePreviewTokenError(PreviewTokenError):
    """Raised when database state changed between preview() and commit()."""

    http_status: int = 409


@dataclass(frozen=True, slots=True)
class ImportScope:
    """Target scope and security context for a workbook import operation."""

    import_strategy: str = "append_upsert"  # append_upsert | replace_scope
    target_building_uuid: str | None = None
    step_up_2fa_verified: bool = False
    create_owner_users: bool = False

    def __post_init__(self) -> None:
        if self.import_strategy not in VALID_IMPORT_STRATEGIES:
            raise ImportValidationError(
                f"Μη υποστηριζόμενη στρατηγική εισαγωγής '{self.import_strategy}' "
                f"(επιτρέπονται: {sorted(VALID_IMPORT_STRATEGIES)})."
            )
        if self.create_owner_users and (
            self.import_strategy != "append_upsert" or self.target_building_uuid is not None
        ):
            raise ImportValidationError(
                "Η δημιουργία λογαριασμών ιδιοκτητών απαιτεί συγχώνευση σε επίπεδο οργανισμού."
            )


@dataclass(frozen=True, slots=True)
class AuthorizedImportContext:
    """Resolved actor, organization, and Silo boundaries authorized for an import."""

    org: IamOrganizationRecord
    user: IamUserRecord
    role: str
    allowed_building_uuids: frozenset[str] | None  # None => all buildings in org (Org_Admin)
    allowed_apartment_uuids: frozenset[str] | None  # None => all apartments in allowed buildings
    ownership_silo_only: bool = False


@dataclass(frozen=True, slots=True)
class PreviewTokenRecord:
    """In-memory record binding a dry-run preview token to actor, scope, and DB state hash."""

    token: str
    expires_at: datetime
    state_hash: str
    organization_uuid: str
    user_uuid: str
    active_role: str
    import_strategy: str
    target_building_uuid: str | None
    create_owner_users: bool


class PreviewTokenStore:
    """TTL-enforced store for dry-run import preview tokens (10-minute default TTL)."""

    def __init__(self, ttl_seconds: int = PREVIEW_TOKEN_TTL_SECONDS) -> None:
        self._ttl_seconds = ttl_seconds
        self._tokens: dict[str, PreviewTokenRecord] = {}

    def issue(
        self,
        *,
        state_hash: str,
        actor: ActorContext,
        scope: ImportScope,
        now: datetime,
    ) -> PreviewTokenRecord:
        self._prune_expired(now)
        token = secrets.token_urlsafe(32)
        record = PreviewTokenRecord(
            token=token,
            expires_at=now + timedelta(seconds=self._ttl_seconds),
            state_hash=state_hash,
            organization_uuid=actor.organization_uuid,
            user_uuid=actor.user_uuid or "",
            active_role=actor.active_role,
            import_strategy=scope.import_strategy,
            target_building_uuid=scope.target_building_uuid,
            create_owner_users=scope.create_owner_users,
        )
        self._tokens[token] = record
        return record

    def validate(
        self,
        token: str,
        *,
        current_state_hash: str,
        actor: ActorContext,
        scope: ImportScope,
        now: datetime,
    ) -> PreviewTokenRecord:
        record = self._tokens.get(token)
        if record is None:
            raise PreviewTokenError("Μη έγκυρο ή ήδη χρησιμοποιημένο preview_token.")
        if now > record.expires_at:
            self._tokens.pop(token, None)
            raise PreviewTokenError("Το preview_token έχει λήξει (TTL 10 λεπτά). Εκτελέστε νέο preview.")
        if (
            record.organization_uuid != actor.organization_uuid
            or record.user_uuid != (actor.user_uuid or "")
            or record.active_role != actor.active_role
            or record.import_strategy != scope.import_strategy
            or record.target_building_uuid != scope.target_building_uuid
            or record.create_owner_users != scope.create_owner_users
        ):
            raise PreviewTokenError("Το preview_token δεν αντιστοιχεί στον τρέχοντα χρήστη ή scope.")
        if record.state_hash != current_state_hash:
            raise StalePreviewTokenError(
                "Τα δεδομένα της βάσης άλλαξαν μετά το preview. Εκτελέστε νέο preview πριν την επιβεβαίωση."
            )
        return record

    def consume(self, token: str) -> None:
        self._tokens.pop(token, None)

    def _prune_expired(self, now: datetime) -> None:
        expired = [tok for tok, rec in self._tokens.items() if now > rec.expires_at]
        for tok in expired:
            self._tokens.pop(tok, None)


def is_masked_secret(value: str | None) -> bool:
    """Return True if a spreadsheet secret cell is empty or masked (`****`)."""
    if value is None:
        return True
    stripped = value.strip()
    return not stripped or ("*" in stripped)


def resolve_iban_update(
    incoming_iban: str | None,
    existing_encrypted: str | None,
    existing_hmac: str | None,
    *,
    step_up_2fa_verified: bool,
    crypto_service: FieldCryptoService | None,
) -> tuple[str | None, str | None]:
    """Preserve existing encrypted IBAN when masked; block real IBAN changes unless 2FA step-up is set."""
    if is_masked_secret(incoming_iban):
        return existing_encrypted, existing_hmac

    assert incoming_iban is not None
    try:
        normalized = normalize_iban(incoming_iban)
    except ValueError as exc:
        raise ImportValidationError(f"Μη έγκυρη μορφή IBAN: {exc}") from exc

    if existing_encrypted and crypto_service is not None:
        try:
            if normalize_iban(crypto_service.decrypt_iban(existing_encrypted)) == normalized:
                return existing_encrypted, existing_hmac
        except Exception:
            pass

    if not step_up_2fa_verified:
        raise ImportSecurityError(
            "Η προσθήκη ή αλλαγή πραγματικού IBAN μέσω Excel απαιτεί επιβεβαίωση 2FA step-up."
        )
    if crypto_service is None:
        raise ImportSecurityError(
            "Απαιτείται ενεργή υπηρεσία κρυπτογράφησης (FieldCryptoService) για αποθήκευση IBAN."
        )
    return crypto_service.encrypt_iban(normalized), crypto_service.compute_iban_hmac(normalized)


def merge_masked_identifiers(
    incoming: dict[str, Any],
    existing: dict[str, Any] | None,
) -> dict[str, Any]:
    """Preserve existing ΑΦΜ/TIN/IBAN entries in metadata dicts when incoming values are masked."""
    if not existing:
        return dict(incoming)
    merged = dict(incoming)
    for key, val in list(merged.items()):
        key_lower = str(key).lower()
        if any(tok in key_lower for tok in _SENSITIVE_ID_KEYS):
            if isinstance(val, str) and "*" in val and key in existing:
                merged[key] = existing[key]
    return merged


def _fmt_dec(value: Decimal | None) -> str:
    """Normalize optional Decimal values to 4 decimal places regardless of ORM identity-map caching."""
    return "None" if value is None else f"{value:.4f}"


def compute_scope_state_hash(
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    organization_id: int,
    *,
    target_building_uuid: str | None = None,
    finance_repo: FinanceLedgerRepositoryPort | None = None,
) -> str:
    """Compute a deterministic SHA-256 fingerprint of current DB state within the target scope."""
    buildings = building_repo.list_buildings(organization_id=organization_id, active_only=False)
    if target_building_uuid is not None:
        buildings = [b for b in buildings if b.public_uuid == target_building_uuid]

    snapshot: list[dict[str, Any]] = []
    for bld in sorted(buildings, key=lambda x: x.public_uuid):
        assert bld.id is not None
        apts = building_repo.list_apartments_for_building(
            bld.id, organization_id=organization_id, active_only=False
        )
        apt_snaps = []
        for apt in sorted(apts, key=lambda x: x.public_uuid):
            assert apt.id is not None
            owners = building_repo.list_unit_owners_for_apartment(
                apt.id, organization_id=organization_id, active_only=False
            )
            leases = building_repo.list_leases_for_apartment(apt.id, organization_id=organization_id)
            apt_snaps.append(
                {
                    "u": apt.public_uuid,
                    "n": apt.name,
                    "owners": sorted(
                        (o.public_uuid, o.owner_name, _fmt_dec(o.ownership_share_pct), o.payout_iban_hmac,
                         o.user_id, o.is_active, str(o.valid_from), str(o.valid_to),
                         o.contact_email, o.contact_phone, o.postal_address, o.preferred_delivery)
                        for o in owners
                    ),
                    "leases": sorted(
                        (l.public_uuid, l.tenant_name, str(l.start_date), _fmt_dec(l.monthly_rent), l.is_active)
                        for l in leases
                    ),
                }
            )
        apartment_uuid_by_id = {apt.id: apt.public_uuid for apt in apts if apt.id is not None}
        profiles = building_repo.list_allocation_profiles_for_building(
            bld.id, organization_id=organization_id
        )
        submeters = building_repo.list_submeters_for_building(
            bld.id, organization_id=organization_id, active_only=False
        )
        meter_readings = building_repo.list_meter_readings_for_building(
            bld.id, organization_id=organization_id
        )
        bills = ledger_repo.list_expense_bills(bld.id, organization_id=organization_id)
        payments = ledger_repo.list_payments(bld.id, organization_id=organization_id)
        purchases = building_repo.list_oil_purchases(bld.id, organization_id=organization_id)
        balances = building_repo.list_oil_tank_balances(bld.id, organization_id=organization_id)
        purchase_shares = building_repo.list_oil_purchase_allocations_for_purchases(
            [p.id for p in purchases if p.id is not None], organization_id=organization_id,
        )
        expense_shares = ledger_repo.list_expense_allocations(
            expense_bill_ids=[b.id for b in bills if b.id is not None], organization_id=organization_id,
        )
        settlements = building_repo.list_oil_tank_settlements(organization_id=organization_id, building_id=bld.id)
        reserve = building_repo.list_reserve_fund_entries(organization_id=organization_id, building_id=bld.id)
        stmts = ledger_repo.list_statements_for_building(bld.id, organization_id=organization_id)
        snapshot.append(
            {
                "u": bld.public_uuid,
                "n": bld.name,
                "a": bld.address,
                "ih": bld.iban_hmac,
                "post_issue_correction_mode": bld.post_issue_correction_mode,
                "occupancy_periods": sorted(
                    (p.public_uuid, p.apartment_id, str(p.valid_from), str(p.valid_to), p.status,
                     p.occupant_display_name, p.contact_email, p.contact_phone, p.postal_address,
                     p.preferred_delivery, p.notes)
                    for p in building_repo.list_occupancy_periods_for_building(bld.id, organization_id=organization_id)
                ),
                "apts": apt_snaps,
                "profiles": sorted(
                    (
                        profile.public_uuid,
                        profile.name,
                        profile.code,
                        profile.allocation_method,
                        _fmt_dec(profile.closed_unit_owner_pct),
                        profile.is_default,
                        sorted(
                            (
                                apartment_uuid_by_id.get(share.apartment_id, str(share.apartment_id)),
                                _fmt_dec(share.share_value),
                            )
                            for share in profile.shares
                        ),
                    )
                    for profile in profiles
                ),
                "bills": sorted(
                    (b.public_uuid, b.title, b.billing_year, b.billing_month, _fmt_dec(b.amount_base),
                     b.collection_mode, b.status, b.silo, b.beneficiary_type)
                    for b in bills
                ),
                "payments": sorted(
                    (p.public_uuid, str(p.payment_date), _fmt_dec(p.amount_base), p.verification_status)
                    for p in payments
                ),
                "oil_p": sorted((op.public_uuid, str(op.purchase_date), _fmt_dec(op.total_cost)) for op in purchases),
                "oil_b": sorted((ot.public_uuid, str(ot.measured_at), _fmt_dec(ot.liters)) for ot in balances),
                "submeters": sorted(
                    (m.public_uuid, m.meter_code, _fmt_dec(m.initial_reading), m.is_active)
                    for m in submeters
                ),
                "submeter_participants": sorted(
                    (pt.public_uuid, p.public_uuid, apartment_uuid_by_id.get(pt.apartment_id, str(pt.apartment_id)), pt.is_active)
                    for p in profiles
                    for pt in p.participants
                ),
                "meter_readings": sorted(
                    (r.public_uuid, str(r.reading_date), r.reading_type, _fmt_dec(r.current_reading), r.is_frozen)
                    for r in meter_readings
                ),
                "oil_ledger": [
                    sorted((row.public_uuid, str(row.updated_at)) for row in rows)
                    for rows in (purchase_shares, expense_shares, settlements, reserve)
                ],
                "stmts": sorted((s.public_uuid, s.year, s.month, _fmt_dec(s.total_amount), s.status) for s in stmts),
            }
        )

    finance_snap: dict[str, Any] = {}
    if finance_repo is not None:
        sources = finance_repo.list_credit_sources(
            organization_id=organization_id, include_restricted=True
        )
        src_ids = tuple(s.id for s in sources if s.id is not None)
        entries = finance_repo.list_credit_entries(
            organization_id=organization_id, credit_source_ids=src_ids
        ) if src_ids else []
        inter_silo = finance_repo.list_inter_silo_settlements(organization_id=organization_id)
        advances = finance_repo.list_advance_requests(organization_id=organization_id)
        adv_settles = finance_repo.list_advance_settlements(organization_id=organization_id)
        finance_snap = {
            "credit_sources": sorted(
                (s.public_uuid, s.source_type, s.currency, _fmt_dec(s.original_amount), s.is_restricted)
                for s in sources
            ),
            "credit_entries": sorted(
                (e.public_uuid, e.entry_type, e.currency, _fmt_dec(e.amount))
                for e in entries
            ),
            "inter_silo": sorted(
                (i.public_uuid, i.from_silo, i.to_silo, i.currency, _fmt_dec(i.amount), i.cash_status)
                for i in inter_silo
            ),
            "advances": sorted(
                (a.public_uuid, a.status, a.currency, _fmt_dec(a.total_requested), str(a.updated_at))
                for a in advances
            ),
            "advance_settlements": sorted(
                (s.public_uuid, s.currency, _fmt_dec(s.actual_total_amount), _fmt_dec(s.collected_total_amount))
                for s in adv_settles
            ),
        }

    payload = json.dumps(
        {"org": organization_id, "scope": target_building_uuid, "b": snapshot, "f": finance_snap},
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def authorize_import_actor(
    actor: ActorContext,
    scope: ImportScope,
    *,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    now: datetime,
) -> AuthorizedImportContext:
    """Enforce Org_Admin vs Building_Admin vs Unit_Owner/Property_Manager vs Tenant import rules."""
    if actor.is_magic_link:
        raise ImportAuthorizationError("Δεν επιτρέπεται εισαγωγή δεδομένων μέσω Magic Link.")

    role = "org_admin" if actor.has_role("org_admin") else actor.active_role.strip().lower()
    if scope.create_owner_users and role != "org_admin":
        raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)
    if role in FORBIDDEN_IMPORT_ROLES:
        raise ImportAuthorizationError("Ο ρόλος σας δεν επιτρέπει εισαγωγή δεδομένων.")

    org = iam_repo.get_organization_by_uuid(actor.organization_uuid)
    if org is None or org.id is None or not org.is_active:
        raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)

    user = iam_repo.get_user_by_uuid(actor.user_uuid or "")
    if user is None or user.id is None or not user.is_active:
        raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)

    active_roles = [
        r
        for r in iam_repo.list_active_user_roles(user.id, organization_id=org.id, as_of=now)
        if r.role == role and not r.is_read_only
    ]
    if not active_roles:
        raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)

    policy = SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)

    if role in {"org_admin", "building_admin"}:
        is_org_admin = any(r.scope_type == "organization" for r in active_roles)
        if role == "org_admin" and not is_org_admin:
            raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)
        if is_org_admin:
            if scope.target_building_uuid is not None:
                bld = building_repo.get_building_by_uuid(
                    scope.target_building_uuid, organization_id=org.id
                )
                if bld is None:
                    raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)
                return AuthorizedImportContext(
                    org=org,
                    user=user,
                    role=role,
                    allowed_building_uuids=frozenset({bld.public_uuid}),
                    allowed_apartment_uuids=None,
                    ownership_silo_only=False,
                )
            return AuthorizedImportContext(
                org=org,
                user=user,
                role=role,
                allowed_building_uuids=None,
                allowed_apartment_uuids=None,
                ownership_silo_only=False,
            )

        if scope.import_strategy == "replace_scope" and not scope.target_building_uuid:
            raise ImportAuthorizationError(
                "Ο διαχειριστής κτηρίου επιτρέπεται να εκτελεί replace_scope μόνο για ένα συγκεκριμένο κτήριο."
            )
        all_buildings = building_repo.list_buildings(organization_id=org.id, active_only=False)
        permitted_bld_uuids: set[str] = set()
        for bld in all_buildings:
            try:
                policy.evaluate(
                    actor,
                    DataSilo.BUILDING_SILO,
                    PolicyTarget(building_uuid=bld.public_uuid),
                    AccessMode.WRITE,
                    as_of=now,
                )
                permitted_bld_uuids.add(bld.public_uuid)
            except SiloAccessDeniedError:
                continue

        if scope.target_building_uuid is not None:
            if scope.target_building_uuid not in permitted_bld_uuids:
                raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)
            permitted_bld_uuids = {scope.target_building_uuid}

        return AuthorizedImportContext(
            org=org,
            user=user,
            role=role,
            allowed_building_uuids=frozenset(permitted_bld_uuids),
            allowed_apartment_uuids=None,
            ownership_silo_only=False,
        )

    if role in OWNER_IMPORT_ROLES:
        if scope.import_strategy == "replace_scope":
            raise ImportAuthorizationError(
                "Ο ρόλος ιδιοκτήτη/διαχειριστή ακινήτου δεν επιτρέπεται να εκτελεί replace_scope."
            )
        all_buildings = building_repo.list_buildings(organization_id=org.id, active_only=False)
        permitted_apts: set[str] = set()
        permitted_blds: set[str] = set()
        for bld in all_buildings:
            assert bld.id is not None
            if scope.target_building_uuid and bld.public_uuid != scope.target_building_uuid:
                continue
            for apt in building_repo.list_apartments_for_building(
                bld.id, organization_id=org.id, active_only=False
            ):
                try:
                    policy.evaluate(
                        actor,
                        DataSilo.OWNERSHIP_SILO,
                        PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid),
                        AccessMode.WRITE,
                        as_of=now,
                    )
                    permitted_apts.add(apt.public_uuid)
                    permitted_blds.add(bld.public_uuid)
                except SiloAccessDeniedError:
                    continue
        if scope.target_building_uuid and scope.target_building_uuid not in permitted_blds:
            raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)
        return AuthorizedImportContext(
            org=org,
            user=user,
            role=role,
            allowed_building_uuids=frozenset(permitted_blds),
            allowed_apartment_uuids=frozenset(permitted_apts),
            ownership_silo_only=True,
        )

    raise ImportAuthorizationError("Ο ρόλος σας δεν επιτρέπει εισαγωγή δεδομένων.")


def validate_bundle_silo_and_iban(
    bundle: WorkbookBundle,
    auth_ctx: AuthorizedImportContext,
    scope: ImportScope,
    *,
    building_repo: BuildingRepositoryPort,
    crypto_service: FieldCryptoService | None,
) -> list[ImportWarning]:
    """Validate every row against Silo/Zero-Enumeration boundaries and IBAN 2FA step-up rules."""
    warnings: list[ImportWarning] = []
    assert auth_ctx.org.id is not None
    org_buildings = building_repo.list_buildings(organization_id=auth_ctx.org.id, active_only=False)

    bld_by_uuid = {b.public_uuid: b for b in org_buildings}
    bld_by_key = {(b.address.strip() or b.name.strip()): b for b in org_buildings}
    apt_by_key: dict[tuple[str, str], str] = {}  # (b_key, apt_name) -> apt_uuid
    owner_by_key: dict[tuple[str, str, str], str | None] = {}
    for bld in org_buildings:
        assert bld.id is not None
        b_key = bld.address.strip() or bld.name.strip()
        for apt in building_repo.list_apartments_for_building(
            bld.id, organization_id=auth_ctx.org.id, active_only=False
        ):
            assert apt.id is not None
            apt_by_key[(b_key, apt.name)] = apt.public_uuid
            for own in building_repo.list_unit_owners_for_apartment(
                apt.id, organization_id=auth_ctx.org.id, active_only=False
            ):
                owner_by_key[(b_key, apt.name, own.owner_name)] = own.payout_iban_encrypted

    def _is_building_allowed(b_addr: str, b_uuid: str | None = None) -> bool:
        if auth_ctx.allowed_building_uuids is None:
            return True
        matched = bld_by_uuid.get(b_uuid) if b_uuid else None
        if matched is None:
            matched = bld_by_key.get(b_addr)
        if matched is None:
            return False
        return matched.public_uuid in auth_ctx.allowed_building_uuids

    def _is_apartment_allowed(b_addr: str, apt_name: str, apt_uuid: str | None = None) -> bool:
        if not _is_building_allowed(b_addr):
            return False
        if auth_ctx.allowed_apartment_uuids is None:
            return True
        resolved_uuid = apt_uuid or apt_by_key.get((b_addr, apt_name))
        return resolved_uuid is not None and resolved_uuid in auth_ctx.allowed_apartment_uuids

    def _add_zero_enum_error(sheet: str, row_num: int) -> None:
        warnings.append(
            ImportWarning(
                sheet_name=sheet,
                row_number=row_num,
                code="unauthorized_scope",
                severity="error",
                message=ZERO_ENUMERATION_ERROR_MSG,
            )
        )

    def _add_building_scope_error(sheet: str, row_num: int) -> None:
        if auth_ctx.role == "org_admin" and scope.target_building_uuid is not None:
            warnings.append(ImportWarning(
                sheet_name=sheet, row_number=row_num, code="building_scope_mismatch",
                severity="error",
                message="Η εγγραφή είναι εκτός του επιλεγμένου κτηρίου. "
                        "Επιλέξτε «Όλα τα προσβάσιμα ακίνητα» και εκτελέστε νέα προεπισκόπηση.",
            ))
        else:
            _add_zero_enum_error(sheet, row_num)

    for idx, b_row in enumerate(bundle.buildings, start=2):
        b_key = b_row.address.strip() or b_row.name.strip()
        if auth_ctx.ownership_silo_only or not _is_building_allowed(b_key, b_row.public_uuid):
            _add_building_scope_error(SHEET_BUILDINGS, idx)
            continue
        if not is_masked_secret(b_row.iban_masked):
            existing_bld = (
                bld_by_uuid.get(b_row.public_uuid) if b_row.public_uuid else None
            ) or bld_by_key.get(b_key)
            try:
                resolve_iban_update(
                    b_row.iban_masked,
                    existing_bld.iban_encrypted if existing_bld else None,
                    existing_bld.iban_hmac if existing_bld else None,
                    step_up_2fa_verified=scope.step_up_2fa_verified,
                    crypto_service=crypto_service,
                )
            except ImporterError as exc:
                warnings.append(
                    ImportWarning(
                        sheet_name=SHEET_BUILDINGS,
                        row_number=idx,
                        column_name="IBAN (Masked)",
                        code="iban_step_up_required",
                        severity="error",
                        message=str(exc),
                    )
                )

    for idx, apt_row in enumerate(bundle.apartments, start=2):
        if not _is_apartment_allowed(apt_row.building_address, apt_row.name, apt_row.public_uuid):
            _add_building_scope_error(SHEET_APARTMENTS_OWNERS, idx)

    for idx, own_row in enumerate(bundle.owners, start=2):
        if not _is_apartment_allowed(own_row.building_address, own_row.apartment_name):
            _add_building_scope_error(SHEET_APARTMENTS_OWNERS, idx)
            continue
        if not is_masked_secret(own_row.payout_iban_masked):
            existing_enc = owner_by_key.get(
                (own_row.building_address, own_row.apartment_name, own_row.owner_name)
            )
            try:
                resolve_iban_update(
                    own_row.payout_iban_masked,
                    existing_enc,
                    None,
                    step_up_2fa_verified=scope.step_up_2fa_verified,
                    crypto_service=crypto_service,
                )
            except ImporterError as exc:
                warnings.append(
                    ImportWarning(
                        sheet_name=SHEET_APARTMENTS_OWNERS,
                        row_number=idx,
                        column_name="IBAN Πληρωμής (Masked)",
                        code="iban_step_up_required",
                        severity="error",
                        message=str(exc),
                    )
                )

    for idx, period in enumerate(bundle.occupancy_periods, start=2):
        if auth_ctx.ownership_silo_only or not _is_apartment_allowed(period.building_address, period.apartment_name):
            _add_building_scope_error(SHEET_OCCUPANCY_PERIODS, idx)

    for idx, lease_row in enumerate(bundle.leases, start=2):
        if not _is_apartment_allowed(lease_row.building_address, lease_row.apartment_name):
            _add_building_scope_error(SHEET_LEASES, idx)

    for idx, share_row in enumerate(bundle.allocation_shares, start=2):
        if auth_ctx.ownership_silo_only or not _is_building_allowed(share_row.building_address):
            _add_building_scope_error(SHEET_ALLOCATION_PROFILES, idx)

    for idx, eb_row in enumerate(bundle.expense_bills, start=2):
        if auth_ctx.ownership_silo_only:
            if not eb_row.apartment_name and not eb_row.apartment_uuid:
                _add_zero_enum_error(SHEET_EXPENSE_BILLS, idx)
            elif not _is_apartment_allowed(eb_row.building_address, eb_row.apartment_name or "", eb_row.apartment_uuid):
                _add_zero_enum_error(SHEET_EXPENSE_BILLS, idx)
        elif not _is_building_allowed(eb_row.building_address):
            _add_building_scope_error(SHEET_EXPENSE_BILLS, idx)

    for idx, pmt_row in enumerate(bundle.payments, start=2):
        if not _is_apartment_allowed(pmt_row.building_address, pmt_row.apartment_name):
            _add_building_scope_error(SHEET_PAYMENTS, idx)
        elif pmt_row.target_type.casefold() == "rent":
            warnings.append(ImportWarning(
                sheet_name=SHEET_PAYMENTS, row_number=idx, code="ambiguous_rent_target",
                severity="error", message=AMBIGUOUS_RENT_TARGET_MESSAGE,
            ))

    for idx, co_row in enumerate(bundle.carryovers, start=2):
        if not _is_apartment_allowed(co_row.building_address, co_row.apartment_name):
            _add_building_scope_error(SHEET_CARRYOVERS, idx)

    for idx, op_row in enumerate(bundle.oil_purchases, start=2):
        if auth_ctx.ownership_silo_only or not _is_building_allowed(op_row.building_address):
            _add_building_scope_error(SHEET_OIL_PURCHASES, idx)

    for idx, ot_row in enumerate(bundle.oil_tank_balances, start=2):
        if auth_ctx.ownership_silo_only or not _is_building_allowed(ot_row.building_address):
            target_sheet = (
                SHEET_OIL_SETTLEMENTS
                if (ot_row.measurement_type in ("move_out", "move_in", "handover") or ot_row.apartment_name is not None)
                else SHEET_OIL_MEASUREMENTS
            )
            _add_building_scope_error(target_sheet, idx)

    return warnings
