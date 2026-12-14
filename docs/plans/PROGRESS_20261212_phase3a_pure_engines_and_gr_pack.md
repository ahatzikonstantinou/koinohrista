# PROGRESS.md — Κύμα 1, Φάση 3A: Pure Engines (`app/engines/`) & Country Pack (`app/countries/gr.json`)

> **Επιλεγμένη Αρχιτεκτονική:** **Επιλογή Α** — 5 αμιγώς καθαρές stateless μηχανές (`allocation`, `billing_cycle`, `split_ledger`, `inventory_settlement`, `escrow_deposit`) με zero SQL/FastAPI/Repository imports + declarative `app/countries/gr.json` & cascade `CountryRegistry` (`has_oil_tank` guard → `ModuleDisabledError` / HTTP 400) + locale-aware προσφώνηση (`el` μόνο για ελληνική κλίση). Στο `split_ledger_engine.py`, για `payer_responsibility == "owner"` εξαιρούνται οι `bare_ownership` και το ποσό επιμερίζεται αναλογικά βάσει `ownership_share_pct` σε όλους τους ενεργούς `full_ownership` + `usufruct` (καλύπτοντας τόσο 100% όσο και μικτή επικαρπία). Δεν απαιτείται νέο Alembic migration.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (7 Ατομικά Βήματα)

### - [ ] Βήμα 1: Country Pack `gr.json` & Cascade `CountryRegistry` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Δηλωτικό JSON config, καθαρός cascade resolver και unit tests χωρίς σύνθετο state.`
- **Αρχεία:** `app/countries/__init__.py`, `app/countries/gr.json`, `app/countries/registry.py`, `tests/test_country_registry.py`
- **Τι θα γίνει:**
  - Δημιουργία `app/countries/gr.json` (zero Python logic): προεπιλογές (`EUR`, `monthly_actual`, `heating_oil_tank: true`, `closed_unit_owner_pct: 30`, `digital_stamp_duty_pct: 3.6`, `allocation_methods`), metadata για `property_identifiers` (ΚΑΕΚ, ΑΤΑΚ, Αρ. Ιδιοκτησίας), `utility_meters` (ΔΕΗ/Ρεύμα, ΕΥΔΑΠ/Νερό, Φ.Α., Ίντερνετ) και `insurance_rules` (`tax_incentive_eligible` μείωση ΕΝΦΙΑ για φυσικές καταστροφές/πυρκαγιά-σεισμό-πλημμύρα, coverage types).
  - Δημιουργία `app/countries/registry.py`: frozen `CountryPack` & `EffectiveConfig`, `CountryRegistry.load(country_code)` & `resolve(country_code, building_overrides, unit_overrides, user_locale)` με cascade για `has_oil_tank` (`building.module_overrides["has_oil_tank"]` → `country_pack`), και guard `require_module_enabled(config, module_name)` που σηκώνει `ModuleDisabledError` (με `http_status = 400`).
  - Προσθήκη unit tests στο `tests/test_country_registry.py` (φόρτωση `gr.json`, overrides cascade, `has_oil_tank=False` guard 400, metadata validation).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_country_registry.py -v`

### - [ ] Βήμα 2: Locale-Aware Προσφώνηση & Pure Engine Primitives `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Καθαρά pure helpers για Decimal rounding, exceptions και locale-aware προσφώνηση.`
- **Αρχεία:** `app/i18n_loader.py`, `app/engines/_common.py`, `app/engines/__init__.py`, `tests/test_locale_utils.py`
- **Τι θα γίνει:**
  - Επέκταση `app/i18n_loader.py` με `format_salutation(full_name, gender, lang="el")`: καλεί `greek_utils.format_salutation_accusative` **μόνο** όταν `lang == "el"`· για `en` και λοιπές γλώσσες επιστρέφει ονομαστική (`Mr. / Ms.` ή σκέτο όνομα) χωρίς ελληνική κλίση.
  - Δημιουργία `app/engines/_common.py`: ιεραρχία exceptions (`EngineError`, `ModuleDisabledError` με `http_status = 400`, `EngineValidationError` με `http_status = 422`), `quantize_money()` (`ROUND_HALF_UP`, 2 δεκαδικά), `allocate_with_largest_remainder()` (ακριβής ισοσκελισμός στο λεπτό) και `zero_if_dust()` (`|x| <= 0.01 -> 0.00`).
  - Δημιουργία `app/engines/__init__.py` με καθαρό public API (zero SQLAlchemy/FastAPI imports).
  - Επέκταση `tests/test_locale_utils.py` για `format_salutation` (`el` vs `en`) και `_common.py` rounding/dust helpers.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_locale_utils.py -v`

### - [ ] Βήμα 3: Μηχανή Κατανομής Κοινοχρήστων & Μετρητών (`allocation_engine.py`) `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Πυρήνας Decimal οικονομικών υπολογισμών (κανόνας 30%/70%, largest-remainder reconciliation & submeter deltas).`
- **Αρχεία:** `app/engines/allocation_engine.py`, `app/engines/__init__.py`, `tests/test_allocation_engine.py`
- **Τι θα γίνει:**
  - Υλοποίηση `resolve_apartment_occupancy(apartments, leases, year, month)` βάσει `docs/02_business_logic_and_formulas.md` §2.1.3 (`D_ref = date(year, month, 1)`, κατάσταση `Α`/`Κ`, `is_first_month`, display name `"(κλειστό)"`).
  - Υλοποίηση `allocate_expense(...)` για `per_mill` (με κανόνα 30%/70% κλειστών βάσει `AllocationProfileRecord.closed_unit_owner_pct`), `per_occupant`, `per_sqm`, `per_sqft`, `equal`, με exact cent reconciliation (`allocate_with_largest_remainder`) και διαχωρισμό `tenant_charge` vs `owner_charge`.
  - Υλοποίηση `allocate_natural_gas_submeter(readings)` (Φ.Α. 4ου/5ου §2.7: `Έναντι` vs `Εκκαθαριστικός` delta ωρών).
  - Εξαγωγή public API στο `app/engines/__init__.py` και πλήρη unit tests στο `tests/test_allocation_engine.py` (συμπεριλαμβανομένου παραδείγματος Ευδόξου 26 με κλειστά διαμερίσματα).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_allocation_engine.py -v`

### - [ ] Βήμα 4: Μηχανή Κύκλου Χρέωσης & Μελλοντικές Δαπάνες (`billing_cycle_engine.py`) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Σύνθετοι κανόνες validation μελλοντικών δαπανών, απλοποιημένη επανάληψη και dual billing models.`
- **Αρχεία:** `app/engines/billing_cycle_engine.py`, `app/engines/__init__.py`, `tests/test_billing_cycle_engine.py`
- **Τι θα γίνει:**
  - Υλοποίηση `validate_expense_bill(bill, reference_date)`: για μελλοντικές δαπάνες (`(billing_year, billing_month) > (ref.year, ref.month)`) επιτρέπεται `bill_date is None` (αλλιώς απαιτείται `bill_date`)· validation `reminder_start_date` (όχι μετά από `due_date` ή τέλος περιόδου, όχι πριν από `bill_date` όταν υπάρχει) + απλοποιημένη παραγωγή επαναλαμβανόμενων δαπανών χωρίς ξεχωριστό «Τίτλο Κανόνα».
  - Υλοποίηση `build_monthly_actual_statement(...)` (GR/ES/IT): συγκέντρωση `include_in_monthly_sheet=True` δαπανών σε 1 ενιαίο `CommonChargeStatement` περιόδου, σειρά εμφάνισης `general` πρώτα και μετά `heating/oil`, απόκρυψη 0% γραμμών ανά διαμέρισμα (§2.3.3).
  - Υλοποίηση `reconcile_annual_budget_advance(...)` (DE/FR/US): περιοδικές προκαταβολές vs ετήσιος απολογισμός (`actual - advances`).
  - Εξαγωγή στο `app/engines/__init__.py` και unit tests στο `tests/test_billing_cycle_engine.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_billing_cycle_engine.py -v`

### - [ ] Βήμα 5: Μηχανή Καθολικού & Γενικευμένου Υποχρέου (`split_ledger_engine.py`) `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Πυρήνας Decimal οικονομικών υπολογισμών, multi-payer/co-owner splits, μικτή επικαρπία (usufruct + full_ownership), FX & verification guards.`
- **Αρχεία:** `app/engines/split_ledger_engine.py`, `app/engines/__init__.py`, `tests/test_split_ledger_engine.py`
- **Τι θα γίνει:**
  - Υλοποίηση **Ενιαίου Instance Κοινοχρήστων Περιόδου** (κατάργηση per-bill FIFO για γενικά κοινόχρηστα → 1 consolidated `CommonChargeAssessment` ανά υπόχρεο) + διατήρηση **`specific_bill`** (`include_in_monthly_sheet=False`, `track_settlement=True`, διατήρηση `provider_paid_date` & `receipt_document_path`).
  - Υλοποίηση γενικευμένου επιμερισμού υποχρέων:
    - `payer_responsibility == "tenant"` → ενεργοί `LeasePayerRecord` (`percentage`/`fixed_amount`, `charge_category`, `grace_days`, `withholding_tax_amount`, multi-currency `exchange_rate_to_base`).
    - `payer_responsibility == "owner"` (ή κλειστό διαμέρισμα `Κ` / owner-only `specific_bill` χωρίς `lease_id`) → ενεργοί `UnitOwnerRecord` στην `on_date`, **εξαίρεση `bare_ownership`** και αναλογικός επιμερισμός βάσει `ownership_share_pct` σε `full_ownership` + `usufruct` (με `EngineValidationError` αν δεν υπάρχει ενεργός λειτουργικός δικαιούχος ή άθροισμα `<= 0`).
  - Υπολογισμός υπολοίπων & carryover (`|B_next| <= 0.01 -> 0.00`), αυστηρό guard `verification_status == "verified"` (πληρωμές `pending_review`/`rejected` δεν μειώνουν οφειλή) και λεκτικά δόσεων ενοικίου (§2.2.3).
  - Εξαγωγή στο `app/engines/__init__.py` και εκτενή unit tests στο `tests/test_split_ledger_engine.py` (συμπεριλαμβανομένων 50% `full_ownership` + 50% `usufruct` + 50% `bare_ownership`, 100% `usufruct`, co-tenants, `specific_bill`, `pending_review`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_split_ledger_engine.py -v`

### - [ ] Βήμα 6: Μηχανές Πετρελαίου & Εγγυήσεων/Αποθεματικού (`inventory_settlement_engine.py` & `escrow_deposit_engine.py`) `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Decimal FIFO/Weighted-Avg αποτίμηση πετρελαίου, αμφίδρομος υπολογισμός, What-If preview & τόκοι/εκκαθάριση εγγυήσεων.`
- **Αρχεία:** `app/engines/inventory_settlement_engine.py`, `app/engines/escrow_deposit_engine.py`, `app/engines/__init__.py`, `tests/test_inventory_and_escrow_engines.py`
- **Τι θα γίνει:**
  - `inventory_settlement_engine.py`: υποχρεωτικός έλεγχος `has_oil_tank` guard (`ModuleDisabledError` → HTTP 400), **αμφίδρομος υπολογισμός πετρελαίου** (οποιαδήποτε 2 από `liters`, `price_per_liter`, `total_cost` → υπολογίζει το 3ο) + pure **What-If** preview ανά διαμέρισμα, `cm -> liters` (`oil_cm_to_liters` ή `length * width / 1000` ή default `20 L/cm`), αποτίμηση FIFO / Weighted-Avg, ανεξάρτητη εκκαθάριση Move-Out & Move-In δεξαμενής (`TankCharge = V_rem * S_pct / 100`) & αντιστοίχιση αχρησιμοποίητων προκαταβολών.
  - `escrow_deposit_engine.py`: pure dataclasses για εγγυήσεις (`landlord | escrow_bank | government_scheme`), απλός/σύνθετος τόκος (`Mietkaution`), έλεγχος προθεσμιών συμμόρφωσης, εκκαθάριση επιστροφής εγγύησης με κρατήσεις, και υπολογισμός υπολοίπου Αποθεματικού Κτηρίου (`initial_reserve_fund` + εισφορές − αναλήψεις).
  - Εξαγωγή στο `app/engines/__init__.py` και unit tests στο `tests/test_inventory_and_escrow_engines.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_inventory_and_escrow_engines.py -v`

### - [ ] Βήμα 7: Purity Guard Tests, Πλήρης Έλεγχος Suite & Συγχρονισμός Τεκμηρίωσης `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Απλό AST purity test, εκτέλεση full pytest suite και ενημέρωση ARCHITECTURE.md / V2_TRANSITION_ROADMAP.md.`
- **Αρχεία:** `tests/test_engines_purity.py`, `ARCHITECTURE.md`, `docs/V2_TRANSITION_ROADMAP.md`
- **Τι θα γίνει:**
  - Δημιουργία `tests/test_engines_purity.py`: AST έλεγχος ότι κανένα αρχείο σε `app/engines/` και `app/countries/` δεν εισάγει `sqlalchemy`, `fastapi`, `app.repositories`, `app.iam` ή `app.db`.
  - Εκτέλεση πλήρους test suite (`python3.10.exe -m pytest -v`) και επαλήθευση 100% pass.
  - Ενημέρωση `ARCHITECTURE.md` (νέα `app/countries/` & `app/engines/` modules + νέα test suites) και σήμανση `[x]` της Φάσης 3A στο `docs/V2_TRANSITION_ROADMAP.md`.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο — Φάση 3A).
- **Επόμενο βήμα:** Βήμα 1 (`app/countries/__init__.py`, `app/countries/gr.json`, `app/countries/registry.py`, `tests/test_country_registry.py`, `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)]` — Country Pack `gr.json` & Cascade `CountryRegistry`).
