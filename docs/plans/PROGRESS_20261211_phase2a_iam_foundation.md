# PROGRESS.md — Κύμα 1, Φάση 2A: Decoupled IAM Foundation

> **Επιλεγμένη Αρχιτεκτονική:** Επιλογή Α — Full Hexagonal IAM (`app/iam/` + `IAMRepositoryPort` + `SQLAlchemyIAMRepository`), 6 DB-agnostic IAM πίνακες (`iam_organizations`, `iam_users`, `iam_user_roles`, `iam_emergency_delegations`, `iam_magic_links`, `iam_sessions`) μέσω incremental Alembic migration `0002_iam_foundation.py` (`render_as_batch=True`), stateful server-side HttpOnly sessions & 256-bit Magic Links (SHA-256 `token_hash`), Argon2id (`argon2-cffi`), Break-Glass state machine, και σύνδεση `organization_id` FK (`NOT NULL`, `RESTRICT`) στους 13 domain πίνακες & `user_id` FK (`SET NULL`) σε `unit_owners`/`lease_payers`.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (6 Ατομικά Βήματα)

### - [ ] Βήμα 1: Pure IAM Domain Records & SQLAlchemy 2.0 IAM ORM Models `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Δηλωτικά frozen dataclasses και DB-agnostic ORM μοντέλα χωρίς πολύπλοκη διακλαδωμένη λογική.`
- **Αρχεία:** `app/domain/iam.py`, `app/domain/__init__.py`, `app/db/models/iam.py`, `app/db/models/__init__.py`, `tests/test_domain_types.py`
- **Τι θα γίνει:**
  - Δημιουργία pure frozen/slotted domain dataclasses σε `app/domain/iam.py` (zero SQLAlchemy/FastAPI imports): `IamOrganizationRecord`, `IamUserRecord`, `IamUserRoleRecord`, `IamEmergencyDelegationRecord`, `IamMagicLinkRecord`, `IamSessionRecord` + re-exports στο `app/domain/__init__.py`.
  - Δημιουργία DB-agnostic SQLAlchemy 2.0 ORM μοντέλων σε `app/db/models/iam.py` για τους 6 πίνακες:
    - `iam_organizations` (`id`, `public_uuid`, `name`, `subscription_tier`, `is_active`, `created_at`, `updated_at`)
    - `iam_users` (`id`, `public_uuid`, `email` unique, `phone_e164`, `password_hash`, `totp_secret_enc`, `webauthn_json`, `locale_country_code`, `ui_language`, `reporting_currency`, `tax_residence_country`, `preferred_messaging`, `font_scale_pct` Check `IN (100,120,140)`, `theme_mode` Check `IN ('light','dark','high_contrast')`, `ui_preferences_json`, `emergency_delegate_email`, `emergency_inactivity_days`, `last_active_at`, `is_active`, `created_at`, `updated_at`)
    - `iam_user_roles` (`id`, `organization_id` FK, `user_id` FK, `scope_type` Check `IN ('organization','building','unit','lease')`, `scope_id`, `role` Check `IN ('building_admin','unit_owner','co_owner','property_manager','tenant','field_staff','accountant','agent')`, `is_read_only`, `granted_by_user_id` FK nullable, `expires_at`, `revoked_at`, `revocation_reason`, `created_at`)
    - `iam_emergency_delegations` (`id`, `public_uuid`, `organization_id` FK, `grantor_user_id` FK, `delegate_email`, `delegate_user_id` FK nullable, `scope_type`, `scope_id`, `status` Check `IN ('inactive','pending_grace','active','revoked','expired')`, `inactivity_threshold_days`, `triggered_at`, `grace_ends_at`, `activated_at`, `revoked_at`, `revocation_reason`, `created_at`, `updated_at`)
    - `iam_magic_links` (`id`, `public_uuid`, `token_hash` unique SHA-256, `organization_id` FK, `user_id` FK nullable, `scope_type`, `scope_id`, `permissions_json`, `expires_at`, `revoked_at`, `created_at`)
    - `iam_sessions` (`id`, `public_uuid`, `token_hash` unique SHA-256, `organization_id` FK, `user_id` FK, `active_role`, `ip_address`, `user_agent`, `expires_at`, `revoked_at`, `created_at`, `last_seen_at`)
  - Re-export των 6 ORM κλάσεων στο `app/db/models/__init__.py` (ώστε να εντοπίζονται αυτόματα από το Alembic `env.py`).
  - Επέκταση `tests/test_domain_types.py` για τα νέα IAM domain dataclasses.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_domain_types.py -v`

### - [ ] Βήμα 2: Σύνδεση `organization_id` & `user_id` FKs στους Domain Πίνακες + Alembic `0002_iam_foundation.py` `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: SQLite batch_alter_table migration με 6 νέους πίνακες και 15 νέα Foreign Keys σε υπάρχοντες πίνακες, με αυστηρό upgrade/downgrade parity.`
- **Αρχεία:** `app/db/models/building.py`, `app/db/models/ledger.py`, `alembic/versions/0002_iam_foundation.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Σύνδεση `organization_id` στους 13 v2 domain πίνακες (όλοι εκτός `allocation_profile_shares`) σε `ForeignKey("iam_organizations.id", ondelete="RESTRICT"), index=True, nullable=False`.
  - Σύνδεση `user_id` σε `unit_owners` και `lease_payers` σε `ForeignKey("iam_users.id", ondelete="SET NULL"), index=True, nullable=True`.
  - Δημιουργία DB-agnostic migration `alembic/versions/0002_iam_foundation.py` (`down_revision = "0001_v2_core_schema"`, `render_as_batch=True`) που δημιουργεί τους 6 IAM πίνακες και προσθέτει τα 15 Foreign Keys & `NOT NULL` constraints μέσω `op.batch_alter_table(...)`, με πλήρες `downgrade()`.
  - Ενημέρωση `tests/test_db_agnostic_and_alembic.py` για 20 πίνακες (14 core + 6 IAM), metadata parity, ForeignKey enforcement & `0001 -> 0002 -> 0001 -> 0002` round-trip.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_db_agnostic_and_alembic.py -v`

### - [ ] Βήμα 3: Ευθυγράμμιση Domain Types & Existing Repository Tests με `organization_id NOT NULL` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Μηχανική προσαρμογή domain type annotations και shared pytest organization fixtures στα υπάρχοντα repo test suites.`
- **Αρχεία:** `app/domain/building.py`, `app/domain/ledger.py`, `tests/conftest.py`, `tests/test_repositories_base.py`, `tests/test_building_repo.py`, `tests/test_ledger_repo.py`
- **Τι θα γίνει:**
  - Ενημέρωση `organization_id: int` (από `int | None`) στα domain records των `app/domain/building.py` και `app/domain/ledger.py` ώστε να ταιριάζουν 1:1 με το `NOT NULL` ORM schema.
  - Προσθήκη shared fixture `default_org` / `second_org` στο `tests/conftest.py` (δημιουργεί `IamOrganization` εγγραφές).
  - Ενημέρωση των `tests/test_repositories_base.py`, `tests/test_building_repo.py`, `tests/test_ledger_repo.py` ώστε να περνούν έγκυρο `organization_id` (συμπεριλαμβανομένων των tenant-isolation tests μεταξύ `default_org` και `second_org`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_repositories_base.py tests/test_building_repo.py tests/test_ledger_repo.py -v`

### - [ ] Βήμα 4: Hexagonal IAM Repository (`IAMRepositoryPort` & `SQLAlchemyIAMRepository`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Καθαρό CRUD & query layer με SQLAlchemy 2.0 select() και pure mappers ακολουθώντας το υπάρχον repo pattern.`
- **Αρχεία:** `app/repositories/iam_interfaces.py`, `app/repositories/_iam_mappers.py`, `app/repositories/iam_repo.py`, `app/repositories/__init__.py`, `tests/test_iam_repo.py`
- **Τι θα γίνει:**
  - Ορισμός `@runtime_checkable` `IAMRepositoryPort` σε `app/repositories/iam_interfaces.py` (ώστε να διατηρηθεί καθαρό μέγεθος αρχείων) με μεθόδους για Organizations, Users (by id/uuid/email, update `last_active_at`), UserRoles (grant, list active, revoke με `revocation_reason`), EmergencyDelegations (create, get by uuid, list by grantor/delegate, update status/timestamps), MagicLinks (create, get by `token_hash`, revoke) και Sessions (create, get by `token_hash`, touch `last_seen_at`, revoke, revoke_all_for_user).
  - Υλοποίηση `app/repositories/_iam_mappers.py` και `app/repositories/iam_repo.py` (`SQLAlchemyIAMRepository`), με re-export στο `app/repositories/__init__.py`.
  - Integration tests σε `tests/test_iam_repo.py` (parity με `IAMRepositoryPort`, tenant isolation, active/revoked role filtering, cascade/restrict FKs).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_iam_repo.py -v`

### - [ ] Βήμα 5: Auth Contracts (`ActorContext`, `BaseAuthProvider`) & `LocalBuiltInAuthProvider` `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Κρίσιμη λογική ασφάλειας — Argon2id hashing, 256-bit SHA-256 session & magic link tokens, και Break-Glass state machine transitions.`
- **Αρχεία:** `requirements.txt`, `app/iam/__init__.py`, `app/iam/interfaces.py`, `app/iam/local_provider.py`, `tests/test_iam_auth.py`
- **Τι θα γίνει:**
  - Προσθήκη `argon2-cffi>=23.1,<26.0` στο `requirements.txt` (και εγκατάσταση στο περιβάλλον Python 3.10).
  - Δημιουργία `app/iam/interfaces.py`: immutable Pydantic v2 `ActorContext` (`user_uuid`, `organization_uuid`, `active_role`, `user_locale_pack`, `is_magic_link`, `magic_link_scope`, `session_uuid`), DTOs (`IssuedSession`, `IssuedMagicLink`), εξαιρέσεις (`AuthenticationError`, `InvalidCredentialsError`, `InvalidTokenError`, `EmergencyDelegationError`) και `BaseAuthProvider` (`Protocol`).
  - Δημιουργία `app/iam/local_provider.py`: `LocalBuiltInAuthProvider` (εξαρτάται **μόνο** από `IAMRepositoryPort`, zero SQLAlchemy imports):
    - Password hashing/verification με `argon2.PasswordHasher` (ρυθμίσιμες παράμετροι: OWASP/RPi4-friendly default, ελαφρύ profile για tests) + transparent rehash check.
    - 256-bit `secrets.token_urlsafe(32)` session creation, resolution (έλεγχος expiry/revocation/active user & role → `ActorContext`), και instant revocation.
    - 256-bit Magic Links issuance, SHA-256 `token_hash` lookup, expiry/revocation enforcement → `ActorContext(is_magic_link=True, magic_link_scope=...)`.
    - Break-Glass state machine transitions (`inactive -> pending_grace -> active`, `-> revoked`, `-> expired`) με validation των `inactivity_threshold_days` και `grace_ends_at`.
  - Unit & integration tests σε `tests/test_iam_auth.py` (Argon2id, wrong password, session lifecycle & revocation, magic link lifecycle & scope, Break-Glass transitions & invalid transition rejections).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_iam_auth.py -v`

### - [ ] Βήμα 6: FastAPI Auth Dependencies (`get_current_actor`), Ενημέρωση `ARCHITECTURE.md` & Full Suite `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Thin FastAPI dependency wiring, TestClient έλεγχοι, ενημέρωση ARCHITECTURE.md και πλήρης επαλήθευση suite.`
- **Αρχεία:** `app/iam/dependencies.py`, `app/iam/__init__.py`, `tests/test_iam_dependencies.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Υλοποίηση `app/iam/dependencies.py`: `get_iam_repository`, `get_auth_provider` (factory με `AUTH_PROVIDER=local` default από env, έτοιμο για μελλοντικό `oidc`), και `get_current_actor` (ανάγνωση HttpOnly session cookie `koinohrista_session` ή Magic Link token από header `X-Magic-Link-Token` / `Authorization: Bearer`, επιστροφή `401 Unauthorized` σε ελλειπές/άκυρο/ληγμένο/ανακλημένο token).
  - Re-exports στο `app/iam/__init__.py`.
  - Integration tests σε `tests/test_iam_dependencies.py` με FastAPI `TestClient` πάνω σε test route (cookie auth, magic link auth, revoked session → 401, missing credentials → 401).
  - Ενημέρωση `ARCHITECTURE.md` με τα νέα modules, τους 20 πίνακες και το `0002_iam_foundation.py`.
  - Εκτέλεση ολόκληρου του test suite (`python3.10.exe -m pytest -v`).
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο — Φάση 2A).
- **Επόμενο βήμα:** Βήμα 1 (`app/domain/iam.py`, `app/db/models/iam.py`, `tests/test_domain_types.py`, `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)]` — Pure IAM Domain Records & SQLAlchemy 2.0 IAM ORM Models).
