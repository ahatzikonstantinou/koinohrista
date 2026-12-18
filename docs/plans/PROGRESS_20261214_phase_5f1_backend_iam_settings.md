# PROGRESS.md — Κύμα 1 · Φάση 5F-1 (Backend Core, Auth/IAM Lifecycle, Templates & Subscription Guard)

> **Επιλεγμένη Αρχιτεκτονική (Επιλογή Α — Clean-Slate Modular + Alembic `0005`):**
> - **Schema (`0005`):** Προσθήκη `'org_admin'` στο `iam_user_roles.role`, `is_platform_admin` στο `iam_users`, πεδία συνδρομής/χάριτος στο `iam_organizations` και νέο πίνακα `document_templates` (`receipt`/`notice`, Silo-scoped).
> - **Λειτουργία Self-Hosted vs SaaS:** `DEPLOYMENT_MODE=self_hosted|saas` (default `self_hosted`: `SubscriptionPolicyGuard` no-op, `ENABLE_SELF_REGISTRATION=false` -> `404`). Σε `saas`: `expired|suspended` -> HTTP `402` σε writes/OCR με διατήρηση Read-Only & Export, και `grant-grace-period` μέσω `is_platform_admin` ή CLI.
> - **Auth/IAM Lifecycle & Ασφάλεια:** Race-safe First-Run Setup (`iam_users == 0`, μόνιμο `404` μετά, default Dual-Role `building_admin + unit_owner`, Web + `python -m app.cli create-admin`), Admin User CRUD + GDPR ανωνυμοποίηση, Invite-to-Claim, Magic Link Upgrade χωρίς απώλεια ιστορικού, auto-revocation magic links στη λήξη μίσθωσης/ρόλου, 1-click Rotate (zero plaintext tokens στη ΒΔ), pure-Python SVG QR για 2FA TOTP, Dual-Role Combined PDF Preview & server-side IBAN step-up στο `data_io.py`. *(Τα HTML shells `/setup`, `/claim` και τα Vanilla JS views `import_export.js`, `settings.js`, `tenant_portal.js` υλοποιούνται στη Φάση 5F-2.)*
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά (όλα τα ενεργά αρχεία λογικής `< 450` γραμμές, zero framework imports σε `app/domain/`, `app/iam/`, `app/services/`, `app/presenters/`).
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (13 Ατομικά Βήματα)

### - [ ] Βήμα 1: Τεκμηρίωση Αρχιτεκτονικής & Roadmap για 5F-1 & 5F-2 `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Καθαρή ενημέρωση εγγράφων τεκμηρίωσης βάσει εγκεκριμένων αρχιτεκτονικών αποφάσεων χωρίς κώδικα.`
- **Αρχεία:** `docs/FINAL_SYSTEM_ARCHITECTURE.md`, `docs/V2_TRANSITION_ROADMAP.md`
- **Τι θα γίνει:**
  - Ενσωμάτωση όλων των εγκεκριμένων αποφάσεων **5F-1** (Alembic `0005`: `'org_admin'`, `is_platform_admin`, `document_templates`, subscription/grace πεδία στο `iam_organizations`· `SubscriptionPolicyGuard` με `DEPLOYMENT_MODE=self_hosted|saas` & `ENABLE_SELF_REGISTRATION=false` default σε `self_hosted`· First-Run Web `/setup` + CLI `app/cli.py`· User CRUD/GDPR ανωνυμοποίηση, Invite-to-Claim, Magic Link Upgrade, auto-revocation, 1-click Rotate χωρίς plaintext tokens στη ΒΔ· pure SVG QR για 2FA TOTP· Dual-Role 1-σέλιδη συνδυασμένη Απόδειξη & server-side IBAN step-up στο `data_io.py`).
  - Ρητή καταγραφή της σχεδίασης **5F-2** (`setup.html`/`claim.html`, `GET /` -> `303 /setup` όταν `iam_users == 0`, `import_export.js`, `settings.js` + 3 tab modules, copy-paste box + `[Νέο Link / Επανέκδοση]` στην καρτέλα χρήστη, `tenant_portal.js` upgrade CTA, `data-guide-id` εκτός `<dialog>`, `el.json`/`en.json`) ώστε να αποτελέσει έτοιμη βάση για το επόμενο πλάνο.
- **Επαλήθευση:** Έλεγχος συνοχής markdown & συνδέσμων στα 2 έγγραφα (χωρίς εκτέλεση κώδικα).

### - [ ] Βήμα 2: Alembic Migration `0005` & ORM Models (`org_admin`, `is_platform_admin`, `document_templates`, Subscriptions) `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Νέο DB-agnostic Alembic migration με render_as_batch=True, CheckConstraints, FKs και downgrade parity.`
- **Αρχεία:** `app/db/models/iam.py`, `app/db/models/templates.py`, `app/db/models/__init__.py`, `alembic/versions/0005_org_admin_templates_subscriptions.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Στο `app/db/models/iam.py`: προσθήκη `'org_admin'` στο `CheckConstraint` του `IamUserRole.role`, `is_platform_admin: Mapped[bool]` (default `False`) στο `IamUser`, και στο `IamOrganization` τα πεδία `subscription_status` (`CheckConstraint IN ('active','trialing','grace','expired','suspended')`, default `'active'`), `trial_ends_at`, `grace_ends_at`, `current_period_ends_at` (`UTCDateTime`), `max_buildings: Mapped[int | None]`, `max_units: Mapped[int | None]`, `billing_customer_id: Mapped[str | None]`.
  - Νέο `app/db/models/templates.py` (`DocumentTemplate` / πίνακας `document_templates`: `public_uuid`, `organization_id` FK CASCADE, `scope_type` IN `('organization','building','owner')`, `scope_id`, `template_key` IN `('receipt','notice')`, `lang`, `custom_title`, `custom_body`, `custom_css`, `updated_by_user_id` FK SET NULL, `created_at`, `updated_at`, composite index) & re-export στο `app/db/models/__init__.py`.
  - Migration `0005_org_admin_templates_subscriptions.py` (DB-agnostic με `render_as_batch=True` για SQLite) + επέκταση `tests/test_db_agnostic_and_alembic.py` για `0004<->0005` & constraints.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_db_agnostic_and_alembic.py -v`

### - [ ] Βήμα 3: Pure Domain Records & Επεκτάσεις `IAMRepositoryPort` / `SQLAlchemyIAMRepository` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Καθαρά domain dataclasses, repository port/adapter μέθοδοι και mappers χωρίς σύνθετο state machine.`
- **Αρχεία:** `app/domain/iam.py`, `app/domain/__init__.py`, `app/repositories/iam_interfaces.py`, `app/repositories/_iam_mappers.py`, `app/repositories/_iam_templates.py`, `app/repositories/iam_repo.py`, `tests/test_iam_repo.py`
- **Τι θα γίνει:**
  - Ενημέρωση `IamOrganizationRecord` & `IamUserRecord` με τα νέα πεδία του `0005` + νέο frozen/slotted `DocumentTemplateRecord`.
  - Επέκταση `IAMRepositoryPort` & `SQLAlchemyIAMRepository`: `count_users()`, `list_users_for_organization()`, `revoke_all_user_roles()`, `revoke_magic_links_by_scope()`, `list_magic_links_for_user()`, και μέθοδοι `DocumentTemplate` (`get_document_template`, `upsert_document_template`, `delete_document_template`, `list_document_templates`) απομονωμένες σε helper `app/repositories/_iam_templates.py` ώστε το `iam_repo.py` να παραμένει `< 450` γραμμές.
  - Ενημέρωση/επέκταση `tests/test_iam_repo.py` (parity + zero framework imports στο port).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_iam_repo.py tests/test_domain_types.py -v`

### - [ ] Βήμα 4: Ενοποίηση `org_admin` στο `SiloPolicyEngine`, `SubscriptionPolicyGuard` & Auto-Revocation Magic Links `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Κρίσιμοι κανόνες 3-Silo RBAC, 404 Zero Enumeration, HTTP 402 SaaS guard & αυτόματη ανάκληση tokens.`
- **Αρχεία:** `app/iam/policy_engine.py`, `app/iam/subscription_guard.py`, `app/iam/__init__.py`, `app/services/lease_service.py`, `tests/test_silo_policy_engine.py`, `tests/test_subscription_guard.py`
- **Τι θα γίνει:**
  - `SiloPolicyEngine`: ρητή υποστήριξη `org_admin` (`scope_type == "organization"`) εντός του ενεργού οργανισμού (με σεβασμό στο `is_read_only` & 404 cross-org Zero Enumeration).
  - Νέο pure `app/iam/subscription_guard.py`: `DEPLOYMENT_MODE=self_hosted|saas` (default `self_hosted`), `SubscriptionRequiredError` (`http_status=402`), `check_write_access(org, as_of=...)`, `check_resource_quota(org, kind="building"|"unit", current_count=...)` — σε `self_hosted` pure allow-all, σε `saas` επιτρέπει `active|trialing|grace` (ελέγχοντας ημερομηνίες λήξης) και μπλοκάρει writes/OCR με `402` όταν `expired|suspended` (διατηρώντας Read-Only & Export).
  - `LeaseService.terminate_lease`: αυτόματη κλήση `iam_repo.revoke_magic_links_by_scope(org_id, "lease", lease.id)` + audit log.
  - Tests για `org_admin` matrix, `SubscriptionPolicyGuard` (`self_hosted` vs `saas`) & lease auto-revocation.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_silo_policy_engine.py tests/test_subscription_guard.py tests/test_oil_and_lease_services.py -v`

### - [ ] Βήμα 5: Pure `FirstRunSetupService`, Self-Registration Guard & Headless CLI (`app/cli.py`) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Κρίσιμη ασφάλεια First-Run lock (404), Argon2id, platform_admin, self-registration flag & RPi4 CLI.`
- **Αρχεία:** `app/services/setup_service.py`, `app/services/__init__.py`, `app/cli.py`, `tests/test_setup_and_cli.py`
- **Τι θα γίνει:**
  - Pure hexagonal `FirstRunSetupService` (zero SQLAlchemy/FastAPI imports):
    - `is_setup_required()` (`count_users() == 0`), `is_self_registration_enabled()` (`ENABLE_SELF_REGISTRATION` env, default `false` σε `self_hosted`, `true` σε `saas`).
    - `complete_first_run_setup(org_name, email, password, enable_dual_role=True, ui_language="el")`: ελέγχει `count_users() == 0` (αλλιώς `SetupAlreadyCompletedError` -> `404`), δημιουργεί `IamOrganization`, `IamUser` (`is_platform_admin=True`, Argon2id), αναθέτει `org_admin` (+ `building_admin` & `unit_owner` όταν `enable_dual_role=True`) & `IamAuditLog` (`first_run_setup_completed`).
    - `register_self_service_org(...)`: `404` αν απενεργοποιημένο, δημιουργεί απομονωμένο `IamOrganization` (`trialing` σε `saas`, `active` σε `self_hosted`), `IamUser` (`is_platform_admin=False`) + `org_admin` (+ optional dual-role) & `IamAuditLog`.
    - `grant_grace_period(organization_uuid, days, reason, actor=None, via_cli=False)`: επιτρέπεται μόνο σε `is_platform_admin` ή CLI, ενημερώνει `subscription_status="grace"` & `grace_ends_at`, γράφει `IamAuditLog`.
  - Pure stdlib `app/cli.py` (`python -m app.cli create-admin` με `getpass`/`--password-stdin` & `python -m app.cli grant-grace --org <uuid> --days <N> --reason ...`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_setup_and_cli.py -v`

### - [ ] Βήμα 6: Auth Onboarding Endpoints (First-Run, Self-Registration, Invite-to-Claim & Magic Link Upgrade) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Χειρισμός cookies/sessions, one-time invite claim, αναβάθμιση magic link σε μόνιμο login & 404 lock.`
- **Αρχεία:** `app/services/onboarding_service.py`, `app/routers/_auth_onboarding.py`, `app/routers/auth.py`, `tests/test_auth_api.py`
- **Τι θα γίνει:**
  - Pure `OnboardingService`:
    - `claim_invite(raw_token, password, ip_address)`: επαληθεύει `invite_claim` magic link, ορίζει Argon2id `password_hash`, ενεργοποιεί τον χρήστη, ανακαλεί το one-time invite token & καταγράφει `IamAuditLog` (`invite_claimed`).
    - `upgrade_magic_link(actor, email, password, revoke_magic_link=False, ip_address)`: για ενεργό `actor.is_magic_link`, δημιουργεί/συνδέει `IamUser` με Argon2id κωδικό, αναθέτει scoped `IamUserRole` (`tenant` στη μίσθωση / `field_staff` στο κτήριο), συνδέει `LeasePayer.user_id` αν ήταν κενό χωρίς απώλεια ιστορικού & καταγράφει `IamAuditLog` (`magic_link_upgraded`).
  - Νέο `app/routers/_auth_onboarding.py` (συνδεδεμένο στον `auth_router`, διατηρώντας και τα 2 αρχεία `< 400` γραμμές):
    - `GET /api/v2/auth/setup-status` (`setup_required`, `self_registration_enabled`, `deployment_mode`).
    - `POST /api/v2/auth/first-run-setup` (auto-login `HttpOnly; SameSite=Strict` cookie· μόνιμο `404` μόλις `iam_users > 0`).
    - `POST /api/v2/auth/register` (`404` όταν `ENABLE_SELF_REGISTRATION=false`· αλλιώς auto-login σε νέο org).
    - `POST /api/v2/auth/claim-invite` & `POST /api/v2/auth/upgrade-magic-link` (auto-login `IamSession` cookie).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_auth_api.py -v`

### - [ ] Βήμα 7: Pure `AccountService` (Προφίλ, Αλλαγή Κωδικού, 2FA TOTP & Pure-Python SVG QR) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Κρυπτογραφία TOTP με FieldCryptoService, επαλήθευση RFC 6238, αλλαγή κωδικού Argon2id & zero-dep SVG QR.`
- **Αρχεία:** `app/services/_qr_svg.py`, `app/services/account_service.py`, `app/services/__init__.py`, `tests/test_account_service.py`
- **Τι θα γίνει:**
  - `app/services/_qr_svg.py`: συμπαγής pure-Python γεννήτρια QR Code -> inline `<svg>` (zero external deps, `< 250` γραμμές) για `otpauth://totp/...` URIs.
  - Pure `AccountService`:
    - `update_profile`: ενημέρωση `phone_e164`, `ui_language`, `reporting_currency`, `locale_country_code`, `tax_residence_country`, `preferred_messaging`, `font_scale_pct` (`100|120|140`), `theme_mode` (`light|dark|high_contrast`), accent preset/HEX + `IamAuditLog`.
    - `change_password`: επαλήθευση τρέχοντος κωδικού (Argon2id), νέο hash, προαιρετική ανάκληση λοιπών sessions + `IamAuditLog`.
    - `begin_totp_setup` (Base32 μυστικό + `otpauth://` URI + SVG QR, χωρίς αποθήκευση πριν το confirm), `confirm_totp_setup` (επαλήθευση 6ψήφιου RFC 6238 κωδικού -> κρυπτογράφηση με `FieldCryptoService.encrypt_totp_secret` + `IamAuditLog`) & `disable_totp` (απαιτεί τρέχοντα κωδικό + έγκυρο TOTP code + `IamAuditLog`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_account_service.py -v`

### - [ ] Βήμα 8: Pure `IamAdminService` (User CRUD/GDPR, Silo Delegations, Invite-to-Claim & Magic Links Rotate/Revoke) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Αυστηρή 3-Silo επιβολή (404 Zero Enumeration) σε delegates/roles, GDPR ανωνυμοποίηση & διαχείριση magic links.`
- **Αρχεία:** `app/services/_iam_admin_helpers.py`, `app/services/iam_admin_service.py`, `app/services/__init__.py`, `tests/test_iam_admin_service.py`
- **Τι θα γίνει:**
  - User Lifecycle (`org_admin` only): `list_organization_users` (με ενεργούς ρόλους & metadata ενεργών links/invites — ποτέ plaintext tokens), `create_user` (είτε με κωδικό είτε μέσω Invite-to-Claim `IamMagicLink` 7 ημερών που επιστρέφει raw URL 1 φορά), `set_user_active` (guard ώστε να μην απενεργοποιείται ο τελευταίος `org_admin`), `anonymize_user_gdpr` (`deleted_<uuid>@anonymized.local`, εκκαθάριση PII/credentials, `is_active=False`, ανάκληση όλων των sessions/roles/magic links + `IamAuditLog`).
  - Silo-Scoped Role Delegations (`grant_role`, `revoke_role` με `expires_at`, `is_read_only`, `scope_type` + `scope_uuid`):
    - `org_admin`: πλήρεις ρόλοι στον οργανισμό.
    - `building_admin`: μόνο `BUILDING_SILO` ρόλοι (`field_staff`, `accountant`) στα κτήριά του.
    - `unit_owner`: μόνο `OWNERSHIP_SILO`/`TENANCY_SILO` ρόλοι (`property_manager`, `accountant`, `agent`, `co_owner`, `tenant`) αποκλειστικά στα δικά του διαμερίσματα (`404` εκτός scope).
    - Αυτόματη ανάκληση σχετικών magic links όταν ανακαλείται ρόλος.
  - Magic Links & Invite Rotate (`issue_magic_link`, `rotate_magic_link` — 1-click ανάκληση παλιού + έκδοση νέου με άμεσο URL, `revoke_magic_link`, `rotate_user_invite`), όλα με `IamAuditLog`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_iam_admin_service.py -v`

### - [ ] Βήμα 9: Pure `TemplateService`, PDF Cascade Loading & Dual-Role Combined Receipt Preview `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: CRUD προτύπων με Silo έλεγχο, cascade loading στο υπάρχον _data_io_pdf.py & preview renderer.`
- **Αρχεία:** `app/services/template_service.py`, `app/services/__init__.py`, `app/routers/_data_io_pdf.py`, `tests/test_template_service.py`
- **Τι θα γίνει:**
  - Pure `TemplateService`:
    - 3-Silo authorization: `notice` -> `BUILDING_SILO` (`org_admin`/`building_admin`), `receipt` -> `OWNERSHIP_SILO` (`org_admin`/`unit_owner`), Dual-Role -> πρόσβαση και στα δύο.
    - `get_template` (cascade `building/owner -> organization -> default` + `PLACEHOLDER_CATALOG`), `save_template` (`IamAuditLog`), `reset_template` (`IamAuditLog`).
    - `render_template_preview(actor, template_key, custom_title, custom_body, custom_css, lang, building_uuid=None, combined_mode=True, fmt="pdf")`: παράγει 1-σέλιδη Α4 συνδυασμένη Απόδειξη (Μέρος Α: Ενοίκιο + Μέρος Β: Κοινόχρηστα) ή Ειδοποίηση με πραγματικά δεδομένα κτηρίου/μίσθωσης ή ρεαλιστικά demo domain records σε κενή ΒΔ.
  - Ενημέρωση `load_lease_receipt_document` & `load_lease_notice_document` στο `app/routers/_data_io_pdf.py` ώστε να φορτώνουν τα αποθηκευμένα custom templates από το `IAMRepositoryPort`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_template_service.py tests/test_pdf_generator.py -v`

### - [ ] Βήμα 10: Pure `SettingsPresenter` & Pydantic v2 Schemas (`app/schemas/settings.py`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Καθαρός hexagonal presenter (Zero Dead UI & 3-Silo capabilities) και UUID-only schemas.`
- **Αρχεία:** `app/presenters/settings_presenter.py`, `app/presenters/__init__.py`, `app/schemas/settings.py`, `app/schemas/__init__.py`, `tests/test_presenters_settings.py`
- **Τι θα γίνει:**
  - `SettingsPresenter.present(actor, building_uuid=None)`: λειτουργεί και χωρίς επιλεγμένο κτήριο (κενή ΒΔ), εκθέτει `profile`, `totp_enabled`, `accessibility`, `capabilities` (`can_edit_notice_template`, `can_edit_receipt_template`, `is_dual_role_template_editor`, `can_manage_org_users`, `can_manage_delegations`, `can_manage_magic_links`, `can_grant_grace_period`), masked IBAN summaries (Silo-filtered), `placeholder_catalog`, `subscription_status` (`None` σε `self_hosted`) & `deployment_mode`.
  - Strict Pydantic v2 schemas (`app/schemas/settings.py`, `extra="forbid"`, UUID-only) για Profile, Password, 2FA, Templates, Users/Roles/Invites, Magic Links & Grace Period.
  - Unit + AST purity tests (`tests/test_presenters_settings.py`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_presenters_settings.py -v`

### - [ ] Βήμα 11: Server-Side IBAN Step-Up Hardening στο `data_io.py` `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Κλείσιμο κενού ασφαλείας αντικαθιστώντας client boolean με server-side 2FA/password επαλήθευση & ενσωμάτωση SubscriptionGuard.`
- **Αρχεία:** `app/routers/data_io.py`, `app/routers/_data_io_helpers.py`, `tests/test_data_io_api.py`
- **Τι θα γίνει:**
  - Αφαίρεση εμπιστοσύνης στο client-supplied `step_up_2fa_verified: bool` στα `POST /api/v2/import/preview` & `POST /api/v2/import/commit`.
  - Προσθήκη `totp_code: str | None` & `current_password: str | None` στο `ImportCommitRequest` (και form/query), με πραγματικό server-side έλεγχο μέσω `verify_step_up_auth(...)` (από `app/services/_property_auth.py`) πριν περάσει `step_up_2fa_verified=True` στο `ImportScope`.
  - Επιστροφή `iban_change_detected: bool` & `requires_totp: bool` στο `ImportPreviewResponse` (ώστε το UI της 5F-2 να ζητά TOTP ή κωδικό μόνο όταν αλλάζει IBAN) + έλεγχος `SubscriptionPolicyGuard` στο `import/commit` (ενώ το `GET /api/v2/export/xlsx` παραμένει πάντα προσβάσιμο και σε `expired`).
  - Ενημέρωση & επέκταση `tests/test_data_io_api.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_data_io_api.py -v`

### - [ ] Βήμα 12: FastAPI `def` Routers (`settings.py`, `iam_admin.py`) & Σύνδεση στο `app/main.py` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Λεπτά σύγχρονα def endpoints πάνω σε ήδη υλοποιημένα και τεσταρισμένα pure services/presenters.`
- **Αρχεία:** `app/routers/settings.py`, `app/routers/iam_admin.py`, `app/routers/__init__.py`, `app/main.py`
- **Τι θα γίνει:**
  - `app/routers/settings.py` (`< 350` γρ., όλα `def`): `GET /api/v2/settings/context`, `PATCH /api/v2/settings/profile`, `POST /api/v2/settings/password`, `POST /api/v2/settings/2fa/{setup,confirm,disable}`, `GET/PUT/DELETE /api/v2/settings/templates/{template_key}`, `POST /api/v2/settings/templates/{template_key}/preview`.
  - `app/routers/iam_admin.py` (`< 350` γρ., όλα `def`): `GET/POST /api/v2/iam/users`, `PATCH/DELETE /api/v2/iam/users/{user_uuid}`, `POST /api/v2/iam/users/{user_uuid}/invite-rotate`, `POST /api/v2/iam/roles`, `DELETE /api/v2/iam/roles/{role_id}`, `GET/POST /api/v2/iam/magic-links`, `POST /api/v2/iam/magic-links/{link_uuid}/{rotate,revoke}`, `POST /api/v2/iam/organizations/{org_uuid}/grant-grace-period`.
  - Re-export στο `app/routers/__init__.py` & mount στο `app/main.py` (με mapping `SubscriptionRequiredError -> HTTP 402` & `SiloAccessDeniedError -> HTTP 404`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_ui_api.py -v` (smoke check app boot & route registration).

### - [ ] Βήμα 13: Integration & 3-Silo Security Tests (`settings`, `iam_admin`), Ενημέρωση `ARCHITECTURE.md` & Full Test Suite `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ολοκληρωμένη επαλήθευση API/Silo contracts, ενημέρωση χάρτη αρχιτεκτονικής & εκτέλεση πλήρους test suite.`
- **Αρχεία:** `tests/test_settings_and_iam_api.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Νέο `tests/test_settings_and_iam_api.py`: integration tests για `settings` (profile, password, 2FA setup/confirm/disable + SVG QR, templates CRUD + Dual-Role 1-page Combined Receipt PDF preview, empty DB) & `iam_admin` (user CRUD, GDPR anonymization + audit log immutability, 3-Silo delegation isolation `unit_owner` 404, Invite-to-Claim -> login, Magic Link issue/rotate/revoke + Upgrade, `DEPLOYMENT_MODE=saas` 402 vs Read-Only/Export + `is_platform_admin` `grant-grace-period`).
  - Ενημέρωση `ARCHITECTURE.md` με όλα τα νέα αρχεία, πίνακες (`document_templates`, `0005`), CLI & endpoints.
  - Τελική εκτέλεση ολόκληρης της test suite.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο — Κύμα 1 · Φάση 5F-1).
- **Επόμενο βήμα:** Βήμα 1 (`docs/FINAL_SYSTEM_ARCHITECTURE.md`, `docs/V2_TRANSITION_ROADMAP.md`, `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)]` — Τεκμηρίωση αρχιτεκτονικής & roadmap για 5F-1 & 5F-2).
