"""DB-agnostic SQLAlchemy 2.0 ORM models package (v2 core + IAM + Bill Ingestion schema)."""

from __future__ import annotations

from app.db.models.building import (
    AllocationProfile,
    AllocationProfileShare,
    Apartment,
    Building,
    BuildingTask,
    Lease,
    LeasePayer,
    OilPurchase,
    OilTankBalance,
    UnitOwner,
)
from app.db.models.iam import (
    AuditLogImmutableError,
    IamAuditLog,
    IamEmergencyDelegation,
    IamMagicLink,
    IamOrganization,
    IamSession,
    IamUser,
    IamUserRole,
)
from app.db.models.ingestion import (
    BillIngestionJob,
    OcrMonthlyQuota,
    UtilitySupplyAccount,
)
from app.db.models.ledger import (
    CommonChargeAssessment,
    CommonChargeStatement,
    ExpenseBill,
    Payment,
    PaymentAllocation,
)
from app.db.models.templates import DocumentTemplate

__all__ = [
    "Building",
    "Apartment",
    "UnitOwner",
    "AllocationProfile",
    "AllocationProfileShare",
    "Lease",
    "LeasePayer",
    "OilPurchase",
    "OilTankBalance",
    "CommonChargeStatement",
    "CommonChargeAssessment",
    "ExpenseBill",
    "Payment",
    "PaymentAllocation",
    "UtilitySupplyAccount",
    "OcrMonthlyQuota",
    "BillIngestionJob",
    "IamOrganization",
    "IamUser",
    "IamUserRole",
    "IamEmergencyDelegation",
    "IamMagicLink",
    "IamSession",
    "IamAuditLog",
    "AuditLogImmutableError",
    "DocumentTemplate",
    "BuildingTask",
]
