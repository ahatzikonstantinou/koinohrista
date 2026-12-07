# ARCHITECTURE.md — Χάρτης Πλοήγησης Κώδικα (Koinohrista)

> Συμπυκνωμένος χάρτης πλοήγησης (< 250 γραμμές). Για επιχειρησιακούς κανόνες και μαθηματικούς τύπους συμβουλευτείτε τα `docs/01_*.md`–`docs/06_Open_Banking.md` (Ενότητα 4). Τα αρχεία **500+ γραμμών** σημειώνονται με **`[500+]`** (αναζήτηση συμβόλων πριν την ανάγνωση).

---

## 1. Πραγματικό Δέντρο Αρχείων

```text
koinohrista/
├── AGENTS.md / README.md / requirements.txt   # Κανόνες AI, οδηγίες εκκίνησης/RPi4 systemd deploy & εξαρτήσεις Python
├── koinohrista.db                             # Βάση SQLite 3 (WAL mode) & logs/ — προεπιλογή στο root ή στο $KOINOHRISTA_DATA_DIR (π.χ. C:\temp\koinohrista εκτός OneDrive)
├── app/
│   ├── __init__.py                            # Package marker (1 λ.)
│   ├── main.py                                # FastAPI app, lifespan, middleware logging, static mount & /api/import/excel (125 λ.)
│   ├── database.py                            # Facade SQLite (WAL/FK/busy_timeout), SessionLocal, get_db, καθαρό init_database() (85 λ.)
│   ├── db/
│   │   ├── __init__.py                        # Package marker migrations (1 λ.)
│   │   ├── migrations_core.py                 # Migrations: document_templates.lang, open_banking & legacy gas→supplies (174 λ.)
│   │   └── migrations_supplies.py      [500+] # Migrations: προφίλ, παροχές, nullable FKs, dummy meters, standard supplies, bills & oil (536 λ.)
│   ├── schemas.py                      [500+] # Pydantic schemas (Building reserve, Lease deposits/renew, oil tank, 3-mode bills, pins, planning/tasks) (868 λ.)
│   ├── calculator/                            # Πακέτο υπολογιστικής μηχανής Decimal (μονόδρομο DAG, facade re-exports)
│   │   ├── __init__.py                        # Facade re-export όλων των public/helper συναρτήσεων & σταθερών (59 λ.)
│   │   ├── common.py                          # Decimal/money helpers, active lease, 30/70 redistribution & mode resolver (126 λ.)
│   │   ├── supplies.py                        # Κατανομή Φ.Α. & ενιαίων δαπανών 3 modes (profile, apartments, owner_only, snapshots) (653 λ.)
│   │   ├── settlement.py                      # Facade re-export εκκαθάρισης πληρωμών, καρτέλας & ανεξόφλητων (47 λ.)
│   │   ├── settlement_allocations.py          # Χρεώσεις κτηρίου, επίλυση lease πληρωμής, FIFO/Pin/Advance & Lock/Unlock (415 λ.)
│   │   ├── settlement_ledger.py               # Καρτέλα ενοίκου (`get_tenant_ledger_summary`), τελικό υπόλοιπο & `preload_oil_maps` (368 λ.)
│   │   ├── settlement_unsettled.py            # Ανεξόφλητες δαπάνες ειδικής παρακολούθησης & οφειλές αποχωρησάντων (307 λ.)
│   │   ├── utilities.py                       # Μηνιαίος πίνακας κοινοχρήστων + `build_shared_context` (request-scoped preloading) & `ledger_preloaded` (~400 λ.)
│   │   └── dashboard.py                       # KPIs, special_tracking, unsettled_summary, reserve_fund & planning reminders/tasks (488 λ.)
│   ├── importer/                              # Πακέτο migration engine .ods/.xlsx/.xls (μονόδρομο DAG, facade re-exports)
│   │   ├── __init__.py                        # Facade import_file() dispatch, main() CLI & re-exports (110 λ.)
│   │   ├── __main__.py                        # CLI entry point για `python -m app.importer` (4 λ.)
│   │   ├── readers.py                         # Readers .xlsx/.xls/.ods, parsers, backup_database & DB helpers (323 λ.)
│   │   ├── unified.py                  [500+] # Ενιαίος round-trip importer 14 φύλλων (3-mode bills, deposits, pins, planning/tasks) (855 λ.)
│   │   └── legacy.py                   [500+] # Legacy workbook importer (SharedSupplyBill χωρίς utility_bills, oil/tank, pins/advances & FIFO) (760 λ.)
│   ├── pdf_generator.py                       # Rendering Jinja2/WeasyPrint για Απόδειξη, Ειδοποίηση, Πίνακα & Κουδούνια (400 λ.)
│   ├── greek_utils.py                         # Ελληνικές προσφωνήσεις, μήνες (ονομ./γεν./αιτ.) & ποσά ολογράφως (184 λ.)
│   ├── i18n_loader.py                         # Φόρτωση locales/*.json, currency settings & ολογράφως μέσω num2words (76 λ.)
│   ├── logging_config.py                      # Structured JSON RotatingFileHandler (logs/app.log) + console logger (44 λ.)
│   ├── seed.py                                # Αρχικό seed κτηρίων (Ευδόξου 26, Ποσειδώνος 65), διαμερισμάτων & προτύπων (125 λ.)
│   ├── models/
│   │   ├── __init__.py                        # Re-export όλων των 29 ORM models (65 λ.)
│   │   └── models.py                   [500+] # Ορισμός όλων των 29 SQLAlchemy ORM πινάκων (758 λ.)
│   ├── routers/
│   │   ├── buildings_apartments.py            # CRUD /api/buildings (+initial_reserve_fund), /api/apartments, /api/locales, /api/settings/currency (176 λ.)
│   │   ├── dashboard_utilities.py             # /api/dashboard, /api/utilities/sheet & PUT /api/utilities/settings (47 λ.)
│   │   ├── payments_receipts.py               # CRUD /api/payments (pins/advances/lock), /api/receipts (lock/unlock) & /api/expenses/{unsettled,departed-debts/settle} (376 λ.)
│   │   ├── oil.py                      [500+] # CRUD αγορών/πληρωμών/δεξαμενής, tank-share-preview, new-tenant-participation & departure-refund (564 λ.)
│   │   ├── management.py                      # Leases (deposits, opening_balance, /renew, history final_end_balance) & doorbells endpoints (316 λ.)
│   │   ├── templates_pdf.py                   # Template designer (/api/templates/*), signature & PDF endpoints (/api/pdf/*) (439 λ.)
│   │   ├── shared_supplies.py                 # CRUD meter-types, allocation-profiles (`closed_owner_pct`) & shared-supplies (434 λ.)
│   │   ├── shared_supply_bills.py      [500+] # CRUD ενιαίων δαπανών (POST /api/shared-supply-bills, 3 modes, φίλτρα, oil sync, snapshots & eager loading/preloaded leases στα GET) (720 λ.)
│   │   ├── planning.py                        # CRUD /api/recurring-rules (+windows/reminders/action/copy-template) & /api/maintenance-tasks (+convert-to-expense) (432 λ.)
│   │   ├── export.py                   [500+] # GET /api/export/excel (14 φύλλα, 100% round-trip νέων πινάκων/πεδίων) & GET /api/export/db (787 λ.)
│   │   ├── open_banking.py                    # Production Enable Banking PSD2, Smart Matcher & transaction lifecycle (377 λ.)
│   │   └── open_banking_mock.py               # Απομονωμένο Dev Mock API (/api/banking/mock/*) όταν ENABLE_MOCK_BANKING=true (68 λ.)
│   └── frontend/
│       ├── index.html                         # App Shell: sticky topbar, period controls, sidebar & mobile bottom nav (56 λ.)
│       ├── assets/signature.png               # Αποθηκευμένη εικόνα υπογραφής για έντυπα PDF (binary)
│       ├── css/style.css               [500+] # Ενιαίο responsive CSS, `.data-table`, dashboard Compact/Loose, expandable rows & mobile cards (1050 λ.)
│       ├── locales/el.json             [500+] # Ελληνικό λεξικό UI & phrases (1077 λ.)
│       ├── locales/en.json             [500+] # Αγγλικό λεξικό UI & phrases (1077 λ.)
│       └── js/
│           ├── app.js                         # Hash router (#/... + query params), APP_BOOT_V, routeGeneration/AbortController guards, header KPIs & lang switcher (~340 λ.)
│           ├── state.js                       # AppState (year, month, localStorage) & custom event periodChanged (38 λ.)
│           ├── api.js                         # HTTP fetch helper `request()` + dashboard cache/deduplication (`getDashboardData`, `invalidateDashboardCache`) (~95 λ.)
│           ├── utils.js                       # Μορφοποίηση νομίσματος, ημερομηνιών, μηνών & escapeHTML (21 λ.)
│           ├── i18n.js                        # Client-side i18n engine, cookie lang & DOM observer (langChanged) (134 λ.)
│           └── views/
│               ├── dashboard.js        [500+] # Επισκόπηση: KPIs, Ταμείο, Compact/Loose 4-col Ειδική Παρακολούθηση, Ανεξόφλητες & Υπενθυμίσεις/To-Do (837 λ.)
│               ├── utilities_table.js         # Πίνακας Κοινοχρήστων (Carryover +/-, επιλογή πετρελαίου & PDF πίνακα, χωρίς /api/bills) (195 λ.)
│               ├── payments.js         [500+] # Πληρωμές Ενοικιαστών (reserved_supply_id, collapsible Pins, 🔒 lock & badges), shell καρτελών & ctx (520 λ.)
│               ├── payments_receipts.js       # Καρτέλα Ιστορικού Αποδείξεων & modal δημιουργίας απόδειξης (157 λ.)
│               ├── payments_banking.js        # Καρτέλα Open Banking (σύνδεση, sync, matching με reserved_supply_id/Pins, 🔒 lock, mock mount) (220 λ.)
│               ├── banking_mock.js            # Dev UI προσομοίωσης εμβασμάτων (dynamic import σε mock mode) (75 λ.)
│               ├── tenants.js          [500+] # Τρέχουσα κατάσταση, εγγυήσεις, 1-κλικ ανανέωση & ιστορικό (+final_end_balance) (572 λ.)
│               ├── doorbells.js               # Ετικέτες κουδουνιών εισόδου (.data-table) & PDF με διαστάσεις mm (208 λ.)
│               ├── shared_supplies.js         # Entry «Δαπάνες & Παροχές» 4 tabs (`initSharedSupplies`, shell, badge, nav/prefill) (454 λ.)
│               ├── shared_supplies/           # Υπο-modules tabs για `#/paroxes` (μονόδρομο DAG, δέχονται `(host, ctx)`)
│               │   ├── bills_tab.js    [500+] # Δαπάνες Περιόδου: Πάγια/Έκτακτη, 3 modes, track_settlement, φίλτρο ιδιοκτήτη & preview (780 λ.)
│               │   ├── unsettled_tab.js       # Ανεξόφλητες Δαπάνες (Pin/FIFO/Advance) & Οφειλές Αποχωρησάντων (296 λ.)
│               │   ├── planning_tab.js [500+] # Υπενθυμίσεις μήνα, Κανόνες Επαναλαμβανόμενων Δαπανών & To-Do Εργασίες (548 λ.)
│               │   ├── oil_tank_tab.js        # Υπο-tab Πετρελαίου: Δεξαμενή, Προκαταβολές, Συμμετοχή Νέου & Επιστροφή Αποχωρήσαντα (459 λ.)
│               │   └── setup_tab.js           # Παραμετροποίηση Προφίλ Κατανομής, Παροχών & Τύπων Μετρητών (`renderSetupTab`) (456 λ.)
│               ├── properties.js              # Διαχείριση κτηρίων (+initial_reserve_fund), διαμερισμάτων (.data-table) & προφίλ κατανομής (264 λ.)
│               ├── templates_editor.js        # HTML editor προτύπων, placeholder chips, live preview & υπογραφή (241 λ.)
│               ├── import_excel.js            # Upload/dry-run Excel & κουμπιά export (.xlsx / .db) (147 λ.)
│               ├── user_guide.js              # Ενσωματωμένη σελίδα οδηγιών χρήσης (96 λ.)
│               └── *.html (8 αρχεία)          # Μικρά HTML κελύφη views (2–8 λ.)
├── templates/pdf/
│   ├── receipt.html / notice.html             # Jinja2 base templates Απόδειξης (50 λ.) & Ειδοποίησης (60 λ.)
│   ├── utilities_table.html / doorbells.html  # Jinja2 templates Πίνακα Κοινοχρήστων (65 λ.) & Κουδουνιών (21 λ.)
├── tests/
│   ├── conftest.py                            # Pytest fixture client με απομονωμένη tmp SQLite & OB migration (25 λ.)
│   ├── test_calculations_and_api.py           # Unit & API tests υπολογισμών 30/70, CRUD, πληρωμών & αποδείξεων (143 λ.)
│   ├── test_unified_supplies_and_profiles.py [500+] # Tests προφίλ (`closed_owner_pct`), 3 modes (profile/apartments/owner_only), oil sync & filters (953 λ.)
│   ├── test_open_banking.py                   # Tests smart matching, confirm/unconfirm/ignore & 409 lock (375 λ.)
│   ├── test_pdf_generator.py                  # Tests prepare_context (supply_charges) & templates χωρίς KOIN-/RENT- (89 λ.)
│   ├── test_export.py                         # Tests ενιαίου round-trip Excel export 14 φύλλων χωρίς KOIN-/RENT- (244 λ.)
│   ├── test_importer.py                       # Tests round-trip import 14 φύλλων & legacy Excel → Προφίλ/Παροχές/Εκκαθάριση FIFO (685 λ.)
│   ├── test_schema_models.py                  # Tests καθαρού σχήματος 29 πινάκων, Pydantic schemas & buildings reserve fund (394 λ.)
│   ├── test_settlement.py                     # Tests μηχανής εκκαθάρισης (FIFO, Pin, Advance, Lock/Unlock, Lease change, Carryover) (387 λ.)
│   ├── test_leases_and_oil.py                 # Tests εγγυήσεων, ανανέωσης μισθωτηρίων, history final_end_balance & δεξαμενής πετρελαίου (333 λ.)
│   ├── test_planning_and_dashboard.py         # Tests recurring rules/windows/reminders/copy-template, maintenance tasks & dashboard redesign (433 λ.)
│   └── test_utilities_shared_ctx.py           # Tests `build_shared_context`/`shared_ctx` ισοδυναμίας utilities & bounded queries dashboard (~75 λ.)
└── docs/                                      # Κεντρική τεκμηρίωση προδιαγραφών (koinohrista.md, 01_*.md – 06_*.md)
```

---

## 2. Πίνακες Βάσης SQLite (`app/models/models.py` & `app/database.py`)

Όλοι οι **29 πίνακες** ορίζονται ως ORM κλάσεις στο `app/models/models.py` (ο παλιός `utility_bills` αποσύρθηκε).

| Πίνακας | Κύρια Χρήση / Ορισμός στα Αρχεία Κώδικα |
| :--- | :--- |
| `buildings`, `apartments` | `models.py` (`+initial_reserve_fund`), `database.py`, `seed.py`, `importer/`, `calculator/`, `pdf_generator.py`, `buildings_apartments.py`, `management.py`, `export.py`, `open_banking.py` |
| `leases` | `models.py` (`+opening_balance`, `+deposit_*`, `+oil_refund_*`), `importer/`, `calculator/`, `pdf_generator.py`, `management.py`, `payments_receipts.py`, `oil.py`, `open_banking.py`, `export.py` |
| `monthly_settings` | `models.py`, `importer/`, `calculator/`, `dashboard_utilities.py`, `management.py`, `oil.py`, `export.py` |
| `tenant_payments` | `models.py` (`+reserved_supply_id`, `+settlement_source`, `+utilities_initial_amount`, `+source`, `+bank_transaction_id`), `importer/`, `calculator/`, `payments_receipts.py`, `management.py`, `open_banking.py`, `export.py` |
| `receipts` | `models.py`, `importer/`, `calculator/`, `pdf_generator.py`, `payments_receipts.py`, `management.py`, `export.py` |
| `oil_purchases`, `oil_purchase_allocations`, `oil_payments`, `oil_tank_balances` | `models.py`, `importer/`, `calculator/`, `oil.py`, `management.py`, `export.py` |
| `natural_gas_bills` | `models.py`, `importer/`, `calculator/`, `management.py`, `export.py` |
| `document_templates` | `models.py` (`+lang`, unique `(doc_type, lang)`), `seed.py`, `management.py` |
| `utility_supply_types`, `meter_types`, `allocation_profiles`, `allocation_profile_apartments`, `shared_supplies`, `shared_supply_apartments`, `shared_supply_bills`, `shared_supply_readings`, `shared_supply_bill_allocations` | `models.py` (`SharedSupplyBill`: `+building_id`, nullable `shared_supply_id`, `+allocation_target`, `+allocation_profile_id`, `+apartment_split_mode`, `+owner_apartment_id`, `+include_in_monthly_sheet`, `+track_settlement`, `+recurring_rule_id`), `importer/`, `calculator/`, `shared_supplies.py`, `shared_supply_bills.py` |
| `payment_bill_allocations` | `models.py`, `calculator/` (`settlement.py`), `payments_receipts.py`, `open_banking.py`, `export.py`, `importer/` (αντιστοιχίσεις πληρωμών `pin`/`fifo`/`advance`, `is_locked`) |
| `recurring_expense_rules`, `recurring_expense_windows`, `recurring_occurrence_logs`, `maintenance_tasks` | `models.py`, `planning.py`, `calculator/dashboard.py`, `export.py`, `importer/` (επαναλαμβανόμενες δαπάνες «στο περίπου» / σταθερού κύκλου, ημερολόγιο ενεργειών & To-Do εργασίες) |
| `system_settings` | `models.py`, `database.py` (default `currency=EUR`), `i18n_loader.py` |
| `bank_connections`, `bank_transactions` | `models.py`, `open_banking.py`, `open_banking_mock.py` |

---

## 3. Χαρτογράφηση Frontend JS ↔ Backend Routers

| Frontend Αρχείο (`app/frontend/js/...`) | Backend Router / Αρχείο (`app/routers/*.py` ή `main.py`) | Κύρια Endpoints που Καλούνται |
| :--- | :--- | :--- |
| `app.js`, `views/dashboard.js` | `dashboard_utilities.py`, `planning.py`, `shared_supplies.py`, `buildings_apartments.py` | `GET /api/dashboard`, `/api/recurring-rules/{id}/{copy-template,action}`, `/api/maintenance-tasks/{id}` (+`/convert-to-expense`), `/api/allocation-profiles`, `/api/apartments` |
| `views/utilities_table.js` | `dashboard_utilities.py`, `oil.py`, `templates_pdf.py` | `/api/utilities/sheet`, `PUT /api/utilities/settings`, `/api/oil/purchases`, `GET /api/pdf/utilities-table` |
| `views/payments.js`, `views/payments_receipts.js`, `views/payments_banking.js` | `payments_receipts.py`, `dashboard_utilities.py`, `open_banking.py`, `templates_pdf.py` | `/api/payments`, `/api/payments/{id}/create-receipt`, `/api/receipts`, `/api/expenses/unsettled`, `/api/expenses/departed-debts/settle`, `/api/utilities/sheet`, `/api/banking/*`, `/api/pdf/{receipt,notice}/{id}` |
| `views/banking_mock.js` | `open_banking_mock.py` | `POST /api/banking/mock/connect`, `POST /api/banking/mock/simulate` |
| `views/tenants.js` | `management.py`, `dashboard_utilities.py` | `/api/leases/current`, `/api/leases/history` (+`final_end_balance`), `POST/PUT/DELETE /api/leases`, `POST /api/leases/{id}/renew`, `/api/doorbells`, `/api/dashboard` |
| `views/doorbells.js` | `management.py`, `templates_pdf.py`, `buildings_apartments.py` | `GET /api/doorbells`, `PUT /api/doorbells/{id}`, `POST /api/pdf/doorbells`, `/api/buildings` |
| `views/shared_supplies.js`, `views/shared_supplies/*.js` | `shared_supplies.py`, `shared_supply_bills.py`, `payments_receipts.py`, `planning.py`, `oil.py`, `buildings_apartments.py` | `/api/allocation-profiles`, `/api/meter-types`, `/api/shared-supplies`, `/api/shared-supply-bills`, `/api/expenses/{unsettled,departed-debts/settle}`, `/api/recurring-rules`, `/api/planning/reminders`, `/api/maintenance-tasks`, `/api/oil/{purchases,payments,tank-balances,tank-share-preview,new-tenant-participation,departure-refund}`, `/api/buildings`, `/api/apartments` |
| `views/properties.js` | `buildings_apartments.py`, `shared_supplies.py` | `GET/POST/PUT/DELETE /api/buildings`, `GET/POST/PUT/DELETE /api/apartments`, `GET /api/allocation-profiles` |
| `views/templates_editor.js` | `templates_pdf.py`, `buildings_apartments.py` | `/api/templates/{doc_type}`, `.../reset`, `.../preview`, `.../preview-html`, `/api/templates/signature*`, `/api/buildings`, `/api/apartments` |
| `views/import_excel.js` | `main.py`, `export.py` | `POST /api/import/excel`, `GET /api/export/excel`, `GET /api/export/db` |
| `i18n.js` | Static mount (`main.py`) | `GET /locales/{lang}.json` (τα `views/user_guide.js` δεν καλούν API) |

---

## 4. Ευρετήριο Τεκμηρίωσης (`docs/` & `AGENTS.md`)

- [AGENTS.md](./AGENTS.md) — Υποχρεωτική πολιτική Open Source, απαγορεύσεις frameworks/Node, κανόνες Windows→RPi4 και context economy.
- [docs/koinohrista.md](./docs/koinohrista.md) — Επισκόπηση έργου, tech stack, βασικές αρχές UI και πίνακας περιεχομένων.
- [docs/01_excel_analysis_and_macros.md](./docs/01_excel_analysis_and_macros.md) — Ανάλυση φύλλων Calc/Excel, μακροεντολές (`FIND_TARGET_DATE`, `DimiourgiaApodeixis`, `MetavasiStinPliromi`) & αποκλεισμός `Helper`/`Sheet1`/`Sheet2`.
- [docs/02_business_logic_and_formulas.md](./docs/02_business_logic_and_formulas.md) — Μαθηματικοί τύποι: ενεργά μισθωτήρια (`Α`/`Κ`), ελληνικές προσφωνήσεις & ολογράφως, κανόνας 30%/70%, πετρέλαιο/δεξαμενή, μεταφορά υπολοίπων, κουδούνια, Φ.Α.
- [docs/03_database_and_api.md](./docs/03_database_and_api.md) — Σχεσιακό σχήμα (13 αρχικοί πίνακες), ER σχέσεις, ευρετήρια και συμβόλαια REST API.
- [docs/04_frontend_ui_and_pdf.md](./docs/04_frontend_ui_and_pdf.md) — Responsive layout, global period selector, προδιαγραφές οθονών, Template Designer & PDF A4.
- [docs/05_migration_and_user_guide.md](./docs/05_migration_and_user_guide.md) — Mapping εισαγωγής Excel (`importer.py`), export backup, logging, tests & οδηγός χρήσης.
- [docs/06_Open_Banking.md](./docs/06_Open_Banking.md) — PSD2 Enable Banking vs Dev Mock, `bank_connections`/`bank_transactions`, `RENT-`/`KOIN-` codes, Smart Matcher (`100%`/`85%`/`65%`/`0%`) & production setup.

---

## 5. Διαφορές Τεκμηρίωσης ↔ Τρέχοντος Κώδικα

1. **Επέκταση Βάσης (29 vs 13 πίνακες, απόσυρση `utility_bills`):** Πέρα από τους 12 εναπομείναντες αρχικούς πίνακες (χωρίς `utility_bills`) και τους 2 του `06_*.md`, υπάρχουν 9 πίνακες ενιαίων παροχών & προφίλ κατανομής, 5 νέοι πίνακες εκκαθάρισης & προγραμματισμού (`payment_bill_allocations`, `recurring_expense_rules`, `recurring_expense_windows`, `recurring_occurrence_logs`, `maintenance_tasks`) και `system_settings`. Το `app/models/__init__.py` εξάγει και τους 29 πίνακες.
2. **Ενιαίες Δαπάνες & Παροχές (χωρίς `RENT-`/`KOIN-` και `/api/bills`):** Το UI ενοποίησε τις δαπάνες/παροχές στο `#/paroxes` (`shared_supplies.js` ↔ `shared_supplies.py`/`shared_supply_bills.py`), ενώ τα παλιά `/api/bills` και ο πίνακας `utility_bills` αποσύρθηκαν. Οι κωδικοί αναφοράς `RENT-`/`KOIN-` καταργήθηκαν από UI, PDF και Smart Matcher (`open_banking.py`).
3. **Δομή Frontend & Views (`04_*.md`):** Αντί `frontend/css/{variables,layout,components,print}.css` και `template_designer.js`/`settings.js`, το frontend βρίσκεται στο `app/frontend/` με ενιαίο `css/style.css`, i18n (`i18n.js`, `locales/{el,en}.json`), `templates_editor.js` (με upload υπογραφής + `.html` import/export) και `properties.js`. Στο `dashboard.js` το κουμπί ανά γραμμή οδηγεί στο `#/pliromes` αντί άμεσου PDF download.
4. **Διαφορές REST Endpoints (`03_*.md` / `05_*.md`):**
   - Export: Υλοποιήθηκαν `GET /api/export/excel` (ενιαίο round-trip `.xlsx` 14 φύλλων, χωρίς `.ods`) και `GET /api/export/db` (αντί `/api/export/database`).
   - Doorbells PDF: Υλοποιήθηκε `POST /api/pdf/doorbells` (με `width_mm`, `height_mm`, `items`) αντί `GET /api/pdf/doorbells`.
   - Επιπλέον routes εκτός `03_*.md`: `/api/templates/{doc_type}/preview-html`, `/api/templates/signature*`, `/api/locales`, `/api/settings/currency`.
5. **Εξαρτήσεις, Logging, Tests & `main.py`:**
   - Το `requirements.txt` περιλαμβάνει `num2words`, ενώ το `open_banking.py` εισάγει `httpx` και `jwt` (PyJWT) που λείπουν από το `requirements.txt`.
   - Το `app/logging_config.py` (όχι `app/logger.py`) γράφει JSON logs με `2 MB` / `5` backups (αντί `5 MB` / `3`).
   - Οι δοκιμές είναι στα `tests/conftest.py`, `test_calculations_and_api.py`, `test_unified_supplies_and_profiles.py`, `test_open_banking.py`, `test_pdf_generator.py`, `test_export.py`, `test_importer.py`, `test_schema_models.py`, `test_settlement.py`, `test_leases_and_oil.py`, `test_planning_and_dashboard.py`, `test_utilities_shared_ctx.py` σε προσωρινό SQLite αρχείο (`tmp_path`) αντί `:memory:`.
