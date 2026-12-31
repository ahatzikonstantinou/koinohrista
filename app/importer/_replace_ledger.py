"""Clear an organization's property ledgers inside the confirmed replacement transaction."""

import hashlib
import json

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db import models
from app.importer._service_guards import ImportValidationError


# Children precede their referenced records. The existing property replacement
# subsequently rebuilds buildings, units, leases, ownership and allocation profiles.
_DELETE_ORDER = (
    models.LedgerReversal, models.InterSiloSettlement, models.CreditEntry,
    models.PaymentAllocation, models.AdvanceCommitment, models.CreditSource,
    models.AdvanceSettlement, models.AdvanceRequest, models.ProviderPayment,
    models.ReserveFundEntry, models.OilTankSettlementPayer, models.OilTankSettlement,
    models.OilTankBalance, models.OilPurchaseAllocation, models.OilPurchase,
    models.ExpenseAllocation, models.MeterReadingSnapshot, models.SubmeterParticipant,
    models.Submeter, models.ExpenseBill, models.Payment, models.CommonChargeAssessment,
    models.CommonChargeStatement, models.DepositMovement, models.RentSettlement,
    models.RentChargeBeneficiary, models.RentChargePayer, models.RentCharge,
    models.RentReviewProposal, models.LeaseRentTerm, models.PaymentProfile,
)


def replacement_state_hash(session: Session, organization_id: int, property_hash: str) -> str:
    """Include every ledger row the organization-wide replacement can remove."""
    digest = hashlib.sha256(property_hash.encode())
    for model in _DELETE_ORDER:
        table = model.__table__
        digest.update(table.name.encode())
        rows = session.execute(select(table).where(
            table.c.organization_id == organization_id,
        ).order_by(table.c.id))
        for row in rows:
            digest.update(json.dumps(tuple(row), default=str, sort_keys=True).encode())
    return digest.hexdigest()


def clear_organization_ledgers(session: Session, organization_id: int) -> None:
    for model in _DELETE_ORDER:
        scope = model.organization_id == organization_id
        statement = delete(model).where(scope)
        # SQLite enforces RESTRICT immediately, even within a multi-row delete.
        # Remove successors before their predecessors (readings and reversals).
        table = model.__table__
        parent_columns = {
            fk.parent for fk in table.foreign_keys
            if fk.column is table.c.id
        }
        for parent in parent_columns:
            referenced = select(parent).where(scope, parent.is_not(None))
            statement = statement.where(model.id.not_in(referenced))
        if parent_columns:
            while session.scalar(select(model.id).where(scope).limit(1)) is not None:
                if not session.execute(statement.execution_options(synchronize_session="fetch")).rowcount:
                    raise ImportValidationError("Κυκλική σύνδεση στο οικονομικό ιστορικό.")
        else:
            session.execute(statement.execution_options(synchronize_session="fetch"))
