# V2_TRANSITION_ROADMAP.md — Οδηγός Μετάβασης στην Αρχιτεκτονική v2 (`koinohrista` Evolution)

> Κεντρικός οδηγός παρακολούθησης της μετάβασης από το `v1` (single-tenant SQLite prototype) στο `v2` (DB-Agnostic, Decoupled IAM & 3 Data Silos, Pure Engines, Adaptive UI — βλ. `docs/FINAL_SYSTEM_ARCHITECTURE.md` & `docs/PRD_v3.md`).  
> Χρησιμοποιείται ως χάρτης πορείας ώστε κάθε φάση να εκτελείται σε **ξεχωριστό, καθαρό chat** με ελάχιστη κατανάλωση tokens/quota.

---

## 1. Στρατηγική Απόφαση (v1 → v2)

- **Χωρίς διπλή δουλειά στην v1:** Παραλείπονται τα παλιά v1 UI tweaks & χειροκίνητα SQLite migrations (Prompts 1–3), καθώς αντικαθίστανται από Alembic (Βήμα 1) και το νέο Adaptive Design System / Presenters (Βήμα 4).
- **Μηδενικό Technical Debt & Clean-Slate v2 (Zero Backward Compatibility):** Απολύτως καθαρή σχεδίαση από λευκό χαρτί, χωρίς καμία συμβατότητα προς τα πίσω με v1 κώδικα, v1 βάση δεδομένων, παλιά tests ή παλιά σχεδίαση — ακόμα κι αν χρειάζεται πλήρης αντικατάσταση/διαγραφή κάθε προηγούμενου στοιχείου.
- **6 Κανόνες από τα παλιά Prompts 1–3 που ενσωματώνονται απευθείας στο Κύμα 1:**
  1. Κόμμα (`,`) ως υποδιαστολή σε όλα τα αριθμητικά πεδία (`parseDecimalInput` στο νέο frontend).
  2. Αμφίδρομος υπολογισμός πετρελαίου `Λίτρα × Τιμή/Λίτρο` + live what-if προεπισκόπηση.
  3. `has_oil_tank` μέσω `Building.module_overrides_json` + **Zero Dead UI** (Presenter) + API guard HTTP 400.
  4. Μελλοντικές δαπάνες (`(year, month) > τρέχουσα περίοδος`): προαιρετική `bill_date` (`NULL`) & `reminder_start_date` με validation, καθώς και απλοποιημένοι κανόνες επανάληψης χωρίς ξεχωριστό «Τίτλο Κανόνα».
  5. Locale-aware προσφώνηση (`greek_utils.py` μόνο για `el`· στα `en` ονομαστική χωρίς κλίση).
  6. **Ενιαίο Instance Κοινοχρήστων Περιόδου (χωρίς per-bill FIFO) & Μοιρασμένες Πληρωμές Συγκατοίκων/Συνιδιοκτητών:** Οι γενικές δαπάνες κοινοχρήστων (`include_in_monthly_sheet = True`) ανήκουν σε ένα μηνιαίο instance κοινοχρήστων και εξοφλούνται **συνολικά ανά περίοδο** (ή ανά μερίδιο συγκάτοικου `lease_payers` / συνιδιοκτήτη `unit_owners` όταν `payer_responsibility = 'owner'`), χωρίς σπάσιμο πληρωμής ανά επιμέρους δαπάνη· κάθε δαπάνη διαθέτει `provider_paid_date` + upload απόδειξης/παραστατικού (`receipt_document_path`). Οι ειδικής παρακολούθησης δαπάνες εκτός γενικών κοινοχρήστων (`include_in_monthly_sheet = False`, `track_settlement = True`) διατηρούν αυτούσια την αντιστοίχιση πληρωμών ανά δαπάνη (`specific_bill`) — υποστηρίζοντας επίσης επιμερισμό σε συγκάτοικους ή συνιδιοκτήτες.

---

## 2. Εκκαθάριση & Ευθυγράμμιση `.md` Αρχείων (Βήμα 0)

- [x] **`AGENTS.md` (root):** Διατήρηση κανόνων v1 (FOSS, Zero Node/SPA, RPi4 paths, `def` endpoints, i18n, `python3.10.exe -m pytest -v`, Context Economy) + προσθήκη:
  - Νέες FOSS εξαρτήσεις (§2.2): `alembic`, `argon2-cffi`, `cryptography`, `pyotp` (+ `httpx`, `PyJWT`).
  - DB-Agnostic SQLAlchemy 2.0 + Alembic `render_as_batch=True` μέσω `DATABASE_URL` (§2.3).
  - Native HTML5 κανόνες (`<dialog>`, `<details>`, `popover`, `rem`, CSS Logical Properties, `tokens.css`) (§2.1).
  - Εξαίρεση `docs/legacy/` από το αυτόματο scan.
- [x] **`ARCHITECTURE.md` (root):** Παραμένει ζωντανός χάρτης του **τρέχοντος** κώδικα. Ενημέρωση μόνο της Ενότητας 4 (Ευρετήριο Τεκμηρίωσης) με `docs/FINAL_SYSTEM_ARCHITECTURE.md`, `docs/PRD_v3.md`, `docs/V2_TRANSITION_ROADMAP.md` και σήμανση των `docs/legacy/*`.
- [x] **`docs/FINAL_SYSTEM_ARCHITECTURE.md`:** Αποθήκευση με διόρθωση typo (`freamework` → `framework`) και σημείωση στην §8 για εκτέλεση σε 2 Κύματα.
- [x] **`docs/PRD_v3.md`:** Αποθήκευση με 4 διορθώσεις ευθυγράμμισης:
  1. Tech Stack header: `SQLite (Database)` → `DB-Agnostic (SQLAlchemy 2.0 + Alembic)`.
  2. §2.3: `403 Forbidden` → `404 Not Found` (Zero Enumeration, όπως §5.1.3 & Architecture §3.2).
  3. §4.1 διάγραμμα: `[SQLite DB]` → `[DB-Agnostic Repository]`.
  4. Προσθήκη παραγράφου με τους 6 λειτουργικούς κανόνες από Prompts 1–3.
- [x] **Διατήρηση ενεργών docs:** `docs/01_excel_analysis_and_macros.md`, `docs/02_business_logic_and_formulas.md`, `docs/06_Open_Banking.md`.
- [x] **Αρχειοθέτηση σε `docs/legacy/`:** `docs/koinohrista.md`, `docs/03_database_and_api.md`, `docs/04_frontend_ui_and_pdf.md`, `docs/05_migration_and_user_guide.md`.

---

## 3. Κύμα 1 — Θεμέλια v2 & Λειτουργικό MVP (Έτοιμο να αντικαταστήσει το Excel)

> **Οδηγία ροής για κάθε φάση (σε νέο, καθαρό chat):**  
> 1. Άνοιξε νέο chat → επικόλλησε το αντίστοιχο Prompt παρακάτω (`/discuss`).  
> 2. Μόλις συμφωνήσεις → `/create-plan` (στόχος: 3–5 ατομικά βήματα στο `PROGRESS.md`).  
> 3. Εκτέλεση βήμα-βήμα με `/step` (targeted pytest ανά βήμα).  
> 4. Στο τέλος της φάσης → `/clean-progress` και τσέκαρε το checkbox εδώ.

### Checklist Φάσεων Κύματος 1

- [x] **Φάση 0:** Συγχρονισμός Docs & `AGENTS.md` *(Προτεινόμενο model: Gemini Low / Flash)*
- [x] **Φάση 1A:** DB-Agnostic Types (`app/db/types.py`) & Alembic Setup (`render_as_batch=True`) *(Gemini Medium / Sonnet)*
- [x] **Φάση 1B:** Clean-Slate v2 Core Schema (`app/db/models/`), Pure Domain Types (`app/domain/`) & Hexagonal Repository Layer (`app/repositories/`) *(Gemini Medium / Sonnet)*
- [x] **Φάση 1C:** Clean-Slate Ευθυγράμμιση Schema (`Apartment` JSONs, Temporal `UnitOwner`), Ενημέρωση Docs για Θέματα Α/Β/Γ & Καθαρισμός v1 Καταλοίπων (`i18n_loader.py`, `greek_utils.py`) *(Gemini Medium / Hydrogen High)*
- [x] **Φάση 2A:** Decoupled IAM (`app/iam/`), `iam_*` πίνακες, `LocalBuiltInAuthProvider` & `public_uuid` *(Gemini High / Opus)*
- [x] **Φάση 2B:** 3 Data Silos (`SiloPolicyEngine` 404 Zero Enumeration), AES-256/HMAC IBAN & `iam_audit_logs` *(Gemini High / Opus)*
- [x] **Φάση 3A:** Pure Engines (`app/engines/`) + `app/countries/gr.json` + ενσωμάτωση 6 κανόνων Prompts 1–3 *(Gemini Medium / Sonnet)*
- [x] **Φάση 3B:** Προσαρμογή Excel Importer & PDF Generator στα νέα Engines/Repositories *(Gemini Medium)*
- [x] **Φάση 4A:** UI Presenters (`app/presenters/` — Zero Dead UI) & Design System (`tokens.css`, `rem`, Light/Dark/High Contrast, `--guide-offset-top` / `scroll-margin-top`) *(Gemini Medium)*
- [x] **Φάση 4B:** Νέο Adaptive UI (Bento Cards / Data Grid + Side Drawer, Native HTML5, κόμμα `,`, `data-guide-id` hooks & `[ ? ]` slot) & Tenant Magic Link Portal *(Gemini Low–Medium)*
- [x] **Φάση 5A:** Bill Ingestion Schema, Quotas (`25`/κτήριο, `15`/διαμ. + `get_monthly_quota`), RF Mod 97 Validation & 2-Tier OCR Core (`app/plugins/ocr/`) *(Gemini Medium — Ολοκληρώθηκε)*
- [x] **Φάση 5B:** Ingestion Service, 1-to-N Split Τιμολογίου, `pending_review` UI/API (`<canvas>` resize `<=1200px`) & Zero Dead UI AI Quota badge *(Gemini Medium)*
- [x] **Φάση 5C:** Pluggable Portal & Email Connectors (`app/plugins/bill_connectors/`: `gr_dei_common`, `gr_eydap_common`, `email_imap`, polling & anti-CAPTCHA) *(Gemini Medium)*
- [x] **Φάση 5D:** Core CRUD Ακινήτων, Μισθώσεων & Πετρελαίου — **Κτήρια**, **Διαμερίσματα & Προφίλ Χιλιοστών**, **Ιδιοκτήτες**, **Μισθώσεις** (`leases.js`), αποθήκευση **Αγοράς/Μέτρησης Πετρελαίου** & καθαρισμός duplicate routes στο `app/routers/ui.py` *(Gemini Medium)*
- [x] **Φάση 5E:** Οθόνες Λειτουργίας & Οικονομικών — **Δαπάνες** (`expenses.js`), **Κοινόχρηστα** (`common_charges.js`), **Πληρωμές** (`payments.js`) & **Αναφορές** (`reports.js`) + PDF triggers *(Gemini Medium)*
- [ ] **Φάση 5F-1:** Backend Core, Auth/IAM Lifecycle, Templates & Subscription Guard — Alembic `0005` (`org_admin`, `is_platform_admin`, `document_templates`, subscriptions), `SubscriptionPolicyGuard`, First-Run Web `/setup` + CLI (`app/cli.py`), Self-Registration (`ENABLE_SELF_REGISTRATION`), User CRUD/GDPR, Invite-to-Claim, Magic Link Upgrade & Rotate, `AccountService` (2FA + SVG QR), `TemplateService` (Dual-Role Combined PDF Preview), `SettingsPresenter`, server-side IBAN step-up (`data_io.py`) & `settings`/`iam_admin` routers *(Gemini Medium–High)*
- [ ] **Φάση 5F-2:** Frontend Vanilla JS & Contract/Full Tests — `setup.html`/`claim.html`, `GET /` -> `303 /setup` (`iam_users == 0`), `import_export.js`, `settings.js` (+ 3 tab modules, copy-paste box + `[Νέο Link / Επανέκδοση]`), `tenant_portal.js` upgrade CTA, `data-guide-id` hooks, `el.json`/`en.json` & contract/integration tests *(Gemini Medium)*
- [ ] **Φάση 6:** Interactive Contextual Guide / Wizard System (`app/guide/workflows.json`, `GuidePresenter` + Smart Pre-flight API, `app/frontend/js/guide/`, 4+1 αρχικά workflows Κύματος 1) *(Gemini Low–Medium)*

---

### Έτοιμα Copy-Paste Prompts για Κάθε Νέο Chat (Κύμα 1)

#### Prompt 0 — Συγχρονισμός Docs & `AGENTS.md` *(χωρίς `/discuss`, εκτελείται απευθείας)*
```text
Θέλω να εκτελέσουμε τη Φάση 0 (Documentation & Rules Alignment) από το docs/V2_TRANSITION_ROADMAP.md:
1. Αποθήκευσε τα διορθωμένα docs/FINAL_SYSTEM_ARCHITECTURE.md και docs/PRD_v3.md (DB-Agnostic, 404 Zero Enumeration, 2 Κύματα, και τους 6 κανόνες από τα παλιά Prompts 1–3).
2. Μετακίνησε τα docs/koinohrista.md, 03_database_and_api.md, 04_frontend_ui_and_pdf.md, 05_migration_and_user_guide.md σε docs/legacy/.
3. Ενημέρωσε το AGENTS.md (νέες FOSS εξαρτήσεις v2, DB-Agnostic Alembic, Native HTML5, εξαίρεση docs/legacy/) και την Ενότητα 4 του ARCHITECTURE.md.
```

#### Prompt 1A — DB-Agnostic Types & Alembic Setup *(Ολοκληρώθηκε)*
```text
/discuss Κύμα 1 — Φάση 1A (DB-Agnostic Types & Alembic Setup · βλ. docs/V2_TRANSITION_ROADMAP.md & docs/FINAL_SYSTEM_ARCHITECTURE.md §2):
Θέλω να σχεδιάσουμε το ελάχιστο, καθαρό πλάνο (3–4 βήματα) για:
1. app/db/types.py (MoneyDecimal, UTCDateTime, UUIDString) και ενημέρωση app/database.py να διαβάζει DATABASE_URL (SQLite WAL/FK event listener μόνο όταν dialect.name == "sqlite").
2. Εγκατάσταση & αρχικοποίηση alembic/ (render_as_batch=True) με clean-slate DB-agnostic setup και στοχευμένα v2 tests.
```

#### Prompt 1B — Clean-Slate v2 Core Schema, Domain Types & Hexagonal Repositories *(Ολοκληρώθηκε)*
```text
/discuss Κύμα 1 — Φάση 1B (Clean-Slate v2 Core & Repository Layer · βλ. docs/V2_TRANSITION_ROADMAP.md & docs/FINAL_SYSTEM_ARCHITECTURE.md §2):
Θέλω να σχεδιάσουμε clean-slate (zero backward compatibility με v1) τα pure domain dataclasses (app/domain/), το v2 SQLAlchemy 2.0 Core Schema (app/db/models/) με καθαρό Alembic baseline (0001_v2_core_schema.py) και τα Hexagonal Repositories (app/repositories/: interfaces.py, base.py, building_repo.py, ledger_repo.py) με νέα v2 test suites.
```

#### Prompt 1C — Clean-Slate Ευθυγράμμιση Schema (Θέματα Α/Β/Γ), Docs & Καθαρισμός v1 Καταλοίπων *(Ολοκληρώθηκε)*
```text
/discuss Κύμα 1 — Φάση 1C (Clean-Slate Alignment · βλ. docs/V2_TRANSITION_ROADMAP.md & docs/FINAL_SYSTEM_ARCHITECTURE.md §3–6):
Θέλω να σχεδιάσουμε την clean-slate ευθυγράμμιση (Επιλογή 1 — Early Schema + Phased Delivery) πριν τη Φάση 2A:
1. Ενημέρωση docs/FINAL_SYSTEM_ARCHITECTURE.md & docs/V2_TRANSITION_ROADMAP.md με τα Θέματα Α (Πώληση/Κληρονομιά & Δημόσιες Υπηρεσίες), Β (Delegated Ownership Access & Emergency_Delegate Break-Glass) και Γ (3-Silo Insurance Policies & Claims Dossier).
2. Καθαρισμός v1 καταλοίπων σε app/i18n_loader.py (αφαίρεση σπασμένου SystemSetting/SQLAlchemy import) και app/greek_utils.py.
3. Επέκταση Apartment (property_identifiers_json, utility_meters_json) & UnitOwner (valid_from, valid_to, ownership_type IN full_ownership|bare_ownership|usufruct, acquisition_reason, deed_reference) σε app/domain/, app/db/models/, BuildingRepository και clean-slate αναγέννηση του Alembic baseline 0001_v2_core_schema.py.
```

#### Prompt 2A — Decoupled IAM & `public_uuid` *(Ολοκληρώθηκε)*
```text
/discuss Κύμα 1 — Φάση 2A (Decoupled IAM Foundation · βλ. docs/FINAL_SYSTEM_ARCHITECTURE.md §3 & §6):
Θέλω να σχεδιάσουμε (3–4 ατομικά βήματα):
1. Τους πίνακες iam_organizations, iam_users, iam_user_roles (με granted_by_user_id, revoked_at, revocation_reason), iam_emergency_delegations (Break-Glass state machine) και iam_magic_links μέσω Alembic.
2. Το app/iam/interfaces.py (ActorContext, BaseAuthProvider) και το LocalBuiltInAuthProvider (Argon2id, sessions, 256-bit Magic Links).
3. Τη σύνδεση `organization_id` FK στους v2 domain πίνακες με το `iam_organizations` (τα `public_uuid` υπάρχουν ήδη στο καθαρό v2 schema της Φάσης 1B), με καθαρή clean-slate σχεδίαση και μηδενικό technical debt.
```

#### Prompt 2B — 3 Data Silos, IBAN Crypto & Audit Log *(Ολοκληρώθηκε)*
```text
/discuss Κύμα 1 — Φάση 2B (SiloPolicyEngine & Security · βλ. docs/FINAL_SYSTEM_ARCHITECTURE.md §3.2 & §7.1):
Θέλω να σχεδιάσουμε:
1. Το app/iam/policy_engine.py (BUILDING_SILO vs OWNERSHIP_SILO vs TENANCY_SILO) με 404 Not Found (Zero Enumeration), Read-Only πρόσβαση του Unit_Owner στα κοινόχρηστα του ενοίκου του, unit-scoped `property_manager` (delegated ownership access), Break-Glass policy για `iam_emergency_delegations`, και 3-Silo explicit FK κανόνες για `insurance_policies`.
2. Το app/iam/crypto.py (Fernet AES-256 για IBAN/ΑΦΜ + HMAC IBAN Lock) και τον append-only πίνακα iam_audit_logs.
```

#### Prompt 3A — Pure Engines & `gr.json` Country Pack *(Ολοκληρώθηκε)*
```text
/discuss Κύμα 1 — Φάση 3A (Pure Engines & gr.json · βλ. docs/FINAL_SYSTEM_ARCHITECTURE.md §4–5 & docs/V2_TRANSITION_ROADMAP.md §1):
Θέλω να σχεδιάσουμε την clean-slate υλοποίηση των καθαρών μηχανών app/engines/ (split_ledger, allocation, billing_cycle, escrow_deposit, inventory_settlement) βάσει docs/02_business_logic_and_formulas.md + app/countries/gr.json (με registry.py), ενσωματώνοντας ταυτόχρονα:
- module_overrides_json (has_oil_tank + API guard 400),
- αμφίδρομο υπολογισμό πετρελαίου (Λίτρα × Τιμή/Λίτρο),
- μελλοντικές δαπάνες (nullable bill_date & reminder_start_date validation),
- locale-aware προσφώνηση (ελληνική κλίση μόνο για el),
- ενιαίο Instance Κοινοχρήστων Περιόδου (κατάργηση per-bill FIFO για γενικά κοινόχρηστα, διατήρηση `specific_bill` για ειδικής παρακολούθησης δαπάνες εκτός κοινοχρήστων, `receipt_document_path` στις δαπάνες, και γενικευμένος υπόχρεος πληρωμής για ενοίκους/συγκάτοικους ΚΑΙ συνιδιοκτήτες με υποστήριξη `usufruct`/`bare_ownership` στο `split_ledger_engine`),
- `gr.json` metadata για `property_identifiers` (ΚΑΕΚ/ΑΤΑΚ), `utility_meters` (ΔΕΗ/ΕΥΔΑΠ/Φ.Α.) και `insurance_rules` (π.χ. `tax_incentive_eligible` μείωση ΕΝΦΙΑ).
```

#### Prompt 3B — Excel Importer & PDF Generator Alignment *(Ολοκληρώθηκε)*
```text
/discuss Κύμα 1 — Φάση 3B (Excel Importer & PDF Alignment):
Θέλω να σχεδιάσουμε την clean-slate v2 υλοποίηση του Excel Importer (app/importer/) και του PDF Generator (app/pdf_generator.py) απευθείας πάνω στα v2 Repositories / Engines / public_uuid ώστε να μπορώ να εισάγω με 1 κλικ τα πραγματικά δεδομένα από το Excel μου στο v2.
```

#### Prompt 4A — UI Presenters (Zero Dead UI) & Design System (`tokens.css`) *(Ολοκληρώθηκε)*
```text
/discuss Κύμα 1 — Φάση 4A (Presenters & Design System · βλ. docs/FINAL_SYSTEM_ARCHITECTURE.md §7.2–7.3):
Θέλω να σχεδιάσουμε:
1. Το app/presenters/ (context.py, dashboard_presenter.py, units_presenter.py) με Zero Dead UI (φιλτράρισμα βάσει Role ∩ Active Modules ∩ Density), διάκριση Main Workspace Shell (`/`) vs Minimal Portal Shells (`/portal/tenant`, `/portal/field`, `/portal/agent`) με Multi-Role Workspace Switcher (μόνο για χρήστες με ≥2 ρόλους, 1 ενεργό workspace τη φορά), και καθαρή παρουσίαση ανεξόφλητων κοινοχρήστων ανά περίοδο/instance (και ειδικών δαπανών `specific_bill`) στην Καρτέλα Ενοίκου/Συνιδιοκτήτη.
2. Το app/frontend/css/tokens.css (Light / Dark / High Contrast, rem scaling 100%/120%/140%, CSS Logical Properties, 48x48px touch targets, --guide-offset-top / scroll-margin-top για τον Contextual Guide) και το parseDecimalInput (κόμμα ',') στο utils.js.
```

#### Prompt 4B — Adaptive UI (Bento / Data Grid) & Tenant Magic Link Portal *(Ολοκληρώθηκε)*
```text
/discuss Κύμα 1 — Φάση 4B (Adaptive UI & Minimal Portal Shells · βλ. docs/FINAL_SYSTEM_ARCHITECTURE.md §7.2–7.3 & docs/PRD_v3.md §4):
Θέλω να σχεδιάσουμε το Main Workspace Shell (`/`) με lazy-loaded Vanilla ES6+ views (Bento Cards για 1–4 διαμερίσματα vs Compact Data Grid + Side Drawer για 5+, native <dialog>/<details>/<popover>, 8s Undo Toast, What-If πετρελαίου, Multi-Role Workspace Switcher στο Top Bar, σταθερά data-guide-id hooks & [ ? ] toggle slot) και το Minimal Portal Shell ενοίκου (`/portal/tenant` — Trust Banner, Copy-Helpers, ανεξάρτητο PWA manifest & κουμπί επιστροφής μόνο για multi-role χρήστες) με καθαρή δομή ώστε να προστεθούν εύκολα τα `/portal/field` & `/portal/agent` στο Κύμα 2.
```

#### Prompt 5A — Schema, Quotas, RF Validation & 2-Tier OCR Core *(Ολοκληρώθηκε)*
```text
/discuss Κύμα 1 — Φάση 5A (Bill Ingestion Schema, Quotas & 2-Tier OCR Core · βλ. docs/FINAL_SYSTEM_ARCHITECTURE.md §6 & §7.1.3):
Θέλω να σχεδιάσουμε:
1. Alembic migration + Domain/Repository layer για utility_supply_accounts (identifier_config_enc via FieldCryptoService), ocr_monthly_quotas (25/κτήριο, 15/διαμέρισμα + read μέθοδος get_monthly_quota με used/limit/remaining), bill_ingestion_jobs (scoped SHA-256 dedup, staging TTL 24h) και επεκτάσεις expense_bills (contract_number, payment_reference_code, ingestion_source, verification_status).
2. Pure validation helpers: ISO 11649 / Mod 97 RF validation, due_date >= issue_date, PDF/EXIF metadata sanitization (anti-prompt-injection).
3. app/plugins/ocr/: BaseOcrProvider, GeminiOcrProvider (Gemini 2.5 Flash-Lite Structured Outputs via httpx), LocalOcrProvider/DisabledOcrProvider και Tier 1 deterministic parser (0 quota).
```

#### Prompt 5B — Ingestion Service, 1-to-N Split & `pending_review` API/UI *(Ολοκληρώθηκε)*
```text
/discuss Κύμα 1 — Φάση 5B (Ingestion Service, 1-to-N Split & pending_review UI/API · βλ. docs/FINAL_SYSTEM_ARCHITECTURE.md §7.1.3):
Θέλω να σχεδιάσουμε:
1. Ingestion Service & FastAPI v2 endpoints (με 3-Silo SiloPolicyEngine 404 Zero Enumeration): upload παραστατικού, OCR/Tier-1 extraction, ουρά pending_review, confirm/discard, μεταφορά staging αρχείου στο ExpenseBill.receipt_document_path και 1-to-N Split Τιμολογίου εντός του ίδιου Silo (έλεγχος αθροίσματος).
2. Presenter & Vanilla JS UI στο Main Workspace Shell (/): upload/camera capture με client-side <canvas> resize (<=1200px, JPEG 0.82), διακριτικό AI OCR quota badge (π.χ. «AI OCR: 21/25 διαθέσιμα αυτόν τον μήνα») με αυστηρό Zero Dead UI (εμφανίζεται μόνο όταν ai_ocr_enabled == True & ο ρόλος έχει δικαίωμα upload, ποτέ σε DisabledOcrProvider ή Tenant/Field_Staff), review modal/drawer για pending_review και φόρμα 1-to-N split (με i18n el/en & parseDecimalInput).
```

#### Prompt 5C — Pluggable Portal & Email Connectors (`app/plugins/bill_connectors/`) *(Ολοκληρώθηκε)*
```text
/discuss Κύμα 1 — Φάση 5C (Pluggable Portal & Email Connectors · βλ. docs/FINAL_SYSTEM_ARCHITECTURE.md §7.1.3):
Θέλω να σχεδιάσουμε:
1. app/plugins/bill_connectors/: BaseBillConnector, gr_dei_common (12ψήφιος αρ. συμβολαίου), gr_eydap_common (7 πρώτα ψηφία Α.Μ.), email_imap, με ελαφρύ httpx (ποτέ headless browser).
2. Περιοδικό polling (24–72h με jitter), αυστηρή πολιτική anti-CAPTCHA/WAF (last_status='blocked_captcha', auto-pause στις 5 αποτυχίες, ειδοποίηση χρήστη), διαχείριση utility_supply_accounts (API/UI) και στοχευμένες ειδοποιήσεις ανά Silo.
```

#### Prompt 5D — Core CRUD Ακινήτων, Μισθώσεων & Πετρελαίου (`Κτήρια`, `Διαμερίσματα`, `Μισθώσεις`, `Πετρέλαιο`) *(Ολοκληρώθηκε)*
```text
/discuss Κύμα 1 — Φάση 5D (Core CRUD Ακινήτων, Μισθώσεων & Πετρελαίου + ui.py cleanup):
Θέλω να σχεδιάσουμε:
1. Καθαρισμός τεχνικού ευρήματος: αφαίρεση των 3 duplicate route declarations στο app/routers/ui.py (L359–437 vs L529–606: GET /portal/tenant, POST /heating-oil/what-if, POST /payments/quick).
2. Silo-scoped CRUD endpoints & Presenters για:
   - Κτήρια (Building: δημιουργία/επεξεργασία, has_oil_tank, country_code, αποθεματικό — ώστε να μπορεί να δημιουργηθεί το 1ο κτήριο και σε κενή ΒΔ).
   - Διαμερίσματα (Apartment), Προφίλ/Χιλιοστά Κατανομής (AllocationProfile + AllocationProfileShare) & Ιδιοκτήτες (UnitOwner).
   - Μισθώσεις (Lease / LeasePayer: έναρξη, ανανέωση, λήξη) και νέα οθόνη app/frontend/js/views/leases.js (για unit_owner, co_owner, property_manager).
   - Πετρέλαιο Θέρμανσης: αποθήκευση Αγοράς Πετρελαίου (OilPurchase) & Μέτρησης Δεξαμενής (OilTankBalance) μέσα από το heating_oil.js (πέρα από το What-If).
3. UI modals/forms στο units.js, heating_oil.js & leases.js, σύνδεση στο main_shell.js, i18n (el.json/en.json) & tests.
```

#### Prompt 5E — Οθόνες Λειτουργίας & Οικονομικών (`Δαπάνες`, `Κοινόχρηστα`, `Πληρωμές`, `Αναφορές`) *(Ολοκληρώθηκε)*
```text
/discuss Κύμα 1 — Φάση 5E (Οθόνες Δαπανών, Κοινοχρήστων, Πληρωμών & Αναφορών · αντικατάσταση placeholders στο main_shell.js):
Θέλω να σχεδιάσουμε:
1. Presenters & Silo-scoped API endpoints (app/presenters/, app/routers/ui.py) για:
   - Δαπάνες (expenses): λίστα/CRUD ExpenseBill (περίοδος, κατηγορία, προφίλ κατανομής ή specific_bill, προβολή επισυναπτόμενου παραστατικού).
   - Κοινόχρηστα (common_charges): Πίνακας Κοινοχρήστων περιόδου (MonthlyActualStatement + PeriodAssessments, 30%/70%, Α/Κ, θέρμανση, αποθεματικό, προηγούμενα υπόλοιπα) & λήψη PDF Πίνακα/Ειδοποιήσεων.
   - Πληρωμές (payments): ιστορικό Payment/PaymentAllocation, καταχώρηση πληρωμής (ενοίκιο/κοινόχρηστα) & λήψη Απόδειξης Είσπραξης PDF.
   - Αναφορές (reports): συγκεντρωτικές οικονομικές αναφορές περιόδου/έτους για τον ρόλο accountant (read-only).
2. Vanilla JS views (app/frontend/js/views/expenses.js, common_charges.js, payments.js, reports.js), σύνδεση στο main_shell.js (μαζί με το buildingUuid guard), Table-to-Card (<768px), i18n (el.json/en.json) & tests.
```

#### Prompt 5F — Δεδομένα, Ρυθμίσεις & IAM UI (`Εισαγωγή/Εξαγωγή`, `Ρυθμίσεις`, `Magic Links`, `First-Run Setup`)
```text
/discuss Κύμα 1 — Φάση 5F (Εισαγωγή/Εξαγωγή, Ρυθμίσεις, IAM/Magic Links UI & First-Run Setup):
Θέλω να σχεδιάσουμε:
1. Εισαγωγή/Εξαγωγή (import_export): Vanilla JS UI (app/frontend/js/views/import_export.js — λειτουργεί και χωρίς επιλεγμένο κτήριο σε κενή ΒΔ) πάνω στα υπάρχοντα endpoints του app/routers/data_io.py (Export .xlsx, Smart/Roundtrip Import preview & mapping_overrides + commit, λήψη PDF Κουδουνιών).
2. Ρυθμίσεις (settings): Presenters, API endpoints & Vanilla JS view (app/frontend/js/views/settings.js — λειτουργεί και χωρίς επιλεγμένο κτήριο) για ρυθμίσεις κτηρίου (IBAN με masking/2FA, πρότυπα PDF receipt/notice με {{...}} placeholders), ρυθμίσεις χρήστη (προφίλ, γλώσσα, αλλαγή κωδικού) & διαχείριση Χρηστών/Ρόλων και έκδοση/ανάκληση Magic Links (/m/{token}) για ενοίκους.
3. First-Run Setup: καθαρός μηχανισμός αρχικοποίησης (CLI script ή first-run setup flow όταν iam_users == 0) ώστε να δημιουργείται εύκολα ο 1ος οργανισμός & διαχειριστής.
4. Σύνδεση στο main_shell.js, i18n (el.json/en.json) & contract/integration tests.
```

#### Prompt 5F-1 — Backend Core, Auth/IAM Lifecycle, Templates & Subscription Guard *(Ολοκληρώθηκε)*
*(Δεν υπάρχει ξεχωριστό `/discuss` prompt για τη 5F-1: η διάσπαση σε 5F-1 και 5F-2 προέκυψε από το `/discuss` της Φάσης 5F (Prompt 5F) και το `PROGRESS.md` της 5F-1 δημιουργήθηκε απευθείας από εκείνο το `/discuss`.)*

#### Prompt 5F-2 — Frontend Vanilla JS (`Setup`, `Claim`, `Import/Export`, `Settings`, `IAM/Magic Links UI` & `Tenant Upgrade`)
```text
/discuss Κύμα 1 — Φάση 5F-2 (Frontend Vanilla JS & Contract/Full Tests · βλ. docs/FINAL_SYSTEM_ARCHITECTURE.md §7.6):
Με βάση τη σχεδίαση της 5F-2 που έχουμε ήδη συμφωνήσει (χωρίς νέο /discuss), θέλω να συντάξουμε το πλάνο υλοποίησης για:
1. Onboarding Shells: setup.html / js/setup.js (/setup για First-Run & Self-Registration όταν ENABLE_SELF_REGISTRATION=true), claim.html / js/claim.js (/claim για Invite-to-Claim) & GET / -> 303 /setup όταν iam_users == 0.
2. Εισαγωγή/Εξαγωγή (js/views/import_export.js + _import_export_renderers.js, <450 γρ.): Export .xlsx (ExcelTheme & scope), Smart/Roundtrip Import (editable mapping_overrides, 10' TTL countdown, server-side IBAN step-up <dialog>) & λήψη PDF Κουδουνιών (λειτουργεί και σε κενή ΒΔ).
3. Ρυθμίσεις & IAM UI (js/views/settings.js + 3 tab modules: _settings_profile_tab.js, _settings_templates_tab.js, _settings_iam_tab.js): Προφίλ/Προσβασιμότητα/Κωδικός/2FA TOTP SVG QR, IBAN step-up & Editor προτύπων PDF (notice/receipt + clickable PLACEHOLDER_CATALOG chips + Dual-Role 1-σέλιδη Προεπισκόπηση PDF), User CRUD/GDPR, Delegations & Magic Links (copy-paste box + 1-click [Νέο Link / Επανέκδοση] + navigator.share).
4. Tenant Portal Upgrade CTA (tenant_portal.js -> POST /api/v2/auth/upgrade-magic-link), σύνδεση στο main_shell.js, data-guide-id hooks (εκτός <dialog>), συγχρονισμένα el.json/en.json & contract/full tests.
```

#### Prompt 6 — Interactive Contextual Guide / Wizard System
```text
/discuss Κύμα 1 — Φάση 6 (Interactive Contextual Guide / Wizard System · βλ. docs/FINAL_SYSTEM_ARCHITECTURE.md §7.5 & docs/PRD_v3.md §4.4):
Θέλω να σχεδιάσουμε την υλοποίηση του Interactive Contextual Guide:
1. Backend: app/guide/workflows.json (mode interactive|guide_only, allowed_roles/silos, required_modules ανά workflow & ανά step, nullable target_guide_id για off-app steps) και app/presenters/guide_presenter.py (Zero Dead UI server-side filtering + GET /api/v2/guide/catalog & GET /api/v2/guide/preflight).
2. Frontend (Vanilla ES6+): app/frontend/js/guide/guide_engine.js & guide_ui.js (Compact Bar 1-line mobile / 2-line desktop, keyboard auto-minimize, Expanded Overlay με 2 tabs μόνο όταν υπάρχουν ≥2 guides, auto-open <details>, scrollIntoView, 3-cycle Spotlight Pulse με prefers-reduced-motion, scoped localStorage resume ανά user/role/building).
3. Τα 4+1 αρχικά workflows Κύματος 1 (building_initial_setup, monthly_common_charges, tenant_move_out_in_oil, record_rent_and_receipt + accessibility_setup / tenant_pwa_install) και contract test που επαληθεύει τα data-guide-id hooks & Zero Dead UI filtering.
```

---

## 4. Κύμα 2 — Διεθνείς & Προχωρημένες Επεκτάσεις (Αφού αντικατασταθεί το Excel)

> Κάθε φάση του Κύματος 2 προσθέτει απλώς τα αντίστοιχα declarative entries (interactive ή `guide_only`) στο `app/guide/workflows.json` και τα i18n κλειδιά τους, χωρίς τροποποίηση της μηχανής του Contextual Guide.

- [ ] **Φάση 7:** Πρωτόκολλο Παράδοσης-Παραλαβής Διαχείρισης & Διαμερίσματος (`handover_engine.py`, `management_handovers`, touch signature `<canvas>` + κλειδωμένο PDF).
- [ ] **Φάση 7B:** Ownership Transfer & Inheritance Wizard (`ownership_transfers`, temporal `unit_owners`, Silo-safe projection προς `BUILDING_SILO` & αυτόματη ανάκληση delegated `property_manager` / magic links).
- [ ] **Φάση 8:** Multi-Currency (`exchange_rate`), Συνιδιοκτήτες (`unit_owners` — διανομή εσόδων ΚΑΙ επιμερισμένες πληρωμές δαπανών `payer_responsibility='owner'`), Συγκάτοικοι / Τρίτοι Πληρωτές / Παρακράτηση φόρου (`lease_payers`).
- [ ] **Φάση 8B:** Insurance Policies & Claims Dossier (`insurance_policies` με 3-Silo explicit FKs, `insurance_claims` με Ε2-neutral λογιστικό συμψηφισμό & 1-Click PDF/ZIP dossier).
- [ ] **Φάση 9:** Επιπλέον Country Packs (`es.json`, `it.json`, `de.json`, `uk.json`, `us.json`) & Dual Tax Exporters (`app/plugins/tax_exporters/`).
- [ ] **Φάση 10:** Βραχυχρόνια Μίσθωση (Airbnb iCal sync, `threshold_cap_engine.py`, Field Staff mobile view) & `compliance_scheduler_engine.py` (πιστοποιητικά, λήξεις ασφαλιστηρίων, GDPR auto-purge, `Emergency_Delegate` inactivity trigger & Break-Glass).

---

## 5. Οδηγός Επιλογής Model / Effort (Οικονομία Quota)

- **Gemini Low / Flash:** Φάση 0 (docs), `/clean-progress`, απλά boilerplate `/step` (π.χ. `types.py`, CSS tokens, απλά tests).
- **Gemini Medium (ή Sonnet):** `/discuss` & `/create-plan` για Φάσεις 1A, 1B, 1C, 3A, 3B, 4A, 4B, 4C.
- **Gemini High (ή Opus):** Μόνο για κρίσιμη αρχιτεκτονική/ασφάλεια — κυρίως **Φάσεις 2A & 2B** (IAM, 3 Data Silos, AES-256/HMAC crypto).
