"""Framework-free repository ports for the rent ledger."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Protocol, runtime_checkable

from app.domain.ledger import PaymentAllocationRecord, PaymentRecord
from app.domain.rent import (
    DepositMovementRecord,
    IndicatorObservationRecord,
    LeaseRentTermRecord,
    PaymentProfileRecord,
    RentChargeBeneficiaryRecord,
    RentChargePayerRecord,
    RentChargeRecord,
    RentReviewProposalRecord,
    RentSettlementRecord,
)


class IndicatorVersionConflictError(RuntimeError):
    """A competing writer allocated the same publication version."""


@runtime_checkable
class RentRepositoryPort(Protocol):
    """Operations are tenant-scoped; ``organization_id`` is never optional."""

    def create_rent_term(self, record: LeaseRentTermRecord) -> LeaseRentTermRecord: ...

    def get_rent_term_by_uuid(
        self, public_uuid: str, *, organization_id: int
    ) -> LeaseRentTermRecord | None: ...

    def list_rent_terms(
        self,
        organization_id: int,
        *,
        lease_id: int | None = None,
        as_of: date | None = None,
        lease_ids: Sequence[int] | None = None,
    ) -> list[LeaseRentTermRecord]: ...

    def create_rent_charge(self, record: RentChargeRecord) -> RentChargeRecord: ...

    def get_rent_charge_by_uuid(
        self, public_uuid: str, *, organization_id: int
    ) -> RentChargeRecord | None: ...

    def latest_rent_coverage_by_lease(self, organization_id: int, lease_ids: Sequence[int]) -> dict[int, date]: ...

    def list_rent_charges(
        self,
        organization_id: int,
        *,
        lease_id: int | None = None,
        lease_ids: Sequence[int] | None = None,
        period_start: date | None = None,
        period_end: date | None = None,
    ) -> list[RentChargeRecord]:
        """List charges whose actual coverage overlaps the requested half-open window."""
        ...

    def list_rent_charges_by_uuids(
        self, public_uuids: Sequence[str], *, organization_id: int
    ) -> list[RentChargeRecord]: ...

    def create_charge_payer(self, record: RentChargePayerRecord) -> RentChargePayerRecord: ...

    def list_charge_payers(
        self, rent_charge_id: int, *, organization_id: int
    ) -> list[RentChargePayerRecord]: ...

    def list_charge_payers_by_charge_ids(
        self, rent_charge_ids: Sequence[int], *, organization_id: int
    ) -> list[RentChargePayerRecord]: ...

    def list_payments_by_charge_ids(
        self, rent_charge_ids: Sequence[int], *, organization_id: int
    ) -> list[tuple[PaymentRecord, PaymentAllocationRecord]]: ...

    def create_charge_beneficiary(
        self, record: RentChargeBeneficiaryRecord
    ) -> RentChargeBeneficiaryRecord: ...

    def list_charge_beneficiaries(
        self, rent_charge_id: int, *, organization_id: int
    ) -> list[RentChargeBeneficiaryRecord]: ...

    def create_settlement(self, record: RentSettlementRecord) -> RentSettlementRecord: ...

    def create_deposit_movement(self, record: DepositMovementRecord) -> DepositMovementRecord: ...

    def list_deposit_movements(
        self, *, organization_id: int, lease_id: int
    ) -> list[DepositMovementRecord]: ...

    def get_confirmed_deposit_balance(self, *, organization_id: int, lease_id: int) -> Decimal:
        """Return the signed balance of confirmed movements in the lease currency."""
        ...

    def create_deposit_offset(
        self, settlement: RentSettlementRecord, *, lease_id: int, movement_public_uuid: str | None = None
    ) -> tuple[RentSettlementRecord, DepositMovementRecord]:
        """Record both sides of one offset against a payer share in the caller's transaction."""
        ...

    def create_payment_profile(self, record: PaymentProfileRecord) -> PaymentProfileRecord: ...

    def list_approved_payment_profiles(
        self,
        *,
        organization_id: int,
        payment_domain: str | None = None,
        currency: str | None = None,
        building_id: int | None = None,
        unit_owner_id: int | None = None,
    ) -> list[PaymentProfileRecord]:
        """List methods for one destination with optional domain and currency filters."""
        ...

    def lock_payment_profile_destination(
        self, *, organization_id: int, destination_hmac: str | None,
        building_id: int | None, unit_owner_id: int | None,
    ) -> bool: ...

    def replace_payment_profiles(
        self, records: Sequence[PaymentProfileRecord], *, organization_id: int,
        payment_domain: str, currency: str, building_id: int | None, unit_owner_id: int | None,
    ) -> None: ...

    def list_settlements(
        self, rent_charge_payer_id: int, *, organization_id: int
    ) -> list[RentSettlementRecord]: ...

    def list_settlements_by_charge_ids(
        self, rent_charge_ids: Sequence[int], *, organization_id: int
    ) -> list[RentSettlementRecord]: ...

    def list_open_payer_balances(
        self, rent_charge_ids: Sequence[int], *, organization_id: int
    ) -> dict[int, Decimal]:
        """Return positive balances by charge-payer ID, net of signed ledger settlements."""
        ...

    def list_applied_rent_credit(
        self, rent_charge_ids: Sequence[int], *, organization_id: int,
    ) -> dict[int, Decimal]:
        """Return verified net credit applications by charge-payer ID."""
        ...


@runtime_checkable
class IndicatorRepositoryPort(Protocol):
    """Shared public observations, independent of any lease or organization."""

    def store_observation(
        self, record: IndicatorObservationRecord, *, assign_version: bool = False,
    ) -> IndicatorObservationRecord:
        """Return the existing record for the same series, reference month and document."""
        ...

    def get_observation_by_document(
        self, series_code: str, reference_year: int, reference_month: int, document_hash: str,
    ) -> IndicatorObservationRecord | None: ...

    def get_latest_validated_observation(
        self, series_code: str, reference_year: int, reference_month: int
    ) -> IndicatorObservationRecord | None:
        """Return the highest validated version for this exact reference month."""
        ...


@runtime_checkable
class RentReviewRepositoryPort(Protocol):
    """Private proposals scoped to both organization and lease."""

    def create_review_proposal(self, record: RentReviewProposalRecord) -> RentReviewProposalRecord:
        """Return the existing proposal for the same term, review date and data version."""
        ...

    def get_review_proposal_by_uuid(
        self, public_uuid: str, *, organization_id: int, lease_id: int
    ) -> RentReviewProposalRecord | None: ...

    def list_review_proposals(
        self, *, organization_id: int, lease_id: int
    ) -> list[RentReviewProposalRecord]: ...

    def list_review_proposals_by_lease_ids(
        self, *, organization_id: int, lease_ids: Sequence[int]
    ) -> list[RentReviewProposalRecord]: ...


__all__ = [
    "IndicatorRepositoryPort", "IndicatorVersionConflictError", "RentRepositoryPort", "RentReviewRepositoryPort",
]
