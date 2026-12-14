# PROGRESS.md — Κύμα 1, Φάση 1A: DB-Agnostic Types & Alembic Setup (Clean-Slate)

> **Επιλεγμένη Αρχιτεκτονική:** Clean-Slate Επιλογή 1 — κατάργηση legacy SQLite in-place migrations (`migrations_core.py`, `migrations_supplies.py`), εισαγωγή DB-agnostic custom types (`MoneyDecimal`, `UTCDateTime`, `UUIDString`) σε όλους τους 30 πίνακες του `models.py` με `MetaData(naming_convention=...)`, ανάγνωση `DATABASE_URL` στο `app/database.py` (SQLite WAL/FK pragmas μόνο όταν `dialect.name == "sqlite"`), και Alembic (`render_as_batch=True`) ως Single Source of Truth για το σχήμα και το session-level template DB των tests.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (7 Ατομικά Βήματα)

### - [ ] Βήμα 1: Δημιουργία `app/db/types.py` (DB-Agnostic Custom Types) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Καθαρή υλοποίηση SQLAlchemy TypeDecorator τύπων (MoneyDecimal, UTCDateTime, UUIDString) με unit tests σε 2 νέα αρχεία`
- **Αρχεία:** `app/db/types.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Δημιουργία `app/db/types.py` με `cache_ok = True` σε κάθε `TypeDecorator`:
    - `MoneyDecimal(precision=14, scale=4)` (`TypeDecorator` πάνω σε `Numeric`, εξαναγκάζει επιστροφή `Decimal` και round-trip με `int`/`str`/`float`/`Decimal` χωρίς απώλεια ακρίβειας).
    - `UTCDateTime` (`TypeDecorator` πάνω σε `DateTime(timezone=True)`, αποθηκεύει UTC, μετατρέπει naive `datetime` εισόδου σε UTC, και επιστρέφει πάντα timezone-aware UTC `datetime` τόσο σε SQLite όσο και σε PostgreSQL).
    - `UUIDString` (`TypeDecorator` πάνω σε `String(36)`, επικυρώνει και κανονικοποιεί `uuid.UUID` σε lowercase string 36 χαρακτήρων).
  - Δημιουργία αρχικών unit tests στο `tests/test_db_agnostic_and_alembic.py` για round-trip των 3 τύπων σε SQLite + DDL compilation check για SQLite & PostgreSQL dialects.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_db_agnostic_and_alembic.py -v`

### - [ ] Βήμα 2: Αποσύνδεση legacy helper `_match_utility_supply_name` `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Απλή μηχανική μεταφορά pure Python helper συνάρτησης και ενημέρωση 1 import test`
- **Αρχεία:** `app/importer/legacy.py`, `tests/test_importer.py`
- **Τι θα γίνει:**
  - Μεταφορά της `_match_utility_supply_name(description: str | None) -> str` (και τυχόν helper κανονικοποίησης τονισμού που χρησιμοποιεί) από το `app/db/migrations_supplies.py` μέσα στο `app/importer/legacy.py`, αφαιρώντας το `from app.database import _match_utility_supply_name`.
  - Ενημέρωση του `test_match_utility_supply_name_priority_and_accents` στο `tests/test_importer.py` ώστε να κάνει import από `app.importer.legacy`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_importer.py -k "match_utility_supply_name" -v`

### - [ ] Βήμα 3: DB-Agnostic `app/database.py` & Διαγραφή Legacy Migrations `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Ανακατασκευή engine factory, dialect-guarded SQLite PRAGMA listener, MetaData naming_convention, ORM seed και ασφαλής διαγραφή ~1.380 γραμμών legacy SQLite migrations`
- **Αρχεία:** `app/database.py`, `app/db/migrations_core.py` *(διαγραφή)*, `app/db/migrations_supplies.py` *(διαγραφή)*
- **Τι θα γίνει:**
  - Ενημέρωση `app/database.py`:
    - Ανάγνωση `DATABASE_URL` από `os.getenv("DATABASE_URL")` με fallback `f"sqlite:///{DATABASE_PATH.as_posix()}"`.
    - Υποστήριξη `create_db_engine(url: str)`: για SQLite προσθέτει `connect_args={"check_same_thread": False}` + `pool_pre_ping=True`, ενώ για PostgreSQL/MySQL χρησιμοποιεί connection pooling (`pool_pre_ping=True`, `pool_size`, `max_overflow`).
    - Ο `@event.listens_for(Engine, "connect")` (`configure_sqlite`) ελέγχει **πρώτα** `getattr(connection_record, "dialect", None)` / `engine` ή dialect name (`isinstance` / cursor probe / engine listener ανά instance ή `if dbapi_connection.__class__.__module__.startswith("sqlite3"):`) — καλύτερα listener με `dialect.name == "sqlite"` (μέσω `attach_sqlite_pragmas(eng)` ή ελέγχου `dbapi_connection` module + `PRAGMA` μόνο σε SQLite engines), ώστε να μην εκτελείται ποτέ `PRAGMA` σε non-SQLite connections.
    - Ορισμός `NAMING_CONVENTION` στο `Base.metadata = MetaData(naming_convention=...)` (`ix`, `uq`, `ck`, `fk`, `pk`) συμβατό με τα υπάρχοντα named constraints στο `models.py`.
    - Αντικατάσταση των raw SQL `INSERT OR IGNORE` στο `init_database()` με DB-agnostic SQLAlchemy ORM queries (έλεγχος ύπαρξης `MeterType` και `SystemSetting` μέσω `SessionLocal`).
    - Αφαίρεση `run_migrations()`, `_migrate_open_banking`, `_match_utility_supply_name` από `__all__` και διαγραφή των `app/db/migrations_core.py` και `app/db/migrations_supplies.py`.
    - *(Προσωρινή διατήρηση `Base.metadata.create_all(bind=engine)` στο `init_database()` μέχρι το Βήμα 5 που μπαίνει το `alembic upgrade head`.)*
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_calculations_and_api.py -v`

### - [ ] Βήμα 4: Αναβάθμιση τύπων στο `app/models/models.py` & UTC-aware `completed_at` `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Καθολική μετάβαση των 30 ORM πινάκων σε MoneyDecimal και UTCDateTime με συγχρονισμό aware datetime σε routers`
- **Αρχεία:** `app/models/models.py`, `app/routers/planning.py`, `app/routers/shared_supply_bills.py`
- **Τι θα γίνει:**
  - Στο `app/models/models.py`:
    - Αντικατάσταση `MONEY_2` (`Numeric(10, 2)`) με `MoneyDecimal(14, 4)` (ή `MoneyDecimal(14, 4)` alias για ποσά και διατήρηση `MoneyDecimal(8, 4)` / `MoneyDecimal(14, 4)` για ποσοστά/τιμές μονάδας — χρήση `MoneyDecimal` από `app.db.types`).
    - Αντικατάσταση όλων των `DateTime` στηλών (`DocumentTemplate.updated_at`, `BankConnection.consent_expires_at/last_synced_at/created_at`, `BankTransaction.created_at`, `PaymentBillAllocation.created_at`, `RecurringExpenseRule.created_at`, `MaintenanceTask.created_at/completed_at`) με `UTCDateTime`.
    - Αντικατάσταση `default=func.now()` με `default=lambda: datetime.now(timezone.utc)` (μαζί με `server_default=func.current_timestamp()`) όπου ενδείκνυται για συμβατότητα SQLite/PostgreSQL.
  - Στα `app/routers/planning.py` και `app/routers/shared_supply_bills.py`: αντικατάσταση `datetime.now()` με `datetime.now(timezone.utc)` κατά την ενημέρωση του `completed_at`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_planning_and_dashboard.py tests/test_leases_and_oil.py -v`

### - [ ] Βήμα 5: Εγκατάσταση & Ρύθμιση Alembic (`render_as_batch=True`) & Baseline Migration `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Προσθήκη alembic στο requirements.txt, configuration με δυναμικό DATABASE_URL & render_as_batch=True, autogenerated baseline 30 πινάκων και σύνδεση με init_database()`
- **Αρχεία:** `requirements.txt`, `alembic.ini`, `alembic/env.py`, `alembic/versions/0001_initial_schema.py`, `app/database.py`
- **Τι θα γίνει:**
  - Προσθήκη `alembic>=1.13,<2.0` στο `requirements.txt` (και εγκατάσταση στο `.venv` αν λείπει).
  - Δημιουργία `alembic.ini` και `alembic/` (`script.py.mako`, `env.py`) με:
    - Δυναμική ανάγνωση `DATABASE_URL` από `app.database.DATABASE_URL` (ή `config.get_main_option("sqlalchemy.url")` override).
    - `target_metadata = Base.metadata` (με import του `app.models`).
    - `render_as_batch=True` και `compare_type=True` τόσο σε `run_migrations_offline` όσο και σε `run_migrations_online`.
  - Παραγωγή clean baseline migration `alembic/versions/0001_initial_schema.py` για όλους τους 30 πίνακες (`alembic revision --autogenerate -m "initial_schema"`).
  - Ενημέρωση `init_database()` στο `app/database.py` ώστε να τρέχει `alembic upgrade head` (μέσω Alembic programmatic API `command.upgrade(cfg, "head")`, χρησιμοποιώντας `Path(__file__).resolve().parent.parent / "alembic.ini"`).
- **Επαλήθευση:** `python3.10.exe -m alembic upgrade head` (σε temp SQLite) & `python3.10.exe -m pytest tests/test_db_agnostic_and_alembic.py -v`

### - [ ] Βήμα 6: Alembic-Backed Test Harness & Καθαρισμός Obsolete Migration Tests `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Μετάβαση conftest.py σε session-level Alembic template DB (shutil.copy2) και αφαίρεση tests που αφορούσαν τα διαγραμμένα legacy migrations`
- **Αρχεία:** `tests/conftest.py`, `tests/test_open_banking.py`, `tests/test_schema_models.py`
- **Τι θα γίνει:**
  - Στο `tests/conftest.py`: δημιουργία session-scoped fixture που χτίζει μία φορά το template SQLite αρχείο μέσω `alembic upgrade head` (με `attach_sqlite_pragmas`/SQLite listener) και αντιγράφει (`shutil.copy2`) το template στο `tmp_path` κάθε test (χωρίς `_migrate_open_banking` ή `Base.metadata.create_all`).
  - Στο `tests/test_open_banking.py`: αφαίρεση του obsolete import/κλήσης `_migrate_open_banking` (οι πίνακες `bank_connections`/`bank_transactions` δημιουργούνται πλέον από το baseline Alembic migration).
  - Στο `tests/test_schema_models.py`: αφαίρεση/ενημέρωση των legacy `run_migrations()` test cases (lines ~603, ~821, ~901) ώστε να ελέγχουν το καθαρό ORM σχήμα 30 πινάκων και τους νέους DB-agnostic τύπους.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_open_banking.py tests/test_schema_models.py -v`

### - [ ] Βήμα 7: Πλήρη Tests Alembic/Types, `ARCHITECTURE.md` & Full Test Suite Run `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Επαλήθευση upgrade/downgrade/metadata parity, UTC προσαρμογή στο test_importer.py, συγχρονισμός ARCHITECTURE.md και εκτέλεση όλης της σουίτας`
- **Αρχεία:** `tests/test_db_agnostic_and_alembic.py`, `tests/test_importer.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Επέκταση `tests/test_db_agnostic_and_alembic.py`:
    - Έλεγχος `alembic upgrade head` -> `alembic downgrade base` -> `alembic upgrade head` σε temp SQLite DB.
    - Έλεγχος 100% parity ανάμεσα στο migrated Alembic schema και το `Base.metadata` (30 πίνακες, στήλες, constraints).
    - Έλεγχος ότι `configure_sqlite` εκτελεί PRAGMAs **μόνο** όταν `dialect.name == "sqlite"` (mock/non-sqlite check) και ότι `DATABASE_URL` env override λειτουργεί.
  - Προσαρμογή τυχόν naive `datetime` assertion (π.χ. `task.completed_at` με `timezone.utc`) στο `tests/test_importer.py`.
  - Ενημέρωση του `ARCHITECTURE.md` (προσθήκη `alembic/`, `app/db/types.py`, αφαίρεση `migrations_core.py`/`migrations_supplies.py`, ενημέρωση περιγραφής `app/database.py` & `tests/`).
  - Εκτέλεση ολόκληρης της test suite (`python3.10.exe -m pytest -v`) ως τελική επαλήθευση της Φάσης 1A.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο — Κύμα 1, Φάση 1A).
- **Επόμενο βήμα:** Βήμα 1 (`app/db/types.py`, `tests/test_db_agnostic_and_alembic.py`, `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)]` — Δημιουργία `MoneyDecimal`, `UTCDateTime`, `UUIDString` και unit tests).
