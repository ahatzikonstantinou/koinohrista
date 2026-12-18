# PROGRESS.md — Platform Organizations CRUD + Organization Switcher

> **Επιλεγμένη Αρχιτεκτονική:** Mutation του τρέχοντος `IamSession`, soft delete (`is_active=False`), pure `PlatformOrgService` πάνω στο `IAMRepositoryPort`, thin `def` FastAPI endpoints, κοινός IAM step-up helper και Vanilla JS Settings tab/shell switcher. Δεν απαιτείται αλλαγή ΒΔ/Alembic.

### - [ ] Βήμα 1: Κοινός IAM Step-Up Helper `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen | Effort: Medium]`
- **Αρχεία:** `app/iam/step_up.py`, `app/services/_property_auth.py`, `tests/test_property_service.py`
- **Τι θα γίνει:**
  - Εξαγωγή της λογικής `verify_step_up_auth` από το property-coupled module σε νέο κοινό IAM/security helper.
  - Ο helper θα χρησιμοποιεί `FieldCryptoService` + `Argon2PasswordService` και θα επιβάλλει TOTP όταν υπάρχει `totp_secret_enc`, αλλιώς `current_password`.
  - Το `_property_auth.py` θα χρησιμοποιεί αποκλειστικά τον κοινό helper· δεν θα παραμείνει compatibility shim.
  - Προσθήκη ελέγχων για TOTP, password και invalid/missing credentials.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_property_service.py -v`

### - [ ] Βήμα 2: Σύνδεση `check_resource_quota` στο `PropertyService` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen | Effort: Medium]`
- **Αρχεία:** `app/services/property_service.py`, `app/iam/subscription_guard.py`, `tests/test_property_service.py`
- **Τι θα γίνει:**
  - Εισαγωγή `SubscriptionPolicyGuard` στο `PropertyService` μέσω constructor dependency.
  - Κλήση `check_resource_quota` πριν από `create_building` (`kind="building"`) και πριν από `create_apartment` (`kind="unit"`).
  - Υπολογισμός current count μέσω των υπαρχόντων repository methods· σε `self_hosted` το guard παραμένει no-op.
  - Δεν αλλάζει το υπάρχον API response ή το `SubscriptionPolicyGuard`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_property_service.py -v`

### - [ ] Βήμα 3: Repository Contract για Session Organization Mutation `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen | Effort: Medium]`
- **Αρχεία:** `app/repositories/iam_interfaces.py`, `app/repositories/iam_repo.py`, `tests/test_iam_repo.py`
- **Τι θα γίνει:**
  - Προσθήκη στο `IAMRepositoryPort` ενός atomic method για mutation του τρέχοντος session (`organization_id` + `active_role`) με scoped lookup και `at`.
  - Το method θα αλλάζει το session μόνο όταν το session είναι ενεργό και δεν έχει revoked/expired; η εφαρμογή θα παραμένει στο `SQLAlchemyIAMRepository`.
  - Προσθήκη/χρήση `list_organizations(active_only=False)` για platform list· δεν προστίθεται migration ή νέα table.
  - Έλεγχος ότι το update δεν έχει cross-organization leakage.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_iam_repo.py -v`

### - [ ] Βήμα 4: Pure `PlatformOrgService` — CRUD, Initial Admin & Self-Recovery `[Δυσκολία: High | Model: Gemini 4 Hydrogen | Effort: High]`
- **Αρχεία:** `app/services/platform_org_service.py`, `app/services/_platform_org_helpers.py`, `app/repositories/iam_interfaces.py`, `app/repositories/interfaces.py`, `tests/test_platform_org_service.py`
- **Τι θα γίνει:**
  - Pure service με `IAMRepositoryPort` + `BuildingRepositoryPort`.
  - Αυστηρό gate `actor.is_platform_admin is True`· σε μη επιτρεπτό actor επιστρέφεται `404`.
  - List all organizations με `user_count`, `building_count`, `subscription_status`, `max_buildings`, `max_units`.
  - Create organization + initial `org_admin`:
    - existing email -> ανάθεση `org_admin`.
    - new email -> inactive user + Invite-to-Claim μέσω υπάρχοντα magic-link mechanisms.
    - optional `grant_self_org_admin: bool = True` για immediate `org_admin` στον δημιουργό όταν ο initial admin είναι άλλος χρήστης.
  - Update organization name και SaaS-only fields μόνο όταν `deployment_mode == "saas"`.
  - Soft delete (`is_active=False`) με exact-name confirmation, active-session guard και server-side step-up.
  - `grant_self_admin(org_uuid)` αναθέτει ξανά `org_admin` στον ίδιο τον platform admin, με `IamAuditLog(action="platform_admin_self_granted_org_admin")`.
  - Η create/update/delete/self-recovery flow θα είναι atomic από την πλευρά της service/transaction και θα δημιουργεί immutable audit log.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_platform_org_service.py -v`

### - [ ] Βήμα 5: Auth Switch Organization Endpoint `[Δυσκολία: High | Model: Gemini 4 Hydrogen | Effort: High]`
- **Αρχεία:** `app/routers/auth.py`, `app/iam/interfaces.py`, `app/iam/local_provider.py`, `app/iam/_auth_helpers.py`, `tests/test_iam_auth.py`, `tests/test_auth_api.py`
- **Τι θα γίνει:**
  - `POST /api/v2/auth/switch-organization` με thin `def` endpoint και request `{organization_uuid}`.
  - Έλεγχος ότι target org είναι active και ότι ο actor έχει ενεργό role σε αυτόν.
  - Επιλογή role: `org_admin` αν υπάρχει, αλλιώς διατήρηση του current role αν υπάρχει εκεί, αλλιώς `404`.
  - Χωρίς bypass στο `SiloPolicyEngine`: το target role πρέπει να είναι πραγματικό active role assignment.
  - Mutation του current `IamSession` (`organization_id` + `active_role`) και append audit log.
  - Magic-link actors παραμένουν μη επιλέξιμοι για switch· οι errors δεν αποκαλύπτουν organization enumeration.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_iam_auth.py tests/test_auth_api.py -v`

### - [ ] Βήμα 6: Thin Platform Organization API `[Δυσκολία: High | Model: Gemini 4 Hydrogen | Effort: High]`
- **Αρχεία:** `app/routers/iam_admin.py`, `app/schemas/settings.py`, `app/services/platform_org_service.py`, `app/iam/dependencies.py`, `tests/test_settings_and_iam_api.py`
- **Τι θα γίνει:**
  - `GET /api/v2/iam/organizations`
  - `POST /api/v2/iam/organizations`
  - `PATCH /api/v2/iam/organizations/{org_uuid}`
  - `DELETE /api/v2/iam/organizations/{org_uuid}`
  - `POST /api/v2/iam/organizations/{org_uuid}/grant-self-admin`
  - Όλα τα endpoints έχουν αυστηρό `actor.is_platform_admin is True`; αλλιώς `HTTP 404`.
  - Pydantic request/response schemas για create/update/delete/step-up και safe organization summary.
  - Delete payload απαιτεί exact `confirm_name` + `totp_code` ή `current_password`.
  - `DELETE` δεν επιτρέπει soft delete του ενεργού org του session.
  - Error mapping για validation/conflict/not-found/step-up χωρίς enumeration.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_settings_and_iam_api.py -v`

### - [ ] Βήμα 7: Settings Capability & Core API Wrappers `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen | Effort: Medium]`
- **Αρχεία:** `app/presenters/settings_presenter.py`, `app/schemas/settings.py`, `app/frontend/js/core/_api_onboarding_settings.js`, `app/frontend/js/core/api.js`, `tests/test_settings_presenter.py`, `tests/test_frontend_foundation.py`
- **Τι θα γίνει:**
  - Νέο `capabilities.can_manage_platform_orgs`, true μόνο όταν `actor.is_platform_admin == True`.
  - Settings context συνεχίζει να εκθέτει `deployment_mode` και subscription fields μόνο όπως απαιτείται.
  - Fetch wrappers για list/create/update/delete/grant-self-admin/switch organization.
  - Το switch wrapper θα ενημερώνει το session cookie/context μέσω του υπάρχοντα same-origin API client.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_presenters_settings.py tests/test_frontend_foundation.py -v`

### - [ ] Βήμα 8: Platform Settings Tab & Δίγλωσσα Λεξικά i18n `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen | Effort: Medium]`
- **Αρχεία:** `app/frontend/js/views/_settings_platform_tab.js`, `app/frontend/js/views/settings.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Δημιουργία νέου `_settings_platform_tab.js` (`< 450` γραμμές) και σύνδεσή του στο `settings.js` (`< 450` γραμμές), ορατού **μόνο** όταν `capabilities.can_manage_platform_orgs === true` (Zero Dead UI).
  - Table-to-card `<768px` με `data-label` για τη λίστα οργανισμών· native `<dialog>` για Create (με option `grant_self_org_admin`), Edit & Step-Up Delete (exact-name confirmation + `totp_code` ή `current_password`).
  - Τα SaaS fields (`subscription_status`, `max_buildings`, `max_units`) εμφανίζονται **μόνο** όταν `deployment_mode === "saas"` (πλήρης απόκρυψη σε `self_hosted`).
  - Κάθε γραμμή οργανισμού εμφανίζει `[Είσοδος]` (όταν ο platform admin έχει ενεργό role) ή `[Ανάκτηση Πρόσβασης]` (καλεί `grant-self-admin` και μετά `switchOrganization`).
  - Τοποθέτηση `data-guide-id` αυστηρά εκτός `<dialog>` και πλήρης συγχρονισμός κλειδιών μετάφρασης σε `el.json` & `en.json` (zero hardcoded UI strings).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_foundation.py -v`

### - [ ] Βήμα 9: Top Bar Organization Switcher & Shell Integration `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen | Effort: Medium]`
- **Αρχεία:** `app/frontend/js/core/store.js`, `app/frontend/js/_shell_controls.js`, `app/frontend/js/main_shell.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Επέκταση του `store.js`, `_shell_controls.js` και `main_shell.js` (όλα `< 450` γραμμές) με Top Bar Organization Switcher ορατό **μόνο** όταν `can_manage_platform_orgs === true` και υπάρχουν `>= 2` ενεργοί οργανισμοί (Zero Dead UI).
  - Εμφάνιση ενεργού οργανισμού και εναλλαγή μέσω `POST /api/v2/auth/switch-organization`, με καθαρισμό του `buildingUuid` και άμεσο reload του context (`buildingContextRefreshRequested`).
  - Ενημέρωση `tests/test_frontend_shells_contract.py` για τα νέα JS modules (`< 450` γραμμές, `data-guide-id` εκτός `<dialog>`, zero hardcoded strings).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py tests/test_frontend_foundation.py -v`


### - [ ] Βήμα 10: Contract Tests, Architecture & Final Verification `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen | Effort: Medium]`
- **Αρχεία:** `tests/test_frontend_shells_contract.py`, `tests/test_platform_org_service.py`, `tests/test_settings_and_iam_api.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Contract checks για `< 450` γραμμές, native dialogs, `data-guide-id`, i18n sync και zero hardcoded UI strings.
  - API/service checks για 404 gate, soft delete, exact-name, step-up, self-recovery και session mutation.
  - Ενημέρωση `ARCHITECTURE.md` με τα νέα service/router/frontend files και endpoints.
  - Full suite μόνο στο τελικό βήμα: `python3.10.exe -m pytest -v`.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο — Platform Organizations CRUD + Organization Switcher).
- **Επόμενο βήμα:** Βήμα 1 (`app/iam/step_up.py`, `app/services/_property_auth.py`, `tests/test_property_service.py`).
