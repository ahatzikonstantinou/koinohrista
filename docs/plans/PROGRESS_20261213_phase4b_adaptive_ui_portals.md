# PROGRESS.md — Κύμα 1 — Φάση 4B: Adaptive UI & Minimal Portal Shells

> **Επιλεγμένη Αρχιτεκτονική:** Static HTML Entrypoints (`/` Main Workspace Shell με lazy-loaded Vanilla ES6+ views & `/portal/tenant` Minimal Portal Shell με ανεξάρτητο PWA manifest και `PORTAL_SHELLS` registry για Κύμα 2 `/portal/field`, `/portal/agent`), κοινό `app/frontend/js/core/` + CSS πάνω στο `tokens.css`, Hexagonal Presenters (`TenantPortalPresenter`, `HeatingOilWhatIfPresenter`) με Zero Dead UI & 404 Zero Enumeration, `app/routers/auth.py` (`GET /m/{token}` -> `HttpOnly; SameSite=Strict` cookie + `303` redirect σε `/portal/tenant` με `Referrer-Policy: no-referrer`), client-side 8s delayed-commit Undo (`Idempotency-Key` + `keepalive` flush σε `visibilitychange`/`pagehide`), `type="text" inputmode="decimal"` με `parseDecimalInput()`, και `data-guide-id` hooks αποκλειστικά στο κύριο DOM.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (12 Ατομικά Βήματα)

### - [ ] Βήμα 1: Auth & Magic-Link Session Router (`app/routers/auth.py`) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Ασφαλής διαχείριση session/magic-link cookies, 303 redirect χωρίς διαρροή token στο URL και integration tests ασφαλείας.`
- **Αρχεία:** `app/routers/auth.py`, `app/iam/dependencies.py`, `app/routers/__init__.py`, `tests/test_auth_api.py`
- **Τι θα γίνει:**
  - Υλοποίηση `POST /api/v2/auth/login` (έλεγχος credentials μέσω `BaseAuthProvider`, έκδοση `HttpOnly; SameSite=Strict` `koinohrista_session` cookie + `Secure` όταν HTTPS/prod) και `POST /api/v2/auth/logout` (ανάκληση session + διαγραφή cookie).
  - Υλοποίηση `GET /m/{token}`: επικύρωση 256-bit magic link μέσω `BaseAuthProvider`, ρύθμιση `HttpOnly; SameSite=Strict` cookie και ακαριαίο `303 See Other` redirect στο `/portal/tenant` (ώστε το token να αφαιρείται άμεσα από το URL), με headers `Referrer-Policy: no-referrer` και `Cache-Control: no-store`.
  - Ενημέρωση `get_current_actor` στο `app/iam/dependencies.py` ώστε το `koinohrista_session` cookie να επιλύει και magic-link tokens (όπως ήδη κάνει το `Bearer`), χωρίς να παρακάμπτει το 3-Silo enforcement.
  - Unit & integration tests στο `tests/test_auth_api.py` (login/logout, valid/invalid/expired magic link, cookie flags, `303` redirect, `Referrer-Policy: no-referrer`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_auth_api.py tests/test_iam_dependencies.py -v`

### - [ ] Βήμα 2: Pure Hexagonal Presenters (`TenantPortalPresenter` & `HeatingOilWhatIfPresenter`) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Καθαρή hexagonal λογική πάνω σε repositories/engines (zero SQLAlchemy/FastAPI deps), anti-phishing Trust Banner και 3-Silo/Zero Dead UI απομόνωση.`
- **Αρχεία:** `app/presenters/portal_tenant.py`, `app/presenters/heating_oil_whatif.py`, `app/presenters/__init__.py`, `tests/test_presenters_portal_and_oil.py`
- **Τι θα γίνει:**
  - Δημιουργία `TenantPortalPresenter` (`TenantPortalViewModel`, `TrustBannerViewModel`, `CopyHelpersViewModel`) με αυστηρό `TENANCY_SILO` scope:
    - **Trust Banner (Anti-Phishing):** δικαιούχος, όνομα κτηρίου, κατάσταση IBAN lock (`iban_lock_verified`) και υποχρεωτικά εξατομικευμένο ιστορικό τελευταίας πληρωμής ενοίκου (`last_payment_amount`, `last_payment_date`, `last_payment_currency`, `is_first_payment: bool`).
    - **Copy-Helpers:** `iban_display`, `amount_due`, `payment_reference`, PDF links (`receipt`/`notice`), read-only ανάλυση οφειλών περιόδου και `workspace_switcher` (κουμπί επιστροφής μόνο για multi-role χρήστες).
  - Δημιουργία `HeatingOilWhatIfPresenter` (`OilWhatIfRequest`, `OilWhatIfViewModel`, `OilWhatIfApartmentShare`): καλεί το `app/engines/inventory_settlement_engine.py` για αμφίδρομο υπολογισμό (`liters`, `unit_price`, `total_cost`) & live κατανομή ανά διαμέρισμα χωρίς εγγραφή στη ΒΔ, με `has_oil_tank` guard (HTTP 400) και 3-Silo έλεγχο.
  - Unit + AST purity tests (zero SQLAlchemy/FastAPI imports) στο `tests/test_presenters_portal_and_oil.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_presenters_portal_and_oil.py -v`

### - [ ] Βήμα 3: Thin UI API Extensions (Tenant Portal, Heating Oil What-If & Idempotent Quick Payment) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Προσθήκη 3 thin FastAPI endpoints στο app/routers/ui.py με 404 Zero Enumeration και Idempotency-Key.`
- **Αρχεία:** `app/routers/ui.py`, `tests/test_ui_api.py`
- **Τι θα γίνει:**
  - Προσθήκη `GET /api/v2/ui/portal/tenant` (delegate σε `TenantPortalPresenter`, 404 Zero Enumeration).
  - Προσθήκη `POST /api/v2/ui/heating-oil/what-if` (delegate σε `HeatingOilWhatIfPresenter`, HTTP 400 αν `has_oil_tank=False`, 404 Zero Enumeration).
  - Προσθήκη `POST /api/v2/ui/payments/quick` με υποστήριξη `Idempotency-Key` header (αποτροπή διπλοκαταχώρησης από delayed commit / `keepalive` flush, `Decimal` validation, Silo write check & append-only `IamAuditLog`).
  - Επέκταση `tests/test_ui_api.py` για τα 3 νέα endpoints (συμπεριλαμβανομένων idempotency replay, 404 Zero Enumeration & `has_oil_tank=False` 400).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_ui_api.py -v`

### - [ ] Βήμα 4: Static Mount, Pages & Portal Registry Router + PWA Manifests `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Καθαρή καλωδίωση static/HTML routes, security headers και ανεξάρτητων PWA manifests με έτοιμο registry για Κύμα 2.`
- **Αρχεία:** `app/routers/pages.py`, `app/main.py`, `app/frontend/manifest.json`, `app/frontend/portals/tenant.manifest.json`, `tests/test_pages_and_manifests.py`
- **Τι θα γίνει:**
  - Mount `/static` -> `app/frontend` στο `app/main.py` μέσω `pathlib.Path` και καταχώρηση `auth_router` & `pages_router`.
  - Δημιουργία `app/routers/pages.py` με `PORTAL_SHELLS` registry (ώστε `/portal/field` & `/portal/agent` να προστίθενται δηλωτικά στο Κύμα 2): `GET /`, `GET /manifest.json`, `GET /portal/tenant`, `GET /portal/tenant/manifest.json` με security headers (`Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`).
  - Δημιουργία `app/frontend/manifest.json` (`start_url: "/"`, `scope: "/"`) και ανεξάρτητου `app/frontend/portals/tenant.manifest.json` (`start_url: "/portal/tenant"`, `scope: "/portal/tenant"`).
  - Tests στο `tests/test_pages_and_manifests.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_pages_and_manifests.py -v`

### - [ ] Βήμα 5: Vanilla CSS3 Design System Stylesheets (`base.css`, `workspace.css`, `portal.css`) `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Καθαρό CSS3 styling πάνω στο υπάρχον tokens.css χωρίς επιχειρησιακή λογική.`
- **Αρχεία:** `app/frontend/css/base.css`, `app/frontend/css/workspace.css`, `app/frontend/css/portal.css`
- **Τι θα γίνει:**
  - `base.css`: reset, ρευστή τυπογραφία `rem`, CSS Logical Properties (`margin-inline-*`, `padding-inline-*`, RTL-ready), touch targets `>= 3rem` (`48px`), focus rings, skeleton loaders, `scroll-margin-top: var(--guide-offset-top)`, native `<dialog>` & `popover="auto"` styling.
  - `workspace.css`: Sticky Top Bar, Desktop Sidebar + Mobile Bottom Nav + `+` Quick Action FAB, Adaptive Bento Cards Grid (1–4) vs Compact Data Grid + `<dialog>` Side Drawer (5+) με Table-to-Card mobile μετατροπή (`< 768px`), 8s Undo Toast bar.
  - `portal.css`: Ελαφρύ stylesheet για Minimal Portals (Trust Banner με anti-phishing highlight, μεγάλα 1-tap Copy-Helper κουμπιά με πράσινη `✓` κατάσταση, zero admin chrome).
- **Επαλήθευση:** Έλεγχος συντακτικής εγκυρότητας CSS και επαλήθευση ότι δεν υπάρχουν `left`/`right` hardcoded properties ή frameworks (`tests/test_frontend_foundation.py`).

### - [ ] Βήμα 6: Δίγλωσσα Λεξικά i18n (`el.json` & `en.json`) για Φάση 4B `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Δηλωτική ενημέρωση λεξικών el.json & en.json με αυτόματο parity test.`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_frontend_foundation.py`
- **Τι θα γίνει:**
  - Ταυτόχρονη προσθήκη όλων των κλειδιών i18n για: Auth/Login, Top Bar & Global Period Selector, Workspace Switcher, Accessibility Popover, Density Toggle (`[ ⊞ Κάρτες | ☰ Λίστα ]`), Quick Payment Dialog & `<details>` Progressive Disclosure, 8s Undo Toast (`Αναίρεση`), Heating Oil What-If calculator, Tenant Portal (Trust Banner, τελευταία πληρωμή / ένδειξη 1ης πληρωμής, Copy-Helpers, PWA install hint, `[← Επιστροφή στη Διαχείριση]`).
  - Επιβεβαίωση 100% key parity μέσω `tests/test_frontend_foundation.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_foundation.py -v`

### - [ ] Βήμα 7: Shared Vanilla ES6+ Core (`api.js`, `i18n.js`, `store.js`, `ui_primitives.js`) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Κρίσιμος client-side μηχανισμός 8s delayed-commit Undo με Idempotency-Key + keepalive flush σε visibilitychange/pagehide, event bus & i18n.`
- **Αρχεία:** `app/frontend/js/core/api.js`, `app/frontend/js/core/i18n.js`, `app/frontend/js/core/store.js`, `app/frontend/js/core/ui_primitives.js`
- **Τι θα γίνει:**
  - `api.js`: `fetch` client (`credentials: "same-origin"`), generator `Idempotency-Key` (`crypto.randomUUID()`), φιλική μετατροπή HTTP errors σε i18n μηνύματα, button idempotency lock.
  - `i18n.js`: φόρτωση `/static/locales/{lang}.json`, `t(key, params)` & DOM hydration (`data-i18n`, `data-i18n-aria`).
  - `store.js`: Global Period (`year`, `month` -> εκπομπή `periodChanged` custom event), Building, Active Role (`roleChanged` custom event), συγχρονισμός `applyAccessibilityPreferences()` + `localStorage` cache για αποφυγή FOUC.
  - `ui_primitives.js`: **8s Delayed-Commit Undo Toast** (countdown 8s, κουμπί `[Αναίρεση]` ακυρώνει το pending commit, αυτόματο flush μέσω `fetch(..., { keepalive: true })` με `Idempotency-Key` στα events `visibilitychange` (`hidden`) & `pagehide`), native `<dialog>` modal/drawer helper, Copy-Helper (2s `✓`), Web Share helper.
- **Επαλήθευση:** Έλεγχος ES6 imports/exports και validation script/test (`python3.10.exe -m pytest tests/test_frontend_foundation.py -v`).

### - [ ] Βήμα 8: Main Workspace Shell (`app/frontend/index.html` & `app/frontend/js/main_shell.js`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Συναρμολόγηση semantic HTML5 shell, Top Bar, Multi-Role Switcher, [ ? ] slot και lazy ES6+ view router.`
- **Αρχεία:** `app/frontend/index.html`, `app/frontend/js/main_shell.js`
- **Τι θα γίνει:**
  - Semantic HTML5 (`<header>`, `<nav>`, `<main>`, Mobile Bottom Nav + `+` FAB, native `<dialog>` για Login σε `401` και `popover="auto"` για Accessibility/Theme/Font Scale/Language).
  - Sticky Global Month/Year dropdowns (εκπέμπουν `periodChanged` χωρίς reload), Building selector, Multi-Role Workspace Switcher (εμφανίζεται μόνο αν `workspace_switcher.show`, καλεί `POST /api/v2/ui/workspace/switch`, εκπέμπει `roleChanged` ή μεταβαίνει σε `/portal/...`).
  - Μόνιμο **`[ ? ]` toggle slot** (`data-guide-id="guide-toggle-btn"`, έτοιμο για Φάση 4C) και σταθερά `data-guide-id` στα κύρια DOM controls (ποτέ μέσα σε `showModal()`).
  - Auto-redirect αν `context.shell_url !== "/"` και lazy ES6+ module loader (`import(\`./views/${viewId}.js\`)`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_pages_and_manifests.py -v`

### - [ ] Βήμα 9: Lazy Views — Dashboard & Adaptive Units (`dashboard.js`, `units.js`) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Δύο λειτουργικά modes (Bento Cards 1–4 vs Compact Data Grid + Side Drawer 5+), smart pre-filled Quick Payment με 8s delayed-commit Undo και mobile comma normalization.`
- **Αρχεία:** `app/frontend/js/views/dashboard.js`, `app/frontend/js/views/units.js`
- **Τι θα γίνει:**
  - `dashboard.js`: Rendering Bento KPI cards, Pending Actions list, conditional `OilSummaryCard` (Zero Dead UI), live ανανέωση στο `periodChanged`.
  - `units.js`: Adaptive rendering (**Bento Cards** για 1–4 διαμερίσματα vs **Compact Data Grid + `<dialog>` Side Drawer** για 5+) με toggle `[ ⊞ Κάρτες | ☰ Λίστα ]` (`PATCH /api/v2/ui/preferences`), 2-section Unit Card (read-only `<details>` ανάλυση κοινοχρήστων + specific bills), 1-tap Smart Pre-filled Quick Payment `<dialog>` με `type="text" inputmode="decimal"` + `parseDecimalInput()`, `<details>` Progressive Disclosure & 8s Delayed-Commit Undo Toast. Σταθερά `data-guide-id` hooks αποκλειστικά στο κύριο DOM.
- **Επαλήθευση:** Έλεγχος ES6 syntax & contract tests (`python3.10.exe -m pytest tests/test_ui_api.py -v`).

### - [ ] Βήμα 10: Lazy View — Heating Oil Bidirectional & What-If Preview (`heating_oil.js`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Αμφίδρομος υπολογισμός με mobile κόμμα και live What-If preview πάνω στο έτοιμο API.`
- **Αρχεία:** `app/frontend/js/views/heating_oil.js`
- **Τι θα γίνει:**
  - Αμφίδρομος υπολογισμός (`Λίτρα × Τιμή/Λίτρο ↔ Σύνολο`) με `type="text" inputmode="decimal"` + `parseDecimalInput()` και live `<output>` elements.
  - Debounced κλήση `POST /api/v2/ui/heating-oil/what-if` για ακαριαία προεπισκόπηση κατανομής ανά διαμέρισμα χωρίς αποθήκευση, Zero Dead UI guard αν `has_oil_tank === false`, σταθερά `data-guide-id` hooks στο κύριο DOM.
- **Επαλήθευση:** Έλεγχος ES6 syntax & API συμβατότητας (`python3.10.exe -m pytest tests/test_ui_api.py -v`).

### - [ ] Βήμα 11: Minimal Tenant Portal Shell (`portals/tenant.html` & `js/portals/tenant_portal.js`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Ελαφρύ Zero-Friction Portal με Trust Banner, Copy-Helpers, ανεξάρτητο PWA manifest & conditional return button.`
- **Αρχεία:** `app/frontend/portals/tenant.html`, `app/frontend/js/portals/tenant_portal.js`
- **Τι θα γίνει:**
  - Ελαφρύ HTML entrypoint συνδεδεμένο με `/portal/tenant/manifest.json` & `portal.css` (χωρίς admin sidebar/menus, χωρίς `[ ? ]` sticky wizard bar — μόνο `popover="auto"` επεξηγήσεις & στατική κάρτα εγκατάστασης PWA).
  - **Trust Banner:** Δικαιούχος, IBAN lock status badge, και εξατομικευμένο ιστορικό τελευταίας πληρωμής (ποσό & ημερομηνία, ή ένδειξη 1ης πληρωμής).
  - Sticky Period Selector (`periodChanged`), `<details>` ανάλυση οφειλών περιόδου, 1-tap **Smart Copy-Helpers** (`[Αντιγραφή IBAN]`, `[Αντιγραφή Ποσού]`, `[Αντιγραφή Αιτιολογίας]` με 2s `✓`), PDF download links (`receipt`/`notice`), και διακριτικό **`[← Επιστροφή στη Διαχείριση]`** μόνο όταν `workspace_switcher.return_to_management_url != null`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_pages_and_manifests.py tests/test_ui_api.py -v`

### - [ ] Βήμα 12: Frontend Contract Tests, Full Test Suite & Συγχρονισμός `ARCHITECTURE.md` `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Τελικοί contract έλεγχοι, full pytest suite και ενημέρωση ARCHITECTURE.md.`
- **Αρχεία:** `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Δημιουργία `tests/test_frontend_shells_contract.py`: επαλήθευση `data-guide-id` (παρουσία στο κύριο DOM, απουσία μέσα σε `<dialog>` modals), χρήση `type="text" inputmode="decimal"` (ποτέ `type="number"` για χρηματικά/δεκαδικά πεδία), απουσία απαγορευμένων βιβλιοθηκών/hardcoded strings, εγκυρότητα manifests (`scope`/`start_url`) και `el.json`↔`en.json` parity.
  - Εκτέλεση πλήρους test suite (`python3.10.exe -m pytest -v`) — 0 αποτυχίες.
  - Πλήρης συγχρονισμός του `ARCHITECTURE.md` με όλα τα νέα αρχεία, presenters, routers και endpoints της Φάσης 4B.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο — Φάση 4B).
- **Επόμενο βήμα:** Βήμα 1 (`app/routers/auth.py`, `app/iam/dependencies.py`, `app/routers/__init__.py`, `tests/test_auth_api.py`, `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)]` — Auth & Magic-Link Session Router με `303` redirect & `Referrer-Policy: no-referrer`).
