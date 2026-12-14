# PROGRESS.md — Βελτιστοποίηση Απόδοσης «Πληρωμές Ενοικιαστών» (`#/pliromes`) & Εξάλειψη N+1 στο `GET /api/shared-supplies`

> **Επιλεγμένη Αρχιτεκτονική:** Εμπλουτισμός `bill_title` + eager loading στο `/api/payments` και εξάλειψη N+1 (eager loading + 1 batch `has_bills` query) στο `GET /api/shared-supplies`. Στο frontend (`#/pliromes`), 1-wave αρχικό load (3 κλήσεις: `dashboard`, `shared-supplies`, `payments`), επαναχρήση `dash.apartments` αντί 2× `/api/utilities/sheet`, κατάργηση `/api/banking/payment-sources`, lazy-loading για pins & αποδείξεις με πλήρες cache invalidation σε κάθε mutation, και SPA `AbortController` guards.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (6 Ατομικά Βήματα)

### - [ ] Βήμα 1: Backend — Εμπλουτισμός `bill_title` & eager loading στο `/api/payments` `[Effort: Medium | Model: Gemini 4 Neo (Medium)]`
- **Αρχεία:** `app/schemas.py`, `app/routers/payments_receipts.py`
- **Τι θα γίνει:**
  - Στο `app/schemas.py`: προσθήκη προαιρετικού πεδίου `bill_title: str | None = None` στο `PaymentBillAllocationResponse` (διατήρηση πλήρους συμβατότητας JSON contracts & `Decimal` ακρίβειας).
  - Στο `app/routers/payments_receipts.py`:
    - Ενημέρωση `_load_payment_with_allocs` και `list_payments` (`GET /api/payments`) με `selectinload(TenantPayment.bill_allocations).selectinload(PaymentBillAllocation.bill).selectinload(SharedSupplyBill.shared_supply)` ώστε να μην υπάρχουν N+1 queries.
    - Προσθήκη helper (π.χ. `_attach_bill_titles(payments)` ή `_serialize_payment(payment)`) που υπολογίζει το `bill_title` για κάθε allocation από `(bill.description or "").strip() or (bill.shared_supply.name if bill.shared_supply else None) or f"#{alloc.bill_id}"` με fallback `f"#{alloc.bill_id}"`, καλύπτοντας `GET /api/payments`, `POST /api/payments` και `PUT /api/payments/{payment_id}`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_settlement.py tests/test_calculations_and_api.py -v`

### - [ ] Βήμα 2: Backend — Εξάλειψη N+1 στο `GET /api/shared-supplies` `[Effort: Medium | Model: Gemini 4 Neo (Medium)]`
- **Αρχεία:** `app/routers/shared_supplies.py`
- **Τι θα γίνει:**
  - Στο `_serialize_supply(db, s, *, bills_supply_ids: set[int] | None = None)`: όταν δίνεται `bills_supply_ids`, υπολογισμός `has_bills = s.id in bills_supply_ids` (με διατήρηση του fallback query για `POST`/`PUT`).
  - Στο `list_shared_supplies` (`GET /api/shared-supplies`):
    - Προσθήκη `selectinload` για `SharedSupply.supply_type`, `SharedSupply.meter_type`, `SharedSupply.allocation_profile` → `AllocationProfile.members` → `AllocationProfileApartment.apartment`, και `SharedSupply.members` → `SharedSupplyApartment.apartment`.
    - Αντικατάσταση του per-supply query `has_bills` με 1 batch query (`SELECT DISTINCT shared_supply_id FROM shared_supply_bills WHERE shared_supply_id IS NOT NULL`), μειώνοντας τα SQL queries από ~30 σε `<= 8` με 100% ισοδύναμο JSON αποτέλεσμα (`can_delete`, `members`, `allocation_profile_name`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_unified_supplies_and_profiles.py -v`

### - [ ] Βήμα 3: Frontend — 1-wave αρχικό load, επαναχρήση `dash.apartments` & SPA guards στο `payments.js` `[Effort: Medium | Model: Gemini 4 Neo (Medium)]`
- **Αρχεία:** `app/frontend/js/views/payments.js`
- **Τι θα γίνει:**
  - Μεταφορά του `GET /api/payments?year=...&month=...` στο πρώτο `Promise.all` μαζί με `getDashboardData(p.year, p.month, { signal })` και `api('/api/shared-supplies', { signal })` (1 κύμα αντί 2).
  - Αφαίρεση της περιττής κλήσης `/api/banking/payment-sources` και χρήση `pay.source || 'manual'` από το `/api/payments`.
  - Ενημέρωση `renderAllocBadges(pay)` ώστε να χρησιμοποιεί `alloc.bill_title` (με fallback σε `state.billMap` / `#${alloc.bill_id}`), καταργώντας την ανάγκη φόρτωσης `/api/shared-supply-bills` στο αρχικό render.
  - Αφαίρεση των 2× `GET /api/utilities/sheet` από το αρχικό `loadPayments()`: αρχικοποίηση `state.utilChargeMap` από `dash.apartments` (`previous_balance: a.utilities_previous_balance`, `monthly_charge: a.utilities_monthly_charge`, `next_month_balance: a.utilities_balance`), με helper `ensureUtilChargeMap(forceRefresh = false)` για on-demand φόρτωση/ανανέωση (`state.utilDirty`) στα `#calc-util-init-btn` («Υπολογισμός») και `#init-month-btn` («Αρχικοποίηση μήνα»).
  - Προώθηση `signal = detail?.signal` στα `fetch()` του `payments.js`, έλεγχος `if (signal?.aborted) return;` πριν από κάθε DOM update, και αφαίρεση του ανενεργού `document.addEventListener('periodChanged', ...)` στο τέλος του αρχείου.
- **Επαλήθευση:** Έλεγχος JS syntax & επιβεβαίωση ότι το αρχικό load του `#/pliromes` εκτελεί 1 κύμα (`dashboard`, `shared-supplies`, `payments`) χωρίς περιττές κλήσεις.

### - [ ] Βήμα 4: Frontend — Lazy-loading Pins & Αποδείξεων + Cache Invalidation `[Effort: Medium | Model: Gemini 4 Neo (Medium)]`
- **Αρχεία:** `app/frontend/js/views/payments.js`, `app/frontend/js/views/payments_receipts.js`, `app/frontend/js/views/payments_banking.js`
- **Τι θα γίνει:**
  - **Lazy-loading Pins (`payments.js` & `payments_banking.js`):** Αφαίρεση `/api/expenses/unsettled?include_settled=false` και `/api/shared-supply-bills` από το `loadPayments()`. Υλοποίηση `ensurePinCandidatesLoaded()` (με `state.pinsLoaded` & in-flight deduplication `state.pinsPromise`) που καλείται μόνο όταν:
    - ανοίγει το `<details id="pay-pins-details">` (`toggle`),
    - πατηθεί `#add-pin-row-btn`,
    - γίνει `loadPaymentIntoForm(pay)` σε πληρωμή με υπάρχοντα pins,
    - ανοίξει `.bank-pins-details` ή πατηθεί `.bank-add-pin-btn` στο `payments_banking.js`.
  - **Lazy-loading Αποδείξεων (`payments.js` & `payments_receipts.js`):** Αφαίρεση `receiptsTab.loadReceipts()` από το αρχικό `initPayments()`. Υλοποίηση `ensureReceiptsLoaded()` (`state.receiptsLoaded`) που καλείται μόνο στο `switchTab('rec')` ή στο κλικ `.goto-rec-btn` («Ναι ↗») πριν το `focusReceiptRow`.
  - **On-demand `utilChargeMap` (`payments_receipts.js`):** Κλήση `await ensureUtilChargeMap()` πριν τον υπολογισμό στο `openCreateReceiptDialog`, `#dlg-recalc` και `#rec-edit-recalc`.
  - **Υποχρεωτικό Cache Invalidation:** Εισαγωγή `invalidateDashboardCache` από `../api.js` και δημιουργία helper `invalidatePaymentsCaches({ pins = true, receipts = true, util = true } = {})` (που μηδενίζει `pinsLoaded`/`receiptsLoaded`, θέτει `utilDirty = true`, καλεί `invalidateDashboardCache()` και `window.refreshHeaderKpis?.(true)`). Κλήση του μετά από κάθε:
    - `POST/PUT/DELETE /api/payments` και `#init-month-btn` (`payments.js`),
    - `POST /api/payments/{id}/create-receipt`, `PUT/DELETE /api/receipts/{id}` (`payments_receipts.js`),
    - `confirm` / `unconfirm` στο Open Banking (`payments_banking.js`).
- **Επαλήθευση:** Έλεγχος όλων των mutations & lazy triggers στα 3 JS αρχεία (imports, `ctx` wiring, `AbortSignal` συμβατότητα, μηδέν stale caches).

### - [ ] Βήμα 5: Tests — Unit & Query-Bound Tests (SQLAlchemy `before_cursor_execute`) `[Effort: Medium | Model: Gemini 4 Neo (Medium)]`
- **Αρχεία:** `tests/test_payments_and_supplies_perf.py`
- **Τι θα γίνει:**
  - Δημιουργία test module με SQLAlchemy `before_cursor_execute` query counter που ελέγχει:
    - `GET /api/payments` (+ `POST /api/payments`, `PUT /api/payments/{id}`): σωστή τιμή `bill_title` (`description` → `shared_supply.name` → `#bill_id`) και bounded SQL queries (χωρίς N+1 με αύξηση πληρωμών/allocations).
    - `GET /api/shared-supplies`: bounded SQL queries (`<= 8`) με πολλαπλές παροχές, προφίλ, μέλη & λογαριασμούς και 100% ισοδυναμία αποτελέσματος (`can_delete`, `members`, `allocation_profile_name`, `supply_type_name`, `meter_type_name`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_payments_and_supplies_perf.py -v`

### - [ ] Βήμα 6: Τελική Επαλήθευση (Full Suite) & Ενημέρωση `ARCHITECTURE.md` `[Effort: Low | Model: Gemini 4 Hydrogen]`
- **Αρχεία:** `ARCHITECTURE.md`, `PROGRESS.md`
- **Τι θα γίνει:**
  - Εκτέλεση πλήρους test suite (`python3.10.exe -m pytest -v`).
  - Ενημέρωση `ARCHITECTURE.md` για το νέο `tests/test_payments_and_supplies_perf.py` και τις βελτιστοποιήσεις στα `payments_receipts.py`, `shared_supplies.py`, `payments.js`, `payments_receipts.js`, `payments_banking.js`.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο).
- **Επόμενο βήμα:** Βήμα 1 (`app/schemas.py`, `app/routers/payments_receipts.py`, `[Effort: Medium | Model: Gemini 4 Neo (Medium)]` — Εμπλουτισμός `bill_title` & eager loading στο `/api/payments`).
