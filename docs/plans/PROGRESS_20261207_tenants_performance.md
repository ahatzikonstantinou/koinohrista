# PROGRESS.md — Βελτιστοποίηση Απόδοσης «Ένοικοι & Μισθωτήρια» (`#/enoikiastes`)

> **Επιλεγμένη Αρχιτεκτονική:** Εξάλειψη του τετραγωνικού επανυπολογισμού $O(L \times B)$ στο `GET /api/leases/history` μέσω νέας batch συνάρτησης `get_leases_final_balances(db, leases)` που φορτώνει 1 φορά ανά κτήριο τις κατανομές δαπανών και με 1 batch query τις πληρωμές (διατηρώντας 100% ταυτόσημη ακρίβεια `Decimal`). Στο frontend (`tenants.js`), κατάργηση του σειριακού waterfall και των βαριών `/api/dashboard` + `/api/doorbells` υπέρ ενιαίου παράλληλου `Promise.all` με `/api/buildings` + `/api/apartments` (διορθώνοντας και την εμφάνιση του `owner_name`) και προσθήκη `AbortController` (`signal`) support. Παράλληλα, εξάλειψη των N+1 queries στα `GET /api/buildings`, `GET /api/apartments` και `GET /api/doorbells`.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (5 Ατομικά Βήματα)

### - [ ] Βήμα 1: Batch Υπολογισμός `get_leases_final_balances` στη Μηχανή Εκκαθάρισης `[Effort: Medium | Model: Gemini 4 Hydrogen (Medium)]`
- **Αρχεία:** `app/calculator/settlement_ledger.py`, `app/calculator/settlement.py`, `app/calculator/__init__.py`
- **Τι θα γίνει:**
  - Στο `app/calculator/settlement_ledger.py`: προσθήκη συνάρτησης `get_leases_final_balances(db, leases: list[Lease]) -> dict[int, Decimal]`:
    - Αν το `leases` είναι κενό, επιστρέφει `{}`.
    - Συγκεντρώνει τα μοναδικά `apartment_id` των `leases`, φορτώνει με 1 batch query τα αντίστοιχα `Apartment` (`id`, `building_id`) και συγκεντρώνει τα μοναδικά `building_id`.
    - Για κάθε `building_id` (1 φορά ανά κτήριο): εκτελεί `_load_building_context(db, bld_id)`, `_load_bills(db, [bld_id])` και `_compute_building_bill_charges(db, bld_id, leases_by_apt=leases_by_apt, bills=bills, apt_names=apt_names)`.
    - Φορτώνει με 1 batch query όλα τα `TenantPayment` για τα εμπλεκόμενα `apartment_id` με `.options(selectinload(TenantPayment.bill_allocations))`, ομαδοποιημένα ανά `apartment_id`.
    - Για κάθε `lease`: υπολογίζει in-memory το τελικό υπόλοιπο μέσω `_collect_lease_bills` και `_filter_lease_payments` με ακριβώς την ίδια `Decimal` λογική (`_money(lease.opening_balance)` + χρεώσεις - πληρωμές, και `ZERO if abs(diff) <= CENT else diff`).
    - Διατήρηση της υπάρχουσας `get_lease_final_balance(db, lease_id)` ως ανεξάρτητης single-lease υλοποίησης για συμβατότητα και έλεγχο ισοδυναμίας.
  - Re-export της `get_leases_final_balances` στα `app/calculator/settlement.py` και `app/calculator/__init__.py` (`__all__`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_settlement.py tests/test_leases_and_oil.py -v`

### - [ ] Βήμα 2: Σύνδεση `GET /api/leases/history`, Αφαίρεση N+1 στο `GET /api/doorbells` & Unit Test Ισοδυναμίας `[Effort: Medium | Model: Gemini 4 Hydrogen (Medium)]`
- **Αρχεία:** `app/routers/management.py`, `tests/test_leases_and_oil.py`
- **Τι θα γίνει:**
  - Στο `app/routers/management.py`:
    - Στη `list_lease_history` (`GET /api/leases/history`): εφάπαξ κλήση `balances = get_leases_final_balances(db, leases)` πριν τον βρόχο και ανάθεση `item.final_end_balance = balances.get(lease.id, ZERO)`.
    - Στη `list_doorbells` (`GET /api/doorbells`): αντικατάσταση της κλήσης `get_active_lease(db, apt.id, year, month)` μέσα στο loop με 1 batch preload `leases_by_apt = build_leases_by_apartment(db, [a.id for a in apartments])` και in-memory επίλυση `resolve_active_lease_from_list(leases_by_apt.get(apt.id, ()), year, month)` (από `1 + N` σε `2` queries).
  - Στο `tests/test_leases_and_oil.py`:
    - Προσθήκη test ισοδυναμίας & query-bound (`test_leases_final_balances_batch_equivalence_and_query_bound`): δημιουργία 2 κτηρίων, πολλαπλών διαμερισμάτων, διαδοχικών/ληγμένων και ενεργών μισθωτηρίων, `opening_balance`, δαπανών (`SharedSupplyBill`), πληρωμών (`TenantPayment` / pins) και περίπτωσης υπολοίπου εντός `CENT` (`0.01`). Επιβεβαίωση:
      1. `get_leases_final_balances(db, all_leases)[l.id] == get_lease_final_balance(db, l.id)` για κάθε μισθωτήριο (ακριβής ισότητα `Decimal`) και ταύτιση με το JSON του `GET /api/leases/history`.
      2. Bounded πλήθος SQL queries (μέσω SQLAlchemy `before_cursor_execute` listener) στο `GET /api/leases/history` (`<= 25` queries ανεξάρτητα από το πλήθος μισθωτηρίων) και στο `GET /api/doorbells` (`<= 3` queries).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_leases_and_oil.py -v`

### - [ ] Βήμα 3: Αφαίρεση N+1 Queries στα `GET /api/buildings` και `GET /api/apartments` `[Effort: Low | Model: Gemini Neo]`
- **Αρχεία:** `app/routers/buildings_apartments.py`, `tests/test_calculations_and_api.py`
- **Τι θα γίνει:**
  - Στο `app/routers/buildings_apartments.py`:
    - Προσθήκη batch helpers `_linked_building_ids(db, building_ids)` και `_linked_apartment_ids(db, apartment_ids)` με `SELECT DISTINCT` / `union_all` στους συνδεδεμένους πίνακες (`Apartment`, `SharedSupply`, `SharedSupplyBill`, `OilPurchase`, `MonthlySetting` για κτήρια· `Lease`, `TenantPayment`, `Receipt`, `OilPurchaseAllocation`, `OilPayment`, `OilTankBalance` για διαμερίσματα).
    - Χρήση των batch sets στα `list_buildings` (`GET /api/buildings`) και `list_apartments` (`GET /api/apartments`) ώστε το `can_delete` να υπολογίζεται με `O(1)` set lookup (σταθερό πλήθος queries ανεξαρτήτως αριθμού εγγραφών), διατηρώντας πανομοιότυπο `can_delete` contract.
  - Στο `tests/test_calculations_and_api.py`: προσθήκη test επαλήθευσης του `can_delete` (`True` πριν τη σύνδεση, `False` μετά από προσθήκη διαμερίσματος/μισθωτηρίου) και ελέγχου bounded SQL queries στα `GET /api/buildings` και `GET /api/apartments`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_calculations_and_api.py tests/test_schema_models.py -v`

### - [ ] Βήμα 4: Κατάργηση Waterfall, Ελαφριά Metadata & `AbortController` στο `tenants.js` `[Effort: Medium | Model: Gemini 4 Hydrogen (Medium)]`
- **Αρχεία:** `app/frontend/js/views/tenants.js`
- **Τι θα γίνει:**
  - Ενημέρωση υπογραφής σε `export async function initTenants(root = document.querySelector("#mainContent, main"), { signal } = {})` και αφαίρεση του import `getDashboardData` από `../api.js`.
  - Μεταβίβαση `signal: options.signal ?? signal` στα `fetch()` μέσα στη `request()` (για τα GET φορτώματος), έλεγχος `if (signal?.aborted) return;` μετά τα `await` και σιωπηλός τερματισμός σε `AbortError`.
  - Αντικατάσταση των `/api/dashboard` + `/api/doorbells` με `GET /api/buildings` + `GET /api/apartments`: κατασκευή `apartmentsList` με `{ apartment_id: a.id, apartment_name: a.name, building_id: a.building_id, building_name, owner_name: a.owner_name || "—" }` (διατηρώντας τη σειρά `building_id, sort_order, id` του endpoint και διορθώνοντας την εμφάνιση του `owner_name` στη στήλη Ιδιοκτήτης).
  - Ενιαίο παράλληλο `Promise.all` κατά το αρχικό mount (`/api/buildings`, `/api/apartments`, `/api/leases/current?as_of=...`, `/api/leases/history`) ώστε να εξαλειφθεί το σειριακό waterfall `await loadMetadata(); await refresh();`. Οι μεταγενέστερες κλήσεις `refresh()` μετά από `POST`/`PUT`/`DELETE`/`renew` ανανεώνουν παράλληλα μόνο τα `current` + `history`.
  - Αφαίρεση των ανενεργών `document.addEventListener("periodChanged", ...)` και `root.addEventListener("periodChanged", ...)` (η αλλαγή περιόδου καλύπτεται ήδη κεντρικά από το `window` listener στο `app.js`).
  - Διατήρηση όλων των υπαρχόντων i18n κλειδιών χωρίς hardcoded κείμενα UI.
- **Επαλήθευση:** Έλεγχος φόρτωσης `#/enoikiastes` (παράλληλα requests χωρίς `/api/dashboard` ή `/api/doorbells` από το view, σωστή εμφάνιση `owner_name` και ανανέωση/προσθήκη μισθωτηρίου).

### - [ ] Βήμα 5: Ενημέρωση `ARCHITECTURE.md`, Πλήρης Σουίτα Pytest & Τελικό Benchmark Πριν/Μετά `[Effort: Low | Model: Gemini Neo]`
- **Αρχεία:** `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Ενημέρωση του `ARCHITECTURE.md`:
    - Ενότητα 1 (`app/calculator/settlement_ledger.py`): αναφορά του `get_leases_final_balances`.
    - Ενότητα 3 (`views/tenants.js` ↔ routers): ενημέρωση των endpoints σε `/api/buildings`, `/api/apartments`, `/api/leases/*` (αφαίρεση `/api/doorbells` & `/api/dashboard`).
  - Εκτέλεση πλήρους σουίτας δοκιμών: `python3.10.exe -m pytest -v`.
  - Εκτέλεση read-only benchmark με `TestClient` + SQLAlchemy query counter στα `/api/leases/history`, `/api/leases/current`, `/api/buildings`, `/api/apartments`, `/api/doorbells` και καταγραφή σύγκρισης πριν/μετά έναντι του baseline (`1.292 ms / 383 queries` στο `/api/leases/history`, `36 ms / 13 queries` στο `/api/doorbells`, `28 ms / 13 queries` στο `/api/apartments`).
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο — αρχειοθετημένο αντίγραφο στο `docs/plans/PROGRESS_20261207_tenants_performance.md`).
- **Επόμενο βήμα:** Βήμα 1 (`app/calculator/settlement_ledger.py`, `app/calculator/settlement.py`, `app/calculator/__init__.py`, `[Effort: Medium | Model: Gemini 4 Hydrogen (Medium)]` — Batch υπολογισμός `get_leases_final_balances`).
