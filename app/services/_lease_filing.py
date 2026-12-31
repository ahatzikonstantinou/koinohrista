"""Lease change classification and persistent filing follow-up."""

from dataclasses import asdict
from datetime import date
from uuid import uuid4

from app.countries.registry import CountryRegistry
from app.domain.rent import LeaseFilingPreview
from app.iam.interfaces import SiloAccessDeniedError
from app.iam.policy_engine import AccessMode
from app.services._lease_rules import LeaseConflictError, LeaseValidationError


_ACTION = "lease.filing_history"


def filing_history(repo, organization_id, lease_uuids):
    """Project the newest immutable state of each change."""
    if not lease_uuids:
        return []
    events = repo.list_audit_logs(
        organization_id, entity_type="lease", entity_uuids=lease_uuids, action=_ACTION, limit=None,
    )
    latest = {}
    for event in events:
        row = event.new_value_json
        latest.setdefault(row["uuid"], {**row, "lease_uuid": event.entity_uuid})
    return list(latest.values())


def evaluate_filing(building, lease, category, intent, before, after):
    changed = frozenset(field for field in after if after[field] != before[field])
    if not changed:
        return None
    before = {field: before[field] for field in sorted(changed)}
    after = {field: after[field] for field in sorted(changed)}
    pack = CountryRegistry.load(building.country_code or "GR")
    profile = pack.lease_filing
    if profile is not None and category not in profile["categories"]:
        profile = None
    action = "review_required"
    if profile:
        for rule in profile["rules"]:
            if rule["intent"] != intent:
                continue
            earliest = rule.get("lease_started_from")
            if earliest and lease.start_date < date.fromisoformat(earliest):
                continue
            if "any_fields" in rule and not changed.intersection(rule["any_fields"]):
                continue
            if "only_fields" in rule and not changed.issubset(rule["only_fields"]):
                continue
            action = rule["action"]
            break
    return LeaseFilingPreview(
        intent, before, after, action,
        profile["authority"] if profile else None,
        profile["version"] if profile else None,
        profile["source"] if profile else None,
    )


class LeaseFilingMixin:
    def list_filing_history(self, actor, lease_uuid, *, ip_address=None):
        org, _, _, _, lease = self._require_lease_target(
            actor, lease_uuid, mode=AccessMode.READ, ip_address=ip_address, ownership_only=True,
        )
        return filing_history(self._iam_repo, org, [lease.public_uuid])

    def _record_filing_change(self, org, user, lease, filing, effective_from, *, reminder, ip_address):
        if reminder and filing.action == "none":
            raise LeaseValidationError("This change has no filing reminder.")
        self._audit(
            org_id=org, user_id=user, action=_ACTION, entity_type="lease", entity_uuid=lease.public_uuid,
            ip=ip_address, new_val={
                **asdict(filing), "uuid": str(uuid4()), "effective_from": effective_from.isoformat(),
                "status": "pending" if reminder else "none", "completed_on": None,
            },
        )

    def update_filing_history(self, actor, lease_uuid, change_uuid, *, operation, completed_on=None, ip_address=None):
        with self._write_target(actor, lease_uuid, ip_address, allow_terminated=True) as (org, user, building, _, lease):
            rows = filing_history(self._iam_repo, org, [lease.public_uuid])
            row = next((item for item in rows if item["uuid"] == change_uuid), None)
            if row is None:
                raise SiloAccessDeniedError("Target not found.")
            if operation == "complete":
                if completed_on is None or completed_on > self._today(building):
                    raise LeaseValidationError("Invalid filing completion date.")
                if row["status"] == "completed" and row["completed_on"] == completed_on.isoformat():
                    return row
                if row["status"] == "reviewed" and row.get("reviewed_on") == completed_on.isoformat():
                    return row
                if row["status"] == "needs_review":
                    updated = {**row, "status": "reviewed", "reviewed_on": completed_on.isoformat()}
                elif row["status"] != "pending":
                    raise LeaseConflictError("The filing reminder is no longer pending.")
                else:
                    updated = {**row, "status": "completed", "completed_on": completed_on.isoformat()}
            else:
                if row["intent"] == "correction":
                    return row
                if row["intent"] not in {"amendment", "extension"}:
                    raise LeaseConflictError("This filing represents a separate lease lifecycle event.")
                updated = {
                    **row, "intent": "correction", "action": "review_required" if row["completed_on"] else "none",
                    "status": "needs_review" if row["completed_on"] else "cancelled",
                }
            self._audit(
                org_id=org, user_id=user, action=_ACTION, entity_type="lease",
                entity_uuid=lease.public_uuid, ip=ip_address, old_val=row, new_val=updated,
            )
            return updated
