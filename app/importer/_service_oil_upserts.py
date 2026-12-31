"""Atomic restoration of the oil ledger and the private payments linked to it."""

from dataclasses import fields
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID

from sqlalchemy import select

from app.db.models.building import Apartment, Building, Lease
from app.db.models.ledger import CommonChargeAssessment, CommonChargeStatement, ExpenseAllocation, ExpenseBill, Payment, PaymentAllocation
from app.importer._oil_references import OFFSET_TARGETS, OIL_MODELS, OIL_REFERENCES
from app.importer._service_guards import (
    ZERO_ENUMERATION_ERROR_MSG, ImportAuthorizationError, ImportValidationError,
)
from app.importer.schema import OIL_LEDGER_SHEETS


_INVALID_LINK = "Μη έγκυρη σύνδεση στο οικονομικό αρχείο πετρελαίου ή δαπανών."
_CONFLICT = "Η εγγραφή του αρχείου διαφέρει από το υπάρχον οικονομικό ιστορικό."


def protect_oil_replace_scope(session, org_id, building_uuid):
    buildings = select(Building.id).where(Building.organization_id == org_id)
    if building_uuid is not None:
        buildings = buildings.where(Building.public_uuid == building_uuid)
    apartments = select(Apartment.id).where(Apartment.building_id.in_(buildings))
    for collection in ("oil_tank_settlements", "reserve_fund_entries", "oil_purchase_allocations", "expense_allocations"):
        model = OIL_MODELS[collection]
        condition = model.building_id.in_(buildings) if hasattr(model, "building_id") else model.apartment_id.in_(apartments)
        _require(session.scalar(select(model.id).where(model.organization_id == org_id, condition).limit(1)) is None,
                 "Το οικονομικό ιστορικό πετρελαίου ή δαπανών απαιτεί προσθήκη και ενημέρωση.")


def _require(condition, message=_INVALID_LINK):
    if not condition:
        raise ImportValidationError(message)


class OilWorkbookImport:
    def __init__(self, session, auth):
        self.session = session
        self.auth = auth
        self.org_id = auth.org.id
        self.cache = {}

    def _find(self, model, public_uuid):
        try:
            _require(str(UUID(public_uuid)) == public_uuid)
        except (ValueError, AttributeError) as exc:
            raise ImportValidationError(_INVALID_LINK) from exc
        key = (model, public_uuid)
        if key not in self.cache:
            item = self.session.scalar(select(model).where(
                model.organization_id == self.org_id, model.public_uuid == public_uuid,
            ))
            if item is not None:
                allowed = self.auth.allowed_building_uuids
                if allowed is not None and self._building(item).public_uuid not in allowed:
                    raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)
                self.cache[key] = item
        return self.cache.get(key)

    def _building(self, item):
        if isinstance(item, Building):
            return item
        if getattr(item, "building_id", None) is not None:
            return self.session.get(Building, item.building_id)
        if getattr(item, "apartment_id", None) is not None:
            return self._building(self.session.get(Apartment, item.apartment_id))
        if getattr(item, "lease_id", None) is not None:
            return self._building(self.session.get(Lease, item.lease_id))
        if isinstance(item, PaymentAllocation):
            return self._building(item.payment)
        return self._building(item.settlement)

    def _get(self, model, public_uuid):
        item = self._find(model, public_uuid)
        _require(item is not None)
        return item

    def validate(self, bundle, active_role):
        if active_role != "org_admin":
            raise ImportAuthorizationError(ZERO_ENUMERATION_ERROR_MSG)
        staged = {
            "building": bundle.buildings,
            "apartment": bundle.apartments,
            "lease": bundle.leases,
            "lease_payer": bundle.lease_payers,
            "unit_owner": bundle.owners,
            "oil_purchase": bundle.oil_purchases,
            "oil_tank_balance": bundle.oil_tank_balances,
            "expense_bill": bundle.expense_bills,
            "payment": (*bundle.payments, *bundle.rent_payments, *bundle.private_bill_payments),
            "settlement": bundle.oil_tank_settlements,
            "oil_tank_settlement": bundle.oil_tank_settlements,
            "expense_allocation": bundle.expense_allocations,
        }
        staged_ids = {name: {row.public_uuid for row in rows} for name, rows in staged.items()}
        staged_ids["allocation_profile"] = {row.profile_public_uuid for row in bundle.allocation_shares}
        for collection, _ in OIL_LEDGER_SHEETS.values():
            seen = set()
            for row in getattr(bundle, collection):
                _require(row.public_uuid not in seen)
                seen.add(row.public_uuid)
                self._find(OIL_MODELS[collection], row.public_uuid)
                for name, model in OIL_REFERENCES.items():
                    public_uuid = getattr(row, name + "_uuid", None)
                    if public_uuid is not None:
                        _require(self._find(model, public_uuid) is not None or public_uuid in staged_ids[name])

        oil_purchase_bills: dict[str, str] = {}
        for row in bundle.oil_purchase_allocations:
            if row.expense_bill_uuid is not None:
                prev_bill = oil_purchase_bills.get(row.oil_purchase_uuid)
                _require(prev_bill is None or prev_bill == row.expense_bill_uuid, _CONFLICT)
                oil_purchase_bills[row.oil_purchase_uuid] = row.expense_bill_uuid

    def _values(self, row):
        values, linked = {}, {}
        for field in fields(row):
            name, value = field.name, getattr(row, field.name)
            if name != "public_uuid" and name.endswith("_uuid"):
                reference = name.removesuffix("_uuid")
                item = self._get(OIL_REFERENCES[reference], value) if value is not None else None
                linked[reference] = item
                values[reference + "_id"] = item.id if item is not None else None
            elif name == "receipt_printed":
                values["receipt_file_metadata_flag"] = "printed" if value else None
            else:
                values[name] = (value or "") if name in {"description", "payer_name"} else value
        self._validate_locations(linked)
        return values, linked

    def _validate_locations(self, links):
        records = [item for item in links.values() if item is not None]
        _require(len({self._building(item).id for item in records}) <= 1)
        apartment_ids = {item.id if isinstance(item, Apartment) else getattr(item, "apartment_id", None)
                         for item in records}
        apartment_ids.update(item.lease.apartment_id for item in records if type(item) is OIL_REFERENCES["lease_payer"])
        _require(len(apartment_ids - {None}) <= 1)
        lease_ids = {item.id if isinstance(item, Lease) else getattr(item, "lease_id", None)
                     for name, item in links.items() if item is not None and name != "payment"}
        _require(len(lease_ids - {None}) <= 1)

    def _restore_snapshot(self, snapshot, links):
        result = dict(snapshot)
        building = links["building"]
        if "reference_purchase_uuid" in result:
            uuid = result.pop("reference_purchase_uuid")
            purchase = self._get(OIL_REFERENCES["oil_purchase"], uuid) if uuid else None
            _require(purchase is None or purchase.building_id == building.id)
            result["reference_purchase_id"] = purchase.id if purchase else None
        if "layers" in result:
            _require(isinstance(result["layers"], list))
            result["layers"] = []
            for raw in snapshot["layers"]:
                _require(isinstance(raw, dict))
                layer = dict(raw)
                purchase_uuid = layer.pop("purchase_uuid", None)
                allocation_uuid = layer.pop("purchase_allocation_uuid", None)
                purchase = self._get(OIL_REFERENCES["oil_purchase"], purchase_uuid) if purchase_uuid else None
                allocation = self._get(OIL_MODELS["oil_purchase_allocations"], allocation_uuid) if allocation_uuid else None
                _require(purchase is None or purchase.building_id == building.id)
                _require(allocation is None or (
                    purchase is not None and allocation.oil_purchase_id == purchase.id
                    and allocation.apartment_id == links["apartment"].id
                ))
                layer.update(purchase_id=purchase.id if purchase else None,
                             purchase_allocation_id=allocation.id if allocation else None)
                result["layers"].append(layer)
        return result

    def _restore_assessment(self, public_uuid, snapshot, settlement, payer):
        assessment = self._find(CommonChargeAssessment, public_uuid)
        if assessment is not None:
            _require(assessment.lease_payer_id == payer.id and assessment.apartment_id == settlement.apartment_id)
            return assessment
        _require(isinstance(snapshot, dict))
        try:
            year, month = snapshot["year"], snapshot["month"]
            date(year, month, 1)
            due, paid = Decimal(snapshot["amount_due"]), Decimal(snapshot["amount_paid"])
            due_date = date.fromisoformat(snapshot["due_date"]) if snapshot.get("due_date") else None
            _require(due.is_finite() and paid.is_finite() and due >= 0 and paid >= 0)
            _require(snapshot["currency"] == settlement.currency)
            status = snapshot["status"]
        except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
            raise ImportValidationError(_INVALID_LINK) from exc
        statement = self.session.scalar(select(CommonChargeStatement).where(
            CommonChargeStatement.organization_id == self.org_id,
            CommonChargeStatement.building_id == settlement.building_id,
            CommonChargeStatement.year == year, CommonChargeStatement.month == month,
        ))
        if statement is None:
            statement = CommonChargeStatement(
                organization_id=self.org_id, building_id=settlement.building_id,
                year=year, month=month, currency=settlement.currency,
                total_amount=due, status="issued",
            )
            self.session.add(statement)
            self.session.flush()
        candidates = [a for a in statement.assessments if a.lease_payer_id == payer.id
                      and a.apartment_id == settlement.apartment_id and a.payer_responsibility == "tenant"]
        _require(len(candidates) <= 1)
        # Statement recalculation can produce the same assessment with a new UUID.
        if candidates:
            assessment = candidates[0]
            assessment.public_uuid = public_uuid
            assessment.amount_due, assessment.amount_paid, assessment.status = due, paid, status
            assessment.due_date = due_date
        else:
            assessment = CommonChargeAssessment(
                organization_id=self.org_id, public_uuid=public_uuid, statement_id=statement.id,
                apartment_id=settlement.apartment_id, lease_id=payer.lease_id, lease_payer_id=payer.id,
                payer_responsibility="tenant", currency=settlement.currency,
                amount_due=due, amount_paid=paid, status=status, due_date=due_date,
            )
            self.session.add(assessment)
        self.session.flush()
        self.session.expire(statement, ["assessments"])
        if statement.status != "void":
            statement.status = (
                "paid" if all(a.status == "paid" for a in statement.assessments)
                else "partially_paid" if any(a.amount_paid for a in statement.assessments)
                else "issued"
            )
        self.cache[CommonChargeAssessment, public_uuid] = assessment
        return assessment

    def _restore_offsets(self, details, links, expected_amount):
        settlement, payer = links["settlement"], links["lease_payer"]
        result = []
        applied = Decimal(0)
        for raw in details:
            _require(isinstance(raw, dict))
            detail = dict(raw)
            target_type, target_uuid = detail.get("target_type"), detail.get("target_uuid")
            _require(target_type in OFFSET_TARGETS and isinstance(target_uuid, str))
            try:
                amount = Decimal(detail["applied_amount"])
            except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
                raise ImportValidationError(_INVALID_LINK) from exc
            _require(amount.is_finite() and amount > 0)
            applied += amount
            snapshot = detail.pop("assessment", None)
            if target_type == "common_charge_assessment":
                item = self._restore_assessment(target_uuid, snapshot, settlement, payer)
                bill_id = None
            else:
                item = self._get(ExpenseAllocation, target_uuid)
                bill = self._get(ExpenseBill, detail.get("expense_bill_uuid"))
                _require(item.expense_bill_id == bill.id and bill.building_id == settlement.building_id)
                bill_id = bill.id
            _require(item.lease_payer_id == payer.id and item.apartment_id == settlement.apartment_id
                     and item.currency == settlement.currency)
            detail.pop("expense_bill_uuid", None)
            result.append(dict(detail, target_id=item.id, expense_bill_id=bill_id))
        _require(applied == expected_amount)
        return result

    def _write_row(self, collection, row):
        model = OIL_MODELS[collection]
        values, links = self._values(row)
        if collection == "oil_purchase_allocations":
            bill = links["expense_bill"]
            purchase = links["oil_purchase"]
            if bill is not None:
                _require(bill.building_id == purchase.building_id)
                _require(purchase.expense_bill_id is None or purchase.expense_bill_id == bill.id, _CONFLICT)
                if purchase.expense_bill_id is None:
                    owner = self.session.scalar(select(OIL_REFERENCES["oil_purchase"]).where(
                        OIL_REFERENCES["oil_purchase"].organization_id == self.org_id,
                        OIL_REFERENCES["oil_purchase"].expense_bill_id == bill.id,
                    ))
                    _require(owner is None or owner.id == purchase.id, _CONFLICT)
                    purchase.expense_bill_id = bill.id
                    self.session.flush()
        elif collection == "expense_allocations":
            bill = links["expense_bill"]
            values.update(
                building_id=bill.building_id,
                collection_mode=bill.collection_mode,
                beneficiary_type=bill.beneficiary_type,
                beneficiary_unit_owner_id=bill.beneficiary_unit_owner_id,
            )
        elif collection == "oil_tank_settlements":
            values["valuation_snapshot"] = self._restore_snapshot(row.valuation_snapshot, links)
        elif collection == "oil_tank_settlement_payers":
            values["offset_details"] = self._restore_offsets(row.offset_details, links, row.offset_amount)
        elif collection == "private_bill_payments":
            values["base_currency"] = values.pop("currency")
            values["payment_domain"] = "private_bill"
        elif collection == "private_bill_payment_allocations":
            payment, bill = links["payment"], links["expense_bill"]
            allocation = links["expense_allocation"]
            _require(payment.payment_domain == "private_bill")
            _require(bill.collection_mode == "standalone", "Δεν επιτρέπεται εξόφληση μηνιαίας δαπάνης ως ειδικής.")
            _require(
                bill.apartment_id == payment.apartment_id
                or (bill.apartment_id is None and allocation is not None and allocation.apartment_id == payment.apartment_id)
            )
            _require(values["lease_payer_id"] == payment.lease_payer_id and values["unit_owner_id"] == payment.unit_owner_id)
            _require(allocation is None or (
                allocation.expense_bill_id == bill.id and allocation.lease_payer_id == payment.lease_payer_id
                and allocation.unit_owner_id == payment.unit_owner_id
            ))
            values.update(payment_domain="private_bill", target_type="specific_bill")
        existing = self._find(model, row.public_uuid)
        if existing is not None:
            for key, value in values.items():
                actual = getattr(existing, key)
                if key == "receipt_file_metadata_flag" and actual != "printed":
                    actual = None
                _require(actual == value, _CONFLICT)
            return False
        item = model(organization_id=self.org_id, **values)
        if hasattr(model, "created_by_user_id"):
            item.created_by_user_id = self.auth.user.id
        self.session.add(item)
        self.session.flush()
        self.cache[model, row.public_uuid] = item
        return True

    def write(self, bundle, counts):
        for collection in OIL_MODELS:
            for row in getattr(bundle, collection):
                if self._write_row(collection, row):
                    counts[collection + "_created"] += 1
