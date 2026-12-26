"""Silo-guarded receipt files, authorization, split/recurring helpers & DTOs for ``ExpenseService``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.domain.building import AllocationProfileRecord, ApartmentRecord, BuildingRecord
from app.domain.iam import IamOrganizationRecord, IamUserRecord
from app.domain.ledger import ExpenseAllocationRecord, ExpenseBillRecord
from app.engines._billing_recurring import generate_recurring_expenses, recurring_template_from_bill
from app.engines._billing_rules import validate_expense_bill
from app.engines._common import EngineValidationError, quantize_money, to_decimal
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyDecision, PolicyTarget, SiloPolicyEngine
from app.ingestion._service_helpers import IngestionServiceError, resolve_under
from app.ingestion.file_guards import AllowedFileType, FileGuardResult, inspect_and_guard_file
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import LedgerRepositoryPort

RECEIPTS_SUBDIR = Path("uploads") / "receipts"
MAX_RECURRING_OCCURRENCES = 120
_EXT_BY_TYPE: dict[AllowedFileType, str] = {"pdf": ".pdf", "jpeg": ".jpg", "png": ".png"}
_MEDIA_TYPE_BY_EXT: dict[str, str] = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_ZERO_MONEY = Decimal("0.00")
_FORBIDDEN_EXPENSE_WRITE_ROLES: frozenset[str] = frozenset(
    {"field_staff", "accountant", "agent", "tenant", "co_tenant", "magic_link"}
)


class ExpenseError(Exception):
    """Base application error for expense bill operations."""
    http_status: int = 400
    error_key: str = "errors.expense_failed"
    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None: self.error_key = error_key

class ExpenseNotFoundError(ExpenseError):
    """Raised when an expense bill or receipt does not exist in scope (HTTP 404)."""
    http_status: int = 404
    error_key: str = "errors.not_found"

class ExpenseValidationError(ExpenseError):
    """Raised when expense inputs or split totals violate business invariants (HTTP 422)."""
    http_status: int = 422
    error_key: str = "errors.expense_validation_failed"

class ExpenseConflictError(ExpenseError):
    """Raised when an operation conflicts with existing allocations or state (HTTP 409)."""
    http_status: int = 409
    error_key: str = "errors.expense_conflict"


@dataclass(frozen=True, slots=True)
class ExpenseView:
    """Public-UUID projection of an ``ExpenseBillRecord``."""

    bill: ExpenseBillRecord
    building_uuid: str
    apartment_uuid: str | None = None
    allocation_profile_uuid: str | None = None
    lease_uuid: str | None = None
    allocations: tuple[ExpenseAllocationRecord, ...] = ()
    desync_warning: str | None = None

    @property
    def collection_mode(self) -> str:
        """Canonical collection mode (``common_charges`` or ``standalone``)."""
        return self.bill.collection_mode

    @property
    def bill_type(self) -> str:
        """API bill type derived strictly from ``collection_mode``."""
        return "common_charge" if self.bill.collection_mode == "common_charges" else "specific_bill"


@dataclass(frozen=True, slots=True)
class ExpenseSplitLineSpec:
    """Input line specification for a manual 1-to-N expense bill split."""

    title: str
    amount_base: Decimal
    apartment_uuid: str | None = None
    allocation_profile_uuid: str | None = None
    collection_mode: str | None = None
    category: str | None = None  # Deprecated: ignored in unified schema (kept for router until Step 35)
    payer_responsibility: str | None = None


@dataclass(frozen=True, slots=True)
class ExpenseSplitResult:
    """Result of splitting one ``ExpenseBill`` into N bills within the same Silo."""

    source_expense_uuid: str
    source_deleted: bool
    created_expenses: tuple[ExpenseView, ...]


@dataclass(frozen=True, slots=True)
class ExpenseReceiptDownload:
    """Sanitized receipt document payload ready for streaming/download."""

    expense_uuid: str
    filename: str
    media_type: str
    content: bytes


def default_receipts_data_dir() -> Path:
    """Resolve persistent data root (``KOINOHRISTA_DATA_DIR`` or project root)."""
    project_root = Path(__file__).resolve().parent.parent.parent
    raw = (os.getenv("KOINOHRISTA_DATA_DIR") or "").strip()
    return Path(raw) if raw else project_root


def clean_required_str(value: str | None, *, max_len: int, field_name: str) -> str:
    """Validate and strip a required string field."""
    if not isinstance(value, str) or not value.strip():
        raise ExpenseValidationError(f"{field_name} must not be empty.")
    cleaned = value.strip()
    if len(cleaned) > max_len:
        raise ExpenseValidationError(f"{field_name} cannot exceed {max_len} characters.")
    return cleaned


def clean_optional_str(value: str | None, *, max_len: int, field_name: str) -> str | None:
    """Validate and strip an optional string field, returning ``None`` when blank."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ExpenseValidationError(f"{field_name} must be a string.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_len:
        raise ExpenseValidationError(f"{field_name} cannot exceed {max_len} characters.")
    return cleaned


def normalize_currency(value: str | None, *, default: str, field_name: str = "currency") -> str:
    """Validate a 3-letter ISO currency code."""
    if value is None or not str(value).strip():
        return default
    cleaned = str(value).strip().upper()
    if not _CURRENCY_RE.match(cleaned):
        raise ExpenseValidationError(f"Invalid 3-letter ISO currency for {field_name}: {value!r}")
    return cleaned


def parse_positive_money(value: Decimal | int | str | float, *, field_name: str = "amount_base") -> Decimal:
    """Parse a strictly positive monetary amount quantized to 2 decimal places."""
    if isinstance(value, bool):
        raise ExpenseValidationError(f"{field_name} must be numeric, not bool.")
    try:
        dec = to_decimal(value, field_name=field_name)
    except EngineValidationError as exc:
        raise ExpenseValidationError(str(exc)) from exc
    if dec <= _ZERO_MONEY:
        raise ExpenseValidationError(f"{field_name} must be greater than zero.")
    quantized = quantize_money(dec, decimals=2)
    if quantized != dec:
        raise ExpenseValidationError(f"{field_name} cannot have more than 2 decimal places.")
    return quantized


def authorize_expense_silo(
    *,
    actor: ActorContext,
    org: IamOrganizationRecord,
    user: IamUserRecord,
    role: str,
    silo: DataSilo,
    target: PolicyTarget,
    mode: AccessMode,
    iam_repo: IAMRepositoryPort,
    policy_engine: SiloPolicyEngine,
    now: datetime,
    ip_address: str | None,
) -> PolicyDecision:
    """Evaluate 3-Silo access for expense operations without leaking ``building_admin`` into ``OWNERSHIP_SILO``."""
    assert org.id is not None and user.id is not None
    if role == "org_admin":
        org_roles = [
            r for r in iam_repo.list_active_user_roles(user.id, organization_id=org.id, as_of=now)
            if r.role in ("org_admin", "building_admin") and r.scope_type == "organization"
        ]
        if not org_roles:
            raise SiloAccessDeniedError("Target not found.")
        is_ro = all(r.is_read_only for r in org_roles)
        if mode == AccessMode.WRITE and is_ro:
            raise SiloAccessDeniedError("Read-only access cannot perform write operations.")
        return PolicyDecision(silo=silo, mode=mode, effective_role="org_admin", is_read_only=is_ro)

    decision = policy_engine.evaluate(actor, silo=silo, target=target, mode=mode, as_of=now, ip_address=ip_address)
    if mode == AccessMode.WRITE and decision.effective_role.strip().lower() in _FORBIDDEN_EXPENSE_WRITE_ROLES:
        raise SiloAccessDeniedError("Target not found.")
    return decision


def resolve_bill_collection_mode(
    *, collection_mode: str | None = None, bill_type: str | None = None, include_in_monthly_sheet: bool | None = None,
    profile: AllocationProfileRecord | None = None, apartment: ApartmentRecord | None = None, silo: str | None = None,
) -> tuple[str, str]:
    """Resolve ``(collection_mode, silo)`` from profile default or explicit override."""
    if apartment is not None and profile is not None:
        raise ExpenseValidationError("Specify either allocation_profile_uuid or apartment_uuid, not both.")
    if collection_mode is not None:
        if collection_mode not in ("common_charges", "standalone"):
            raise ExpenseValidationError(f"Unsupported collection_mode {collection_mode!r}.")
        mode = collection_mode
    elif include_in_monthly_sheet is not None:
        mode = "common_charges" if include_in_monthly_sheet else "standalone"
    elif bill_type is not None:
        if bill_type == "specific_bill":
            mode = "standalone"
        elif bill_type == "common_charge":
            mode = profile.default_collection_mode if profile is not None else "common_charges"
        else:
            raise ExpenseValidationError(f"Unsupported bill_type {bill_type!r}.")
    elif profile is not None:
        mode = profile.default_collection_mode
    else:
        mode = "standalone" if apartment is not None else "common_charges"
    resolved_silo = silo or ("ownership" if (mode == "standalone" and apartment is not None and profile is None) else "building")
    if resolved_silo not in ("building", "ownership"):
        raise ExpenseValidationError(f"Unsupported silo {resolved_silo!r}.")
    if resolved_silo == "ownership" and mode != "standalone":
        raise ExpenseValidationError("Ownership-silo expenses must use collection_mode='standalone'.")
    if mode == "standalone" and apartment is None and profile is None:
        raise ExpenseValidationError("Standalone expenses require either apartment_uuid or allocation_profile_uuid.")
    return mode, resolved_silo


def build_recurring_occurrences(
    *,
    source_bill: ExpenseBillRecord,
    interval_months: int,
    end_year: int,
    end_month: int,
    ref_date: date,
    existing_bills: Sequence[ExpenseBillRecord],
) -> tuple[ExpenseBillRecord, ...]:
    """Build future recurring occurrences from ``source_bill`` via ``generate_recurring_expenses``."""
    reminder_day: int | None = None
    reminder_days_before_due: int | None = None
    if source_bill.reminder_start_date is not None:
        if source_bill.due_date is not None and source_bill.due_date >= source_bill.reminder_start_date:
            reminder_days_before_due = (source_bill.due_date - source_bill.reminder_start_date).days
        else:
            reminder_day = source_bill.reminder_start_date.day

    template = recurring_template_from_bill(
        source_bill, interval_months=interval_months, end_year=end_year, end_month=end_month,
        reminder_day=reminder_day, reminder_days_before_due=reminder_days_before_due, omit_bill_date_for_future=True,
    )
    try:
        generated = generate_recurring_expenses(
            template, from_year=source_bill.billing_year, from_month=source_bill.billing_month,
            to_year=end_year, to_month=end_month, reference_date=ref_date, existing_bills=existing_bills,
        )
    except EngineValidationError as exc:
        raise ExpenseValidationError(str(exc)) from exc
    if len(generated) > MAX_RECURRING_OCCURRENCES:
        raise ExpenseValidationError(f"Recurring batch cannot exceed {MAX_RECURRING_OCCURRENCES} bills per request.")
    return tuple(
        replace(
            b, collection_mode=source_bill.collection_mode, status="draft", issued_at=None,
            silo=source_bill.silo, beneficiary_type=source_bill.beneficiary_type,
            beneficiary_unit_owner_id=source_bill.beneficiary_unit_owner_id,
        ) for b in generated
    )


def prepare_split_records(
    *,
    org_id: int,
    building: BuildingRecord,
    source_bill: ExpenseBillRecord,
    source_apt: ApartmentRecord | None,
    silo: DataSilo,
    lines: Sequence[ExpenseSplitLineSpec | Mapping[str, Any]],
    ref_date: date,
    require_apartment_fn: Callable[[int, BuildingRecord, str], ApartmentRecord],
    require_profile_fn: Callable[[int, BuildingRecord, str], AllocationProfileRecord],
) -> tuple[Decimal, list[tuple[ExpenseBillRecord, str | None, str | None]]]:
    """Validate and build 1-to-N split child records strictly inside ``silo`` with exact Decimal sum."""
    assert building.id is not None
    expected_total = quantize_money(source_bill.amount_base, decimals=2)
    prepared: list[tuple[ExpenseBillRecord, str | None, str | None]] = []
    running_sum = _ZERO_MONEY

    for idx, raw_line in enumerate(lines):
        spec = raw_line if isinstance(raw_line, ExpenseSplitLineSpec) else ExpenseSplitLineSpec(
            title=raw_line["title"], amount_base=raw_line["amount_base"],
            apartment_uuid=raw_line.get("apartment_uuid"), allocation_profile_uuid=raw_line.get("allocation_profile_uuid"),
            collection_mode=raw_line.get("collection_mode"), payer_responsibility=raw_line.get("payer_responsibility"),
        )
        title = clean_required_str(spec.title, max_len=200, field_name=f"lines[{idx}].title")
        amount = parse_positive_money(spec.amount_base, field_name=f"lines[{idx}].amount_base")
        responsibility = spec.payer_responsibility or source_bill.payer_responsibility
        line_mode = spec.collection_mode or source_bill.collection_mode
        if line_mode != source_bill.collection_mode:
            raise ExpenseValidationError(f"lines[{idx}]: split line collection_mode must match source bill.")

        if silo == DataSilo.OWNERSHIP_SILO:
            assert source_apt is not None
            if spec.allocation_profile_uuid is not None:
                raise ExpenseValidationError("specific_bill split lines cannot specify allocation_profile_uuid.")
            if spec.apartment_uuid is not None and require_apartment_fn(org_id, building, spec.apartment_uuid).id != source_apt.id:
                raise ExpenseValidationError("Split lines of a specific_bill must stay on the same apartment.")
            line_apt, line_prof = source_apt, None
        else:
            line_apt = require_apartment_fn(org_id, building, spec.apartment_uuid) if spec.apartment_uuid else None
            line_prof = require_profile_fn(org_id, building, spec.allocation_profile_uuid) if spec.allocation_profile_uuid else None

        is_monthly = line_mode == "common_charges"
        candidate = ExpenseBillRecord(
            organization_id=org_id, building_id=building.id,
            apartment_id=line_apt.id if line_apt else None,
            common_charge_statement_id=source_bill.common_charge_statement_id if is_monthly else None,
            allocation_profile_id=line_prof.id if line_prof else None,
            title=title, payer_responsibility=responsibility,
            collection_mode=line_mode, status=source_bill.status, issued_at=source_bill.issued_at,
            silo=source_bill.silo, beneficiary_type=source_bill.beneficiary_type,
            beneficiary_unit_owner_id=source_bill.beneficiary_unit_owner_id,
            billing_year=source_bill.billing_year, billing_month=source_bill.billing_month,
            bill_date=source_bill.bill_date, due_date=source_bill.due_date, reminder_start_date=source_bill.reminder_start_date,
            provider_name=source_bill.provider_name, provider_paid_date=source_bill.provider_paid_date,
            receipt_document_path=source_bill.receipt_document_path,
            currency_original=source_bill.currency_original,
            amount_original=amount if source_bill.currency_original == source_bill.base_currency else None,
            exchange_rate_to_base=source_bill.exchange_rate_to_base, base_currency=source_bill.base_currency, amount_base=amount,
            notes=source_bill.notes, contract_number=source_bill.contract_number,
            payment_reference_code=source_bill.payment_reference_code,
            ingestion_source=source_bill.ingestion_source, verification_status=source_bill.verification_status,
        )
        try:
            validate_expense_bill(candidate, reference_date=ref_date)
        except EngineValidationError as exc:
            raise ExpenseValidationError(f"lines[{idx}]: {exc}") from exc
        running_sum += amount
        prepared.append((candidate, line_apt.public_uuid if line_apt else None, line_prof.public_uuid if line_prof else None))

    if running_sum != expected_total:
        raise ExpenseValidationError(f"Split lines sum ({running_sum:.2f}) does not equal source expense amount ({expected_total:.2f}).")
    return expected_total, prepared


def is_building_silo_bill(bill: ExpenseBillRecord) -> bool:
    """Return True for building-silo bills (monthly, profile-wide, or tenant oil bills)."""
    if bill.silo == "ownership":
        return False
    if bill.collection_mode == "common_charges" or bill.apartment_id is None:
        return True
    return bill.origin_type in {"oil_purchase", "oil_move_in", "oil_move_out"} and bill.payer_responsibility == "tenant"


def filter_and_project_expenses(
    *,
    raw_bills: Sequence[ExpenseBillRecord],
    building_uuid: str,
    year: int | None,
    month: int | None,
    filter_apt_id: int | None,
    bill_type: str | None,
    collection_mode: str | None = None,
    unpaid_provider_only: bool,
    has_building_read: bool,
    ownership_apt_ids: set[int],
    apt_uuid_by_id: Mapping[int, str],
    prof_uuid_by_id: Mapping[int, str],
) -> list[ExpenseView]:
    """Filter raw building bills by Silo visibility and query parameters and project to ``ExpenseView``."""
    views: list[ExpenseView] = []
    for bill in raw_bills:
        if (year is not None and bill.billing_year != year) or (month is not None and bill.billing_month != month):
            continue
        if (filter_apt_id is not None and bill.apartment_id != filter_apt_id) or (unpaid_provider_only and bill.provider_paid_date is not None):
            continue
        is_common = is_building_silo_bill(bill)
        if (is_common and not has_building_read) or (not is_common and bill.apartment_id not in ownership_apt_ids):
            continue
        if collection_mode is not None and bill.collection_mode != collection_mode:
            continue
        if (bill_type == "common_charge" and bill.collection_mode != "common_charges") or (bill_type == "specific_bill" and bill.collection_mode != "standalone"):
            continue
        views.append(
            ExpenseView(
                bill=bill, building_uuid=building_uuid,
                apartment_uuid=apt_uuid_by_id.get(bill.apartment_id) if bill.apartment_id is not None else None,
                allocation_profile_uuid=prof_uuid_by_id.get(bill.allocation_profile_id) if bill.allocation_profile_id else None,
            )
        )
    return views


def store_expense_receipt(*, data_dir: Path, organization_id: int, building_id: int, expense_uuid: str, file_bytes: bytes, filename: str | None = None, declared_content_type: str | None = None) -> tuple[str, FileGuardResult]:
    """Validate/sanitize receipt bytes via ``inspect_and_guard_file`` and persist under ``uploads/receipts``."""
    guard = inspect_and_guard_file(file_bytes, filename=filename, declared_content_type=declared_content_type)
    rel_path = (RECEIPTS_SUBDIR / str(organization_id) / str(building_id) / f"exp_{expense_uuid}_{uuid.uuid4().hex[:8]}{_EXT_BY_TYPE[guard.file_type]}").as_posix()
    receipts_root = (data_dir / RECEIPTS_SUBDIR).resolve()
    dest = resolve_under(data_dir, rel_path)
    if not dest.is_relative_to(receipts_root): raise ExpenseError("Receipt storage path escapes the allowed receipts directory.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(guard.sanitized_bytes)
    return rel_path, guard

def load_expense_receipt(*, data_dir: Path, bill: ExpenseBillRecord) -> ExpenseReceiptDownload:
    """Read an expense receipt using ``resolve_under`` and strict receipts-directory bounds."""
    if not bill.receipt_document_path: raise ExpenseNotFoundError("Receipt document not found.")
    receipts_root = (data_dir / RECEIPTS_SUBDIR).resolve()
    try: target = resolve_under(data_dir, bill.receipt_document_path)
    except IngestionServiceError as exc: raise ExpenseNotFoundError("Receipt document not found.") from exc
    if not target.is_relative_to(receipts_root) or not target.is_file(): raise ExpenseNotFoundError("Receipt document not found.")
    media_type = _MEDIA_TYPE_BY_EXT.get(target.suffix.lower())
    if media_type is None: raise ExpenseNotFoundError("Receipt document not found.")
    try: content = target.read_bytes()
    except OSError as exc: raise ExpenseNotFoundError("Receipt document not found.") from exc
    return ExpenseReceiptDownload(expense_uuid=bill.public_uuid, filename=target.name, media_type=media_type, content=content)

def cleanup_unreferenced_receipt(*, data_dir: Path, ledger_repo: LedgerRepositoryPort, organization_id: int, building_id: int, receipt_rel_path: str | None) -> bool:
    """Remove a receipt file on disk only if no other bill in the building references it."""
    if not receipt_rel_path: return False
    if any(b.receipt_document_path == receipt_rel_path for b in ledger_repo.list_expense_bills(building_id, organization_id=organization_id)): return False
    receipts_root = (data_dir / RECEIPTS_SUBDIR).resolve()
    try: target = resolve_under(data_dir, receipt_rel_path)
    except IngestionServiceError: return False
    if not target.is_relative_to(receipts_root) or not target.is_file(): return False
    try: target.unlink(missing_ok=True); return True
    except OSError: return False
