# PROGRESS.md — Behavior-Preserving Refactoring & Dead Code Cleanup

> **Επιλεγμένη Αρχιτεκτονική:** Επιλογή Β (Ισορροπημένη διάσπαση των 7 ενεργών μεγάλων αρχείων λογικής σε 2–4 συνεκτικά modules με μονόδρομο DAG & public re-exports, χωρίς fragmentation σε `schemas.py`/`models.py`/`export.py`), καθαρισμός ανενεργών αρχείων (`oil.js` + έλεγχος ορφανών), προσθήκη κανόνα μεγέθους/διάσπασης στο `AGENTS.md` και καθαρισμός διπλών `include_router` στο `app/main.py`.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά (100% behavior-preserving — καμία αλλαγή σε DB schema, API contracts ή UI συμπεριφορά).
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν αρχεία/routers.

---

## Πλάνο Υλοποίησης (10 Ατομικά Βήματα)

### - [ ] Βήμα 1: Ενημέρωση `AGENTS.md` & Καθαρισμός `app/main.py` `[Effort: Low]`
- **Αρχεία:** `AGENTS.md`, `app/main.py`
- **Τι θα γίνει:**
  - Προσθήκη της ενότητας «Κανόνες Μεγέθους & Διάσπασης Αρχείων (Cohesion vs Fragmentation)» στο `AGENTS.md` ακριβώς όπως εγκρίθηκε στο `/discuss`.
  - Καθαρισμός διπλών `include_router` / `app.mount("/", ...)` και ανύπαρκτου `/static` mount στο `app/main.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_calculations_and_api.py -v`

### - [ ] Βήμα 2: Καθαρισμός Ανενεργών Αρχείων (Dead Code Cleanup) `[Effort: Low]`
- **Αρχεία:** `app/frontend/js/views/oil.js`, τυχόν επιβεβαιωμένα ορφανά αρχεία σε `app/` και `app/frontend/`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Έλεγχος όλων των αρχείων σε `app/` και `app/frontend/` για imports, routes (`app.js`), routers (`main.py`) και CLI entrypoints (ιδιαίτερη προσοχή σε `oil.js`, `aerio.html`, `bills.js`, `petrelaio.html`, `logariasmoi.html`).
  - Διαγραφή του `app/frontend/js/views/oil.js` και όσων άλλων επιβεβαιωμένα είναι dead code (όσα έχουν αμφιβολία απλώς σημειώνονται χωρίς διαγραφή).
  - Ενημέρωση του `ARCHITECTURE.md` για τα διαγραμμένα αρχεία.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_calculations_and_api.py -v`

### - [ ] Βήμα 3: Διάσπαση `app/database.py` (Facade + Migrations) `[Effort: Medium]`
- **Αρχεία:** `app/database.py`, `app/db/__init__.py`, `app/db/migrations_core.py`, `app/db/migrations_supplies.py`
- **Τι θα γίνει:**
  - Διατήρηση `app/database.py` (~120 γρ.) ως facade με `DATABASE_PATH`, `engine`, `SessionLocal`, `Base`, `configure_sqlite`, `get_db`, `init_database()` + re-exports `_migrate_open_banking`, `_match_utility_supply_name`.
  - Μεταφορά `_migrate_document_templates_lang`, `_migrate_open_banking`, `_seed_and_migrate_shared_supplies` στο `app/db/migrations_core.py`.
  - Μεταφορά migrations προφίλ/παροχών/nullable FKs/dummy meters/standard supplies/utility_bills & oil στο `app/db/migrations_supplies.py`.
  - Όλες οι migration συναρτήσεις δέχονται `conn`/`target_engine` ως παραμέτρους (μηδέν import του `app.database`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_open_banking.py tests/test_unified_supplies_and_profiles.py -v`

### - [ ] Βήμα 4: Διάσπαση `app/calculator.py` σε πακέτο `app/calculator/` `[Effort: Medium]`
- **Αρχεία:** `app/calculator/__init__.py`, `app/calculator/common.py`, `app/calculator/utilities.py`, `app/calculator/dashboard.py`, `app/calculator/supplies.py` (αντικαθιστά το `app/calculator.py`)
- **Τι θα γίνει:**
  - `common.py`: `_decimal`, `_money`, `_previous_month`, `get_active_lease`, `calculate_closed_redistribution`, `_bill_amounts`, `_bill_period`, `_resolve_supply_mode`.
  - `utilities.py`: `calculate_monthly_utilities`.
  - `dashboard.py`: `calculate_dashboard`.
  - `supplies.py`: `calculate_gas_distribution`, `calculate_shared_supply_distribution`.
  - `__init__.py`: re-export όλων των public συναρτήσεων (μονόδρομο DAG, 100% συμβατότητα imports).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_calculations_and_api.py tests/test_unified_supplies_and_profiles.py -v`

### - [ ] Βήμα 5: Διάσπαση `app/importer.py` σε πακέτο `app/importer/` `[Effort: Medium]`
- **Αρχεία:** `app/importer/__init__.py`, `app/importer/readers.py`, `app/importer/unified.py`, `app/importer/legacy.py` (αντικαθιστά το `app/importer.py`)
- **Τι θα γίνει:**
  - `readers.py`: readers `.xlsx`/`.xls`/`.ods`, parsers (`_normalise`, `_parse_date`, `_decimal`, `_month`, `_bool`, `_opt_decimal`), `backup_database`, κοινά DB helpers (`_clear_transactional_data`, `_get_or_create_*`).
  - `unified.py`: `_is_unified_export_format`, `_import_unified_export`.
  - `legacy.py`: `_seed_legacy_profiles_and_supplies`, `_import_legacy_workbook`.
  - `__init__.py` (+ `__main__.py` αν χρειάζεται για `python -m app.importer`): `import_file()` dispatch, `main()` CLI & re-exports.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_importer.py -v`

### - [ ] Βήμα 6: Διάσπαση `app/routers/management.py` (`management.py` + `templates_pdf.py`) `[Effort: Low]`
- **Αρχεία:** `app/routers/management.py`, `app/routers/templates_pdf.py`, `app/main.py`
- **Τι θα γίνει:**
  - Παραμένουν στο `app/routers/management.py`: `leases`, `doorbells`, legacy `gas`.
  - Μεταφέρονται στο `app/routers/templates_pdf.py`: `/api/templates/*`, `/api/templates/signature*`, `/api/pdf/*`, `_build_document_context`, `_build_shared_supplies_html` και οι σχετικοί βοηθοί/schemas.
  - Εγγραφή του `templates_pdf.router` στο `app/main.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_pdf_generator.py tests/test_calculations_and_api.py -v`

### - [ ] Βήμα 7: Διάσπαση `app/routers/shared_supplies.py` (`shared_supplies.py` + `shared_supply_bills.py`) `[Effort: Low]`
- **Αρχεία:** `app/routers/shared_supplies.py`, `app/routers/shared_supply_bills.py`, `app/routers/dashboard_utilities.py`, `app/main.py`
- **Τι θα γίνει:**
  - Παραμένουν στο `app/routers/shared_supplies.py`: `supply-types`, `meter-types`, `allocation-profiles`, `shared-supplies`.
  - Μεταφέρονται στο `app/routers/shared_supply_bills.py`: `_serialize_bill`, `_save_bill_snapshot`, και τα 5 endpoints λογαριασμών παροχών.
  - Ενημέρωση import `_save_bill_snapshot` στο `app/routers/dashboard_utilities.py` (και re-export αν χρειάζεται) + εγγραφή `shared_supply_bills.router` στο `app/main.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_unified_supplies_and_profiles.py -v`

### - [ ] Βήμα 8: Διάσπαση `app/frontend/js/views/shared_supplies.js` (4 ES6 Modules) `[Effort: Medium]`
- **Αρχεία:** `app/frontend/js/views/shared_supplies.js`, `app/frontend/js/views/shared_supplies/bills_tab.js`, `app/frontend/js/views/shared_supplies/oil_tank_tab.js`, `app/frontend/js/views/shared_supplies/setup_tab.js`
- **Τι θα γίνει:**
  - `shared_supplies.js`: thin entry `initSharedSupplies`, `loadAll()`, shell & tab switching, κοινά formatting/tooltip helpers· περνάει `(host, ctx)` στα 3 tab modules (μηδέν circular imports, καμία αλλαγή στο `app.js`).
  - `bills_tab.js`: `renderDailyTab`, `renderDailyBills`, δυναμικά πεδία μετρητών, live preview & expandable table.
  - `oil_tank_tab.js`: `renderOilTankSubTab`.
  - `setup_tab.js`: `renderSetupTab` (CRUD προφίλ, παροχών & μετρητών).
- **Επαλήθευση:** Έλεγχος ES6 imports/syntax (χωρίς σφάλματα) & επιβεβαίωση όλων των tabs στο `#/paroxes`.

### - [ ] Βήμα 9: Διάσπαση `app/frontend/js/views/payments.js` (3 ES6 Modules) `[Effort: Medium]`
- **Αρχεία:** `app/frontend/js/views/payments.js`, `app/frontend/js/views/payments_receipts.js`, `app/frontend/js/views/payments_banking.js`
- **Τι θα γίνει:**
  - `payments.js`: shell, tab switching, Πληρωμές (`loadPayments`, form/CRUD) & shared `ctx` για τα 2 υπο-modules (καμία αλλαγή στο `app.js`).
  - `payments_receipts.js`: καρτέλα Αποδείξεων (`loadReceipts`, `focusReceiptRow`) & modal `openCreateReceiptDialog`.
  - `payments_banking.js`: καρτέλα Open Banking (`loadBankingView`, sync/matching & dynamic import `banking_mock.js`).
- **Επαλήθευση:** Έλεγχος ES6 imports/syntax & επιβεβαίωση όλων των tabs στο `#/pliromes`.

### - [ ] Βήμα 10: Τελικός Συγχρονισμός `ARCHITECTURE.md` & Full Test Suite `[Effort: Low]`
- **Αρχεία:** `ARCHITECTURE.md`, `PROGRESS.md`
- **Τι θα γίνει:**
  - Πλήρης ενημέρωση του δέντρου αρχείων, των μεγεθών (`[500+]`) και της χαρτογράφησης JS ↔ Routers στο `ARCHITECTURE.md`.
  - Εκτέλεση ολόκληρου του test suite και επιβεβαίωση 100% pass.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο).
- **Επόμενο βήμα:** Βήμα 1 (`AGENTS.md`, `app/main.py`, `[Effort: Low]` — προσθήκη κανόνα μεγέθους/διάσπασης & καθαρισμός διπλών `include_router`).
