# PROGRESS.md — Αποσύνδεση Διαχειριστή–Ιδιοκτήτη, Κύκλος Κοινοχρήστων & Multi-Role Workspace (§10)

> **Επιλεγμένη Αρχιτεκτονική:** Πλήρης αποσύνδεση του `BUILDING_SILO` από τα μισθωτήρια μέσω `apartment_occupancy_periods` (Α/Κ με ημερομηνίες & στοιχεία επικοινωνίας ενοίκου) και πεδίων επικοινωνίας στο `unit_owners`, κοινόχρηστα αυστηρά ανά διαμέρισμα (όχι ανά συγκάτοικο), κύκλος έκδοσης 2 καταστάσεων (`draft → issued` όπου `issued` = αποστολή ειδοποιητηρίων) με ρύθμιση κτηρίου `post_issue_correction_mode` (`reissue` vs `carryover_adjustment`), multi-role checkboxes (`ActorContext.active_roles`) για ταυτόχρονη ενεργοποίηση management ρόλων (με απομονωμένα Portals), ενοποιημένη σελίδα «Κοινόχρηστα» (Δαπάνες | Έκδοση & Ειδοποιητήρια | Εισπράξεις) με 1-click εξόφληση, ρολο-κεντρική καρτέλα διαμερίσματος, και σύνδεση διαχειριστή–ιδιοκτήτη με Κωδικό Σύνδεσης + προαιρετικό Opt-in Discovery (Zero Enumeration). Βλ. `docs/FINAL_SYSTEM_ARCHITECTURE.md` §10.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (12 Ατομικά Βήματα)

### - [ ] Βήμα 1: Migration `0022_occupancy_multirole_linking` & ORM Models `[Δυσκολία: High] | Αιτιολόγηση δυσκολίας: DB-agnostic Alembic migration (render_as_batch=True) με 3 νέους πίνακες, composite org-scoped FKs, check constraints και επεκτάσεις σε buildings/unit_owners/statements/iam_sessions/iam_organizations`
- **Αρχεία:** `app/db/models/building.py`, `app/db/models/ledger.py`, `app/db/models/iam.py`, `alembic/versions/0022_occupancy_multirole_linking.py`, `tests/test_db_agnostic_and_alembic.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§3), `docs/FINAL_SYSTEM_ARCHITECTURE.md` (§10.1, §10.3, §10.4, §10.6)
- **Τι θα γίνει:**
  - `app/db/models/building.py`:
    - Νέος πίνακας `ApartmentOccupancyPeriod` (`apartment_occupancy_periods`): `id`, `public_uuid`, `organization_id`, `building_id`, `apartment_id`, `status` (`occupied|vacant|owner_occupied`), `valid_from` (`Date`), `valid_to` (`Date`, nullable, check `valid_to IS NULL OR valid_to >= valid_from`), `occupant_display_name`, `contact_email`, `contact_phone`, `postal_address`, `preferred_delivery` (`email|print|messaging`, default `print`), `notes`, `created_at`, `updated_at`, με org/building/apartment composite FKs (`ON DELETE CASCADE`/`RESTRICT`).
    - Προσθήκη contact πεδίων στο `UnitOwner`: `contact_email`, `contact_phone`, `postal_address`, `preferred_delivery` (`email|print|messaging`, default `print`).
    - Προσθήκη στο `Building`: `post_issue_correction_mode` (`reissue|carryover_adjustment`, default `reissue`) και `normalized_address_key` (nullable indexed `String(255)` για opt-in discovery).
    - Νέοι πίνακες `UnitJoinCode` (`unit_join_codes`: `code_hash` unique, `organization_id`, `building_id`, `apartment_id`, `target_role`=`unit_owner`, `expires_at`, `used_at`, `revoked_at`, `created_by_user_id`) και `BuildingLinkRequest` (`building_link_requests`: `organization_id`, `building_id`, `apartment_label`, `requester_user_id`, `status` `pending|approved|rejected|cancelled`, `decided_by_user_id`, `decided_at`, `notes`).
  - `app/db/models/ledger.py`: προσθήκη `revision_number: Mapped[int]` (default `1`, check `>= 1`) στο `CommonChargeStatement`.
  - `app/db/models/iam.py`: προσθήκη `active_roles_json: Mapped[list[str]]` (default list) στο `IamSession` και `allow_address_discovery: Mapped[bool]` (default `False`) στο `IamOrganization`.
  - Δημιουργία `alembic/versions/0022_occupancy_multirole_linking.py` (`down_revision = "0021_oil_purchase_single_bill"`, `render_as_batch=True`) με downgrade guards.
  - Tests upgrade/downgrade & constraints στο `tests/test_db_agnostic_and_alembic.py`.
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_db_agnostic_and_alembic.py -v]`

### - [ ] Βήμα 2: Domain Records, Mappers & Repositories (Occupancy, Contacts, Multi-Role, Linking) `[Δυσκολία: Medium] | Αιτιολόγηση δυσκολίας: Επέκταση immutable domain records, ORM mappers και repository ports/adapters με org-scoped queries`
- **Αρχεία:** `app/domain/building.py`, `app/domain/iam.py`, `app/domain/ledger.py`, `app/repositories/_building_mappers.py`, `app/repositories/interfaces.py`, `app/repositories/building_repo.py`, `app/repositories/iam_interfaces.py`, `app/repositories/iam_repo.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§3, §4)
- **Τι θα γίνει:**
  - Προσθήκη `ApartmentOccupancyPeriodRecord`, `UnitJoinCodeRecord`, `BuildingLinkRequestRecord` στο `app/domain/building.py` και ενημέρωση `BuildingRecord` (`post_issue_correction_mode`, `normalized_address_key`), `UnitOwnerRecord` (contact fields), `CommonChargeStatementRecord` (`revision_number`), `IamSessionRecord` (`active_roles`), `IamOrganizationRecord` (`allow_address_discovery`).
  - Προσθήκη CRUD & period-lookup μεθόδων στο `BuildingRepositoryPort` / `SQLAlchemyBuildingRepository` για `apartment_occupancy_periods`, `unit_join_codes`, `building_link_requests` και anonymous normalized-address lookup (φιλτραρισμένο σε `allow_address_discovery=True`).
  - Ενημέρωση `IAMRepositoryPort` / `SQLAlchemyIAMRepository` για persistence & update των `active_roles` στο `IamSession` και `allow_address_discovery` στο `IamOrganization`.
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_building_repo.py tests/test_iam_repo.py -v]`

### - [ ] Βήμα 3: Pure Engines — Αποσύνδεση Κοινοχρήστων από `leases` & Κατάργηση Επιμερισμού Συγκάτοικων `[Δυσκολία: High] | Αιτιολόγηση δυσκολίας: Αλλαγή βασικού αλγορίθμου occupancy (30/70) και consolidated assessments χωρίς εξάρτηση από μισθωτήρια/συγκάτοικους`
- **Αρχεία:** `app/engines/allocation_engine.py`, `app/engines/billing_cycle_engine.py`, `app/engines/split_ledger_engine.py`, `tests/test_allocation_engine.py`, `tests/test_split_ledger_engine.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§7), `docs/FINAL_SYSTEM_ARCHITECTURE.md` (§10.1, §10.2)
- **Τι θα γίνει:**
  - `app/engines/allocation_engine.py`:
    - Η `resolve_apartment_occupancy` δέχεται `occupancy_periods: Sequence[ApartmentOccupancyPeriodRecord]` (αντί `leases`) με reference date `D_ref = date(year, month, 1)`. `status == "vacant"` (ή απουσία ενεργής περιόδου) → `OCCUPANCY_CLOSED` (`Κ`), `occupied` / `owner_occupied` → `OCCUPANCY_OPEN` (`Α`).
    - Επαλήθευση ότι για `Κ` (κλειστό), `allocate_expense` εφαρμόζει `closed_unit_owner_pct` (π.χ. 30%/70%) και χρεώνει 100% του ποσού του κλειστού στον ιδιοκτήτη (`owner_charge`, `tenant_charge = 0`).
  - `app/engines/billing_cycle_engine.py`: ενημέρωση `build_monthly_actual_statement` να περνάει `occupancy_periods` αντί `leases`.
  - `app/engines/split_ledger_engine.py`:
    - Στο `build_period_assessments`: **1 `CommonChargeAssessmentRecord` ανά διαμέρισμα & ευθύνη (`tenant` / `owner`)** — παύει ο επιμερισμός κοινοχρήστων ανά `LeasePayer` (συγκάτοικο). Το `lease_payer_id` παραμένει `None` για κοινόχρηστα διαμερίσματος (ή προαιρετική σύνδεση primary occupant display name), ενώ ο επιμερισμός συνιδιοκτητών (`unit_owners`) διατηρείται για `owner_charge`.
  - Ενημέρωση unit tests σε `tests/test_allocation_engine.py` και `tests/test_split_ledger_engine.py` (clean-slate, χωρίς legacy shims).
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_allocation_engine.py tests/test_split_ledger_engine.py -v]`

### - [ ] Βήμα 4: `CommonChargesService` — Κύκλος `draft → issued`, Επανέκδοση (`reissue`) vs `carryover_adjustment` `[Δυσκολία: High] | Αιτιολόγηση δυσκολίας: State-machine έκδοσης/επανέκδοσης κοινοχρήστων με διατήρηση υφιστάμενων εισπράξεων, audit trail και transactional ατομικότητα`
- **Αρχεία:** `app/services/common_charges_service.py`, `app/services/_common_charges_adjustments.py`, `app/routers/common_charges.py`, `app/schemas/ledger.py`, `tests/test_common_charges_service.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§2, §6), `docs/FINAL_SYSTEM_ARCHITECTURE.md` (§10.3)
- **Τι θα γίνει:**
  - Φόρτωση `occupancy_periods` (αντί `leases`) στο `load_monthly_calculation_inputs`.
  - `draft` = ελεύθερη προεπισκόπηση & επανυπολογισμός· `issue_statement` = οριστικοποίηση & αποστολή ειδοποιητηρίων (`status="issued"`, `revision_number=1`).
  - Νέα μέθοδος `reissue_statement` & endpoint `POST /api/v2/common-charges/statements/{uuid}/reissue`:
    - Επιτρέπεται **μόνο** όταν `building.post_issue_correction_mode == "reissue"` (αλλιώς `409 Conflict` με οδηγία για `carryover_adjustment`).
    - Επανυπολογίζει τις οφειλές από τις τρέχουσες δαπάνες/κατοίκηση, αυξάνει `revision_number += 1`, διατηρεί ανέπαφες τυχόν ήδη καταχωρημένες εισπράξεις/πιστώσεις (επανασυμφιλιώνοντας `amount_paid` & `status` ανά assessment, με δημιουργία overpayment credit αν προκύψει πλεόνασμα), και καταγράφει `common_charges_statement_reissued` στο `IamAuditLog`.
  - Ενημέρωση schemas (`StatementOut` με `revision_number`, `post_issue_correction_mode`) & tests στο `tests/test_common_charges_service.py`.
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_common_charges_service.py -v]`

### - [ ] Βήμα 5: Multi-Role IAM (`ActorContext.active_roles`, `SiloPolicyEngine`, Auth API) `[Δυσκολία: Medium-High] | Αιτιολόγηση δυσκολίας: Αλλαγή στον πυρήνα ασφαλείας IAM & 3-Silo RBAC με αυστηρό διαχωρισμό management roles vs isolated portals`
- **Αρχεία:** `app/iam/interfaces.py`, `app/iam/local_provider.py`, `app/iam/policy_engine.py`, `app/routers/auth.py`, `tests/test_silo_policy_engine.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§5), `docs/FINAL_SYSTEM_ARCHITECTURE.md` (§10.4)
- **Τι θα γίνει:**
  - `app/iam/interfaces.py`: `ActorContext` αποκτά `active_roles: tuple[str, ...]` (με `active_role` read-only property = primary role για καθαρή ανάγνωση όπου χρειάζεται) και invariant ότι portal roles (`tenant`, `field_staff`, `agent`, `emergency_delegate`) δεν συνυπάρχουν με management roles στο ίδιο `active_roles`.
  - `app/iam/local_provider.py`: κατά το login, smart default ενεργοποίηση **όλων** των ενεργών management ρόλων του χρήστη στον οργανισμό (ή του portal role αν έχει μόνο portal ρόλο). Νέα μέθοδος `update_session_active_roles(session_uuid, roles)` με validation ότι ο χρήστης κατέχει όλους τους ζητούμενους ρόλους.
  - `app/iam/policy_engine.py`: στο `evaluate(...)`, φιλτράρισμα `if r.role in actor.active_roles` και αξιολόγηση όλων των ταιριαστών ενεργών ρόλων για το ζητούμενο `(silo, target, mode)` (διατηρώντας 100% Zero Enumeration και resource-scoped απομόνωση).
  - `app/routers/auth.py`: νέο endpoint `PUT /api/v2/auth/active-roles` (δέχεται λίστα ρόλων για checkboxes ή exclusive portal role).
  - Unit & security tests στο `tests/test_silo_policy_engine.py` (dual `building_admin + unit_owner`: access στο δικό του διαμέρισμα, 404 στο `OWNERSHIP_SILO` ξένου διαμερίσματος, απόρριψη μίξης management + `tenant`).
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_silo_policy_engine.py -v]`

### - [ ] Βήμα 6: Presenters για Multi-Role Union & Role-Centric Capabilities `[Δυσκολία: Medium] | Αιτιολόγηση δυσκολίας: Ενημέρωση UIContextPresenter και domain presenters ώστε να συνθέτουν navigation, modules και unit/dashboard capabilities από active_roles`
- **Αρχεία:** `app/presenters/context.py`, `app/presenters/_context_navigation.py`, `app/presenters/_context_types.py`, `app/presenters/units_presenter.py`, `app/presenters/dashboard_presenter.py`, `tests/test_ui_context_presenter.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§8), `docs/FINAL_SYSTEM_ARCHITECTURE.md` (§10.4, §10.5)
- **Τι θα γίνει:**
  - `UIContextPresenter`: `WorkspaceSwitcherViewModel` επιστρέφει `active_roles: list[str]`, `management_role_options` (checkboxes) και `portal_options` (exclusive switch). Το `build_navigation_items` και `resolve_enabled_modules` κάνουν ένωση (union) όλων των `actor.active_roles` (με ενοποιημένο nav item `common_charges` αντί χωριστών `expenses`/`payments` για management).
  - `UnitsPresenter`: προβολή `occupancy_status` (`occupied|vacant|owner_occupied`), `occupancy_valid_from`, `occupant_contact`, `owner_contacts`, και διακριτά flags `show_manager_tabs` / `show_owner_tabs` ανά διαμέρισμα βάσει `policy_engine.evaluate` (ώστε ο ιδιοκτήτης-διαχειριστής να βλέπει owner tabs μόνο στο δικό του διαμέρισμα).
  - `DashboardPresenter`: αφαίρεση single-role checks όπου χρειάζεται, χρήση capability checks ανά silo.
  - Ενημέρωση tests στο `tests/test_ui_context_presenter.py`.
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_ui_context_presenter.py -v]`

### - [ ] Βήμα 7: Occupancy, Contacts & Unit Linking / Opt-in Discovery Service & API `[Δυσκολία: Medium] | Αιτιολόγηση δυσκολίας: CRUD service και REST endpoints για κατοίκηση διαμερισμάτων, στοιχεία επικοινωνίας, κωδικούς σύνδεσης και ανώνυμο address discovery`
- **Αρχεία:** `app/services/property_service.py`, `app/services/_property_linking.py`, `app/routers/buildings.py`, `app/schemas/building.py`, `tests/test_property_service.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§2, §6), `docs/FINAL_SYSTEM_ARCHITECTURE.md` (§10.1, §10.6)
- **Τι θα γίνει:**
  - Endpoints στο `app/routers/buildings.py` (`BUILDING_SILO` write):
    - `GET/POST/PATCH/DELETE /api/v2/buildings/{b_uuid}/apartments/{a_uuid}/occupancy` (ιστορικό Α/Κ + ημερομηνίες + στοιχεία επικοινωνίας ενοίκου).
    - Επέκταση owner create/update endpoints με `contact_email`, `contact_phone`, `postal_address`, `preferred_delivery`.
    - Επέκταση building update με `post_issue_correction_mode`.
  - Νέο module `app/services/_property_linking.py` + endpoints:
    - `POST /api/v2/buildings/{b_uuid}/apartments/{a_uuid}/join-codes` (έκδοση κωδικού σύνδεσης με λήξη) & `POST /api/v2/buildings/join-by-code` (σύνδεση ιδιοκτήτη στον οργανισμό/διαμέρισμα).
    - `POST /api/v2/buildings/address-discovery` (ελέγχει `normalized_address_key` μόνο σε orgs με `allow_address_discovery=True`, επιστρέφει **μόνο** `{match_found: bool, request_token: str | None}` — Zero Enumeration, μηδέν ονόματα/στοιχεία) & `POST /api/v2/buildings/link-requests` + `GET/POST /api/v2/buildings/{b_uuid}/link-requests/{req_uuid}/decision`.
  - Tests στο `tests/test_property_service.py` (occupancy overlap validation, join code redeem/expiry, discovery Zero Enumeration).
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_property_service.py -v]`

### - [ ] Βήμα 8: Frontend Sticky Header Multi-Role Checkboxes & Portal Switcher `[Δυσκολία: Medium] | Αιτιολόγηση δυσκολίας: Αντικατάσταση single-select role dropdown με native popover multiselect checkboxes + portal switch και refactoring κάτω από 500 γραμμές`
- **Αρχεία:** `app/frontend/index.html`, `app/frontend/js/_shell_controls.js`, `app/frontend/js/_shell_enhancements.js`, `app/frontend/js/core/api.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§9), `docs/FINAL_SYSTEM_ARCHITECTURE.md` (§10.4)
- **Τι θα γίνει:**
  - Αντικατάσταση `#workspace-role-select` με native `popover` κουμπί που δείχνει σύνοψη ενεργών ρόλων (π.χ. *«Διαχειριστής + Ιδιοκτήτης»*) και περιέχει:
    - Checkboxes για τους management ρόλους (τουλάχιστον 1 επιλεγμένος) με άμεση κλήση `PUT /api/v2/auth/active-roles` και refresh context.
    - Ξεχωριστή ενότητα *«Μετάβαση σε Πύλη»* για `tenant`/`field_staff`/`agent`.
  - Διάσπαση/συμπύκνωση του `_shell_enhancements.js` ώστε να πέσει κάτω από 500 γραμμές (επίλυση της εκκρεμότητας contract test).
  - Συγχρονισμός `el.json` & `en.json` και έλεγχος mobile topbar/drawer layout.
- **Επαλήθευση:** `[Fast Syntax: node --check]`

### - [ ] Βήμα 9: Ενοποίηση Σελίδας «Κοινόχρηστα» (Δαπάνες | Έκδοση | Εισπράξεις) & 1-Click Εξόφληση `[Δυσκολία: High] | Αιτιολόγηση δυσκολίας: Αναδιάρθρωση 3 βασικών SPA views σε ενιαία ροή tabs με Progressive Disclosure, επανέκδοση v2 και διατήρηση όλων των JS modules <500 γραμμών`
- **Αρχεία:** `app/frontend/js/views/common_charges.js`, `app/frontend/js/views/expenses.js`, `app/frontend/js/views/payments.js`, `app/frontend/js/views/_payments_modals.js`, `app/frontend/js/main_shell.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§9), `docs/FINAL_SYSTEM_ARCHITECTURE.md` (§10.3, §10.5)
- **Τι θα γίνει:**
  - Ενιαία σελίδα `#common-charges` με 3 segmented tabs:
    1. **Δαπάνες** (ενσωματώνει το view δαπανών + *Πληρωμές Παρόχων*).
    2. **Έκδοση & Ειδοποιητήρια** (προεπισκόπηση `draft`, κουμπί *«Έκδοση & Αποστολή Ειδοποιητηρίων»*, και όταν `issued` + `post_issue_correction_mode === "reissue"`, κουμπί *«Διόρθωση & Επανέκδοση (v2)»*· αλλιώς μεταφορά στον επόμενο μήνα).
    3. **Εισπράξεις** (προεπιλεγμένη λίστα ανεξόφλητων διαμερισμάτων με 1-click κουμπί **«Εξοφλήθηκε»** και μερική είσπραξη· προχωρημένα εργαλεία credits/reversals σε `<details>` / δευτερεύον tab).
  - Καθολική μετονομασία «Πληρωμές» → **«Εισπράξεις»** σε `el.json` (`Collections` σε `en.json`), διατηρώντας hash route redirects (`#expenses`, `#payments` → `#common-charges?tab=...`).
  - Διάσπαση `_payments_modals.js` (572 γραμμές → 2 συνεκτικά modules `<400` γραμμών) ώστε να περνάει το `MAX_LINES = 500` contract.
  - Έλεγχος mobile layout (table-to-card, `48x48px` touch targets).
- **Επαλήθευση:** `[Fast Syntax: node --check]`

### - [ ] Βήμα 10: Ρολο-Κεντρική Καρτέλα Διαμερίσματος & UI Σύνδεσης / Discovery `[Δυσκολία: Medium] | Αιτιολόγηση δυσκολίας: Διακριτά tabs Διαχειριστή vs Ιδιοκτήτη στο unit drawer, 1-step συμψηφισμός εξόδου ενοίκου και dialogs κωδικού σύνδεσης/discovery`
- **Αρχεία:** `app/frontend/js/views/_unit_drawer.js`, `app/frontend/js/views/_unit_occupancy_modal.js`, `app/frontend/js/views/_building_info_modals.js`, `app/frontend/js/core/api.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§9), `docs/FINAL_SYSTEM_ARCHITECTURE.md` (§10.1, §10.5, §10.6)
- **Τι θα γίνει:**
  - `_unit_drawer.js`:
    - Προβολή **Διαχειριστή** (`show_manager_tabs`): κατάσταση κατοίκησης (Ανοιχτό/Κλειστό + ημερομηνία + modal επεξεργασίας `_unit_occupancy_modal.js`), στοιχεία επικοινωνίας ιδιοκτήτη & ενοίκου, κουμπί *«Κωδικός Σύνδεσης Ιδιοκτήτη»*, οφειλές & εισπράξεις κοινοχρήστων.
    - Προβολή **Ιδιοκτήτη** (`show_owner_tabs`): ενεργό μισθωτήριο & ενοίκια, ιδιωτικά έξοδα διαμερίσματος με 1-step κουμπί *«Πληρώθηκε από ένοικο → Συμψηφισμός με ενοίκιο»* (που δημιουργεί `ownership` `ExpenseBill` + `third_party_expense` credit), και read-only σύνοψη εξόφλησης κοινοχρήστων.
  - `_building_info_modals.js`: προσθήκη ρύθμισης `post_issue_correction_mode`, κουμπιού *«Σύνδεση με Κωδικό Διαμερίσματος»* και ουδέτερης ειδοποίησης Opt-in Discovery κατά τη δημιουργία κτηρίου (με επιλογή αποστολής αιτήματος ή αυτόνομης συνέχειας).
  - Συγχρονισμός `el.json` & `en.json`.
- **Επαλήθευση:** `[Fast Syntax: node --check]`

### - [ ] Βήμα 11: Canonical Importer & Exporter Ευθυγράμμιση `[Δυσκολία: Medium] | Αιτιολόγηση δυσκολίας: Προσθήκη occupancy_periods, contact fields και post_issue_correction_mode στα canonical XLSX sheets με roundtrip parity`
- **Αρχεία:** `app/importer/schema.py`, `app/importer/_service_building_upserts.py`, `app/exporter/_worksheet_writer.py`, `app/exporter/excel_exporter.py`, `tests/test_roundtrip_import_export.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§7)
- **Τι θα γίνει:**
  - Προσθήκη φύλλου `occupancy_periods` (EL/EN headers) και των νέων πεδίων (`post_issue_correction_mode`, owner/occupant contact fields) στο canonical schema, exporter και importer.
  - Ευθυγράμμιση import κοινοχρήστων σε 1 assessment ανά διαμέρισμα & ευθύνη (χωρίς σπάσιμο ανά συγκάτοικο).
  - Επαλήθευση clean EL/EN roundtrip στο `tests/test_roundtrip_import_export.py`.
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest tests/test_roundtrip_import_export.py -v]`

### - [ ] Βήμα 12: End-to-End & Contract Tests, `ARCHITECTURE.md` & Full Test Suite `[Δυσκολία: Medium] | Αιτιολόγηση δυσκολίας: Ενοποιημένα αποδοχής workflows §10, frontend contract tests (<500 lines, i18n parity), ενημέρωση ARCHITECTURE.md και πλήρης εκτέλεση pytest`
- **Αρχεία:** `tests/test_manager_workflow_v2.py`, `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` (§2–§10), `docs/FINAL_SYSTEM_ARCHITECTURE.md` (§10)
- **Τι θα γίνει:**
  - Νέο `tests/test_manager_workflow_v2.py` που καλύπτει end-to-end όλα τα σενάρια §10: occupancy `vacant` + 30/70 στον ιδιοκτήτη χωρίς `Lease`, 1 κοινόχρηστο ανά διαμέρισμα με 2 συγκάτοικους, `draft → issued → reissue (v2)` vs `carryover_adjustment`, multi-role `building_admin + unit_owner` isolation, join code & opt-in discovery Zero Enumeration.
  - Ενημέρωση `tests/test_frontend_shells_contract.py` για multiselect roles, unified `#common-charges` tabs, «Εισπράξεις» i18n parity και `MAX_LINES = 500`.
  - Ενημέρωση `ARCHITECTURE.md` με `0022_occupancy_multirole_linking`, νέα endpoints, multi-role IAM και unified UI.
  - Πλήρης εκτέλεση test suite (`python3.10.exe -m pytest -v`).
- **Επαλήθευση:** `[Pytest: python3.10.exe -m pytest -v]`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο).
- **Επόμενο βήμα:** Βήμα 1 (`app/db/models/{building,ledger,iam}.py`, `alembic/versions/0022_occupancy_multirole_linking.py`, `tests/test_db_agnostic_and_alembic.py`, `[Δυσκολία: High]` — Migration `0022_occupancy_multirole_linking` & ORM Models).
