# PROGRESS.md — UX & Functional Redesign (8 Ενότητες)

> **Επιλεγμένη Αρχιτεκτονική:**
> 1. **Πλοήγηση & Καθολικό UI:** Αυτόνομη σελίδα `#/ergasies`, `#/paroxes` με 3 tabs & 4 underline sub-tabs, διατήρηση ενεργού tab/sub-tab στο `periodChanged` (URL hash params + `onPeriodChanged` hook), Mobile collapsible cards (`<768px`, 1η κάρτα ανοιχτή αρχικά + `localStorage` persistence), καθαρό `row-highlight` χωρίς κάθετα borders, `.cell-actions` nowrap και `<textarea>` σε όλες τις Σημειώσεις/Περιγραφές.
> 2. **Δαπάνες, Επαναλαμβανόμενες & Εργασίες:** Ορθογώνιο `payer_responsibility` (`tenants`|`owners`) ξεχωριστό από `allocation_target` (`profile`|`apartments`), `SharedSupply.has_consumption_period`, inline δημιουργία Επαναλαμβανόμενης Δαπάνης στη φόρμα Δαπάνης («Παράθυρα Επανάληψης»), `MaintenanceTask.reminder_start_date` και αμφίδρομη σύνδεση εργασίας ↔ δαπάνης με απευθείας μετάβαση (χωρίς popup).
> 3. **Εισπράξεις, Δεξαμενή, Importer & Ενοικιαστές:** Νέος πίνακας `payment_lines` (`rent` FIFO/μήνας, `utilities_fifo` αυστηρά μη-μελλοντικές, `specific_bill` ανεξόφλητες/μελλοντικές) + nullable `payment_bill_allocations.bill_id` για Πιστωτικό Υπόλοιπο (`advance`) με migration παλιών πληρωμών/0€ placeholders & `oil_payments`· 3-καρτο sub-tab Δεξαμενής με `oil_tank_length_cm/width_cm` & ιστορικό % επιστροφής· διόρθωση keyword matching (`καθαρισμ` πριν `ασανσέρ`)· ενοποίηση `#/enoikiastes` 3 tabs (Τρέχουσα Κατάσταση + Υπόλοιπο/Εγγύηση, Μισθωτήρια + φίλτρο, Κουδούνια με πλήρες i18n) και ενιαίος υπολογισμός υπολοίπου με legacy rent guard.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (18 Ατομικά Βήματα)

### - [ ] Βήμα 1: ORM Models, Νέος Πίνακας `payment_lines` & Importer Keyword Fix `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Τροποποίηση δύο αρχείων 500+ γραμμών (models.py, migrations_supplies.py) με κρίσιμους περιορισμούς FK/CheckConstraints.`
- **Αρχεία:** `app/models/models.py`, `app/models/__init__.py`, `app/db/migrations_supplies.py`, `tests/test_schema_models.py`, `tests/test_importer.py`
- **Τι θα γίνει:**
  - `Building`: προσθήκη `oil_tank_length_cm` & `oil_tank_width_cm` (`Numeric(6,2)`, nullable).
  - `SharedSupply`: προσθήκη `has_consumption_period` (`Boolean`, `default=False`, `server_default="0"`).
  - `SharedSupplyBill` & `RecurringExpenseRule`: προσθήκη `payer_responsibility` (`String(20)`, default `"tenants"`, check `IN ('tenants', 'owners')`) και reverse relationship `linked_task` στο `SharedSupplyBill`.
  - `MaintenanceTask`: προσθήκη `reminder_start_date` (`Date`, nullable).
  - `OilTankBalance`: αλλαγή `apartment_id`, `tenant_name`, `percentage`, `charge_amount` σε nullable + προσθήκη `notes` (`Text`, nullable).
  - Νέο ORM model `PaymentLine` (`payment_lines`: `id`, `tenant_payment_id` FK CASCADE, `line_type` IN `('rent', 'utilities_fifo', 'specific_bill')`, `amount` `MONEY_2`, `target_year` nullable, `target_month` nullable, `target_bill_id` nullable FK `shared_supply_bills.id` `SET NULL`, `notes` `String(255)`) + export στο `app/models/__init__.py`.
  - `TenantPayment`: προσθήκη `payment_date` (`Date`, nullable), `total_amount` (`MONEY_2`, default `0.00`), relationship `lines`.
  - `PaymentBillAllocation`: αλλαγή `bill_id` σε nullable (για Πιστωτικό Υπόλοιπο `allocation_type='advance', bill_id=NULL`).
  - Διόρθωση `_match_utility_supply_name` στο `app/db/migrations_supplies.py`: κανονικοποίηση τόνων (NFD strip) και σειρά προτεραιότητας **Καυστήρας** → **Καθαρισμός** (`καθαρισμ`/`καθαρ`/`clean`) → **Ασανσέρ** (`ασανσερ`/`ανελκυστ`/`elevator`) → ΔΕΗ/ΕΥΔΑΠ/Πετρέλαιο/Φ.Α.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_schema_models.py tests/test_importer.py -v`

### - [ ] Βήμα 2: Idempotent SQLite Migrations & Μετάπτωση Υπαρχόντων Δεδομένων `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Κρίσιμα SQLite table-rebuild migrations και μετασχηματισμός υπαρχόντων οικονομικών εγγραφών (payments, oil_payments, owner_only).`
- **Αρχεία:** `app/db/migrations_supplies.py`, `app/db/migrations_core.py`, `app/database.py`, `tests/test_schema_models.py`
- **Τι θα γίνει:**
  - Idempotent προσθήκη νέων στηλών (`buildings.oil_tank_*`, `shared_supplies.has_consumption_period`, `shared_supply_bills/recurring_expense_rules.payer_responsibility`, `maintenance_tasks.reminder_start_date`, `tenant_payments.payment_date/total_amount`).
  - Auto-set `has_consumption_period = 1` σε υπάρχουσες παροχές ΔΕΗ/ΕΥΔΑΠ/Φυσικού Αερίου (`0` στις υπόλοιπες).
  - Migration παλιών `allocation_target='owner_only'` → `payer_responsibility='owners'` (και `allocation_target='apartments'` αν υπάρχει `owner_apartment_id`, αλλιώς `'profile'`).
  - SQLite table rebuilds για `oil_tank_balances` (nullable apt/tenant/pct/charge + `notes`) και `payment_bill_allocations` (nullable `bill_id`).
  - Migration υπαρχόντων `tenant_payments`: διαγραφή κενών `0€` placeholders (χωρίς receipt/bank_tx), συμπλήρωση `payment_date`/`total_amount` και δημιουργία αντίστοιχων `payment_lines` (`rent`, `specific_bill` από pins, `utilities_fifo`).
  - Migration ιστορικών `oil_payments` → `tenant_payments` + `payment_lines(line_type='specific_bill')` συνδεδεμένων με τη δαπάνη πετρελαίου, με idempotent έλεγχο αποφυγής διπλοκαταχώρησης.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_schema_models.py -v`

### - [ ] Βήμα 3: Μηχανή Υπολογισμών — Επιμερισμός Ιδιοκτητών, FIFO Απομόνωση Μελλοντικών & Πιστωτικό Υπόλοιπο `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Αυστηροί Decimal οικονομικοί υπολογισμοί (supplies.py 653 λ. & settlement_allocations.py) με FIFO cutoff και rent ledger.`
- **Αρχεία:** `app/calculator/supplies.py`, `app/calculator/settlement_allocations.py`, `app/calculator/__init__.py`, `tests/test_settlement.py`, `tests/test_unified_supplies_and_profiles.py`
- **Τι θα γίνει:**
  - `supplies.py`: Ορθογώνια λογική `allocation_target` (`profile`|`apartments`) × `payer_responsibility` (`tenants`|`owners`). Όταν `owners`, υπολογίζει κανονικά μερίδια ανά διαμέρισμα (με Προφίλ ή Συγκεκριμένα Διαμερίσματα) αλλά τοποθετεί όλα τα ποσά στο `owner_charge` (`tenant_charge=0`, εκτός Πίνακα Κοινοχρήστων).
  - `settlement_allocations.py`:
    - Υποστήριξη `PaymentLine` (`specific_bill`, `utilities_fifo`, fallback για legacy payments).
    - Αυστηρή απομόνωση Μελλοντικών Δαπανών (`_bill_period(bill) > current_calendar_period`): το FIFO (`utilities_fifo`) δεν αγγίζει ποτέ μελλοντικές δαπάνες· μόνο οι ρητές γραμμές `specific_bill` τροφοδοτούν μελλοντικές δαπάνες.
    - Ρέστα / Υπερπληρωμή: τυχόν αδιάθετο υπόλοιπο `utilities_fifo` αποθηκεύεται ρητά ως `PaymentBillAllocation(bill_id=None, allocation_type='advance', amount=remainder)` ώστε να εμφανίζεται και να συμψηφίζεται αυτόματα τον επόμενο μήνα.
    - Νέος helper `calculate_rent_ledger(db, lease, cutoff_period)` που ταιριάζει `payment_lines(line_type='rent')` σε ρητό `(target_year, target_month)` ή FIFO στο παλαιότερο ανεξόφλητο ενοίκιο, με legacy guard: ληγμένα μισθωτήρια με `0` καταγεγραμμένες πληρωμές ενοικίου δεν χρεώνουν αναδρομικά πλασματικά ενοίκια.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_settlement.py tests/test_unified_supplies_and_profiles.py -v`

### - [ ] Βήμα 4: Μηχανή Υπολογισμών — Ενιαίο Υπόλοιπο Ενοίκου, Καρτέλα Οφειλών, Ανεξόφλητες & Υπενθυμίσεις `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Συγχρονισμός 4 υπολογιστικών modules (Decimal balances, carryover, unsettled scopes, task reminder window).`
- **Αρχεία:** `app/calculator/settlement_ledger.py`, `app/calculator/settlement_unsettled.py`, `app/calculator/utilities.py`, `app/calculator/dashboard.py`, `tests/test_settlement.py`, `tests/test_leases_and_oil.py`
- **Τι θα γίνει:**
  - `settlement_ledger.py`: Ενιαία `compute_lease_balance_breakdown` & batch `get_leases_balance_breakdowns` (`rent_balance`, `expenses_balance`, `credit_balance`, `future_prepayments`, `net_balance = rent_balance + expenses_balance`, με legacy rent guard για παλιά ληγμένα μισθωτήρια) + νέα `get_tenant_statement(db, lease_id, year, month)` (αναλυτικά ανεξόφλητα ενοίκια, ανεξόφλητες δαπάνες, προκαταβολές μελλοντικών, πιστωτικό υπόλοιπο, τελικό υπόλοιπο).
  - `utilities.py`: Διασφάλιση ότι το πιστωτικό υπόλοιπο (`advance`) μεταφέρεται καθαρά ως αρνητικό `previous_balance` αφαιρούμενο από το πληρωτέο του επόμενου μήνα.
  - `settlement_unsettled.py`: Παράμετρος `scope` (`"unsettled" | "future" | "all"`) που διαχωρίζει αυστηρά Ανεξόφλητες από Μελλοντικές δαπάνες.
  - `dashboard.py`: Φιλτράρισμα υπενθυμίσεων `get_pending_tasks` βάσει `reminder_start_date IS NULL OR reminder_start_date <= ref_date` (οι εκπρόθεσμες μένουν ορατές έως την ολοκλήρωση).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_settlement.py tests/test_leases_and_oil.py tests/test_utilities_shared_ctx.py -v`

### - [ ] Βήμα 5: Backend Schemas, Διαστάσεις Δεξαμενής Κτηρίου & Flag Περιόδου Κατανάλωσης Παροχών `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Το schemas.py υπερβαίνει τις 860 γραμμές και ορίζει όλα τα νέα API συμβόλαια του redesign.`
- **Αρχεία:** `app/schemas.py`, `app/routers/buildings_apartments.py`, `app/routers/shared_supplies.py`, `tests/test_unified_supplies_and_profiles.py`
- **Τι θα γίνει:**
  - Προσθήκη/ενημέρωση Pydantic schemas στο `app/schemas.py` για: `Building` (`oil_tank_length_cm`, `oil_tank_width_cm`), `SharedSupply` (`has_consumption_period`), `SharedSupplyBill` (`payer_responsibility`, `maintenance_task_id`, `linked_task`, nested `recurring_rule`), `RecurringExpenseRule` (`payer_responsibility`), `MaintenanceTask` (`reminder_start_date`, `linked_bill`), `OilTankBalance` (nullable apt/tenant/pct/charge + `notes`), `PaymentLineInput/Response`, `TenantPaymentCreate/Update/Response` (`payment_date`, `total_amount`, `lines`, `credit_amount`), `LeaseBalanceBreakdown` & `TenantStatementResponse`.
  - Ενημέρωση CRUD στα `buildings_apartments.py` & `shared_supplies.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_unified_supplies_and_profiles.py tests/test_schema_models.py -v`

### - [ ] Βήμα 6: Backend Routers — Δαπάνες (`payer_responsibility`, Inline Κανόνας, Αμφίδρομη Εργασία) & Προγραμματισμός `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Το shared_supply_bills.py (720 λ.) εκτελεί ατομικές εγγραφές snapshots, recurring rules, task links και recalculation.`
- **Αρχεία:** `app/routers/shared_supply_bills.py`, `app/routers/planning.py`, `tests/test_planning_and_dashboard.py`, `tests/test_unified_supplies_and_profiles.py`
- **Τι θα γίνει:**
  - `shared_supply_bills.py`:
    - Υποστήριξη `payer_responsibility` (`tenants`|`owners`), διατήρηση φίλτρου `owner_only` → `payer_responsibility == 'owners'`, ενεργό `allocation_profile_id` για δαπάνες ιδιοκτητών.
    - Υποστήριξη `maintenance_task_id` στο `POST /api/shared-supply-bills` (ατομική σύνδεση `task.linked_bill_id = bill.id`, `status='completed'`, `completed_at=now()`) + eager-loaded `linked_task` στο `GET`.
    - Υποστήριξη nested `recurring_rule` στο `POST /api/shared-supply-bills` (ατομική δημιουργία `RecurringExpenseRule` με τα ίδια πεδία επιμερισμού/επιβάρυνσης + `RecurringOccurrenceLog(action='complete')`).
    - Αυτόματη κλήση `recalculate_apartment_allocations` σε create/update/delete δαπάνης για τα επηρεαζόμενα διαμερίσματα.
  - `planning.py`: Υποστήριξη `reminder_start_date` στο CRUD εργασιών + επιστροφή `linked_bill` (id, billing_year, billing_month, bill_date, amount) για αμφίδρομη πλοήγηση.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_planning_and_dashboard.py tests/test_unified_supplies_and_profiles.py -v`

### - [ ] Βήμα 7: Backend Routers — Εισπράξεις (`payment_lines`), Καρτέλα Οφειλών, Ανεξόφλητες, Open Banking & PDF `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Τρία routers (<500 λ. έκαστο) με σύνθετο συγχρονισμό ισοσκελισμού, Open Banking confirm/unconfirm και PDF context.`
- **Αρχεία:** `app/routers/payments_receipts.py`, `app/routers/open_banking.py`, `app/routers/templates_pdf.py`, `tests/test_payments_and_supplies_perf.py`, `tests/test_open_banking.py`, `tests/test_pdf_generator.py`
- **Τι θα γίνει:**
  - `payments_receipts.py`:
    - `GET/POST/PUT/DELETE /api/payments` με `payment_date`, `total_amount`, `lines` (έλεγχος ισοσκελισμού `SUM(lines) == total_amount`), `credit_amount` και auto-sync των legacy fields (`rent_amount_paid`/`utilities_amount_paid`).
    - Νέα endpoints: `GET /api/payments/pending-summary` (εκκρεμείς εισπράξεις περιόδου ανά ένοικο), `GET /api/payments/bill-candidates?apartment_id=` (μόνο δαπάνες συμμετοχής ενοίκου με υπόλοιπο `> 0`, χωρισμένες σε `unsettled` & `future`), `GET /api/leases/{lease_id}/statement` (Καρτέλα Οφειλών Ενοίκου).
    - `GET /api/expenses/unsettled`: προσθήκη `scope=unsettled|future|all`.
  - `open_banking.py`: Ενημέρωση `confirm`/`unconfirm` ώστε να δημιουργεί/διαγράφει `PaymentLine` εγγραφές (υποστηρίζοντας και split εμβάσματος).
  - `templates_pdf.py`: Ανάγνωση πληρωμένων ενοικίων, κοινοχρήστων και πιστωτικού υπολοίπου από τις ενημερωμένες δομές (100% συμβατότητα με υπάρχοντα πρότυπα PDF).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_payments_and_supplies_perf.py tests/test_open_banking.py tests/test_pdf_generator.py -v`

### - [ ] Βήμα 8: Backend Routers — Δεξαμενή Πετρελαίου (`oil.py`) & Ενιαία Υπόλοιπα Μισθωτηρίων (`management.py`) `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Το oil.py (564 λ.) απαιτεί προσομοίωση προφίλ με ανοικτό νέο ένοικο και ανάκτηση ιστορικού snapshot αγοράς.`
- **Αρχεία:** `app/routers/oil.py`, `app/routers/management.py`, `tests/test_leases_and_oil.py`
- **Τι θα γίνει:**
  - `oil.py`:
    - `OilTankBalance` CRUD ως καθαρή μέτρηση κτηρίου (Αγορά, Ημ/νία, cm, Λίτρα, auto `remaining_value = liters * price_per_liter`, `notes`).
    - Αναβάθμιση `GET /api/oil/tank-share-preview?tank_balance_id=&apartment_id=&profile_id=`: υπολογισμός ποσοστού βάσει επιλεγμένου Προφίλ Κατανομής θεωρώντας το διαμέρισμα **Ανοικτό (`Α`)** και τα υπόλοιπα όπως είναι καταγεγραμμένα.
    - Νέο `GET /api/oil/departure-refund-preview?tank_balance_id=&lease_id=`: ανάκτηση **ιστορικού** `percentage` από `OilPurchaseAllocation` (fallback `SharedSupplyBillAllocation`) για τη συγκεκριμένη αγορά και υπολογισμός ποσού επιστροφής (`remaining_value * historical_pct / 100`).
    - Ενημέρωση `POST /api/oil/new-tenant-participation` με `tank_balance_id`, `profile_id`, `percentage`, `amount`.
  - `management.py`: Batch προσθήκη `balance_breakdown` (`net_balance`, `rent_balance`, `expenses_balance`, `credit_balance`, `future_prepayments`) τόσο στο `GET /api/leases/current` όσο και στο `GET /api/leases/history` (μηδέν N+1 queries).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_leases_and_oil.py -v`

### - [ ] Βήμα 9: Round-Trip Excel Export & Unified Importer (Νέες Στήλες & Sheet 15 `payment_lines`) `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Τροποποίηση δύο αρχείων 780–855 γραμμών με αυστηρή αντιστοίχιση δεικτών στηλών και backward-compatibility.`
- **Αρχεία:** `app/routers/export.py`, `app/importer/unified.py`, `tests/test_export.py`, `tests/test_importer.py`
- **Τι θα γίνει:**
  - Προσθήκη νέων στηλών (στο τέλος για backward compatibility): Sheet 1 (`oil_tank_length_cm/width_cm`), Sheet 4 (`has_consumption_period`), Sheet 5 (`payer_responsibility`), Sheet 8 (nullable apt/tenant/pct/charge + `notes`), Sheet 9 (`payment_date`, `total_amount`), Sheet 11 (nullable `bill_id` για `advance`), Sheet 14 (`reminder_start_date`).
  - Προσθήκη Sheet 15 «Γραμμές Πληρωμών» (`payment_lines`) με fallback ανακατασκευή όταν εισάγεται παλαιότερο `.xlsx` 14 φύλλων.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_export.py tests/test_importer.py -v`

### - [ ] Βήμα 10: Frontend Shell, Καθολικό CSS, Mobile Collapsible Cards (`localStorage`), Highlight & Tab Persistence `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Κεντρικός router (app.js), style.css (1050 λ.) και καθολικός μηχανισμός collapsible cards με localStorage persistence.`
- **Αρχεία:** `app/frontend/index.html`, `app/frontend/js/app.js`, `app/frontend/css/style.css`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Πλοήγηση (`index.html`, `app.js`): προσθήκη `#/ergasies` στο sidebar & mobile drawer, αφαίρεση `#/koudounia` από το menu (+ redirects `#/koudounia -> #/enoikiastes?tab=doorbells` & `#/paroxes?tab=planning -> #/ergasies`), διόρθωση `<meta name="theme-color" content="#174f59">`.
  - Διατήρηση ενεργού tab/sub-tab στο `periodChanged`: helper `setHashParams` + υποστήριξη `onPeriodChanged` hook στο `app.js` ώστε να μην γίνεται επαναφορά στο 1ο tab.
  - Καθολικό CSS (`style.css`): 2nd-level `.subtabs`/`.subtab` (underline strip), `.cell-actions` (`inline-flex; nowrap`), καθολικό `tr.row-highlight td` (απαλό highlight, αριστερό indicator border στο 1ο κελί, πάνω/κάτω border, **μηδέν** εσωτερικά κάθετα borders) και `.auto-textarea` στυλ.
  - Mobile Collapsible Cards (`<768px`): κεντρικός observer στο `app.js` για σελίδες με `>=2` `.card` — 1η φορά μόνο η 1η κάρτα ανοιχτή και οι υπόλοιπες collapsed (CSS `.card-collapsed` χωρίς DOM reparenting), με αποθήκευση κατάστασης ανά σελίδα/κάρτα στο `localStorage`.
  - Συγχρονισμός νέων i18n κλειδιών σε `el.json` & `en.json`.
- **Επαλήθευση:** Έλεγχος JS/CSS syntax, mobile responsive preview (`<768px` & `>=1024px`) και επιβεβαίωση `localStorage` persistence & `periodChanged`.

### - [ ] Βήμα 11: Frontend `#/paroxes` Shell (3 Tabs, 4 Sub-tabs) & Ρυθμίσεις Παροχών / Κτηρίων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Τρία μεσαία frontend modules (<460 λ.) με καθαρή διάσπαση sub-tabs και CRUD πεδία.`
- **Αρχεία:** `app/frontend/js/views/shared_supplies.js`, `app/frontend/js/views/shared_supplies/setup_tab.js`, `app/frontend/js/views/properties.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - `shared_supplies.js`: 3 κύρια tabs (`daily`, `unsettled`, `setup`), αφαίρεση inline `row-highlight` `<style>`, 4 underline `.subtabs` στο `setup` με σειρά `(1) Παροχές`, `(2) Προφίλ Κατανομής`, `(3) Τύποι Μετρητών`, `(4) Δεξαμενή Πετρελαίου`, εγγραφή `onPeriodChanged` διατηρώντας ενεργό tab & sub-tab.
  - `setup_tab.js`: Διάσπαση render ανά sub-tab (`supplies`, `profiles`, `meter_types`), προσθήκη checkbox `has_consumption_period` στη φόρμα Παροχής, εφαρμογή `.cell-actions` (`inline-flex; nowrap`) στους Τύπους Μετρητών, Προφίλ & Παροχές, `<textarea>` για σημειώσεις προφίλ.
  - `properties.js`: Προσθήκη πεδίων `oil_tank_length_cm` & `oil_tank_width_cm` στη φόρμα Κτηρίου.
  - Συγχρονισμός `el.json` & `en.json`.
- **Επαλήθευση:** Έλεγχος JS syntax και χειροκίνητος έλεγχος sub-tabs, nowrap κουμπιών και αλλαγής μήνα χωρίς reset.

### - [ ] Βήμα 12: Frontend Φόρμα Δαπάνης, `has_consumption_period`, Επιβάρυνση & Inline Επαναλαμβανόμενες (`bills_tab.js`) `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Το bills_tab.js (780 λ.) έχει πολλαπλές αλληλεξαρτώμενες καταστάσεις φόρμας, inline recurring rules και live preview.`
- **Αρχεία:** `app/frontend/js/views/shared_supplies/bills_tab.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - «Έκτακτη Δαπάνη»: απόκρυψη Παροχής, Τύπου (Έναντι/Εκκαθαριστικός) και Από/Έως.
  - Πεδία «Από / Έως»: εμφάνιση αυτόματα ΜΟΝΟ όταν η επιλεγμένη Πάγια Παροχή έχει `has_consumption_period === true`.
  - Ξεχωριστές επιλογές «Τρόπος Επιμερισμού» (`Προφίλ Κατανομής` | `Συγκεκριμένα Διαμερίσματα`) και «Ποιος Επιβαρύνεται» (`Ένοικοι` | `Μόνο Ιδιοκτήτες Διαμερισμάτων`), κρατώντας ενεργό το Προφίλ όταν επιλέγεται `Μόνο Ιδιοκτήτες` και υποστηρίζοντας `Συγκεκριμένα Διαμερίσματα` εκτός πίνακα με `track_settlement=true`.
  - Checkbox «Επαναλαμβανόμενη Δαπάνη» με inline ρυθμίσεις κύκλου (`Κάθε X μήνες` / `Παράθυρα Επανάληψης Από–Έως`) που αξιοποιεί τα ίδια πεδία επιμερισμού & επιβάρυνσης.
  - Prefill από εργασία (`from_task_id`), αμφίδρομο badge `🔧 Εργασία` → `#/ergasies?highlight_task=<id>`, υποστήριξη `highlight_bill` και μετατροπή σημειώσεων σε `<textarea>`.
  - Συγχρονισμός `el.json` & `en.json`.
- **Επαλήθευση:** Έλεγχος JS syntax, live preview σε όλους τους συνδυασμούς επιμερισμού/επιβάρυνσης και mobile layout.

### - [ ] Βήμα 13: Frontend Ανασχεδιασμός Sub-tab «Δεξαμενή Πετρελαίου» (`oil_tank_tab.js`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Μεμονωμένο view (<460 λ.) με σαφή 3-καρτη διάταξη και έτοιμα API endpoints.`
- **Αρχεία:** `app/frontend/js/views/shared_supplies/oil_tank_tab.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Αφαίρεση της κάρτας «Προκαταβολές & Πληρωμές Πετρελαίου».
  - 3 κάρτες: (1) Full-width επάνω «Υπόλοιπο Δεξαμενής» (καθαρή μέτρηση κτηρίου, SVG lock/unlock toggle για αμφίδρομο `cm ↔ Λίτρα = (L×W×cm)/1000` όταν υπάρχουν διαστάσεις κτηρίου, auto Αξία €), (2) Κάτω αριστερά «Συμμετοχή Νέου Ενοίκου» (dropdown Υπολοίπου Δεξαμενής, Διαμέρισμα, Προφίλ με default θέρμανσης/1ο διαθέσιμο + κουμπί υπολογισμού `/api/oil/tank-share-preview`, editable `%` & `€` με placeholder «Υπολογίζεται αυτόματα»), (3) Κάτω δεξιά «Επιστροφή σε Αποχωρήσαντα» (dropdown Υπολοίπου Δεξαμενής + Αποχωρήσας, auto ιστορικό `%` & ποσό μέσω `/api/oil/departure-refund-preview`).
  - Responsive 2-στήλο grid κάτω σε PC (`>=768px`) και πτυσσόμενες κάρτες σε mobile (`<768px`), `<textarea>` για όλες τις σημειώσεις, συγχρονισμός `el.json` & `en.json`.
- **Επαλήθευση:** Έλεγχος JS syntax, αμφίδρομου υπολογισμού `cm ↔ Λίτρα`, preview νέου/αποχωρήσαντα και mobile layout.

### - [ ] Βήμα 14: Frontend Αυτόνομη Σελίδα «Προγραμματισμός & Εργασίες» (`views/planning.js`) & Επισκόπηση (`dashboard.js`) `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Μεταφορά/αναδόμηση planning_tab.js (548 λ.) σε αυτόνομο view και καθαρισμός dashboard.js (837 λ.).`
- **Αρχεία:** `app/frontend/js/views/planning.js` (νέο), διαγραφή `app/frontend/js/views/shared_supplies/planning_tab.js`, `app/frontend/js/views/dashboard.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Νέο `views/planning.js` (`#/ergasies`) με `onPeriodChanged`: (1) Υπενθυμίσεις περιόδου, (2) Διαχείριση υπαρχόντων Επαναλαμβανόμενων Κανόνων (χωρίς τη φόρμα δημιουργίας, με edit παραθύρων «Παράθυρα Επανάληψης» & 1-κλικ αντιγραφή σε Δαπάνη), (3) Εκκρεμείς Εργασίες με `reminder_start_date` δίπλα στην Προθεσμία, `<textarea>` για Περιγραφή, κουμπί «Μετατροπή σε Δαπάνη» με απευθείας μετάβαση στο `#/paroxes?tab=daily` (χωρίς popup), αμφίδρομο badge `🧾 Δαπάνη` + μετάβαση, και `highlight_task` support.
  - `dashboard.js`: Κατάργηση του `<dialog>` popup «Μετατροπή σε Δαπάνη» και αντικατάσταση με απευθείας μετάβαση στο `#/paroxes?tab=daily` προσυμπληρωμένο με `from_task_id`.
  - Συγχρονισμός `el.json` & `en.json`.
- **Επαλήθευση:** Έλεγχος JS syntax, ροής Εργασία ↔ Δαπάνη από Επισκόπηση & Εργασίες και mobile collapsible cards.

### - [ ] Βήμα 15: Frontend Εισπράξεις, Γραμμές Πληρωμής, Καρτέλα Οφειλών & Πιστωτικό (`payments.js`, `payments_receipts.js`) `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Το payments.js (799 λ.) ανασχεδιάζεται πλήρως σε Είσπραξη + δυναμικές γραμμές πληρωμής με έλεγχο ισοσκελισμού.`
- **Αρχεία:** `app/frontend/js/views/payments.js`, `app/frontend/js/views/payments_receipts.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - `payments.js`:
    - Νέα φόρμα Είσπραξης (1 Ημερομηνία, 1 Συνολικό Ποσό €, `<textarea>` Παρατηρήσεις) + δυναμικός builder **Γραμμών Πληρωμής** (`Πληρωμή Ενοικίου` [FIFO ή μήνας], `Πληρωμή Κοινοχρήστων (FIFO)`, `Πληρωμή Συγκεκριμένης Δαπάνης / Προκαταβολή` με dropdown ομαδοποιημένο σε Ανεξόφλητες & Μελλοντικές) + live έλεγχος ισοσκελισμού.
    - Κατάργηση `#init-month-btn` & 0€ placeholder γραμμών· προσθήκη μπάρας «Εκκρεμείς Εισπράξεις Περιόδου» με 1-κλικ prefill ανά ένοικο.
    - Πράσινο badge `-X,XX € (Πιστωτικό)` στη γραμμή Είσπραξης, modal/drawer **Καρτέλα Οφειλών Ενοίκου** (`/api/leases/{id}/statement`), διατήρηση ενεργού tab στο `periodChanged`, prefill από URL (`?prefill_apt=&prefill_bill=&prefill_amount=`), αφαίρεση inline `row-highlight` `<style>`.
  - `payments_receipts.js`: Μετατροπή hardcoded ελληνικών σε `t('...')` και `#dlg-notes` σε `<textarea>`.
  - Συγχρονισμός `el.json` & `en.json`.
- **Επαλήθευση:** Έλεγχος JS syntax, ισοσκελισμού πολλαπλών γραμμών, Καρτέλας Οφειλών και mobile layout.

### - [ ] Βήμα 16: Frontend Ανεξόφλητες (`unsettled_tab.js`), Πίνακας Κοινοχρήστων (`utilities_table.js`) & Open Banking UI `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Τρία στοχευμένα views (<300 λ. έκαστο) με φίλτρα, quick-pay link και πράσινη ένδειξη Πιστωτικού.`
- **Αρχεία:** `app/frontend/js/views/shared_supplies/unsettled_tab.js`, `app/frontend/js/views/utilities_table.js`, `app/frontend/js/views/payments_banking.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - `unsettled_tab.js`: Γρήγορο φίλτρο `[ Ανεξόφλητες | Μελλοντικές | Όλες ]` (`scope=`), κουμπί `+ Είσπραξη / Πληρωμή` δίπλα σε κάθε ένοικο με υπόλοιπο `> 0` (ανοίγει προσυμπληρωμένο `#/pliromes`), `<textarea>` για σημειώσεις στο modal αποχωρησάντων.
  - `utilities_table.js`: Πράσινη ένδειξη `-X,XX € (Πιστωτικό)` στο «Προηγούμενο Υπόλοιπο» (αφαιρούμενο από το πληρωτέο) + διόρθωση `periodChanged` listener (`window` αντί `document`).
  - `payments_banking.js`: Προσαρμογή του confirm payload στο νέο σχήμα `payment_lines`.
  - Συγχρονισμός `el.json` & `en.json`.
- **Επαλήθευση:** Έλεγχος JS syntax, ροής `+ Είσπραξη / Πληρωμή` από Ανεξόφλητες και εμφάνισης Πιστωτικού στον Πίνακα Κοινοχρήστων.

### - [ ] Βήμα 17: Frontend Ενοποίηση «Ενοικιαστές & Κουδούνια» 3 Tabs, Υπόλοιπα & Πλήρες i18n (`tenants.js`, `doorbells.js`) `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Το tenants.js (572 λ.) ενοποιείται με το doorbells.js σε 3 tabs με πλήρη i18n μετάβαση και unified balances.`
- **Αρχεία:** `app/frontend/js/views/tenants.js`, `app/frontend/js/views/doorbells.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Αναδόμηση `#/enoikiastes` σε 3 tabs (`current`, `leases`, `doorbells`) με διατήρηση ενεργού tab στο `periodChanged`:
    1. **Τρέχουσα Κατάσταση:** Στήλη «Υπόλοιπο» (πράσινο `-X,XX € (Πιστωτικό)` / κόκκινο `+X,XX €`, tooltip ανάλυσης Ενοίκια/Δαπάνες/Προκαταβολές + link σε Καρτέλα Οφειλών) & στήλη «Εγγύηση Μίσθωσης» (ποσό & κατάσταση).
    2. **Μισθωτήρια:** Γρήγορο φίλτρο `[ Ενεργά | Ληγμένα | Όλα ]` (προεπιλογή `Ενεργά`), στήλη «Υπόλοιπο / Τελικό Υπόλοιπο Λήξης» συνεπής με το Tab 1, στήλη «Εγγύηση Μίσθωσης», και `<textarea>` σε όλα τα πεδία σημειώσεων/παρακράτησης.
    3. **Κουδούνια:** Ενσωμάτωση `doorbells.js` ως 3ο tab, αντικατάσταση όλων των hardcoded ελληνικών με `t('...')` σε `el.json`/`en.json` και προσθήκη `data-label` για mobile cards.
- **Επαλήθευση:** Έλεγχος JS syntax, φίλτρου μισθωτηρίων, tooltips υπολοίπου, εκτύπωσης/PDF κουδουνιών και αλλαγής γλώσσας EL ↔ EN.

### - [ ] Βήμα 18: Πλήρης Σουίτα Tests, Έλεγχος Ισοδυναμίας `el.json`/`en.json` & Ενημέρωση `ARCHITECTURE.md` `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Μηχανικός έλεγχος πλήρους test suite, καθαρισμός άχρηστων κλειδιών i18n και τελικός συγχρονισμός τεκμηρίωσης.`
- **Αρχεία:** `ARCHITECTURE.md`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json` (+ τυχόν προσαρμογές tests)
- **Τι θα γίνει:**
  - Εκτέλεση ολόκληρης της σουίτας tests (`python3.10.exe -m pytest -v`) και επιβεβαίωση 100% pass.
  - Αυτόματος έλεγχος ισοδυναμίας κλειδιών `el.json` ↔ `en.json` και καθαρισμός τυχόν άχρηστων παλαιών κλειδιών (π.χ. παλιά φόρμα `oil_payments`, `#init-month-btn`, «Παράθυρα Επισκέψεων»).
  - Ενημέρωση `ARCHITECTURE.md` (30 πίνακες με `payment_lines`, νέα σελίδα `#/ergasies` / `views/planning.js`, αφαίρεση `planning_tab.js` & `#/koudounia`, 15-sheet export, νέα endpoints).
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο).
- **Επόμενο βήμα:** Βήμα 1 (`app/models/models.py`, `app/models/__init__.py`, `app/db/migrations_supplies.py`, `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)]` — ORM models, νέος πίνακας `payment_lines` & importer keyword fix).
