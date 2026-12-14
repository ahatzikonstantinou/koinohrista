# PROGRESS.md — Κύμα 1 · Φάση 4A: Presenters (Zero Dead UI) & Design System (`tokens.css` / `utils.js`)

> **Επιλεγμένη Αρχιτεκτονική:** Pure Hexagonal `app/presenters/` (εξάρτηση μόνο από Repository Ports, `SiloPolicyEngine`, `CountryRegistry` & `app/engines/`, zero SQLAlchemy/FastAPI) με thin `app/routers/ui.py` (`/api/v2/ui/*`), `target_role`-only Multi-Role Workspace Switcher (μόνο για χρήστες με ≥2 ρόλους), καθαρό διαχωρισμό period instances vs `specific_bill` στην Καρτέλα Ενοίκου/Συνιδιοκτήτη (χωρίς `preflight_flags` — Single Source of Truth στη 4C), 2-axis Design System (`data-theme` Light/Dark/High Contrast + `data-accent` `warm` `#C2410C` / `calm` `#0F766E` / `custom` 6-digit HEX με auto-contrast & lock σε `high_contrast`, `rem` 100/120/140%, Logical Properties, 48x48px touch targets, `--guide-offset-top`), και Vanilla ES6 `parseDecimalInput()` (string normalization για κόμμα `,`).
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (7 Ατομικά Βήματα)

### - [ ] Βήμα 1: IAM Session Role Switching (`update_session_active_role` & `switch_session_role`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Καθαρή επέκταση υπάρχοντος IAMRepositoryPort, SQLAlchemyIAMRepository και LocalBuiltInAuthProvider με στοχευμένα unit tests.`
- **Αρχεία:** `app/repositories/iam_interfaces.py`, `app/repositories/iam_repo.py`, `app/iam/local_provider.py`, `tests/test_iam_auth.py`
- **Τι θα γίνει:**
  - Προσθήκη `update_session_active_role(public_uuid, active_role, *, organization_id=None, at=None)` στο `IAMRepositoryPort` και υλοποίηση στο `SQLAlchemyIAMRepository`.
  - Προσθήκη `switch_session_role(session_uuid, target_role, *, organization_uuid=None, as_of=None) -> ActorContext` στο `LocalBuiltInAuthProvider`:
    - Επαληθεύει ενεργό, μη-ανακληθέν session, απορρίπτει magic links, ελέγχει ότι ο χρήστης κατέχει ενεργά τον `target_role` στον οργανισμό (μέσω `list_active_user_roles`), ενημερώνει το `active_role` του session, καταγράφει εγγραφή στο `iam_audit_logs` (`session_role_switched`) και επιστρέφει το νέο `ActorContext`.
  - Προσθήκη unit tests στο `tests/test_iam_auth.py` (happy path, unauthorized role rejection, revoked/expired session rejection, audit log entry).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_iam_auth.py tests/test_iam_repo.py -v`

### - [ ] Βήμα 2: `UIContextPresenter` — Shells, Multi-Role Switcher & Zero Dead UI `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Pure hexagonal presenter με Pydantic v2 ViewModels, cascade module filtering και AST purity tests.`
- **Αρχεία:** `app/presenters/__init__.py`, `app/presenters/context.py`, `tests/test_presenters_context.py`
- **Τι θα γίνει:**
  - Δημιουργία πακέτου `app/presenters/` με αυστηρή αποσύνδεση (zero SQLAlchemy, zero FastAPI imports).
  - Υλοποίηση `UIContextPresenter` & frozen Pydantic v2 ViewModels (`UIContextViewModel`, `WorkspaceOption`, `WorkspaceSwitcherViewModel`, `NavItemViewModel`, `AccessibilityPreferencesViewModel`):
    - Shell mapping: `main_workspace` (`/`) για management ρόλους (`org_admin`, `building_admin`, `unit_owner`, `co_owner`, `property_manager`, `accountant`) vs Minimal Portal Shells (`/portal/tenant`, `/portal/field`, `/portal/agent`).
    - Multi-Role Workspace Switcher: 1 εγγραφή ανά διακριτό ενεργό ρόλο, `show=True` μόνο όταν υπάρχουν ≥2 διακριτοί ρόλοι και `not actor.is_magic_link`· `return_to_management_url="/"` μόνο μέσα σε Minimal Portal όταν ο χρήστης διαθέτει και management ρόλο.
    - Zero Dead UI: επίλυση `EffectiveConfig` (`CountryRegistry`) και φιλτράρισμα `navigation_items` & `enabled_modules` βάσει `Role ∩ Active Modules ∩ Silo` (π.χ. πλήρης παράλειψη `heating_oil` όταν `has_oil_tank=False`).
    - Adaptive Density (`1–4` διαμερίσματα → `bento_cards`, `5+` → `compact_grid`, με override από `ui_preferences_json["density"][screen][building_uuid]`) και Accessibility (`theme_mode`, `accent_preset` `warm|calm|custom`, `accent_custom_hex` 6-digit HEX, `font_scale_pct` `100|120|140`, `ui_language`, `text_direction`).
  - Δημιουργία `tests/test_presenters_context.py` (συμπεριλαμβανομένου AST purity test για zero SQLAlchemy/FastAPI imports).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_presenters_context.py -v`

### - [ ] Βήμα 3: `DashboardPresenter` — Silo-Scoped Bento KPIs & Εκκρεμότητες Περιόδου `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Σύνθεση δεδομένων από 3 repository ports με αυστηρό 3-Silo filtering, Decimal αθροίσεις και Zero Dead UI rules.`
- **Αρχεία:** `app/presenters/dashboard_presenter.py`, `app/presenters/__init__.py`, `tests/test_presenters_dashboard.py`
- **Τι θα γίνει:**
  - Υλοποίηση `DashboardPresenter` & frozen Pydantic v2 ViewModels (`DashboardViewModel`, `DashboardKpiCard`, `PendingActionItem`, `OilSummaryCard`) πάνω σε `BuildingRepositoryPort`, `LedgerRepositoryPort`, `SiloPolicyEngine` & `CountryRegistry`:
    - Υποχρεωτικός έλεγχος πρόσβασης μέσω `SiloPolicyEngine` (raising `SiloAccessDeniedError` για 404 Zero Enumeration).
    - Bento KPIs για `(building_uuid, year, month)` αυστηρά φιλτραρισμένα ανά Silo (π.χ. `unit_owner`/`co_owner` βλέπει μόνο τα δικά του διαμερίσματα· `building_admin` μόνο `BUILDING_SILO`).
    - Λίστα εκκρεμοτήτων (`pending_actions`): ληξιπρόθεσμα period assessments, ανεξόφλητες `specific_bill` δαπάνες, επερχόμενες υπενθυμίσεις `reminder_start_date` και `pending_review` πληρωμές (μόνο για αρμόδιους ρόλους).
    - Κάρτα πετρελαίου (`oil_summary`): περιλαμβάνεται **μόνο** όταν `has_oil_tank == True` (`None` αλλιώς — Zero Dead UI).
  - Εξαγωγή στο `app/presenters/__init__.py` & unit tests στο `tests/test_presenters_dashboard.py` (3-Silo isolation, `has_oil_tank=False`, `Decimal` KPIs, AST purity).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_presenters_dashboard.py -v`

### - [ ] Βήμα 4: `UnitsPresenter` — Adaptive Λίστα & Καρτέλα Ενοίκου/Συνιδιοκτήτη `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Σύνθετη παρουσίαση ανεξόφλητων period instances vs specific_bill, usufruct/bare_ownership και Silo boundaries.`
- **Αρχεία:** `app/presenters/units_presenter.py`, `app/presenters/__init__.py`, `tests/test_presenters_units.py`
- **Τι θα γίνει:**
  - Υλοποίηση `UnitsPresenter` & frozen Pydantic v2 ViewModels (`UnitsListViewModel`, `UnitSummaryItem`, `UnitCardViewModel`, `UnpaidPeriodAssessmentItem`, `SpecificBillDueItem`):
    - `present_units_list(...)`: resolved `density` (`bento_cards` vs `compact_grid`), ταξινόμηση/φίλτρο `overdue_first`, σύνοψη ανά διαμέρισμα και `quick_action` με `smart_prefill_amount` (ακριβές οφειλόμενο υπόλοιπο).
    - `present_unit_card(...)` (Καρτέλα Ενοίκου / Συνιδιοκτήτη): αυστηρός διαχωρισμός σε 2 καθαρές ενότητες:
      1. `unpaid_period_assessments`: ενιαία ανεξόφλητα κοινόχρηστα ανά περίοδο/instance `(year, month)` (`CommonChargeAssessmentRecord` + `CommonChargeStatementRecord`, status `unpaid|partially_paid|paid`, `amount_due`, `amount_paid`, `balance_due`, read-only breakdown των δαπανών του statement, χωρίς per-bill εξόφληση, εξαίρεση `bare_ownership`).
      2. `specific_bills`: ειδικής παρακολούθησης δαπάνες (`include_in_monthly_sheet=False`, `track_settlement=True`) με παρακολούθηση εξόφλησης ανά δαπάνη & ανά υπόχρεο (`lease_payer` / `unit_owner`), `provider_paid_date` και `has_receipt_document`.
  - Εξαγωγή στο `app/presenters/__init__.py` & unit tests στο `tests/test_presenters_units.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_presenters_units.py -v`

### - [ ] Βήμα 5: Thin UI API Router (`app/routers/ui.py`) & Ενσωμάτωση στο `app/main.py` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Standard FastAPI def endpoints με Pydantic request/response schemas, Silo dependencies και integration tests.`
- **Αρχεία:** `app/routers/ui.py`, `app/routers/__init__.py`, `app/main.py`, `tests/test_ui_api.py`
- **Τι θα γίνει:**
  - Υλοποίηση σύγχρονων `def` FastAPI endpoints με `get_current_actor`, 404 Zero Enumeration & `public_uuid` only:
    - `GET /api/v2/ui/context` (προαιρετικά `building_uuid`, `screen`)
    - `GET /api/v2/ui/dashboard` (`building_uuid`, `year`, `month`)
    - `GET /api/v2/ui/units` (`building_uuid`, `year`, `month`, `sort`)
    - `GET /api/v2/ui/units/{apartment_uuid}` (`year`, `month`)
    - `POST /api/v2/ui/workspace/switch` (`{"target_role": "..."}`, επιστρέφει νέο `UIContextViewModel`)
    - `PATCH /api/v2/ui/preferences` (ενημέρωση `theme_mode`, `font_scale_pct`, `accent_preset`, `accent_custom_hex` με strict `^#[0-9A-Fa-f]{6}$` validation, `density` ανά `screen` + `building_uuid`).
  - Εξαγωγή `ui_router` στο `app/routers/__init__.py` και εγγραφή στο `app/main.py`.
  - Integration tests με `TestClient` στο `tests/test_ui_api.py` (auth, 404 Zero Enumeration, workspace switch, preferences persistence, invalid HEX rejection).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_ui_api.py -v`

### - [ ] Βήμα 6: Design System (`app/frontend/css/tokens.css`) & Αρχικά Λεξικά i18n (`el.json`, `en.json`) `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Καθαρό CSS Design Tokens αρχείο (zero frameworks) και συγχρονισμένα δηλωτικά JSON λεξικά.`
- **Αρχεία:** `app/frontend/css/tokens.css`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Δημιουργία `app/frontend/css/tokens.css`:
    - `data-theme="light" | "dark" | "high_contrast"` (WCAG AA+ παλέτες §7.2.2, `2px solid #000000` lock στο `high_contrast`).
    - `data-accent="warm" | "calm" | "custom"` (`warm` `#C2410C` default, `calm` `#0F766E`, override αγνοημένο στο `high_contrast`).
    - `data-font-scale="100" | "120" | "140"` (`rem` scaling σε όλες τις διαστάσεις).
    - Touch targets (`--touch-target-min: 3rem`, `--touch-gap-min: 0.5rem`), CSS Logical Properties (`margin-inline-*`, `padding-inline-*`, `inset-inline-*`).
    - Contextual Guide tokens (`--topbar-height`, `--guide-bar-height`, `--guide-offset-top`, `[data-guide-id] { scroll-margin-top: var(--guide-offset-top); }`) & `@media (prefers-reduced-motion: reduce)`.
  - Δημιουργία συγχρονισμένων `app/frontend/locales/el.json` & `app/frontend/locales/en.json` με τα ίδια κλειδιά για shells, navigation, workspace switcher, theme/accent/font controls, density, status badges & Καρτέλα Ενοίκου/Συνιδιοκτήτη.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_locale_utils.py -v`

### - [ ] Βήμα 7: Vanilla ES6 `utils.js` (`parseDecimalInput`), Frontend Foundation Tests & `ARCHITECTURE.md` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Καθαρό ES6+ module με decimal parsing & WCAG luminance helpers, validation tests και τελικός έλεγχος full suite.`
- **Αρχεία:** `app/frontend/js/utils.js`, `tests/test_frontend_foundation.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Δημιουργία pure Vanilla ES6+ `app/frontend/js/utils.js`:
    - `parseDecimalInput(raw)`: υποστήριξη κόμματος `,` & τελείας `.`, χιλιάδων, συμβόλων νομίσματος/κενών, αρνητικών, επιστροφή κανονικοποιημένου decimal string (ή `null` για άκυρη είσοδο) για `<input type="text" inputmode="decimal">`.
    - `formatDecimalDisplay(value, locale)`, `formatCurrency(value, currency, locale)`.
    - `computeContrastTextColor(hex)` (WCAG relative luminance για custom accent HEX) & `applyAccessibilityPreferences({ themeMode, accentPreset, accentCustomHex, fontScalePct, dir })`.
  - Δημιουργία `tests/test_frontend_foundation.py` (parity `el.json` ↔ `en.json`, έλεγχος required CSS tokens / logical properties / `--guide-offset-top` στο `tokens.css`, structural checks για `utils.js` exports).
  - Ενημέρωση `ARCHITECTURE.md` με `app/presenters/`, `app/routers/ui.py`, `app/frontend/` και νέα tests.
  - Εκτέλεση πλήρους test suite ως τελικό βήμα της Φάσης 4A.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο Φάσης 4A).
- **Επόμενο βήμα:** Βήμα 1 (`app/repositories/iam_interfaces.py`, `app/repositories/iam_repo.py`, `app/iam/local_provider.py`, `tests/test_iam_auth.py`, `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)]` — IAM Session Role Switching).
