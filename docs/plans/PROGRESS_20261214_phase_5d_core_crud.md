# PROGRESS.md — Κύμα 1 — Φάση 5D: Core CRUD Ακινήτων, Μισθώσεων & Πετρελαίου + `ui.py` Cleanup

> **Επιλεγμένη Αρχιτεκτονική:** Επιλογή Α (Hexagonal Services `property_service.py`, `oil_service.py`, `lease_service.py` + λεπτοί `def` routers `buildings.py` & `leases.py` + `BuildingPresenter` & `LeasesPresenter` + καθαρισμός των 3 duplicate routes στο `ui.py`). Δημιουργία 1ου κτηρίου σε κενή ΒΔ επιτρέπεται σε `org_admin` και org-level `unit_owner`. Το πετρέλαιο ενσωματώνεται ως conditional tab (`has_oil_tank == True`) μέσα στο `building.js` με πλήρη απόσυρση του αυτόνομου `heating_oil.js` και του `#heating-oil` nav route (συμπεριλαμβανομένου του `_TENANT_NAV_SPECS`).
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (12 Ατομικά Βήματα)

### - [ ] Βήμα 1: Καθαρισμός duplicate routes στο `ui.py` & `update_allocation_profile` στο Repository `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Μηχανική διαγραφή 3 διπλών routes και προσθήκη 1 τυπικής μεθόδου update στο repository.`
- **Αρχεία:** `app/routers/ui.py`, `app/repositories/interfaces.py`, `app/repositories/building_repo.py`
- **Τι θα γίνει:**
  - Αφαίρεση των 3 duplicate route declarations στο `app/routers/ui.py` (L529–606: `GET /portal/tenant`, `POST /heating-oil/what-if`, `POST /payments/quick`).
  - Προσθήκη `update_allocation_profile(record, *, organization_id=None)` στο `BuildingRepositoryPort` (`interfaces.py`) και υλοποίηση στο `SQLAlchemyBuildingRepository` (`building_repo.py`) για επεξεργασία μεταδεδομένων προφίλ χιλιοστών (`name`, `allocation_method`, `closed_unit_owner_pct`, `is_default`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_ui_api.py tests/test_building_repo.py -v`

### - [ ] Βήμα 2: Pydantic v2 Schemas για Ακίνητα, Χιλιοστά, Πετρέλαιο & Μισθώσεις `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Δηλωτικά Pydantic v2 schemas με αυστηρούς τύπους Decimal, UUID-only εξόδους και πεδία step-up IBAN.`
- **Αρχεία:** `app/schemas/property.py`, `app/schemas/leases.py`, `app/schemas/__init__.py`
- **Τι θα γίνει:**
  - Δημιουργία `app/schemas/property.py`: `BuildingCreateRequest`, `BuildingUpdateRequest`, `BuildingOut` (`iban_masked`, `has_iban`, `has_oil_tank`, `country_code`, αποθεματικό, διαστάσεις δεξαμενής), `AllocationProfileCreate/UpdateRequest`, `AllocationProfileShareInput`, `AllocationProfileOut`, `ApartmentCreate/UpdateRequest` (`property_identifiers`, `utility_meters`), `ApartmentOut`, `UnitOwnerCreate/UpdateRequest` (`full_ownership`/`usufruct`/`bare_ownership`, `payout_iban` + `totp_code`/`current_password`), `UnitOwnerOut`, `OilPurchaseCreate/UpdateRequest`, `OilPurchaseOut`, `OilTankBalanceCreateRequest`, `OilTankBalanceOut`.
  - Δημιουργία `app/schemas/leases.py`: `LeaseCreate/Update/Renew/TerminateRequest`, `LeaseOut`, `LeasePayerCreate/UpdateRequest` (`grace_days`, `split_type`, `split_value`), `LeasePayerOut`.
  - Re-exports στο `app/schemas/__init__.py`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_domain_types.py -v` + syntax/import check `app.schemas`.

### - [ ] Βήμα 3: Hexagonal `PropertyService` (Κτήρια, Χιλιοστά 1000‰, Διαμερίσματα, Συνιδιοκτήτες & IBAN Step-Up) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Σύνθετοι κανόνες 3-Silo, bootstrap 1ου κτηρίου σε κενή ΒΔ, ισοσκελισμός 1000‰, 2FA/password step-up IBAN & IamAuditLog.`
- **Αρχεία:** `app/services/property_service.py`, `app/services/_property_helpers.py`, `tests/test_property_service.py`
- **Τι θα γίνει:**
  - Pure hexagonal service (zero FastAPI/SQLAlchemy imports) πάνω στα `BuildingRepositoryPort`, `IAMRepositoryPort`, `SiloPolicyEngine`, `FieldCryptoService`, `CountryRegistry`.
  - Δημιουργία 1ου κτηρίου σε κενή ΒΔ για `org_admin` & org-level `unit_owner`· επεξεργασία κτηρίου (`BUILDING_SILO`) με `has_oil_tank` στο `module_overrides`.
  - Προφίλ/Χιλιοστά (`AllocationProfile` + `AllocationProfileShare`): υποχρεωτικός έλεγχος αθροίσματος `1000.0000‰` όταν `allocation_method == "per_mill"`.
  - Διαμερίσματα (`validate_property_identifiers` & `utility_meters`) & Συνιδιοκτήτες (`OWNERSHIP_SILO`, έλεγχος `ownership_type` & ποσοστών).
  - IBAN protection: step-up verification (`totp_code` αν ενεργό 2FA, αλλιώς `current_password`), κρυπτογράφηση `FieldCryptoService` (`iban_encrypted` + `iban_hmac`), masked outputs & `IamAuditLog` σε κάθε mutation.
  - Στοχευμένα unit & AST purity tests (`tests/test_property_service.py`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_property_service.py -v`

### - [ ] Βήμα 4: Hexagonal `OilService` & `LeaseService` (Πετρέλαιο & Μισθώσεις/Συγκάτοικοι) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Αυστηρό has_oil_tank 400 guard, αμφίδρομοι Decimal υπολογισμοί, cm→L & κύκλος ζωής μισθώσεων/συγκάτοικων.`
- **Αρχεία:** `app/services/oil_service.py`, `app/services/lease_service.py`, `app/services/__init__.py`, `tests/test_oil_and_lease_services.py`
- **Τι θα γίνει:**
  - `OilService` (pure): αυστηρό `has_oil_tank == False -> HTTP 400` guard (`ModuleDisabledError`), αποθήκευση/επεξεργασία/διαγραφή `OilPurchase` με αμφίδρομο υπολογισμό (`liters × price_per_liter ↔ total_cost`) μέσω `inventory_settlement_engine`, καταχώρηση `OilTankBalance` (`cm → liters` + valuation), `BUILDING_SILO` write guard & `IamAuditLog`.
  - `LeaseService` (pure): `OWNERSHIP_SILO`/`TENANCY_SILO` write guard (`unit_owner`, `co_owner`, `property_manager`, `org_admin`), έναρξη, επεξεργασία, ανανέωση (`renew_lease`), λήξη (`terminate_lease`) με έλεγχο επικάλυψης ενεργής μίσθωσης, CRUD `LeasePayer` (`grace_days`, `split_type`, `split_value`) & `IamAuditLog`.
  - Ενημέρωση `app/services/__init__.py` + unit & AST purity tests (`tests/test_oil_and_lease_services.py`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_oil_and_lease_services.py -v`

### - [ ] Βήμα 5: `BuildingPresenter`, `LeasesPresenter` & Navigation Cleanup (`context.py`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Καθαροί hexagonal presenters και ενοποίηση navigation (απόσυρση #heating-oil & προσθήκη #building).`
- **Αρχεία:** `app/presenters/building_presenter.py`, `app/presenters/leases_presenter.py`, `app/presenters/context.py`, `app/presenters/__init__.py`, `tests/test_presenters_building_and_leases.py`
- **Τι θα γίνει:**
  - `BuildingPresenter`: Silo-scoped ViewModel κτηρίου (στοιχεία, masked IBAN, `has_oil_tank`, `allocation_profiles` + shares, conditional oil history/summary όταν `has_oil_tank == True`, permissions `can_create_building`/`can_edit_building`, υποστήριξη κενής ΒΔ).
  - `LeasesPresenter`: Silo-scoped ViewModel μισθώσεων (διαμερίσματα, ενεργές/παλιές μισθώσεις, `payers` με `grace_days`, `can_write`).
  - `app/presenters/context.py`: αφαίρεση του `#heating-oil` από όλους τους ρόλους (συμπεριλαμβανομένου του `_TENANT_NAV_SPECS`), προσθήκη `("building", "#building", ...)` στο main workspace, και πεδίο `can_create_building` (`org_admin` & org-level `unit_owner`).
  - Unit & AST purity tests (`tests/test_presenters_building_and_leases.py`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_presenters_building_and_leases.py tests/test_presenters_context.py -v`

### - [ ] Βήμα 6: FastAPI Routers (`buildings.py`, `leases.py`) & Wiring (`main.py`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Λεπτοί σύγχρονοι (def) FastAPI routers με 404 Zero Enumeration και integration tests.`
- **Αρχεία:** `app/routers/buildings.py`, `app/routers/leases.py`, `app/routers/__init__.py`, `app/main.py`, `tests/test_buildings_and_leases_api.py`
- **Τι θα γίνει:**
  - `app/routers/buildings.py` (`/api/v2/buildings`): `POST ""`, `GET "/{building_uuid}/detail"`, `PATCH "/{building_uuid}"`, `POST/PATCH/DELETE "/{building_uuid}/allocation-profiles..."`, `POST/PATCH/DELETE "/{building_uuid}/apartments..."`, `POST/PATCH/DELETE "/{building_uuid}/apartments/{apt_uuid}/owners..."`, `POST/PATCH/DELETE "/{building_uuid}/oil-purchases..."`, `POST "/{building_uuid}/oil-balances"`.
  - `app/routers/leases.py` (`/api/v2/leases`): `GET ""`, `POST ""`, `PATCH "/{lease_uuid}"`, `POST "/{lease_uuid}/renew"`, `POST "/{lease_uuid}/terminate"`, `POST/PATCH/DELETE "/{lease_uuid}/payers..."`.
  - Σύνδεση στο `app/routers/__init__.py` & `app/main.py`· integration/security tests (`401`/`404` Zero Enumeration, 1ο κτήριο σε κενή ΒΔ, `1000‰`, `has_oil_tank=False → 400`, IBAN step-up, lease lifecycle).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_buildings_and_leases_api.py -v`

### - [ ] Βήμα 7: Frontend API Client (`api.js`), Shell Routing (`main_shell.js`) & Απόσυρση `heating_oil.js` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Προσθήκη ES6+ fetch wrappers, bootstrap κενής ΒΔ στο shell και διαγραφή του αυτόνομου heating_oil.js.`
- **Αρχεία:** `app/frontend/js/core/api.js`, `app/frontend/js/main_shell.js`, `app/frontend/js/views/heating_oil.js` *(διαγραφή)*
- **Τι θα γίνει:**
  - Προσθήκη `fetch` wrappers στο `api.js` για όλα τα `/api/v2/buildings/*` & `/api/v2/leases/*` endpoints.
  - Ενημέρωση `main_shell.js`: αφαίρεση `"heating_oil"` από τη λίστα building-required views, επιτροπή mount του `#building` ακόμα και όταν `!state.buildingUuid` (ώστε να δημιουργείται το 1ο κτήριο), CTA στο empty state και auto-refresh context/building selector μετά τη δημιουργία.
  - Καθαρή διαγραφή του `app/frontend/js/views/heating_oil.js`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 8: Ενοποιημένη Οθόνη Κτηρίου (`building.js`, `_building_profiles_tab.js`, `_building_oil_tab.js`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Modular Vanilla ES6+ view (<450 γρ./αρχείο) με 3 tabs και επαναχρησιμοποίηση του _heating_oil_renderers.js.`
- **Αρχεία:** `app/frontend/js/views/building.js`, `app/frontend/js/views/_building_profiles_tab.js`, `app/frontend/js/views/_building_oil_tab.js`
- **Τι θα γίνει:**
  - `building.js`: Tabs **Στοιχεία Κτηρίου**, **Πίνακες Χιλιοστών** και **Πετρέλαιο Θέρμανσης** *(μόνο αν `has_oil_tank === true`, Zero Dead UI)*. Φόρμα δημιουργίας 1ου κτηρίου (σε κενή ΒΔ) & επεξεργασίας (`has_oil_tank`, `country_code`, αποθεματικό, διαστάσεις δεξαμενής, IBAN `<dialog>` με 2FA/password step-up). Σταθερά `data-guide-id` στο κύριο DOM (όχι μέσα σε modals).
  - `_building_profiles_tab.js`: Λίστα `AllocationProfile`, create/edit/delete `<dialog>` & editor χιλιοστών με `inputmode="decimal"`, `parseDecimalInput` και live ένδειξη αθροίσματος `1000‰`.
  - `_building_oil_tab.js`: Ενσωμάτωση `_heating_oil_renderers.js` (αμφίδρομος υπολογιστής & What-If preview) + `<dialog>` φόρμες αποθήκευσης Αγοράς (`OilPurchase`) & Μέτρησης Δεξαμενής (`cm → L`, `OilTankBalance`) + ιστορικό (Table-to-Card `<768px`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 9: Modals Διαμερισμάτων & Συνιδιοκτητών στα `units.js` & `_unit_drawer.js` `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Native <dialog> modals για Apartment & UnitOwner με country-aware πεδία και Silo guards.`
- **Αρχεία:** `app/frontend/js/views/_unit_crud_modals.js`, `app/frontend/js/views/units.js`, `app/frontend/js/views/_unit_drawer.js`
- **Τι θα γίνει:**
  - `_unit_crud_modals.js`: Native `<dialog>` modals για δημιουργία/επεξεργασία Διαμερίσματος (`name`, `floor`, `sqm`, χιλιοστά, `occupant_count`, `property_identifiers` π.χ. ΚΑΕΚ/ΑΤΑΚ, `utility_meters`, `inputmode="decimal"`, `parseDecimalInput`) και Συνιδιοκτητών (`full_ownership`/`usufruct`/`bare_ownership`, ποσοστό, `valid_from`/`valid_to`, payout IBAN με step-up).
  - Σύνδεση κουμπιών προσθήκης/επεξεργασίας στα `units.js` & `_unit_drawer.js` (μόνο για ρόλους με write δικαίωμα, zero `data-guide-id` σε modals).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 10: Οθόνη Μισθώσεων (`leases.js`, `_lease_modals.js`) & Tenant Portal Oil Anchor `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Vanilla ES6+ οθόνη μισθώσεων με native <dialog> modals και conditional oil anchor στο Tenant Portal.`
- **Αρχεία:** `app/frontend/js/views/leases.js`, `app/frontend/js/views/_lease_modals.js`, `app/frontend/js/portals/_tenant_portal_renderers.js`
- **Τι θα γίνει:**
  - `leases.js`: Λίστα ενεργών/παλιών μισθώσεων (Table-to-Card `<768px`), φίλτρο διαμερίσματος, σταθερά `data-guide-id` hooks, ενέργειες για `unit_owner`, `co_owner`, `property_manager`, `org_admin`.
  - `_lease_modals.js`: Native `<dialog>` modals για Έναρξη, Ανανέωση, Λήξη Μίσθωσης και διαχείριση Συγκάτοικων/Τρίτων Πληρωτών (`LeasePayer`: ρόλος, κατηγορία χρέωσης, `split_type`/`split_value`, `grace_days`, `inputmode="decimal"`, `parseDecimalInput`).
  - `_tenant_portal_renderers.js`: Conditional ενότητα/anchor πετρελαίου στο `/portal/tenant` μόνο όταν `has_oil_tank === true` (χωρίς ξεχωριστό `#heating-oil` route).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 11: Συγχρονισμός i18n (`el.json`, `en.json`) & Responsive CSS (`workspace.css`) `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Καθαρά μηχανική προσθήκη/καθαρισμός κλειδιών μετάφρασης (100% parity) και responsive CSS κανόνων.`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `app/frontend/css/workspace.css`
- **Τι θα γίνει:**
  - Προσθήκη όλων των νέων κλειδιών i18n (`nav.building`, `building.*`, `profiles.*`, `oil_crud.*`, `unit_crud.*`, `owners_crud.*`, `leases.*`) ταυτόχρονα σε `el.json` & `en.json`· διαγραφή του καταργημένου `nav.heating_oil`.
  - Προσθήκη CSS κανόνων στο `workspace.css` για building tabs, φόρμες modals, live ένδειξη `1000‰` και mobile Table-to-Card (`<768px`, `rem`, CSS Logical Properties).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_foundation.py tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 12: Contract Tests, `ARCHITECTURE.md` & Πλήρης Test Suite `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Τελικός συγχρονισμός contract tests, τεκμηρίωσης ARCHITECTURE.md και εκτέλεση πλήρους pytest suite.`
- **Αρχεία:** `tests/test_frontend_shells_contract.py`, `tests/test_presenters_context.py`, `ARCHITECTURE.md`, `PROGRESS.md`
- **Τι θα γίνει:**
  - Τελική ευθυγράμμιση των contract/context tests με τη νέα δομή (`building.js`, `leases.js`, απόσυρση `heating_oil.js` & `#heating-oil`).
  - Ενημέρωση `ARCHITECTURE.md` με όλα τα νέα/τροποποιημένα/διαγραμμένα αρχεία, services, presenters, routers & tests.
  - Εκτέλεση ολόκληρης της test suite (`python3.10.exe -m pytest -v`) και επιβεβαίωση 0 αποτυχιών.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο — Φάση 5D).
- **Επόμενο βήμα:** Βήμα 1 (`app/routers/ui.py`, `app/repositories/interfaces.py`, `app/repositories/building_repo.py`, `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)]` — Καθαρισμός 3 duplicate routes στο `ui.py` & προσθήκη `update_allocation_profile`).
