# PROGRESS.md — Κύμα 1, Φάση 2B: SiloPolicyEngine, IBAN Crypto & Append-Only Audit Logs

> **Επιλεγμένη Αρχιτεκτονική (Επιλογή 1):** Pure decoupled `SiloPolicyEngine` (`app/iam/policy_engine.py`, zero FastAPI/SQLAlchemy imports) με FastAPI `require_silo_access(...)` που επιστρέφει αυστηρά `404 Not Found` (Zero Enumeration), `app/iam/crypto.py` με `MultiFernet` + HKDF-SHA256 domain separation (AES-256 Fernet & HMAC-SHA256 IBAN Lock), και DB-agnostic append-only `iam_audit_logs` (ORM `before_update`/`before_delete` guards + append-only Repository) μαζί με στήλες IBAN crypto σε `buildings`/`unit_owners` σε ένα καθαρό Alembic migration `0003`.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (8 Ατομικά Βήματα)

### - [ ] Βήμα 1: `app/iam/crypto.py` (MultiFernet AES-256 + HKDF HMAC IBAN Lock) & `requirements.txt` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Αυτοτελές pure-Python crypto module (<250 γρ.) με cryptography (MultiFernet + HKDF + HMAC) και unit tests.`
- **Αρχεία:** `requirements.txt`, `app/iam/crypto.py`, `tests/test_iam_crypto.py`
- **Τι θα γίνει:**
  - Προσθήκη `cryptography>=43.0,<46.0` στο `requirements.txt` (και εγκατάσταση στο `python3.10.exe` περιβάλλον αν δεν υπάρχει ήδη).
  - Υλοποίηση `app/iam/crypto.py` (zero SQLAlchemy/FastAPI imports): `CryptoConfigurationError`, `CryptoDecryptionError`, `FieldCryptoService` με υποστήριξη πολλαπλών master keys (`KOINOHRISTA_MASTER_KEY`, comma-separated για zero-downtime rotation), HKDF-SHA256 domain separation για `MultiFernet` encryption (IBAN, ΑΦΜ, `totp_secret_enc`) και `HMAC-SHA256` IBAN Lock (`normalize_iban`, `encrypt_iban`, `decrypt_iban`, `compute_iban_hmac`, `verify_iban_hmac` με `hmac.compare_digest`, `mask_iban`, `rotate_token`, `get_field_crypto_service`).
  - Δημιουργία `tests/test_iam_crypto.py` (round-trip IBAN/ΑΦΜ, normalization, HMAC tamper detection, key rotation, error handling, zero framework imports).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_iam_crypto.py -v`

### - [ ] Βήμα 2: `IamAuditLog` Domain Record & ORM Model με Append-Only Immutability Guards `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Δηλωτικό domain dataclass + SQLAlchemy 2.0 model και ORM event guards για append-only συμπεριφορά.`
- **Αρχεία:** `app/domain/iam.py`, `app/domain/__init__.py`, `app/db/models/iam.py`, `app/db/models/__init__.py`
- **Τι θα γίνει:**
  - Προσθήκη frozen/slotted `IamAuditLogRecord` στο `app/domain/iam.py` (πεδία: `id`, `organization_id`, `actor_user_id`, `actor_magic_link_id`, `ip_address`, `action`, `entity_type`, `entity_uuid`, `old_value_json`, `new_value_json`, `created_at`) και export από `app/domain/__init__.py`.
  - Προσθήκη `IamAuditLog` ORM model (`__tablename__ = "iam_audit_logs"`) στο `app/db/models/iam.py` με FKs (`organization_id` `CASCADE`, `actor_user_id` `SET NULL`, `actor_magic_link_id` `SET NULL`), indices και export από `app/db/models/__init__.py`.
  - Προσθήκη `AuditLogImmutableError` και DB-agnostic SQLAlchemy ORM event listeners (`before_update`, `before_delete` στο `IamAuditLog`) που αποτρέπουν κάθε μεταβολή ή διαγραφή εγγραφών audit log.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_domain_types.py -v`

### - [ ] Βήμα 3: IBAN Crypto Columns (`buildings`, `unit_owners`) & Alembic Migration `0003_security_audit_and_crypto.py` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Καθαρό προσθετικό Alembic migration (render_as_batch=True) και schema parity tests χωρίς μετατροπή παλαιών δεδομένων.`
- **Αρχεία:** `app/domain/building.py`, `app/db/models/building.py`, `alembic/versions/0003_security_audit_and_crypto.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Προσθήκη `iban_encrypted: str | None` και `iban_hmac: str | None` στα `Building` (ORM & `BuildingRecord`), καθώς και `payout_iban_encrypted: str | None` και `payout_iban_hmac: str | None` στα `UnitOwner` (ORM & `UnitOwnerRecord`).
  - Δημιουργία DB-agnostic Alembic migration `alembic/versions/0003_security_audit_and_crypto.py` (revision από `0002_iam_foundation`): δημιουργία πίνακα `iam_audit_logs` + προσθήκη των 4 crypto στηλών σε `buildings` και `unit_owners` με `batch_alter_table`.
  - Ενημέρωση `tests/test_db_agnostic_and_alembic.py` για 21 ORM models, `0002 <-> 0003` upgrade/downgrade parity, και έλεγχο `AuditLogImmutableError` σε `UPDATE`/`DELETE`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_db_agnostic_and_alembic.py -v`

### - [ ] Βήμα 4: Append-Only Audit Logs στο `IAMRepositoryPort` & `SQLAlchemyIAMRepository` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Προσθήκη 2 append-only repository μεθόδων και mapper ακολουθώντας το υπάρχον Hexagonal pattern.`
- **Αρχεία:** `app/repositories/iam_interfaces.py`, `app/repositories/_iam_mappers.py`, `app/repositories/iam_repo.py`
- **Τι θα γίνει:**
  - Προσθήκη μόνο append-only μεθόδων στο `IAMRepositoryPort`: `append_audit_log(record: IamAuditLogRecord) -> IamAuditLogRecord` και `list_audit_logs(organization_id: int, *, entity_type: str | None = None, entity_uuid: str | None = None, action: str | None = None, actor_user_id: int | None = None, limit: int = 100) -> list[IamAuditLogRecord]` (χωρίς `update`/`delete` μεθόδους).
  - Προσθήκη mappers στο `app/repositories/_iam_mappers.py` και υλοποίηση στο `SQLAlchemyIAMRepository` (`app/repositories/iam_repo.py`) με αυστηρό `organization_id` tenant isolation.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_repositories_base.py -v`

### - [ ] Βήμα 5: `BuildingRepository` IBAN Crypto Mapping & Repository Tests (IAM Audit + Building IBAN) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Στοχευμένη ενημέρωση mappers και integration tests για τα νέα πεδία και το append-only audit repository.`
- **Αρχεία:** `app/repositories/_building_mappers.py`, `tests/test_iam_repo.py`, `tests/test_building_repo.py`
- **Τι θα γίνει:**
  - Ενημέρωση `_building_mappers.py` ώστε `Building` (`iban_encrypted`, `iban_hmac`) και `UnitOwner` (`payout_iban_encrypted`, `payout_iban_hmac`) να χαρτογραφούνται πλήρως σε create/read/update.
  - Προσθήκη integration tests στο `tests/test_iam_repo.py` για `append_audit_log`, `list_audit_logs` (φίλτρα, tenant isolation, απουσία update/delete στο port) και επιβεβαίωση immutability guard.
  - Προσθήκη integration tests στο `tests/test_building_repo.py` για αποθήκευση/ανάγνωση/ενημέρωση `iban_encrypted`/`iban_hmac` και `payout_iban_encrypted`/`payout_iban_hmac`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_iam_repo.py tests/test_building_repo.py -v`

### - [ ] Βήμα 6: Pure `SiloPolicyEngine` Core (`BUILDING_SILO`, `OWNERSHIP_SILO`, `TENANCY_SILO`, `property_manager`, Insurance XOR) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Κρίσιμη λογική εξουσιοδότησης με πολλούς ρόλους, 3 σιλό, usufruct/bare_ownership, magic links και Zero Enumeration invariants.`
- **Αρχεία:** `app/iam/interfaces.py`, `app/iam/policy_engine.py`, `app/iam/__init__.py`
- **Τι θα γίνει:**
  - Προσθήκη `SiloAccessDeniedError` στο `app/iam/interfaces.py` (pure exception, zero FastAPI/SQLAlchemy).
  - Υλοποίηση pure `SiloPolicyEngine` στο `app/iam/policy_engine.py` (εξαρτάται μόνο από `IAMRepositoryPort` και `BuildingRepositoryPort`, <450 γρ.):
    - Enums/DTOs: `DataSilo` (`BUILDING_SILO`, `OWNERSHIP_SILO`, `TENANCY_SILO`), `AccessMode` (`READ`, `WRITE`), `PolicyTarget` (`building_uuid`, `apartment_uuid`, `lease_uuid`), `InsuranceScopeTarget` (`building_id`, `apartment_id`, `lease_id`), `PolicyDecision` (`silo`, `mode`, `effective_role`, `is_read_only`, `via_break_glass`, `delegation_uuid`).
    - Κανόνες 3 Σιλό & Zero Enumeration:
      - `BUILDING_SILO`: `building_admin` (R/W), `unit_owner`/`co_owner` (Read-Only στα κτήρια των διαμερισμάτων τους), scoped `field_staff`/`accountant`.
      - `OWNERSHIP_SILO`: `unit_owner`/`co_owner` (R/W για `full_ownership` & `usufruct`, Read-Only για `bare_ownership`), unit-scoped `property_manager` (`scope_type='unit'`, `granted_by_user_id IS NOT NULL`, ενεργός/μη ανακλημένος -> R/W ή Read-Only βάσει `is_read_only`). Για `building_admin` -> `SiloAccessDeniedError`.
      - `TENANCY_SILO`: `tenant` (στο δικό του `lease`), `unit_owner`/`co_owner`/delegated `property_manager` (**αυστηρά Read-Only** για τα κοινόχρηστα του ενοίκου τους — ποτέ `WRITE`). Διασταυρούμενη πρόσβαση -> `SiloAccessDeniedError`.
    - Αυστηρό bounding για `ActorContext.is_magic_link=True` βάσει `magic_link_scope` (`scope_type`, `scope_id`, `permissions`).
    - Pure helper `resolve_insurance_silo(building_id, apartment_id, lease_id)` που επιβάλλει ακριβώς 1 non-null FK (XOR) -> δρομολογεί στο αντίστοιχο σιλό (`BUILDING_SILO` / `OWNERSHIP_SILO` / `TENANCY_SILO`) και απορρίπτει διασταυρούμενη ή άκυρη πρόσβαση με `SiloAccessDeniedError`.
  - Export των νέων συμβόλων από `app/iam/__init__.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_iam_auth.py -v`

### - [ ] Βήμα 7: Break-Glass Policy Evaluation, Υποχρεωτικό Audit Logging & Πλήρες Test Matrix `SiloPolicyEngine` `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Ασφάλεια Break-Glass κληρονομικότητας, υποχρεωτική καταγραφή audit και εκτεταμένο matrix integration tests.`
- **Αρχεία:** `app/iam/policy_engine.py`, `app/iam/break_glass.py`, `tests/test_silo_policy_engine.py`
- **Τι θα γίνει:**
  - Ενσωμάτωση Break-Glass policy στο `SiloPolicyEngine`: αναγνώριση **μόνο** `iam_emergency_delegations` με `status == 'active'` για `(organization_id, scope_type, scope_id)`, κληρονόμηση αποτελεσματικής πρόσβασης του `grantor_user_id` και υποχρεωτική εγγραφή `IamAuditLogRecord` μέσω `IAMRepositoryPort.append_audit_log(...)` (με `action='break_glass_access'`, `ip_address`, target metadata) σε κάθε Break-Glass πρόσβαση.
  - Προσθήκη αυτόματης καταγραφής `iam_audit_logs` στις μεταβάσεις κατάστασης του `BreakGlassService` (`trigger`, `activate`, `revoke`, `expire`).
  - Δημιουργία `tests/test_silo_policy_engine.py` που καλύπτει όλο το matrix: 3 Silos, `building_admin` blocked σε `OWNERSHIP_SILO`, `unit_owner` Read-Only σε `BUILDING_SILO` & `TENANCY_SILO` (blocked σε write), `usufruct` vs `bare_ownership`, unit-scoped `property_manager` (ενεργός vs ανακλημένος vs λάθος unit), Magic Links, Break-Glass (`inactive`/`pending_grace`/`revoked`/`expired` blocked, `active` allowed + audit log created), 3-Silo `insurance_policies` XOR, cross-org isolation και zero FastAPI/SQLAlchemy imports.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_silo_policy_engine.py tests/test_iam_auth.py -v`

### - [ ] Βήμα 8: FastAPI `require_silo_access` (404 Zero Enumeration), Full Suite & Συγχρονισμός `ARCHITECTURE.md` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Λεπτό FastAPI dependency wiring (404 Zero Enumeration), integration tests και τελική ενημέρωση τεκμηρίωσης.`
- **Αρχεία:** `app/iam/dependencies.py`, `tests/test_iam_dependencies.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Προσθήκη στο `app/iam/dependencies.py`: `get_building_repository`, `get_silo_policy_engine`, `require_silo_access(silo, mode=AccessMode.READ, ...)` και `require_insurance_silo_access(mode=AccessMode.READ)` που μετατρέπουν κάθε `SiloAccessDeniedError` σε **`HTTPException(status_code=404, detail="Not found")`** (Zero Enumeration — ποτέ `403`), περνώντας το `ip_address` από το `Request` για Break-Glass audit logging.
  - Επέκταση `tests/test_iam_dependencies.py` με FastAPI `TestClient` routes που επαληθεύουν HTTP `404` Zero Enumeration σε όλα τα διασταυρούμενα σιλό, Read-Only `unit_owner` στο `TENANCY_SILO`, unit-scoped `property_manager`, active Break-Glass με audit record, και 3-Silo insurance access.
  - Ενημέρωση `ARCHITECTURE.md` (νέα αρχεία `crypto.py`, `policy_engine.py`, 21 πίνακες με `iam_audit_logs`, migration `0003_security_audit_and_crypto.py`, νέα test suites) και εκτέλεση πλήρους test suite.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο — Φάση 2B).
- **Επόμενο βήμα:** Βήμα 1 (`requirements.txt`, `app/iam/crypto.py`, `tests/test_iam_crypto.py`, `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)]` — MultiFernet AES-256 + HKDF HMAC IBAN Lock).
