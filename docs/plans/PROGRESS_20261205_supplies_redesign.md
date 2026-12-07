# PROGRESS.md — Redesign Ενιαίων Παροχών, Προφίλ Κατανομής & Καθαρισμός Open Banking

> **Επιλεγμένη Αρχιτεκτονική:** Επιλογή Β (Προφίλ Κατανομής + Ενιαίες Παροχές με `shared_supply_bill_allocations` snapshots) + Ενιαίο UI «Δαπάνες & Παροχές» (με υπο-tab «Δεξαμενή & Προκαταβολές» για το Πετρέλαιο) + Κατάργηση κωδικών `RENT-`/`KOIN-` + Round-Trip Export/Import.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax/tests, ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (14 Ατομικά Βήματα)

### - [x] Βήμα 1: Μοντέλα Βάσης για Προφίλ Κατανομής & Ενιαίες Παροχές `[Effort: Medium]`
- **Αρχεία:** `app/models/models.py` (τροποποιήθηκαν: `app/models/models.py`, `ARCHITECTURE.md`, `PROGRESS.md`)
- **Τι θα γίνει:**
  - Προσθήκη `AllocationProfile` (`id`, `building_id`, `name`, `allocation_mode` σε `{'fixed_pct', 'closed_30_70', 'meter_readings'}`, `notes`) και `AllocationProfileApartment` (`profile_id`, `apartment_id`, `share_value`, `sort_order`).
  - Επέκταση `SharedSupply` με `allocation_profile_id` (nullable FK), `allocation_mode`, `include_in_monthly_sheet` (bool), `is_oil` (bool), `is_active` (bool), `sort_order`.
  - Επέκταση `SharedSupplyBill` με `billing_year`, `billing_month`, `description` και προαιρετικά πεδία πετρελαίου (`liters`, `level_before_cm`, `level_after_cm`, `price_per_liter`).
  - Προσθήκη `SharedSupplyBillAllocation` (`bill_id`, `apartment_id`, `tenant_or_owner_name`, `percentage`, `amount`, `owner_amount`, `paid_date`, `notes`) για αμετάβλητο snapshot ανά λογαριασμό.
  - Διατήρηση υπαρχόντων μοντέλων (`UtilityBill`, `OilPurchase*`, `Lease.rent_reference_code`, `Receipt.notice_reference_code`) για ασφαλές migration.

### - [x] Βήμα 2: Idempotent Migration & Seed Στάνταρ Παροχών `[Effort: Medium]`
- **Αρχεία:** `app/database.py` (τροποποιήθηκαν: `app/database.py`, `ARCHITECTURE.md`, `PROGRESS.md`)
- **Τι θα γίνει:**
  - Idempotent δημιουργία νέων πινάκων (`allocation_profiles`, `allocation_profile_apartments`, `shared_supply_bill_allocations`) και νέων στηλών σε `shared_supplies` / `shared_supply_bills`.
  - Seed προεπιλεγμένων `AllocationProfile` ανά κτήριο με `includes_utilities=True` («Γενικά Κοινόχρηστα 30/70» από `apartments.general_shares` και «Θέρμανση / Πετρέλαιο 30/70» από `apartments.heating_shares`).
  - Seed στάνταρ τύπων/παροχών (`ΔΕΗ`, `ΕΥΔΑΠ`, `Συντήρηση Ασανσέρ`, `Εβδομαδιαίος Καθαρισμός`, `Πετρέλαιο`, `Συντήρηση Καυστήρα`, `Φυσικό Αέριο`).
  - Idempotent migration υπαρχόντων `utility_bills` → `shared_supply_bills` + `shared_supply_bill_allocations`, και `oil_purchases` / `oil_purchase_allocations` → παροχή `Πετρέλαιο` (`is_oil=True`).

### - [x] Βήμα 3: Ενιαία Μηχανή Υπολογισμών (`calculator.py`) `[Effort: Medium]`
- **Αρχεία:** `app/calculator.py` (τροποποιήθηκαν: `app/calculator.py`, `PROGRESS.md`)
- **Τι θα γίνει:**
  - Επέκταση `calculate_shared_supply_distribution` ώστε να υποστηρίζει τα 3 modes (`fixed_pct`, `closed_30_70`, `meter_readings`), να σέβεται αποθηκευμένα snapshots (`SharedSupplyBillAllocation`) και να διαχωρίζει `tenant_charge` / `owner_charge` (όταν `status == 'Κ'`).
  - Ενημέρωση `calculate_monthly_utilities` ώστε να αθροίζει τα `SharedSupplyBill` με `include_in_monthly_sheet=True` για τον επιλεγμένο `(year, month)` (συν προαιρετική αγορά πετρελαίου από `MonthlySetting`), διατηρώντας συμβατά `tenant_payments` και `receipts`.
  - Ενημέρωση `calculate_dashboard` ώστε οι αυτόνομες παροχές (`include_in_monthly_sheet=False`) να τροφοδοτούν το `shared_supplies_unpaid` και οι ενταγμένες το `unpaid_utilities` (χωρίς διπλομέτρηση).

### - [ ] Βήμα 4: Pydantic Schemas & API Προφίλ / Ενιαίων Παροχών `[Effort: Low]`
- **Αρχεία:** `app/schemas.py`, `app/routers/shared_supplies.py`
- **Τι θα γίνει:**
  - Προσθήκη schemas για `AllocationProfile`, `AllocationProfileApartment`, `SharedSupplyBillAllocation` και τα νέα πεδία `SharedSupply` / `SharedSupplyBill`.
  - Προσθήκη CRUD endpoints `/api/allocation-profiles` (με cascade συγχρονισμό μελών στις συνδεδεμένες παροχές χωρίς αλλοίωση παλιών bill snapshots).
  - Προσθήκη `POST /api/shared-supplies/{id}/copy-allocation` (αντιγραφή προφίλ/διαμερισμάτων/ποσοστών από άλλη παροχή ή προφίλ).
  - Φιλτράρισμα `/api/shared-supply-bills` ανά `building_id`, `year`, `month`, `supply_id` και αυτόματη αποθήκευση snapshot `SharedSupplyBillAllocation` σε `POST`/`PUT`.

### - [ ] Βήμα 5: Προσαρμογή `dashboard_utilities.py` & `oil.py` `[Effort: Low]`
- **Αρχεία:** `app/routers/dashboard_utilities.py`, `app/routers/oil.py`
- **Τι θα γίνει:**
  - Ενημέρωση `GET /api/utilities/sheet` ώστε να επιστρέφει και την ανάλυση ανά ενταγμένη παροχή (`supply_breakdown`).
  - Προσαρμογή `/api/bills` (compatibility wrapper προς `SharedSupplyBill` όπου χρειάζεται).
  - Σύνδεση `oil.py` (αγορές, χρεώσεις, πληρωμές, υπόλοιπο δεξαμενής) με την ενιαία παροχή Πετρελαίου και τα snapshots της, διατηρώντας λειτουργικά τα `/api/oil/payments` και `/api/oil/tank-balances`.

### - [ ] Βήμα 6: Κατάργηση Κωδικών `RENT-`/`KOIN-` & Νέος Smart Matcher `[Effort: Low]`
- **Αρχεία:** `app/routers/open_banking.py`, `app/routers/management.py`
- **Τι θα γίνει:**
  - Στο `open_banking.py`: κατάργηση ταυτοποίησης μέσω `RENT-...` / `KOIN-...`. Ο Smart Matcher να αναγνωρίζει εμβάσματα αποκλειστικά από: `debtor_name`/επώνυμο (ενοικιαστή ή ιδιοκτήτη), όνομα διαμερίσματος στην αιτιολογία, αντιστοίχιση ποσού (`monthly_rent`, `utilities_balance`, `oil_unpaid`, `shared_supplies_unpaid`), και λέξεις-κλειδιά αιτιολογίας.
  - Στο `management.py`: αφαίρεση παραγωγής/αποθήκευσης/έκθεσης των `rent_reference_code` και `notice_reference_code` σε leases & PDF context.

### - [ ] Βήμα 7: PDF Αποδείξεις, Ειδοποιήσεις & Base Templates `[Effort: Low]`
- **Αρχεία:** `app/pdf_generator.py`, `templates/pdf/notice.html`
- **Τι θα γίνει:**
  - Ενημέρωση `prepare_context` στο `pdf_generator.py` ώστε να τροφοδοτεί αναλυτικά τις χρεώσεις παροχών (`supply_charges`) διατηρώντας παράλληλα τα συμβατά placeholders (`general_tenant_charge`, `heating_tenant_charge`, `utility_bills`).
  - Αφαίρεση `notice_reference_code` / `KOIN-...` από `templates/pdf/notice.html` (και έλεγχος `receipt.html` για συμβατότητα).

### - [ ] Βήμα 8: Ενιαίο Round-Trip Excel Export `[Effort: Low]`
- **Αρχεία:** `app/routers/export.py`
- **Τι θα γίνει:**
  - Αναβάθμιση `GET /api/export/excel` (.xlsx) ώστε να εξάγει καθαρά φύλλα για τη νέα δομή: `Κτήρια & Διαμερίσματα`, `Μισθωτήρια` (χωρίς `rent_reference_code`), `Προφίλ Κατανομής`, `Παροχές`, `Λογαριασμοί Παροχών`, `Χρεώσεις & Ενδείξεις`, `Πληρωμές Πετρελαίου`, `Υπόλοιπο Δεξαμενής`, `Πληρωμές Ενοικιαστών`, `Αποδείξεις` (χωρίς `notice_reference_code`).

### - [ ] Βήμα 9: Ενιαίος Excel Importer (Νέο Export + Παλιό Excel) `[Effort: Medium]`
- **Αρχεία:** `app/importer.py`
- **Τι θα γίνει:**
  - Αυτόματη ανίχνευση μορφής αρχείου:
    - **Νέο Export format:** 100% round-trip επανεισαγωγή προφίλ κατανομής, παροχών, λογαριασμών, snapshots/ενδείξεων, πληρωμών, δεξαμενής και αποδείξεων.
    - **Παλιό Excel/Calc format:** διατήρηση εισαγωγής `Sheet1` (`general_shares`, `heating_shares` → Προφίλ `Γενικά Κοινόχρηστα 30/70` & `Θέρμανση 30/70`), αυτόματη αντιστοίχιση `Λογαριασμοί κοινοχρήστων` στις στάνταρ παροχές, `Φυσικό αέριο` → παροχή Φ.Α. με Ωρομετρητή, και φύλλα Πετρελαίου → παροχή Πετρέλαιο.

### - [ ] Βήμα 10: Πλοήγηση & Προσαρμογή Κτηρίων/Διαμερισμάτων `[Effort: Low]`
- **Αρχεία:** `app/frontend/index.html`, `app/frontend/js/app.js`, `app/frontend/js/views/properties.js`
- **Τι θα γίνει:**
  - Ενοποίηση μενού σε `index.html` και `app.js`: αντικατάσταση των 3 επιλογών (`Λογαριασμοί`, `Πετρέλαιο`, `Κοινές Παροχές`) με μία ενιαία επιλογή **`#/paroxes` («Δαπάνες & Παροχές»)** και redirects από `#/logariasmoi` / `#/petrelaio`.
  - Στο `properties.js`: αντικατάσταση της διαχείρισης χιλιοστών από σύνοψη/σύνδεσμο προς τα Προφίλ Κατανομής.

### - [ ] Βήμα 11: Ενιαίο UI «Δαπάνες & Παροχές» + Υπο-tab Πετρελαίου `[Effort: Low]`
- **Αρχεία:** `app/frontend/js/views/shared_supplies.js`, `app/frontend/css/style.css`
- **Τι θα γίνει:**
  - **Καρτέλα 1 — Καθημερινή Καταχώρηση:** σύνδεση με sticky Μήνα/Έτος (`periodChanged`), γρήγορα φίλτρα παροχών, δυναμική φόρμα ανά `allocation_mode` (ποσό, μετρητές, ή λίτρα/στάθμη cm για πετρέλαιο) με live προεπισκόπηση επιμερισμού.
  - **Υπο-tab «Δεξαμενή & Προκαταβολές»:** ορατό μόνο όταν επιλέγεται η παροχή `Πετρέλαιο` (ενσωμάτωση λειτουργιών `oil.js`).
  - **Καρτέλα 2 — Παραμετροποίηση Προφίλ & Παροχών:** CRUD Προφίλ Κατανομής (30/70, σταθερό %, μετρητής) με mobile table-to-card, CRUD Παροχών και κουμπί **«Αντιγραφή κατανομής από…»**.

### - [ ] Βήμα 12: Καθαρισμός `RENT-`/`KOIN-` από Frontend & Πίνακας Κοινοχρήστων `[Effort: Low]`
- **Αρχεία:** `app/frontend/js/views/payments.js`, `app/frontend/js/views/tenants.js`, `app/frontend/js/views/templates_editor.js`, `app/frontend/js/views/utilities_table.js`
- **Τι θα γίνει:**
  - Αφαίρεση εμφάνισης/αντιγραφής κωδικών `RENT-...` και `KOIN-...` από `payments.js`, `tenants.js` και των αντίστοιχων placeholder chips από `templates_editor.js`.
  - Ενημέρωση `utilities_table.js` ώστε να εμφανίζει τις ενταγμένες παροχές/δαπάνες του μήνα από το ενοποιημένο API.

### - [ ] Βήμα 13: Πλήρης Ενημέρωση i18n (`el.json` & `en.json`) `[Effort: Low]`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Προσθήκη όλων των νέων κλειδιών μετάφρασης για Προφίλ Κατανομής, Ενιαίες Δαπάνες & Παροχές, Υπο-tab Δεξαμενής & Προκαταβολών, Αντιγραφή κατανομής και νέο Smart Matcher.
  - Διαγραφή άχρηστων κλειδιών (`RENT-`/`KOIN-` labels, παλιά ξεχωριστά menus) και έλεγχος απόλυτης ταύτισης κλειδιών μεταξύ `el.json` και `en.json`.

### - [ ] Βήμα 14: Tests & Τελικός Συγχρονισμός `ARCHITECTURE.md` `[Effort: Low]`
- **Αρχεία:** `tests/test_calculations_and_api.py`, `tests/test_open_banking.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Ενημέρωση και προσθήκη tests για: 3 modes κατανομής (`fixed_pct`, `closed_30_70`, `meter_readings`), snapshots λογαριασμών, copy allocation, round-trip Excel export/import (+ legacy import) και Smart Matcher χωρίς `RENT-`/`KOIN-`.
  - Εκτέλεση `pytest` και τελική ενημέρωση του `ARCHITECTURE.md`.

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Βήμα 3 (`app/calculator.py` — υποστήριξη `fixed_pct`, `closed_30_70`, `meter_readings`, snapshots `SharedSupplyBillAllocation`, διαχωρισμός `tenant_charge`/`owner_charge`, ενσωμάτωση ενταγμένων παροχών στο `calculate_monthly_utilities` και αποφυγή διπλομέτρησης στο `calculate_dashboard`).
- **Επόμενο βήμα:** Βήμα 4 (`app/schemas.py`, `app/routers/shared_supplies.py`, `[Effort: Low]` — Pydantic schemas & API για `AllocationProfile`, `copy-allocation`, φιλτράρισμα & snapshots).
