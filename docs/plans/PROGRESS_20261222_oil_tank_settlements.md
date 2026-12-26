# PROGRESS.md — Διακανονισμός Πετρελαίου Move-In/Move-Out, Επιμερισμός Δαπανών & Αποθεματικό

> **Επιλεγμένη Αρχιτεκτονική:** Επιλογή Β (διαχωρισμός φυσικής μέτρησης `oil_tank_balances` από οικονομικό διακανονισμό `oil_tank_settlements`) με `oil_purchase_allocations` (ιστορικό ποσοστό αγοράς), `expense_allocations` ανά `lease_payer_id` (για συγκάτοικους & απομόνωση από επόμενο ένοικο) και `reserve_fund_entries` για ισολογισμό Αποθεματικού.
> Η αποτίμηση υπολοίπου δεξαμενής τρέχει από την τελευταία αγορά `N` προς `N-1, ...` ανά στρώμα (αγνοώντας απλήρωτα χρέη), το Move-Out συμψηφίζεται εντός `BUILDING_SILO` ανά `lease_payer_id` με συζευγμένες εγγραφές `-επιστροφή / +συμψηφισμός` στο Αποθεματικό, και η απλή «Επεξεργασία» συγχρονίζει Καρτέλα Ενοίκου, Δαπάνες και Αποθεματικό με προαιρετική «Χειροκίνητη προσαρμογή» + σαφή προειδοποίηση.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest -v ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (19 Ατομικά Βήματα)

### - [ ] Βήμα 1: Σχήμα Βάσης & Alembic Migration `0015` `[Δυσκολία: High] | Αιτιολόγηση επιλογής: Νέοι πίνακες, composite FKs και CHECK constraints με render_as_batch=True`
- **Αρχεία:** `app/db/models/building.py`, `app/db/models/ledger.py`, `alembic/versions/0015_oil_tank_settlements.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Πρόσθεσε ORM μοντέλα `OilPurchaseAllocation`, `OilTankSettlement`, `OilTankSettlementPayer`, `ReserveFundEntry` (`app/db/models/building.py`) και `ExpenseAllocation` (`app/db/models/ledger.py`).
  - Επέκτεινε `ExpenseBill` (`lease_id`, `entry_direction` `'charge'|'refund'`, `origin_type` `'manual'|'oil_purchase'|'oil_move_in'|'oil_move_out'`, `manual_override`) και `PaymentAllocation` (`expense_allocation_id` με updated `single_allocation_target` / `ON DELETE RESTRICT`).
  - Δημιούργησε Alembic `0015_oil_tank_settlements.py` (`render_as_batch=True`) και έλεγξε upgrade/downgrade και metadata parity.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_db_agnostic_and_alembic.py -v`

### - [ ] Βήμα 2: Domain Records για Επιμερισμούς, Διακανονισμούς & Αποθεματικό `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Αμετάβλητες δομές domain χωρίς εξωτερικές εξαρτήσεις`
- **Αρχεία:** `app/domain/building.py`, `app/domain/ledger.py`, `tests/test_domain_types.py`
- **Τι θα γίνει:**
  - Πρόσθεσε frozen/slotted domain records `OilPurchaseAllocationRecord`, `OilTankSettlementRecord`, `OilTankSettlementPayerRecord`, `ReserveFundEntryRecord`, `ExpenseAllocationRecord` (με `Decimal` πεδία & UTC timestamps).
  - Επέκτεινε `ExpenseBillRecord` και `PaymentAllocationRecord` με τα νέα πεδία (`lease_id`, `entry_direction`, `origin_type`, `manual_override`, `expense_allocation_id`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_domain_types.py -v`

### - [ ] Βήμα 3: Building Repository Port, Mappers & Adapter για Πετρέλαιο & Αποθεματικό `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Scoped CRUD και batch queries αποθετηρίου`
- **Αρχεία:** `app/repositories/interfaces.py`, `app/repositories/_building_mappers.py`, `app/repositories/building_repo.py`, `tests/test_building_repo.py`
- **Τι θα γίνει:**
  - Επέκτεινε `BuildingRepositoryPort` και `SQLAlchemyBuildingRepository` με organization-scoped μεθόδους για `oil_purchase_allocations`, `oil_tank_settlements` (+ `oil_tank_settlement_payers`) και `reserve_fund_entries`.
  - Διασφάλισε κλείδωμα/απομόνωση οργανισμού και batch ανάγνωση χωρίς N+1.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_building_repo.py -v`

### - [ ] Βήμα 4: Ledger Repository Port, Mappers & Adapter για `expense_allocations` `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Ενημέρωση mappers και scoped CRUD επιμερισμών δαπάνης`
- **Αρχεία:** `app/repositories/interfaces.py`, `app/repositories/_ledger_mappers.py`, `app/repositories/ledger_repo.py`, `tests/test_ledger_repo.py`
- **Τι θα γίνει:**
  - Ενημέρωσε mappers για `ExpenseBillRecord` και `PaymentAllocationRecord` (συν `ExpenseAllocationRecord`).
  - Πρόσθεσε scoped CRUD & batch αναγνώσεις για `expense_allocations` (και `list_allocations_for_target` με `expense_allocation_id`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_ledger_repo.py -v`

### - [ ] Βήμα 5: Καθαρός Engine Αποτίμησης `N -> N-1` ανά Στρώμα & Συμψηφισμού Πληρωτών `[Δυσκολία: High] | Αιτιολόγηση επιλογής: Πολυπαραγοντικός αλγόριθμος Decimal με στρώματα, fallback Move-In και ανά-πληρωτή offsets`
- **Αρχεία:** `app/engines/inventory_settlement_engine.py`, `app/engines/split_ledger_engine.py`, `tests/test_inventory_and_escrow_engines.py`
- **Τι θα γίνει:**
  - Στην `inventory_settlement_engine.py`, υλοποίησε layer-by-layer Move-Out αποτίμηση `N -> N-1` (`reversed(ordered)`) με ιστορικό ποσοστό συμμετοχής από `oil_purchase_allocations` ανά αγορά (συν fallback στο Move-In `share_pct` για στρώματα πριν την είσοδο, και ρητή απομόνωση από ανεξόφλητα χρέη).
  - Πρόσθεσε επιμερισμό Move-In/Move-Out ανά `lease_payer_id` (συγκάτοικοι via `split_tenant_liability`) και καθαρό υπολογισμό `BUILDING_SILO` Move-Out offsets ανά `lease_payer_id` + συζευγμένων κινήσεων Αποθεματικού (`withdrawal` / `offset_recovery`).
  - Στη `split_ledger_engine.py`, υποστήριξε `expense_allocations` (αποθηκευμένα μερίδια συγκατοίκων & refund direction).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_inventory_and_escrow_engines.py tests/test_split_ledger_engine.py -v`

### - [ ] Βήμα 6: Αγορές Πετρελαίου → `oil_purchase_allocations` & Δαπάνες Ενοίκων `[Δυσκολία: Medium-High] | Αιτιολόγηση επιλογής: Συγχρονισμός αγορών με ιστορικά μερίδια, ExpenseBill και guards πληρωμών`
- **Αρχεία:** `app/services/oil_service.py`, `app/services/_oil_helpers.py`, `tests/test_oil_and_lease_services.py`
- **Τι θα γίνει:**
  - Στο `OilService.create_oil_purchase` / `update_oil_purchase` / `delete_oil_purchase`, αποθήκευσε `oil_purchase_allocations` βάσει του ενεργού προφίλ θέρμανσης (ή custom weights) εκείνης της στιγμής και δημιούργησε/συγχρόνισε αντίστοιχα `ExpenseBill` (`origin_type='oil_purchase'`, `lease_id` όπου υπάρχει ένοικος, ή `owner` για κλειστό) + `expense_allocations` ανά `lease_payer_id`.
  - Πρόσθεσε guard διαγραφής/μείωσης ποσού όταν υπάρχουν ήδη επαληθευμένες πληρωμές στα συνδεδεμένα `expense_allocations`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_oil_and_lease_services.py -v`

### - [ ] Βήμα 7: Υπηρεσία Διακανονισμών Πετρελαίου Move-In / Move-Out & Αποθεματικού `[Δυσκολία: High] | Αιτιολόγηση επιλογής: Single source of truth συναλλαγές, fingerprints, coupled reserve entries και manual override`
- **Αρχεία:** `app/services/oil_settlement_service.py`, `app/services/__init__.py`, `tests/test_oil_and_lease_services.py`
- **Τι θα γίνει:**
  - Δημιούργησε `OilSettlementService` με read-only preview + confirmed commit για **Move-In** (`oil_tank_balance` + `oil_tank_settlement` + `ExpenseBill(origin_type='oil_move_in')` + `expense_allocations`) και **Move-Out** (`oil_tank_balance` + `oil_tank_settlement` + `oil_tank_settlement_payers` + `ExpenseBill(entry_direction='refund')` + `ReserveFundEntry(withdrawal)` + ανά-`lease_payer_id` `BUILDING_SILO` offsets με `ReserveFundEntry(offset_recovery)`).
  - Πρόσθεσε κοινή μέθοδο `update_settlement` με προεπιλεγμένο αυτόματο συγχρονισμό των 3 οντοτήτων (χωρίς όρο «αντιλογισμός») και προαιρετικό `manual_override=True` που σπάει τον συγχρονισμό με ρητή επισήμανση, συν CRUD χειροκίνητων κινήσεων Αποθεματικού.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_oil_and_lease_services.py -v`

### - [ ] Βήμα 8: Πληρωμές & Δαπάνες ανά `lease_payer_id` + Είσπραξη Move-In → Αποθεματικό `[Δυσκολία: Medium-High] | Αιτιολόγηση επιλογής: Ακέραιη στόχευση συγκατοίκων και αυτόματη πίστωση Αποθεματικού`
- **Αρχεία:** `app/services/expense_service.py`, `app/services/_payment_allocations.py`, `app/services/payment_service.py`, `tests/test_payment_service.py`
- **Τι θα γίνει:**
  - Στο `ExpenseService`, δημιούργησε/ενημέρωσε `expense_allocations` ανά `lease_payer_id`/`unit_owner_id` (συν `manual_override` warning/guard για συνδεδεμένες δαπάνες πετρελαίου).
  - Στο `_payment_allocations.py` και `PaymentService`, υποστήριξε εξόφληση στοχευμένου `expense_allocation_id` (εφάπαξ/ανά συγκάτοικο) και κατά το verify/unverify/reverse πληρωμής `oil_move_in`, δημιούργησε/αναίρεσε το αντίστοιχο `ReserveFundEntry(contribution)`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_payment_service.py tests/test_expense_service.py -v`

### - [ ] Βήμα 9: Ενοποίηση Λήξης Μίσθωσης (`RentSettlementService`) & 3-Silo RBAC `[Δυσκολία: Medium-High] | Αιτιολόγηση επιλογής: Αυστηρή απομόνωση BUILDING_SILO vs OWNERSHIP_SILO και ανά-πληρωτή υπόλοιπα`
- **Αρχεία:** `app/services/rent_settlement_service.py`, `app/iam/policy_engine.py`, `tests/test_rent_settlement.py`
- **Τι θα γίνει:**
  - Εμπλούτισε το `RentSettlementService` ώστε στο preview/confirm λήξης μίσθωσης να προβάλλονται διακριτά οι ανοιχτές δαπάνες πετρελαίου/Move-In του `lease_id` (ανά `lease_payer_id`) και τυχόν καταγεγραμμένος Move-Out διακανονισμός, χωρίς να αναμειγνύεται το ταμείο Αποθεματικού με τα ενοίκια/εγγύηση ιδιοκτήτη.
  - Έλεγξε ότι `building_admin` χωρίς `OWNERSHIP_SILO` δεν λαμβάνει ποσά ενοικίων/εγγύησης.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_rent_settlement.py tests/test_silo_policy_engine.py -v`

### - [ ] Βήμα 10: API & Schemas Πετρελαίου Move-In/Move-Out & Αποθεματικού `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Strict Pydantic v2 contracts και synchronous def routers`
- **Αρχεία:** `app/schemas/property.py`, `app/routers/buildings.py`, `tests/test_oil_and_tasks_crud.py`
- **Τι θα γίνει:**
  - Πρόσθεσε Pydantic v2 schemas & routes υπό `/api/v2/buildings/{building_uuid}` για: preview/confirm Move-In & Move-Out (συμπεριλαμβανομένων `oil_purchase_allocations` options), update/manual-override διακανονισμού, και λίστα/δημιουργία/διόρθωση κινήσεων Αποθεματικού.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_oil_and_tasks_crud.py -v`

### - [ ] Βήμα 11: API & Schemas Δαπανών ανά Πληρωτή (`expense_allocations`) & Αγορών Πετρελαίου `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Συγχρονισμός DTOs δαπανών και lease_payer επιμερισμών`
- **Αρχεία:** `app/schemas/ledger.py`, `app/routers/expenses.py`, `tests/test_expenses_and_charges_api.py`
- **Τι θα γίνει:**
  - Εξέθεσε `lease_uuid`, `entry_direction`, `origin_type`, `manual_override` και `allocations` (`lease_payer_uuid`, `payer_name`, `share_pct`, `amount_due`, `paid_amount`, `balance_due`) στα schemas/routes δαπανών (`GET`/`POST`/`PATCH /expenses`).
  - Επέτρεψε επιλογή `allocation_profile_uuid` κατά τη δημιουργία/ενημέρωση αγοράς πετρελαίου.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_expenses_and_charges_api.py -v`

### - [ ] Βήμα 12: Presenters για Μισθώσεις, Δαπάνες & Αποθεματικό Κτηρίου `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Κοινή προβολή ποσών σε 3 σημεία UI χωρίς N+1`
- **Αρχεία:** `app/presenters/leases_presenter.py`, `app/presenters/expenses_presenter.py`, `app/presenters/_dashboard_kpis.py`, `tests/test_presenters_expenses_and_charges.py`
- **Τι θα γίνει:**
  - Πρόσθεσε στο `LeasesPresenter` τους διακανονισμούς Move-In/Move-Out και τις ανοιχτές δαπάνες πετρελαίου του μισθωτηρίου ανά `lease_payer_id`.
  - Ενημέρωσε `ExpensesPresenter` (προβολή επιμερισμών συγκατοίκων, `entry_direction`, `manual_override` badge/warning) και `building_presenter.py`/`_dashboard_kpis.py` (ζωντανό ισοζύγιο Αποθεματικού via `calculate_reserve_fund_balance`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_presenters_expenses_and_charges.py tests/test_presenters_building_and_leases.py -v`

### - [ ] Βήμα 13: Presenters Μονάδων & Tenant Portal (Απομόνωση Χρεών ανά Ένοικο) `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Αποτροπή κληρονόμησης χρεών προηγούμενου ενοίκου και προσθήκη Move-In/Move-Out στο Portal`
- **Αρχεία:** `app/presenters/_units_settlements.py`, `app/presenters/portal_tenant.py`, `tests/test_presenters_units.py`
- **Τι θα γίνει:**
  - Φιλτράρισμα `specific_bill` / `oil_purchase` / `oil_move_in` στο `_units_settlements.py` και `portal_tenant.py` αυστηρά βάσει `lease_id` και `lease_payer_id` (με στήριξη `expense_allocations` — νέος ένοικος δεν βλέπει ποτέ χρέη προηγούμενου).
  - Εμφάνιση ενεργού Move-In οφειλής (με οδηγίες πληρωμής) και καταγεγραμμένης Move-Out επιστροφής στο Portal για τον δικαιούχο `lease_payer_id`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_presenters_units.py tests/test_presenters_portal_and_oil.py -v`

### - [ ] Βήμα 14: Frontend API Client & Κοινό Modal Διακανονισμού Πετρελαίου (`<dialog>`) `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Επαναχρησιμοποιήσιμο Vanilla JS dialog με live preview, στρώματα N..N-1 και διατήρηση σελίδας`
- **Αρχεία:** `app/frontend/js/core/_api_buildings_leases.js`, `app/frontend/js/core/api.js`, `app/frontend/js/views/_oil_settlement_dialog.js`
- **Τι θα γίνει:**
  - Πρόσθεσε client helpers για preview/confirm/update Move-In, Move-Out & κινήσεων Αποθεματικού.
  - Δημιούργησε `_oil_settlement_dialog.js` (`<dialog>`, χωρίς `data-guide-id`) με live `cm <-> liters`, αναλυτικά στρώματα `N, N-1, ...` και `oil_purchase_allocations`, επιμερισμό ανά `lease_payer_id`, preview συμψηφισμού, απλή «Επεξεργασία» (αυτόματος συγχρονισμός) + toggle «Χειροκίνητη προσαρμογή» με `alert-warning`. Το dialog ανανεώνει το callback `onSaved` και **δεν αλλάζει hash/σελίδα** στο κλείσιμο.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 15: UI Καρτέλας Ενοίκου (`#leases`) & Dialog Λήξης Μίσθωσης `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Ενσωμάτωση Move-In/Move-Out και ανεξόφλητων δαπανών στην καρτέλα του ενοίκου`
- **Αρχεία:** `app/frontend/js/views/leases.js`, `app/frontend/js/views/_lease_settlement_dialog.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Πρόσθεσε στην καρτέλα μίσθωσης ενότητα «Πετρέλαιο & Δαπάνες Ενοίκου» (κουμπιά υπολογισμού/επεξεργασίας Move-In & Move-Out που ανοίγουν `_oil_settlement_dialog.js`, εμφάνιση μεριδίων ανά συγκάτοικο).
  - Στο `_lease_settlement_dialog.js`, πρόβαλε τις ανοιχτές δαπάνες πετρελαίου/Move-In του ενοίκου και τυχόν Move-Out διακανονισμό.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 16: UI Δαπανών (`#expenses`) & Κτηρίου / Αποθεματικού (`#building`) `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Κοινή εικόνα ποσών, επιμερισμοί συγκατοίκων και διατήρηση ενεργής σελίδας`
- **Αρχεία:** `app/frontend/js/views/expenses.js`, `app/frontend/js/views/_building_oil_tab.js`, `app/frontend/js/views/_building_info_modals.js`
- **Τι θα γίνει:**
  - Στο `expenses.js`, εμφάνισε επιμερισμούς συγκατοίκων (`expense_allocations`), `entry_direction` (χρέωση vs επιστροφή), σήμανση `manual_override` και κουμπί επεξεργασίας που ανοίγει το κοινό `_oil_settlement_dialog.js` για συνδεδεμένες δαπάνες (παραμένοντας στο `#expenses`).
  - Στο `_building_oil_tab.js` / `_building_info_modals.js`, πρόσθεσε ενότητα/πίνακα Αποθεματικού (ισοζύγιο, κινήσεις contribution/withdrawal/offset_recovery, χειροκίνητη εγγραφή με warning, και επεξεργασία μέσω κοινού modal παραμένοντας στο `#building`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 17: Λεξικά `el.json` / `en.json` & Responsive CSS (Table-to-Card) `[Δυσκολία: Low] | Αιτιολόγηση επιλογής: Συγχρονισμένα i18n keys και responsive κάρτες <768px`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `app/frontend/css/workspace.css`, `tests/test_frontend_foundation.py`
- **Τι θα γίνει:**
  - Πρόσθεσε όλα τα νέα EL/EN keys (Move-In/Move-Out, στρώματα `N..N-1`, επιμερισμός συγκατοίκων, συμψηφισμός, χειροκίνητη προσαρμογή, προειδοποίηση αποσυγχρονισμού Αποθεματικού, πίνακας Αποθεματικού) χωρίς hardcoded strings.
  - Πρόσθεσε responsive rules (`data-label`, table-to-card `<768px`, badges `manual_override`) στο `workspace.css`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_foundation.py tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 18: PDF Αποδείξεις/Ειδοποιήσεις (Move-In & Move-Out) `[Δυσκολία: Medium] | Αιτιολόγηση επιλογής: Τροφοδότηση OilTankChargeItem και block επιστροφής/συμψηφισμού`
- **Αρχεία:** `app/_pdf_blocks.py`, `app/routers/_data_io_pdf.py`, `tests/test_pdf_generator.py`
- **Τι θα γίνει:**
  - Τροφοδότησε από τη βάση το `OilTankChargeItem` (με στρώματα `N, N-1, ...`, ποσοστό ενοίκου και κατάσταση εξόφλησης) στις αποδείξεις/ειδοποιήσεις Move-In.
  - Πρόσθεσε αντίστοιχο block Move-Out (αξία δεξαμενής ανά στρώμα, ιστορικά ποσοστά, συμψηφισμός με ανεξόφλητες αγορές και καθαρή επιστροφή από Αποθεματικό).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_pdf_generator.py tests/test_data_io_api.py -v`

### - [ ] Βήμα 19: Excel Round-Trip, Τελικός Έλεγχος & `ARCHITECTURE.md` `[Δυσκολία: Medium-High] | Αιτιολόγηση επιλογής: Ολοκληρωμένη εξαγωγή/εισαγωγή νέων πινάκων και πλήρης σουίτα δοκιμών`
- **Αρχεία:** `app/importer/schema.py`, `app/exporter/_worksheet_writer.py`, `app/importer/_service_ledger_upserts.py`, `tests/test_roundtrip_import_export.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Ενσωμάτωσε `oil_purchase_allocations`, `expense_allocations`, `oil_tank_settlements` και `reserve_fund_entries` στο κανονικό σχήμα Excel EL/EN (χωρίς Helper/Sheet1/Sheet2) και επαλήθευσε καθαρό round-trip import/export.
  - Ενημέρωσε το `ARCHITECTURE.md` με τους νέους πίνακες, `0015`, endpoints και views (< 250 γραμμές), και εκτέλεσε την πλήρη σουίτα με `PYTHONTZPATH`.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο — προηγούμενο πλάνο 88 βημάτων ολοκληρώθηκε και καθαρίστηκε).
- **Επόμενο βήμα:** Βήμα 1 (`app/db/models/building.py`, `app/db/models/ledger.py`, `alembic/versions/0015_oil_tank_settlements.py`, `tests/test_db_agnostic_and_alembic.py`, `[Δυσκολία: High]` — Σχήμα Βάσης & Alembic Migration `0015`).
