# PROGRESS.md — Κύμα 1, Φάση 1B: Clean-Slate v2 Core Schema, Domain Types & Hexagonal Repository Layer

> **Επιλεγμένη Αρχιτεκτονική:** Clean-Slate **Hexagonal / Functional Core** (μηδενική συμβατότητα προς τα πίσω με v1, άμεση οριστική διαγραφή παλιών v1 routers, `app/calculator/`, `app/models/`, `app/frontend/`, `app/importer/`, `app/pdf_generator.py` και 12 v1 test suites). Διατηρούνται μόνο τα έτοιμα v2 θεμέλια της Φάσης 1A (`app/database.py`, `app/db/types.py`, `alembic/`, `app/logging_config.py`, `app/greek_utils.py`, `app/i18n_loader.py`, `templates/pdf/`). Το νέο στρώμα δεδομένων αποτελείται από: (1) pure immutable `app/domain/` dataclasses (zero SQLAlchemy), (2) καθαρό v2 DB-agnostic SQLAlchemy 2.0 schema στο `app/db/models/` + νέο Alembic baseline `0001_v2_core_schema.py`, και (3) Ports (`typing.Protocol` στο `app/repositories/interfaces.py`) + SQLAlchemy 2.0 Adapters (`base.py`, `building_repo.py`, `ledger_repo.py`).
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (8 Ατομικά Βήματα)

### - [ ] Βήμα 1: Clean-Slate Διαγραφή v1 Κώδικα & Ελαχιστοποίηση `app/main.py` / `app/database.py` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Καθαρή αφαίρεση legacy v1 modules/tests, απλοποίηση main.py σε v2 skeleton και προετοιμασία conftest.py χωρίς παλιά imports`
- **Αρχεία:** `app/main.py`, `app/database.py`, `tests/conftest.py` (+ διαγραφή `app/routers/`, `app/calculator/`, `app/models/`, `app/frontend/`, `app/seed.py`, `app/importer/`, `app/pdf_generator.py`, `app/schemas.py`, `alembic/versions/0001_initial_schema.py` και των 12 v1 test files)
- **Τι θα γίνει:**
  - Οριστική διαγραφή όλων των v1 modules, του παλιού `alembic/versions/0001_initial_schema.py` και των 12 v1 test suites (διατηρώντας `app/database.py`, `app/db/types.py`, `alembic/` config, `app/logging_config.py`, `app/greek_utils.py`, `app/i18n_loader.py`, `templates/pdf/`, `tests/conftest.py`, `tests/test_db_agnostic_and_alembic.py`).
  - Καθαρισμός του `app/main.py` σε minimal v2 FastAPI app με lifespan (`init_database()`), logging middleware και `GET /health`.
  - Αφαίρεση των v1 ORM seed imports (`MeterType`, `SystemSetting` από `app.models`) στο `app/database.py` (το `init_database()` τρέχει μόνο `_run_alembic_upgrade_head(engine)`).
  - Καθαρισμός του `tests/conftest.py` από παλιά v1 imports/overrides ώστε να εκθέτει καθαρά fixtures (`alembic_template_db`, `db_session`, `client`).
- **Επαλήθευση:** `python3.10.exe -c "import app.main, app.database, app.db.types; print('OK')"` (επιτυχές import χωρίς v1 εξαρτήσεις).

### - [ ] Βήμα 2: Pure Immutable Domain Types (`app/domain/`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Δηλωτικά frozen dataclasses για κτήρια, μονάδες, μισθωτήρια και λογιστική καρτέλα με μηδενική εξάρτηση από SQLAlchemy`
- **Αρχεία:** `app/domain/__init__.py`, `app/domain/building.py`, `app/domain/ledger.py`
- **Τι θα γίνει:**
  - Δημιουργία frozen dataclasses (`@dataclass(frozen=True, slots=True)`) με **μηδέν** imports από `sqlalchemy` ή `fastapi`:
    - `app/domain/building.py`: `BuildingRecord` (`public_uuid`, `organization_id`, `country_code`, `base_currency`, `billing_model`, `module_overrides`, `initial_reserve_fund`, `oil_tank_length_cm`, `oil_tank_width_cm`), `ApartmentRecord` (`public_uuid`, `unit_mode`, `occupant_count`, `str_night_cap`), `UnitOwnerRecord` (`ownership_share_pct`, `ownership_type`), `AllocationProfileRecord` & `AllocationProfileShareRecord`, `LeaseRecord` (`public_uuid`, `opening_balance`, `deposit_amount`), `LeasePayerRecord` (`payer_role`, `charge_category`, `split_type`, `split_value`), `OilTankBalanceRecord`, `OilPurchaseRecord`.
    - `app/domain/ledger.py`: `CommonChargeStatementRecord` (ενιαίο instance κοινοχρήστων περιόδου `(building_id, year, month)`, `status`), `CommonChargeAssessmentRecord` (1 ενιαία χρέωση ανά `lease_payer_id` ή `unit_owner_id`), `ExpenseBillRecord` (`payer_responsibility`, `include_in_monthly_sheet`, `track_settlement`, `bill_date` nullable για μελλοντικές δαπάνες, `reminder_start_date`, `provider_paid_date`, `receipt_document_path`, multi-currency fields), `PaymentRecord` (γενικευμένος υπόχρεος `lease_payer_id` / `unit_owner_id`, multi-currency, `withholding_tax_amount`, `verification_status`), `PaymentAllocationRecord` (`common_charge_assessment_id` ή `expense_bill_id` για `specific_bill`).
  - Re-exports στο `app/domain/__init__.py`.
- **Επαλήθευση:** `python3.10.exe -c "import app.domain; print('OK')"` (και έλεγχος ότι το `sqlalchemy` δεν υπάρχει στο `sys.modules` μετά το import του `app.domain`).

### - [ ] Βήμα 3: Καθαρό v2 SQLAlchemy 2.0 Core Schema (`app/db/models/`) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Σχεδίαση καθαρών DB-agnostic SQLAlchemy 2.0 ORM μοντέλων (Mapped/mapped_column) με foreign keys, constraints και custom types για SQLite & PostgreSQL`
- **Αρχεία:** `app/db/models/__init__.py`, `app/db/models/building.py`, `app/db/models/ledger.py`
- **Τι θα γίνει:**
  - Ορισμός όλων των v2 core ORM μοντέλων με SQLAlchemy 2.0 `Mapped[]` / `mapped_column()`, `MoneyDecimal`, `UTCDateTime`, `UUIDString`, `sa.JSON` και `Base` από `app.database`:
    - `app/db/models/building.py`: `Building`, `Apartment`, `UnitOwner`, `AllocationProfile`, `AllocationProfileShare`, `Lease`, `LeasePayer`, `OilTankBalance`, `OilPurchase`.
    - `app/db/models/ledger.py`: `CommonChargeStatement`, `CommonChargeAssessment`, `ExpenseBill`, `Payment`, `PaymentAllocation`.
  - Προσθήκη `public_uuid: Mapped[str]` (`UUIDString`, unique, indexed, default UUIDv4) και `organization_id: Mapped[int | None]` (indexed, έτοιμο για σύνδεση με `iam_organizations` στη Φάση 2A) στους βασικούς domain πίνακες.
  - Καθαρά `CheckConstraint` / `UniqueConstraint` (π.χ. μοναδικό `(building_id, year, month)` στο `common_charge_statements`) μέσω `NAMING_CONVENTION`.
  - Re-exports στο `app/db/models/__init__.py`.
- **Επαλήθευση:** `python3.10.exe -c "import app.db.models; from app.database import Base; print(len(Base.metadata.tables))"`

### - [ ] Βήμα 4: Καθαρό Alembic Baseline (`0001_v2_core_schema.py`) & Ενημέρωση DB/Alembic Tests `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Σύνδεση alembic/env.py με app.db.models, autogenerate v2 baseline migration και προσαρμογή υπαρχόντων Alembic/types tests`
- **Αρχεία:** `alembic/env.py`, `alembic/versions/0001_v2_core_schema.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Ενημέρωση του `alembic/env.py` ώστε να κάνει `import app.db.models` αντί για `import app.models`.
  - Παραγωγή του νέου καθαρού baseline migration `alembic/versions/0001_v2_core_schema.py` (`alembic revision --autogenerate -m "v2_core_schema" --rev-id 0001`).
  - Ενημέρωση του `tests/test_db_agnostic_and_alembic.py` ώστε να ελέγχει τα νέα v2 μοντέλα (`app.db.models`), το `MoneyDecimal`/`UTCDateTime`/`UUIDString` coverage σε όλους τους πίνακες, το `alembic upgrade head -> check -> downgrade base -> upgrade head` και το 100% metadata parity.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_db_agnostic_and_alembic.py -v`

### - [ ] Βήμα 5: Repository Ports (`interfaces.py`) & Generic `BaseRepository` (`base.py`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Ορισμός typing.Protocol συμβολαίων (Hexagonal Ports) και DB-agnostic SQLAlchemy 2.0 BaseRepository χωρίς legacy db.query()`
- **Αρχεία:** `app/repositories/__init__.py`, `app/repositories/interfaces.py`, `app/repositories/base.py`
- **Τι θα γίνει:**
  - `app/repositories/interfaces.py`: Ορισμός `@runtime_checkable` `BuildingRepositoryPort(Protocol)` και `LedgerRepositoryPort(Protocol)` με καθαρά method signatures που δέχονται/επιστρέφουν μόνο `app/domain/` dataclasses & primitives (zero SQLAlchemy types).
  - `app/repositories/base.py`: `BaseRepository(Generic[ModelT])` πάνω σε SQLAlchemy 2.0 `Session` με `select()`, `get_by_id()`, `get_by_uuid()`, `list_all()`, `add()`, `flush()`, `delete()` (απαγόρευση `db.query()` και raw SQL).
  - Αρχικά re-exports στο `app/repositories/__init__.py`.
- **Επαλήθευση:** `python3.10.exe -c "import app.repositories.interfaces, app.repositories.base; print('OK')"`

### - [ ] Βήμα 6: Υλοποίηση `BuildingRepository` (`building_repo.py`) & Tests `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: SQLAlchemy 2.0 adapter για κτήρια, διαμερίσματα, συνιδιοκτήτες, προφίλ, μισθωτήρια και πετρέλαιο με στοχευμένα integration tests`
- **Αρχεία:** `app/repositories/building_repo.py`, `tests/test_building_repo.py`
- **Τι θα γίνει:**
  - Υλοποίηση `SQLAlchemyBuildingRepository(BaseRepository[Building])` που ικανοποιεί το `BuildingRepositoryPort`:
    - CRUD & lookup με `public_uuid` (και προαιρετικό `organization_id` tenant-isolation filter) για `Building`, `Apartment`, `UnitOwner`, `AllocationProfile` (+ `shares` με `selectinload`), `Lease` (+ `get_active_leases_for_building`, `LeasePayer`), `OilTankBalance` και `OilPurchase`.
    - Μετατροπή ORM → immutable `app/domain/building.py` records σε κάθε read/create μέθοδο (καμία διαρροή ORM session/lazy-load state).
  - Δημιουργία `tests/test_building_repo.py` (protocol conformance check, CRUD/filtering, `organization_id` isolation, eager loading χωρίς N+1, immutability assertions).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_building_repo.py -v`

### - [ ] Βήμα 7: Υλοποίηση `LedgerRepository` (`ledger_repo.py`) & Tests `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: SQLAlchemy 2.0 adapter για ενιαίο instance κοινοχρήστων περιόδου, ειδικές δαπάνες specific_bill, μελλοντικές δαπάνες και multi-payer πληρωμές με integration tests`
- **Αρχεία:** `app/repositories/ledger_repo.py`, `tests/test_ledger_repo.py`
- **Τι θα γίνει:**
  - Υλοποίηση `SQLAlchemyLedgerRepository(BaseRepository[ExpenseBill])` που ικανοποιεί το `LedgerRepositoryPort`:
    - `CommonChargeStatement` & `CommonChargeAssessment` (get/create ανά `(building_id, year, month)`, list assessments ανά statement ή υπόχρεο `lease_payer_id`/`unit_owner_id`, update status).
    - `ExpenseBill` (create/get/list για γενικές δαπάνες περιόδου vs `specific_bill` ειδικής παρακολούθησης, μελλοντικές δαπάνες με nullable `bill_date` & `reminder_start_date`, `provider_paid_date` & `receipt_document_path`).
    - `Payment` & `PaymentAllocation` (καταχώρηση πληρωμής ενοίκου/συγκάτοικου ή συνιδιοκτήτη με multi-currency/withholding fields, εξόφληση assessment ή `specific_bill`, και υπολογισμός ανεξόφλητων υπολοίπων μέσω SQLAlchemy aggregates).
  - Δημιουργία `tests/test_ledger_repo.py` (protocol conformance, ενιαίο statement περιόδου, `specific_bill` isolation, future bills με `bill_date=None`, συνιδιοκτήτες χωρίς `lease_id`, multi-currency precision `Decimal`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_ledger_repo.py -v`

### - [ ] Βήμα 8: Συγχρονισμός `ARCHITECTURE.md`, `V2_TRANSITION_ROADMAP.md` & Full Test Suite `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Μηχανική ενημέρωση τεκμηρίωσης αρχιτεκτονικής, re-exports και τελική εκτέλεση όλης της test suite`
- **Αρχεία:** `app/repositories/__init__.py`, `ARCHITECTURE.md`, `docs/V2_TRANSITION_ROADMAP.md`
- **Τι θα γίνει:**
  - Ολοκλήρωση re-exports στο `app/repositories/__init__.py` (`BuildingRepositoryPort`, `LedgerRepositoryPort`, `BaseRepository`, `SQLAlchemyBuildingRepository`, `SQLAlchemyLedgerRepository`).
  - Πλήρης ενημέρωση του `ARCHITECTURE.md` ώστε να αποτυπώνει το νέο Clean-Slate v2 δέντρο αρχείων, τους v2 πίνακες (`app/db/models/`), τα pure domain types (`app/domain/`) και το Hexagonal Repository layer (`app/repositories/`).
  - Τσεκάρισμα της Φάσης 1B `[x]` στο `docs/V2_TRANSITION_ROADMAP.md`.
  - Εκτέλεση ολόκληρης της test suite (`python3.10.exe -m pytest -v`) και επαλήθευση 0 errors / 0 warnings.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο Φάσης 1B — Clean-Slate v2).
- **Επόμενο βήμα:** Βήμα 1 (`app/main.py`, `app/database.py`, `tests/conftest.py` + διαγραφή v1 modules, `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)]` — Clean-Slate διαγραφή v1 κώδικα και ελαχιστοποίηση entrypoints).
