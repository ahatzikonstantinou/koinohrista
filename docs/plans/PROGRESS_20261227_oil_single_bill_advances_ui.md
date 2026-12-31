# PROGRESS.md — Ενιαία Δαπάνη Αγοράς Πετρελαίου, Import Προκαταβολών & UI Πληρωμών/Πιστώσεων

> **Επιλεγμένη Αρχιτεκτονική:** Κάθε αγορά πετρελαίου (`OilPurchase`) χωρίς δεσμευμένη προκαταβολή (`skip_bills=False`) δημιουργεί αυτόματα **μία και μόνο αυτοτελή `ExpenseBill`** (`collection_mode="standalone"`, `origin_type="oil_purchase"`, `apartment_id=None`, `allocation_profile_id=profile.id`) με όλες τις επιμέρους χρεώσεις διαμερισμάτων/υποχρέων ως `ExpenseAllocation`, αντί για N ξεχωριστές δαπάνες ανά διαμέρισμα. Το `OilPurchase.expense_bill_id` (`UNIQUE`, org-scoped FK `ON DELETE RESTRICT`) ορίζει την `ExpenseBill` ως Single Source of Truth για το κόστος (απαγόρευση διαγραφής ή απευθείας αλλαγής ποσού στη δαπάνη όσο υπάρχει η αγορά). Επιπλέον, το `scripts/convert_personal_ods.py` εισάγει τις «Προκαταβολές» από το φύλλο «Πληρωμές πετρελαίου» ως `AdvanceRequestRow` (και εκκαθαρίσεις/εισπράξεις), το dialog «Εφαρμογή Πίστωσης» (`_payments_modals.js`) υποστηρίζει και τις εκδομένες `earmarked_advances` (`target_type="advance_request_payer"`), και η σελίδα *Δαπάνες* αποκτά άμεση ενέργεια καταχώρησης συνδεδεμένης πληρωμής για αυτοτελείς δαπάνες.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (8 Ατομικά Βήματα)

### - [ ] Βήμα 1: Migration `0021_oil_purchase_single_bill` & ORM Constraints `[Δυσκολία: High] | Αιτιολόγηση επιλογής: DB-agnostic Alembic migration με org-scoped composite FK (ON DELETE RESTRICT), partial unique index και downgrade guard`
- **Αρχεία:** `app/db/models/building.py`, `alembic/versions/0021_oil_purchase_single_bill.py`, `tests/test_db_agnostic_and_alembic.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§3)
- **Τι θα γίνει:**
  - Στο `OilPurchase` (`app/db/models/building.py`):
    - Προσθήκη στήλης `expense_bill_id: Mapped[int | None]` (nullable, indexed).
    - Προσθήκη org-scoped composite `ForeignKeyConstraint(["expense_bill_id", "organization_id"], ["expense_bills.id", "expense_bills.organization_id"], name="fk_oil_purchases_expense_bill_scope", ondelete="RESTRICT")` και relationship `expense_bill`.
    - Προσθήκη partial unique index `ux_oil_purchases_expense_bill` στο `("expense_bill_id",)` με `sqlite_where=text("expense_bill_id IS NOT NULL")` / `postgresql_where=text("expense_bill_id IS NOT NULL")` (1-προς-1 σύνδεση αγοράς με τη μία δαπάνη της).
  - Δημιουργία `alembic/versions/0021_oil_purchase_single_bill.py` (`down_revision = "0020_oil_purchase_levels"`, `render_as_batch=True`) με downgrade guard αν υπάρχουν εγγραφές με `expense_bill_id IS NOT NULL`.
  - Προσθήκη tests στο `tests/test_db_agnostic_and_alembic.py` για upgrade/downgrade `0021`, partial unique constraint και `ON DELETE RESTRICT` της συνδεδεμένης δαπάνης.
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_db_agnostic_and_alembic.py -v]`

### - [ ] Βήμα 2: Domain, ORM Mappers & Repository για `OilPurchase.expense_bill_id` `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Επέκταση immutable domain record, ORM mapper και repository lookup με org-scope`
- **Αρχεία:** `app/domain/building.py`, `app/repositories/_building_mappers.py`, `app/repositories/interfaces.py`, `app/repositories/building_repo.py`, `tests/test_building_repo.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§3, §4)
- **Τι θα γίνει:**
  - Προσθήκη `expense_bill_id: int | None = None` στο `OilPurchaseRecord` (`app/domain/building.py`) και ενημέρωση `to_oil_purchase_record` / writes στο `app/repositories/_building_mappers.py`.
  - Ενημέρωση `BuildingRepositoryPort` (`app/repositories/interfaces.py`) και `SQLAlchemyBuildingRepository` (`app/repositories/building_repo.py`):
    - Αποθήκευση/ενημέρωση `expense_bill_id` στα `create_oil_purchase` / `update_oil_purchase`.
    - Προσθήκη μεθόδου `get_oil_purchase_by_expense_bill_id(expense_bill_id: int, *, organization_id: int) -> OilPurchaseRecord | None`.
  - Unit tests στο `tests/test_building_repo.py` για persistence, lookup by `expense_bill_id` και org-scope isolation.
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_building_repo.py -v]`

### - [ ] Βήμα 3: `OilService` — 1 Ενιαία Αυτοτελής Δαπάνη ανά Αγορά Πετρελαίου `[Δυσκολία: High] | Αιτιολόγηση επιλογής: Ανασχεδιασμός συγχρονισμού αγοράς↔δαπάνης↔επιμερισμών με ατομικότητα, Single Source of Truth για το κόστος και Zero Desync`
- **Αρχεία:** `app/services/_oil_purchase_allocations.py`, `app/services/_oil_helpers.py`, `app/services/oil_service.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§6)
- **Τι θα γίνει:**
  - Στο `app/services/_oil_helpers.py`:
    - Αντικατάσταση της `build_oil_bill_record` (που έφτιαχνε 1 δαπάνη ανά διαμέρισμα) με κατασκευή **μίας ενιαίας** `ExpenseBillRecord` για ολόκληρη την αγορά (`apartment_id=None`, `lease_id=None`, `allocation_profile_id=profile.id if profile else None`, `amount_base=purchase.total_cost`, `collection_mode="standalone"`, `status="issued"`, `silo="building"`, `beneficiary_type="building"`, `origin_type="oil_purchase"`, `payer_responsibility="tenant"`).
    - Προσαρμογή `build_oil_expense_allocations` ώστε να παράγει όλες τις `ExpenseAllocationRecord` (ανά διαμέρισμα & υπόχρεο — `lease_payer_id` για κατοικημένα, `unit_owner_id` για κενά — με `apartment_id=dist.apartment.id`, `collection_mode="standalone"`) κάτω από τη **μία** `ExpenseBill`.
  - Στο `app/services/_oil_purchase_allocations.py`:
    - Όταν `not skip_bills` και `purchase.total_cost > 0`: δημιουργία ή in-place ενημέρωση της **μίας** `ExpenseBill`, σύνδεση `purchase.expense_bill_id = saved_bill.id` (και `OilPurchaseAllocation.expense_bill_id = saved_bill.id` για όλα τα συμμετέχοντα διαμερίσματα) και αντικατάσταση των `ExpenseAllocation`s.
    - Όταν `skip_bills=True` (εκκαθάριση μέσω `AdvanceRequest`): δεν δημιουργείται `ExpenseBill` (`expense_bill_id = None`).
  - Στο `app/services/oil_service.py`:
    - Στο `create_oil_purchase` / `update_oil_purchase`: ατομικός συγχρονισμός `purchase.total_cost == saved_bill.amount_base` (η Δαπάνη αποτελεί το Single Source of Truth για το κόστος).
    - Στο `delete_oil_purchase`: έλεγχος ότι η συνδεδεμένη `ExpenseBill` δεν έχει πληρωμές (`OilConflictError` 409), καθαρισμός/διαγραφή `OilPurchase` και ατομική διαγραφή της συνδεδεμένης `ExpenseBill` στο ίδιο transaction.
- **Επαλήθευση:** `[Fast Syntax: py_compile]`

### - [ ] Βήμα 4: `ExpenseService` Guards, `_rent_oil_closeout.py`, `BuildingPresenter` & Tests `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Προστασία συνδεδεμένης δαπάνης (409 Conflict), έλεγχος closeout ανά διαμέρισμα, presenter exposure και στοχευμένα tests`
- **Αρχεία:** `app/services/expense_service.py`, `app/services/_rent_oil_closeout.py`, `app/presenters/building_presenter.py`, `tests/test_oil_and_lease_services.py`, `tests/test_expense_service.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§2, §6)
- **Τι θα γίνει:**
  - Στο `app/services/expense_service.py`:
    - Στο `delete_expense`: έλεγχος μέσω `building_repo.get_oil_purchase_by_expense_bill_id(existing.id, organization_id=org_id)` — απόρριψη με `ExpenseConflictError` (HTTP 409) όσο υπάρχει η συνδεδεμένη αγορά πετρελαίου.
    - Στο `update_expense`: απόρριψη απευθείας μεταβολής `amount_base` (ή `allocation_profile_id`/`apartment_id`/`collection_mode`) σε δαπάνη συνδεδεμένη με `OilPurchase` (`409 Conflict`), ώστε το κόστος να μένει απόλυτα συγχρονισμένο μέσω της αγοράς πετρελαίου.
  - Στο `app/services/_rent_oil_closeout.py`: επιβεβαίωση/προσαρμογή ώστε η προβολή ανοιχτών οφειλών `oil_purchase` κατά τη λήξη μίσθωσης να διαβάζει σωστά τις `ExpenseAllocation`s ανά `apartment_id` / `lease_payer_id` από την ενιαία multi-unit `ExpenseBill`.
  - Στο `app/presenters/building_presenter.py`: προσθήκη `expense_bill_uuid: str | None = None` στο `BuildingOilPurchaseItem`.
  - Ενημέρωση και προσθήκη tests στα `tests/test_oil_and_lease_services.py` (1 bill αντί N, allocations ανά διαμέρισμα/κενό->ιδιοκτήτης, update/delete sync) και `tests/test_expense_service.py` (409 guard διαγραφής & αλλαγής ποσού σε oil-linked bill).
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_oil_and_lease_services.py tests/test_expense_service.py -v]`

### - [ ] Βήμα 5: Ευθυγράμμιση Canonical Importer με 1 Δαπάνη ανά Αγορά Πετρελαίου `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Προσαρμογή import upsert logic και roundtrip tests στη νέα 1-προς-1 σύνδεση`
- **Αρχεία:** `app/importer/_service_oil_upserts.py`, `tests/test_roundtrip_import_export.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§7)
- **Τι θα γίνει:**
  - Στο `app/importer/_service_oil_upserts.py`: ευθυγράμμιση της εισαγωγής `OilPurchaseRow` ώστε να δημιουργεί/συνδέει **1** ενιαία `ExpenseBill` (με `expense_bill_id` στο `OilPurchase`) και τις αντίστοιχες `ExpenseAllocation`s, αποφεύγοντας διπλότυπες δαπάνες κατά το roundtrip import.
  - Ενημέρωση & επαλήθευση στο `tests/test_roundtrip_import_export.py`.
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_roundtrip_import_export.py -v]`

### - [ ] Βήμα 6: Custom ODS Import Προκαταβολών από «Πληρωμές πετρελαίου» `[Δυσκολία: Medium-High] | Αιτιολόγηση επιλογής: Μετατροπή legacy γραμμών προκαταβολής σε canonical AdvanceRequestRow/AdvanceSettlementRow με πλήρη parity`
- **Αρχεία:** `scripts/_personal_expenses.py`, `scripts/_personal_ledger.py`, `tests/test_personal_ods_converter.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§7), `app/importer/schema.py` (`AdvanceRequestRow`, `AdvanceSettlementRow`)
- **Τι θα γίνει:**
  - Στο `scripts/_personal_expenses.py`: διαχωρισμός των γραμμών «Προκαταβολή» από τις κανονικές «Πληρωμή» στο `_parse_oil_payments` (επιστροφή δομημένων εγγραφών προκαταβολής με διαμέρισμα, ένοικο, ημερομηνία, ποσό και προαιρετική ημερομηνία αγοράς αναφοράς).
  - Στο `scripts/_personal_ledger.py`: ομαδοποίηση των προκαταβολών πετρελαίου σε `AdvanceRequestRow` (με ντετερμινιστικό `identity("advance-request", ...)`, `status="issued"` ή `"settled"` αν αντιστοιχίζεται με αγορά πετρελαίου, `total_amount` = άθροισμα προκαταβολών, σύνδεση με το heating/default προφίλ) και — όπου υπάρχει αντίστοιχη αγορά — `AdvanceSettlementRow`, προσθέτοντάς τα στα `bundle.advance_requests` / `bundle.advance_settlements` (και αποφεύγοντας διπλή καταγραφή τους ως απλά `PaymentRow(target_type="oil")`).
  - Ενημέρωση & προσθήκη tests στο `tests/test_personal_ods_converter.py` (parse, direct import & `--verify-parity` για προκαταβολές πετρελαίου).
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_personal_ods_converter.py -v]`

### - [ ] Βήμα 7: UI «Εφαρμογή Πίστωσης» σε Προκαταβολές & Συνδεδεμένη Πληρωμή από τη σελίδα Δαπάνες `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Προσθήκη earmarked_advances στο credit-apply modal και άμεση καταχώρηση πληρωμής αυτοτελούς δαπάνης από τον πίνακα Δαπανών`
- **Αρχεία:** `app/frontend/js/views/_payments_modals.js`, `app/frontend/js/views/expenses.js`, `app/frontend/js/views/_expenses_renderers.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§2, §10)
- **Τι θα γίνει:**
  - **«Εφαρμογή Πίστωσης» σε Προκαταβολές (`_payments_modals.js`):**
    - Στο `openApplyCreditDialog`: συνένωση των επιλέξιμων εκδομένων προκαταβολών από το `vm.earmarked_advances` (`status === "issued"`, `remaining_requested > 0`, matching `apartment_uuid`, `lease_payer_uuid`/`unit_owner_uuid`, `currency` και `source.silo === "building"`) μαζί με το `vm.open_receivables` στο dropdown στόχων.
    - Υποβολή `target_type: "advance_request_payer"` και `target_uuid: commitment_uuid` στο `applyCredit(...)`, με ενημέρωση του default ποσού κατά την αλλαγή επιλεγμένου στόχου.
  - **Συνδεδεμένη Πληρωμή από τη σελίδα Δαπάνες (`expenses.js`, `_expenses_renderers.js`):**
    - Για κάθε εκδομένη (`status === "issued"`) αυτοτελή δαπάνη (`collection_mode === "standalone"`) με ανοιχτό υπόλοιπο στις `allocations` (`balance_due > 0`), προσθήκη κουμπιού ενέργειας **«Καταχώρηση Πληρωμής»** (`data-action="record-expense-payment"`) στη γραμμή της δαπάνης.
    - Άνοιγμα native `<dialog>` (χωρίς `data-guide-id` μέσα στο `<dialog>`, με `type="text" inputmode="decimal"` + `parseDecimalInput()`) που επιτρέπει επιλογή επιμερισμού/υποχρέου (αν υπάρχουν >1 ανοιχτές `allocations`), ποσού, ημερομηνίας, τρόπου πληρωμής και σημειώσεων, καλώντας `createPayment(...)` με `target_type: "specific_bill"`, `expense_bill_uuid: item.public_uuid`, `expense_allocation_uuid: alloc.public_uuid`, και ανανέωση της προβολής.
  - **i18n (`el.json`, `en.json`):** Ταυτόχρονη προσθήκη όλων των νέων κλειδιών και έλεγχος mobile layout (table-to-card).
- **Επαλήθευση:** `[Fast Syntax: node --check]`

### - [ ] Βήμα 8: Contract Tests, Τελική Επαλήθευση & Ενημέρωση `ARCHITECTURE.md` `[Δυσκολία: Low] | Αιτιολόγηση επιλογής: Contract tests frontend, ενημέρωση τεκμηρίωσης αρχιτεκτονικής και εκτέλεση πλήρους test suite`
- **Αρχεία:** `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§2, §3, §4, §6, §7)
- **Τι θα γίνει:**
  - Προσθήκη contract checks στο `tests/test_frontend_shells_contract.py` για τα νέα UI hooks (`advance_request_payer` στο `_payments_modals.js`, `record-expense-payment` στο `expenses.js`) και i18n parity (`el.json` / `en.json`).
  - Ενημέρωση `ARCHITECTURE.md` με τη migration `0021_oil_purchase_single_bill`, το `OilPurchase.expense_bill_id` Single Source of Truth, τα `ExpenseService` 409 guards και τις νέες ροές UI.
  - Εκτέλεση πλήρους test suite (`python3.10.exe -m pytest -v`) ως τελικό βήμα του πλάνου.
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest -v]`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο).
- **Επόμενο βήμα:** Βήμα 1 (`app/db/models/building.py`, `alembic/versions/0021_oil_purchase_single_bill.py`, `tests/test_db_agnostic_and_alembic.py`, `[Δυσκολία: High]` — Migration `0021_oil_purchase_single_bill` & ORM Constraints).
