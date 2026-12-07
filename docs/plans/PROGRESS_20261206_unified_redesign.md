# PROGRESS.md — Ενιαίο Redesign: Δαπάνες, Εκκαθάριση Πληρωμών, Εγγυήσεις, Δεξαμενή & Προγραμματισμός

> **Επιλεγμένη Αρχιτεκτονική:** Ενιαίο μοντέλο Δαπανών (`SharedSupplyBill` με nullable `shared_supply_id`, 3 modes: `profile` / `apartments` / `owner_only`, `track_settlement`), καταγεγραμμένες αντιστοιχίσεις πληρωμών (`payment_bill_allocations`: `pin` | `fifo` | `advance`, με κλείδωμα `is_locked` κατά την έκδοση απόδειξης), δεσμευμένες προκαταβολές (`reserved_supply_id`), εγγύηση & ανανέωση μισθωτηρίων (`Lease`), εκκαθάριση δεξαμενής πετρελαίου, επαναλαμβανόμενες «στο περίπου» + To-Do εργασίες, και δυναμική Επισκόπηση (Compact/Loose 4 στηλών + Αποθεματικό Κτηρίου). Καθαρό σχήμα χωρίς DB migrations, με πλήρη υποστήριξη Legacy Import & Round-Trip Export/Import.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (12 Ατομικά Βήματα)

### - [ ] Βήμα 1: ORM Models, Καθαρό Schema & Απόσυρση `utility_bills` `[Effort: Medium]`
- **Αρχεία:** `app/models/models.py`, `app/models/__init__.py`, `app/database.py`
- **Τι θα γίνει:**
  - `Building`: προσθήκη `initial_reserve_fund` (`Numeric(10, 2)`, default `0.00`).
  - `Lease`: προσθήκη `opening_balance`, `deposit_amount`, `deposit_deducted_amount`, `deposit_deduction_notes`, `deposit_returned_amount`, `deposit_status` (`'held' | 'transferred' | 'settled'`), `oil_refund_amount`, `oil_refund_date`.
  - `SharedSupplyBill`: προσθήκη `building_id` (NOT NULL), μετατροπή `shared_supply_id` σε nullable (`ON DELETE SET NULL`), προσθήκη `allocation_target` (`'profile' | 'apartments' | 'owner_only'`), `allocation_profile_id` (nullable), `apartment_split_mode` (`'equal' | 'general_shares' | 'heating_shares' | 'custom'`), `owner_apartment_id` (nullable), `include_in_monthly_sheet` (Boolean), `track_settlement` (Boolean), `recurring_rule_id` (nullable).
  - `TenantPayment`: προσθήκη `reserved_supply_id` (`FK → shared_supplies.id ON DELETE SET NULL`, nullable), `settlement_source` (`'payment' | 'deposit_offset' | 'write_off'`, default `'payment'`).
  - Νέοι 5 πίνακες ORM: `PaymentBillAllocation` (`payment_bill_allocations`: `tenant_payment_id`, `bill_id`, `amount`, `allocation_type` [`'pin' | 'fifo' | 'advance'`], `is_locked`, `notes`), `RecurringExpenseRule` (`recurring_expense_rules`), `RecurringExpenseWindow` (`recurring_expense_windows`), `RecurringOccurrenceLog` (`recurring_occurrence_logs`), `MaintenanceTask` (`maintenance_tasks`).
  - Καθαρή απόσυρση `UtilityBill` από το schema και απλοποίηση `init_database()` (χωρίς legacy table migrations για το νέο σχήμα).
- **Επαλήθευση:** `python3.10.exe -c "from app.database import init_database; init_database(); print('Schema OK')"`

### - [ ] Βήμα 2: Pydantic Schemas & Ενημέρωση Building Reserve Fund `[Effort: Low]`
- **Αρχεία:** `app/schemas.py`, `app/routers/buildings_apartments.py`
- **Τι θα γίνει:**
  - Ενημέρωση schemas για `Building` (`initial_reserve_fund`), `Lease` (πεδία εγγύησης, `opening_balance`, `oil_refund_*`, `LeaseRenewRequest`), `SharedSupplyBill` (`building_id`, nullable `shared_supply_id`, `allocation_target`, `allocation_profile_id`, `apartment_split_mode`, `owner_apartment_id`, `include_in_monthly_sheet`, `track_settlement`, `recurring_rule_id`, `target_apartment_ids`), `TenantPayment` (`reserved_supply_id`, `pins: list[PaymentPinInput]`, `settlement_source`).
  - Νέα schemas για `RecurringExpenseRule` (+ `windows`), `RecurringOccurrenceAction`, `MaintenanceTask` (+ `convert-to-expense`), `DepartedDebtSettlementRequest` και `OilDepartureRefundRequest`.
  - Αφαίρεση παλιών `UtilityBill*` schemas (ή διατήρηση μόνο αν απαιτείται μέχρι το Βήμα 7).
  - Ενημέρωση `buildings_apartments.py` ώστε να επιστρέφει και να αποθηκεύει `initial_reserve_fund`.
- **Επαλήθευση:** `python3.10.exe -c "import app.schemas; print('Schemas OK')"`

### - [ ] Βήμα 3: Ενιαίο Backend Δαπανών (3 Modes, `owner_only`, `track_settlement` & Tank Participation) `[Effort: Medium]`
- **Αρχεία:** `app/calculator/supplies.py`, `app/routers/shared_supply_bills.py`, `tests/test_unified_supplies_and_profiles.py`
- **Τι θα γίνει:**
  - Επέκταση `calculate_shared_supply_distribution()` και προσθήκη helper για αυτόνομες δαπάνες (`shared_supply_id=None`) στα 3 modes:
    1. `profile`: κατανομή βάσει επιλεγμένου `AllocationProfile` (`fixed_pct`, `closed_30_70`, `meter_readings`).
    2. `apartments`: κατανομή σε επιλεγμένα 1..N διαμερίσματα (`equal`, `general_shares`, `heating_shares`, `custom`).
    3. `owner_only`: 100% σε `owner_amount` (0% στα κοινόχρηστα, `include_in_monthly_sheet=False`), με προαιρετικό `owner_apartment_id`.
  - Ενημέρωση `shared_supply_bills.py`: προσθήκη `POST /api/shared-supply-bills` (επιτρέπει τόσο σύνδεση με παροχή όσο και αυτόνομη έκτακτη δαπάνη), διατήρηση `POST /api/shared-supplies/{supply_id}/bills`, υποστήριξη φίλτρων (`allocation_target`, `track_settlement`, `owner_only`), και ενημέρωση αποθέματος δεξαμενής όταν καταχωρείται δαπάνη πετρελαίου με `liters`.
  - Ενημέρωση & επέκταση tests στο `tests/test_unified_supplies_and_profiles.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_unified_supplies_and_profiles.py -v`

### - [ ] Βήμα 4: Μηχανή Εκκαθάρισης Πληρωμών (FIFO, Pins, Advances, Receipt Lock & Carryover) `[Effort: Medium]`
- **Αρχεία:** `app/calculator/settlement.py` (νέο), `app/calculator/__init__.py`, `app/calculator/utilities.py`, `tests/test_settlement.py` (νέο)
- **Τι θα γίνει:**
  - Δημιουργία `app/calculator/settlement.py` με `Decimal` λογική:
    - `recalculate_apartment_allocations(db, apartment_id)`: σέβεται όλες τις κλειδωμένες εγγραφές (`is_locked=True`), επανυπολογίζει τις μη κλειδωμένες (`pin` πρώτα → απορρόφηση `reserved_supply_id` ως `'advance'` από δαπάνες της ίδιας παροχής → χρονολογικό `'fifo'` από παλαιότερη οφειλή σε νεότερη, αυστηρά ανά lease scope).
    - `lock_payment_allocations(db, payment_id)` / `unlock_payment_allocations(db, payment_id)` για συγχρονισμό με `Receipt`.
    - `get_unsettled_expenses(db, building_id=None, include_settled=False)`: επιστρέφει όλες τις δαπάνες με `track_settlement=True` (ενεργών ενοίκων) + ξεχωριστή λίστα `departed_debts` (οφειλές ληγμένων μισθωτηρίων) με αναλυτικό ιστορικό πληρωμών ανά ένοικο σε όλες τις περιόδους (`pin`/`fifo`/`advance`).
    - `get_tenant_ledger_summary(db, apartment_id, year, month)`: υπολογίζει ακριβές `previous_balance` (+ χρεωστικό / − πιστωτικό), `monthly_charge`, `paid_amount`, `next_month_balance` και ανάλυση ειδικής παρακολούθησης & προκαταβολών (`reserved_supply_id`).
  - Ενημέρωση `app/calculator/utilities.py`: αφαίρεση `UtilityBill` fallback, ανάγνωση όλων των `SharedSupplyBill` (`include_in_monthly_sheet=True`, με ή χωρίς παροχή) και χρήση `settlement.py` για `previous_balance` & `next_month_balance`.
  - Συγγραφή στοχευμένων unit tests στο `tests/test_settlement.py` (FIFO, Pin, Advance absorption, Receipt lock, Edit/Delete, Lease change).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_settlement.py -v`

### - [ ] Βήμα 5: Backend Routers Πληρωμών, Αποδείξεων (Lock), Open Banking & Ανεξόφλητων `[Effort: Medium]`
- **Αρχεία:** `app/routers/payments_receipts.py`, `app/routers/open_banking.py`, `app/pdf_generator.py`, `tests/test_calculations_and_api.py`
- **Τι θα γίνει:**
  - `payments_receipts.py`:
    - `POST/PUT/DELETE /api/payments`: υποστήριξη `pins` και `reserved_supply_id`, validation (`sum(pins) <= utilities_amount_paid`, απαγόρευση edit/delete αν υπάρχουν `is_locked=True` allocations χωρίς ακύρωση απόδειξης), και αυτόματη κλήση `recalculate_apartment_allocations()`.
    - `POST /api/payments/{id}/create-receipt`: κλειδώνει (`is_locked=True`) τις αντιστοιχίσεις της πληρωμής. `DELETE /api/receipts/{id}`: ξεκλειδώνει (`is_locked=False`) και επανυπολογίζει.
    - Νέα endpoints: `GET /api/expenses/unsettled` (με φίλτρο `building_id`, `include_settled` και ξεχωριστό section `departed_debts`), `POST /api/expenses/departed-debts/settle` (εξόφληση, συμψηφισμός με εγγύηση `deposit_offset`, ή `write_off`).
  - `open_banking.py`: κατά το `confirm` εμβάσματος, κλήση `recalculate_apartment_allocations()` και υποστήριξη προαιρετικών `pins` / `reserved_supply_id`.
  - `pdf_generator.py`: ενημέρωση placeholders (`previous_balance`, ανάλυση ειδικών δαπανών) με βάση το νέο `utilities.py`.
  - Ενημέρωση tests στο `tests/test_calculations_and_api.py` & `tests/test_open_banking.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_calculations_and_api.py tests/test_open_banking.py tests/test_pdf_generator.py -v`

### - [ ] Βήμα 6: Backend Μισθωτηρίων (Εγγύηση, Ανανέωση, Τελικό Υπόλοιπο) & Δεξαμενής Πετρελαίου `[Effort: Medium]`
- **Αρχεία:** `app/routers/management.py`, `app/routers/oil.py`, `tests/test_leases_and_oil.py` (νέο)
- **Τι θα γίνει:**
  - `management.py`:
    - Αποθήκευση/ενημέρωση πεδίων εγγύησης (`deposit_amount`, `deposit_deducted_amount`, `deposit_deduction_notes`, `deposit_returned_amount`, `deposit_status`) και `opening_balance`.
    - Νέο endpoint `POST /api/leases/{lease_id}/renew`: κλείνει το παλιό μισθωτήριο (`end_date`, `deposit_status='transferred'`), δημιουργεί νέο μισθωτήριο στον ίδιο ένοικο μεταφέροντας την εγγύηση (+ τυχόν συμπλήρωμα) και το τρέχον υπόλοιπο κοινοχρήστων/πετρελαίου.
    - Εμπλουτισμός `GET /api/leases/history` με `final_end_balance` (Τελικό Υπόλοιπο Λήξης από `settlement.py`) και κατάσταση εγγύησης.
  - `oil.py`:
    - Υπολογιστής `GET /api/oil/tank-share-preview?building_id=...&apartment_id=...` (υπολογίζει μερίδιο βάσει `heating_shares × remaining_liters × last_price_per_liter`).
    - Endpoint `POST /api/oil/new-tenant-participation`: δημιουργεί αυτόματα Δαπάνη Ειδικής Παρακολούθησης (`track_settlement=True`, `allocation_target='apartments'`) για τη συμμετοχή νέου ενοίκου στο υπόλοιπο δεξαμενής.
    - Endpoint `POST /api/oil/departure-refund`: καταγράφει επιστροφή υπολοίπου δεξαμενής (`oil_refund_amount`, `oil_refund_date`) σε αποχωρήσαντα ένοικο (`Lease`) ώστε να ισοσκελίζεται το ταμείο κτηρίου.
  - Συγγραφή tests στο `tests/test_leases_and_oil.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_leases_and_oil.py -v`

### - [ ] Βήμα 7: Backend Προγραμματισμού (Επαναλαμβανόμενες «Στο Περίπου», To-Do) & Dashboard Redesign API `[Effort: Medium]`
- **Αρχεία:** `app/routers/planning.py` (νέο), `app/main.py`, `app/calculator/dashboard.py`, `app/routers/dashboard_utilities.py`, `tests/test_planning_and_dashboard.py` (νέο)
- **Τι θα γίνει:**
  - Νέος router `app/routers/planning.py` (εγγραφή στο `app/main.py`):
    - CRUD `/api/recurring-rules` (με nested `windows` για `[Από–Έως]` & πακέτα επισκέψεων με ένδειξη `prepaid`/`free`), `GET /api/planning/reminders?year=...&month=...` (ενεργές υπενθυμίσεις εντός παραθύρου που δεν έχουν ολοκληρωθεί/παραλειφθεί, λήγουν αυτόματα μετά το `end_month`), `POST /api/recurring-rules/{id}/action` (`complete` / `skip`), `GET /api/recurring-rules/{id}/copy-template` (1-κλικ αντιγραφή τελευταίας αντίστοιχης δαπάνης).
    - CRUD `/api/maintenance-tasks` + `POST /api/maintenance-tasks/{id}/convert-to-expense`.
  - Ενημέρωση `app/calculator/dashboard.py`:
    - Επιστροφή νέων δομών ανά ένοικο: Ενοίκια, Τακτικά Κοινόχρηστα Μήνα, και δυναμικό γκρουπ `special_tracking` με 4 τιμές (`charged`, `collected`, `balance`, `advances`) + αναλυτική λίστα `items` ανά παρακολουθούμενη δαπάνη/προκαταβολή (για Compact expand & Loose columns).
    - Επιστροφή `unsettled_summary` (λίστα ανεξόφλητων με `title`, `period`, `total_cost`, `tenants_paid_total`, `remaining`, `bill_id`, `year`, `month`).
    - Επιστροφή `reserve_fund` ανά κτήριο (`initial_reserve_fund + utilities_collected - paid_building_expenses - oil_refunds`, εμφανιζόμενο όταν `initial_reserve_fund > 0` ή υπάρχουν κινήσεις).
    - Επιστροφή `active_reminders` & `pending_tasks` του μήνα.
  - Αφαίρεση παλιών `/api/bills` endpoints από `dashboard_utilities.py`.
  - Συγγραφή tests στο `tests/test_planning_and_dashboard.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_planning_and_dashboard.py -v`

### - [ ] Βήμα 8: Frontend `#/paroxes` — Ενιαίες Δαπάνες (3 Modes), Ανεξόφλητες, Αποχωρήσαντες & Προγραμματισμός/To-Do `[Effort: Medium]`
- **Αρχεία:** `app/frontend/js/views/shared_supplies.js`, `app/frontend/js/views/shared_supplies/bills_tab.js`, `app/frontend/js/views/shared_supplies/unsettled_tab.js` (νέο), `app/frontend/js/views/shared_supplies/planning_tab.js` (νέο)
- **Τι θα γίνει:**
  - `shared_supplies.js`: 4 καθαρά sub-tabs (`Δαπάνες Περιόδου`, `Ανεξόφλητες` με badge πλήθους, `Προγραμματισμός & Εργασίες`, `Ρυθμίσεις Παροχών & Δεξαμενή`) + support για navigation με query/state (π.χ. «Μετάβαση στην περίοδο» ή prefill από 1-κλικ αντιγραφή/μετατροπή).
  - `bills_tab.js`: επιλογή «Πάγια Παροχή» vs «Έκτακτη Δαπάνη», 3 κάρτες/modes (`Προφίλ Κατανομής`, `Συγκεκριμένα Διαμερίσματα` [multi-select + Ισόποσα/Χιλιοστά/Ποσά], `Μόνο Ιδιοκτήτης` [προαιρετικό διαμέρισμα]), checkbox `track_settlement` («Παρακολούθηση Εξόφλησης»), φίλτρο `Μόνο Ιδιοκτήτη`.
  - `unsettled_tab.js` (νέο): λίστα Ανεξόφλητων Δαπανών όλων των περιόδων, κουμπί «Μετάβαση στην περίοδο», expandable ανάλυση ανά ένοικο (`Μερίδιο | Πληρωμένο | Υπόλοιπο | Κατάσταση`) με αναλυτικές πληρωμές όλων των περιόδων (`Pin`/`FIFO`/`Προκαταβολή`), ΚΑΙ ξεχωριστή collapsible ενότητα **«Οφειλές Αποχωρησάντων Ενοίκων»** με ενέργειες (Εξόφληση / Συμψηφισμός με Εγγύηση / Διαγραφή-Write-off).
  - `planning_tab.js` (νέο): διαχείριση Επαναλαμβανόμενων Δαπανών (σταθερού κύκλου & παραθύρων `[Από–Έως]` / πακέτων επισκέψεων με 1-κλικ αντιγραφή) + Εκκρεμείς Εργασίες To-Do (με 1-κλικ μετατροπή σε Δαπάνη).
- **Επαλήθευση:** Έλεγχος JS syntax & φόρτωσης modules χωρίς errors (και mobile Table-to-Card διάταξη).

### - [ ] Βήμα 9: Frontend Δεξαμενής Πετρελαίου, Μισθωτηρίων (`#/enoikoi`) & Αποθεματικού (`#/properties`) `[Effort: Medium]`
- **Αρχεία:** `app/frontend/js/views/shared_supplies/oil_tank_tab.js`, `app/frontend/js/views/tenants.js`, `app/frontend/js/views/properties.js`
- **Τι θα γίνει:**
  - `oil_tank_tab.js`: διατήρηση μετρήσεων cm/λίτρων + 2 ενσωματωμένοι υπολογιστές/ενέργειες:
    1. **Συμμετοχή Νέου Ενοίκου σε Υπόλοιπο Δεξαμενής** (αυτόματος υπολογισμός από `heating_shares × remaining_liters × last_price`, 1-κλικ δημιουργία `SharedSupplyBill` με `track_settlement=True` σε «Συγκεκριμένα Διαμερίσματα»).
    2. **Εκκαθάριση / Επιστροφή Υπολοίπου Δεξαμενής σε Αποχωρήσαντα Ένοικο** (αυτόματος υπολογισμός & καταγραφή `oil_refund` στο λήξαν μισθωτήριο).
  - `tenants.js`: πεδία Εγγύησης (ποσό, παρακράτηση, αιτιολογία, επιστροφή, κατάσταση) & `opening_balance`, κουμπί **1-κλικ «Ανανέωση Μίσθωσης»** (μεταφορά εγγύησης + υπολοίπου), και στήλη **«Τελικό Υπόλοιπο Λήξης»** στο Ιστορικό Μισθωτηρίων.
  - `properties.js`: πεδίο «Αρχικό Αποθεματικό Κτηρίου (`initial_reserve_fund`)» στη φόρμα επεξεργασίας κτηρίου.
- **Επαλήθευση:** Έλεγχος JS syntax, API συμβατότητας & responsive καρτών σε mobile.

### - [ ] Βήμα 10: Frontend Επισκόπηση (`#/dashboard`) — Compact/Loose 4-Col Special Tracking, Ανεξόφλητες & Ταμείο `[Effort: Medium]`
- **Αρχεία:** `app/frontend/js/views/dashboard.js`, `app/frontend/css/style.css`
- **Τι θα γίνει:**
  - Αντικατάσταση παλιών στατικών γκρουπ (`ΚΟΙΝΟΧΡΗΣΤΑ | ΚΟΙΝΕΣ ΠΑΡΟΧΕΣ | ΠΕΤΡΕΛΑΙΟ`) με: Ενοίκια, Τακτικά Κοινόχρηστα Μήνα, και δυναμικό γκρουπ **«Δαπάνες Ειδικής Παρακολούθησης»** με **4 στήλες**: `Χρεωμένο | Εισπραγμένο | Υπόλοιπο | Προκαταβολές`.
  - Υλοποίηση **Double-Toggle**:
    - Εικονίδιο **Compact / Loose** στο αριστερό άκρο του header του γκρουπ (αποθηκευμένο σε `localStorage`).
    - Σε **Compact (default)**: toggle `expand/collapse` δίπλα στον τίτλο (για όλες τις γραμμές) + toggle αριστερά στο 1ο κελί κάθε γραμμής (για τη συγκεκριμένη γραμμή) που εμφανίζει λίστα ανά ειδική δαπάνη / προκαταβολή.
    - Σε **Loose**: οριζόντιο άνοιγμα σε ξεχωριστά sub-blocks ανά παρακολουθούμενη δαπάνη + στήλη προκαταβολών.
  - Αναλυτική κάρτα **Ανεξόφλητων Δαπανών** (`Όνομα Δαπάνης | Περίοδος Εγγραφής | Κόστος | Σύνολο Πληρωμών Ενοίκων | Υπόλοιπο` + μετάβαση στην περίοδο).
  - Συμπαγής ένδειξη **Ταμείου / Αποθεματικού Κτηρίου** (εμφανίζεται μόνο όταν `initial_reserve_fund > 0` ή υπάρχουν κινήσεις).
  - Κάρτα **Υπενθυμίσεων & Εκκρεμοτήτων Μήνα** (με 1-κλικ αντιγραφή/ολοκλήρωση/παράλειψη/μετατροπή).
  - Προσθήκη responsive CSS κανόνων στο `style.css` (Compact/Loose, expandable inline rows, mobile cards).
- **Επαλήθευση:** Έλεγχος desktop (>=1024px) & mobile (<768px) layout και CSS/JS χωρίς errors.

### - [ ] Βήμα 11: Frontend `#/pliromes` (Pins, Advances, Lock), `#/pinakas` (Carryover) & Πλήρες i18n (`el.json`, `en.json`) `[Effort: Medium]`
- **Αρχεία:** `app/frontend/js/views/payments.js`, `app/frontend/js/views/payments_banking.js`, `app/frontend/js/views/utilities_table.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - `payments.js` & `payments_banking.js`:
    - Προαιρετική επιλογή **Δεσμευμένης Προκαταβολής Παροχής** (`reserved_supply_id`).
    - Collapsible ενότητα **«Κλείδωμα ποσού σε συγκεκριμένη δαπάνη (Pin)»** με live υπολογισμό (`Κλειδωμένα: X € | Ελεύθερο FIFO: Y €`).
    - Ένδειξη κλειδώματος (🔒) όταν έχει εκδοθεί Απόδειξη (`is_locked=True`) + badges αντιστοιχίσεων (`Pin`/`FIFO`/`Προκαταβολή`) στη λίστα πληρωμών.
  - `utilities_table.js`: καθαρή εμφάνιση στήλης **«Προηγ. Υπόλοιπο»** (+ χρεωστικό σε κόκκινο / − πιστωτικό σε πράσινο), συνυπολογισμός στο «Πληρωτέο Μήνα» & «Νέο Υπόλοιπο», αφαίρεση παλιάς εξάρτησης από `/api/bills`.
  - Πλήρης ενημέρωση και καθαρισμός κλειδιών ταυτόχρονα σε `el.json` και `en.json` (έλεγχος ισοδυναμίας κλειδιών 100%).
- **Επαλήθευση:** Python script ελέγχου ότι `set(el.keys()) == set(en.keys())` και κανένα hardcoded κείμενο στα τροποποιημένα JS views.

### - [ ] Βήμα 12: Legacy Excel Importer, Round-Trip Export/Import, `ARCHITECTURE.md` & Full Test Suite `[Effort: Medium]`
- **Αρχεία:** `app/importer/legacy.py`, `app/routers/export.py`, `app/importer/unified.py`, `tests/test_export.py`, `tests/test_importer.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - `app/importer/legacy.py`: πλήρης εισαγωγή του αρχικού Excel στο νέο σχήμα (δαπάνες σε `SharedSupplyBill` χωρίς `utility_bills`, αγορές πετρελαίου ως `track_settlement=True`, συμμετοχή υπολοίπου δεξαμενής & προκαταβολές πετρελαίου σε `TenantPayment` με `reserved_supply_id` / `pins`, εκκαθάριση FIFO).
  - `app/routers/export.py` & `app/importer/unified.py`: ενημέρωση των φύλλων export/import για 100% round-trip όλων των νέων πινάκων και πεδίων (`initial_reserve_fund`, `Lease` deposits/refunds, `SharedSupplyBill` 3 modes & `track_settlement`, `payment_bill_allocations`, `recurring_expense_rules`/`windows`/`logs`, `maintenance_tasks`) και αφαίρεση του παλιού φύλλου `utility_bills`.
  - Ενημέρωση `tests/test_export.py`, `tests/test_importer.py` και πλήρης συγχρονισμός του `ARCHITECTURE.md`.
  - Εκτέλεση ολόκληρου του test suite (`python3.10.exe -m pytest -v`).
- **Επαλήθευση:** `python3.10.exe -m pytest -v` (100% pass).

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο).
- **Επόμενο βήμα:** Βήμα 1 (`app/models/models.py`, `app/models/__init__.py`, `app/database.py`, `[Effort: Medium]` — ORM Models, καθαρό schema 5 νέων πινάκων, επέκταση `Building`/`Lease`/`SharedSupplyBill`/`TenantPayment` & απόσυρση `utility_bills`).
