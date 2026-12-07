# PROGRESS.md — Dead Code & Unused Assets Cleanup (Pre-Redesign)

> **Επιλεγμένη Αρχιτεκτονική:** Αφαίρεση επιβεβαιωμένων νεκρών backend endpoints, αχρησιμοποίητων Pydantic schemas, unused frontend JS exports & CSS κλάσεων, και των 92 ορφανών i18n κλειδιών σε 4 ατομικά βήματα. Διατηρούνται ρητά τα `GET /api/locales` & `GET/PUT /api/settings/currency` (για μελλοντικό multitenant currency setup) καθώς και τα legacy DB models (`natural_gas_bills`, `utility_supply_types`, `utility_bills`) για συμβατότητα legacy `.xls/.xlsx` import.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (4 Ατομικά Βήματα)

### - [ ] Βήμα 1: Διαγραφή Dead Backend Endpoints & Unused Pydantic Schemas `[Effort: Low]`
- **Αρχεία:** `app/routers/open_banking.py`, `app/routers/oil.py`, `app/schemas.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Στο `app/routers/open_banking.py`: διαγραφή του `GET /api/banking/reference-codes`.
  - Στο `app/routers/oil.py`: διαγραφή των `POST /api/oil/purchases/{purchase_id}/recalculate` και `POST/PUT/DELETE /api/oil/allocations*` (και τυχόν αχρησιμοποίητων imports).
  - Στο `app/schemas.py`: διαγραφή των 6 αχρησιμοποίητων schemas (`MonthlySettingUpdate`, `DocumentTemplateCreate`, `DocumentTemplateUpdate`, `DocumentTemplateResponse`, `AllocationProfileResponse`, `SharedSupplyBillAllocationResponse`).
  - **ΔΙΑΤΗΡΗΣΗ:** Να ΜΗΝ αγγιχτούν τα `GET /api/locales` & `GET/PUT /api/settings/currency` στο `app/routers/buildings_apartments.py`.
  - Ενημέρωση του `ARCHITECTURE.md` (αφαίρεση των διαγραμμένων routes από Ενότητα 5).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_open_banking.py tests/test_calculations_and_api.py -v`

### - [ ] Βήμα 2: Διαγραφή Legacy Endpoints (`/api/gas`, `/api/supply-types`, `/copy-allocation`) & Ενημέρωση Tests `[Effort: Low]`
- **Αρχεία:** `app/routers/management.py`, `app/routers/shared_supplies.py`, `tests/test_calculations_and_api.py`, `tests/test_unified_supplies_and_profiles.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Στο `app/routers/management.py`: διαγραφή των `GET/POST/PUT/DELETE /api/gas` (και αχρησιμοποίητων imports).
  - Στο `app/routers/shared_supplies.py`: διαγραφή των `GET/POST/PUT/DELETE /api/supply-types` και `POST /api/shared-supplies/{supply_id}/copy-allocation`.
  - **ΔΙΑΤΗΡΗΣΗ:** Διατήρηση των ORM models (`NaturalGasBill`, `UtilitySupplyType`) και `app/importer/legacy.py` για συμβατότητα legacy Excel import.
  - Ενημέρωση των `tests/test_calculations_and_api.py` και `tests/test_unified_supplies_and_profiles.py` ώστε να αφαιρεθούν οι κλήσεις στα καταργημένα endpoints.
  - Ενημέρωση του `ARCHITECTURE.md` (περιγραφές `management.py`, `shared_supplies.py`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_calculations_and_api.py tests/test_unified_supplies_and_profiles.py -v`

### - [ ] Βήμα 3: Καθαρισμός Frontend (Unused JS Exports & CSS Κλάσεις) `[Effort: Low]`
- **Αρχεία:** `app/frontend/js/api.js`, `app/frontend/css/style.css`
- **Τι θα γίνει:**
  - Στο `app/frontend/js/api.js`: διαγραφή των 4 αχρησιμοποίητων exports (`getJSON`, `postJSON`, `openPDF`, `downloadPDF`).
  - Στο `app/frontend/css/style.css`: γρήγορος επανέλεγχος ότι η `.btn-primary` δεν χρησιμοποιείται σε `templates/pdf/*.html` και διαγραφή των 6 αχρησιμοποίητων CSS κλάσεων (`.apt-cell-inline`, `.btn-primary`, `.pay-ref-chips`, `.ref-mini-chip`, `.status-debt`, `.ui-tooltip-badge`).
- **Επαλήθευση:** Έλεγχος ότι δεν υπάρχουν broken imports στα `app/frontend/js/**/*.js` και `python3.10.exe -m pytest tests/test_pdf_generator.py -v`.

### - [ ] Βήμα 4: Καθαρισμός 92 Ορφανών i18n Κλειδιών (`el.json` & `en.json`) & Πλήρης Test Suite `[Effort: Low]`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Ταυτόχρονη διαγραφή και από τα δύο αρχεία των 92 ορφανών κλειδιών:
    - `ui.*` (3): `ui.load_error`, `ui.ss_allocation_summary`, `ui.ss_apply`
    - `html.*` (1): `html.tank_help_body`
    - `phrases.*` (88): παλιά λεκτικά Πετρελαίου/Δεξαμενής, `RENT-`/`KOIN-` και παλιών Κοινοχρήστων (όπως καταγράφηκαν στο Audit).
  - Επαλήθευση ότι `el.json` και `en.json` είναι έγκυρα JSON και διατηρούν 100% συμμετρία κλειδιών (484 κλειδιά το καθένα).
- **Επαλήθευση:** Πλήρης test suite `python3.10.exe -m pytest -v`.

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο).
- **Επόμενο βήμα:** Βήμα 1 (`app/routers/open_banking.py`, `app/routers/oil.py`, `app/schemas.py`, `[Effort: Low]` — Διαγραφή dead backend endpoints & 6 unused Pydantic schemas).
