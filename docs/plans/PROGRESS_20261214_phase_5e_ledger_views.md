# PROGRESS.md — Κύμα 1 · Φάση 5E (Οθόνες Δαπανών, Κοινοχρήστων, Πληρωμών & Αναφορών)

> **Επιλεγμένη Αρχιτεκτονική (Επιλογή Α — Clean-Slate, 0 Alembic Migrations):**
> - **4 Λεπτοί `def` Routers (`< 450` γρ.):** `expenses.py`, `common_charges.py`, `payments.py`, `reports.py` με 3-Silo RBAC (`SiloPolicyEngine`), 404 Zero Enumeration, `public_uuid` & append-only `IamAuditLog`.
> - **3 Hexagonal Services & 4 Pure Presenters:** `ExpenseService` (CRUD, future/recurring via `generate_recurring_expenses`, 1-to-N Split εντός Silo, Silo-guarded receipt upload/download), `CommonChargesService` (υπολογισμός, έκδοση & `recalculate-adjustment` μεταφορά χρεωστικών/πιστωτικών διαφορών διόρθωσης στον ανοιχτό μήνα χωρίς αλλοίωση πληρωμένων `CommonChargeAssessment`), `PaymentService` (ενοποίηση `_ui_payments.py` + `Idempotency-Key` + `verify`/`reject` για `pending_review` + payment receipt PDF), και Read-Only `ReportsPresenter` (`accountant`, `org_admin`, `building_admin`, `unit_owner` με αυστηρό φιλτράρισμα `BUILDING_SILO` vs `OWNERSHIP_SILO`).
> - **4 Lazy Vanilla ES6+ Views (`< 450` γρ. ανά αρχείο):** `expenses.js`, `common_charges.js`, `payments.js`, `reports.js`, επέκταση `buildingUuid` guard στο `main_shell.js`, `data-guide-id` εκτός `<dialog>`, `parseDecimalInput`, Table-to-Card (`< 768px`), 8s Undo Toast, 1-tap `navigator.share` & συγχρονισμένα `el.json`/`en.json`.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (12 Ατομικά Βήματα)

### - [ ] Βήμα 1: Επέκταση `LedgerRepositoryPort` & Δηλωτικά Schemas (`app/schemas/ledger.py`) `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Δηλωτικά Pydantic v2 schemas (UUID-only) και 1 idempotent repository helper χωρίς αλλαγή DB schema.`
- **Αρχεία:** `app/repositories/interfaces.py`, `app/repositories/ledger_repo.py`, `app/schemas/ledger.py`, `app/schemas/__init__.py`
- **Τι θα γίνει:**
  - Προσθήκη `delete_assessments_for_statement(statement_id: int, *, organization_id: int | None = None) -> int` στο `LedgerRepositoryPort` & `SQLAlchemyLedgerRepository` (για ασφαλή επανυπολογισμό `draft` statement).
  - Δημιουργία `app/schemas/ledger.py` με αυστηρά UUID-only Pydantic v2 schemas: `ExpenseBill{Create,Update,Out}`, `RecurringExpenseGenerateRequest`, `ExpenseSplit{Line,Request,Response}`, `CommonCharge{Calculate,Issue,RecalculateAdjustment}Request`, `RecalculateAdjustment{Line,Response}`, `Payment{Create,Verify,Reject,Out}`, `PaymentAllocationOut`, `ReportSummaryQuery` & re-export στο `app/schemas/__init__.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_ledger_repo.py -v`

### - [ ] Βήμα 2: `ExpenseService` (CRUD, Μελλοντικές/Επαναλαμβανόμενες, 1-to-N Split & Silo-Guarded Παραστατικά) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: 3-Silo RBAC, Decimal 1-to-N Split, file-guard sanitization, path-traversal προστασία & IamAuditLog.`
- **Αρχεία:** `app/services/expense_service.py`, `app/services/_expense_files.py`, `app/services/__init__.py`, `tests/test_expense_service.py`
- **Τι θα γίνει:**
  - Δημιουργία pure hexagonal `ExpenseService` (`< 450` γρ., zero SQLAlchemy/FastAPI): CRUD `ExpenseBill` (`BUILDING_SILO` για κοινόχρηστα & `OWNERSHIP_SILO` για `specific_bill` διαμερίσματος, επικύρωση μέσω `validate_expense_bill` για `bill_date=None` & `reminder_start_date`, `provider_paid_date`, προφίλ κατανομής).
  - Υποστήριξη batch δημιουργίας επαναλαμβανόμενων δαπανών μέσω `recurring_template_from_bill` & `generate_recurring_expenses` (μελλοντικές εγγραφές με `bill_date=None`).
  - Υποστήριξη χειροκίνητου 1-to-N Split υφιστάμενης δαπάνης αυστηρά εντός του ίδιου Silo (`Decimal` άθροισμα == αρχικό ποσό) + append-only `IamAuditLog`.
  - Δημιουργία `_expense_files.py`: Silo-guarded upload (`inspect_and_guard_file`: magic bytes PDF/JPEG/PNG, `<= 5 MB`, EXIF/PDF sanitization -> `uploads/receipts/`) & ασφαλής ανάγνωση/λήψη με `resolve_under` path-traversal guard.
  - Unit, 3-Silo, file-security & AST purity tests στο `tests/test_expense_service.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_expense_service.py -v`

### - [ ] Βήμα 3: `CommonChargesService` (Υπολογισμός, Έκδοση & `recalculate-adjustment` Μεταφορά Διαφοράς) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Decimal λογιστική εκκαθάριση, προστασία πληρωμένων χρεώσεων & αυτόματη μεταφορά χρεωστικής/πιστωτικής διαφοράς στον ανοιχτό μήνα.`
- **Αρχεία:** `app/services/common_charges_service.py`, `app/services/__init__.py`, `tests/test_common_charges_service.py`
- **Τι θα γίνει:**
  - Δημιουργία pure hexagonal `CommonChargesService` (`< 450` γρ., zero SQLAlchemy/FastAPI):
    - `calculate_statement(actor, building_uuid, year, month)`: συμπεριλαμβάνει όλες τις ενεργές δαπάνες περιόδου (`include_in_monthly_sheet=True`, incl. recurring/μελλοντικές της περιόδου), υπολογίζει `build_monthly_actual_statement` + `build_period_assessments`, δημιουργεί/ενημερώνει `draft` statement & assessments (επιστρέφει HTTP 409 αν ο μήνας είναι ήδη εκδομένος/πληρωμένος).
    - `issue_statement(actor, statement_uuid)`: μετάβαση `draft -> issued` (`issued_at`, `IamAuditLog`).
    - `recalculate_adjustment(actor, building_uuid, source_year, source_month, target_year, target_month)`: για ήδη εκδοθέντα/πληρωμένο μήνα **δεν** αλλοιώνει τα υπάρχοντα `CommonChargeAssessment`· υπολογίζει `delta = new_amount - old_assessed_amount` ανά υπόχρεο (`apartment` + `payer_responsibility`/`payer`) και μεταφέρει αυτόματα στον τρέχοντα ανοιχτό μήνα `(target_year, target_month)`:
      - για `delta > 0`: διακριτή χρεωστική γραμμή (`ExpenseBill` με `apartment_id`, `category="adjustment_debit"`, `payer_responsibility`, `include_in_monthly_sheet=True`, `amount_base=delta`),
      - για `delta < 0`: διακριτή πιστωτική γραμμή συμψηφισμού (`Payment` με `payment_method="adjustment_credit"`, `verification_status="verified"`, `amount_base=abs(delta)` + `PaymentAllocation` στον ανοιχτό μήνα),
      - με πλήρη καταγραφή στο `IamAuditLog` (`common_charges_adjustment_transferred`).
  - Unit, 3-Silo, adjustment debit/credit & AST purity tests στο `tests/test_common_charges_service.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_common_charges_service.py -v`

### - [ ] Βήμα 4: Ενοποιημένο `PaymentService` & Καθαρισμός `_ui_payments.py` (Verify/Reject + Idempotency) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Ενοποίηση Quick Payment (Idempotency-Key + 409 guard) με έγκριση/απόρριψη pending_review, reconcile & 3-Silo audit.`
- **Αρχεία:** `app/services/payment_service.py`, `app/services/_payment_allocations.py`, `app/services/__init__.py`, `app/routers/_ui_payments.py`, `tests/test_payment_service.py`
- **Τι θα γίνει:**
  - Μεταφορά της core λογικής καταχώρησης πληρωμής, `Idempotency-Key` replay/409 payload mismatch guard & `reconcile_assessments_and_statements` από `app/routers/_ui_payments.py` & `_ui_payment_allocations.py` στα pure hexagonal `app/services/payment_service.py` & `_payment_allocations.py` (`< 450` γρ. έκαστο).
  - Προσθήκη `verify_payment(actor, payment_uuid)` και `reject_payment(actor, payment_uuid, reason)` για πληρωμές σε `pending_review` (ενημέρωση `verification_status`, επανασυμφωνία assessments/statement, append-only `IamAuditLog`).
  - Καθαρισμός `app/routers/_ui_payments.py` σε λεπτό wrapper πάνω στο `PaymentService` και διαγραφή του πλεονάζοντος `app/routers/_ui_payment_allocations.py` (zero technical debt).
  - Unit, 3-Silo, idempotency, verify/reject & AST purity tests στο `tests/test_payment_service.py` + regression check `tests/test_ui_api.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_payment_service.py tests/test_ui_api.py -v`

### - [ ] Βήμα 5: Presenters (`ExpensesPresenter`, `CommonChargesPresenter`) & `#reports` Nav στο `context.py` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Pure hexagonal Presenters (< 450 γρ.) πάνω σε engines/ports + ενημέρωση nav specs για #reports.`
- **Αρχεία:** `app/presenters/expenses_presenter.py`, `app/presenters/common_charges_presenter.py`, `app/presenters/context.py`, `tests/test_presenters_expenses_and_charges.py`
- **Τι θα γίνει:**
  - `ExpensesPresenter`: Silo-scoped λίστα δαπανών περιόδου/έτους, counts μελλοντικών/ανεξόφλητων παρόχου, `pending_ocr_jobs_count` (από `IngestionRepositoryPort`), επιλογές `allocation_profiles`/`apartments` & `can_write`.
  - `CommonChargesPresenter`: live & persisted `MonthlyActualStatement` + `PeriodAssessments` (30%/70%, Α/Κ, θέρμανση, αποθεματικό, προηγούμενα υπόλοιπα), διάκριση ευθύνης ιδιοκτήτη vs ενοίκου, ενιαία κατάσταση εξόφλησης περιόδου (όχι per-bill FIFO), preview διαφορών διόρθωσης για εκδοθέντες μήνες (`adjustment_preview`), αυστηρά Read-Only (`can_write=False`) για `unit_owner`/`co_owner`/`accountant`/`emergency_delegate`, PDF URLs (`utilities_table_pdf_url`, per-lease `notice_pdf_url`).
  - Ενημέρωση `app/presenters/context.py`: προσθήκη Read-Only `#reports` σε `_ADMIN_NAV_SPECS` (`org_admin`, `building_admin` — `BUILDING_SILO`) και `_OWNER_NAV_SPECS` (`unit_owner`, `co_owner` — `OWNERSHIP_SILO`) επιπλέον του `accountant`.
  - Unit, 3-Silo & AST purity tests στο `tests/test_presenters_expenses_and_charges.py` + `tests/test_presenters_context.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_presenters_expenses_and_charges.py tests/test_presenters_context.py -v`

### - [ ] Βήμα 6: Presenters (`PaymentsPresenter`, `ReportsPresenter`) & Re-exports `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Pure hexagonal Presenters με αυστηρή απομόνωση BUILDING_SILO vs OWNERSHIP_SILO (404 Zero Enumeration) και Read-Only αναφορές.`
- **Αρχεία:** `app/presenters/payments_presenter.py`, `app/presenters/reports_presenter.py`, `app/presenters/__init__.py`, `tests/test_presenters_payments_and_reports.py`
- **Τι θα γίνει:**
  - `PaymentsPresenter`: Silo-scoped ιστορικό `Payment` + `PaymentAllocation` (φίλτρο περιόδου & `verification_status`), `pending_review_count`, `can_write`, `can_verify`, per-payment `receipt_pdf_url`, διαθέσιμα διαμερίσματα/υπόχρεοι για καταχώρηση πληρωμής.
  - `ReportsPresenter`: αυστηρά **Read-Only** συγκεντρωτικά περιόδου (`scope="period"`) & έτους (`scope="year"`) για `accountant`, `org_admin`, `building_admin` (`BUILDING_SILO`) και `unit_owner`/`co_owner` (`OWNERSHIP_SILO` — αυστηρό φιλτράρισμα μόνο στα διαμερίσματά τους, 404 Zero Enumeration), δαπάνες ανά κατηγορία, μηνιαία χρέωση/είσπραξη/υπόλοιπο, & ready `export_xlsx_url` (`/api/v2/export/xlsx?...`).
  - Ενημέρωση `app/presenters/__init__.py` + unit, 3-Silo & AST purity tests στο `tests/test_presenters_payments_and_reports.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_presenters_payments_and_reports.py -v`

### - [ ] Βήμα 7: Λεπτοί `def` Routers (`expenses.py`, `common_charges.py`) + Εγγραφή στο `main.py` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Τυπικοί λεπτοί σύγχρονοι def routers με 3-Silo 404 Zero Enumeration, db.commit/rollback & integration tests.`
- **Αρχεία:** `app/routers/expenses.py`, `app/routers/common_charges.py`, `app/routers/__init__.py`, `app/main.py`, `tests/test_expenses_and_charges_api.py`
- **Τι θα γίνει:**
  - `app/routers/expenses.py` (`/api/v2/expenses`): `GET ""`, `POST ""`, `POST "/recurring"`, `PATCH "/{expense_uuid}"`, `DELETE "/{expense_uuid}"`, `POST "/{expense_uuid}/split"`, `POST "/{expense_uuid}/receipt"`, `GET "/{expense_uuid}/receipt"`.
  - `app/routers/common_charges.py` (`/api/v2/common-charges`): `GET ""`, `POST "/calculate"`, `POST "/{statement_uuid}/issue"`, `POST "/recalculate-adjustment"`.
  - Εγγραφή routers σε `app/routers/__init__.py` & `app/main.py` + integration & 3-Silo security tests (401/404, recurring, split, receipt upload/download, calculate/issue/recalculate-adjustment) στο `tests/test_expenses_and_charges_api.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_expenses_and_charges_api.py -v`

### - [ ] Βήμα 8: Λεπτοί `def` Routers (`payments.py`, `reports.py`) + Payment Receipt PDF `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Λεπτοί def routers για πληρωμές/εγκρίσεις, Silo-scoped Απόδειξη PDF ανά πληρωμή και Read-Only reports.`
- **Αρχεία:** `app/routers/payments.py`, `app/routers/reports.py`, `app/routers/_data_io_pdf.py`, `app/routers/__init__.py`, `app/main.py`, `tests/test_payments_and_reports_api.py`
- **Τι θα γίνει:**
  - `app/routers/payments.py` (`/api/v2/payments`): `GET ""`, `POST ""` (`Idempotency-Key`), `POST "/{payment_uuid}/verify"`, `POST "/{payment_uuid}/reject"`, `GET "/{payment_uuid}/pdf/receipt"` (φόρτωση μέσω helper στο `_data_io_pdf.py` + `pdf_generator.render_receipt_pdf` για ενοίκους & ιδιοκτήτες).
  - `app/routers/reports.py` (`/api/v2/reports`): `GET "/summary"` (αυστηρά Read-Only για `accountant`, `org_admin`, `building_admin`, `unit_owner`/`co_owner` με 404 Zero Enumeration).
  - Εγγραφή routers σε `app/routers/__init__.py` & `app/main.py` + integration & 3-Silo tests στο `tests/test_payments_and_reports_api.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_payments_and_reports_api.py -v`

### - [ ] Βήμα 9: Frontend Core Wiring — `main_shell.js` Guard, API Wrappers, CSS & Λεξικά (`el.json` / `en.json`) `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Μηχανικές προσθήκες API wrappers, buildingUuid guard, CSS Table-to-Card styles & συγχρονισμένα i18n keys.`
- **Αρχεία:** `app/frontend/js/main_shell.js`, `app/frontend/js/core/_api_ledger.js`, `app/frontend/js/core/api.js`, `app/frontend/css/workspace.css`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Επέκταση `buildingUuid` guard στο `main_shell.js` για `["dashboard", "units", "leases", "ingestion", "expenses", "common_charges", "payments", "reports"]`.
  - Δημιουργία `app/frontend/js/core/_api_ledger.js` (`< 250` γρ.) με wrappers για `/api/v2/{expenses,common-charges,payments,reports}` (με `Idempotency-Key` & `FormData` receipt upload) και re-export από `api.js` (κρατώντας και τα 2 αρχεία `< 450` γρ.).
  - Συγχρονισμένες ενότητες `expenses`, `common_charges`, `payments`, `reports` σε `el.json` & `en.json` + responsive Table-to-Card / adjustment-banner / status-badge styles στο `workspace.css`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_foundation.py tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 10: Vanilla JS View Δαπανών (`expenses.js` & `_expenses_modals.js`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Lazy ES6+ view (< 450 γρ.) με Table-to-Card, <dialog> CRUD/Recurring/1-to-N Split, receipt upload & σύνδεση OCR.`
- **Αρχεία:** `app/frontend/js/views/expenses.js`, `app/frontend/js/views/_expenses_modals.js`
- **Τι θα γίνει:**
  - `expenses.js`: ανταπόκριση σε `periodChanged`, φίλτρα (όλες/κοινοχρήστων/`specific_bill`/μελλοντικές/ανεξόφλητες παρόχου), Table-to-Card (`< 768px`), badge/CTA προς `#ingestion` (ουρά OCR), upload/λήψη παραστατικού, 1-to-N Split trigger, σταθερά `data-guide-id` **μόνο εκτός `<dialog>`**.
  - `_expenses_modals.js`: native `<dialog>` CRUD modal (`inputmode="decimal"`, `parseDecimalInput`, toggle μελλοντικής `bill_date=None` & `reminder_start_date`, επιλογή επανάληψης `interval_months`/`end_year`/`end_month`), native `<dialog>` 1-to-N Split modal με live `Decimal` άθροισμα (μηδέν `data-guide-id` εντός `<dialog>`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py tests/test_frontend_foundation.py -v`

### - [ ] Βήμα 11: Vanilla JS Views Κοινοχρήστων (`common_charges.js`) & Πληρωμών (`payments.js`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Δύο lazy ES6+ views (< 450 γρ./αρχείο) με Read-Only guards, recalculate-adjustment, Web Share, 8s Undo Toast & pending_review approvals.`
- **Αρχεία:** `app/frontend/js/views/common_charges.js`, `app/frontend/js/views/_common_charges_renderers.js`, `app/frontend/js/views/payments.js`, `app/frontend/js/views/_payments_modals.js`
- **Τι θα γίνει:**
  - `common_charges.js` + `_common_charges_renderers.js`: Πίνακας Κοινοχρήστων περιόδου (30%/70%, `Α`/`Κ`, θέρμανση, αποθεματικό, προηγούμενα υπόλοιπα, ευθύνη ιδιοκτήτη vs ενοίκου, ενιαία κατάσταση εξόφλησης περιόδου), ενέργειες Υπολογισμού, Έκδοσης & **«Υπολογισμός & Μεταφορά Διαφοράς Διόρθωσης»** (απόκρυψη σε Read-Only / `Unit_Owner`), λήψη PDF Πίνακα & Ειδοποιήσεων + 1-tap Web Share (`shareContent`), Table-to-Card (`< 768px`) & `data-guide-id` εκτός `<dialog>`.
  - `payments.js` + `_payments_modals.js`: Ιστορικό `Payment`/`PaymentAllocation` με Table-to-Card & φίλτρο κατάστασης, καταχώρηση πληρωμής ενοικίου/κοινοχρήστων με `inputmode="decimal"`, `parseDecimalInput` & **8s Delayed-Commit Undo Toast**, κουμπιά Έγκρισης/Απόρριψης `pending_review`, λήψη Απόδειξης Είσπραξης PDF & `data-guide-id` εκτός `<dialog>`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py tests/test_frontend_foundation.py -v`

### - [ ] Βήμα 12: Vanilla JS View Αναφορών (`reports.js`), Contract Tests, `ARCHITECTURE.md` & Πλήρης Test Suite `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Απλό Read-Only view με Excel export, ενημέρωση ARCHITECTURE.md & τελική εκτέλεση πλήρους test suite.`
- **Αρχεία:** `app/frontend/js/views/reports.js`, `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - `reports.js`: Αυστηρά Read-Only view (`< 400` γρ.) με εναλλαγή Περιόδου vs Έτους (`periodChanged`), Bento KPIs, Table-to-Card αναλύσεις ανά κατηγορία/μήνα (Silo-scoped για `accountant`, `org_admin`, `building_admin`, `unit_owner`), 1-tap εξαγωγή `.xlsx` μέσω `/api/v2/export/xlsx`, σταθερά `data-guide-id`.
  - Επέκταση `tests/test_frontend_shells_contract.py` για τα νέα views (όριο `<= 450` γρ., zero hardcoded text, zero `data-guide-id` εντός `<dialog>`, `inputmode="decimal"`).
  - Συγχρονισμός `ARCHITECTURE.md` με όλους τους νέους routers, services, presenters, schemas, JS views & tests + εκτέλεση πλήρους test suite.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο — Κύμα 1 · Φάση 5E).
- **Επόμενο βήμα:** Βήμα 1 (`app/repositories/interfaces.py`, `app/repositories/ledger_repo.py`, `app/schemas/ledger.py`, `app/schemas/__init__.py`, `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)]` — Επέκταση `LedgerRepositoryPort` & δηλωτικά UUID-only schemas).
