# PROGRESS.md — Κύμα 1, Φάση 5F-2: Frontend Vanilla JS & Contract/Full Tests

> **Επιλεγμένη Αρχιτεκτονική:** Καθαρά Vanilla HTML5/CSS3/ES6+ Modules (χωρίς frameworks/bundlers, κάθε ενεργό αρχείο `< 450` γραμμές) για Onboarding Shells (`/setup`, `/claim`, `GET / -> 303 /setup`), Data I/O (`.xlsx` Export, Smart/Roundtrip Import με 10' TTL & server-side IBAN step-up, PDF Κουδουνιών), Settings/IAM UI (`settings.js` + 3 tab modules με 2FA TOTP SVG QR, Template Editor + Dual-Role 1-σέλιδη προεπισκόπηση, Magic Links copy-paste + 1-click επανέκδοση & SaaS read-only banner) και Tenant Portal Upgrade CTA, με σταθερά `data-guide-id` εκτός `<dialog>` και συγχρονισμένα `el.json`/`en.json`.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (10 Ατομικά Βήματα)

### - [ ] Βήμα 1: Onboarding Page Routes (`/`, `/setup`, `/claim`) & Redirect Guard `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: FastAPI route guards με εξάρτηση από FirstRunSetupService & ενημέρωση router tests.`
- **Αρχεία:** `app/routers/pages.py`, `tests/test_pages_and_manifests.py`
- **Τι θα γίνει:**
  - Στο `app/routers/pages.py`:
    - `GET /`: έλεγχος `FirstRunSetupService(iam_repo).is_setup_required()` (`iam_users == 0`) -> επιστροφή `303 See Other` προς `/setup` (με `_HTML_SECURITY_HEADERS`), αλλιώς σερβίρισμα `index.html`.
    - `GET /setup`: σερβίρισμα `setup.html` μόνο όταν `is_setup_required()` ή `is_self_registration_enabled()` (`ENABLE_SELF_REGISTRATION=true`), αλλιώς `HTTP 404` (με `_HTML_SECURITY_HEADERS`).
    - `GET /claim`: σερβίρισμα `claim.html` για Invite-to-Claim.
  - Ενημέρωση `tests/test_pages_and_manifests.py` ώστε να καλύπτει `GET / -> 303 /setup` σε κενή ΒΔ, `GET / -> 200` όταν υπάρχουν χρήστες, `GET /setup` (`200` vs `404`) και `GET /claim` (`200`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_pages_and_manifests.py -v`

### - [ ] Βήμα 2: Core API Wrappers για Onboarding, Data I/O, Settings & IAM `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Μηχανικά fetch wrappers πάνω στο υπάρχον _api_http.js χωρίς επιχειρησιακή λογική.`
- **Αρχεία:** `app/frontend/js/core/_api_onboarding_settings.js`, `app/frontend/js/core/api.js`
- **Τι θα γίνει:**
  - Δημιουργία `app/frontend/js/core/_api_onboarding_settings.js` (`< 250` γραμμές) με wrappers για:
    - Onboarding: `fetchSetupStatus`, `submitFirstRunSetup`, `submitSelfRegister`, `claimInvite`, `upgradeMagicLink`.
    - Data I/O: `buildExportXlsxUrl`, `buildDoorbellsPdfUrl`, `previewImportWorkbook` (`FormData`), `commitImportWorkbook`.
    - Settings & Templates: `fetchSettingsContext`, `patchSettingsProfile`, `changeSettingsPassword`, `setupTotp`, `confirmTotp`, `disableTotp`, `fetchTemplate`, `saveTemplate`, `deleteTemplate`, `previewTemplate`.
    - IAM Admin: `fetchIamUsers`, `createIamUser`, `patchIamUser`, `anonymizeIamUser`, `rotateUserInvite`, `grantIamRole`, `revokeIamRole`, `fetchMagicLinks`, `issueMagicLink`, `rotateMagicLink`, `revokeMagicLink`, `grantGracePeriod`.
  - Re-export από `app/frontend/js/core/api.js`.
- **Επαλήθευση:** Έλεγχος ES module syntax (`node --check` αν υπάρχει, ή `python3.10.exe -m pytest tests/test_frontend_foundation.py -v`).

### - [ ] Βήμα 3: Δίγλωσσα Λεξικά i18n (`onboarding`, `import_export`, `settings`, `tenant_portal`) `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Δηλωτική προσθήκη συγχρονισμένων κλειδιών μετάφρασης σε el.json και en.json.`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Προσθήκη συγχρονισμένων ενοτήτων `onboarding.*` (setup, self-registration, claim-invite), `import_export.*` (export theme/scope, smart/roundtrip import, mapping_overrides, 10' TTL countdown, IBAN step-up dialog, PDF κουδουνιών), `settings.*` (tabs, profile, password, 2FA SVG QR, templates, placeholder_catalog, Dual-Role preview, IAM users/GDPR, delegations, magic links, SaaS read-only banner) και `tenant_portal.upgrade_*` / `errors.subscription_required`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_foundation.py -v`

### - [ ] Βήμα 4: Onboarding Shell — First-Run Setup & Self-Registration (`setup.html` / `js/setup.js`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Standalone Vanilla HTML5/ES6+ φόρμα με mode detection από setup-status και auto-redirect.`
- **Αρχεία:** `app/frontend/setup.html`, `app/frontend/js/setup.js`
- **Τι θα γίνει:**
  - Δημιουργία minimal `app/frontend/setup.html` (`tokens.css`, `base.css`, `data-i18n`, zero admin chrome) για First-Run Setup / Self-Registration.
  - Δημιουργία `app/frontend/js/setup.js` (`< 250` γραμμές): φόρτωση `GET /api/v2/auth/setup-status`, δυναμικός τίτλος/endpoint (`first-run-setup` vs `register`), εναλλαγή γλώσσας, υποβολή φόρμας με `withButtonLock`, αποθήκευση locale & auto-redirect στο `res.shell_url || "/"`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_pages_and_manifests.py -v`

### - [ ] Βήμα 5: Invite-to-Claim Shell (`claim.html` / `js/claim.js`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Standalone Vanilla HTML5/ES6+ ροή ενεργοποίησης πρόσκλησης και ορισμού κωδικού.`
- **Αρχεία:** `app/frontend/claim.html`, `app/frontend/js/claim.js`
- **Τι θα γίνει:**
  - Δημιουργία minimal `app/frontend/claim.html` (`tokens.css`, `base.css`, `data-i18n`, zero admin chrome).
  - Δημιουργία `app/frontend/js/claim.js` (`< 220` γραμμές): ανάγνωση `token` από `URLSearchParams` (με fallback πεδίο αν λείπει), πεδία νέου κωδικού & επιβεβαίωσης (`minlength="8"`), υποβολή στο `POST /api/v2/auth/claim-invite` με `withButtonLock` & auto-redirect στο `res.shell_url || "/"`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_pages_and_manifests.py -v`

### - [ ] Βήμα 6: Εισαγωγή / Εξαγωγή & PDF Κουδουνιών (`import_export.js` + `_import_export_renderers.js`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Vanilla ES6+ view με state countdown, editable mapping overrides και native IBAN step-up <dialog>.`
- **Αρχεία:** `app/frontend/js/views/_import_export_renderers.js`, `app/frontend/js/views/import_export.js`
- **Τι θα γίνει:**
  - Χρήση των υπαρχουσών κλάσεων Table-to-Card (<768px) με data-label (χωρίς inline styles) στον πίνακα mapping_overrides και parseDecimalInput σε τυχόν αριθμητικά inputs.
  - Κάθε αρχείο `< 450` γραμμές, με σταθερά `data-guide-id` hooks (μόνο εκτός `<dialog>`).
  - **Export `.xlsx`:** Επιλογή `ExcelTheme` & `ExportScope` (ολόκληρος οργανισμός/κτήριο, sections, περίοδος) — παραμένει ενεργό και σε SaaS `expired`/`suspended`.
  - **Smart/Roundtrip Import:** Upload `.xlsx`/`.ods`/`.xls`, `mode` (`standard|smart`), `import_strategy`, `default_building_address`, `POST /api/v2/import/preview`.
  - **Preview & Commit:** Editable `mapping_overrides` (Smart mode) με επανυπολογισμό preview, live **10' TTL countdown** (`expires_at`), warnings/errors & **server-side IBAN step-up `<dialog>`** (`totp_code` όταν `requires_totp=true` ή `current_password`) πριν το `POST /api/v2/import/commit`.
  - **PDF Κουδουνιών:** Κάρτα λήψης `GET /api/v2/buildings/{uuid}/pdf/doorbells` (λειτουργεί και σε κενή ΒΔ με κατάλληλο fallback/μήνυμα).
  - Έλεγχος mobile Table-to-Card CSS & i18n keys (`el.json`/`en.json`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_data_io_api.py -v`

### - [ ] Βήμα 7: Settings Tabs — Προφίλ/2FA & Editor Προτύπων PDF (`_settings_profile_tab.js`, `_settings_templates_tab.js`) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Ασφαλής χειρισμός 2FA TOTP SVG QR, αλλαγής κωδικού, IBAN step-up και sandboxed Dual-Role PDF προεπισκόπησης.`
- **Αρχεία:** `app/frontend/js/views/_settings_profile_tab.js`, `app/frontend/js/views/_settings_templates_tab.js`
- **Τι θα γίνει:**
  - Κάθε αρχείο `< 450` γραμμές.
  - `_settings_profile_tab.js`: Φόρμα Προφίλ/Προσβασιμότητας (`PATCH /api/v2/settings/profile`), Αλλαγή Κωδικού (`POST /api/v2/settings/password`), **2FA TOTP** (`setup` με inline SVG QR & secret, `confirm`, `disable`), και Masked IBAN summaries (με step-up ενημέρωση).
  - `_settings_templates_tab.js`: Editor προτύπων PDF (`notice` / `receipt` αναλόγως `capabilities`), clickable `PLACEHOLDER_CATALOG` chips (εισαγωγή `{{...}}` στο `<textarea>`), αποθήκευση/επαναφορά (`PUT`/`DELETE /api/v2/settings/templates/{key}`) & **Dual-Role 1-σέλιδη Προεπισκόπηση PDF** (`POST /api/v2/settings/templates/{key}/preview` με `dual_role_combined`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_settings_and_iam_api.py -v`

### - [ ] Βήμα 8: Settings IAM Tab & Orchestrator (`_settings_iam_tab.js`, `settings.js`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Tabbed Settings orchestrator με Zero Dead UI capabilities, Magic Link UX & SaaS read-only banner.`
- **Αρχεία:** `app/frontend/js/views/_settings_iam_tab.js`, `app/frontend/js/views/settings.js`
- **Τι θα γίνει:**
  - Χρήση των υπαρχουσών κλάσεων Table-to-Card (<768px) με data-label (χωρίς inline styles) στους πίνακες χρηστών/ρόλων/magic links και parseDecimalInput στο πεδίο ημερών χάριτος (grace days).
  - Κάθε αρχείο `< 450` γραμμές.
  - `_settings_iam_tab.js`: User CRUD & GDPR anonymize (`DELETE /api/v2/iam/users/{uuid}`), Invite rotation (`invite-rotate`), 3-Silo Delegations/Roles (`POST /roles`, `DELETE /roles/{id}`), Magic Links με **copy-paste box**, **1-click `[Νέο Link / Επανέκδοση]`** & `navigator.share`, και `grant-grace-period` (όταν `can_grant_grace_period=true`).
  - `settings.js`: Orchestrator με tabs (`profile`, `templates`, `iam` βάσει `capabilities`), **SaaS read-only banner** όταν `subscription_status` είναι `expired` ή `suspended`, και σταθερά `data-guide-id` hooks (εκτός `<dialog>`).
  - Έλεγχος mobile Table-to-Card CSS & i18n keys (`el.json`/`en.json`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_settings_and_iam_api.py -v`

### - [ ] Βήμα 9: Tenant Portal Upgrade CTA & Main Shell Integration (`tenant_portal.js`, `main_shell.js`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Προσθήκη upgrade-magic-link CTA στο Tenant Portal και σύνδεση 5F-2 views στο Main Shell τηρώντας το όριο <450 γραμμών.`
- **Αρχεία:** `app/frontend/js/portals/_tenant_portal_renderers.js`, `app/frontend/js/portals/tenant_portal.js`, `app/frontend/js/main_shell.js`
- **Τι θα γίνει:**
  - `_tenant_portal_renderers.js` & `tenant_portal.js` (`< 450` γραμμές έκαστο): Προσθήκη conditional **Upgrade CTA** (όταν `vm.is_magic_link === true`) και `<dialog>` αναβάθμισης (`email`, `password`, `revoke_magic_link`) -> `POST /api/v2/auth/upgrade-magic-link` & auto-redirect.
  - `main_shell.js` (`< 450` γραμμές): Επαλήθευση routing/mounting για `#import-export` και `#settings` (συμπεριλαμβανομένης κενής ΒΔ), global `402` (`SubscriptionRequiredError`) friendly handling & σταθερά `data-guide-id` hooks.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_presenters_portal_and_oil.py tests/test_ui_api.py -v`

### - [ ] Βήμα 10: Contract Tests 5F-2, Ενημέρωση `ARCHITECTURE.md` & Full Test Suite `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Στατικά contract tests (line limits, data-guide-id, i18n sync), ενημέρωση ARCHITECTURE.md και τελική εκτέλεση pytest.`
- **Αρχεία:** `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Επέκταση `tests/test_frontend_shells_contract.py` για: ύπαρξη & HTML5/JS συμβάσεις των `setup.html`, `claim.html`, `setup.js`, `claim.js`, `import_export.js` (+ `_import_export_renderers.js`), `settings.js` (+ 3 tab modules), `tenant_portal.js` upgrade CTA, έλεγχο `< 450` γραμμών στα νέα/τροποποιημένα `.js`, `data-guide-id` εκτός `<dialog>` & 100% συγχρονισμό `el.json`/`en.json`.
  - Ενημέρωση `ARCHITECTURE.md` με τα νέα αρχεία & routes της Φάσης 5F-2.
  - Εκτέλεση **Full Test Suite**: `python3.10.exe -m pytest -v`.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο — Φάση 5F-2).
- **Επόμενο βήμα:** Βήμα 1 (`app/routers/pages.py`, `tests/test_pages_and_manifests.py`, `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)]` — Onboarding Page Routes `/`, `/setup`, `/claim` & Redirect Guard).
