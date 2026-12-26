"""Property and period filtering for portable oil ledgers."""

from app.importer.schema import OIL_LEDGER_SHEETS


def scoped_oil_rows(bundle, scope, sheets, buildings, apartments, leases):
    """Apply the same property and period restrictions to rows parsed from a workbook."""
    if scope.silo not in (None, "ALL"):
        return {field: () for field, _ in OIL_LEDGER_SHEETS.values()}
    building_uuids = {row.public_uuid for row in buildings}
    apartment_uuids = {row.public_uuid for row in apartments}
    lease_uuids = {row.public_uuid for row in leases}
    addresses = {row.address.strip() or row.name.strip() for row in buildings}
    purchases = {row.public_uuid: row for row in bundle.oil_purchases if row.building_address in addresses}
    bills = {row.public_uuid: row for row in bundle.expense_bills if row.building_address in addresses}

    def period(year, month):
        return (scope.year is None or year == scope.year) and (scope.month is None or month == scope.month)

    def location(row):
        building = getattr(row, "building_uuid", None)
        apartment = getattr(row, "apartment_uuid", None)
        lease = getattr(row, "lease_uuid", None)
        return (
            (building is None or building in building_uuids)
            and (apartment is None or apartment in apartment_uuids)
            and (lease is None or lease in lease_uuids)
            and (scope.lease_uuids is None or lease in lease_uuids)
        )

    settlements = {
        row.public_uuid for row in bundle.oil_tank_settlements
        if location(row) and period(row.settlement_date.year, row.settlement_date.month)
    }
    payments = {
        row.public_uuid for row in bundle.private_bill_payments
        if location(row) and period(row.payment_date.year, row.payment_date.month)
    }
    predicates = {
        "oil_purchase_allocations": lambda r: location(r) and r.oil_purchase_uuid in purchases and period(
            purchases[r.oil_purchase_uuid].billing_year or purchases[r.oil_purchase_uuid].purchase_date.year,
            purchases[r.oil_purchase_uuid].billing_month or purchases[r.oil_purchase_uuid].purchase_date.month,
        ),
        "expense_allocations": lambda r: location(r) and r.expense_bill_uuid in bills and period(
            bills[r.expense_bill_uuid].billing_year, bills[r.expense_bill_uuid].billing_month,
        ),
        "oil_tank_settlements": lambda r: r.public_uuid in settlements,
        "oil_tank_settlement_payers": lambda r: r.settlement_uuid in settlements,
        "private_bill_payments": lambda r: r.public_uuid in payments,
        "private_bill_payment_allocations": lambda r: r.payment_uuid in payments,
        "reserve_fund_entries": lambda r: location(r) and period(r.entry_date.year, r.entry_date.month),
    }
    return {
        field: tuple(filter(predicates[field], getattr(bundle, field))) if sheet in sheets else ()
        for sheet, (field, _) in OIL_LEDGER_SHEETS.items()
    }
