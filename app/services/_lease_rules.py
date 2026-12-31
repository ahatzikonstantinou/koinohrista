"""Lease validation rules, errors and service projections."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.domain.building import LeasePayerRecord, LeaseRecord
from app.engines._split_ledger_payers import matches_charge_category


def ensure_distinct_payer_window(proposed: LeasePayerRecord, others: list[LeasePayerRecord]) -> None:
    """Reject duplicate responsibilities while allowing concurrent co-payers."""
    for other in others:
        if not other.is_active and other.valid_to is None:
            continue
        same_person = (
            proposed.user_id == other.user_id if proposed.user_id is not None and other.user_id is not None
            else proposed.payer_name.strip().casefold() == other.payer_name.strip().casefold()
        )
        shared_category = (
            matches_charge_category(proposed.charge_category, other.charge_category)
            or matches_charge_category(other.charge_category, proposed.charge_category)
        )
        overlaps = (
            (proposed.valid_from or date.min) < (other.valid_to or date.max)
            and (other.valid_from or date.min) < (proposed.valid_to or date.max)
        )
        if same_person and shared_category and overlaps:
            raise LeaseConflictError(
                "This payer already has an overlapping responsibility for the charge category.",
                error_key="leases.payer_overlapping",
            )


class LeaseError(Exception):
    """Base application error for leases and lease payers."""

    http_status: int = 400
    error_key: str = "errors.lease_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class LeaseValidationError(LeaseError):
    """Raised when lease or payer inputs violate domain invariants (HTTP 422)."""

    http_status: int = 422
    error_key: str = "errors.lease_validation_failed"


class LeaseConflictError(LeaseError):
    """Raised on overlapping active leases or invalid state transitions (HTTP 409)."""

    http_status: int = 409
    error_key: str = "errors.lease_conflict"


class TenantCompositionDateConflict(LeaseConflictError):
    error_key = "leases.tenant_composition_date_conflict"

    def __init__(self, earliest_effective_from: date, message: str = "Choose a date on or after the latest protected tenant composition.") -> None:
        super().__init__(message)
        self.earliest_effective_from = earliest_effective_from


class IssuedTenantChangeConflict(TenantCompositionDateConflict):
    """The new tenant composition intersects existing rent coverage."""

    error_key = "leases.payer_issued_conflict"

    def __init__(self, earliest_effective_from: date) -> None:
        super().__init__(earliest_effective_from, "The change overlaps issued rent.")


@dataclass(frozen=True, slots=True)
class LeasePayerView:
    """LeasePayer projection with parent lease public UUID."""

    payer: LeasePayerRecord
    lease_uuid: str


@dataclass(frozen=True, slots=True)
class LeaseView:
    """Lease projection with apartment/building UUIDs and active payers."""

    lease: LeaseRecord
    apartment_uuid: str
    apartment_name: str
    building_uuid: str
    status: str
    payers: tuple[LeasePayerView, ...] = ()

