# PROGRESS.md — Μέρος Α: UAT Fixes & UX Polish

> **Επιλεγμένη Αρχιτεκτονική:** Κλείνουμε πρώτα τα έξι UAT θέματα σε ανεξάρτητα, ελέγξιμα βήματα. Το Μέρος Β (Maintenance Tickets + Field Staff Portal) παραμένει χωριστό πακέτο.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: syntax check και στοχευμένα tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]`, καταγραφή αρχείων και επόμενου σημείου εκκίνησης.
> - Ενημέρωση `ARCHITECTURE.md` για migration, endpoints ή schema/API contract changes.
> - Στα UI βήματα διατηρούνται τα `el.json`/`en.json` συγχρονισμένα και ελέγχεται η mobile συμπεριφορά.

---

## Πλάνο Υλοποίησης (30 Ατομικά Βήματα)

### - [ ] Βήμα 1: Κάνοντας lazy το crypto στο TOTP step-up `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Αφορά το security-critical branching password/TOTP.`
- **Αρχεία:** `app/iam/step_up.py`, `tests/test_iam_auth.py`
- **Τι θα γίνει:**
  - Το `FieldCryptoService` να απαιτείται/φορτώνεται μόνο όταν υπάρχει αποθηκευμένο TOTP secret· password-only step-up να μην εξαρτάται από `KOINOHRISTA_MASTER_KEY`.
  - Να διατηρηθούν οι ρητές αποτυχίες για ελλιπή κωδικό, λανθασμένο password/TOTP και αποτυχία αποκρυπτογράφησης.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_iam_auth.py -v`

### - [ ] Βήμα 2: Προσθέτοντας audited επανενεργοποίηση οργανισμού `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Θέλει lifecycle guards, step-up και audit συνέπεια.`
- **Αρχεία:** `app/services/platform_org_service.py`, `app/services/_platform_org_helpers.py`, `tests/test_platform_org_service.py`
- **Τι θα γίνει:**
  - Να προστεθεί ξεχωριστή επανενεργοποίηση για platform admin με password ή TOTP step-up, χωρίς editable toggle του `is_active`.
  - Να καταγράφεται audit event με παλιά/νέα κατάσταση και να καλύπτονται authorization, ήδη ενεργός οργανισμός και αποτυχημένο step-up.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_platform_org_service.py -v`

### - [ ] Βήμα 3: Εκθέτοντας endpoint επανενεργοποίησης `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Λεπτό route/schema contract πάνω στην υπηρεσία του Βήματος 2.`
- **Αρχεία:** `app/routers/_iam_platform_org_routes.py`, `app/schemas/settings.py`, `tests/test_settings_and_iam_api.py`
- **Τι θα γίνει:**
  - Να προστεθεί platform-admin-only endpoint επανενεργοποίησης με step-up payload και σαφή response/error mapping.
  - Να καταγραφεί το νέο API contract και να ελεγχθούν 404/step-up/audit συμπεριφορές.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_settings_and_iam_api.py -v`

### - [ ] Βήμα 4: Εμφανίζοντας pending org-admin invites στην υπηρεσία IAM `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Scoped επέκταση υπάρχουσας λίστας χρηστών και magic links.`
- **Αρχεία:** `app/services/iam_admin_service.py`, `tests/test_iam_admin_service.py`
- **Τι θα γίνει:**
  - Η λίστα του ενεργού οργανισμού να αναγνωρίζει ανενεργό προσκεκλημένο `org_admin` μόνο όταν υπάρχει ενεργό invite link.
  - Να μην επιστρέφεται raw token από τη λίστα και να μην αποκαλύπτονται δεδομένα άλλων οργανισμών.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_iam_admin_service.py -v`

### - [ ] Βήμα 5: Εκθέτοντας pending invite status στο IAM API `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ενημερώνει το υπάρχον response contract και χρειάζεται org-scoped API tests.`
- **Αρχεία:** `app/routers/iam_admin.py`, `app/schemas/settings.py`, `tests/test_settings_and_iam_api.py`
- **Τι θα γίνει:**
  - Να μεταφέρεται στη λίστα χρηστών η κατάσταση pending invite, χωρίς να αλλάζει το ασφαλές default filtering των ανενεργών χρηστών.
  - Να ελεγχθούν ενεργός/ληγμένος/revoked invite και scoping.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_settings_and_iam_api.py -v`

### - [ ] Βήμα 6: Συγχρονίζοντας μεταφράσεις οργανισμών και scopes `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Δηλωτικές αλλαγές i18n με ακριβή ισότητα κλειδιών.`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Να προστεθούν κλειδιά για `trialing`, `grace`, reactivation, invite copy/pending state και read-only ενεργό οργανισμό.
  - Να προστεθούν labels για scope selectors και να αφαιρεθεί το παλιό key `platform_status_trial`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_foundation.py -v`

### - [ ] Βήμα 7: Ολοκληρώνοντας τις ενέργειες οργανισμών στο Settings UI `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συνδέει το ασφαλές backend contract με το UI και one-time invite UX.`
- **Αρχεία:** `app/frontend/js/views/_settings_platform_tab.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Create/edit επιλογές να συμφωνούν με backend (`active`, `trialing`, `grace`, `expired`, `suspended`), με read-only `is_active`.
  - Να εμφανίζεται μία φορά copyable Invite Link μετά τη δημιουργία και pending invite state στη λίστα· reactivation να είναι ξεχωριστή audited ενέργεια.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 8: Αντικαθιστώντας raw scope UUID με επιλογείς πόρων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Dependent Vanilla JS selectors με περιορισμό στον ενεργό οργανισμό.`
- **Αρχεία:** `app/frontend/js/views/_settings_iam_modals.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Να εμφανίζεται read-only ο ενεργός οργανισμός, χωρίς επιλογή cross-org· το organization scope να κρύβει πλήρως το `scope_uuid`.
  - Για building/unit/lease να φορτώνονται εξαρτώμενα dropdowns με ανθρώπινους τίτλους και UUID μόνο ως option value.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 9: Καλύπτοντας τα νέα scope labels `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Μικρή, αυτόνομη ενημέρωση των δύο λεξικών.`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Να προστεθούν/ελεγχθούν τα labels για ενεργό οργανισμό, building/unit/lease selectors και validation.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_foundation.py -v`

### - [ ] Βήμα 10: Αφαιρώντας τα χιλιοστά από ORM και domain `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συνεκτική αλλαγή μοντέλου και mapping χωρίς compatibility fields.`
- **Αρχεία:** `app/db/models/building.py`, `app/domain/building.py`, `app/repositories/_building_mappers.py`
- **Τι θα γίνει:**
  - Να αφαιρεθούν τα general/heating/elevator mills από `Apartment` και `ApartmentRecord`, καθώς και από το ORM-domain mapping.
  - Το μοναδικό source of truth να είναι τα `AllocationProfileShare` records.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_domain_types.py tests/test_building_repo.py -v`

### - [ ] Βήμα 11: Μεταφέροντας υπάρχοντα shares στη migration 0006 `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Alembic batch migration με data backfill και schema parity.`
- **Αρχεία:** `alembic/versions/0006_remove_apartment_mills.py`, `tests/test_db_agnostic_and_alembic.py`, `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Να μεταφερθούν οι παλιές γενικές/θέρμανσης/ανελκυστήρα αναλογίες σε αντίστοιχα profile shares, χωρίς overwrite ήδη ρυθμισμένων profiles και με διατήρηση αναλογιών/1000‰.
  - Να αφαιρεθούν οι τρεις στήλες και constraint μέσω `render_as_batch=True`; να ελεγχθούν upgrade, downgrade και διατήρηση δεδομένων.
  - Να ενημερωθεί ο χάρτης για migration `0006` και profile-based κατανομή.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_db_agnostic_and_alembic.py -v`

### - [ ] Βήμα 12: Καθαρίζοντας το apartment CRUD service `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Περιορισμένη αλλαγή service/helper με focused domain tests.`
- **Αρχεία:** `app/services/property_service.py`, `app/services/_property_helpers.py`, `tests/test_property_service.py`
- **Τι θα γίνει:**
  - Να αφαιρεθούν τα mills από create/update, validation, authorization και record construction.
  - Η προσθήκη μονάδας να μην προσποιείται ότι ενημερώνει κατανομές· οι αναλογίες να διαχειρίζονται από profile workflows.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_property_service.py -v`

### - [ ] Βήμα 13: Καθαρίζοντας apartment API schemas και routes `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Απλό full-stack API contract cleanup με regression tests.`
- **Αρχεία:** `app/schemas/property.py`, `app/routers/buildings.py`, `tests/test_buildings_and_leases_api.py`
- **Τι θα γίνει:**
  - Να αφαιρεθούν τα mills από create/update/out payloads και route forwarding.
  - Να επιβεβαιωθεί ότι legacy mill keys απορρίπτονται από το strict schema και ότι τα profile endpoints παραμένουν λειτουργικά.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_buildings_and_leases_api.py -v`

### - [ ] Βήμα 14: Αφαιρώντας fallback χιλιοστών από allocation engine `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Ακριβής Decimal κατανομή και fail-explicit συμπεριφορά.`
- **Αρχεία:** `app/engines/allocation_engine.py`, `tests/test_allocation_engine.py`
- **Τι θα γίνει:**
  - Κάθε `per_mill` υπολογισμός να απαιτεί ρητό profile με shares· να αφαιρεθεί ο fallback σε apartment fields.
  - Να απορρίπτονται profile shares που λείπουν για ενεργές μονάδες αντί να κατανέμεται σιωπηρά μηδενικό μερίδιο.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_allocation_engine.py -v`

### - [ ] Βήμα 15: Απαιτώντας profile στην κατανομή πετρελαίου `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Διατηρείται η ακρίβεια του engine χωρίς legacy heating weights.`
- **Αρχεία:** `app/engines/inventory_settlement_engine.py`, `tests/test_inventory_and_escrow_engines.py`
- **Τι θα γίνει:**
  - Να αφαιρεθεί η παραγωγή heating weights από `ApartmentRecord.heating_mills`.
  - What-If να χρησιμοποιεί επιλεγμένο AllocationProfile ή ρητά manual overrides και να επιστρέφει σαφές validation error όταν λείπουν.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_inventory_and_escrow_engines.py -v`

### - [ ] Βήμα 16: Μεταφέροντας το canonical import contract στα profiles `[Δυσκολία: High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Αλλάζει συνεκτικά DTO, parser και round-trip contract.`
- **Αρχεία:** `app/importer/schema.py`, `app/importer/canonical_adapter.py`, `tests/test_roundtrip_import_export.py`
- **Τι θα γίνει:**
  - Να αφαιρεθούν οι apartment mills από `ApartmentRow` και το canonical apartment sheet.
  - Να παραμένουν οι κατανομές αποκλειστικά στο υπάρχον sheet `Προφίλ Κατανομής`, με round-trip tests για μηδενικά και κανονικά shares.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_roundtrip_import_export.py -v`

### - [ ] Βήμα 17: Καθαρίζοντας το smart importer από mill columns `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Mapping/synonym changes με έλεγχο ambiguous workbook headers.`
- **Αρχεία:** `app/importer/_smart_synonyms.py`, `app/importer/_smart_extractors.py`, `tests/test_importer_readers.py`
- **Τι θα γίνει:**
  - Να αφαιρεθούν τα legacy mills ως apartment mapping targets· shares να αναγνωρίζονται μόνο ως Allocation Profile rows.
  - Να ελεγχθούν missing/ambiguous columns και οι προεπισκοπήσεις smart import.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_importer_readers.py -v`

### - [ ] Βήμα 18: Επαληθεύοντας imported profile shares και fingerprints `[Δυσκολία: High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Συνδέει atomic import validation με concurrency state.`
- **Αρχεία:** `app/importer/_service_building_upserts.py`, `app/importer/_service_guards.py`, `tests/test_data_io_api.py`
- **Τι θα γίνει:**
  - Τα per-mill profiles να ελέγχουν πλήρη active-unit coverage και άθροισμα 1000‰ πριν από commit.
  - Το preview/commit fingerprint να περιλαμβάνει profile metadata και shares αντί για deleted apartment columns.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_data_io_api.py -v`

### - [ ] Βήμα 19: Εξάγοντας allocations μόνο στο profile sheet `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Στοχευμένη ενημέρωση exporter και canonical workbook tests.`
- **Αρχεία:** `app/exporter/excel_exporter.py`, `app/exporter/_worksheet_writer.py`, `tests/test_excel_exporter.py`
- **Τι θα γίνει:**
  - Να αφαιρεθούν οι mills columns από το apartment sheet και να διατηρούνται πλήρως τα profile/share rows στο ξεχωριστό sheet.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_excel_exporter.py -v`

### - [ ] Βήμα 20: Ενημερώνοντας τον ODS converter για profile shares `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Μετασχηματισμός παλαιών spreadsheet δεδομένων χωρίς legacy πεδία στο v2 bundle.`
- **Αρχεία:** `scripts/convert_personal_ods.py`, `tests/test_personal_ods_converter.py`
- **Τι θα γίνει:**
  - Να μετατρέπονται τα αναγνωσμένα legacy weights σε `AllocationShareRow` ανά building/profile/unit και να αφαιρεθούν τα apartment mill fields από το converter output.
  - Να διατηρηθούν parity checks και οι εξαιρέσεις helper φύλλων/στηλών.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_personal_ods_converter.py -v`

### - [ ] Βήμα 21: Αφαιρώντας mills από το unit presenter contract `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συνεκτικό view-model cleanup με tests της unit card.`
- **Αρχεία:** `app/presenters/_units_models.py`, `app/presenters/units_presenter.py`, `tests/test_presenters_units.py`
- **Τι θα γίνει:**
  - Να αφαιρεθούν τα per-apartment shares από το UnitCard response/presenter· οι αναλογίες να εμφανίζονται μόνο στην προβολή Allocation Profiles.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_presenters_units.py -v`

### - [ ] Βήμα 22: Αφαιρώντας τα mills από τα apartment dialogs `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Στοχευμένη Vanilla JS αλλαγή και contract tests.`
- **Αρχεία:** `app/frontend/js/views/_unit_crud_modals.js`, `app/frontend/js/views/_unit_drawer.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Να αφαιρεθούν τα τρία πεδία/ενδείξεις και τα αντίστοιχα payload values.
  - Να εμφανίζεται οδηγία ότι οι κατανομές ρυθμίζονται στα Allocation Profiles.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 23: Καθαρίζοντας τα unit mill translation keys `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Δηλωτική αφαίρεση παλιών keys και συγχρονισμός λεξικών.`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Να αφαιρεθούν άχρηστα labels για general/heating/elevator mills και να προστεθεί κοινό Allocation Profiles notice.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_foundation.py -v`

### - [ ] Βήμα 24: Συνδέοντας το oil What-If με Allocation Profiles `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Debounce, 2-από-3 υπολογισμός και stale-response safety.`
- **Αρχεία:** `app/frontend/js/views/_building_oil_tab.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Να προστεθεί επιλογή υπάρχοντος profile και να αποστέλλεται το UUID στο ήδη υποστηριζόμενο What-If request.
  - Να εκτελείται debounced live υπολογισμός 2-από-3, να αγνοούνται παλιά responses και να γίνεται αυστηρή επικύρωση decimal input.
  - Να εμφανίζεται το ενεργό νόμισμα στα ποσά.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 25: Προσθέτοντας oil calculator μεταφράσεις `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Μικρή i18n αλλαγή και parity validation.`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Να προστεθούν τα labels/errors για profile picker, μη έγκυρο decimal και νόμισμα χωρίς hardcoded UI strings.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_foundation.py -v`

### - [ ] Βήμα 26: Προσθέτοντας mobile More navigation `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Native popover navigation με διατήρηση των υπαρχόντων routes.`
- **Αρχεία:** `app/frontend/index.html`, `app/frontend/js/_shell_controls.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Η bottom bar να έχει πέμπτη επιλογή «Περισσότερα»· το popover να εμφανίζει τις υπόλοιπες επιτρεπόμενες σελίδες με ενεργό route state.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 27: Μετατρέποντας το mobile FAB σε action menu `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Επαναχρησιμοποίηση υπαρχόντων actions και capability-aware event dispatch.`
- **Αρχεία:** `app/frontend/js/main_shell.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Το FAB να ανοίγει menu για επιτρεπόμενες ενέργειες πληρωμής/δαπάνης/σάρωσης και να συνδέεται με τα υπάρχοντα flows.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 28: Ολοκληρώνοντας mobile navigation styling και labels `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: CSS/i18n polish χωρίς backend αλλαγές.`
- **Αρχεία:** `app/frontend/css/workspace.css`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Να προστεθούν responsive styles για More popover και primary-color multi-action FAB, με translated labels και safe-area spacing.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_foundation.py -v`

### - [ ] Βήμα 29: Ευθυγραμμίζοντας το Reports mount contract `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Διόρθωση module adapter και focused smoke contract test.`
- **Αρχεία:** `app/frontend/js/views/reports.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Η view να εκθέτει `mount({root, context, store, navigate})` όπως το shell και να καλεί το υπάρχον summary endpoint.
  - Το smoke test να αποτρέπει fallback placeholder από signature mismatch.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_frontend_shells_contract.py -v`

### - [ ] Βήμα 30: Συγχρονίζοντας αρχιτεκτονική και τελική επαλήθευση `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Cross-domain regression check μετά την ολοκλήρωση όλων των UAT fixes.`
- **Αρχεία:** `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Να καταγραφούν migration `0006`, reactivation endpoint, AllocationProfile source of truth και ενημερωμένα mobile/reports contracts.
  - Να εκτελεστεί η πλήρης suite μόνο στο τελικό βήμα του Μέρους Α.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο).
- **Τροποποιημένα αρχεία:** `PROGRESS.md`; δεν έγιναν αλλαγές κώδικα.
- **Επόμενο βήμα:** Βήμα 1 (`app/iam/step_up.py`, `tests/test_iam_auth.py`, `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)]`) — lazy crypto μόνο στο TOTP branch.
