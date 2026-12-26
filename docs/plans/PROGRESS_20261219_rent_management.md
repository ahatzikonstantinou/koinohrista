# PROGRESS.md — Πολιτικές δικαιοδοσίας, μισθώσεις και εισπράξεις v2

> **Επιλεγμένη Αρχιτεκτονική:** Οι εκδόσεις Country Packs καθορίζουν τους κανόνες του οργανισμού και των ακινήτων. Ρητές χρεώσεις και ιστορικοί όροι συνδέονται με PaymentAllocation εντός των επιτρεπόμενων silos.
> Το backfill διαχωρίζει τακτοποιήσεις και εισπράξεις. Το FastAPI lifespan εκτελεί περιοδικές εργασίες και ανάκτηση δεικτών. Η μεταβολή μισθώματος απαιτεί έγκριση.
> Πλήρης προδιαγραφή στο [docs/RENT_MANAGEMENT.md](docs/RENT_MANAGEMENT.md). Καθαρό σχήμα v2 χωρίς μεταφορά παλιών εγγραφών, Open Banking, AIS ή εκτέλεση τραπεζικών συναλλαγών.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά. Διάβασε πρώτα `ARCHITECTURE.md` και μόνο τη σχετική ενότητα της προδιαγραφής. Οι διαδρομές API παρακάτω έχουν πρόθεμα `/api/v2`.
> - Στο τέλος κάθε βήματος έλεγξε syntax και στοχευμένα tests με `python3.10.exe -m pytest -v` και τα αναφερόμενα αρχεία. Πρόσθεσε νέα σενάρια όταν αναγράφεται αρχείο test στα αρχεία εργασίας. Για ελέγχους χωρίς αλλαγή test δοκίμασε και το συγκεκριμένο σενάριο χειροκίνητα. Πλήρης σουίτα μόνο στο τελευταίο βήμα.
> - Μετά την επιτυχή επαλήθευση σημείωσε `[x]`, κατέγραψε τροποποιημένα αρχεία και αποτέλεσμα, ενημέρωσε «Τρέχουσα Κατάσταση» με ακριβή επόμενη ενέργεια και `ARCHITECTURE.md` μόνο για υλοποιημένες αλλαγές αρχείων, πινάκων ή endpoints.
> - Έως τρία αρχεία εργασίας μαζί με tests ανά βήμα, πέρα από τα υποχρεωτικά αρχεία παρακολούθησης. Συγχρόνισε κάθε εξωτερική αλλαγή API με JS και selectors στο ίδιο βήμα. Τα εσωτερικά βήματα αποθήκευσης δεν αλλάζουν το δημόσιο συμβόλαιο.
> - Χρησιμοποίησε τα κοινά κλειδιά των δύο λεξικών, χωρίς hardcoded κείμενα ή διακλαδώσεις χώρας. Τήρησε FOSS, τοπικά assets, SQLAlchemy ports, Alembic με `render_as_batch=True`, καθαρούς engines και synchronous `def` routers. Διατήρησε τις ανεξάρτητες τοπικές αλλαγές του χρήστη.

---

## Πλάνο Υλοποίησης (88 Ατομικά Βήματα)

### - [ ] Βήμα 1: Σχήμα πολιτικών χώρας `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Επικύρωση και σύνθεση κανόνων`
- **Αρχεία:** `app/countries/rental_policy.py`, `app/countries/registry.py`, `tests/test_country_registry.py`
- **Τι θα γίνει:**
  - §2. Ορισμός RentalPolicy σε CountryPack και EffectiveConfig με εκδόσεις, ημερομηνίες, κατηγορία σύμβασης, επιτρεπόμενες στρατηγικές, default/restricted/mandatory και override_at. Απόρριψη άγνωστου τελεστή ή αντιφατικών ορίων. Δύο συνθετικά packs χωρίς διακλαδώσεις ανά χώρα. Επιβεβαίωσε ότι το σημερινό gr.json φορτώνεται μέχρι τη συμπλήρωση των δηλωτικών τιμών στο επόμενο βήμα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_country_registry.py`.

### - [ ] Βήμα 2: Επίλυση δικαιοδοσίας `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ιεραρχία εξαιρέσεων`
- **Αρχεία:** `app/countries/registry.py`, `app/countries/gr.json`, `tests/test_country_registry.py`
- **Τι θα γίνει:**
  - Επέκταση resolve για χώρα, υποπεριοχή, τοπικό κανόνα, οργανισμό, κτήριο, μονάδα και μίσθωση με ημερομηνία αναφοράς. Η γλώσσα αλλάζει μόνο εμφάνιση. Έλεγξε απαγορευμένο override, λήξη έκδοσης και αμφίσημη περιοχή. Στο gr.json καταχώρισε τεκμηριωμένες επιλογές, χωρίς καθολικό ποσοστό αύξησης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_country_registry.py`.

### - [ ] Βήμα 3: Ζώνες ώρας και ημερολόγια `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Όρια τοπικής ημέρας`
- **Αρχεία:** `app/countries/rental_policy.py`, `app/engines/_billing_rules.py`, `tests/test_billing_cycle_engine.py`
- **Τι θα γίνει:**
  - Επίλυση ZoneInfo ανά ακίνητο με τοπικά διαθέσιμα δεδομένα IANA σε Windows και RPi4, ελεγχόμενο path για τοπικά TZif, UTC timestamps και αποτυχία με σαφή διάγνωση αν λείπει ζώνη. Έλεγξε DST, εργάσιμες, αργίες και αλλαγή έτους.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_billing_cycle_engine.py`.

### - [ ] Βήμα 4: Ακρίβεια νομισμάτων `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Αριθμητική Decimal`
- **Αρχεία:** `app/currencies.json`, `app/engines/_common.py`, `tests/test_domain_types.py`
- **Τι θα γίνει:**
  - Τοπικός κατάλογος ISO 4217 εκτός discovery των country packs, minor units ανά νόμισμα, ανεξάρτητο cash step και ακρίβεια υπολογισμού. Δοκίμασε JPY/EUR/KWD, άγνωστο κωδικό και στρογγυλοποίηση στα όρια.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_domain_types.py`.

### - [ ] Βήμα 5: Συμφωνία επιμερισμών `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Κατανομή ελάχιστης μονάδας`
- **Αρχεία:** `app/engines/_split_ledger_payers.py`, `app/engines/split_ledger_engine.py`, `tests/test_split_ledger_engine.py`
- **Τι θα γίνει:**
  - Πέρασε ακρίβεια από το νόμισμα σε largest remainder, fixed πριν από ποσοστά, αποτίμηση πληρωμής, υπόλοιπα και resolve_rent_installment_label. Έλεγξε ισοπαλίες, τελευταία δόση και ακριβές άθροισμα σε 0/2/3 δεκαδικά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_split_ledger_engine.py`.

### - [ ] Βήμα 6: Μορφή ποσών στο UI `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Είσοδος και locale`
- **Αρχεία:** `app/frontend/js/utils.js`, `app/frontend/js/_shell_enhancements.js`, `tests/test_frontend_foundation.py`
- **Τι θα γίνει:**
  - Δώσε στα formatCurrency και numeric helpers το νόμισμα και την επιτρεπόμενη ακρίβεια. Διατήρησε ακριβές δεκαδικό string στο API. Έλεγξε υποδιαστολή, paste, stepper, 0/2/3 δεκαδικά και μικρή οθόνη.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_foundation.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 7: Λεξικά εγγραφής και ακινήτου `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Ζεύγη μεταφράσεων`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Ίδια κλειδιά onboarding και building για χώρα ακινήτων, υποπεριοχή, ζώνη, εξαιρέσεις, προεπισκόπηση συνεπειών και σφάλματα. Καμία εισαγωγή country-specific κειμένων σε JS.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_foundation.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 8: Δικαιοδοσία οργανισμού και ακινήτου `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Alembic και περιορισμοί`
- **Αρχεία:** `app/db/models/iam.py`, `app/db/models/building.py`, `alembic/versions/0010_jurisdiction.py`
- **Τι θα γίνει:**
  - Μετά το 0009 πρόσθεσε χωριστή δικαιοδοσία οργανισμού, υποπεριοχή, timezone και άδεια πολλών χωρών. Στο κτήριο αποθήκευσε επιλεγμένη δικαιοδοσία, χρόνο ισχύος και έκδοση. Χωρίς αυθαίρετο GR, χωρίς backfill παλιάς ΒΔ. Έλεγχος upgrade/downgrade σε κενή βάση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

### - [ ] Βήμα 9: Προτιμήσεις οργανισμού στο IAM `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Αντιστοίχιση ORM και domain`
- **Αρχεία:** `app/domain/iam.py`, `app/repositories/_iam_mappers.py`, `tests/test_iam_repo.py`
- **Τι θα γίνει:**
  - Μετέφερε τις ρυθμίσεις στο IamOrganizationRecord και στη λίστα πεδίων του mapper. Έλεγξε create/read/update και ανεξαρτησία από locale_country_code και reporting_currency χρήστη.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_iam_repo.py`.

### - [ ] Βήμα 10: Τοποθεσία στο BuildingRecord `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Αποθήκευση και ανάκτηση`
- **Αρχεία:** `app/domain/building.py`, `app/repositories/_building_mappers.py`, `tests/test_building_repo.py`
- **Τι θα γίνει:**
  - Αντιστοίχισε τα πεδία περιοχής και προέλευσης κανόνα. Έλεγξε διατήρηση υφιστάμενης δικαιοδοσίας μετά από αλλαγή προεπιλογών οργανισμού και δύο οργανισμούς με διαφορετικές περιοχές.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_building_repo.py`.

### - [ ] Βήμα 11: Αρχική ρύθμιση οργανισμού `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Κοινή ροή δημιουργίας`
- **Αρχεία:** `app/services/setup_service.py`, `app/cli.py`, `tests/test_setup_and_cli.py`
- **Τι θα γίνει:**
  - Τα complete_first_run_setup και register_self_service_org λαμβάνουν δικαιοδοσία ανεξάρτητα από το locale. Επικύρωσε πριν από εγγραφή, διάθεσε ίδιες επιλογές στο CLI και μην επαναλαμβάνεις ρύθμιση σε προσκεκλημένους.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_setup_and_cli.py`.

### - [ ] Βήμα 12: Self-registration και first run `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συγχρονισμός φόρμας και API`
- **Αρχεία:** `app/routers/_auth_onboarding.py`, `app/frontend/js/setup.js`, `tests/test_auth_api.py`
- **Τι θα γίνει:**
  - GET /auth/setup-status επιστρέφει δημόσιες επιλογές. POST /auth/first-run-setup και /auth/register δέχονται το νέο σχήμα. Στο #setup-form δημιούργησε δυναμικά #property-country και εξαρτώμενα region/zone μόνο σε αμφισημία. Χρησιμοποίησε τους υπάρχοντες wrappers payload. Έλεγξε locale άλλης χώρας και invite.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_auth_api.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 13: Διαχείριση δικαιοδοσίας `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Δικαιώματα και αλλαγή ισχύος`
- **Αρχεία:** `app/services/platform_org_service.py`, `app/services/property_service.py`, `tests/test_property_service.py`
- **Τι θα γίνει:**
  - Κάλυψε και δημιουργία οργανισμού από platform admin. Για κτήριο επίλυσε χώρα από οργανισμό και υποπεριοχή από τοπικά στοιχεία διεύθυνσης. Άρνηση μη εξουσιοδοτημένης εξαίρεσης. Preview διαφορών με ημερομηνία ισχύος και audit χωρίς μεταβολή ιστορικού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_property_service.py`.

### - [ ] Βήμα 14: Ρυθμίσεις πολλών χωρών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σχήματα και φόρμα διαχειριστή`
- **Αρχεία:** `app/schemas/settings.py`, `app/routers/_iam_platform_org_routes.py`, `app/frontend/js/views/_settings_platform_tab.js`
- **Τι θα γίνει:**
  - Συγχρόνισε POST/PATCH /iam/organizations με τη φόρμα και τον υφιστάμενο payload wrapper. Δήλωση προεπιλογών, ρητή ενεργοποίηση εξαιρέσεων, εμφάνιση επιπτώσεων πριν από επιβεβαίωση. Διατήρησε τον υφιστάμενο έλεγχο platform admin.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_settings_and_iam_api.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 15: Κληρονομικότητα στη φόρμα κτηρίου `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Δυναμικά πεδία και payload`
- **Αρχεία:** `app/schemas/property.py`, `app/routers/buildings.py`, `app/frontend/js/views/_building_info_modals.js`
- **Τι θα γίνει:**
  - Συγχρόνισε GET/POST/PATCH κτηρίου και τον αποστελλόμενο JSON με εφαρμοζόμενη περιοχή, νόμισμα, ζώνη και δικαίωμα εξαίρεσης. Κρύψε επιλογέα χώρας στη συνήθη ροή, κατάργησε fallback GR και απαίτησε διευκρίνιση για αμφίσημη διεύθυνση.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 16: Έλεγχος εγγραφής έως ακίνητο `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Διαδοχικές ροές API`
- **Αρχεία:** `tests/test_buildings_and_leases_api.py`, `tests/test_settings_and_iam_api.py`, `tests/test_setup_and_cli.py`
- **Τι θα γίνει:**
  - Δοκίμασε δύο οργανισμούς, αυτοεγγραφή, προσκεκλημένο, αλλαγή προεπιλογής, ταχυδρομικό κώδικα με δύο περιοχές και απόρριψη πλαστογραφημένης επιλογής χώρας. Έλεγξε ότι κανένα υφιστάμενο ακίνητο δεν αλλάζει σιωπηλά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py tests/test_settings_and_iam_api.py tests/test_setup_and_cli.py`.

### - [ ] Βήμα 17: Εγγραφές και συμβόλαιο βιβλίου ενοικίων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Αμετάβλητες δομές και ports`
- **Αρχεία:** `app/domain/rent.py`, `app/repositories/rent_interfaces.py`, `tests/test_domain_types.py`
- **Τι θα γίνει:**
  - §3. Όροι, διαστήματα κάλυψης, χρεώσεις, οφειλέτες, δικαιούχοι, τακτοποιήσεις και διορθώσεις. Δημόσια UUID, ποσά Decimal, χρονικά snapshots. Ορισμός operation ports με υποχρεωτικό organization_id και batch ανάκτηση. Το monthly_rent στο LeaseRecord αποτελεί προβολή του όρου.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_domain_types.py`.

### - [ ] Βήμα 18: Μοντέλα βιβλίου ενοικίων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συσχετίσεις SQLAlchemy`
- **Αρχεία:** `app/db/models/rent.py`, `app/db/models/__init__.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Δήλωσε lease_rent_terms, rent_charges, rent_charge_payers, rent_charge_beneficiaries και rent_settlements. Χωριστή κανονική έναρξη και πραγματική κάλυψη, FK RESTRICT, πηγή και snapshot, μοναδικότητα κανονικής χρέωσης ανά οργανισμό, μίσθωση και period_start. Έλεγξε registration και metadata.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

### - [ ] Βήμα 19: Σχήμα χρεώσεων και πληρωτών `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Alembic με χρονικά FK`
- **Αρχεία:** `app/db/models/building.py`, `alembic/versions/0011_rent_ledger.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Δημιούργησε τους πέντε πίνακες, indexes και constraints. Ισχύς από/έως σε lease_payers. Μόνη πηγή οικονομικού ιστορικού οι όροι. Το monthly_rent είναι προβολή τρέχοντος συμβολαίου, χωρίς χρήση στον υπολογισμό παρελθόντος. Δοκίμασε FKs, μοναδικότητα και κενή αναβάθμιση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

### - [ ] Βήμα 20: Ιστορική σύνθεση πληρωτών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Επιλογή βάσει ημερομηνίας`
- **Αρχεία:** `app/domain/building.py`, `app/repositories/_building_mappers.py`, `tests/test_building_repo.py`
- **Τι θα γίνει:**
  - Μετέφερε τα παράθυρα ισχύος του LeasePayerRecord. Έλεγξε αλλαγή πληρωτή μέσα στον μήνα, ληγμένη σύνθεση και ανάκτηση παλαιού διαστήματος ανεξάρτητα από το σημερινό is_active. Σύνδεσε την προβολή ποσού με τον αντίστοιχο όρο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_building_repo.py`.

### - [ ] Βήμα 21: Αποθετήριο χρεώσεων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Scoped queries και συναλλαγές`
- **Αρχεία:** `app/repositories/rent_repo.py`, `tests/test_rent_repo.py`
- **Τι θα γίνει:**
  - Υλοποίησε το port με SQLAlchemy και κοινό session, χωρίς commit ανά γραμμή. Batch ανάγνωση όρων, κάλυψης και ανοικτών υπολοίπων, απόρριψη επικαλυπτόμενων όρων. Έλεγξε rollback, απομόνωση και απουσία N+1.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_repo.py`.

### - [ ] Βήμα 22: Περιοδικές χρεώσεις και αναλογία `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Πολυπαραγοντικός engine`
- **Αρχεία:** `app/engines/rent_billing_engine.py`, `tests/test_rent_billing_engine.py`
- **Τι θα γίνει:**
  - Καθαρός υπολογισμός υποστηριζόμενων κύκλων, άγκυρας, ημερομηνίας έκδοσης, billing_day, χάριτος και ορίων [start,end). Έλεγξε 15–15, δίσεκτο Φεβρουάριο, 31η, δύο κύκλους ανά μήνα, μεταβολή όρου, 16/06 και 600 → 300 ή 600 ανά στρατηγική.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_billing_engine.py`.

### - [ ] Βήμα 23: Οφειλέτες και δικαιούχοι εσόδου `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Χρονικά βάρη και στρογγυλοποίηση`
- **Αρχεία:** `app/engines/_split_ledger_payers.py`, `app/engines/rent_billing_engine.py`, `tests/test_rent_billing_engine.py`
- **Τι θα γίνει:**
  - Χρησιμοποίησε rent/all, fixed και ποσοστά, χάρη ανά οφειλέτη, τεκμηριωμένο μοναδικό στόχο όταν δεν υπάρχουν splits. Χρονικός επιμερισμός δικαιωμάτων βάσει pack, κοινός εισπράττων και έλεγχος ασάφειας. Για 800 έλεγξε 480/320 και 400/400 με μηδενική ψιλή κυριότητα μόνο στο αντίστοιχο προφίλ.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_billing_engine.py`.

### - [ ] Βήμα 24: Υπηρεσία παραγωγής χρεώσεων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σύνθεση engine και repository`
- **Αρχεία:** `app/services/rent_billing_service.py`, `app/repositories/rent_repo.py`, `tests/test_rent_billing_service.py`
- **Τι θα γίνει:**
  - Μία generate_missing για trigger, scheduler και preview. Επίλεξε επιλέξιμους κύκλους έως τοπική ημερομηνία, ακόμη και για λήξεις εν μέσω διακοπής. Εξαίρεσε ιδιοκατοίκηση, μηδενικό ενοίκιο και μη επιβεβαιωμένο εύρος εισαγωγής. Αποθήκευσε τα δύο splits, όρους, έκδοση και audit ατομικά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_billing_service.py`.

### - [ ] Βήμα 25: Μεταβολές σύμβασης και λήξη `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Μεταβάσεις οικονομικής κατάστασης`
- **Αρχεία:** `app/services/lease_service.py`, `app/services/_lease_helpers.py`, `tests/test_oil_and_lease_services.py`
- **Τι θα γίνει:**
  - Δημιουργία πρώτου όρου, μεταβολές με ισχύ, ανανέωση με ή χωρίς αλλαγή και λήξη έως την τελευταία καλυπτόμενη ημέρα. Κλείσιμο ισχύος πληρωτών αντί απώλειας ιστορικού. Πρόβλεψε σύνδεση του port στη σύνθεση υπηρεσίας. Αναδρομικές διαφορές απαιτούν preview και συνδεδεμένη διόρθωση. Ενημέρωσε την προβολή του τρέχοντος μισθώματος στην ίδια συναλλαγή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_oil_and_lease_services.py`.

### - [ ] Βήμα 26: Λεξικά οικονομικής καρτέλας `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Συγχρονισμένο i18n`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Κοινά κλειδιά για σύμβαση, ενοίκια, καρτέλα, KPI, πληρωτές, backfill, δόσεις, αποδείξεις, scheduler, αναθεωρήσεις, εγγύηση και μηνύματα validation. Συγχρονισμός ονομάτων και placeholders.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_foundation.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 27: Προβολή επιτρεπόμενων όρων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Μοντέλα φόρμας και δικαιώματα`
- **Αρχεία:** `app/schemas/leases.py`, `app/presenters/leases_presenter.py`, `tests/test_presenters_building_and_leases.py`
- **Τι θα γίνει:**
  - Απόδωσε ανά μίσθωση επιτρεπόμενες στρατηγικές, ενεργό όρο, ιστορικό, ημερομηνίες ισχύος πληρωτών και δυνατότητες εγγραφής. Επέκτεινε create/update/renew/terminate DTOs με αυστηρή επικύρωση και δημόσια UUID.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_building_and_leases.py`.

### - [ ] Βήμα 28: Σύνδεση lifecycle μίσθωσης `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ενιαίο συμβόλαιο φορμών`
- **Αρχεία:** `app/routers/leases.py`, `app/frontend/js/views/_lease_modals.js`, `tests/test_buildings_and_leases_api.py`
- **Τι θα γίνει:**
  - Σύνδεσε RentRepository και υπηρεσία στους υπάρχοντες GET/POST/PATCH /leases, /renew και /terminate. Μετέφερε με τους υπάρχοντες payload wrappers ημερομηνία ισχύος, κύκλο, proration, ρήτρα και όρια, με #lease-rent-terms. Για έναρξη στο παρελθόν απαίτησε απόφαση για το ιστορικό πριν από παραγωγή.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 29: Ισχύς και αντικατάσταση πληρωτών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: CRUD χωρίς απώλεια ιστορικού`
- **Αρχεία:** `app/routers/leases.py`, `app/frontend/js/views/_lease_payers_modal.js`, `tests/test_buildings_and_leases_api.py`
- **Τι θα γίνει:**
  - Συγχρόνισε /leases/{uuid}/payers και φόρμα για ισχύ, κατηγορία, χάρη και split. Έλεγξε απόρριψη επικάλυψης, αλλαγή δικαιούχου υποχρέωσης και διατήρηση των εκδοθεισών γραμμών.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 30: Στόχος κατανομής ενοικίου `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Alembic και αποκλειστικά FK`
- **Αρχεία:** `app/db/models/ledger.py`, `alembic/versions/0012_rent_payments.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Πρόσθεσε Payment.payment_domain, PaymentAllocation.rent_charge_payer_id, ελεγμένη κατηγορία, FK και CHECK αποκλειστικότητας με assessment/bill. Σταθερό idempotency key ανά πράξη και οργανισμό. Εξασφάλισε σύνδεση επαληθευμένων εισπράξεων με τους δικαιούχους. Χωρίς μετατροπή παλιών allocations.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

### - [ ] Βήμα 31: Αποθήκευση κατανομών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Mapper και δομές πληρωμών`
- **Αρχεία:** `app/domain/ledger.py`, `app/repositories/_ledger_mappers.py`, `tests/test_ledger_repo.py`
- **Τι θα γίνει:**
  - Αποθήκευση και ανάκτηση πεδίων domain, αναφοράς χρέωσης και επανάληψης. Έλεγξε πληρωμή με πολλές περιόδους, ανάκτηση στόχου και ανεξάρτητα νομίσματα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_ledger_repo.py`.

### - [ ] Βήμα 32: Πολιτική πρόσβασης σε εισπράξεις `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Απομόνωση τριών silos`
- **Αρχεία:** `app/services/_payment_auth.py`, `app/iam/policy_engine.py`, `tests/test_silo_policy_engine.py`
- **Τι θα γίνει:**
  - Επίλυση scope από οικονομική πράξη και πραγματικό στόχο. org_admin εντός οργανισμού, εξουσιοδοτημένοι ιδιοκτήτες και property manager, tenant/co_tenant μόνο ίδιο μερίδιο. Αποκλεισμός building_admin από rent και εγγραφών magic link. HTTP 404 εκτός scope σε δημιουργία, review και μεταβολές.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_silo_policy_engine.py`.

### - [ ] Βήμα 33: Κατανομή δόσεων και πιστωτικού `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: FIFO πολλών περιόδων και νομισμάτων`
- **Αρχεία:** `app/services/_payment_allocations.py`, `app/engines/split_ledger_engine.py`, `tests/test_payment_service.py`
- **Τι θα γίνει:**
  - Κατάργησε τη διοχέτευση mixed → rent. Επιλογή στόχων ή FIFO εντός ίδιου domain, μίσθωσης, πληρωτή και νομίσματος. Έλεγξε 600 με 200+150+250, πολλούς μήνες, υπερπληρωμή, ρητό πιστωτικό και απαγόρευση μη τεκμηριωμένου FX.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payment_service.py`.

### - [ ] Βήμα 34: Επιβεβαίωση και αντιλογισμός `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Ακεραιότητα και έλεγχοι πρόσβασης`
- **Αρχεία:** `app/services/payment_service.py`, `app/repositories/ledger_repo.py`, `tests/test_payment_service.py`
- **Τι θα γίνει:**
  - Έλεγξε ξανά υπόλοιπο κατά το verify σε ατομική συναλλαγή, pending/rejected εκτός ταμείου. Κατανομή πραγματικής δόσης σε δικαιούχους. Φύλαξε ιστορικό σε PATCH/unlink/delete, αντιλογισμό και replay. Δοκίμασε δύο ταυτόχρονες επιβεβαιώσεις και ίδιο key με διαφορετικό payload.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payment_service.py`.

### - [ ] Βήμα 35: Συμβόλαιο και προβολή πληρωμών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: DTO και projections`
- **Αρχεία:** `app/schemas/ledger.py`, `app/presenters/payments_presenter.py`, `tests/test_presenters_payments_and_reports.py`
- **Τι θα γίνει:**
  - Κατηγορία, payment_date, κύκλοι και allocations ανά δημόσιο UUID, capabilities, pending και σύνδεσμος απόδειξης μόνο για verified. Φίλτρα ημερομηνίας είσπραξης και περιόδου χρέωσης ανεξάρτητα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_payments_and_reports.py`.

### - [ ] Βήμα 36: API δόσεων και ιστορικού `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συγχρονισμός αιτημάτων και φίλτρων`
- **Αρχεία:** `app/routers/payments.py`, `app/frontend/js/core/_api_ledger.js`, `tests/test_payments_and_reports_api.py`
- **Τι θα γίνει:**
  - Συγχρόνισε GET/POST /payments, verify/reject, PATCH, DELETE και unlink με τους JS wrappers. Διατήρησε Idempotency-Key, προστασία 409 και 404. Δοκίμασε ένα ποσό σε πολλούς στόχους, φίλτρα και απόρριψη ξένου UUID.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payments_and_reports_api.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 37: Γρήγορη καταχώρηση `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Κοινός έλεγχος στόχου`
- **Αρχεία:** `app/routers/_ui_payments.py`, `app/frontend/js/views/_quick_payment_dialog.js`, `tests/test_ui_api.py`
- **Τι θα γίνει:**
  - POST /ui/payments/quick μέσω του ίδιου PaymentService. Κλείδωσε domain, πληρωτή και στόχο στη φόρμα, απόρριψε μικτούς στόχους και διατήρησε undo με σταθερό κλειδί. Δοκίμασε απευθείας αίτημα και αλλαγή global period με ανοιχτό dialog.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_ui_api.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 38: Προεπισκόπηση ιστορικού `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Επαναχρησιμοποίηση υπολογισμών`
- **Αρχεία:** `app/services/rent_backfill_service.py`, `tests/test_rent_backfill.py`
- **Τι θα γίνει:**
  - §4. Dry-run χωρίς writes, επιλεγμένο εύρος από start_date, ιστορικοί όροι, ανοιχτά, settled_through_period με ακριβή κύκλο ή ανά πληρωτή. Δείξε ελλείψεις και πραγματικές πληρωμές. Για 36×500 μέχρι 10/2026 έλεγξε 18.000 χρεώσεις, 17.000 τακτοποιήσεις και 1.000 υπόλοιπο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_backfill.py`.

### - [ ] Βήμα 39: Οριστικοποίηση ιστορικού `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Μετάβαση από preview σε commit`
- **Αρχεία:** `app/services/rent_backfill_service.py`, `app/repositories/rent_repo.py`, `tests/test_rent_backfill.py`
- **Τι θα γίνει:**
  - Επανυπολόγισε στην ίδια συναλλαγή, σύγκρινε έκδοση/αποτύπωμα preview, απόρριψε stale με 409. Δημιούργησε historical_settlement μόνο για καθαρό υπόλοιπο, audit και κάλυψη για scheduler. Έλεγξε rollback και επανάληψη χωρίς νέα είσπραξη ή PDF.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_backfill.py`.

### - [ ] Βήμα 40: Κοινή περιοδική εργασία `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Lifecycle και διακοπή εργασιών`
- **Αρχεία:** `app/scheduler.py`, `app/main.py`, `tests/test_scheduler.py`
- **Τι θα γίνει:**
  - §6. Εξαγωγή asyncio loop από τον υπάρχοντα connector με ανεξάρτητα switches, Event, Semaphore, to_thread, SessionLocal ανά εργασία και graceful shutdown. Έλεγξε ακύρωση, εξαίρεση, τερματισμό και αμετάβλητο polling λογαριασμών.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_scheduler.py`.

### - [ ] Βήμα 41: Αυτόματη κάλυψη χαμένων περιόδων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σύνθεση scheduler και service`
- **Αρχεία:** `app/scheduler.py`, `app/main.py`, `tests/test_rent_scheduler.py`
- **Τι θα γίνει:**
  - Run στην εκκίνηση και ανά ρυθμιζόμενο διάστημα σε μικρές παρτίδες. Αναφορά ανά οργανισμό, απομόνωση αποτυχίας, νέα session, μοναδικότητα με χειρισμό συγκεκριμένης σύγκρουσης. Δοκίμασε διακοπή δύο μηνών, DST και παράλληλη χειροκίνητη παραγωγή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_scheduler.py`.

### - [ ] Βήμα 42: Καρτέλα ενοικίου και DTO ενεργειών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συγκεντρωτικά υπόλοιπα`
- **Αρχεία:** `app/schemas/rent.py`, `app/presenters/rent_presenter.py`, `tests/test_rent_presenter.py`
- **Τι θα γίνει:**
  - Πρόβαλε ιστορικό ανά lease, ορατούς στόχους, υπολογισμό υπολοίπου, χωριστά paid/pending/settled/overdue και KPI ανά νόμισμα χωρίς διπλομέτρηση. Strict UUID σχήματα για generate, preview, commit, run και status.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_presenter.py`.

### - [ ] Βήμα 43: API καρτέλας και scheduler `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Routes και JS client`
- **Αρχεία:** `app/routers/rent.py`, `app/frontend/js/core/_api_rent.js`, `tests/test_rent_api.py`
- **Τι θα γίνει:**
  - Δημιούργησε def router με GET /leases/{uuid}/rent-charges, POST /leases/{uuid}/rent-charges/generate, POST /rent-billing/run και GET /rent-billing/status. Ίδια ονόματα στα ES exports, στοχευμένο scope και tests με απομονωμένο router πριν το mount.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_api.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 44: API ιστορικού και σύνδεση υπηρεσιών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συντονισμός preview και commit`
- **Αρχεία:** `app/routers/rent.py`, `app/frontend/js/core/_api_rent.js`, `tests/test_rent_api.py`
- **Τι θα γίνει:**
  - POST /leases/{uuid}/backfill/preview και /commit με τα ίδια πεδία και κλειδί επανάληψης. Δοκίμασε 404, stale preview, διαδοχικό commit και απουσία writes στο dry-run. Οι συναλλαγές μένουν σε services.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_api.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 45: Ενεργοποίηση του router `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Δηλωτική εγγραφή και exports`
- **Αρχεία:** `app/main.py`, `app/frontend/js/core/api.js`, `tests/test_rent_api.py`
- **Τι θα γίνει:**
  - Σύνδεσε τον router μία φορά κάτω από /api/v2 και εξήγαγε τους clients. Έλεγξε καταχώρηση πραγματικών routes στο app, scope και επικοινωνία client με το συμφωνημένο prefix.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_api.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 46: Δημοσιεύσεις και προτάσεις `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Alembic με έκδοση και μοναδικότητα`
- **Αρχεία:** `app/db/models/rent.py`, `alembic/versions/0013_rent_reviews.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Δημόσιες οικονομικές παρατηρήσεις ανά σειρά/περίοδο/έκδοση και rent_review_proposals ανά οργανισμό, όρο και γεγονός. Ανάκτηση, URL, αποτύπωμα, έκδοση parser, τιμή, μονάδα, απόφαση και σύνδεση νέου όρου. Δοκίμασε διπλότυπα και διορθώσεις.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

### - [ ] Βήμα 47: Αποθετήριο δεικτών και αποφάσεων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Διαχωρισμός δημόσιων και ιδιωτικών δεδομένων`
- **Αρχεία:** `app/domain/rent.py`, `app/repositories/rent_interfaces.py`, `app/repositories/rent_repo.py`
- **Τι θα γίνει:**
  - Πρόσθεσε records και port για λήψη τελευταίας επικυρωμένης έκδοσης ανά περίοδο, deduplication και scoped proposals. Διατήρησε τον προμηθευτή κοινό για τους οργανισμούς χωρίς ανάμειξη δεδομένων μισθώσεων. Έλεγξε αποθήκευση και ανάγνωση των δύο ειδών εγγραφών στην ίδια συνεδρία.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_repo.py tests/test_db_agnostic_and_alembic.py`.

### - [ ] Βήμα 48: Προφίλ δημόσιων πηγών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Δηλωτικά plugins`
- **Αρχεία:** `app/countries/rental_policy.py`, `app/countries/gr.json`, `tests/test_country_registry.py`
- **Τι θα γίνει:**
  - §5. Επικύρωσε αναγνωριστικό σειράς, επίσημη διεύθυνση, επιτρεπόμενους hosts, schedule, timezone, κανόνα εντοπισμού, μορφή και mapping. Δήλωσε ELSTAT_DKT87. Απόρριψε άγνωστο parser. Όχι εκτελέσιμο JSON ή if χώρας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_country_registry.py`.

### - [ ] Βήμα 49: Ανάκτηση δημόσιων στοιχείων `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Έλεγχος εξωτερικών πηγών`
- **Αρχεία:** `app/services/indicator_fetcher.py`, `tests/test_indicator_fetcher.py`
- **Τι θα γίνει:**
  - Χρησιμοποίησε httpx με έλεγχο επιτρεπόμενων προορισμών και redirects, όρια μεγέθους, MIME, timeout και backoff. Καμία αποστολή στοιχείων μίσθωσης. MockTransport για μη διαθέσιμη πηγή, λάθος αρχείο και αποτυχία δικτύου. Χρησιμοποίησε μόνο ελεγμένα προφίλ, χωρίς εισαγωγή URL από τον ένοικο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_indicator_fetcher.py`.

### - [ ] Βήμα 50: Ανάγνωση δομημένων δεικτών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Κανονικοποίηση διαφορετικών μορφών`
- **Αρχεία:** `app/services/indicator_parsers.py`, `tests/test_indicator_parsers.py`
- **Τι θα γίνει:**
  - Κοινό συμβόλαιο parse για JSON, CSV, HTML και XLSX με stdlib/openpyxl. Αντιστοίχισε μονάδα, locale, παρατήρηση, δημοσίευση και περίοδο εφαρμογής. Δοκίμασε συνθετικά αρχεία εντός test, ελλιπείς στήλες και αμφίσημες τιμές.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_indicator_parsers.py`.

### - [ ] Βήμα 51: ΕΛΣΤΑΤ και PDF αναπροσαρμογής `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Επαλήθευση αριθμητικών τιμών`
- **Αρχεία:** `app/services/indicator_parsers.py`, `app/services/indicator_fetcher.py`, `tests/test_indicator_parsers.py`
- **Τι θα γίνει:**
  - Βρες το συνδεδεμένο PDF από τη μηνιαία σελίδα, διάβασε κείμενο με pypdf και κανόνες του pack. Τοπικό δείγμα DKT87 2025-M07 για εφαρμογή 08/2025 με δύο σειρές 3,1% και 2,3%. Ελλιπές, σαρωμένο ή αλλοιωμένο έγγραφο απαιτεί έλεγχο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_indicator_parsers.py`.

### - [ ] Βήμα 52: Προγραμματισμένη ενημέρωση δεικτών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Επαναλήψεις και cache`
- **Αρχεία:** `app/services/indicator_service.py`, `app/scheduler.py`, `tests/test_indicator_service.py`
- **Τι θα γίνει:**
  - Ανεξάρτητη εργασία ανά ενεργή πηγή/σειρά. Έλεγξε ελλείψεις, χειροκίνητο retry, τοπικό αρχείο ή τιμή με πηγή, validation, διορθωμένη έκδοση και αδράνεια offline. Καμία υποκατάσταση άλλου μήνα ή επίπτωση στην παραγωγή ενοικίων. Κράτησε ανεπιβεβαίωτη χειροκίνητη τιμή ιδιωτική μέχρι τον έλεγχο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_indicator_service.py`.

### - [ ] Βήμα 53: Υπολογισμός προτεινόμενου μισθώματος `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Decimal και διαφορετικές ρήτρες`
- **Αρχεία:** `app/engines/rent_review_engine.py`, `tests/test_rent_review_engine.py`
- **Τι θα γίνει:**
  - none/manual, fixed_amount, fixed_percentage, published_rate, index_change, index_ratio, indexed_percentage, capped_index. Επίλεξε ρήτρα, όρια, μειώσεις και στρογγυλοποίηση. Για 600 έλεγξε 618,60 και 613,80 χωρίς δεύτερο 75%. Σε ασάφεια μόνο υπενθύμιση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_review_engine.py`.

### - [ ] Βήμα 54: Απόφαση αναπροσαρμογής `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Κύκλος ζωής έγκρισης`
- **Αρχεία:** `app/services/rent_review_service.py`, `app/repositories/rent_repo.py`, `tests/test_rent_review_service.py`
- **Τι θα γίνει:**
  - Πρόταση, αναβολή, απόρριψη, έγκριση, ακύρωση παρωχημένης πρότασης. Έλεγξε ownership, κοινοποίηση, συναίνεση, δικαιολογητικά και ισχύ. Μόνο έγκριση δημιουργεί νέο όρο μία φορά. Μην ξαναγράφεις εκδοθείσες χρεώσεις.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_review_service.py`.

### - [ ] Βήμα 55: Ειδοποιήσεις και εκκίνηση εργασιών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σύνδεση εργασιών στο lifespan`
- **Αρχεία:** `app/scheduler.py`, `app/main.py`, `tests/test_rent_scheduler.py`
- **Τι θα γίνει:**
  - Ενεργοποίησε περιοδική ανάκτηση, έλεγχο προσεχών αναθεωρήσεων, λήξεων και εκκαθαρίσεων με τοπική ημερομηνία. Αποφυγή διπλών υπενθυμίσεων. Δοκίμασε restart, offline και αμετάβλητο μίσθωμα χωρίς έγκριση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_scheduler.py`.

### - [ ] Βήμα 56: API προτάσεων και πηγών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Δικαιώματα ενεργειών και client`
- **Αρχεία:** `app/routers/rent.py`, `app/frontend/js/core/_api_rent.js`, `tests/test_rent_api.py`
- **Τι θα γίνει:**
  - GET /leases/{uuid}/rent-reviews και POST /leases/{uuid}/rent-reviews/{review_uuid}/decision. Πρόσθεσε /rent-billing/indicators για κατάσταση, ελεγχόμενο refresh και εισαγωγή αρχείου/τιμής με πηγή. Απομόνωσε μη επικυρωμένες χειροκίνητες τιμές ανά οργανισμό. Δοκίμασε επικύρωση, 404 και stale 409.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_api.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 57: Πλοήγηση και KPI μισθώσεων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σύνδεση προβολών με store`
- **Αρχεία:** `app/frontend/js/views/leases.js`, `app/frontend/js/views/_lease_rent_tab.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - §7. Segmented tabs Μισθωτήρια, Ενοίκια, Ιστορικό. Διατήρησε ?apartment, ενεργή καρτέλα και global period σε periodChanged, roleChanged, buildingChanged. Ακύρωσε παρωχημένα responses. Εμφάνισε KPI ανά νόμισμα, φίλτρα, παλαιές οφειλές και κατάσταση χωρίς δεδομένα.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 58: Ιστορική καρτέλα και backfill dialog `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Αλληλεπίδραση preview και commit`
- **Αρχεία:** `app/frontend/js/views/_lease_rent_tab.js`, `app/frontend/js/views/_lease_backfill_dialog.js`, `app/frontend/js/views/_lease_modals.js`
- **Τι θα γίνει:**
  - Σύνδεσε παρελθοντική δημιουργία και υπάρχουσα μίσθωση με #rent-backfill. Εμφάνισε όρους, εύρος, ανάλυση ανά έτος/κύκλο/πληρωτή, ελλείψεις και τακτοποιήσεις. Ακύρωση χωρίς writes, επιβεβαίωση με νέο preview μετά από 409 και ανανέωση καρτέλας.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 59: Προβολή αναθεωρήσεων και πηγών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Διάλογοι απόφασης`
- **Αρχεία:** `app/frontend/js/views/_lease_reviews.js`, `app/frontend/js/views/_lease_rent_tab.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Στο #rent-review εμφάνισε όρο, πηγή, περίοδο, ποσοστό, διαφορά, ισχύ και προϋποθέσεις. Σύνδεσε έγκριση, αναβολή, απόρριψη, χειροκίνητη εισαγωγή/έλεγχο πηγής, last run και manual generation βάσει δικαιωμάτων.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 60: Κοινή φόρμα είσπραξης `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συντονισμός δόσεων`
- **Αρχεία:** `app/frontend/js/views/_rent_payment_dialog.js`, `app/frontend/js/views/_lease_rent_tab.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Native #rent-payment με πληρωτή, κύκλους, FIFO ή ρητή κατανομή, υπόλοιπο πριν/μετά, ποσό, μέθοδο, ημερομηνία, σημειώσεις, πιστωτικό και επιλογή PDF μετά το verified. Έλεγξε διπλό submit, απαγόρευση υπερπληρωμής και πολλαπλές περιόδους.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 61: Ιστορικό και φίλτρα πληρωμών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Προβολή κατανομών`
- **Αρχεία:** `app/frontend/js/views/payments.js`, `app/frontend/js/views/_payments_modals.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Σύνδεσε την κοινή φόρμα, φίλτρο domain, verification και διαφορετικές ημερομηνίες. Εμφάνισε στόχους και receipt_pdf_url ανά verified. Αφαίρεσε hardcoded λεκτικά κατανομών χρησιμοποιώντας τα κοινά κλειδιά και σεβάσου τα permissions διόρθωσης.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 62: Οφειλές μονάδας από τις χρεώσεις `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Μαζική προβολή υπολοίπων`
- **Αρχεία:** `app/presenters/_units_loader.py`, `app/presenters/_units_settlements.py`, `tests/test_presenters_units.py`
- **Τι θα γίνει:**
  - Φόρτωσε μαζικά από το rent port με το ίδιο session. Αντικατάστησε τον υπολογισμό από monthly_rent και το πρώτο ενεργό lease. Κάλυψε διαδοχικές μισθώσεις, δικά μου μερίδια, παλαιές οφειλές, χάρη, pending και ξεχωριστό quick target.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_units.py`.

### - [ ] Βήμα 63: Σύνδεση Units με την καρτέλα `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: DTO και εξαρτήσεις presenter`
- **Αρχεία:** `app/presenters/_units_models.py`, `app/presenters/units_presenter.py`, `tests/test_presenters_units.py`
- **Τι θα γίνει:**
  - Δώσε στη μονάδα κύκλους, UUID, ανάλυση κατηγορίας, capabilities και δικαίωμα εγγραφής. Σύνδεσε τον κοινό loader χωρίς N+1. Έλεγξε org_admin, owner, tenant, building_admin και εναλλαγή ρόλου.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_units.py`.

### - [ ] Βήμα 64: Είσπραξη μέσα από το drawer `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Διατήρηση UI κατάστασης`
- **Αρχεία:** `app/frontend/js/views/_unit_drawer.js`, `app/frontend/js/views/_unit_drawer_sections.js`, `app/frontend/js/views/units.js`
- **Τι θα γίνει:**
  - Μία ενέργεια ανά ενοίκιο, κοινόχρηστα ή άλλο λογαριασμό. Άνοιξε τον κοινό διάλογο και διατήρησε drawer, tab, εστίαση και επιλεγμένη μονάδα μετά την αποθήκευση. Σύνδεσμος προς #leases με apartment UUID.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 65: Dashboard ανά περίοδο και νόμισμα `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συμφωνία συνόλων`
- **Αρχεία:** `app/presenters/_dashboard_kpis.py`, `app/presenters/dashboard_presenter.py`, `tests/test_presenters_dashboard.py`
- **Τι θα γίνει:**
  - Αντικατάστησε το sum(monthly_rent) και τον δεύτερο tenant υπολογισμό με κοινή προβολή χρεώσεων. Διαχώρισε πραγματικές εισπράξεις, ιστορική κάλυψη, ληξιπρόθεσμα και pending. Έλεγξε μεταβολή ποσού και dashboard ίσο με καρτέλα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_dashboard.py`.

### - [ ] Βήμα 66: Λεξικά πληρωμών και αναφορών `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Παράλληλη μετάφραση`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Ίδια κλειδιά για οδηγίες, copy, QR, κατάσταση επαλήθευσης, εκτυπώσεις, dashboards και import/export. Καθάρισε λεκτικά παλιών ενιαίων οδηγιών κατά τη μετάβαση και έλεγξε ίδια placeholders.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_foundation.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 67: Λογαριασμοί είσπραξης και εγγύηση `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Alembic με FK και ιστορικό`
- **Αρχεία:** `app/db/models/rent.py`, `alembic/versions/0014_rent_settlement.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Πρόσθεσε ιστορικό πραγματικών κινήσεων εγγύησης και προφίλ πληρωμής ανά scope/δικαιούχο για εγκεκριμένο προορισμό, μέθοδο και στατικό QR. Σύνδεσε υπάρχοντα IBAN χωρίς διπλή ανοικτή αποθήκευση, αποκλειστικά FK και μοναδική εφαρμογή συμψηφισμού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

### - [ ] Βήμα 68: Αποθήκευση στοιχείων εκκαθάρισης `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Δομές και query scope`
- **Αρχεία:** `app/domain/rent.py`, `app/repositories/rent_interfaces.py`, `app/repositories/rent_repo.py`
- **Τι θα γίνει:**
  - Records και μέθοδοι για κινήσεις εγγύησης, επιτρεπόμενα προφίλ πληρωμής, ανάγνωση επιβεβαιωμένου υπολοίπου και σύνδεση του offset με μοναδικό στόχο σε κοινή συναλλαγή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_repo.py tests/test_db_agnostic_and_alembic.py`.

### - [ ] Βήμα 69: Οδηγίες ανά δικαιούχο `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Έλεγχος προορισμού και scope`
- **Αρχεία:** `app/services/payment_instructions.py`, `app/presenters/portal_tenant.py`, `tests/test_presenters_portal_and_oil.py`
- **Τι θα γίνει:**
  - Κατάργησε προτεραιότητα IBAN κτηρίου στο ενοίκιο. Ανά domain, νόμισμα, δικαιούχο και αναφορά επίλεξε εγκεκριμένο λογαριασμό με υπάρχον FieldCryptoService. Έλεγξε πολλούς δικαιούχους, RF, απουσία ή ασάφεια προορισμού, ορατότητα πληρωτή και 404. Αντικατάστησε και το κριτήριο προηγούμενου μήνα με προθεσμία συν χάρη.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_portal_and_oil.py`.

### - [ ] Βήμα 70: Προφίλ λογαριασμού και IRIS `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Προστασία στοιχείων πληρωμής`
- **Αρχεία:** `app/routers/rent.py`, `app/frontend/js/views/_payment_profiles.js`, `tests/test_rent_api.py`
- **Τι θα γίνει:**
  - GET/PUT /payment-profiles/{target_uuid} για εξουσιοδοτημένο στόχο και πρώτη αποθήκευση μέσω PUT. Σύνδεσε JS αίτημα και native form για δικαιούχο, επαληθευμένα στοιχεία και επίσημο στατικό IRIS QR όπου επιλέξιμο. Απαίτησε έλεγχο συσχέτισης, audit και απόρριψη ξένων/ανεπαρκών στοιχείων.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_api.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 71: Τοπικό QR μεταφοράς `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: QR ECC-M και διαλειτουργικότητα`
- **Αρχεία:** `app/services/_qr_svg.py`, `app/services/payment_instructions.py`, `tests/test_payment_qr.py`
- **Τι θα γίνει:**
  - Υποστήριξε ECC-M κατά EPC069-12 για επιλέξιμο SCT, όρια μεγέθους, νόμισμα, ποσό και αναφορά. Διατήρησε TOTP ECC-L. Έλεγξε ανεξάρτητη αποκωδικοποίηση με γνωστά διανύσματα και σάρωση εκτός συναλλαγής. Απενεργοποίησε μη υποστηριζόμενα πρωτόκολλα. Ποτέ παραγωγή IRIS από IBAN. Έλεγξε ότι ανέπαφο παραμένει το επίσημο στατικό QR παρόχου.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payment_qr.py`.

### - [ ] Βήμα 72: Portal και γρήγορη αντιγραφή `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Διακριτές οδηγίες ανά οφειλή`
- **Αρχεία:** `app/frontend/js/portals/tenant_portal.js`, `app/frontend/js/portals/_tenant_portal_renderers.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Αντικατάστησε την ενιαία κάρτα με χωριστές οδηγίες για κοινόχρηστα, ενοίκιο, πετρέλαιο, αποθεματικό, εγγύηση και λογαριασμούς. Αντιγραφή πεδίων ή όλων ανά οδηγία, καθαρό ποσό/IBAN, RF, fallback επιλογής κειμένου και επαληθευμένο QR με αναγνώσιμο προορισμό.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 73: Δήλωση πληρωμής από ένοικο `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συγχρονισμός ποσού και QR`
- **Αρχεία:** `app/routers/ui.py`, `app/frontend/js/portals/tenant_portal.js`, `tests/test_ui_api.py`
- **Τι θα γίνει:**
  - Σύνδεσε στο portal την ασφαλή ανανέωση οδηγιών ανά ποσό για μεταβλητό QR και POST /ui/payments/quick μόνο σε επιτρεπόμενα ίδια μερίδια. Στατικό QR αμετάβλητο. Έλεγξε pending_review, read-only magic link, καμία εγγραφή από αντιγραφή ή σάρωση, αλλαγή περιόδου και αποδείξεις ανά πληρωμή.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_ui_api.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 74: Σύνδεση προφίλ και οδηγιών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Κοινές ενέργειες προβολών`
- **Αρχεία:** `app/frontend/js/views/_lease_rent_tab.js`, `app/frontend/js/views/_unit_drawer_sections.js`, `app/frontend/js/views/_payment_profiles.js`
- **Τι θα γίνει:**
  - Σύνδεσε την επεξεργασία προφίλ από Μισθώσεις και Μονάδες βάσει capabilities. Χρησιμοποίησε το ίδιο component οδηγιών όπου επιτρέπεται. Άλλαξε ποσό με επανέλεγχο προορισμού και εμφάνισε απενεργοποίηση με αιτία.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 75: Responsive και προσβασιμότητα `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: CSS και έλεγχος διάταξης`
- **Αρχεία:** `app/frontend/css/workspace.css`, `app/frontend/css/portal.css`, `tests/test_frontend_foundation.py`
- **Τι θα γίνει:**
  - CSS tokens, rem και logical properties. KPI, progress, table-to-card κάτω από 768px, QR χωρίς παραμόρφωση, μακριές αναφορές και focus. Έλεγχος 360/767/1024px, EL/EN και κλιμάκωση 150%.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_foundation.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 76: Εκκαθάριση εγγύησης `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Τόκος και κατανομή κρατήσεων`
- **Αρχεία:** `app/engines/escrow_deposit_engine.py`, `tests/test_inventory_and_escrow_engines.py`
- **Τι θα γίνει:**
  - §8. Υπολόγισε από πραγματική καταβολή, επιτρεπτό τόκο, απαιτήσεις ανά κύκλο και επιτρεπόμενες παρακρατήσεις. Δοκίμασε 600−200−50=350, υπέρβαση εγγύησης, απαγόρευση συμψηφισμού και μικρές νομισματικές μονάδες.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_inventory_and_escrow_engines.py`.

### - [ ] Βήμα 77: Οριστική λήξη και συμψηφισμός `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Ατομική αλλαγή κατάστασης`
- **Αρχεία:** `app/services/rent_settlement_service.py`, `app/services/_lease_helpers.py`, `tests/test_rent_settlement.py`
- **Τι θα γίνει:**
  - Προεπισκόπηση χωρίς μεταβολές και επανέλεγχος στην επιβεβαίωση. Κλείσε κάλυψη, δημιούργησε τελική διόρθωση, deposit_offset και κίνηση εγγύησης στην ίδια συναλλαγή. Διατήρησε ανάκληση magic links, audit και ανοιχτές απαιτήσεις. Έλεγξε retry και rollback.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_settlement.py`.

### - [ ] Βήμα 78: Dialog οικονομικής εκκαθάρισης `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: API και φόρμα λήξης`
- **Αρχεία:** `app/routers/leases.py`, `app/frontend/js/views/_lease_modals.js`, `tests/test_buildings_and_leases_api.py`
- **Τι θα γίνει:**
  - Σύνδεσε POST /leases/{uuid}/settlement/preview, καταχώρηση πραγματικής εγγύησης και υπάρχον /terminate με επιβεβαίωση preview. Δείξε κρατήσεις ανά στόχο, επιστροφή ή υπόλοιπο. Έλεγξε ακύρωση, αλλαγή δεδομένων και δικαιώματα.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 79: Πηγή επίσημης απόδειξης `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Απομόνωση και ακεραιότητα ποσών`
- **Αρχεία:** `app/routers/_data_io_pdf.py`, `app/routers/data_io.py`, `tests/test_data_io_api.py`
- **Τι θα γίνει:**
  - Στις υπάρχουσες διαδρομές απόδειξης πληρωμής και μίσθωσης απαίτησε verified, έλεγξε μίσθωση και πληρωτή ανά allocation, χωρίς client overrides rent_paid_amount/previous_rent_paid. Έλεγξε δύο μισθώσεις ίδιας μονάδας, pending, settlement, 404 και επανεκτύπωση. Οι υπάρχοντες σύνδεσμοι PDF πρέπει να στέλνουν μόνο UUID/περίοδο και επιλογές εμφάνισης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_data_io_api.py`.

### - [ ] Βήμα 80: Απόδειξη πολλών περιόδων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σύνθεση PDF ανά κατανομή`
- **Αρχεία:** `app/pdf_generator.py`, `app/_pdf_blocks.py`, `tests/test_pdf_generator.py`
- **Τι θα γίνει:**
  - ReceiptDocumentData με στιγμιότυπο ανά κατανομή και προηγούμενες verified δόσεις του στόχου κατά την έκδοση. Χρησιμοποίησε resolve_rent_installment_label ανά γραμμή. Διατήρησε ιστορική έκδοση, ακρίβεια νομίσματος και χωριστό notice χωρίς αποκάλυψη άλλου silo.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_pdf_generator.py`.

### - [ ] Βήμα 81: Πρότυπα και placeholders `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Κατάλογος πεδίων και preview`
- **Αρχεία:** `app/_pdf_i18n.py`, `app/services/_template_preview.py`, `tests/test_template_service.py`
- **Τι θα γίνει:**
  - Δήλωσε τα εννέα placeholders της §8 και ανάλυση κατανομών, αντιστοίχιση EL/EN και δείγματα με 0/2/3 δεκαδικά. Διατήρησε χωριστά receipt/notice, τοπικά assets και οδηγίες πληρωμής μόνο σε εξουσιοδοτημένη ειδοποίηση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_template_service.py`.

### - [ ] Βήμα 82: Αναφορές και καρτέλα ταμείου `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Δύο χρονικές βάσεις`
- **Αρχεία:** `app/presenters/reports_presenter.py`, `app/frontend/js/views/reports.js`, `tests/test_presenters_payments_and_reports.py`
- **Τι θα γίνει:**
  - Διάκρινε δεδουλευμένα ανά κύκλο από εισπράξεις ανά payment_date, πληρωμές δικαιούχων, πιστωτικά και τακτοποιήσεις. Εμφάνισε ανά νόμισμα, φίλτρο περιόδου και δικαιώματα. Δεκέμβριος για χρέωση Οκτωβρίου και μηδενική είσπραξη από ιστορικό.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_payments_and_reports.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 83: Σχήμα ανταλλαγής Excel `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Κανονικοποίηση δεδομένων`
- **Αρχεία:** `app/importer/schema.py`, `app/importer/canonical_adapter.py`, `tests/test_importer_readers.py`
- **Τι θα γίνει:**
  - Δήλωσε όρους, επιμερισμούς, χρεώσεις, κατανομές, τακτοποιήσεις και κινήσεις εγγύησης με UUID, περίοδο, ισχύ, ακρίβεια και νόμισμα. Απόρριψε ασαφείς στόχους. Εξαίρεσε Helper, Sheet1/Sheet2 και στοιχεία τραπεζικών προφίλ.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_importer_readers.py`.

### - [ ] Βήμα 84: Εξαγωγή ανά δικαίωμα `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Οργάνωση workbook`
- **Αρχεία:** `app/exporter/_scope.py`, `app/exporter/excel_exporter.py`, `app/exporter/_worksheet_writer.py`
- **Τι θα γίνει:**
  - Εξήγαγε μόνο ορατές εγγραφές, με κοινά IDs και τοπικούς τίτλους φύλλων, αντιστοίχιση κατανομών και αριθμητική μορφή ανά νόμισμα. Έλεγξε ότι κανένα building-only export δεν περιέχει rent. Δοκίμασε ποσά KWD χωρίς αποκοπή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_excel_exporter.py`.

### - [ ] Βήμα 85: Εισαγωγή και έλεγχος round-trip `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συναλλαγή με εξαρτήσεις`
- **Αρχεία:** `app/importer/_service_ledger_upserts.py`, `app/importer/service.py`, `tests/test_roundtrip_import_export.py`
- **Τι θα γίνει:**
  - Φόρτωσε με σειρά εξαρτήσεων μέσω των ίδιων κανόνων επιβεβαίωσης και ορατότητας. Έλεγξε export → import σε κενή βάση, επανάληψη, μη έγκυρο UUID και rollback χωρίς διπλή παραγωγή ή πλασματική είσπραξη.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_roundtrip_import_export.py`.

### - [ ] Βήμα 86: Επιλογές ανταλλαγής και φίλτρα `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συγχρονισμός επιλογών UI`
- **Αρχεία:** `app/routers/data_io.py`, `app/frontend/js/views/import_export.js`, `app/frontend/js/views/_import_export_renderers.js`
- **Τι θα γίνει:**
  - Συγχρόνισε τις διαθέσιμες ενότητες import/export με τα payloads, τις επιλογές ανά silo, την επιλογή όλων, τα σφάλματα προεπισκόπησης και τα μεταφρασμένα ονόματα φύλλων.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_data_io_api.py tests/test_excel_exporter.py` και έλεγχος UI σε EL/EN.

### - [ ] Βήμα 87: Ολοκληρωμένη δοκιμή δύο οργανισμών `[Δυσκολία: High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Πολλαπλές ροές με ελεγχόμενο χρόνο`
- **Αρχεία:** `tests/test_rent_workflow.py`, `tests/test_rent_scheduler.py`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - §9. Με ελεγχόμενο ρολόι και τοπικά δείγματα εκτέλεσε αυτοεγγραφή → ακίνητο → μίσθωση → backfill → δόση → επανεκκίνηση → έγκριση δείκτη → PDF → εκκαθάριση. Δοκίμασε δεύτερο συνθετικό pack, αλλαγή ρόλου, παραλληλία trigger και απομόνωση portal χωρίς live δίκτυο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_workflow.py tests/test_rent_scheduler.py tests/test_frontend_shells_contract.py`.

### - [ ] Βήμα 88: Τελική επαλήθευση και χάρτης `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Έλεγχος ολοκλήρωσης`
- **Αρχεία:** `ARCHITECTURE.md`, `docs/RENT_MANAGEMENT.md`
- **Τι θα γίνει:**
  - Σύγκρινε το υλοποιημένο API, ORM, migrations, περιοδικές εργασίες και UI με τις §§1–9. Κράτησε μόνο υλοποιημένα στοιχεία στον χάρτη. Επαλήθευσε καθαρή εγκατάσταση, responsive EL/EN, timezone Windows/RPi4 και offline ανάκτηση. Κατέγραψε ανεπιβεβαίωτες δοκιμές συσκευών ρητά. Μόνο εδώ πλήρης suite.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`.

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο).
- **Επόμενο βήμα:** Βήμα 1 (`app/countries/rental_policy.py`, `app/countries/registry.py`, `tests/test_country_registry.py`, `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)]` — ορισμός και έλεγχος του σχήματος RentalPolicy σύμφωνα με την §2 του `docs/RENT_MANAGEMENT.md`).
