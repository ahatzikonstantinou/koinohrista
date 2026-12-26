# PROGRESS.md — Συνδεδεμένες Στάθμες Δεξαμενής στις Αγορές Πετρελαίου

> **Επιλεγμένη Αρχιτεκτονική:** Single Source of Truth στον πίνακα `oil_tank_balances` (καμία στήλη στάθμης στον `oil_purchases`) μέσω `source_purchase_id` (org-scoped composite FK, `ON DELETE CASCADE`) και νέων `measurement_type` τιμών (`purchase_before`, `purchase_after`). Και τα δύο πεδία στάθμης (πριν / μετά) είναι προαιρετικά στη φόρμα αγοράς (με αμφίδρομο `cm ↔ λίτρα` όταν υπάρχουν διαστάσεις δεξαμενής), οι συνδεδεμένες μετρήσεις επεξεργάζονται και από τις δύο καρτέλες, απαγορεύεται η μεμονωμένη διαγραφή τους (`409 Conflict`), διαγράφονται αυτόματα με τη διαγραφή της αγοράς, συνδέονται αμφίδρομα στο UI (μετάβαση στην καρτέλα + scroll & highlight) και υποστηρίζονται πλήρως σε Excel export/import.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (5 Ατομικά Βήματα)

### - [x] Βήμα 1: Migration `0020_oil_purchase_levels` & ORM constraints `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: DB-agnostic Alembic migration με composite FK, partial unique index και check constraints`
- **Αρχεία:** `app/db/models/building.py`, `alembic/versions/0020_oil_purchase_levels.py`, `tests/test_db_agnostic_and_alembic.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§3)
- **Τι θα γίνει:**
  - Στο `OilTankBalance` (`app/db/models/building.py`):
    - Επέκταση του `CheckConstraint` για `measurement_type` ώστε να περιλαμβάνει `'purchase_before'` και `'purchase_after'` (μαζί με `'periodic'`, `'move_out'`, `'move_in'`, `'handover'`, `'initial'`).
    - Προσθήκη στήλης `source_purchase_id: Mapped[int | None]` (nullable, indexed), με org-scoped `ForeignKeyConstraint(["source_purchase_id", "organization_id"], ["oil_purchases.id", "oil_purchases.organization_id"], name="fk_oil_tank_balances_source_purchase_scope", ondelete="CASCADE")` και relationship `source_purchase`.
    - Προσθήκη `CheckConstraint` ώστε `measurement_type IN ('purchase_before', 'purchase_after')` να ισχύει **αν και μόνο αν** `source_purchase_id IS NOT NULL`.
    - Προσθήκη unique index `ux_oil_tank_balances_source_purchase_type` στα `(source_purchase_id, measurement_type)` με `sqlite_where=text("source_purchase_id IS NOT NULL")` / `postgresql_where=text("source_purchase_id IS NOT NULL")` (το πολύ 1 `purchase_before` και 1 `purchase_after` ανά αγορά).
  - Δημιουργία `alembic/versions/0020_oil_purchase_levels.py` (`down_revision = "0019_advances"`, `render_as_batch=True`) με downgrade guard αν υπάρχουν εγγραφές με `source_purchase_id IS NOT NULL` ή `measurement_type IN ('purchase_before', 'purchase_after')`.
  - Προσθήκη tests στο `tests/test_db_agnostic_and_alembic.py` για upgrade/downgrade `0020`, unique `(source_purchase_id, measurement_type)`, check constraint και cascade delete.
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_db_agnostic_and_alembic.py -v]`

### - [x] Βήμα 2: Domain, ORM Mappers & Repository για `source_purchase_id` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ενημέρωση immutable domain record, mappers και repository queries`
- **Αρχεία:** `app/domain/building.py`, `app/repositories/_building_mappers.py`, `app/repositories/interfaces.py`, `app/repositories/building_repo.py`, `tests/test_building_repo.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§3, §4)
- **Τι θα γίνει:**
  - Προσθήκη `source_purchase_id: int | None = None` στο `OilTankBalanceRecord` (`app/domain/building.py`) και ενημέρωση `to_oil_tank_balance_record` / ORM writes στο `app/repositories/_building_mappers.py`.
  - Ενημέρωση `BuildingRepositoryPort` (`app/repositories/interfaces.py`) και `SQLAlchemyBuildingRepository` (`app/repositories/building_repo.py`):
    - Αποθήκευση/ενημέρωση `source_purchase_id` στα `record_oil_tank_balance` / `update_oil_tank_balance`.
    - Προσθήκη μεθόδου `list_oil_tank_balances_for_purchase(purchase_id, *, organization_id)` (και batch `list_oil_tank_balances_for_purchases(purchase_ids, *, organization_id)` αν χρειάζεται).
  - Unit tests στο `tests/test_building_repo.py` για create/read/list-by-purchase, org-scope isolation και cascade delete κατά τη διαγραφή της αγοράς.
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_building_repo.py -v]`

### - [x] Βήμα 3: `OilService`, Schemas, Routers & `BuildingPresenter` `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Ατομικός συγχρονισμός αγορών/μετρήσεων, FIFO αποτίμηση, 409 guards και API/Presenter συμβόλαιο`
- **Αρχεία:** `app/services/oil_service.py`, `app/services/_oil_tank_balances.py`, `app/services/_oil_helpers.py`, `app/schemas/property.py`, `app/routers/_building_oil_routes.py`, `app/presenters/building_presenter.py`, `tests/test_oil_and_lease_services.py`, `tests/test_presenters_building_and_leases.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§2, §6)
- **Τι θα γίνει:**
  - **Schemas (`app/schemas/property.py`) & Routes (`app/routers/_building_oil_routes.py`):**
    - Προσθήκη προαιρετικών πεδίων `level_before_cm`, `liters_before`, `level_after_cm`, `liters_after` στα `OilPurchaseCreateRequest` και `OilPurchaseUpdateRequest` (με `UNSET` semantics στο PATCH ώστε ρητό `null` να καθαρίζει τη συνδεδεμένη μέτρηση ενώ η παράλειψη να τη διατηρεί).
  - **Service (`app/services/oil_service.py`, `_oil_tank_balances.py`, `_oil_helpers.py`):**
    - Στο `create_oil_purchase`: αν δοθεί στάθμη πριν και/ή μετά (cm ή λίτρα, με μετατροπή `cm ↔ liters` αν υπάρχουν διαστάσεις δεξαμενής), δημιουργία αντίστοιχης `OilTankBalanceRecord` στο ίδιο transaction με `source_purchase_id = purchase.id`:
      - `purchase_before`: `measured_at = purchase_date 00:00:00 UTC` (FIFO αποτίμηση πριν τη νέα αγορά).
      - `purchase_after`: `measured_at = purchase_date 00:01:00 UTC` (FIFO αποτίμηση μετά τη νέα αγορά).
      - Validation: αν δοθούν και τα δύο, έλεγχος `after_liters >= before_liters` (αλλιώς `OilValidationError`).
    - Στο `update_oil_purchase`: συγχρονισμός συνδεδεμένων μετρήσεων (update in-place αν υπάρχει, create αν συμπληρώθηκε νέο, delete αν καθαρίστηκε ρητά με `None`), ενημέρωση `measured_at` αν άλλαξε η `purchase_date` και επανυπολογισμός FIFO.
    - Στο `delete_oil_purchase`: audit log και ατομική διαγραφή των συνδεδεμένων μετρήσεων μαζί με την αγορά.
    - Στο `delete_oil_tank_balance` (`_oil_tank_balances.py`): απόρριψη με `OilConflictError` (HTTP 409) όταν `existing.source_purchase_id is not None`.
    - Στο `update_oil_tank_balance` (`_oil_tank_balances.py`): επιτρέπεται κανονικά η επεξεργασία στάθμης (`height_cm` / `liters`) και `notes` για συνδεδεμένες μετρήσεις, διατηρώντας κλειδωμένα τα `measurement_type` και `source_purchase_id`.
  - **Presenter (`app/presenters/building_presenter.py`):**
    - Προσθήκη `source_purchase_uuid: str | None = None` στο `BuildingOilBalanceItem`.
    - Προσθήκη `before_balance` / `after_balance` (ή `before_balance_uuid`, `before_level_cm`, `before_liters`, `after_balance_uuid`, `after_level_cm`, `after_liters`) στο `BuildingOilPurchaseItem` από τις συνδεδεμένες μετρήσεις.
  - Προσθήκη στοχευμένων tests στα `tests/test_oil_and_lease_services.py` και `tests/test_presenters_building_and_leases.py`.
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_oil_and_lease_services.py tests/test_presenters_building_and_leases.py -v]`

### - [x] Βήμα 4: Excel Import/Export υποστήριξη `source_purchase_uuid` & νέων τύπων μέτρησης `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Canonical workbook schema, exporter και clean-restore import για συνδεδεμένες μετρήσεις`
- **Αρχεία:** `app/importer/schema.py`, `app/importer/_oil_references.py`, `app/importer/_service_oil_upserts.py`, `app/exporter/_oil_rows.py`, `app/repositories/_oil_workbook_rows.py`, `tests/test_roundtrip_import_export.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§7)
- **Τι θα γίνει:**
  - Προσθήκη στήλης `source_purchase_uuid` (EL/EN headers) στο φύλλο `oil_tank_balances` (`app/importer/schema.py`, `app/exporter/_oil_rows.py`, `app/repositories/_oil_workbook_rows.py`) και αποδοχή των `purchase_before` / `purchase_after` στο `measurement_type`.
  - Επίλυση `source_purchase_uuid -> source_purchase_id` στο `app/importer/_oil_references.py` και αποθήκευση στο `app/importer/_service_oil_upserts.py` (μετά το upsert των `oil_purchases`, με αυστηρό έλεγχο building/org scope).
  - Προσθήκη roundtrip test στο `tests/test_roundtrip_import_export.py` (export + clean restore για αγορά με `purchase_before` και `purchase_after` μετρήσεις).
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_roundtrip_import_export.py -v]`

### - [x] Βήμα 5: Frontend UI (Φόρμα Αγοράς, Cross-Navigation, i18n, CSS), Contract Tests & `ARCHITECTURE.md` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Vanilla ES6+ modals/tables με αμφίδρομο cm↔λίτρα, αμφίδρομη πλοήγηση με highlight και πλήρη i18n/contract επαλήθευση`
- **Αρχεία:** `app/frontend/js/views/_building_oil_modals.js`, `app/frontend/js/views/_building_oil_tables.js`, `app/frontend/js/views/_building_oil_tab.js`, `app/frontend/css/base.css`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§10, §11)
- **Τι θα γίνει:**
  - **Φόρμα Αγοράς (`_building_oil_modals.js`):**
    - Πέρασμα `tankDimensions` στο `createPurchaseModalController`.
    - Προσθήκη δύο προαιρετικών ενοτήτων/ζευγών πεδίων: **Στάθμη Πριν** (`oil-p-before-cm`, `oil-p-before-liters`) και **Στάθμη Μετά** (`oil-p-after-cm`, `oil-p-after-liters`). Όταν υπάρχουν διαστάσεις δεξαμενής, η αλλαγή `cm` επανυπολογίζει τα `λίτρα` και η αλλαγή `λίτρων` επανυπολογίζει τα `cm` (αμφίδρομα, όπως στο modal μέτρησης).
    - Προ-συμπλήρωση από `purchase.before_balance` / `purchase.after_balance` στην επεξεργασία· αποστολή `null` όταν ο χρήστης καθαρίζει πεδίο που είχε τιμή.
  - **Πίνακες & Αμφίδρομη Πλοήγηση (`_building_oil_tables.js`, `_building_oil_tab.js`, `base.css`):**
    - Στον πίνακα **Μετρήσεων**:
      - Badge τύπου μέτρησης για `purchase_before` / `purchase_after`.
      - Κουμπί μετάβασης στη συνδεδεμένη αγορά (`onNavigateToPurchase`), ενεργό **μόνο** όταν υπάρχει `source_purchase_uuid` (disabled αλλιώς).
      - Κουμπί διαγραφής **disabled** με επεξηγηματικό tooltip όταν υπάρχει `source_purchase_uuid`.
      - Η επεξεργασία παραμένει ενεργή κανονικά (κλειδωμένος τύπος μέτρησης στο modal μέτρησης όταν είναι συνδεδεμένη).
    - Στον πίνακα **Αγορών**:
      - Εμφάνιση στάθμης πριν / μετά (όταν υπάρχουν) ως clickable links (`onNavigateToBalance`) που αλλάζουν στην υπο-καρτέλα «Μετρήσεις», κάνουν `scrollIntoView` και εφαρμόζουν προσωρινό highlight (`.is-highlighted`) στη γραμμή της μέτρησης (και αντίστοιχα στη γραμμή της αγοράς όταν ερχόμαστε από μέτρηση).
      - Έλεγχος mobile layout (table-to-card `data-label`).
  - **i18n (`el.json`, `en.json`):** Ταυτόχρονη προσθήκη όλων των νέων κλειδιών (ετικέτες στάθμης πριν/μετά, badges `purchase_before`/`purchase_after`, tooltips/κουμπιά πλοήγησης και απαγόρευσης διαγραφής).
  - **Ενημέρωση `tests/test_frontend_shells_contract.py` & `ARCHITECTURE.md`:** Προσθήκη contract checks και τεκμηρίωση της migration `0020` και των νέων χαρακτηριστικών στο `ARCHITECTURE.md`.
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_frontend_shells_contract.py tests/test_frontend_foundation.py tests/test_oil_and_lease_services.py tests/test_presenters_building_and_leases.py tests/test_roundtrip_import_export.py -v]`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Βήμα 5 — Frontend UI (Φόρμα Αγοράς, Cross-Navigation, i18n, CSS), Contract Tests & `ARCHITECTURE.md`. Τροποποιήθηκαν: `app/frontend/js/views/_building_oil_modals.js`, `app/frontend/js/views/_building_oil_tables.js`, `app/frontend/js/views/_building_oil_tab.js`, `app/frontend/css/base.css`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md`. Όλα τα tests που αφορούν το πλάνο πέρασαν (93/94 στο στοχευμένο σετ· η μοναδική αστοχία είναι προϋπάρχουσα εκτός scope στο `js/_shell_enhancements.js`, 568 > 500 γραμμές).
- **Επόμενο βήμα:** Ολοκληρώθηκαν όλα τα βήματα του πλάνου (5/5). Έτοιμο για `/clean-progress`.
