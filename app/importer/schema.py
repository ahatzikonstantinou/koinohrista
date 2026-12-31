"""Canonical workbook schema, sheet constants, and preview/commit DTOs for v2 import/export.

Zero framework or database dependencies (pure frozen dataclasses).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

SCHEMA_VERSION = "2.0"
META_SHEET_NAME = "_koinohrista_meta"

SHEET_BUILDINGS = "Κτήρια"
SHEET_APARTMENTS_OWNERS = "Διαμερίσματα & Ιδιοκτήτες"
SHEET_OCCUPANCY_PERIODS = "Περίοδοι Κατοίκησης"
SHEET_ALLOCATION_PROFILES = "Προφίλ Κατανομής"
SHEET_LEASES = "Μισθωτήρια"
SHEET_EXPENSE_BILLS = "Δαπάνες"
SHEET_PAYMENTS = "Πληρωμές"
SHEET_CARRYOVERS = "Μεταφορές Υπολοίπων"
SHEET_OIL_PURCHASES = "Αγορές Πετρελαίου"
SHEET_OIL_MEASUREMENTS = "Μετρήσεις Πετρελαίου"
SHEET_OIL_SETTLEMENTS = "Διακανονισμός Πετρελαίου"

SHEET_LEASE_RENT_TERMS = "Όροι Ενοικίου"
SHEET_LEASE_PAYERS = "Υπόχρεοι Μίσθωσης"
SHEET_RENT_CHARGES = "Χρεώσεις Ενοικίου"
SHEET_RENT_CHARGE_PAYERS = "Επιμερισμοί Υποχρέων"
SHEET_RENT_CHARGE_BENEFICIARIES = "Επιμερισμοί Δικαιούχων"
SHEET_RENT_PAYMENTS = "Πληρωμές Ενοικίου"
SHEET_RENT_PAYMENT_ALLOCATIONS = "Κατανομές Πληρωμών Ενοικίου"
SHEET_RENT_SETTLEMENTS = "Τακτοποιήσεις Ενοικίου"
SHEET_DEPOSIT_MOVEMENTS = "Κινήσεις Εγγύησης"

AMBIGUOUS_RENT_TARGET_MESSAGE = "Χρησιμοποιήστε τα χωριστά φύλλα πληρωμών και κατανομών ενοικίου με UUID."

CANONICAL_SHEETS: tuple[str, ...] = (
    SHEET_BUILDINGS,
    SHEET_APARTMENTS_OWNERS,
    SHEET_OCCUPANCY_PERIODS,
    SHEET_ALLOCATION_PROFILES,
    SHEET_LEASES,
    SHEET_EXPENSE_BILLS,
    SHEET_PAYMENTS,
    SHEET_CARRYOVERS,
    SHEET_OIL_PURCHASES,
    SHEET_OIL_MEASUREMENTS,
    SHEET_OIL_SETTLEMENTS,
)

SHEET_TITLES_EN: dict[str, str] = {
    SHEET_BUILDINGS: "Buildings",
    SHEET_APARTMENTS_OWNERS: "Apartments & Owners",
    SHEET_OCCUPANCY_PERIODS: "Occupancy Periods",
    SHEET_ALLOCATION_PROFILES: "Allocation Profiles",
    SHEET_LEASES: "Leases",
    SHEET_EXPENSE_BILLS: "Expenses",
    SHEET_PAYMENTS: "Payments",
    SHEET_CARRYOVERS: "Carryovers",
    SHEET_OIL_PURCHASES: "Oil Purchases",
    SHEET_OIL_MEASUREMENTS: "Oil Measurements",
    SHEET_OIL_SETTLEMENTS: "Oil Settlements",
}

SHEET_HEADERS_EL: dict[str, tuple[str, ...]] = {
    SHEET_BUILDINGS: (
        "Όνομα Κτηρίου", "Οδός", "Πόλη", "Χώρα", "Βασικό Νόμισμα",
        "Μοντέλο Χρέωσης", "Δεξαμενή Πετρελαίου", "Αρχικό Αποθεματικό",
        "Μήκος Δεξαμενής (cm)", "Πλάτος Δεξαμενής (cm)", "Ύψος Δεξαμενής (cm)",
        "Ενεργό", "UUID Κτηρίου", "Συντελεστής (L/cm)",
        "Τύπος Περιόδου Ενοικίου", "Περιλαμβάνει Κοινόχρηστα", "Πολιτική Διόρθωσης μετά την Έκδοση",
    ),
    SHEET_APARTMENTS_OWNERS: (
        "Οδός Κτηρίου", "Διαμέρισμα", "Όροφος", "Τ.Μ.",
        "Τύπος Μονάδας", "Ένοικοι (Άτομα)", "Όριο Διανυκτερεύσεων STR",
        "Αριθμός Μητρώου ΑΜΑ/STR", "iCal URL", "Κωδικοί Ακινήτου (JSON)",
        "Ενεργό Διαμέρισμα", "UUID Διαμερίσματος", "Ιδιοκτήτης",
        "Ποσοστό Κυριότητας (%)", "Τύπος Κυριότητας", "Ισχύς Από",
        "Ισχύς Έως", "Αρ. Συμβολαίου", "Προτιμώμενο Νόμισμα",
        "IBAN Πληρωμής (Masked)", "Ενεργός Ιδιοκτήτης", "UUID Ιδιοκτήτη",
        "Email Ιδιοκτήτη", "Τηλέφωνο Ιδιοκτήτη", "Ταχυδρομική Διεύθυνση Ιδιοκτήτη",
        "Προτιμώμενη Αποστολή Ιδιοκτήτη",
    ),
    SHEET_OCCUPANCY_PERIODS: (
        "Οδός Κτηρίου", "Διαμέρισμα", "Ισχύς Από", "Κατάσταση Κατοίκησης",
        "Ισχύς Έως", "Όνομα Ενοίκου", "Email Ενοίκου", "Τηλέφωνο Ενοίκου",
        "Ταχυδρομική Διεύθυνση Ενοίκου", "Προτιμώμενη Αποστολή", "Σημειώσεις",
        "UUID Περιόδου Κατοίκησης",
    ),
    SHEET_ALLOCATION_PROFILES: (
        "Οδός Κτηρίου", "Όνομα Προφίλ", "Κωδικός Προφίλ",
        "Μέθοδος Κατανομής", "% Κλειστών Διαμερισμάτων", "Προεπιλογή",
        "Διαμέρισμα", "Τιμή Μεριδίου", "UUID Προφίλ",
        "Προεπιλεγμένος Τρόπος Είσπραξης", "Μέλος Υπομετρητή",
        "UUID Υπομετρητή", "Ετικέτα Υπομετρητή", "Αρχική Ένδειξη",
    ),
    SHEET_LEASES: (
        "Οδός Κτηρίου", "Διαμέρισμα", "Ένοικος", "Ημ/νία Έναρξης",
        "Ημ/νία Λήξης", "Μηνιαίο Ενοίκιο", "Νόμισμα", "Αρχικό Υπόλοιπο",
        "Εγγύηση", "Προσφώνηση (Φύλο)", "Επιπλέον Κουδούνι",
        "Ιδιοκατοίκηση", "Σημειώσεις", "UUID Μισθωτηρίου",
    ),
    SHEET_EXPENSE_BILLS: (
        "Οδός Κτηρίου", "Διαμέρισμα (Ειδική)", "Τίτλος Δαπάνης",
        "Έτος Χρέωσης", "Μήνας Χρέωσης", "Προφίλ Κατανομής",
        "Υπόχρεος", "Στον Μηνιαίο Πίνακα", "Παρακολούθηση Εξόφλησης",
        "Ημ/νία Λογαριασμού", "Λήξη Πληρωμής", "Έναρξη Υπενθύμισης",
        "Πάροχος", "Ημ/νία Πληρωμής Παρόχου", "Νόμισμα Πρωτότυπο",
        "Ποσό Πρωτότυπο", "Ισοτιμία", "Βασικό Νόμισμα",
        "Ποσό (Βάσης)", "Σημειώσεις", "UUID Δαπάνης", "Κατηγορία",
        "UUID Μίσθωσης", "Κατεύθυνση Εγγραφής", "Προέλευση Δαπάνης", "Χειροκίνητη Προσαρμογή",
        "Τρόπος Είσπραξης", "Κατάσταση Δαπάνης", "Τομέας",
        "Τύπος Δικαιούχου", "UUID Δικαιούχου Ιδιοκτήτη",
        "UUID Προφίλ", "UUID Διαμερίσματος", "Ποσά Χειροκίνητης Κατανομής",
    ),
    SHEET_PAYMENTS: (
        "Οδός Κτηρίου", "Διαμέρισμα", "Ημερομηνία Πληρωμής", "Πληρωτής",
        "Τύπος Πληρωτή", "Τρόπος Πληρωμής", "Στόχος Κατανομής",
        "Έτος Χρέωσης", "Μήνας Χρέωσης", "Νόμισμα Πρωτότυπο",
        "Ποσό Πρωτότυπο", "Ισοτιμία", "Βασικό Νόμισμα",
        "Ποσό (Βάσης)", "Παρακράτηση Φόρου", "Κατάσταση Επαλήθευσης",
        "Κωδικός Αναφοράς", "Εκτυπώθηκε Απόδειξη", "Σημειώσεις", "UUID Πληρωμής",
        "UUID Στόχου", "UUID Επιμερισμού Δαπάνης",
        "Τύπος Δικαιούχου", "UUID Δικαιούχου Ιδιοκτήτη",
    ),
    SHEET_CARRYOVERS: (
        "Οδός Κτηρίου", "Διαμέρισμα", "Έτος Χρέωσης", "Μήνας Χρέωσης",
        "Ένοικος", "Μεταφερόμενο Υπόλοιπο", "Ημ/νία Έκδοσης",
        "Σημειώσεις", "UUID Μεταφοράς", "Ευθύνη Χρέωσης", "UUID Ιδιοκτήτη",
    ),
    SHEET_OIL_PURCHASES: (
        "Οδός Κτηρίου", "Ημ/νία Αγοράς", "Στάθμη Πριν (cm)",
        "Στάθμη Μετά (cm)", "Λίτρα", "Τιμή / Λίτρο", "Συνολικό Κόστος",
        "Προμηθευτής", "Αρ. Παραστατικού", "Έτος Χρέωσης", "Μήνας Χρέωσης",
        "Σημειώσεις", "UUID Αγοράς",
    ),
    SHEET_OIL_MEASUREMENTS: (
        "Οδός Κτηρίου", "Ημερομηνία / Ώρα", "Στάθμη (cm)", "Λίτρα",
        "Αξία Αποθέματος", "Σημειώσεις", "UUID Μέτρησης",
        "Τύπος Μέτρησης", "Τιμή / Λίτρο", "UUID Αγοράς Αναφοράς",
        "UUID Πηγής Αγοράς",
    ),
    SHEET_OIL_SETTLEMENTS: (
        "Οδός Κτηρίου", "Διαμέρισμα", "Ένοικος", "Τύπος Διακανονισμού",
        "Ημερομηνία", "Στάθμη (cm)", "Λίτρα", "Τιμή / Λίτρο", "Ποσό",
        "Ημ/νία Αναφοράς Αγοράς", "Σημειώσεις", "UUID Διακανονισμού",
        "UUID Μίσθωσης", "UUID Αγοράς Αναφοράς",
    ),
}

SHEET_HEADERS_EN: dict[str, tuple[str, ...]] = {
    SHEET_BUILDINGS: (
        "Building Name", "Address", "City", "Country", "Base Currency",
        "Billing Model", "Has Oil Tank", "Initial Reserve Fund",
        "Tank Length (cm)", "Tank Width (cm)", "Tank Height (cm)",
        "Active", "Building UUID", "Liters per cm",
        "Rent Period Type", "Includes Common Charges", "Post-Issue Correction Mode",
    ),
    SHEET_APARTMENTS_OWNERS: (
        "Building Address", "Apartment", "Floor", "Sq.m.",
        "Unit Mode", "Occupants", "STR Night Cap",
        "STR License Number", "iCal URL", "Property Identifiers (JSON)",
        "Active Apartment", "Apartment UUID", "Owner",
        "Ownership Share (%)", "Ownership Type", "Valid From",
        "Valid To", "Deed Reference", "Preferred Currency",
        "Payout IBAN (Masked)", "Active Owner", "Owner UUID",
        "Owner Email", "Owner Phone", "Owner Postal Address", "Owner Preferred Delivery",
    ),
    SHEET_OCCUPANCY_PERIODS: (
        "Building Address", "Apartment", "Valid From", "Occupancy Status",
        "Valid To", "Occupant Name", "Occupant Email", "Occupant Phone",
        "Occupant Postal Address", "Preferred Delivery", "Notes", "Occupancy Period UUID",
    ),
    SHEET_ALLOCATION_PROFILES: (
        "Building Address", "Profile Name", "Profile Code",
        "Allocation Method", "Closed Unit Owner (%)", "Default",
        "Apartment", "Share Value", "Profile UUID",
        "Default Collection Mode", "Submeter Participant",
        "Submeter UUID", "Submeter Label", "Initial Reading",
    ),
    SHEET_LEASES: (
        "Building Address", "Apartment", "Tenant", "Start Date",
        "End Date", "Monthly Rent", "Currency", "Opening Balance",
        "Deposit", "Salutation (Gender)", "Extra Doorbell",
        "Owner Occupied", "Notes", "Lease UUID",
    ),
    SHEET_EXPENSE_BILLS: (
        "Building Address", "Apartment (Specific)", "Expense Title",
        "Billing Year", "Billing Month", "Allocation Profile",
        "Payer Responsibility", "Include in Monthly Sheet", "Track Settlement",
        "Bill Date", "Due Date", "Reminder Start Date", "Provider",
        "Provider Paid Date", "Original Currency", "Original Amount",
        "Exchange Rate", "Base Currency", "Base Amount", "Notes", "Expense UUID", "Category",
        "Lease UUID", "Entry Direction", "Expense Origin", "Manual Override",
        "Collection Mode", "Expense Status", "Silo",
        "Beneficiary Type", "Beneficiary Owner UUID",
        "Profile UUID", "Apartment UUID", "Manual Allocation Amounts",
    ),
    SHEET_PAYMENTS: (
        "Building Address", "Apartment", "Payment Date", "Payer",
        "Payer Type", "Payment Method", "Allocation Target",
        "Billing Year", "Billing Month", "Original Currency",
        "Original Amount", "Exchange Rate", "Base Currency",
        "Base Amount", "Withholding Tax", "Verification Status",
        "Reference Code", "Receipt Printed", "Notes", "Payment UUID",
        "Target UUID", "Expense Allocation UUID",
        "Beneficiary Type", "Beneficiary Owner UUID",
    ),
    SHEET_CARRYOVERS: (
        "Building Address", "Apartment", "Billing Year", "Billing Month",
        "Tenant", "Carryover Balance", "Issued Date", "Notes", "Carryover UUID",
        "Payer Responsibility", "Owner UUID",
    ),
    SHEET_OIL_PURCHASES: (
        "Building Address", "Purchase Date", "Level Before (cm)",
        "Level After (cm)", "Liters", "Price / Liter", "Total Cost",
        "Supplier", "Invoice Number", "Billing Year", "Billing Month",
        "Notes", "Purchase UUID",
    ),
    SHEET_OIL_MEASUREMENTS: (
        "Building Address", "Date / Time", "Level (cm)", "Liters",
        "Estimated Value", "Notes", "Measurement UUID",
        "Measurement Type", "Price / Liter", "Reference Purchase UUID",
        "Source Purchase UUID",
    ),
    SHEET_OIL_SETTLEMENTS: (
        "Building Address", "Apartment", "Tenant", "Settlement Type",
        "Date", "Level (cm)", "Liters", "Price / Liter", "Amount",
        "Reference Purchase Date", "Notes", "Settlement UUID",
        "Lease UUID", "Reference Purchase UUID",
    ),
}

# The rent ledger layout is consumed by the reader now and by the scoped writer in step 84.
_RENT_LAYOUT = {
    SHEET_LEASE_RENT_TERMS: ("Rent Terms", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Μισθωτηρίου", "Lease UUID"),
        ("Μηνιαίο Ποσό", "Monthly Amount"),
        ("Ισχύς Από", "Valid From"),
        ("Ισχύς Έως", "Valid To"),
        ("Κάλυψη Από", "Coverage From"),
        ("Κάλυψη Έως", "Coverage To"),
        ("Νόμισμα", "Currency"),
        ("Κύκλος Χρέωσης", "Billing Cycle"),
        ("Ημέρα Οφειλής", "Due Day"),
        ("Μέθοδος Αναλογίας", "Proration Strategy"),
        ("Κωδικός Ρήτρας", "Clause Code"),
        ("Προέλευση", "Source"),
        ("Στιγμιότυπο (JSON)", "Snapshot (JSON)"),
    )),
    SHEET_LEASE_PAYERS: ("Lease Payers", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Μισθωτηρίου", "Lease UUID"),
        ("Πληρωτής", "Payer"),
        ("Ρόλος Υποχρέου", "Payer Role"),
        ("Κατηγορία Χρέωσης", "Charge Category"),
        ("Τύπος Επιμερισμού", "Split Type"),
        ("Τιμή Επιμερισμού", "Split Value"),
        ("Ημέρες Χάριτος", "Grace Days"),
        ("Νόμισμα", "Currency"),
        ("Ενεργό", "Active"),
        ("Ισχύς Από", "Valid From"),
        ("Ισχύς Έως", "Valid To"),
        ("Email Μισθωτή", "Tenant Email"),
        ("Τηλέφωνο Μισθωτή", "Tenant Phone"),
    )),
    SHEET_RENT_CHARGES: ("Rent Charges", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Μισθωτηρίου", "Lease UUID"),
        ("UUID Όρου Ενοικίου", "Rent Term UUID"),
        ("Αρχή Περιόδου", "Period Start"),
        ("Τέλος Περιόδου", "Period End"),
        ("Κάλυψη Από", "Coverage From"),
        ("Κάλυψη Έως", "Coverage To"),
        ("Χρόνος Έκδοσης", "Issued At"),
        ("Λήξη Πληρωμής", "Due Date"),
        ("Συμβατικό Ποσό", "Contractual Amount"),
        ("Οφειλόμενο Ποσό", "Amount Due"),
        ("Νόμισμα", "Currency"),
        ("Προέλευση", "Source"),
        ("Στιγμιότυπο (JSON)", "Snapshot (JSON)"),
    )),
    SHEET_RENT_CHARGE_PAYERS: ("Rent Charge Payers", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Χρέωσης Ενοικίου", "Rent Charge UUID"),
        ("UUID Υποχρέου Μίσθωσης", "Lease Payer UUID"),
        ("Ποσό Υποχρέου", "Payer Amount"),
        ("Τύπος Κατανομής", "Allocation Type"),
        ("Τιμή Κατανομής", "Allocation Value"),
        ("Λήξη Πληρωμής", "Due Date"),
        ("Ημέρες Χάριτος", "Grace Days"),
        ("Ισχύς Από", "Valid From"),
        ("Ισχύς Έως", "Valid To"),
        ("Νόμισμα", "Currency"),
        ("Στιγμιότυπο (JSON)", "Snapshot (JSON)"),
    )),
    SHEET_RENT_CHARGE_BENEFICIARIES: ("Rent Charge Beneficiaries", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Χρέωσης Ενοικίου", "Rent Charge UUID"),
        ("UUID Ιδιοκτήτη", "Owner UUID"),
        ("Αναμενόμενο Ποσό", "Expected Amount"),
        ("Τύπος Κυριότητας", "Ownership Type"),
        ("Ποσοστό Κυριότητας (%)", "Ownership Share (%)"),
        ("Νόμισμα", "Currency"),
        ("Στιγμιότυπο (JSON)", "Snapshot (JSON)"),
    )),
    SHEET_RENT_PAYMENTS: ("Rent Payments", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Μισθωτηρίου", "Lease UUID"),
        ("UUID Υποχρέου Μίσθωσης", "Lease Payer UUID"),
        ("Ημερομηνία Πληρωμής", "Payment Date"),
        ("Τύπος Πληρωτή", "Payer Type"),
        ("Τρόπος Πληρωμής", "Payment Method"),
        ("Νόμισμα Πρωτότυπο", "Original Currency"),
        ("Ποσό Πρωτότυπο", "Original Amount"),
        ("Ισοτιμία", "Exchange Rate"),
        ("Νόμισμα", "Currency"),
        ("Ποσό (Βάσης)", "Base Amount"),
        ("Παρακράτηση Φόρου", "Withholding Tax"),
        ("Κατάσταση Επαλήθευσης", "Verification Status"),
        ("Κωδικός Αναφοράς", "Reference Code"),
        ("Εκτυπώθηκε Απόδειξη", "Receipt Printed"),
        ("Σημειώσεις", "Notes"),
    )),
    SHEET_RENT_PAYMENT_ALLOCATIONS: ("Rent Payment Allocations", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Πληρωμής", "Payment UUID"),
        ("UUID Υποχρέου Χρέωσης", "Rent Charge Payer UUID"),
        ("Κατανεμηθέν Ποσό", "Allocated Amount"),
        ("Νόμισμα", "Currency"),
        ("Σημειώσεις", "Notes"),
    )),
    SHEET_RENT_SETTLEMENTS: ("Rent Settlements", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Υποχρέου Χρέωσης", "Rent Charge Payer UUID"),
        ("Ποσό", "Amount"),
        ("Νόμισμα", "Currency"),
        ("Τύπος Τακτοποίησης", "Settlement Type"),
        ("Αιτιολογία", "Reason"),
        ("Χρόνος Ισχύος", "Effective At"),
        ("UUID Στόχου", "Target UUID"),
        ("Προέλευση", "Source"),
        ("Στιγμιότυπο (JSON)", "Snapshot (JSON)"),
    )),
    SHEET_DEPOSIT_MOVEMENTS: ("Deposit Movements", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Μισθωτηρίου", "Lease UUID"),
        ("Τύπος Κίνησης", "Movement Type"),
        ("Ποσό", "Amount"),
        ("Νόμισμα", "Currency"),
        ("Αιτιολογία", "Reason"),
        ("Χρόνος Ισχύος", "Effective At"),
        ("UUID Χρέωσης Ενοικίου", "Rent Charge UUID"),
        ("UUID Υποχρέου Χρέωσης", "Rent Charge Payer UUID"),
        ("UUID Τακτοποίησης", "Rent Settlement UUID"),
    )),
}
SHEET_TITLES_EN.update({sheet: title for sheet, (title, _) in _RENT_LAYOUT.items()})
SHEET_HEADERS_EL.update({sheet: tuple(el for el, _ in columns) for sheet, (_, columns) in _RENT_LAYOUT.items()})
SHEET_HEADERS_EN.update({sheet: tuple(en for _, en in columns) for sheet, (_, columns) in _RENT_LAYOUT.items()})


IGNORED_LEGACY_SHEETS: frozenset[str] = frozenset(
    {
        "Sheet1",
        "Sheet2",
        "Επισκόπηση",
        "Οδηγίες χρήσης",
        "Απόδειξη",
        "Πίνακας κοινοχρήστων Ευδόξου",
    }
)

_ZERO = Decimal("0.0000")
_ONE_FX = Decimal("1.000000")
_THIRTY = Decimal("30.0000")
_HUNDRED = Decimal("100.0000")


@dataclass(frozen=True, slots=True)
class BuildingRow:
    """Canonical spreadsheet row representing a building."""

    name: str
    address: str = ""
    city: str = ""
    country_code: str = "GR"
    base_currency: str = "EUR"
    billing_model: str = "monthly_actual"
    rent_period_type: str = "calendar_month"
    includes_utilities: bool = True
    post_issue_correction_mode: str | None = None
    has_oil_tank: bool | None = None
    initial_reserve_fund: Decimal = _ZERO
    oil_tank_length_cm: Decimal | None = None
    oil_tank_width_cm: Decimal | None = None
    oil_tank_height_cm: Decimal | None = None
    oil_cm_to_liters: Decimal | None = None
    beneficiary_name: str | None = None
    iban_masked: str | None = None
    is_active: bool = True
    public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class ApartmentRow:
    """Canonical spreadsheet row representing an apartment/unit within a building."""

    building_address: str
    name: str
    floor: str | None = None
    sqm: Decimal | None = None
    unit_mode: str = "long_term"
    occupant_count: int = 1
    str_night_cap: int | None = None
    str_license_number: str | None = None
    ical_import_url: str | None = None
    property_identifiers: dict[str, Any] = field(default_factory=dict)
    is_active: bool = True
    public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class OwnerRow:
    """Canonical spreadsheet row representing an owner/co-owner share for an apartment."""

    building_address: str
    apartment_name: str
    owner_name: str
    ownership_share_pct: Decimal = _HUNDRED
    ownership_type: str = "full_ownership"
    valid_from: date | None = None
    valid_to: date | None = None
    acquisition_reason: str = "initial"
    deed_reference: str | None = None
    preferred_currency: str | None = None
    payout_iban_masked: str | None = None
    is_active: bool = True
    public_uuid: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    postal_address: str | None = None
    preferred_delivery: str | None = None


@dataclass(frozen=True, slots=True)
class OccupancyPeriodRow:
    """Canonical apartment occupancy history independent of rental contracts."""

    building_address: str
    apartment_name: str
    valid_from: date
    status: str
    valid_to: date | None = None
    occupant_display_name: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    postal_address: str | None = None
    preferred_delivery: str | None = None
    notes: str | None = None
    public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class AllocationShareRow:
    """Canonical spreadsheet row representing a unit weight in a custom allocation profile."""

    building_address: str
    profile_name: str
    apartment_name: str
    share_value: Decimal
    profile_code: str = "custom"
    allocation_method: str = "per_mill"
    closed_unit_owner_pct: Decimal = _THIRTY
    is_default: bool = False
    profile_public_uuid: str | None = None
    default_collection_mode: str = "common_charges"
    is_submeter_participant: bool | None = None
    submeter_uuid: str | None = None
    submeter_label: str | None = None
    initial_reading: Decimal | None = None


@dataclass(frozen=True, slots=True)
class LeaseRow:
    """Canonical spreadsheet row representing a tenancy or owner-occupancy period."""

    building_address: str
    apartment_name: str
    tenant_name: str
    start_date: date
    end_date: date | None = None
    monthly_rent: Decimal = _ZERO
    currency: str = "EUR"
    opening_balance: Decimal = _ZERO
    deposit_amount: Decimal = _ZERO
    salutation_gender: str | None = None
    extra_doorbell_name: str | None = None
    is_owner_occupied: bool = False
    is_active: bool = True
    notes: str | None = None
    public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class ExpenseBillRow:
    """Canonical spreadsheet row representing a building or unit expense bill."""

    building_address: str
    title: str
    billing_year: int
    billing_month: int
    amount_base: Decimal
    apartment_name: str | None = None
    allocation_profile_name: str | None = None
    category: str = "general"
    payer_responsibility: str = "tenant"
    include_in_monthly_sheet: bool = True
    track_settlement: bool = False
    bill_date: date | None = None
    due_date: date | None = None
    reminder_start_date: date | None = None
    provider_name: str | None = None
    provider_paid_date: date | None = None
    currency_original: str = "EUR"
    amount_original: Decimal | None = None
    exchange_rate_to_base: Decimal = _ONE_FX
    base_currency: str = "EUR"
    notes: str | None = None
    public_uuid: str | None = None
    lease_uuid: str | None = None
    entry_direction: str = "charge"
    origin_type: str = "manual"
    manual_override: bool = False
    collection_mode: str | None = None
    status: str = "issued"
    silo: str = "building"
    beneficiary_type: str = "building"
    beneficiary_unit_owner_uuid: str | None = None
    allocation_profile_uuid: str | None = None
    apartment_uuid: str | None = None
    manual_amounts: dict[str, str] | None = None


@dataclass(frozen=True, slots=True)
class PaymentRow:
    """Canonical spreadsheet row representing an incoming payment and its target allocation."""

    building_address: str
    apartment_name: str
    payment_date: date
    amount_base: Decimal
    payer_name: str | None = None
    payer_type: str = "tenant"
    payment_method: str = "bank_transfer"
    target_type: str = "common_charge_assessment"
    billing_year: int | None = None
    billing_month: int | None = None
    reference_purchase_date: date | None = None
    currency_original: str = "EUR"
    amount_original: Decimal | None = None
    exchange_rate_to_base: Decimal = _ONE_FX
    base_currency: str = "EUR"
    withholding_tax_amount: Decimal = _ZERO
    verification_status: str = "verified"
    reference_code: str | None = None
    receipt_printed: bool = False
    notes: str | None = None
    public_uuid: str | None = None
    allocation_target_uuid: str | None = None
    expense_allocation_uuid: str | None = None
    beneficiary_type: str | None = None
    beneficiary_unit_owner_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class OilPurchaseRow:
    """Canonical spreadsheet row representing a heating-oil delivery invoice."""

    building_address: str
    purchase_date: date
    liters: Decimal
    price_per_liter: Decimal
    total_cost: Decimal
    level_before_cm: Decimal | None = None
    level_after_cm: Decimal | None = None
    supplier_name: str | None = None
    invoice_number: str | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    remaining_liters: Decimal | None = None
    provider_paid_date: date | None = None
    notes: str | None = None
    public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class OilTankBalanceRow:
    """Canonical spreadsheet row representing an oil tank level/valuation snapshot."""

    building_address: str
    measured_at: datetime | date
    level_cm: Decimal | None = None
    liters: Decimal = _ZERO
    unit_price: Decimal | None = None
    estimated_value: Decimal = _ZERO
    measurement_type: str = "periodic"
    apartment_name: str | None = None
    tenant_name: str | None = None
    reference_purchase_date: date | None = None
    settled_date: date | None = None
    notes: str | None = None
    public_uuid: str | None = None
    lease_uuid: str | None = None
    reference_purchase_uuid: str | None = None
    source_purchase_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class CarryoverRow:
    """Canonical spreadsheet row representing a carried-over common-charge balance."""

    building_address: str
    apartment_name: str
    billing_year: int
    billing_month: int
    tenant_name: str
    carryover_balance: Decimal
    issued_date: date | None = None
    notes: str | None = None
    public_uuid: str | None = None
    payer_responsibility: str = "tenant"
    unit_owner_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class LeaseRentTermRow:
    public_uuid: str
    lease_uuid: str
    monthly_amount: Decimal
    valid_from: date
    valid_to: date | None
    coverage_from: date | None
    coverage_to: date | None
    currency: str
    billing_cycle: str
    due_day: int
    proration_strategy: str
    clause_code: str | None
    source: str
    snapshot: dict[str, Any]


@dataclass(frozen=True, slots=True)
class LeasePayerRow:
    public_uuid: str
    lease_uuid: str
    payer_name: str
    payer_role: str
    charge_category: str
    split_type: str
    split_value: Decimal
    grace_days: int
    currency: str
    is_active: bool
    valid_from: date | None
    valid_to: date | None
    contact_email: str | None = None
    contact_phone: str | None = None


@dataclass(frozen=True, slots=True)
class RentChargeRow:
    public_uuid: str
    lease_uuid: str
    rent_term_uuid: str | None
    period_start: date
    period_end: date
    coverage_from: date
    coverage_to: date
    issued_at: datetime
    due_date: date | None
    contractual_amount: Decimal
    amount_due: Decimal
    currency: str
    source: str
    snapshot: dict[str, Any]


@dataclass(frozen=True, slots=True)
class RentChargePayerRow:
    public_uuid: str
    rent_charge_uuid: str
    lease_payer_uuid: str
    amount_responsible: Decimal
    allocation_type: str
    allocation_value: Decimal
    due_date: date | None
    grace_days: int
    valid_from: date | None
    valid_to: date | None
    currency: str
    snapshot: dict[str, Any]


@dataclass(frozen=True, slots=True)
class RentChargeBeneficiaryRow:
    public_uuid: str
    rent_charge_uuid: str
    beneficiary_uuid: str
    amount_expected: Decimal
    ownership_right: str
    share_percentage: Decimal
    currency: str
    snapshot: dict[str, Any]


@dataclass(frozen=True, slots=True)
class RentPaymentRow:
    public_uuid: str
    lease_uuid: str
    lease_payer_uuid: str | None
    payment_date: date
    payer_type: str
    payment_method: str
    currency_original: str
    amount_original: Decimal | None
    exchange_rate_to_base: Decimal
    currency: str
    amount_base: Decimal
    withholding_tax_amount: Decimal
    verification_status: str
    reference_code: str | None
    receipt_printed: bool
    notes: str | None


@dataclass(frozen=True, slots=True)
class RentPaymentAllocationRow:
    public_uuid: str
    payment_uuid: str
    rent_charge_payer_uuid: str
    allocated_amount: Decimal
    currency: str
    notes: str | None


@dataclass(frozen=True, slots=True)
class RentSettlementRow:
    public_uuid: str
    rent_charge_payer_uuid: str
    amount: Decimal
    currency: str
    settlement_type: str
    reason: str
    effective_at: datetime
    target_uuid: str | None
    source: str
    snapshot: dict[str, Any]


@dataclass(frozen=True, slots=True)
class DepositMovementRow:
    public_uuid: str
    lease_uuid: str
    movement_type: str
    amount: Decimal
    currency: str
    reason: str
    effective_at: datetime
    rent_charge_uuid: str | None
    rent_charge_payer_uuid: str | None
    rent_settlement_uuid: str | None


RENT_LEDGER_SHEETS = {
    SHEET_LEASE_RENT_TERMS: ("lease_rent_terms", LeaseRentTermRow),
    SHEET_LEASE_PAYERS: ("lease_payers", LeasePayerRow),
    SHEET_RENT_CHARGES: ("rent_charges", RentChargeRow),
    SHEET_RENT_CHARGE_PAYERS: ("rent_charge_payers", RentChargePayerRow),
    SHEET_RENT_CHARGE_BENEFICIARIES: ("rent_charge_beneficiaries", RentChargeBeneficiaryRow),
    SHEET_RENT_PAYMENTS: ("rent_payments", RentPaymentRow),
    SHEET_RENT_PAYMENT_ALLOCATIONS: ("rent_payment_allocations", RentPaymentAllocationRow),
    SHEET_RENT_SETTLEMENTS: ("rent_settlements", RentSettlementRow),
    SHEET_DEPOSIT_MOVEMENTS: ("deposit_movements", DepositMovementRow),
}


def is_payment_profile_key(key: str) -> bool:
    """Identify payment destination fields that are excluded from rent exchange."""
    name = "".join(char for char in key.casefold() if char.isalnum())
    return any(part in name for part in ("iban", "bic", "bankaccount", "paymentprofile", "iris", "sepa", "swift"))


def exchange_rent_snapshot(value: Any) -> Any:
    """Keep the portable parts of a rent snapshot at the workbook boundary."""
    if isinstance(value, dict):
        return {
            key: exchange_rent_snapshot(child) for key, child in value.items()
            if key.casefold() != "id" and not key.casefold().endswith("_id")
            and not is_payment_profile_key(key)
        }
    if isinstance(value, (list, tuple)):
        return [exchange_rent_snapshot(child) for child in value]
    return value


SHEET_OIL_PURCHASE_ALLOCATIONS = "Κατανομές Αγορών Πετρελαίου"
SHEET_EXPENSE_ALLOCATIONS = "Επιμερισμοί Δαπανών"
SHEET_OIL_TANK_SETTLEMENTS = "Οικονομικοί Διακανονισμοί"
SHEET_OIL_TANK_SETTLEMENT_PAYERS = "Υπόχρεοι Διακανονισμού"
SHEET_RESERVE_FUND_ENTRIES = "Κινήσεις Αποθεματικού"
SHEET_PRIVATE_BILL_PAYMENTS = "Πληρωμές Ειδικών Δαπανών"
SHEET_PRIVATE_BILL_PAYMENT_ALLOCATIONS = "Κατανομές Ειδικών Πληρωμών"


@dataclass(frozen=True, slots=True)
class OilPurchaseAllocationRow:
    public_uuid: str
    oil_purchase_uuid: str
    apartment_uuid: str
    lease_uuid: str | None
    allocation_profile_uuid: str | None
    expense_bill_uuid: str | None
    payer_responsibility: str
    share_pct: Decimal
    allocated_liters: Decimal
    allocated_amount: Decimal
    is_closed_unit: bool
    notes: str | None


@dataclass(frozen=True, slots=True)
class ExpenseAllocationRow:
    public_uuid: str
    expense_bill_uuid: str
    apartment_uuid: str
    lease_uuid: str | None
    lease_payer_uuid: str | None
    unit_owner_uuid: str | None
    payer_responsibility: str
    payer_name: str | None
    share_pct: Decimal
    currency: str
    amount_due: Decimal
    amount_paid: Decimal
    status: str
    due_date: date | None
    notes: str | None


@dataclass(frozen=True, slots=True)
class OilTankSettlementRow:
    public_uuid: str
    building_uuid: str
    apartment_uuid: str
    lease_uuid: str
    oil_tank_balance_uuid: str
    expense_bill_uuid: str | None
    settlement_type: str
    settlement_date: date
    currency: str
    valuation_method: str
    remaining_liters: Decimal
    effective_unit_price: Decimal
    tank_total_value: Decimal
    share_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal
    status: str
    manual_override: bool
    valuation_snapshot: dict
    notes: str | None


@dataclass(frozen=True, slots=True)
class OilTankSettlementPayerRow:
    public_uuid: str
    settlement_uuid: str
    lease_payer_uuid: str
    payer_name: str
    split_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal
    offset_details: list


@dataclass(frozen=True, slots=True)
class ReserveFundEntryRow:
    public_uuid: str
    building_uuid: str
    apartment_uuid: str | None
    lease_uuid: str | None
    lease_payer_uuid: str | None
    oil_tank_settlement_uuid: str | None
    payment_uuid: str | None
    entry_date: date
    entry_type: str
    party_type: str
    source_type: str
    currency: str
    amount: Decimal
    manual_override: bool
    description: str | None
    notes: str | None


@dataclass(frozen=True, slots=True)
class PrivateBillPaymentRow:
    public_uuid: str
    building_uuid: str
    apartment_uuid: str
    lease_uuid: str | None
    lease_payer_uuid: str | None
    unit_owner_uuid: str | None
    payer_type: str
    payment_date: date
    payment_method: str
    currency_original: str
    amount_original: Decimal | None
    exchange_rate_to_base: Decimal
    currency: str
    amount_base: Decimal
    withholding_tax_amount: Decimal
    verification_status: str
    reference_code: str | None
    receipt_printed: bool
    notes: str | None


@dataclass(frozen=True, slots=True)
class PrivateBillPaymentAllocationRow:
    public_uuid: str
    payment_uuid: str
    expense_bill_uuid: str
    expense_allocation_uuid: str | None
    lease_payer_uuid: str | None
    unit_owner_uuid: str | None
    billing_year: int | None
    billing_month: int | None
    allocated_amount: Decimal
    notes: str | None


OIL_LEDGER_SHEETS = {
    SHEET_OIL_PURCHASE_ALLOCATIONS: ("oil_purchase_allocations", OilPurchaseAllocationRow),
    SHEET_EXPENSE_ALLOCATIONS: ("expense_allocations", ExpenseAllocationRow),
    SHEET_OIL_TANK_SETTLEMENTS: ("oil_tank_settlements", OilTankSettlementRow),
    SHEET_OIL_TANK_SETTLEMENT_PAYERS: ("oil_tank_settlement_payers", OilTankSettlementPayerRow),
    SHEET_RESERVE_FUND_ENTRIES: ("reserve_fund_entries", ReserveFundEntryRow),
    SHEET_PRIVATE_BILL_PAYMENTS: ("private_bill_payments", PrivateBillPaymentRow),
    SHEET_PRIVATE_BILL_PAYMENT_ALLOCATIONS: ("private_bill_payment_allocations", PrivateBillPaymentAllocationRow),
}

_OIL_LAYOUT = {
    SHEET_OIL_PURCHASE_ALLOCATIONS: ("Oil Purchase Allocations", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Αγοράς", "Oil Purchase UUID"),
        ("UUID Διαμερίσματος", "Apartment UUID"),
        ("UUID Μίσθωσης", "Lease UUID"),
        ("UUID Προφίλ", "Profile UUID"),
        ("UUID Δαπάνης", "Expense UUID"),
        ("Υπόχρεος", "Payer Responsibility"),
        ("Ποσοστό", "Share Percentage"),
        ("Λίτρα", "Allocated Liters"),
        ("Ποσό", "Allocated Amount"),
        ("Κλειστό Διαμέρισμα", "Closed Unit"),
        ("Σημειώσεις", "Notes"),
    )),
    SHEET_EXPENSE_ALLOCATIONS: ("Expense Allocations", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Δαπάνης", "Expense UUID"),
        ("UUID Διαμερίσματος", "Apartment UUID"),
        ("UUID Μίσθωσης", "Lease UUID"),
        ("UUID Υπόχρεου", "Lease Payer UUID"),
        ("UUID Ιδιοκτήτη", "Unit Owner UUID"),
        ("Υπόχρεος", "Payer Responsibility"),
        ("Όνομα Υπόχρεου", "Payer Name"),
        ("Ποσοστό", "Share Percentage"),
        ("Νόμισμα", "Currency"),
        ("Οφειλόμενο Ποσό", "Amount Due"),
        ("Εξοφλημένο Ποσό", "Amount Paid"),
        ("Κατάσταση", "Status"),
        ("Λήξη Πληρωμής", "Due Date"),
        ("Σημειώσεις", "Notes"),
    )),
    SHEET_OIL_TANK_SETTLEMENTS: ("Oil Tank Settlements", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Κτηρίου", "Building UUID"),
        ("UUID Διαμερίσματος", "Apartment UUID"),
        ("UUID Μίσθωσης", "Lease UUID"),
        ("UUID Μέτρησης", "Measurement UUID"),
        ("UUID Δαπάνης", "Expense UUID"),
        ("Τύπος Διακανονισμού", "Settlement Type"),
        ("Ημερομηνία Διακανονισμού", "Settlement Date"),
        ("Νόμισμα", "Currency"),
        ("Μέθοδος Αποτίμησης", "Valuation Method"),
        ("Υπόλοιπο Λίτρων", "Remaining Liters"),
        ("Πραγματική Τιμή Μονάδας", "Effective Unit Price"),
        ("Συνολική Αξία Δεξαμενής", "Tank Total Value"),
        ("Ποσοστό", "Share Percentage"),
        ("Μικτό Ποσό", "Gross Amount"),
        ("Ποσό Συμψηφισμού", "Offset Amount"),
        ("Καθαρό Ποσό", "Net Amount"),
        ("Κατάσταση", "Status"),
        ("Χειροκίνητη Προσαρμογή", "Manual Override"),
        ("Στιγμιότυπο Αποτίμησης", "Valuation Snapshot"),
        ("Σημειώσεις", "Notes"),
    )),
    SHEET_OIL_TANK_SETTLEMENT_PAYERS: ("Oil Settlement Payers", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Διακανονισμού", "Settlement UUID"),
        ("UUID Υπόχρεου", "Lease Payer UUID"),
        ("Όνομα Υπόχρεου", "Payer Name"),
        ("Ποσοστό Κατανομής", "Split Percentage"),
        ("Μικτό Ποσό", "Gross Amount"),
        ("Ποσό Συμψηφισμού", "Offset Amount"),
        ("Καθαρό Ποσό", "Net Amount"),
        ("Ανάλυση Συμψηφισμού", "Offset Details"),
    )),
    SHEET_RESERVE_FUND_ENTRIES: ("Reserve Fund Entries", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Κτηρίου", "Building UUID"),
        ("UUID Διαμερίσματος", "Apartment UUID"),
        ("UUID Μίσθωσης", "Lease UUID"),
        ("UUID Υπόχρεου", "Lease Payer UUID"),
        ("UUID Διακανονισμού", "Settlement UUID"),
        ("UUID Πληρωμής", "Payment UUID"),
        ("Ημερομηνία Κίνησης", "Entry Date"),
        ("Τύπος Κίνησης", "Entry Type"),
        ("Τύπος Μέρους", "Party Type"),
        ("Πηγή Κίνησης", "Source Type"),
        ("Νόμισμα", "Currency"),
        ("Ποσό", "Amount"),
        ("Χειροκίνητη Προσαρμογή", "Manual Override"),
        ("Περιγραφή", "Description"),
        ("Σημειώσεις", "Notes"),
    )),
    SHEET_PRIVATE_BILL_PAYMENTS: ("Private Bill Payments", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Κτηρίου", "Building UUID"),
        ("UUID Διαμερίσματος", "Apartment UUID"),
        ("UUID Μίσθωσης", "Lease UUID"),
        ("UUID Υπόχρεου", "Lease Payer UUID"),
        ("UUID Ιδιοκτήτη", "Unit Owner UUID"),
        ("Τύπος Πληρωτή", "Payer Type"),
        ("Ημερομηνία Πληρωμής", "Payment Date"),
        ("Τρόπος Πληρωμής", "Payment Method"),
        ("Νόμισμα Πρωτότυπο", "Original Currency"),
        ("Ποσό Πρωτότυπο", "Original Amount"),
        ("Ισοτιμία", "Exchange Rate"),
        ("Βασικό Νόμισμα", "Base Currency"),
        ("Ποσό Βάσης", "Base Amount"),
        ("Παρακράτηση Φόρου", "Withholding Tax"),
        ("Κατάσταση Επαλήθευσης", "Verification Status"),
        ("Κωδικός Αναφοράς", "Reference Code"),
        ("Εκτυπώθηκε Απόδειξη", "Receipt Printed"),
        ("Σημειώσεις", "Notes"),
    )),
    SHEET_PRIVATE_BILL_PAYMENT_ALLOCATIONS: ("Private Bill Allocations", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Πληρωμής", "Payment UUID"),
        ("UUID Δαπάνης", "Expense UUID"),
        ("UUID Επιμερισμού Δαπάνης", "Expense Allocation UUID"),
        ("UUID Υπόχρεου", "Lease Payer UUID"),
        ("UUID Ιδιοκτήτη", "Unit Owner UUID"),
        ("Έτος Χρέωσης", "Billing Year"),
        ("Μήνας Χρέωσης", "Billing Month"),
        ("Κατανεμημένο Ποσό", "Allocated Amount"),
        ("Σημειώσεις", "Notes"),
    )),
}
SHEET_TITLES_EN.update({sheet: title for sheet, (title, _) in _OIL_LAYOUT.items()})
SHEET_HEADERS_EL.update({sheet: tuple(el for el, _ in columns) for sheet, (_, columns) in _OIL_LAYOUT.items()})
SHEET_HEADERS_EN.update({sheet: tuple(en for _, en in columns) for sheet, (_, columns) in _OIL_LAYOUT.items()})
TYPED_LEDGER_SHEETS = {**RENT_LEDGER_SHEETS, **OIL_LEDGER_SHEETS}


SHEET_SUBMETER_PARTICIPANTS = "Μέλη Υπομετρητών"
SHEET_METER_READINGS = "Μετρήσεις Υπομετρητών"
SHEET_CREDIT_SOURCES = "Πηγές Πίστωσης"
SHEET_CREDIT_ENTRIES = "Χρήσεις Πίστωσης"
SHEET_INTER_SILO_SETTLEMENTS = "Συμψηφισμοί Τομέων"
SHEET_ADVANCE_REQUESTS = "Προκαταβολές"
SHEET_ADVANCE_SETTLEMENTS = "Εκκαθαρίσεις Προκαταβολών"


@dataclass(frozen=True, slots=True)
class SubmeterParticipantRow:
    public_uuid: str
    profile_uuid: str
    apartment_uuid: str
    is_active: bool = True
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class MeterReadingRow:
    public_uuid: str
    submeter_uuid: str
    profile_uuid: str
    apartment_uuid: str
    expense_bill_uuid: str | None
    reading_type: str
    reading_value: Decimal
    reading_date: date
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class CreditSourceRow:
    public_uuid: str
    building_uuid: str
    apartment_uuid: str | None
    lease_uuid: str | None
    lease_payer_uuid: str | None
    unit_owner_uuid: str | None
    silo: str
    beneficiary_type: str
    beneficiary_unit_owner_uuid: str | None
    source_type: str
    currency: str
    amount: Decimal
    effective_date: date
    is_restricted: bool = False
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class CreditEntryRow:
    public_uuid: str
    credit_source_uuid: str
    entry_type: str
    target_type: str | None
    target_uuid: str | None
    currency: str
    amount: Decimal
    effective_date: date
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class InterSiloSettlementRow:
    public_uuid: str
    building_uuid: str
    apartment_uuid: str
    credit_source_uuid: str
    source_silo: str
    target_silo: str
    target_type: str
    target_uuid: str
    currency: str
    amount: Decimal
    settlement_date: date
    cash_settled: bool = False
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class AdvanceRequestRow:
    public_uuid: str
    building_uuid: str
    allocation_profile_uuid: str | None
    title: str
    status: str
    currency: str
    total_amount: Decimal
    billing_year: int
    billing_month: int
    due_date: date | None = None
    notes: str | None = None
    expense_bill_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class AdvanceSettlementRow:
    public_uuid: str
    advance_request_uuid: str
    expense_bill_uuid: str | None
    oil_purchase_uuid: str | None
    currency: str
    actual_amount: Decimal
    collected_amount: Decimal
    settled_date: date
    notes: str | None = None


FINANCE_LEDGER_SHEETS = {
    SHEET_SUBMETER_PARTICIPANTS: ("submeter_participants", SubmeterParticipantRow),
    SHEET_METER_READINGS: ("meter_readings", MeterReadingRow),
    SHEET_CREDIT_SOURCES: ("credit_sources", CreditSourceRow),
    SHEET_CREDIT_ENTRIES: ("credit_entries", CreditEntryRow),
    SHEET_INTER_SILO_SETTLEMENTS: ("inter_silo_settlements", InterSiloSettlementRow),
    SHEET_ADVANCE_REQUESTS: ("advance_requests", AdvanceRequestRow),
    SHEET_ADVANCE_SETTLEMENTS: ("advance_settlements", AdvanceSettlementRow),
}

_FINANCE_LAYOUT = {
    SHEET_SUBMETER_PARTICIPANTS: ("Submeter Participants", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Προφίλ", "Profile UUID"),
        ("UUID Διαμερίσματος", "Apartment UUID"),
        ("Ενεργό", "Active"),
        ("Σημειώσεις", "Notes"),
    )),
    SHEET_METER_READINGS: ("Submeter Readings", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Υπομετρητή", "Submeter UUID"),
        ("UUID Προφίλ", "Profile UUID"),
        ("UUID Διαμερίσματος", "Apartment UUID"),
        ("UUID Δαπάνης", "Expense UUID"),
        ("Τύπος Μέτρησης", "Reading Type"),
        ("Ένδειξη", "Reading Value"),
        ("Ημερομηνία Μέτρησης", "Reading Date"),
        ("Σημειώσεις", "Notes"),
    )),
    SHEET_CREDIT_SOURCES: ("Credit Sources", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Κτηρίου", "Building UUID"),
        ("UUID Διαμερίσματος", "Apartment UUID"),
        ("UUID Μίσθωσης", "Lease UUID"),
        ("UUID Υπόχρεου", "Lease Payer UUID"),
        ("UUID Ιδιοκτήτη", "Unit Owner UUID"),
        ("Τομέας", "Silo"),
        ("Τύπος Δικαιούχου", "Beneficiary Type"),
        ("UUID Δικαιούχου Ιδιοκτήτη", "Beneficiary Owner UUID"),
        ("Πηγή Πίστωσης", "Source Type"),
        ("Νόμισμα", "Currency"),
        ("Ποσό", "Amount"),
        ("Ημερομηνία Ισχύος", "Effective Date"),
        ("Δεσμευμένο", "Restricted"),
        ("Σημειώσεις", "Notes"),
    )),
    SHEET_CREDIT_ENTRIES: ("Credit Entries", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Πηγής Πίστωσης", "Credit Source UUID"),
        ("Τύπος Κίνησης", "Entry Type"),
        ("Τύπος Στόχου", "Target Type"),
        ("UUID Στόχου", "Target UUID"),
        ("Νόμισμα", "Currency"),
        ("Ποσό", "Amount"),
        ("Ημερομηνία Ισχύος", "Effective Date"),
        ("Σημειώσεις", "Notes"),
    )),
    SHEET_INTER_SILO_SETTLEMENTS: ("Inter-Silo Settlements", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Κτηρίου", "Building UUID"),
        ("UUID Διαμερίσματος", "Apartment UUID"),
        ("UUID Πηγής Πίστωσης", "Credit Source UUID"),
        ("Τομέας Προέλευσης", "Source Silo"),
        ("Τομέας Στόχου", "Target Silo"),
        ("Τύπος Στόχου", "Target Type"),
        ("UUID Στόχου", "Target UUID"),
        ("Νόμισμα", "Currency"),
        ("Ποσό", "Amount"),
        ("Ημερομηνία Συμψηφισμού", "Settlement Date"),
        ("Αποδόθηκαν Μετρητά", "Cash Settled"),
        ("Σημειώσεις", "Notes"),
    )),
    SHEET_ADVANCE_REQUESTS: ("Advance Requests", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Κτηρίου", "Building UUID"),
        ("UUID Προφίλ", "Profile UUID"),
        ("Τίτλος", "Title"),
        ("Κατάσταση", "Status"),
        ("Νόμισμα", "Currency"),
        ("Συνολικό Ποσό", "Total Amount"),
        ("Έτος Χρέωσης", "Billing Year"),
        ("Μήνας Χρέωσης", "Billing Month"),
        ("Λήξη Πληρωμής", "Due Date"),
        ("Σημειώσεις", "Notes"),
        ("UUID Δαπάνης", "Expense UUID"),
    )),
    SHEET_ADVANCE_SETTLEMENTS: ("Advance Settlements", (
        ("UUID Εγγραφής", "Record UUID"),
        ("UUID Προκαταβολής", "Advance Request UUID"),
        ("UUID Δαπάνης", "Expense UUID"),
        ("UUID Αγοράς", "Oil Purchase UUID"),
        ("Νόμισμα", "Currency"),
        ("Πραγματικό Ποσό", "Actual Amount"),
        ("Εισπραχθέν Ποσό", "Collected Amount"),
        ("Ημερομηνία Εκκαθάρισης", "Settled Date"),
        ("Σημειώσεις", "Notes"),
    )),
}
SHEET_TITLES_EN.update({sheet: title for sheet, (title, _) in _FINANCE_LAYOUT.items()})
SHEET_HEADERS_EL.update({sheet: tuple(el for el, _ in columns) for sheet, (_, columns) in _FINANCE_LAYOUT.items()})
SHEET_HEADERS_EN.update({sheet: tuple(en for _, en in columns) for sheet, (_, columns) in _FINANCE_LAYOUT.items()})


@dataclass(frozen=True, slots=True)
class WorkbookBundle:
    """Normalized intermediate workbook representation shared across importers and exporter."""

    schema_version: str = SCHEMA_VERSION
    source_format: str = "canonical_xlsx"
    exported_at: str | None = None
    buildings: tuple[BuildingRow, ...] = ()
    apartments: tuple[ApartmentRow, ...] = ()
    owners: tuple[OwnerRow, ...] = ()
    occupancy_periods: tuple[OccupancyPeriodRow, ...] = ()
    allocation_shares: tuple[AllocationShareRow, ...] = ()
    leases: tuple[LeaseRow, ...] = ()
    expense_bills: tuple[ExpenseBillRow, ...] = ()
    payments: tuple[PaymentRow, ...] = ()
    oil_purchases: tuple[OilPurchaseRow, ...] = ()
    oil_tank_balances: tuple[OilTankBalanceRow, ...] = ()
    carryovers: tuple[CarryoverRow, ...] = ()

    lease_rent_terms: tuple[LeaseRentTermRow, ...] = ()
    lease_payers: tuple[LeasePayerRow, ...] = ()
    rent_charges: tuple[RentChargeRow, ...] = ()
    rent_charge_payers: tuple[RentChargePayerRow, ...] = ()
    rent_charge_beneficiaries: tuple[RentChargeBeneficiaryRow, ...] = ()
    rent_payments: tuple[RentPaymentRow, ...] = ()
    rent_payment_allocations: tuple[RentPaymentAllocationRow, ...] = ()
    rent_settlements: tuple[RentSettlementRow, ...] = ()
    deposit_movements: tuple[DepositMovementRow, ...] = ()

    oil_purchase_allocations: tuple[OilPurchaseAllocationRow, ...] = ()
    expense_allocations: tuple[ExpenseAllocationRow, ...] = ()
    oil_tank_settlements: tuple[OilTankSettlementRow, ...] = ()
    oil_tank_settlement_payers: tuple[OilTankSettlementPayerRow, ...] = ()
    reserve_fund_entries: tuple[ReserveFundEntryRow, ...] = ()
    private_bill_payments: tuple[PrivateBillPaymentRow, ...] = ()
    private_bill_payment_allocations: tuple[PrivateBillPaymentAllocationRow, ...] = ()

    submeter_participants: tuple[SubmeterParticipantRow, ...] = ()
    meter_readings: tuple[MeterReadingRow, ...] = ()
    credit_sources: tuple[CreditSourceRow, ...] = ()
    credit_entries: tuple[CreditEntryRow, ...] = ()
    inter_silo_settlements: tuple[InterSiloSettlementRow, ...] = ()
    advance_requests: tuple[AdvanceRequestRow, ...] = ()
    advance_settlements: tuple[AdvanceSettlementRow, ...] = ()

    @property
    def finance_ledger_row_count(self) -> int:
        return sum(len(getattr(self, field_name)) for field_name, _ in FINANCE_LEDGER_SHEETS.values())

    @property
    def oil_ledger_row_count(self) -> int:
        return sum(len(getattr(self, field_name)) for field_name, _ in OIL_LEDGER_SHEETS.values())

    @property
    def rent_ledger_row_count(self) -> int:
        return sum(len(getattr(self, field_name)) for field_name, _ in RENT_LEDGER_SHEETS.values())

    @property
    def is_empty(self) -> bool:
        """Whether the bundle contains zero rows across all canonical entity collections."""
        return self.total_rows == 0

    @property
    def total_rows(self) -> int:
        """Total number of entity rows across all collections in this bundle."""
        return (
            len(self.buildings)
            + len(self.apartments)
            + len(self.owners)
            + len(self.occupancy_periods)
            + len(self.allocation_shares)
            + len(self.leases)
            + len(self.expense_bills)
            + len(self.payments)
            + len(self.oil_purchases)
            + len(self.oil_tank_balances)
            + len(self.carryovers)
            + self.rent_ledger_row_count
            + self.oil_ledger_row_count
            + self.finance_ledger_row_count
        )


@dataclass(frozen=True, slots=True)
class ImportWarning:
    """Structured diagnostic message emitted during spreadsheet reading, mapping, or commit."""

    sheet_name: str
    message: str
    row_number: int | None = None
    column_name: str | None = None
    code: str = "warning"
    severity: str = "warning"


@dataclass(frozen=True, slots=True)
class ColumnMappingSuggestion:
    """Heuristic or canonical mapping proposal for a single source spreadsheet column."""

    source_column_index: int
    source_header: str
    target_field: str | None = None
    confidence: float = 0.0
    sample_values: tuple[str, ...] = ()
    is_ignored: bool = False


@dataclass(frozen=True, slots=True)
class SheetMappingPreview:
    """Preview summary for a single source worksheet."""

    source_sheet_name: str
    target_entity: str | None = None
    confidence: float = 0.0
    header_row_index: int | None = None
    data_row_count: int = 0
    is_ignored: bool = False
    ignore_reason: str | None = None
    column_mappings: tuple[ColumnMappingSuggestion, ...] = ()
    sample_rows: tuple[tuple[str, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class ImportPreview:
    """Dry-run preview DTO returned before atomic import commit."""

    preview_token: str
    state_hash: str
    expires_at: datetime
    mode: str
    import_strategy: str
    source_filename: str = ""
    source_format: str = ""
    sheet_previews: tuple[SheetMappingPreview, ...] = ()
    warnings: tuple[ImportWarning, ...] = ()
    counts: dict[str, int] = field(default_factory=dict)
    can_commit: bool = True
    bundle: WorkbookBundle | None = None


@dataclass(frozen=True, slots=True)
class ImportCommitResult:
    """Summary of entities created, updated, and recalculated during an atomic import commit."""

    import_strategy: str
    mode: str
    oil_ledger_created: dict[str, int] = field(default_factory=dict)
    buildings_created: int = 0
    buildings_updated: int = 0
    apartments_created: int = 0
    apartments_updated: int = 0
    owners_created: int = 0
    owners_updated: int = 0
    owner_users_created: int = 0
    allocation_shares_written: int = 0
    leases_created: int = 0
    leases_updated: int = 0
    expense_bills_created: int = 0
    expense_bills_updated: int = 0
    payments_created: int = 0
    payments_updated: int = 0
    oil_purchases_created: int = 0
    oil_purchases_updated: int = 0
    oil_tank_balances_created: int = 0
    oil_tank_balances_updated: int = 0
    carryovers_recorded: int = 0
    statements_recalculated: int = 0
    warnings: tuple[ImportWarning, ...] = ()
