# PROGRESS.md — Κύμα 1 — Φάση 5A: Bill Ingestion Schema, Quotas & 2-Tier OCR Core

> **Επιλεγμένη Αρχιτεκτονική:** Αυτόνομο hexagonal `ingestion` domain (`app/db/models/ingestion.py`, `app/domain/ingestion.py`, `IngestionRepositoryPort`/`SQLAlchemyIngestionRepository`, Alembic `0004_bill_ingestion_core.py` με `render_as_batch=True`), κρυπτογράφηση `utility_supply_accounts.identifier_config_enc` μέσω `FieldCryptoService` (`"supply_credentials"` HKDF domain), scoped SHA-256 composite index `(organization_id, scope_type, scope_id, file_sha256)` με dedup μόνο στα ενεργά statuses (`pending_review|confirmed`), atomic `ocr_monthly_quotas` (`25`/κτήριο, `15`/διαμ. + `get_monthly_quota`), RPi4 security guards (magic bytes, `<= 5 MB`, PDF/EXIF sanitization, ISO 11649 Mod 97 RF validation), και `app/plugins/ocr/` 2-Tier (`pypdf` BSD Tier 1 0-quota → `GeminiOcrProvider` via `httpx` με `mode: "NONE"` Zero Tool-Calling Sandbox / `LocalOcrProvider` graceful fallback / `DisabledOcrProvider`).
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (8 Ατομικά Βήματα)

### - [ ] Βήμα 1: FOSS Εξαρτήσεις (`httpx`, `pypdf`) & HKDF Domain `"supply_credentials"` `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Απλή ενημέρωση requirements.txt/AGENTS.md και προσθήκη νέου HKDF domain στο υπάρχον FieldCryptoService.`
- **Αρχεία:** `requirements.txt`, `AGENTS.md`, `app/iam/crypto.py`, `tests/test_iam_crypto.py`
- **Τι θα γίνει:**
  - Προσθήκη `httpx>=0.27,<1.0` (BSD) και `pypdf>=5.0,<6.0` (BSD, pure-Python) στο `requirements.txt` και εγγραφή του `pypdf` (BSD) στο `AGENTS.md §2.2`.
  - Προσθήκη dedicated HKDF domain `"supply_credentials"` στο `app/iam/crypto.py` (`_ENCRYPTION_DOMAINS`, `EncryptionDomain`) + βοηθητικές μέθοδοι `encrypt_supply_config(dict) -> str` / `decrypt_supply_config(str) -> dict` πάνω στο `MultiFernet`.
  - Προσθήκη unit tests (roundtrip, domain isolation vs `"iban"`/`"field"`, key rotation) στο `tests/test_iam_crypto.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_iam_crypto.py -v`

### - [ ] Βήμα 2: Pure Ingestion Domain Records & Επέκταση `ExpenseBill` Domain `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Καθαρά frozen/slotted domain dataclasses χωρίς framework/DB εξαρτήσεις.`
- **Αρχεία:** `app/domain/ingestion.py`, `app/domain/ledger.py`, `app/domain/__init__.py`, `tests/test_domain_types.py`
- **Τι θα γίνει:**
  - Δημιουργία `app/domain/ingestion.py` με frozen/slotted dataclasses: `UtilitySupplyAccount`, `OcrMonthlyQuota`, `OcrQuotaStatus` (`used_count`, `limit_count`, `remaining_count`), `BillIngestionJob`, default quota constants (`BUILDING_OCR_MONTHLY_LIMIT = 25`, `APARTMENT_OCR_MONTHLY_LIMIT = 15`) και `SUPPLY_ACCOUNT_AUDIT_EVENTS`.
  - Επέκταση `ExpenseBill` στο `app/domain/ledger.py` με `contract_number`, `payment_reference_code`, `ingestion_source` (default `"manual"`), `verification_status` (default `"verified"`).
  - Re-export στο `app/domain/__init__.py` και unit/purity tests στο `tests/test_domain_types.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_domain_types.py -v`

### - [ ] Βήμα 3: SQLAlchemy 2.0 Ingestion Models & Alembic Migration `0004_bill_ingestion_core.py` `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: DB-agnostic SQLAlchemy 2.0 models, CheckConstraints, composite SHA-256 index και Alembic batch migration με upgrade/downgrade parity tests.`
- **Αρχεία:** `app/db/models/ingestion.py`, `app/db/models/ledger.py`, `app/db/models/__init__.py`, `alembic/versions/0004_bill_ingestion_core.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Δημιουργία `app/db/models/ingestion.py` με 3 ORM μοντέλα: `UtilitySupplyAccount` (`identifier_config_enc`, `polling_interval_hours`, `last_status`, `consecutive_failures`), `OcrMonthlyQuota` (`UNIQUE(organization_id, scope_type, scope_id, year, month)`, non-negative checks) και `BillIngestionJob` (composite index `ix_bill_ingestion_jobs_scope_sha256(organization_id, scope_type, scope_id, file_sha256)`, `status IN ('pending_review', 'confirmed', 'discarded', 'failed')`, `expires_at`).
  - Επέκταση `ExpenseBill` στο `app/db/models/ledger.py` με `contract_number`, `payment_reference_code`, `ingestion_source` (`manual|camera_ocr|email_inbox|provider_api|import`), `verification_status` (`verified|pending_review|rejected`).
  - Δημιουργία DB-agnostic `alembic/versions/0004_bill_ingestion_core.py` (`render_as_batch=True`) και επέκταση `tests/test_db_agnostic_and_alembic.py` για `0003 <-> 0004` upgrade/downgrade & metadata parity.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_db_agnostic_and_alembic.py -v`

### - [ ] Βήμα 4: Hexagonal `IngestionRepositoryPort`, `SQLAlchemyIngestionRepository` & Ledger Mapper Sync `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Atomic quota update (UPDATE ... WHERE used_count < limit_count), scoped active-status SHA-256 dedup και αυστηρή tenant isolation.`
- **Αρχεία:** `app/repositories/ingestion_interfaces.py`, `app/repositories/_ingestion_mappers.py`, `app/repositories/ingestion_repo.py`, `app/repositories/_ledger_mappers.py`, `app/repositories/__init__.py`, `tests/test_ingestion_repo.py`
- **Τι θα γίνει:**
  - Δημιουργία `@runtime_checkable IngestionRepositoryPort` (zero SQLAlchemy/FastAPI deps) και `SQLAlchemyIngestionRepository`:
    - `utility_supply_accounts`: CRUD με `organization_id` tenant isolation.
    - `ocr_monthly_quotas`: `get_monthly_quota(organization_id, scope_type, scope_id, year, month) -> OcrQuotaStatus` (επιστρέφει default `0/25` ή `0/15` αν δεν υπάρχει εγγραφή) και atomic `consume_monthly_quota(...)` (`UPDATE ... WHERE used_count < limit_count` με race-safe insert-if-missing, επιστρέφοντας `OcrQuotaExceededError` ή `None` όταν εξαντληθεί).
    - `bill_ingestion_jobs`: CRUD, `find_active_job_by_sha256(...)` (φιλτράρει μόνο `status IN ('pending_review', 'confirmed')` ώστε να επιτρέπεται retry σε `failed`/`discarded`) & `list_expired_staging_jobs(...)`.
  - Ενημέρωση `app/repositories/_ledger_mappers.py` για τα 4 νέα πεδία του `ExpenseBill`.
  - Ολοκληρωμένα integration tests στο `tests/test_ingestion_repo.py` (tenant isolation, atomic quota cap, active-only SHA-256 dedup & retry).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_ingestion_repo.py tests/test_ledger_repo.py -v`

### - [ ] Βήμα 5: Pure Validation & RPi4 Security Guards (`app/ingestion/`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Pure-Python magic bytes, size limit, ISO 11649 Mod 97 RF validation και PDF/EXIF metadata sanitization χωρίς framework εξαρτήσεις.`
- **Αρχεία:** `app/ingestion/__init__.py`, `app/ingestion/file_guards.py`, `app/ingestion/validators.py`, `tests/test_ingestion_validators.py`
- **Τι θα γίνει:**
  - `file_guards.py`: υποχρεωτικός έλεγχος magic bytes (`%PDF-`, JPEG `FF D8 FF`, PNG `89 50 4E 47` — αγνόηση `Content-Type`), max size guard (`<= 5 MB`), SHA-256 hashing, έλεγχος/καθαρισμός ύποπτων PDF/EXIF metadata & indirect prompt-injection patterns (`receipt_file_metadata_flag`).
  - `validators.py`: μαθηματική επαλήθευση RF κωδικού (**ISO 11649 / Mod 97** country-aware), έλεγχος `due_date >= issue_date`, έλεγχος θετικού `Decimal` ποσού και δομημένα `ValidationWarning`.
  - Unit & AST purity tests στο `tests/test_ingestion_validators.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_ingestion_validators.py -v`

### - [ ] Βήμα 6: OCR Plugin Interfaces & Tier 1 Deterministic Parser (`app/plugins/ocr/`) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Καθαρό plugin contract (BaseOcrProvider) και 0-quota Tier 1 parsing για JSON/XML & text-based PDFs (ΔΕΗ/ΕΥΔΑΠ) μέσω pure-Python pypdf.`
- **Αρχεία:** `app/plugins/__init__.py`, `app/plugins/ocr/__init__.py`, `app/plugins/ocr/interfaces.py`, `app/plugins/ocr/tier1_deterministic.py`, `tests/test_ocr_tier1.py`
- **Τι θα γίνει:**
  - `interfaces.py`: αυστηρά Pydantic v2 DTOs (`ExtractedBillData`, `OcrExtractionResult`), εξαιρέσεις (`OcrError`, `OcrProviderUnavailableError`, `OcrQuotaExceededError`) και `@runtime_checkable BaseOcrProvider` (`provider_name`, `ai_ocr_enabled`, `extract(...)`).
  - `tier1_deterministic.py`: `Tier1DeterministicParser` (0 quota) για δομημένα JSON/XML και ψηφιακά PDF μέσω pure-Python `pypdf` (εξαγωγή RF κωδικού, ποσού, ημερομηνιών έκδοσης/λήξης, αριθμού συμβολαίου/παροχής ΔΕΗ & ΕΥΔΑΠ, confidence score).
  - Unit tests με συνθετικά PDF/JSON/XML στο `tests/test_ocr_tier1.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_ocr_tier1.py -v`

### - [ ] Βήμα 7: Tier 2 OCR Providers (`GeminiOcrProvider`, `LocalOcrProvider`, `DisabledOcrProvider`) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Sandboxed Gemini 2.5 Flash-Lite REST client via httpx (Zero Tool-Calling), strict JSON schema και graceful Local/Disabled fallbacks.`
- **Αρχεία:** `app/plugins/ocr/gemini_provider.py`, `app/plugins/ocr/local_provider.py`, `app/plugins/ocr/__init__.py`, `tests/test_ocr_providers.py`
- **Τι θα γίνει:**
  - `gemini_provider.py`: `GeminiOcrProvider` (Gemini 2.5 Flash-Lite via `httpx`) με ρητό `toolConfig: {"functionCallingConfig": {"mode": "NONE"}}`, strict `responseMimeType: "application/json"` + `responseSchema`, defensive system prompt κατά indirect prompt injection, timeouts & strict Pydantic validation.
  - `local_provider.py`: `LocalOcrProvider` (έλεγχος `shutil.which("tesseract")` με ασφαλές `subprocess.run` και graceful fallback για manual review χωρίς extra Python deps) + `DisabledOcrProvider` (`ai_ocr_enabled = False`).
  - Factory `create_ocr_provider(...)` στο `app/plugins/ocr/__init__.py` & unit tests με mocked `httpx.MockTransport` στο `tests/test_ocr_providers.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_ocr_providers.py -v`

### - [ ] Βήμα 8: Purity Verification, Full Test Suite & Συγχρονισμός `ARCHITECTURE.md` `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Τελικοί AST purity έλεγχοι, εκτέλεση πλήρους pytest suite και συγχρονισμός ARCHITECTURE.md.`
- **Αρχεία:** `ARCHITECTURE.md`, `tests/test_ingestion_validators.py`, `PROGRESS.md`
- **Τι θα γίνει:**
  - Επαλήθευση AST purity (zero SQLAlchemy/FastAPI imports σε `app/ingestion/`, `app/plugins/ocr/`, `app/repositories/ingestion_interfaces.py`) και τήρηση soft limit (~450 γραμμών).
  - Εκτέλεση πλήρους test suite (`python3.10.exe -m pytest -v`) — 0 αποτυχίες.
  - Πλήρης συγχρονισμός `ARCHITECTURE.md` (< 250 γραμμές) με όλα τα νέα modules, Alembic `0004` & tests της Φάσης 5A.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο Φάσης 5A).
- **Επόμενο βήμα:** Βήμα 1 (`requirements.txt`, `AGENTS.md`, `app/iam/crypto.py`, `tests/test_iam_crypto.py`, `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)]` — προσθήκη `httpx`/`pypdf` & `"supply_credentials"` HKDF domain).
