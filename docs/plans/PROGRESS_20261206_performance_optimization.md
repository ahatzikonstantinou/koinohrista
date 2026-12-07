# PROGRESS.md — Βελτιστοποίηση Απόδοσης Backend & Frontend SPA

> **Επιλεγμένη Αρχιτεκτονική:** Εξάλειψη N+1 SQL queries και διπλών υπολογισμών στη μηχανή `Decimal` (`common.py`, `supplies.py`, `settlement.py`, `utilities.py`, `dashboard.py`) και στο `GET /api/shared-supply-bills` με request-scoped preloading, `selectinload` και O(1) in-memory lease resolution. Στο frontend SPA: κοινό in-flight/cache helper `getDashboardData()` στο `api.js`, `refreshHeaderKpis(force = true)` για άμεση ακύρωση cache μετά από `POST`/`PUT`/`DELETE`, σταθερό `const APP_BOOT_V = Date.now();` για τα dynamic module imports και `routeGeneration` + `AbortController` race-condition guards στο `app.js`.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (12 Ατομικά Βήματα)

### - [ ] Βήμα 1: In-Memory Lease Resolution & Preloaded Cache Helpers στη Μηχανή Κατανομής `[Effort: Low]`
- **Αρχεία:** `app/calculator/common.py`, `app/calculator/supplies.py`
- **Τι θα γίνει:**
  - Στο `app/calculator/common.py`: προσθήκη pure in-memory συνάρτησης `resolve_active_lease_from_list(leases, year, month)` (με την ίδια λογική φιλτραρίσματος `start_date <= period_start` και `end_date is None or end_date >= period_start` και ταξινόμηση `start_date DESC, id DESC` όπως η `get_active_lease`) και `build_leases_by_apartment(db, apartment_ids=None)` που φορτώνει τα `Lease` εφάπαξ. Η `get_active_lease` παραμένει συμβατή για μεμονωμένες κλήσεις.
  - Στο `app/calculator/supplies.py`: ενημέρωση του `_make_resolvers(db, apt_names, leases_by_apt=None)` ώστε η `get_status(aid, yr, mo)` να επιλύει σε O(1) από το `leases_by_apt` όταν παρέχεται (διατηρώντας fallback στη `get_active_lease` όταν είναι `None`).
  - Προσθήκη προαιρετικών παραμέτρων `leases_by_apt=None, apt_names_cache=None` στις `calculate_bill_distribution` και `calculate_shared_supply_distribution` (χωρίς αλλαγή των προεπιλεγμένων υπογραφών ή των `Decimal` υπολογισμών).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_unified_supplies_and_profiles.py -v`

### - [ ] Βήμα 2: Eager Loading & Single-Pass Υπολογισμοί στο `settlement.py` `[Effort: Medium]`
- **Αρχεία:** `app/calculator/settlement.py`
- **Τι θα γίνει:**
  - Στο `_compute_building_bill_charges(db, building_id, leases_by_apt=None, bills=None)`: προσθήκη nested `selectinload` για `allocations -> apartment`, `readings -> apartment`, `shared_supply -> members -> apartment`, `shared_supply -> meter_type`, `shared_supply -> allocation_profile -> members -> apartment` και `allocation_profile -> members -> apartment`· προ-φόρτωση `leases_by_apt` & `apt_names` μία φορά και μεταβίβαση στα `calculate_shared_supply_distribution` / `calculate_bill_distribution`.
  - Στο `_resolve_payment_lease_id(..., leases_by_apt=None)`: επίλυση active/prior lease in-memory όταν παρέχεται `leases_by_apt`.
  - Στο `recalculate_apartment_allocations`: αποφυγή διπλού query των `SharedSupplyBill` (μεταβίβαση `bills` και `leases_by_apt` στο `_compute_building_bill_charges` και στο `_resolve_payment_lease_id`).
  - Στο `get_tenant_ledger_summary(db, apartment_id, year, month, *, preloaded=None)`: υποστήριξη προαιρετικού `preloaded` dict (`charges_map`, `building_bills`, `leases_by_apt`, `apt_payments`, `oil_settings`, `oil_allocs`, `oil_payments`, `apartment`, `supply_names`), και batch preloading των `OilPurchaseAllocation`/`OilPayment` όταν καλείται αυτόνομα.
  - Στο `get_unsettled_expenses(db, building_id=None, include_settled=False, reference_date=None, *, preloaded=None)`: επαναχρησιμοποίηση του ήδη φορτωμένου `leases_by_apt` αντί `get_active_lease` / `_resolve_payment_lease_id` DB queries σε βρόχους, ευρετηρίαση `payments_by_apt` για την ενότητα `departed_debts`, και προαιρετική χρήση προ-υπολογισμένου `charges_by_building`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_settlement.py -v`

### - [ ] Βήμα 3: Εξάλειψη Διπλών Υπολογισμών & N+1 στα `utilities.py` και `dashboard.py` `[Effort: Medium]`
- **Αρχεία:** `app/calculator/utilities.py`, `app/calculator/dashboard.py`
- **Τι θα γίνει:**
  - Στο `calculate_monthly_utilities(db, building_id, year, month, *, shared_ctx=None)`:
    - Εφάπαξ preloading (ή reuse από `shared_ctx`) για `leases_by_apt`, `charges_map`, `building_bills`, `TenantPayment` των διαμερισμάτων του κτηρίου, `MonthlySetting`, `OilPurchaseAllocation` και `OilPayment` της επιλεγμένης αγοράς πετρελαίου — μηδενίζοντας τα queries μέσα στον βρόχο `for item in statuses`.
    - Μεταβίβαση `preloaded` dict στο `get_tenant_ledger_summary`.
    - Προσθήκη `selectinload` για `members`, `meter_type`, `allocation_profile.members` στα `active_supplies` και `standalone_bills` (ή επαναχρησιμοποίηση `charges_map` / `dist_list`).
  - Στο `calculate_dashboard(db, year, month)`:
    - Εφάπαξ preloading σε επίπεδο αιτήματος: `buildings`, `apartments`, `leases_by_apt`, `charges_by_building`, `all_bills`, `payments_by_apt` (με `selectinload(bill_allocations, reserved_supply)`), `OilTankBalance`, `OilPayment` (προκαταβολές), `MonthlySetting`.
    - **Αφαίρεση της 2ης κλήσης `get_tenant_ledger_summary`** (γραμμή ~442): επαναχρησιμοποίηση του `u_row["special_tracking"]` που επιστρέφει ήδη η `calculate_monthly_utilities` για κάθε διαμέρισμα.
    - Αντικατάσταση όλων των queries μέσα στον βρόχο `for apt in apartments` (`get_active_lease`, `curr_payments`, `recorded_payments`, `OilPayment` προκαταβολές) με O(1) lookup στα preloaded dicts.
    - Μεταβίβαση `preloaded` (`charges_by_building`, `leases_by_apt`, `all_bills`, `all_payments`, κ.λπ.) στο `get_unsettled_expenses` ώστε να μην ξανατρέχει `_compute_building_bill_charges`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_planning_and_dashboard.py tests/test_calculations_and_api.py -v`

### - [ ] Βήμα 4: Εξάλειψη N+1 στο `GET /api/shared-supply-bills` `[Effort: Low]`
- **Αρχεία:** `app/routers/shared_supply_bills.py`
- **Τι θα γίνει:**
  - Στο `list_all_shared_supply_bills`: προσθήκη nested `selectinload` για `allocations.apartment`, `readings.apartment`, `owner_apartment`, `allocation_profile.members.apartment` και `shared_supply` (`members.apartment`, `meter_type`, `allocation_profile.members.apartment`).
  - Αντικατάσταση του loop `db.get(SharedSupply, sid)` + query ανά `sid` με **1 query** για όλα τα `SharedSupply` (`SharedSupply.id.in_(needed_supply_ids)`) και **1 query** για όλα τα `SharedSupplyBill` (`SharedSupplyBill.shared_supply_id.in_(needed_supply_ids)`), ομαδοποιημένα σε dict στη μνήμη.
  - Preload `leases_by_apt` μία φορά για τα κτήρια/διαμερίσματα των αποτελεσμάτων και μεταβίβαση στις `calculate_shared_supply_distribution` / `calculate_bill_distribution`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_unified_supplies_and_profiles.py -v`

### - [ ] Βήμα 5: Κοινό Dashboard Cache/Deduplication, Σταθερό Boot Version & Race-Condition Guards στο Core Frontend `[Effort: Low]`
- **Αρχεία:** `app/frontend/js/api.js`, `app/frontend/js/app.js`
- **Τι θα γίνει:**
  - Στο `app/frontend/js/api.js`: προσθήκη και export των `getDashboardData(year, month, { force = false, signal } = {})` και `invalidateDashboardCache()`. Η `getDashboardData` κάνει deduplication των ταυτόχρονων κλήσεων για το ίδιο `(year, month)` (κρατάει in-flight promise + short-lived cache π.χ. 3s) και ακυρώνει το cache όταν `force === true`.
  - Στο `app/frontend/js/app.js`:
    - Ορισμός `const APP_BOOT_V = Date.now();` στην κορυφή και αντικατάσταση του `?v=${Date.now()}` στο `import(\`${modulePath}?v=${APP_BOOT_V}\`)`.
    - Προσθήκη `routeGeneration` counter και `AbortController` (`routeAbortController`) στη `loadRoute()`· ακύρωση προηγούμενου controller, μεταβίβαση `signal` στο `fetch` του `.html` shell και στο `initializer(mainContent, { year, month, signal })`, και έλεγχος `myGen === routeGeneration` μετά από κάθε `await` (αγνοώντας `AbortError`).
    - Ενημέρωση `async function refreshHeaderKpis(force = true)` (και `window.refreshHeaderKpis = refreshHeaderKpis;`, `window.getDashboardData = getDashboardData;`): με `force = true` ακυρώνει το cache και φέρνει φρέσκα δεδομένα· μέσα στη `loadRoute()` και στο boot καλείται `refreshHeaderKpis(false)`.
    - Αφαίρεση των διπλών κλήσεων `refreshHeaderKpis()` από τους listeners `hashchange` και `periodChanged` (αφού καλείται ήδη από τη `loadRoute()`), και κλήση `invalidateDashboardCache()` στο `periodChanged`.
- **Επαλήθευση:** Έλεγχος JS syntax και φόρτωσης της εφαρμογής στον browser (`#/episkopisi` -> 1 μόνο `GET /api/dashboard`, σταθερό `?v=...` στα imports).

### - [ ] Βήμα 6: Ενοποίηση Dashboard Fetch & Mutation Invalidation στα `dashboard.js`, `utilities_table.js`, `payments.js` `[Effort: Low]`
- **Αρχεία:** `app/frontend/js/views/dashboard.js`, `app/frontend/js/views/utilities_table.js`, `app/frontend/js/views/payments.js`
- **Τι θα γίνει:**
  - Χρήση `getDashboardData` από `../api.js` αντί άμεσου `fetch('/api/dashboard...')` στα `dashboard.js`, `utilities_table.js` και `payments.js` (με μεταβίβαση `detail?.signal` όπου υπάρχει).
  - Στο `dashboard.js`: στο `reload()` κλήση `await getDashboardData(period.year, period.month, { force: true })` και ενημέρωση header KPIs (`window.refreshHeaderKpis?.(false)` ώστε να μην ξαναγίνει 2ο fetch).
  - Στο `utilities_table.js` (μετά το `PUT /api/utilities/settings`) και στο `payments.js` (μετά από κάθε `POST`/`PUT`/`DELETE` πληρωμής ή PIN/write-off): κλήση `window.refreshHeaderKpis?.(true)` για ακύρωση cache και ανανέωση των sticky KPIs.
- **Επαλήθευση:** Έλεγχος εναλλαγής σε `#/episkopisi`, `#/koina`, `#/pliromes` (μέγιστο 1 `/api/dashboard` per navigation) και ενημέρωσης header KPIs μετά από αποθήκευση.

### - [ ] Βήμα 7: Ενοποίηση Dashboard Fetch & Mutation Invalidation στα `tenants.js`, `payments_receipts.js`, `payments_banking.js` `[Effort: Low]`
- **Αρχεία:** `app/frontend/js/views/tenants.js`, `app/frontend/js/views/payments_receipts.js`, `app/frontend/js/views/payments_banking.js`
- **Τι θα γίνει:**
  - Στο `tenants.js`: χρήση `getDashboardData(p.year, p.month)` από `../api.js` μέσα στη `loadMetadata()`, και κλήση `window.refreshHeaderKpis?.(true)` μετά από κάθε επιτυχή μεταβολή μισθωτηρίου (`POST`/`PUT`/`DELETE` και `/renew`).
  - Στα `payments_receipts.js` και `payments_banking.js`: κλήση `window.refreshHeaderKpis?.(true)` μετά από κάθε επιτυχή μεταβολή (`POST`/`PUT`/`DELETE` — δημιουργία/κλείδωμα/ακύρωση απόδειξης, sync/confirm/unconfirm/ignore τραπεζικής κίνησης).
- **Επαλήθευση:** Έλεγχος `#/enoikiastes` (1 `/api/dashboard` call) και καρτελών αποδείξεων/τραπέζης στο `#/pliromes`.

### - [ ] Βήμα 8: Cache Invalidation & Sticky KPI Sync στα `bills_tab.js`, `unsettled_tab.js`, `planning_tab.js` `[Effort: Low]`
- **Αρχεία:** `app/frontend/js/views/shared_supplies/bills_tab.js`, `app/frontend/js/views/shared_supplies/unsettled_tab.js`, `app/frontend/js/views/shared_supplies/planning_tab.js`
- **Τι θα γίνει:**
  - Κλήση `window.refreshHeaderKpis?.(true)` μετά από κάθε επιτυχή `POST`/`PUT`/`DELETE` μεταβολή στα 3 tabs:
    - `bills_tab.js` (δημιουργία/επεξεργασία/διαγραφή δαπάνης),
    - `unsettled_tab.js` (εξόφληση οφειλών/αποχωρησάντων),
    - `planning_tab.js` (ενέργειες υπενθυμίσεων/κανόνων/To-Do και μετατροπή σε δαπάνη).
- **Επαλήθευση:** Έλεγχος καταχώρησης/διαγραφής δαπάνης και εξόφλησης στο `#/paroxes` — άμεση ανανέωση των sticky KPIs και του cache.

### - [ ] Βήμα 9: Cache Invalidation & Sticky KPI Sync στα `oil_tank_tab.js`, `setup_tab.js` `[Effort: Low]`
- **Αρχεία:** `app/frontend/js/views/shared_supplies/oil_tank_tab.js`, `app/frontend/js/views/shared_supplies/setup_tab.js`
- **Τι θα γίνει:**
  - Κλήση `window.refreshHeaderKpis?.(true)` μετά από κάθε επιτυχή `POST`/`PUT`/`DELETE` μεταβολή (αγορές/πληρωμές/μετρήσεις πετρελαίου, προφίλ κατανομής, παροχές και τύπους μετρητών).
- **Επαλήθευση:** Έλεγχος ενεργειών δεξαμενής πετρελαίου και ρυθμίσεων παροχών στο `#/paroxes`.

### - [ ] Βήμα 10: Cache Invalidation & Sticky KPI Sync στα `properties.js`, `import_excel.js` `[Effort: Low]`
- **Αρχεία:** `app/frontend/js/views/properties.js`, `app/frontend/js/views/import_excel.js`
- **Τι θα γίνει:**
  - Κλήση `window.refreshHeaderKpis?.(true)` μετά από κάθε επιτυχή `POST`/`PUT`/`DELETE` μεταβολή κτηρίων/διαμερισμάτων (`properties.js`) και μετά από κανονική εισαγωγή Excel (`import_excel.js` όταν `!dryRun`).
- **Επαλήθευση:** Έλεγχος `#/akinita` και `#/excel` (μεταβολή περιουσιακών στοιχείων / εισαγωγή ενημερώνει ακαριαία τα header KPIs).

### - [ ] Βήμα 11: Τελικό Full Test Suite, Benchmark Μετρήσεις & Ενημέρωση `ARCHITECTURE.md` `[Effort: Low]`
- **Αρχεία:** `ARCHITECTURE.md` (και επαλήθευση όλης της σουίτας `tests/`)
- **Τι θα γίνει:**
  - Εκτέλεση ολόκληρης της σουίτας δοκιμών (`python3.10.exe -m pytest -v`) για επιβεβαίωση 100% pass και διατήρησης ακρίβειας `Decimal`.
  - Read-only benchmark μέτρηση με `TestClient` + SQLAlchemy query counter σε `/api/dashboard`, `/api/utilities/sheet`, `/api/expenses/unsettled`, `/api/shared-supply-bills` και σύγκριση με το baseline (`8,451` / `3,955` / `727` / `426` queries).
  - Ενημέρωση της περιγραφής του `api.js` (και των μετρητών γραμμών αν χρειάζεται) στο `ARCHITECTURE.md`.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

### - [ ] Βήμα 12: Αφαίρεση νεκρής `_oil_setting_balance_for_period` & Διάσπαση `settlement.py` (< 500 γραμμές) `[Effort: Medium]`
- **Αρχεία:** `app/calculator/settlement.py`, `app/calculator/settlement_allocations.py` (νέο), `app/calculator/settlement_ledger.py` (νέο), `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Έλεγχος με αναζήτηση σε όλο το repo (`app/`, `tests/`) ότι η `_oil_setting_balance_for_period` δεν χρησιμοποιείται πουθενά, και διαγραφή της.
  - Διάσπαση του `app/calculator/settlement.py` (~1.000 γραμμές) σε δύο εστιασμένα modules (< 500 γραμμές το καθένα):
    - `app/calculator/settlement_allocations.py`: υπολογισμός χρεώσεων κτηρίου, επίλυση lease πληρωμής, FIFO/Pin/Advance allocations και lock/unlock αποδείξεων (`recalculate_apartment_allocations`, `lock_payment_allocations`, `unlock_payment_allocations`).
    - `app/calculator/settlement_ledger.py`: καρτέλα ενοίκου (`get_tenant_ledger_summary`), τελικό υπόλοιπο (`get_lease_final_balance`), ανεξόφλητες δαπάνες & οφειλές αποχωρησάντων (`get_unsettled_expenses`, `preload_oil_maps`).
  - Διατήρηση του `app/calculator/settlement.py` ως λεπτού facade που κάνει re-export όλα τα public/helper σύμβολα ώστε να παραμείνουν 100% συμβατά όλα τα υπάρχοντα imports (`app/calculator/__init__.py`, routers και `tests/test_settlement.py`).
  - Ενημέρωση του δέντρου αρχείων στο `ARCHITECTURE.md`.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο).
- **Επόμενο βήμα:** Βήμα 1 (`app/calculator/common.py`, `app/calculator/supplies.py`, `[Effort: Low]` — In-memory lease resolution & preloaded cache helpers).
