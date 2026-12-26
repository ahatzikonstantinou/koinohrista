"""Export the oil ledger and preserve the public identity of historical references."""

from dataclasses import fields

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.importer._oil_references import OFFSET_TARGETS, OIL_MODELS, OIL_REFERENCES
from app.importer.schema import OIL_LEDGER_SHEETS, WorkbookBundle


class OilWorkbookExport:
    def __init__(self, session: Session, org_id: int) -> None:
        self.session = session
        self.org_id = org_id
        self.cache = {}

    def lookup(self, model, item_id):
        if item_id is None:
            return None
        key = (model, item_id)
        if key not in self.cache:
            self.cache[key] = self.session.scalar(select(model).where(
                model.organization_id == self.org_id, model.id == item_id,
            ))
        return self.cache[key]

    def uuid(self, reference, item_id):
        item = self.lookup(OIL_REFERENCES[reference], item_id)
        return item.public_uuid if item is not None else None

    def valuation_snapshot(self, snapshot):
        result = dict(snapshot)
        if "reference_purchase_id" in result:
            result["reference_purchase_uuid"] = self.uuid("oil_purchase", result.pop("reference_purchase_id"))
        if "layers" in result:
            result["layers"] = []
            for layer in snapshot["layers"]:
                portable = dict(layer)
                for field in ("purchase", "purchase_allocation"):
                    item_id = portable.pop(f"{field}_id", None)
                    model = OIL_REFERENCES["oil_purchase"] if field == "purchase" else OIL_MODELS["oil_purchase_allocations"]
                    item = self.lookup(model, item_id)
                    portable[f"{field}_uuid"] = item.public_uuid if item is not None else None
                result["layers"].append(portable)
        return result

    def offset_details(self, details):
        result = []
        for detail in details:
            portable = dict(detail)
            target = self.lookup(OFFSET_TARGETS[detail["target_type"]], portable.pop("target_id"))
            portable["expense_bill_uuid"] = self.uuid("expense_bill", portable.pop("expense_bill_id", None))
            if target is not None and detail["target_type"] == "common_charge_assessment":
                statement = target.statement
                portable["assessment"] = {
                    "year": statement.year, "month": statement.month,
                    "amount_due": str(target.amount_due), "amount_paid": str(target.amount_paid),
                    "status": target.status, "currency": target.currency,
                    "due_date": target.due_date.isoformat() if target.due_date else None,
                }
            result.append(portable)
        return result

    def row(self, item, row_type):
        values = {}
        for field in fields(row_type):
            name = field.name
            if name != "public_uuid" and name.endswith("_uuid"):
                reference = name.removesuffix("_uuid")
                values[name] = self.uuid(reference, getattr(item, reference + "_id"))
            elif name == "valuation_snapshot":
                values[name] = self.valuation_snapshot(item.valuation_snapshot)
            elif name == "offset_details":
                values[name] = self.offset_details(item.offset_details)
            elif name == "receipt_printed":
                values[name] = item.receipt_file_metadata_flag == "printed"
            elif name == "currency" and type(item) is OIL_MODELS["private_bill_payments"]:
                values[name] = item.base_currency
            else:
                values[name] = getattr(item, name) if name not in ("description", "payer_name") else getattr(item, name) or None
        return row_type(**values)

    def load(self, bundle: WorkbookBundle) -> dict:
        parents = {
            "building_id": ("building", bundle.buildings),
            "apartment_id": ("apartment", bundle.apartments),
            "expense_bill_id": ("expense_bill", bundle.expense_bills),
        }
        ids = {}
        for key, (reference, rows) in parents.items():
            model = OIL_REFERENCES[reference]
            ids[key] = select(model.id).where(
                model.organization_id == self.org_id,
                model.public_uuid.in_([row.public_uuid for row in rows]),
            )
        result = {}
        for collection, row_type in OIL_LEDGER_SHEETS.values():
            model = OIL_MODELS[collection]
            query = select(model).where(model.organization_id == self.org_id).order_by(model.id)
            if collection == "oil_tank_settlement_payers":
                parent = OIL_MODELS["oil_tank_settlements"]
                query = query.where(model.settlement_id.in_(select(parent.id).where(
                    parent.organization_id == self.org_id, parent.apartment_id.in_(ids["apartment_id"]),
                )))
            elif collection == "private_bill_payment_allocations":
                parent = OIL_MODELS["private_bill_payments"]
                query = query.where(model.payment_id.in_(select(parent.id).where(
                    parent.organization_id == self.org_id, parent.apartment_id.in_(ids["apartment_id"]),
                    parent.payment_domain == "private_bill",
                )))
            else:
                for key, selected in ids.items():
                    if hasattr(model, key):
                        column = getattr(model, key)
                        query = query.where(column.is_(None) | column.in_(selected))
                if collection == "private_bill_payments":
                    query = query.where(model.payment_domain == "private_bill")
            result[collection] = tuple(self.row(item, row_type) for item in self.session.scalars(query))
        return result
