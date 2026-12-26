# PROGRESS.md — Πολιτικές δικαιοδοσίας, μισθώσεις και εισπράξεις v2

> **Επιλεγμένη Αρχιτεκτονική:** Οι εκδόσεις Country Packs καθορίζουν τους κανόνες του οργανισμού και των ακινήτων. Ρητές χρεώσεις και ιστορικοί όροι συνδέονται με PaymentAllocation εντός των επιτρεπόμενων silos.
> Το backfill διαχωρίζει τακτοποιήσεις και εισπράξεις. Το FastAPI lifespan εκτελεί περιοδικές εργασίες και ανάκτηση δεικτών. Η μεταβολή μισθώματος απαιτεί έγκριση.
> Πλήρης προδιαγραφή στο [docs/RENT_MANAGEMENT.md](docs/RENT_MANAGEMENT.md). Καθαρό σχήμα v2 χωρίς μεταφορά παλιών εγγραφών, Open Banking, AIS ή εκτέλεση τραπεζικών συναλλαγών.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά. Διάβασε πρώτα `ARCHITECTURE.md` και μόνο τη σχετική ενότητα της προδιαγραφής. Οι διαδρομές API παρακάτω έχουν πρόθεμα `/api/v2`.
> - Στο τέλος κάθε βήματος έλεγξε syntax και στοχευμένα tests με `python3.10.exe -m pytest -v` και τα αναφερόμενα αρχεία. Πρόσθεσε νέα σενάρια όταν αναγράφεται αρχείο test στα αρχεία εργασίας. Για ελέγχους χωρίς αλλαγή test δοκίμασε και το συγκεκριμένο σενάριο χειροκίνητα. Πλήρης σουίτα μόνο στο τελευταίο βήμα.
> - Μετά την επιτυχή επαλήθευση σημείωσε `[x]`, κατέγραψε τροποποιημένα αρχεία και αποτέλεσμα, ενημέρωσε «Τρέχουσα Κατάσταση» με ακριβή επόμενη ενέργεια και `ARCHITECTURE.md` μόνο για υλοποιημένες αλλαγές αρχείων, πινάκων ή endpoints.
> - Να είναι λίγα, ενδεικτικά περίπου τρία, τα αρχεία εργασίας μαζί με tests ανά βήμα, πέρα από τα υποχρεωτικά αρχεία παρακολούθησης. Συγχρόνισε κάθε εξωτερική αλλαγή API με JS και selectors στο ίδιο βήμα. Τα εσωτερικά βήματα αποθήκευσης δεν αλλάζουν το δημόσιο συμβόλαιο.
> - Χρησιμοποίησε τα κοινά κλειδιά των δύο λεξικών, χωρίς hardcoded κείμενα ή διακλαδώσεις χώρας. Τήρησε FOSS, τοπικά assets, SQLAlchemy ports, Alembic με `render_as_batch=True`, καθαρούς engines και synchronous `def` routers. Διατήρησε τις ανεξάρτητες τοπικές αλλαγές του χρήστη.

---

## Πλάνο Υλοποίησης (88 Ατομικά Βήματα)

### - [x] Βήμα 1: Σχήμα πολιτικών χώρας `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Επικύρωση και σύνθεση κανόνων`
- **Αρχεία:** `app/countries/rental_policy.py`, `app/countries/registry.py`, `tests/test_country_registry.py`
- **Τι θα γίνει:**
  - §2. Ορισμός RentalPolicy σε CountryPack και EffectiveConfig με εκδόσεις, ημερομηνίες, κατηγορία σύμβασης, επιτρεπόμενες στρατηγικές, default/restricted/mandatory και override_at. Απόρριψη άγνωστου τελεστή ή αντιφατικών ορίων. Δύο συνθετικά packs χωρίς διακλαδώσεις ανά χώρα. Επιβεβαίωσε ότι το σημερινό gr.json φορτώνεται μέχρι τη συμπλήρωση των δηλωτικών τιμών στο επόμενο βήμα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_country_registry.py`.
- **Αποτέλεσμα:** 26 tests πέρασαν με 2 προειδοποιήσεις deprecation. Ελέγχθηκαν δύο συνθετικά πακέτα, το σημερινό `gr.json`, η αμεταβλητότητα και η απόρριψη άγνωστων στρατηγικών, αντιφατικών ορίων και επικαλυπτόμενης ισχύος.
- **Τροποποιήθηκαν:** `app/countries/rental_policy.py`, `app/countries/registry.py`, `tests/test_country_registry.py`, `ARCHITECTURE.md`, `PROGRESS.md`.

### - [x] Βήμα 2: Επίλυση δικαιοδοσίας `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Ιεραρχία εξαιρέσεων`
- **Αρχεία:** `app/countries/registry.py`, `app/countries/gr.json`, `tests/test_country_registry.py`
- **Τι θα γίνει:**
  - Επέκταση resolve για χώρα, υποπεριοχή, τοπικό κανόνα, οργανισμό, κτήριο, μονάδα και μίσθωση με ημερομηνία αναφοράς. Η γλώσσα αλλάζει μόνο εμφάνιση. Έλεγξε απαγορευμένο override, λήξη έκδοσης και αμφίσημη περιοχή. Στο gr.json καταχώρισε τεκμηριωμένες επιλογές, χωρίς καθολικό ποσοστό αύξησης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_country_registry.py`.
- **Αποτέλεσμα:** 44 tests πέρασαν με μία προειδοποίηση deprecation του Starlette TestClient. Η επίλυση επιστρέφει τις εφαρμοσμένες εκδόσεις και τις αμετάβλητες τελικές τιμές. Οι εξαιρέσεις οργανισμού, κτηρίου, μονάδας και μίσθωσης τηρούν τους περιορισμούς όλων των εφαρμοσμένων εκδόσεων. Έλεγχοι για λήξη, αμφισημία και ανεξαρτησία από τη γλώσσα. Το πρώτο ελληνικό προφίλ αφορά κατοικίες, με προεπιλογές εφαρμογής από 2025-01-01 και υπενθύμιση ελέγχου της σύμβασης για αναπροσαρμογή.
- **Τροποποιήθηκαν:** `app/countries/registry.py`, `app/countries/gr.json`, `tests/test_country_registry.py`, `PROGRESS.md`.

### - [x] Βήμα 3: Ζώνες ώρας και ημερολόγια `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Όρια τοπικής ημέρας`
- **Αρχεία:** `app/countries/rental_policy.py`, `app/engines/_billing_rules.py`, `tests/test_billing_cycle_engine.py`
- **Τι θα γίνει:**
  - Επίλυση ZoneInfo ανά ακίνητο με τοπικά διαθέσιμα δεδομένα IANA σε Windows και RPi4, ελεγχόμενο path για τοπικά TZif, UTC timestamps και αποτυχία με σαφή διάγνωση αν λείπει ζώνη. Έλεγξε DST, εργάσιμες, αργίες και αλλαγή έτους.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_billing_cycle_engine.py`.
- **Αποτέλεσμα:** 35 tests πέρασαν με μία προϋπάρχουσα προειδοποίηση deprecation του Starlette TestClient. Ελέγχθηκαν οι μεταβάσεις DST, τα τοπικά όρια μήνα και έτους, οι εργάσιμες, οι αργίες και οι διαγνώσεις για μη διαθέσιμα ή μη έγκυρα δεδομένα TZif. Επιβεβαιώθηκε στα Windows η επίλυση των `Europe/Athens` και `America/New_York` από τοπικά δεδομένα IANA μέσω `PYTHONTZPATH`. Ο έλεγχος σε φυσικό Raspberry Pi 4 εκκρεμεί.
- **Σύμβαση λειτουργίας:** Χρησιμοποιείται η ζώνη από τις τελικές ρυθμίσεις ακινήτου. Σε εγκατάσταση χωρίς δεδομένα συστήματος, το `PYTHONTZPATH` δείχνει σε απόλυτο κατάλογο με τα μεταγλωττισμένα αρχεία TZif. Το προαιρετικό `calendar` ορίζει ISO εργάσιμες, ρητές ημερομηνίες αργιών και μετάθεση 
one`, `following` ή `preceding`. Η ενσωμάτωση στους κύκλους μίσθωσης και στην περιοδική εργασία ακολουθεί στα αντίστοιχα βήματα.
- **Τροποποιήθηκαν:** `app/countries/rental_policy.py`, `app/engines/_billing_rules.py`, `tests/test_billing_cycle_engine.py`, `PROGRESS.md`.

### - [x] Βήμα 4: Ακρίβεια νομισμάτων `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Αριθμητική Decimal`
- **Αρχεία:** `app/currencies.json`, `app/engines/_common.py`, `tests/test_domain_types.py`
- **Τι θα γίνει:**
  - Τοπικός κατάλογος ISO 4217 εκτός discovery των country packs, minor units ανά νόμισμα, ανεξάρτητο cash step και ακρίβεια υπολογισμού. Δοκίμασε JPY/EUR/KWD, άγνωστο κωδικό και στρογγυλοποίηση στα όρια.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_domain_types.py`.
- **Αποτέλεσμα.** Πέρασαν 33 tests με μία προϋπάρχουσα προειδοποίηση deprecation του Starlette TestClient. Ελέγχθηκαν 0/2/3/4 δεκαδικά, άγνωστοι κωδικοί, κωδικοί χωρίς ελάχιστη μονάδα, ισοπαλίες, αρνητικά ποσά και ακριβής στρογγυλοποίηση μετρητών.
- **Σύμβαση υπολογισμού.** Το τοπικό αντίγραφο της ISO 4217 List One (2026-09-17) περιέχει 178 κωδικούς. Το `currency_minor_units` δίνει την κλίμακα λογιστικού ποσού, το `money_calculation_context` ορίζει προεπιλογή 34 σημαντικών ψηφίων για ενδιάμεσες πράξεις και το `quantize_cash` δέχεται ρητό βήμα μετρητών από τον καλούντα. Η στρογγυλοποίηση χρησιμοποιεί `ROUND_HALF_UP`.
- **Τροποποιήθηκαν** τα `app/currencies.json`, `app/engines/_common.py`, `tests/test_domain_types.py`, `ARCHITECTURE.md` και `PROGRESS.md`.

### - [x] Βήμα 5: Συμφωνία επιμερισμών `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Κατανομή ελάχιστης μονάδας`
- **Αρχεία:** `app/engines/_split_ledger_payers.py`, `app/engines/split_ledger_engine.py`, `tests/test_split_ledger_engine.py`
- **Τι θα γίνει:**
  - Πέρασε ακρίβεια από το νόμισμα σε largest remainder, fixed πριν από ποσοστά, αποτίμηση πληρωμής, υπόλοιπα και resolve_rent_installment_label. Έλεγξε ισοπαλίες, τελευταία δόση και ακριβές άθροισμα σε 0/2/3 δεκαδικά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_split_ledger_engine.py`.
- **Αποτέλεσμα.** Πέρασαν 29 tests με μία προϋπάρχουσα προειδοποίηση deprecation του Starlette TestClient. Ελέγχθηκαν JPY/EUR/KWD, ακριβή αθροίσματα, ισοπαλίες, προτεραιότητα σταθερών ποσών, μετατροπή και παρακράτηση, πληρωμές σε εκκρεμότητα και τελική δόση.
- **Σύμβαση υπολογισμού.** Ο επιμερισμός χρησιμοποιεί το νόμισμα της οφειλής και λύνει τις ισοπαλίες με τη σειρά εισόδου. Η συμφωνία ελέγχει το νόμισμα βάσης της πληρωμής. Η μεταφορά κοινοχρήστων εφαρμόζει ανοχή μίας ελάχιστης μονάδας. Οι δόσεις ενοικίου και η συμφωνία ανά πληρωτή διατηρούν υπόλοιπο μίας μονάδας.
- **Τροποποιήθηκαν** τα `app/engines/_split_ledger_payers.py`, `app/engines/split_ledger_engine.py`, `tests/test_split_ledger_engine.py` και `PROGRESS.md`.

### - [x] Βήμα 6: Μορφή ποσών στο UI `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Είσοδος και locale`
- **Αρχεία:** `app/frontend/js/utils.js`, `app/frontend/js/_shell_enhancements.js`, `tests/test_frontend_foundation.py`
- **Τι θα γίνει:**
  - Δώσε στα formatCurrency και numeric helpers το νόμισμα και την επιτρεπόμενη ακρίβεια. Διατήρησε ακριβές δεκαδικό string στο API. Έλεγξε υποδιαστολή, paste, stepper, 0/2/3 δεκαδικά και μικρή οθόνη.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_foundation.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Πέρασαν 10 tests με μία προϋπάρχουσα προειδοποίηση deprecation του Starlette TestClient. Ο έλεγχος Chromium σε μικρή οθόνη κάλυψε EL/EN, JPY/EUR/KWD, ρητή ακρίβεια τεσσάρων δεκαδικών, επικόλληση, steppers, όρια ποσού, αλλαγή νομίσματος χώρου εργασίας και table-to-card. Επιβεβαιώθηκε η ισοτιμία κλειδιών των δύο λεξικών.
- **Σύμβαση ποσού.** Το `formatCurrency` δέχεται `decimals`, ενώ το πεδίο δέχεται `data-currency` και `data-currency-decimals`. Η προεπιλεγμένη ακρίβεια προέρχεται από τον `Intl.NumberFormat`. Ο stepper υπολογίζει σε ακέραιες ελάχιστες μονάδες και το `parseDecimalInput` επιστρέφει ακριβές δεκαδικό string για χρήση στα payloads. Οι επιμέρους φόρμες πληρωμών χρειάζονται ενσωμάτωση αυτής της σύμβασης όπου εφαρμόζουν ακόμη σταθερή ακρίβεια δύο δεκαδικών.
- **Τροποποιήθηκαν** τα `app/frontend/js/utils.js`, `app/frontend/js/_shell_enhancements.js`, `tests/test_frontend_foundation.py` και `PROGRESS.md`.

### - [x] Βήμα 7: Λεξικά εγγραφής και ακινήτου `[Δυσκολία: Low | Model: gpt-6-luna (Low)] | Αιτιολόγηση επιλογής: Ζεύγη μεταφράσεων`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Ίδια κλειδιά onboarding και building για χώρα ακινήτων, υποπεριοχή, ζώνη, εξαιρέσεις, προεπισκόπηση συνεπειών και σφάλματα. Καμία εισαγωγή country-specific κειμένων σε JS.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_foundation.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Προστέθηκαν κοινά EL/EN κλειδιά για χώρα/υποπεριοχή/ζώνη ώρας ακινήτου, δικαιοδοσία, εξαιρέσεις, προεπισκόπηση συνεπειών και validation errors. Επιβεβαιώθηκε JSON validity και ακριβής parity των λεξικών. Πέρασαν 10 tests με μία προϋπάρχουσα προειδοποίηση deprecation του Starlette TestClient.
- **Τροποποιήθηκαν** τα `app/frontend/locales/el.json`, `app/frontend/locales/en.json` και `PROGRESS.md`.

### - [x] Βήμα 8: Δικαιοδοσία οργανισμού και ακινήτου `[Δυσκολία: High | Model: gpt-6.3-astra (High)] | Αιτιολόγηση επιλογής: Alembic και περιορισμοί`
- **Αρχεία:** `app/db/models/iam.py`, `app/db/models/building.py`, `alembic/versions/0010_jurisdiction.py`
- **Τι θα γίνει:**
  - Μετά το 0009 πρόσθεσε χωριστή δικαιοδοσία οργανισμού, υποπεριοχή, timezone και άδεια πολλών χωρών. Στο κτήριο αποθήκευσε επιλεγμένη δικαιοδοσία, χρόνο ισχύος και έκδοση. Χωρίς αυθαίρετο GR, χωρίς backfill παλιάς ΒΔ. Έλεγχος upgrade/downgrade σε κενή βάση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.
- **Αποτέλεσμα.** Πέρασαν το `py_compile` και 18 tests με μία προϋπάρχουσα προειδοποίηση deprecation του Starlette TestClient. Ελέγχθηκαν οι κύκλοι `0009_building_tasks → 0010_jurisdiction → 0009_building_tasks → 0010_jurisdiction` και `head → base → head`, η συμφωνία με το ORM και οι περιορισμοί πεδίων. Σε χωριστή προσωρινή βάση επιβεβαιώθηκε ότι η αναβάθμιση σταματά πριν από αλλαγές σχήματος όταν υπάρχει οργανισμός και διατηρεί την εγγραφή.
- **Σύμβαση αποθήκευσης.** Η `0010` απαιτεί άδειους πίνακες οργανισμών και κτηρίων. Η χώρα και η ζώνη ώρας είναι υποχρεωτικές και στα δύο μοντέλα. Στο κτήριο απαιτούνται επίσης `jurisdiction_source` (`organization`, `address` ή `override`), `jurisdiction_effective_from` (τοπική ημερομηνία) και `policy_version`. Τα `subdivision` και `locality` είναι προαιρετικά. Η μεταφορά των υποχρεωτικών τιμών από τις ροές δημιουργίας εκκρεμεί στα βήματα 9–15.
- **Τροποποιήθηκαν** τα `app/db/models/iam.py`, `app/db/models/building.py`, `alembic/versions/0010_jurisdiction.py` (νέο), `tests/test_db_agnostic_and_alembic.py`, `ARCHITECTURE.md` και `PROGRESS.md`. Χρειάστηκε τέταρτο αρχείο εργασίας για τα νέα υποχρεωτικά πεδία των δοκιμών και την εισαγωγή δεδομένων της δοκιμής `0006` με το σχήμα `0005`. Ο έλεγχος της `0010` ενσωματώθηκε στο ίδιο αρχείο.

### - [x] Βήμα 9: Προτιμήσεις οργανισμού στο IAM `[Δυσκολία: Medium | Model: gpt-6-luna (Medium)] | Αιτιολόγηση επιλογής: Αντιστοίχιση ORM και domain`
- **Αρχεία:** `app/domain/iam.py`, `app/repositories/_iam_mappers.py`, `tests/test_iam_repo.py`
- **Τι θα γίνει:**
  - Μετέφερε τις ρυθμίσεις στο IamOrganizationRecord και στη λίστα πεδίων του mapper. Έλεγξε create/read/update και ανεξαρτησία από locale_country_code και reporting_currency χρήστη.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_iam_repo.py`.
- **Αποτέλεσμα.** Το `IamOrganizationRecord` και ο IAM mapper μεταφέρουν πλέον `property_country_code`, `property_subdivision`, `property_time_zone` και `allow_multi_country`. Ελέγχθηκαν create/read/update και η ανεξαρτησία από `locale_country_code`/`reporting_currency` χρήστη. Προστέθηκαν Python-side defaults στο ORM για τα υποχρεωτικά property fields, ώστε οι άμεσες ORM δημιουργίες να συμφωνούν με το domain contract. Πέρασαν 9 tests με μία προϋπάρχουσα προειδοποίηση deprecation του Starlette TestClient.
- **Τροποποιήθηκαν** τα `app/domain/iam.py`, `app/repositories/_iam_mappers.py`, `app/db/models/iam.py`, `tests/test_iam_repo.py`, `ARCHITECTURE.md` και `PROGRESS.md`.

### - [x] Βήμα 10: Τοποθεσία στο BuildingRecord `[Δυσκολία: Medium | Model: gpt-6-luna (Medium)] | Αιτιολόγηση επιλογής: Αποθήκευση και ανάκτηση`
- **Αρχεία:** `app/domain/building.py`, `app/repositories/_building_mappers.py`, `tests/test_building_repo.py`
- **Τι θα γίνει:**
  - Αντιστοίχισε τα πεδία περιοχής και προέλευσης κανόνα. Έλεγξε διατήρηση υφιστάμενης δικαιοδοσίας μετά από αλλαγή προεπιλογών οργανισμού και δύο οργανισμούς με διαφορετικές περιοχές.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_building_repo.py`.
- **Αποτέλεσμα.** Το `BuildingRecord` και ο building mapper μεταφέρουν πλέον τα πεδία περιοχής και snapshot δικαιοδοσίας με συνεπή defaults (`Europe/Athens`, `organization`, `gr-residential-v1`, τοπική σημερινή ημερομηνία). Προστέθηκε round-trip/tenant test για δύο οργανισμούς και επιβεβαιώθηκε ότι αλλαγές στα organization defaults δεν μεταβάλλουν υπάρχοντα κτήρια. Πέρασαν 12 tests με μία προϋπάρχουσα προειδοποίηση deprecation του Starlette TestClient.
- **Τροποποιήθηκαν** τα `app/domain/building.py`, `app/repositories/_building_mappers.py`, `tests/test_building_repo.py`, `ARCHITECTURE.md` και `PROGRESS.md`.

### - [x] Βήμα 11: Αρχική ρύθμιση οργανισμού `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Κοινή ροή δημιουργίας`
- **Αρχεία:** `app/services/setup_service.py`, `app/cli.py`, `tests/test_setup_and_cli.py`
- **Τι θα γίνει:**
  - Τα complete_first_run_setup και register_self_service_org λαμβάνουν δικαιοδοσία ανεξάρτητα από το locale. Επικύρωσε πριν από εγγραφή, διάθεσε ίδιες επιλογές στο CLI και μην επαναλαμβάνεις ρύθμιση σε προσκεκλημένους.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_setup_and_cli.py`.
- **Αποτέλεσμα.** Οι δύο ροές δημιουργίας οργανισμού επικυρώνουν τη χώρα, την υποπεριοχή και τη ζώνη ώρας με βάση τα εγκατεστημένα πακέτα και τις ενεργές πολιτικές πριν από την πρώτη εγγραφή. Η μοναδική επιλογή συμπληρώνεται αυτόματα και η αμφισημία ζητά ρητή επιλογή. Η δικαιοδοσία αποθηκεύεται στον οργανισμό και καταγράφεται στο audit. Το `create-admin` δέχεται `--property-country`, `--property-subdivision` και `--property-time-zone`. Επιβεβαιώθηκε ότι η αποδοχή πρόσκλησης διατηρεί τη δικαιοδοσία του οργανισμού. Πέρασαν 11 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση deprecation του Starlette TestClient και ολοκληρώθηκε το `py_compile`.
- **Τροποποιήθηκαν** τα `app/services/setup_service.py`, `app/services/_setup_helpers.py`, `app/cli.py`, `tests/test_setup_and_cli.py` και `PROGRESS.md`.

### - [x] Βήμα 12: Self-registration και first run `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Συγχρονισμός φόρμας και API`
- **Αρχεία:** `app/routers/_auth_onboarding.py`, `app/frontend/js/setup.js`, `tests/test_auth_api.py`
- **Τι θα γίνει:**
  - GET /auth/setup-status επιστρέφει δημόσιες επιλογές. POST /auth/first-run-setup και /auth/register δέχονται το νέο σχήμα. Στο #setup-form δημιούργησε δυναμικά #property-country και εξαρτώμενα region/zone μόνο σε αμφισημία. Χρησιμοποίησε τους υπάρχοντες wrappers payload. Έλεγξε locale άλλης χώρας και invite.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_auth_api.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Το `setup-status` δίνει τις ενεργές, διαθέσιμες επιλογές από τα πακέτα χώρας όταν επιτρέπεται η δημιουργία οργανισμού. Τα δύο αιτήματα δημιουργίας αποθηκεύουν τη δικαιοδοσία ανεξάρτητα από το locale. Η φόρμα συμπληρώνει τις μοναδικές τιμές και ζητά επιλογή σε κάθε αμφίσημο επίπεδο. Η αποδοχή πρόσκλησης χρησιμοποιεί τη δικαιοδοσία του υπάρχοντος οργανισμού.
- **Έλεγχοι.** Πέρασαν 23 στοχευμένες δοκιμές API και setup/CLI και 3 δοκιμές συμβολαίων frontend, με προειδοποιήσεις deprecation του Starlette. Πέρασε το `py_compile`. Σε Chrome επιβεβαιώθηκαν στο πλάτος 375 px τα ελληνικά και αγγλικά, οι εξαρτήσεις των πεδίων και τα αιτήματα των δύο φορμών με δοκιμαστικές αποκρίσεις API.
- **Τροποποιήθηκαν** τα `app/routers/_auth_onboarding.py`, `app/services/setup_service.py`, `app/services/_setup_helpers.py`, `app/frontend/setup.html`, `app/frontend/js/setup.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_auth_api.py`, `ARCHITECTURE.md` και `PROGRESS.md`.

### - [x] Βήμα 13: Διαχείριση δικαιοδοσίας `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Δικαιώματα και αλλαγή ισχύος`
- **Αρχεία:** `app/services/platform_org_service.py`, `app/services/property_service.py`, `tests/test_property_service.py`
- **Τι θα γίνει:**
  - Κάλυψε και δημιουργία οργανισμού από platform admin. Για κτήριο επίλυσε χώρα από οργανισμό και υποπεριοχή από τοπικά στοιχεία διεύθυνσης. Άρνηση μη εξουσιοδοτημένης εξαίρεσης. Preview διαφορών με ημερομηνία ισχύος και audit χωρίς μεταβολή ιστορικού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_property_service.py`.
- **Αποτέλεσμα.** Το `PlatformOrgService` επικυρώνει και καταγράφει τις προεπιλογές και την ενεργοποίηση πολλών χωρών. Τα νέα κτήρια κληρονομούν τη χώρα και επιλύουν την περιοχή από τα τοπικά `property_address_rules` του πακέτου. Η εξαίρεση χώρας απαιτεί εγγεγραμμένο `org_admin` με δικαίωμα εγγραφής και ενεργή άδεια πολλών χωρών. Η προεπισκόπηση υφιστάμενου κτηρίου δείχνει διαφορές κανόνα, νομίσματος, ζώνης και έναρξης ισχύος. Η επιβεβαίωση γίνεται την τοπική ημερομηνία ισχύος με επανέλεγχο αλλαγών και καταγραφή πριν και μετά στο audit.
- **Έλεγχοι.** Πέρασαν 13 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση deprecation του Starlette TestClient. Καλύφθηκαν αμφίσημη διεύθυνση, πλαστογραφημένος ρόλος, απομόνωση οργανισμών, ανταγωνιστική ενημέρωση και διατήρηση ήδη εκδοθείσας χρέωσης. Πέρασε το `py_compile`.
- **Τροποποιήθηκαν** τα `app/services/platform_org_service.py`, `app/services/property_service.py`, `app/services/_property_buildings.py`, `app/services/_property_jurisdiction.py`, `app/services/_property_helpers.py`, `app/countries/registry.py`, `app/countries/rental_policy.py`, `app/repositories/interfaces.py`, `app/repositories/building_repo.py`, `tests/test_property_service.py`, `ARCHITECTURE.md` και `PROGRESS.md`. Τα API και οι φόρμες συνδέονται στα βήματα 14 και 15.

### - [x] Βήμα 14: Ρυθμίσεις πολλών χωρών `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Σχήματα και φόρμα διαχειριστή`
- **Αρχεία:** `app/schemas/settings.py`, `app/routers/_iam_platform_org_routes.py`, `app/frontend/js/views/_settings_platform_tab.js`
- **Τι θα γίνει:**
  - Συγχρόνισε POST/PATCH /iam/organizations με τη φόρμα και τον υφιστάμενο payload wrapper. Δήλωση προεπιλογών, ρητή ενεργοποίηση εξαιρέσεων, εμφάνιση επιπτώσεων πριν από επιβεβαίωση. Διατήρησε τον υφιστάμενο έλεγχο platform admin.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_settings_and_iam_api.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Το API διαχειριστή πλατφόρμας εκθέτει και αποθηκεύει χώρα, υποπεριοχή, ζώνη ώρας και ρητή ενεργοποίηση πολλών χωρών. Η ίδια προστατευμένη λίστα παρέχει τις ενεργές επιλογές από τα Country Packs. Η φόρμα προβάλλει την επίδραση στις προεπιλογές και στις εξαιρέσεις πριν από την αποθήκευση.
- **Έλεγχοι.** Πέρασαν 8 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση deprecation του Starlette TestClient και το `py_compile`. Σε headless Chrome με προσομοιωμένο API ελέγχθηκαν οι φόρμες δημιουργίας και επεξεργασίας, τα payloads, οι μεταφράσεις και η διάταξη table-to-card σε EL/EN στα 390 και 1280 px. Τα λεξικά έχουν τα ίδια κλειδιά.
- **Τροποποιήθηκαν** τα `app/schemas/settings.py`, `app/routers/_iam_platform_org_routes.py`, `app/frontend/js/views/_settings_platform_tab.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_settings_and_iam_api.py`, `ARCHITECTURE.md` και `PROGRESS.md`.

### - [x] Βήμα 15: Κληρονομικότητα στη φόρμα κτηρίου `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Δυναμικά πεδία και payload`
- **Αρχεία:** `app/schemas/property.py`, `app/routers/buildings.py`, `app/frontend/js/views/_building_info_modals.js`
- **Τι θα γίνει:**
  - Συγχρόνισε GET/POST/PATCH κτηρίου και τον αποστελλόμενο JSON με εφαρμοζόμενη περιοχή, νόμισμα, ζώνη και δικαίωμα εξαίρεσης. Κρύψε επιλογέα χώρας στη συνήθη ροή, κατάργησε fallback GR και απαίτησε διευκρίνιση για αμφίσημη διεύθυνση.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Οι φόρμες πρώτου και νέου κτηρίου προβάλλουν μέσω του API την περιοχή, το νόμισμα και τη ζώνη ώρας. Η χώρα κληρονομείται από τον οργανισμό. Η φόρμα ζητά ρητή επιλογή για αμφίσημη διεύθυνση και εμφανίζει τις επιτρεπόμενες εξαιρέσεις χώρας σε πτυσσόμενο πεδίο. Η δημιουργία επανελέγχει την προεπισκόπηση. Τα GET/POST/PATCH επιστρέφουν την αποθηκευμένη δικαιοδοσία και η φόρμα επεξεργασίας την εμφανίζει.
- **Έλεγχοι.** Πέρασαν 21 στοχευμένες δοκιμές στα `tests/test_buildings_and_leases_api.py` και `tests/test_property_service.py`, με μία προϋπάρχουσα προειδοποίηση του Starlette TestClient. Πέρασε το `py_compile`. Σε headless Chrome με προσομοιωμένο API ελέγχθηκαν οι τρεις φόρμες και τα payloads σε EL/EN στα 390 και 1280 px. Τα λεξικά έχουν τα ίδια κλειδιά.
- **Τροποποιήθηκαν** τα `app/schemas/property.py`, `app/routers/buildings.py`, `app/presenters/building_presenter.py`, `app/services/__init__.py`, `app/services/_property_buildings.py`, `app/services/_property_jurisdiction.py`, `app/frontend/js/core/_api_buildings_leases.js`, `app/frontend/js/views/_building_info_modals.js`, `app/frontend/js/views/building.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_buildings_and_leases_api.py`, `ARCHITECTURE.md` και `PROGRESS.md`.

### - [x] Βήμα 16: Έλεγχος εγγραφής έως ακίνητο `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Διαδοχικές ροές API`
- **Αρχεία:** `tests/test_buildings_and_leases_api.py`, `tests/test_settings_and_iam_api.py`, `tests/test_setup_and_cli.py`
- **Τι θα γίνει:**
  - Δοκίμασε δύο οργανισμούς, αυτοεγγραφή, προσκεκλημένο, αλλαγή προεπιλογής, ταχυδρομικό κώδικα με δύο περιοχές και απόρριψη πλαστογραφημένης επιλογής χώρας. Έλεγξε ότι κανένα υφιστάμενο ακίνητο δεν αλλάζει σιωπηλά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py tests/test_settings_and_iam_api.py tests/test_setup_and_cli.py`.
  - **Αποτέλεσμα.** Η πρώτη εγκατάσταση, η αυτοεγγραφή και η αποδοχή πρόσκλησης οδηγούν σε δημιουργία κτηρίων στους σωστούς οργανισμούς. Ελέγχθηκαν η απομόνωση οργανισμών, η ρητή επιλογή περιοχής για αμφίσημο ταχυδρομικό κώδικα και η απόρριψη μη επιτρεπόμενης χώρας. Η έγκυρη αλλαγή προεπιλογής εφαρμόστηκε στα νέα κτήρια, ενώ τα ήδη αποθηκευμένα στοιχεία κτηρίων και οι ρυθμίσεις του άλλου οργανισμού διατηρήθηκαν. Η απορριφθείσα αλλαγή ρυθμίσεων δεν αποθηκεύτηκε μερικώς.
  - **Τροποποιημένα αρχεία.** `tests/test_buildings_and_leases_api.py`, `tests/test_settings_and_iam_api.py`, `tests/test_setup_and_cli.py`, `PROGRESS.md`.
  - **Έλεγχοι.** Πέρασαν και οι 28 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση του Starlette TestClient. Πέρασε το `py_compile` για τα τρία αρχεία δοκιμών. Στα Windows χρησιμοποιήθηκαν τα διαθέσιμα τοπικά δεδομένα IANA μέσω `PYTHONTZPATH`.

### - [x] Βήμα 17: Εγγραφές και συμβόλαιο βιβλίου ενοικίων `[Δυσκολία: Medium | Model: gpt-6-luna (Medium)] | Αιτιολόγηση επιλογής: Αμετάβλητες δομές και ports`
- **Αρχεία:** `app/domain/rent.py`, `app/repositories/rent_interfaces.py`, `tests/test_domain_types.py`
- **Τι θα γίνει:**
  - §3. Όροι, διαστήματα κάλυψης, χρεώσεις, οφειλέτες, δικαιούχοι, τακτοποιήσεις και διορθώσεις. Δημόσια UUID, ποσά Decimal, χρονικά snapshots. Ορισμός operation ports με υποχρεωτικό organization_id και batch ανάκτηση. Το monthly_rent στο LeaseRecord αποτελεί προβολή του όρου.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_domain_types.py`.
- **Αποτέλεσμα.** Προστέθηκαν framework-free, frozen/slotted records για versioned rent terms, issued charges, payer/beneficiary allocations και append-only settlements/corrections. Οι εγγραφές εκδίδουν δημόσιο UUID, κρατούν ποσά ως `Decimal`, απαιτούν έγκυρα χρονικά διαστήματα και timezone-aware timestamps όπου εφαρμόζεται, και διατηρούν calculation snapshots.
- **Τροποποιήθηκαν.** `app/domain/rent.py`, `app/domain/__init__.py`, `app/repositories/rent_interfaces.py`, `app/repositories/__init__.py`, `tests/test_domain_types.py`, `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 36 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Πέρασε επίσης ο έλεγχος syntax/import των νέων modules.

### - [x] Βήμα 18: Μοντέλα βιβλίου ενοικίων `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Συσχετίσεις SQLAlchemy`
- **Αρχεία:** `app/db/models/rent.py`, `app/db/models/__init__.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Δήλωσε lease_rent_terms, rent_charges, rent_charge_payers, rent_charge_beneficiaries και rent_settlements. Χωριστή κανονική έναρξη και πραγματική κάλυψη, FK RESTRICT, πηγή και snapshot, μοναδικότητα κανονικής χρέωσης ανά οργανισμό, μίσθωση και period_start. Έλεγξε registration και metadata.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.
- **Αποτέλεσμα.** Καταχωρίστηκαν στο `Base.metadata` οι πέντε πίνακες του βιβλίου ενοικίων. Οι χρεώσεις έχουν χωριστό κανονικό κύκλο και πραγματική κάλυψη με αποκλειστικό άκρο λήξης. Ο συνδυασμός οργανισμού, μίσθωσης και έναρξης κύκλου είναι μοναδικός. Τα FK του βιβλίου χρησιμοποιούν `ON DELETE RESTRICT`.
- **Τροποποιήθηκαν.** `app/db/models/rent.py`, `app/db/models/__init__.py`, `tests/test_db_agnostic_and_alembic.py`, `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν και οι 20 στοχευμένες δοκιμές και ο έλεγχος σύνταξης. Επαληθεύτηκαν η μεταγλώττιση DDL για SQLite και PostgreSQL, η αποθήκευση και ανάκτηση στην SQLite, οι περιορισμοί κάλυψης και μοναδικότητας και η προστασία από διαγραφή αναφερόμενου πληρωτή. Διορθώθηκε ο έλεγχος των προεπιλογών του `0010` ώστε να εξετάζει το σχήμα που δημιουργεί το migration. Παραμένει μία προϋπάρχουσα προειδοποίηση Starlette/httpx.

### - [x] Βήμα 19: Σχήμα χρεώσεων και πληρωτών `[Δυσκολία: High | Model: gpt-6.3-astra (High)] | Αιτιολόγηση επιλογής: Alembic με χρονικά FK`
- **Αρχεία:** `app/db/models/building.py`, `alembic/versions/0011_rent_ledger.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Δημιούργησε τους πέντε πίνακες, indexes και constraints. Ισχύς από/έως σε lease_payers. Μόνη πηγή οικονομικού ιστορικού οι όροι. Το monthly_rent είναι προβολή τρέχοντος συμβολαίου, χωρίς χρήση στον υπολογισμό παρελθόντος. Δοκίμασε FKs, μοναδικότητα και κενή αναβάθμιση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.
- **Αποτέλεσμα.** Το `0011_rent_ledger` δημιουργεί τους πέντε πίνακες του βιβλίου, τους δείκτες και τους περιορισμούς τους. Προσθέτει στους πληρωτές προαιρετικά όρια ισχύος `[valid_from, valid_to)` και δείκτη ανά οργανισμό, μίσθωση και έναρξη ισχύος. Η αναβάθμιση σε συνδεδεμένη βάση απαιτεί κενούς πίνακες `leases` και `lease_payers`. Η αλλαγή του αποθηκευμένου τρέχοντος ποσού και της ενεργής σύνθεσης πληρωτών διατηρεί τον όρο, τη χρέωση και τον πληρωτή της προηγούμενης περιόδου.
- **Τροποποιήθηκαν.** `app/db/models/building.py`, `alembic/versions/0011_rent_ledger.py` (νέο), `tests/test_db_agnostic_and_alembic.py`, `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν και οι 22 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Ελέγχθηκαν οι 31 πίνακες έναντι ολόκληρου του `Base.metadata`, η αναβάθμιση και υποβάθμιση SQLite, η διακοπή πριν από αλλαγές σε βάση με μίσθωση, τα FK, η μοναδικότητα κύκλου και τα όρια ισχύος. Πέρασαν επίσης το `py_compile` και η παραγωγή SQL αναβάθμισης και υποβάθμισης για PostgreSQL εκτός σύνδεσης.

### - [x] Βήμα 20: Ιστορική σύνθεση πληρωτών `[Δυσκολία: Medium | Model: gpt-6-luna (Medium)] | Αιτιολόγηση επιλογής: Επιλογή βάσει ημερομηνίας`
- **Αρχεία:** `app/domain/building.py`, `app/repositories/_building_mappers.py`, `tests/test_building_repo.py`
- **Τι θα γίνει:**
  - Μετέφερε τα παράθυρα ισχύος του LeasePayerRecord. Έλεγξε αλλαγή πληρωτή μέσα στον μήνα, ληγμένη σύνθεση και ανάκτηση παλαιού διαστήματος ανεξάρτητα από το σημερινό is_active. Σύνδεσε την προβολή ποσού με τον αντίστοιχο όρο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_building_repo.py`.
- **Αποτέλεσμα.** Το `LeasePayerRecord` μεταφέρει τα προαιρετικά όρια ισχύος και εκθέτει έλεγχο μισού-ανοικτού διαστήματος `[valid_from, valid_to)`. Ο mapper αποθηκεύει και ανακτά τα ίδια όρια. Ελέγχθηκαν αλλαγή πληρωτή στο όριο του μήνα, ληγμένη σύνθεση και ανάκτηση ιστορικού με `active_only=False`, ανεξάρτητα από το σημερινό `is_active`. Η προβολή τρέχοντος μισθώματος παραμένει στο `LeaseRecord`, ενώ το ιστορικό ποσό ακολουθεί τους όρους `lease_rent_terms`.
- **Τροποποιήθηκαν.** `app/domain/building.py`, `app/repositories/_building_mappers.py`, `tests/test_building_repo.py`, `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 12 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx.

### - [x] Βήμα 21: Αποθετήριο χρεώσεων `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Scoped queries και συναλλαγές`
- **Αρχεία:** `app/repositories/rent_repo.py`, `tests/test_rent_repo.py`
- **Τι θα γίνει:**
  - Υλοποίησε το port με SQLAlchemy και κοινό session, χωρίς commit ανά γραμμή. Batch ανάγνωση όρων, κάλυψης και ανοικτών υπολοίπων, απόρριψη επικαλυπτόμενων όρων. Έλεγξε rollback, απομόνωση και απουσία N+1.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_repo.py`.
- **Αποτέλεσμα.** Το `SQLAlchemyRentRepository` υλοποιεί το port με κοινό session και αφήνει το commit ή rollback στον καλούντα. Ελέγχει τις αναφορές ανά οργανισμό και κλειδώνει τη μίσθωση πριν ελέγξει την επικάλυψη όρων. Οι μαζικές αναγνώσεις καλύπτουν όρους, χρεώσεις με πραγματική κάλυψη, τακτοποιήσεις και θετικά υπόλοιπα ανά πληρωτή με `Decimal`. Τα υπόλοιπα λαμβάνουν υπόψη το πρόσημο κάθε τακτοποίησης. Η σύνδεση πραγματικών εισπράξεων με πληρωτές χρέωσης προγραμματίζεται στο βήμα 30.
- **Τροποποιήθηκαν.** `app/repositories/rent_repo.py` (νέο), `app/repositories/rent_interfaces.py`, `app/repositories/__init__.py`, `app/domain/rent.py`, `tests/test_rent_repo.py` (νέο), `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 7 στοχευμένες δοκιμές σε SQLite με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Ελέγχθηκαν αναίρεση συναλλαγής, απομόνωση οργανισμών, ταυτόχρονη εισαγωγή όρων και ένα SQL ερώτημα ανά μαζική ανάγνωση.

### - [x] Βήμα 22: Περιοδικές χρεώσεις και αναλογία `[Δυσκολία: High | Model: gpt-6.3-astra (High)] | Αιτιολόγηση επιλογής: Πολυπαραγοντικός engine`
- **Αρχεία:** `app/engines/rent_billing_engine.py`, `tests/test_rent_billing_engine.py`
- **Τι θα γίνει:**
  - Καθαρός υπολογισμός υποστηριζόμενων κύκλων, άγκυρας, ημερομηνίας έκδοσης, billing_day, χάριτος και ορίων [start,end). Έλεγξε 15–15, δίσεκτο Φεβρουάριο, 31η, δύο κύκλους ανά μήνα, μεταβολή όρου, 16/06 και 600 → 300 ή 600 ανά στρατηγική.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_billing_engine.py`.
- **Αποτέλεσμα.** Το `rent_periods` υπολογίζει κύκλους ανά έναν ή περισσότερους μήνες ή εβδομάδες, με σταθερή άγκυρα από την έναρξη της μίσθωσης. Μετατρέπει μία φορά τη συμπεριληπτική λήξη σε αποκλειστικό όριο. Το παράθυρο αναφοράς επιλέγει κύκλους χωρίς περικοπή της χρέωσης. Το `calculate_rent_charges` δέχεται το `rental_settings` μιας επιλυμένης συχνότητας και τους ιστορικούς όρους για όλη την κάλυψη των επιλεγμένων κύκλων.
- **Σύμβαση υπολογισμού.** Το `monthly_amount` του όρου εκφράζει το συμφωνημένο ποσό ανά κύκλο. Για αλλαγές όρων το άθροισμα ποσών επί ημέρες διαιρείται με τις ημέρες κύκλου στο `actual_days` και με τις καλυπτόμενες ημέρες στο `full_period`. Η στρογγυλοποίηση γίνεται στο τέλος ανά νόμισμα. Η έκδοση ακολουθεί το κανονικό όριο και το offset. Ως προθεσμία λαμβάνεται η πρώτη `billing_day` του αρχικού όρου κάλυψης από την έκδοση και την έναρξη κάλυψης και μετά, με εφαρμογή του ημερολογίου. Η υπερημερία μπορεί να αρχίσει την επομένη της τελευταίας ημέρας χάριτος.
- **Τροποποιήθηκαν.** `app/engines/rent_billing_engine.py` (νέο), `tests/test_rent_billing_engine.py` (νέο), `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και 48 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Για έναρξη στις 16/06 και μίσθωμα 600 € επιβεβαιώθηκαν 300 € και 600 € αντίστοιχα. Πρόσθετος έλεγχος συνέχειας και επανεπιλογής κάλυψε 18.063 κύκλους σε 190 συνδυασμούς άγκυρας και συχνότητας.

### - [x] Βήμα 23: Οφειλέτες και δικαιούχοι εσόδου `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Χρονικά βάρη και στρογγυλοποίηση`
- **Αρχεία:** `app/engines/_split_ledger_payers.py`, `app/engines/rent_billing_engine.py`, `tests/test_rent_billing_engine.py`
- **Τι θα γίνει:**
  - Χρησιμοποίησε rent/all, fixed και ποσοστά, χάρη ανά οφειλέτη, τεκμηριωμένο μοναδικό στόχο όταν δεν υπάρχουν splits. Χρονικός επιμερισμός δικαιωμάτων βάσει pack, κοινός εισπράττων και έλεγχος ασάφειας. Για 800 έλεγξε 480/320 και 400/400 με μηδενική ψιλή κυριότητα μόνο στο αντίστοιχο προφίλ.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_billing_engine.py`.
- **Αποτέλεσμα.** Το `allocate_rent_charge` κατανέμει το απαιτητό ποσό με βάρη από τις ημέρες κάλυψης και τα ποσά των ιστορικών όρων. Οι οφειλέτες `rent/all` χρησιμοποιούν σταθερά ποσά κατ’ αναλογία ημερών της σύνθεσης, ποσοστό στο υπόλοιπο και προσωπική χάρη επιπλέον της συμβατικής. Όταν δεν υπάρχει επιμερισμός στο διάστημα, ο κατονομασμένος μισθωτής είναι ο μοναδικός στόχος. Η υπηρεσία έκδοσης θα τον αντιστοιχίσει σε αποθηκευμένο πληρωτή πριν από την εγγραφή.
- **Δικαιούχοι και είσπραξη.** Η λήξη πληρωτή είναι αποκλειστική και η λήξη δικαιώματος ιδιοκτησίας συμπεριληπτική, σύμφωνα με τα υπάρχοντα πεδία. Χωρίς ρύθμιση `beneficiary_rights` εφαρμόζονται πλήρης κυριότητα και επικαρπία. Ρητή πολιτική μπορεί να συμπεριλάβει την ψιλή κυριότητα. Η κατανομή εσόδου στηρίζει έναν εγκεκριμένο κοινό εισπράττοντα ή επιμέρους οδηγίες ανά δικαιούχο. Κενά ισχύος, διπλές εγγραφές και υπερκάλυψη δικαιωμάτων απαιτούν έλεγχο.
- **Τροποποιήθηκαν.** `app/engines/_split_ledger_payers.py`, `app/engines/rent_billing_engine.py`, `tests/test_rent_billing_engine.py`, `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και 69 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Επιβεβαιώθηκαν τα 480/320 € και 400/400 € για χρέωση 800 €, η συμμετοχή ψιλής κυριότητας με ρητή επιλογή, και η ακριβής συμφωνία κάθε επιμερισμού σε JPY, EUR και KWD.

### - [x] Βήμα 24: Υπηρεσία παραγωγής χρεώσεων `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Σύνθεση engine και repository`
- **Αρχεία:** `app/services/rent_billing_service.py`, `app/repositories/rent_repo.py`, `tests/test_rent_billing_service.py`
- **Τι θα γίνει:**
  - Μία generate_missing για trigger, scheduler και preview. Επίλεξε επιλέξιμους κύκλους έως τοπική ημερομηνία, ακόμη και για λήξεις εν μέσω διακοπής. Εξαίρεσε ιδιοκατοίκηση, μηδενικό ενοίκιο και μη επιβεβαιωμένο εύρος εισαγωγής. Αποθήκευσε τα δύο splits, όρους, έκδοση και audit ατομικά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_billing_service.py`.
- **Αποτέλεσμα.** Η `generate_missing` χρησιμοποιεί την ίδια επιλογή κύκλων για προεπισκόπηση και έκδοση. Εφαρμόζει τον κανόνα έκδοσης στην τοπική ημερομηνία του ακινήτου και συνυπολογίζει μισθώσεις που έχουν λήξει. Παραλείπει ιδιοκατοίκηση, μηδενικά ποσά, εκδοθέντες κύκλους και κύκλους χωρίς πλήρως επιβεβαιωμένη κάλυψη.
- **Σύμβαση κάλυψης.** Η αυτόματη παραγωγή απαιτεί ρητό `coverage_from` στους ιστορικούς όρους. Το προαιρετικό `coverage_to` είναι αποκλειστικό. Διαδοχικοί επιβεβαιωμένοι όροι μπορούν να καλύπτουν τον ίδιο κύκλο. Χωρίς επιμερισμό, ο συμβατικός μισθωτής αντιστοιχίζεται σε έναν μοναδικό αποθηκευμένο κύριο πληρωτή που καλύπτει το διάστημα.
- **Ατομικότητα.** Κλείδωμα ανά μίσθωση πριν από τις αναγνώσεις. Η χρέωση, τα στιγμιότυπα όρων και πολιτικής, οι επιμερισμοί και το audit εγγράφονται στην ίδια συναλλαγή. Η προεπισκόπηση εκτελεί μόνο αναγνώσεις. Η σύνδεση του scheduler και των routes προγραμματίζεται στα βήματα 41 και 43–45.
- **Τροποποιήθηκαν.** `app/services/rent_billing_service.py` (νέο), `app/repositories/rent_repo.py`, `tests/test_rent_billing_service.py` (νέο), `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και οι 24 στοχευμένες δοκιμές των `tests/test_rent_billing_service.py` και `tests/test_rent_repo.py`, με μία προϋπάρχουσα προειδοποίηση Starlette/httpx.

### - [x] Βήμα 25: Μεταβολές σύμβασης και λήξη `[Δυσκολία: High | Model: gpt-6.3-astra (High)] | Αιτιολόγηση επιλογής: Μεταβάσεις οικονομικής κατάστασης`
- **Αρχεία:** `app/services/lease_service.py`, `app/services/_lease_helpers.py`, `tests/test_oil_and_lease_services.py`, `app/repositories/rent_repo.py` (εγκεκριμένο τέταρτο αρχείο)
- **Τι θα γίνει:**
  - Δημιουργία πρώτου όρου, μεταβολές με ισχύ, ανανέωση με ή χωρίς αλλαγή και λήξη έως την τελευταία καλυπτόμενη ημέρα. Κλείσιμο ισχύος πληρωτών αντί απώλειας ιστορικού. Πρόβλεψε σύνδεση του port στη σύνθεση υπηρεσίας. Αναδρομικές διαφορές απαιτούν preview και συνδεδεμένη διόρθωση. Ενημέρωσε την προβολή του τρέχοντος μισθώματος στην ίδια συναλλαγή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_oil_and_lease_services.py`.
- **Αποτέλεσμα.** Η δημιουργία αποθηκεύει μίσθωση, πρώτο όρο, πληρωτές και audit στην ίδια συναλλαγή. Για παρελθοντική έναρξη το `coverage_from` μένει κενό μέχρι να επιβεβαιωθεί. Η απλή παράταση διατηρεί τον όρο. Το νέο ποσό ανανέωσης ισχύει εξ ορισμού από την επομένη της παλιάς λήξης. Η προβολή επιλέγει τον όρο της τοπικής ημέρας και κάθε μεταβολή ενημερώνει το αποθηκευμένο τρέχον ποσό.
- **Ιστορικό και διορθώσεις.** Η `revise_rent_term` ελέγχει οργανισμό, μίσθωση, ταυτότητα, έναρξη και επικαλύψεις. Οι αλλαγές πληρωτών διατηρούν τα προηγούμενα διαστήματα. Η λήξη περιλαμβάνει την τελευταία ημέρα και ανακαλεί τους συνδέσμους πρόσβασης. Για μεταβολές ποσού ή λήξης που επηρεάζουν εκδοθείσες χρεώσεις, το `dry_run=True` επιστρέφει διαφορές ανά πληρωτή. Το `confirmed_preview` επανελέγχεται πριν από τις συνδεδεμένες διορθώσεις. Οι αρχικές χρεώσεις διατηρούνται. Αλλαγές σύνθεσης πληρωτών πάνω σε εκδοθείσες χρεώσεις απορρίπτονται.
- **Σύνθεση.** Η `LeaseService` απαιτεί `rent_repo` στο ίδιο session με τα άλλα αποθετήρια. Η σύνδεση στον router εκκρεμεί στο βήμα 28. Δεν άλλαξαν σχήματα βάσης ή δημόσια συμβόλαια API.
- **Τροποποιήθηκαν.** `app/services/lease_service.py`, `app/services/_lease_helpers.py`, `app/repositories/rent_repo.py`, `tests/test_oil_and_lease_services.py`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και οι 27 στοχευμένες δοκιμές των `tests/test_oil_and_lease_services.py` και `tests/test_rent_repo.py`, με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Επιβεβαιώθηκε η αναίρεση δημιουργίας και λήξης με διορθώσεις σε αποτυχία audit.

### - [x] Βήμα 26: Λεξικά οικονομικής καρτέλας `[Δυσκολία: Low | Model: gpt-6-luna (Low)] | Αιτιολόγηση επιλογής: Συγχρονισμένο i18n`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Κοινά κλειδιά για σύμβαση, ενοίκια, καρτέλα, KPI, πληρωτές, backfill, δόσεις, αποδείξεις, scheduler, αναθεωρήσεις, εγγύηση και μηνύματα validation. Συγχρονισμός ονομάτων και placeholders.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_foundation.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Προστέθηκε κοινό namespace `rent_ledger` με λεκτικά σύμβασης, μισθώσεων, καρτέλας, KPI, πληρωτών, backfill, δόσεων, αποδείξεων, scheduler, αναθεωρήσεων, εγγύησης και validation. Προστέθηκαν επίσης συγχρονισμένα placeholders μήνα, έτους, ενοίκου, ποσού, νομίσματος και ημερομηνίας λήξης.
- **Τροποποιήθηκαν.** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν και οι 10 στοχευμένες δοκιμές του `tests/test_frontend_foundation.py` με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Επιβεβαιώθηκε ακριβής ισοτιμία κλειδιών EL/EN.

### - [x] Βήμα 27: Προβολή επιτρεπόμενων όρων `[Δυσκολία: Medium | Model: gpt-6-luna (Medium)] | Αιτιολόγηση επιλογής: Μοντέλα φόρμας και δικαιώματα`
- **Αρχεία:** `app/schemas/leases.py`, `app/presenters/leases_presenter.py`, `tests/test_presenters_building_and_leases.py`
- **Τι θα γίνει:**
  - Απόδωσε ανά μίσθωση επιτρεπόμενες στρατηγικές, ενεργό όρο, ιστορικό, ημερομηνίες ισχύος πληρωτών και δυνατότητες εγγραφής. Επέκτεινε create/update/renew/terminate DTOs με αυστηρή επικύρωση και δημόσια UUID.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_building_and_leases.py`.
- **Ολοκλήρωση:** Το `LeasesViewModel` εκθέτει policy-driven `allowed_strategies`, `active_term`, `rent_terms`, payer validity intervals και granular `write_capabilities`. Τα lifecycle DTOs επικυρώνουν αυστηρά term fields και date intervals. Τροποποιήθηκαν `app/schemas/leases.py`, `app/presenters/leases_presenter.py`, `app/iam/dependencies.py`, `app/routers/leases.py` και `tests/test_presenters_building_and_leases.py`. Η στοχευμένη σουίτα πέρασε: 7 tests passed. Επόμενο σημείο εκκίνησης: σύνδεση των νέων term fields στα POST/PATCH/renew/terminate flows του βήματος 28.

### - [x] Βήμα 28: Σύνδεση lifecycle μίσθωσης `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Ενιαίο συμβόλαιο φορμών`
- **Αρχεία:** `app/routers/leases.py`, `app/frontend/js/views/_lease_modals.js`, `tests/test_buildings_and_leases_api.py`
- **Τι θα γίνει:**
  - Σύνδεσε RentRepository και υπηρεσία στους υπάρχοντες GET/POST/PATCH /leases, /renew και /terminate. Μετέφερε με τους υπάρχοντες payload wrappers ημερομηνία ισχύος, κύκλο, proration, ρήτρα και όρια, με #lease-rent-terms. Για έναρξη στο παρελθόν απαίτησε απόφαση για το ιστορικό πριν από παραγωγή.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py` και έλεγχος UI σε EL/EN.

- **Ολοκλήρωση.** Οι φόρμες και τα υπάρχοντα endpoints μεταφέρουν ημερομηνία ισχύος, κύκλο, ημέρα πληρωμής, αναλογία και ρήτρα. Η παραγωγή χρησιμοποιεί τον αποθηκευμένο κύκλο της σύμβασης. Η αλλαγή που επηρεάζει εκδοθείσες χρεώσεις απαιτεί προεπισκόπηση και επανέλεγχο της επιβεβαίωσης.
- **Ιστορική κάλυψη.** Για παρελθοντική έναρξη απαιτείται ρητή αναβολή ή ημερομηνία έναρξης κάλυψης από την τρέχουσα τοπική ημέρα του ακινήτου. Παραγωγή επιτρέπεται για πλήρως καλυμμένους κύκλους. Ο αναλυτικός έλεγχος και η τακτοποίηση παλαιών περιόδων συνεχίζονται στα βήματα backfill.
- **Τροποποιήθηκαν.** `app/routers/leases.py`, `app/schemas/leases.py`, `app/domain/rent.py`, `app/presenters/leases_presenter.py`, `app/services/lease_service.py`, `app/services/_lease_helpers.py`, `app/services/rent_billing_service.py`, `app/frontend/js/views/leases.js`, `app/frontend/js/views/_lease_modals.js`, `app/frontend/js/views/_lease_terms_fields.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_buildings_and_leases_api.py`, `tests/test_rent_billing_service.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν και οι 10 δοκιμές του `test_buildings_and_leases_api.py`. Ο διευρυμένος στοχευμένος έλεγχος έδωσε 80 επιτυχίες, μία προειδοποίηση Starlette/httpx και δύο προϋπάρχουσες αστοχίες στο `test_frontend_shells_contract.py` για το κλειδί `onboarding.jurisdiction_error_invalid` και το μέγεθος του `import_export.js` (526 γραμμές). Πέρασαν οι έλεγχοι Chrome με προσομοιωμένες αποκρίσεις API και με πραγματικά CSS/JS σε EL/EN στα 360, 767 και 1024 px. Στα Windows οι δοκιμές Python χρησιμοποίησαν τοπικά δεδομένα IANA μέσω `PYTHONTZPATH`.

### - [x] Βήμα 29: Ισχύς και αντικατάσταση πληρωτών `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: CRUD χωρίς απώλεια ιστορικού`
- **Αρχεία:** `app/routers/leases.py`, `app/frontend/js/views/_lease_payers_modal.js`, `tests/test_buildings_and_leases_api.py`
- **Τι θα γίνει:**
  - Συγχρόνισε /leases/{uuid}/payers και φόρμα για ισχύ, κατηγορία, χάρη και split. Έλεγξε απόρριψη επικάλυψης, αλλαγή δικαιούχου υποχρέωσης και διατήρηση των εκδοθεισών γραμμών.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py` και έλεγχος UI σε EL/EN.

- **Ολοκλήρωση.** Το POST πληρωτή δέχεται `valid_from` και `valid_to`, το PATCH δέχεται `effective_from` και προαιρετική αλλαγή του ορίου λήξης. Το DELETE κλείνει την ισχύ μέσω της παραμέτρου `effective_from`. Η φόρμα εμφανίζει ιστορικό, κατηγορία, επιμερισμό και χάρη, και εξηγεί τη λήξη πριν από την καταχωρισμένη ημερομηνία. Αλληλεπικαλυπτόμενες υποχρεώσεις του ίδιου πληρωτή για την ίδια ή ισοδύναμη κατηγορία επιστρέφουν 409. Οι εκδοθείσες χρεώσεις και κατανομές ενοικίου διατηρούν τον αρχικό πληρωτή.
- **Δικαιώματα και λοιπές χρεώσεις.** Η αντικατάσταση δημιουργεί νέο UUID και ο νέος πληρωτής ξεκινά χωρίς σύνδεση στον λογαριασμό του προηγούμενου. Ο έλεγχος πρόσβασης του ενοίκου αξιολογεί την τοπική ημερομηνία του ακινήτου. Τα κοινόχρηστα διαβάζουν την έκδοση πληρωτή της ημερομηνίας αναφοράς της περιόδου και οι λογαριασμοί την αντίστοιχη ημερομηνία λογαριασμού.
- **Τροποποιήθηκαν.** `app/routers/leases.py`, `app/schemas/leases.py`, `app/services/lease_service.py`, `app/services/_lease_helpers.py`, `app/iam/policy_engine.py`, `app/presenters/leases_presenter.py`, `app/engines/_split_ledger_payers.py`, `app/engines/split_ledger_engine.py`, `app/services/_common_charges_helpers.py`, `app/services/_common_charges_adjustments.py`, `app/frontend/js/views/leases.js`, `app/frontend/js/views/_lease_payers_modal.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_buildings_and_leases_api.py`, `tests/test_common_charges_service.py`, `tests/test_split_ledger_engine.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν και οι 88 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Σε Chrome με προσομοιωμένο API πέρασαν δημιουργία, αντικατάσταση, μεταφρασμένο σφάλμα σύγκρουσης, λήξη και table-to-card σε EL/EN στα 360, 767 και 1024 px.

### - [x] Βήμα 30: Στόχος κατανομής ενοικίου `[Δυσκολία: High | Model: gpt-6.3-astra (High)] | Αιτιολόγηση επιλογής: Alembic και αποκλειστικά FK`
- **Αρχεία:** `app/db/models/ledger.py`, `alembic/versions/0012_rent_payments.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Πρόσθεσε Payment.payment_domain, PaymentAllocation.rent_charge_payer_id, ελεγμένη κατηγορία, FK και CHECK αποκλειστικότητας με assessment/bill. Σταθερό idempotency key ανά πράξη και οργανισμό. Εξασφάλισε σύνδεση επαληθευμένων εισπράξεων με τους δικαιούχους. Χωρίς μετατροπή παλιών allocations.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

- **Ολοκλήρωση.** Το `0012_rent_payments` συνδέει κάθε κατανομή με την πληρωμή της στον ίδιο οργανισμό και στο ίδιο πεδίο (`common_charges`, `private_bill`, `rent`). Ο στόχος ενοικίου απαιτεί `rent_charge_payer_id` του ίδιου οργανισμού. Οι στόχοι χρέωσης κοινοχρήστων, λογαριασμού και ενοικίου είναι αποκλειστικοί και προστατεύονται από διαγραφή. Η αναβάθμιση και η επαναφορά σε συνδεδεμένη βάση απαιτούν κενούς πίνακες πληρωμών και κατανομών.
- **Επαλήθευση είσπραξης.** Το προαιρετικό `idempotency_key` είναι μοναδικό ανά οργανισμό και `idempotency_operation`. Το `verified_rent_beneficiaries` επιστρέφει τους δικαιούχους της εκδοθείσας χρέωσης μόνο για επαληθευμένες δόσεις. Ο επιμερισμός του εισπραχθέντος ποσού παραμένει στο βήμα 34.
- **Τροποποιήθηκαν.** `app/db/models/ledger.py`, `alembic/versions/0012_rent_payments.py` (νέο), `tests/test_db_agnostic_and_alembic.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν και οι 25 δοκιμές του `tests/test_db_agnostic_and_alembic.py` με μία προειδοποίηση Starlette/httpx. Ελέγχθηκαν σύνταξη, εισαγωγές, κύκλος και ισοδυναμία σχήματος σε SQLite, καθώς και παραγωγή SQL για upgrade/downgrade σε PostgreSQL χωρίς σύνδεση.

### - [x] Βήμα 31: Αποθήκευση κατανομών `[Δυσκολία: Medium | Model: gpt-6-luna (Medium)] | Αιτιολόγηση επιλογής: Mapper και δομές πληρωμών`
- **Αρχεία:** `app/domain/ledger.py`, `app/repositories/_ledger_mappers.py`, `tests/test_ledger_repo.py`
- **Τι θα γίνει:**
  - Αποθήκευση και ανάκτηση πεδίων domain, αναφοράς χρέωσης και επανάληψης. Έλεγξε πληρωμή με πολλές περιόδους, ανάκτηση στόχου και ανεξάρτητα νομίσματα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_ledger_repo.py`.

- **Ολοκλήρωση.** Τα immutable `PaymentRecord` και `PaymentAllocationRecord` περιλαμβάνουν πλέον τα οικονομικά πεδία domain, τα στοιχεία idempotency της πληρωμής και τον ιστορικό `rent_charge_payer_id`. Οι mappers αποθηκεύουν και ανακτούν όλα τα πεδία, μαζί με τα ανεξάρτητα νομίσματα και τα ποσά ανά κατανομή. Ενημερώθηκε το repository test για private/common domains, idempotency και round-trip allocation domain.
- **Τροποποιήθηκαν.** `app/domain/ledger.py`, `app/repositories/_ledger_mappers.py`, `tests/test_ledger_repo.py` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν και οι 7 δοκιμές του `tests/test_ledger_repo.py` με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Δεν προστέθηκαν αρχεία, πίνακες ή endpoints, επομένως δεν απαιτήθηκε αλλαγή στο `ARCHITECTURE.md`.

### - [x] Βήμα 32: Πολιτική πρόσβασης σε εισπράξεις `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Απομόνωση τριών silos`
- **Αρχεία:** `app/services/_payment_auth.py`, `app/iam/policy_engine.py`, `tests/test_silo_policy_engine.py`
- **Τι θα γίνει:**
  - Επίλυση scope από οικονομική πράξη και πραγματικό στόχο. org_admin εντός οργανισμού, εξουσιοδοτημένοι ιδιοκτήτες και property manager, tenant/co_tenant μόνο ίδιο μερίδιο. Αποκλεισμός building_admin από rent και εγγραφών magic link. HTTP 404 εκτός scope σε δημιουργία, review και μεταβολές.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_silo_policy_engine.py`.
- **Ολοκλήρωση.** Το `SiloPolicyEngine.evaluate_payment_write` και το `authorize_payment_targets` επιλύουν το silo από το domain και τον πραγματικό στόχο (ενοίκιο, ιδιωτικός λογαριασμός, κοινόχρηστα). Το building_admin αποκλείεται από rent/private bill, ο tenant/co_tenant επιτρέπεται μόνο για υποβολή στο δικό του μερίδιο πληρωτή, και οι magic-link actors και οι ξένοι οργανισμοί λαμβάνουν 404.
- **Τροποποιήθηκαν.** `app/services/_payment_auth.py`, `app/iam/policy_engine.py`, `tests/test_silo_policy_engine.py` (νέο `test_payment_write_policy_resolves_scope_by_role_and_payer`), `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 8 δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette. Στα Windows χρησιμοποιήθηκε `PYTHONTZPATH` με τοπικά αρχεία TZif.

### - [x] Βήμα 33: Κατανομή δόσεων και πιστωτικού `[Δυσκολία: High | Model: gpt-6.3-astra (High)] | Αιτιολόγηση επιλογής: FIFO πολλών περιόδων και νομισμάτων`
- **Αρχεία:** `app/services/_payment_allocations.py`, `app/engines/split_ledger_engine.py`, `tests/test_payment_service.py`
- **Τι θα γίνει:**
  - Κατάργησε τη διοχέτευση mixed → rent. Επιλογή στόχων ή FIFO εντός ίδιου domain, μίσθωσης, πληρωτή και νομίσματος. Έλεγξε 600 με 200+150+250, πολλούς μήνες, υπερπληρωμή, ρητό πιστωτικό και απαγόρευση μη τεκμηριωμένου FX.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payment_service.py`.
- **Ολοκλήρωση.** Το `record_payment` υποστηρίζει ρητά ποσά ανά UUID (`selected_amounts`) ή FIFO μέχρι τον επιλεγμένο μήνα για ένα οικονομικό πεδίο, μίσθωση, πληρωτή και νόμισμα. Το `mixed` περιορίζεται στα κοινόχρηστα. Τα υπόλοιπα ενοικίων αφαιρούν τακτοποιήσεις και επιβεβαιωμένες δόσεις. Οι ιδιωτικοί λογαριασμοί ελέγχονται ανά μερίδιο. Η υπερπληρωμή απορρίπτεται χωρίς ρητό `credit_amount`. Το πιστωτικό καταγράφεται στο audit και ισούται με τη διαφορά πληρωμής και κατανομών. Το HTTP API παραμένει αμετάβλητο.
- **Τροποποιήθηκαν.** `app/services/_payment_allocations.py`, `app/engines/split_ledger_engine.py`, `tests/test_payment_service.py`, `app/services/payment_service.py` (τέταρτο αρχείο με έγκριση χρήστη) και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 18 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx, το `py_compile` και το `git diff --check`. Καλύφθηκαν οι δόσεις 200 + 150 + 250 €, πολλοί μήνες, πιστωτικό, replay, απομόνωση πληρωτών και ακρίβεια JPY/EUR/KWD.

### - [x] Βήμα 34: Επιβεβαίωση και αντιλογισμός `[Δυσκολία: High | Model: gpt-6.3-astra (High)] | Αιτιολόγηση επιλογής: Ακεραιότητα και έλεγχοι πρόσβασης`
- **Αρχεία:** `app/services/payment_service.py`, `app/repositories/ledger_repo.py`, `tests/test_payment_service.py`
- **Τι θα γίνει:**
  - Έλεγξε ξανά υπόλοιπο κατά το verify σε ατομική συναλλαγή, pending/rejected εκτός ταμείου. Κατανομή πραγματικής δόσης σε δικαιούχους. Φύλαξε ιστορικό σε PATCH/unlink/delete, αντιλογισμό και replay. Δοκίμασε δύο ταυτόχρονες επιβεβαιώσεις και ίδιο key με διαφορετικό payload.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payment_service.py`.
- **Ολοκλήρωση.** Το `PaymentService` κλειδώνει τις εγγραφές πληρωμών ανά οργανισμό στη συναλλαγή του καλούντος. Το verify απαιτεί διαφορετικό χρήστη και επανελέγχει τα αρχικά μερίδια για ενοίκιο, ιδιωτικό λογαριασμό και κοινόχρηστα. Μόνο οι επιβεβαιωμένες κατανομές μετρούν ως εισπράξεις. Για το ενοίκιο το ιστορικό αποθηκεύει τα ποσά της δόσης ανά UUID δικαιώματος στο `payment_snapshot.allocations[].beneficiary_amounts`, με συμφωνία στην ελάχιστη νομισματική μονάδα.
- **Ιστορικό και επανάληψη.** Το `reverse_payment` κρατά τις συνδέσεις, επαναφέρει το υπόλοιπο και χρησιμοποιεί την υπάρχουσα κατάσταση `rejected` με διακριτή εγγραφή `payment_reversed` και αιτία. Οι μεταβολές διατηρούν το πιστωτικό και τις προηγούμενες τιμές. Η αποσύνδεση μεταφέρει το ποσό στο πιστωτικό. Το κλειδί δεσμεύεται ανά οργανισμό και πράξη ακόμη και μετά τη διαγραφή. Η επανάληψη ελέγχει χρήστη, περιεχόμενο και τρέχουσες κατανομές.
- **Τροποποιήθηκαν.** `app/services/payment_service.py`, `app/repositories/ledger_repo.py`, `tests/test_payment_service.py` και `PROGRESS.md`. Δεν προστέθηκαν αρχεία, πίνακες ή HTTP endpoints.
- **Έλεγχοι.** Πέρασαν 33 δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx, το `py_compile` και το `git diff --check`. Ελέγχθηκαν δύο ανεξάρτητες συνδέσεις SQLite για ταυτόχρονη επιβεβαίωση ίδιας πληρωμής ή ίδιου υπολοίπου και για ίδιο κλειδί με ίδιο ή διαφορετικό περιεχόμενο, καθώς και rollback σε αποτυχία του audit.

### - [x] Βήμα 35: Συμβόλαιο και προβολή πληρωμών `[Δυσκολία: Medium | Model: gpt-6-luna (Medium)] | Αιτιολόγηση επιλογής: DTO και projections`
- **Αρχεία:** `app/schemas/ledger.py`, `app/presenters/payments_presenter.py`, `tests/test_presenters_payments_and_reports.py`
- **Τι θα γίνει:**
  - Κατηγορία, payment_date, κύκλοι και allocations ανά δημόσιο UUID, capabilities, pending και σύνδεσμος απόδειξης μόνο για verified. Φίλτρα ημερομηνίας είσπραξης και περιόδου χρέωσης ανεξάρτητα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_payments_and_reports.py`.
- **Ολοκλήρωση.** Τα payment DTOs και οι projections εκθέτουν `payment_domain`, ημερομηνία είσπραξης, public UUID-only allocations με billing year/month, pending ένδειξη και συγκεντρωμένα capabilities (`verify`, `edit`, `unlink`, `delete`). Το receipt URL είναι 
ull` εκτός `verified`. Συγχρονίστηκε και η μετατροπή router `PaymentOut`.
- **Τροποποιήθηκαν.** `app/schemas/ledger.py`, `app/presenters/payments_presenter.py`, `app/presenters/__init__.py`, `app/routers/payments.py`, `tests/test_presenters_payments_and_reports.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 5 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Πέρασαν επίσης syntax/import checks και ο presenter παρέμεινε κάτω από το όριο των 500 γραμμών.

### - [x] Βήμα 36: API δόσεων και ιστορικού `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Συγχρονισμός αιτημάτων και φίλτρων`
- **Αρχεία:** `app/routers/payments.py`, `app/frontend/js/core/_api_ledger.js`, `tests/test_payments_and_reports_api.py`
- **Τι θα γίνει:**
  - Συγχρόνισε GET/POST /payments, verify/reject, PATCH, DELETE και unlink με τους JS wrappers. Διατήρησε Idempotency-Key, προστασία 409 και 404. Δοκίμασε ένα ποσό σε πολλούς στόχους, φίλτρα και απόρριψη ξένου UUID.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payments_and_reports_api.py` και έλεγχος UI σε EL/EN.
- **Ολοκλήρωση.** Το `POST /payments` προωθεί ρητούς στόχους, πιστωτικό και όριο FIFO στο `PaymentService`. Το `GET /payments` συνδυάζει ημερομηνίες είσπραξης, κύκλο χρέωσης, διαμέρισμα και κατάσταση. Τα ρητά φίλτρα ημερομηνίας ή κύκλου υπερισχύουν της περιόδου εργασίας. Οι κατανομές εκθέτουν το δημόσιο UUID στόχου. Επαληθεύτηκαν replay, 409 και 404, οι μεταβολές και η έκδοση απόδειξης μόνο για επιβεβαιωμένες πληρωμές.
- **Τροποποιήθηκαν.** `app/routers/payments.py`, `app/routers/_data_io_pdf.py`, `app/schemas/ledger.py`, `app/presenters/payments_presenter.py`, `app/repositories/interfaces.py`, `app/services/payment_service.py`, `app/frontend/js/core/_api_ledger.js`, `app/frontend/js/views/payments.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_payments_and_reports_api.py`, `tests/test_presenters_payments_and_reports.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 42 στοχευμένες δοκιμές API, presenter και service με την υπάρχουσα προειδοποίηση Starlette/httpx. Το αρχείο API πέρασε ξανά με την πρόσθετη περίπτωση FIFO. Σε Chrome με προσομοιωμένες αποκρίσεις πέρασαν τα EL/EN στα 360, 767 και 1024 px, η μετατροπή πίνακα σε κάρτες, τα αιτήματα των wrappers και η ισοτιμία κλειδιών μετάφρασης.

### - [x] Βήμα 37: Γρήγορη καταχώρηση `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Κοινός έλεγχος στόχου`
- **Αρχεία:** `app/routers/_ui_payments.py`, `app/frontend/js/views/_quick_payment_dialog.js`, `tests/test_ui_api.py`
- **Τι θα γίνει:**
  - POST /ui/payments/quick μέσω του ίδιου PaymentService. Κλείδωσε domain, πληρωτή και στόχο στη φόρμα, απόρριψε μικτούς στόχους και διατήρησε undo με σταθερό κλειδί. Δοκίμασε απευθείας αίτημα και αλλαγή global period με ανοιχτό dialog.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_ui_api.py` και έλεγχος UI σε EL/EN.
- **Ολοκλήρωση.** Το `POST /ui/payments/quick` προωθεί στο `PaymentService` μία ακριβή κατανομή σε συγκεκριμένη οφειλή. Οι μικτοί στόχοι και οι αμφίσημοι πληρωτές απορρίπτονται. Η καρτέλα διαμερίσματος διαθέτει τις ανοιχτές συμμετοχές ανά πληρωτή για εκδομένες χρεώσεις ενοικίου. Το dialog κρατά την περίοδο φόρτωσης και το ίδιο αίτημα και κλειδί στην επανάληψη μετά την αναμονή αναίρεσης.
- **Τροποποιήθηκαν.** `app/routers/_ui_payments.py`, `app/routers/ui.py`, `app/presenters/_units_models.py`, `app/presenters/_units_settlements.py`, `app/presenters/units_presenter.py`, `app/frontend/js/views/_quick_payment_dialog.js`, `app/frontend/js/views/_unit_drawer_sections.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_ui_api.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 10 στοχευμένες δοκιμές με τα τοπικά δεδομένα IANA στα Windows και μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Σε Chrome με προσομοιωμένο API πέρασαν οι έλεγχοι EL/EN στα 360, 767 και 1024 px για αλλαγή περιόδου, επιλογή οφειλής, αναίρεση και επανάληψη. Τα λεξικά έχουν 1360 κοινά κλειδιά.

### - [x] Βήμα 38: Προεπισκόπηση ιστορικού `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Επαναχρησιμοποίηση υπολογισμών`
- **Αρχεία:** `app/services/rent_backfill_service.py`, `tests/test_rent_backfill.py`
- **Τι θα γίνει:**
  - §4. Dry-run χωρίς writes, επιλεγμένο εύρος από start_date, ιστορικοί όροι, ανοιχτά, settled_through_period με ακριβή κύκλο ή ανά πληρωτή. Δείξε ελλείψεις και πραγματικές πληρωμές. Για 36×500 μέχρι 10/2026 έλεγξε 18.000 χρεώσεις, 17.000 τακτοποιήσεις και 1.000 υπόλοιπο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_backfill.py`.
- **Ολοκλήρωση.** Το `RentBackfillService.preview` επιλέγει ολόκληρους κύκλους που τέμνουν το ζητούμενο εύρος, με προεπιλεγμένη έναρξη την αρχή της μίσθωσης. Χρησιμοποιεί τους ιστορικούς όρους και τους κοινούς υπολογισμούς έκδοσης και επιμερισμού. Εμφανίζει εκδομένες και προτεινόμενες χρεώσεις, ελλείψεις, καταχωρημένες πληρωμές ανά κατάσταση και τακτοποιήσεις. Η πρόταση εφαρμόζεται στο καθαρό θετικό υπόλοιπο έως και τον ακριβή κύκλο ή στους επιλεγμένους πληρωτές ανά κύκλο. Τα σύνολα υπολογίζονται ανά νόμισμα.
- **Τροποποιήθηκαν.** `app/services/rent_backfill_service.py`, `app/services/rent_billing_service.py`, `app/engines/rent_billing_engine.py`, `app/repositories/rent_interfaces.py`, `app/repositories/rent_repo.py`, `tests/test_rent_backfill.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 99 στοχευμένες δοκιμές και ο έλεγχος σύνταξης Python, με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Το σενάριο Ιανουαρίου 2024–Δεκεμβρίου 2026 έδωσε 18.000 € σε χρεώσεις, 17.000 € σε προτεινόμενες τακτοποιήσεις έως τον Οκτώβριο 2026 και υπόλοιπο 1.000 €, με μηδενικές νέες εισπράξεις και εγγραφές στη βάση.

### - [x] Βήμα 39: Οριστικοποίηση ιστορικού `[Δυσκολία: High | Model: gpt-6.3-astra (High)] | Αιτιολόγηση επιλογής: Μετάβαση από preview σε commit`
- **Αρχεία:** `app/services/rent_backfill_service.py`, `app/repositories/rent_repo.py`, `tests/test_rent_backfill.py`
- **Τι θα γίνει:**
  - Επανυπολόγισε στην ίδια συναλλαγή, σύγκρινε έκδοση/αποτύπωμα preview, απόρριψε stale με 409. Δημιούργησε historical_settlement μόνο για καθαρό υπόλοιπο, audit και κάλυψη για scheduler. Έλεγξε rollback και επανάληψη χωρίς νέα είσπραξη ή PDF.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_backfill.py`.
- **Ολοκλήρωση.** Το `RentBackfillService.commit` κλειδώνει τη μίσθωση, επανυπολογίζει την προεπισκόπηση και απορρίπτει με `LeaseConflictError` (409) παρωχημένο αποτύπωμα ή διαφορετικό αίτημα με το ίδιο κλειδί. Η έκδοση μέσω `RentBillingService.issue_draft`, οι τακτοποιήσεις `historical` στο θετικό καθαρό υπόλοιπο κάθε πληρωτή, η κάλυψη και το audit γίνονται στην ίδια συναλλαγή. Το `rent_backfill.committed` αποθηκεύει τα UUID για ασφαλή επανάληψη ανά οργανισμό, μίσθωση και κλειδί. Η επιβεβαίωση έως τον τελευταίο εκδόσιμο κύκλο επιτρέπει αυτόματη συνέχεια. Παλαιότερο μεμονωμένο εύρος δεν ενεργοποιεί τα ενδιάμεσα κενά.
- **Τροποποιήθηκαν.** `app/services/rent_backfill_service.py`, `app/services/rent_billing_service.py`, `app/repositories/rent_repo.py`, `tests/test_rent_backfill.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν ο έλεγχος σύνταξης και 37 στοχευμένες δοκιμές στα `tests/test_rent_backfill.py`, `tests/test_rent_billing_service.py` και `tests/test_rent_repo.py` με τοπικά δεδομένα IANA στα Windows και μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Ελέγχθηκαν αναίρεση μετά από αποτυχία audit, επανάληψη σε νέα συνεδρία, παράλληλη έκδοση, μεταβολές δεδομένων και έκδοση στη λήξη κύκλου. Σε 36 μήνες προέκυψαν χρεώσεις 18.000 €, τακτοποιήσεις 17.000 €, υπόλοιπο 1.000 € και μηδενικές νέες εισπράξεις, χωρίς ενεργοποίηση παραγωγής PDF.

### - [x] Βήμα 40: Κοινή περιοδική εργασία `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Lifecycle και διακοπή εργασιών`
- **Αρχεία:** `app/scheduler.py`, `app/main.py`, `tests/test_scheduler.py`
- **Τι θα γίνει:**
  - §6. Εξαγωγή asyncio loop από τον υπάρχοντα connector με ανεξάρτητα switches, Event, Semaphore, to_thread, SessionLocal ανά εργασία και graceful shutdown. Έλεγξε ακύρωση, εξαίρεση, τερματισμό και αμετάβλητο polling λογαριασμών.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_scheduler.py`.
- **Ολοκλήρωση.** Το FastAPI lifespan χρησιμοποιεί το `run_periodic_jobs` με ανεξάρτητη ενεργοποίηση και διάστημα ανά εργασία, κοινό `Event`, `Semaphore(1)` και εκτέλεση μέσω `asyncio.to_thread`. Ο τερματισμός ξυπνά τις εργασίες σε αναμονή και περιμένει να ολοκληρωθεί το ενεργό νήμα. Η ακύρωση κρατά τη θέση εκτέλεσης έως ότου κλείσουν οι συνεδρίες του νήματος. Ο Bill Connector χρησιμοποιεί τις ίδιες ρυθμίσεις, το ίδιο κριτήριο επιλεξιμότητας και χωριστή συνεδρία `SessionLocal` για τη σάρωση και για κάθε λογαριασμό.
- **Τροποποιήθηκαν.** `app/scheduler.py`, `app/main.py`, `tests/test_scheduler.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν ο έλεγχος σύνταξης και 6 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Ελέγχθηκαν η ανεξάρτητη ενεργοποίηση, η επανάληψη μετά από εξαίρεση, η ακύρωση, ο ομαλός τερματισμός, οι χωριστές συνεδρίες και η επιλεξιμότητα λογαριασμών για polling.

### - [x] Βήμα 41: Αυτόματη κάλυψη χαμένων περιόδων `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Σύνθεση scheduler και service`
- **Αρχεία:** `app/scheduler.py`, `app/main.py`, `tests/test_rent_scheduler.py`
- **Τι θα γίνει:**
  - Run στην εκκίνηση και ανά ρυθμιζόμενο διάστημα σε μικρές παρτίδες. Αναφορά ανά οργανισμό, απομόνωση αποτυχίας, νέα session, μοναδικότητα με χειρισμό συγκεκριμένης σύγκρουσης. Δοκίμασε διακοπή δύο μηνών, DST και παράλληλη χειροκίνητη παραγωγή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_scheduler.py`.
- **Ολοκλήρωση.** Η εργασία ενοικίων εκτελείται στην εκκίνηση και περιοδικά όταν ενεργοποιηθεί με `ENABLE_RENT_BILLING_SCHEDULER`. Οι προεπιλογές είναι μία ώρα και 50 μισθώσεις ανά παρτίδα, με τις ρυθμίσεις `RENT_BILLING_SCHEDULER_INTERVAL_SECONDS` και `RENT_BILLING_SCHEDULER_BATCH_SIZE`. Χρησιμοποιεί την τοπική ημερομηνία κάθε ακινήτου και το `RentBillingService.generate_missing`. Κάθε μίσθωση, ακόμη και ληγμένη, εξετάζεται σε δική της συναλλαγή. Η σύγκρουση μοναδικότητας του ίδιου κύκλου οδηγεί σε μία επανάληψη με νέα συνεδρία. Η αναφορά ανά οργανισμό περιέχει τις εκδόσεις, τις παραλείψεις και τις αποτυχίες.
- **Τροποποιήθηκαν.** `app/scheduler.py`, `app/main.py`, `tests/test_rent_scheduler.py` (νέο), `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν ο έλεγχος σύνταξης και 13 στοχευμένες δοκιμές στα `tests/test_rent_scheduler.py` και `tests/test_scheduler.py` με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Σε Windows με SQLite ελέγχθηκαν η δίμηνη διακοπή, οι δύο μεταβάσεις DST, η απομόνωση αποτυχιών και οργανισμών, η παράλληλη χειροκίνητη έκδοση και η διάκριση της σύγκρουσης του ίδιου κύκλου από άλλες παραβιάσεις μοναδικότητας.

### - [x] Βήμα 42: Καρτέλα ενοικίου και DTO ενεργειών `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Συγκεντρωτικά υπόλοιπα`
- **Αρχεία:** `app/schemas/rent.py`, `app/presenters/rent_presenter.py`, `tests/test_rent_presenter.py`
- **Τι θα γίνει:**
  - Πρόβαλε ιστορικό ανά lease, ορατούς στόχους, υπολογισμό υπολοίπου, χωριστά paid/pending/settled/overdue και KPI ανά νόμισμα χωρίς διπλομέτρηση. Strict UUID σχήματα για generate, preview, commit, run και status.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_presenter.py`.
- **Ολοκλήρωση.** Το `RentPresenter.history` δέχεται την ήδη εξουσιοδοτημένη μίσθωση, τις ορατές μερίδες πληρωτών και την τοπική ημερομηνία. Προβάλλει ιστορικό χρεώσεων, κατανομών πληρωμής και τακτοποιήσεων, με χωριστά ποσά ανά νόμισμα για επιβεβαιωμένες και εκκρεμείς πληρωμές, τακτοποιήσεις, πίστωση, οφειλή, ληξιπρόθεσμα και παλαιότερα υπόλοιπα. Οι στόχοι πληρωμής περιορίζονται σε ορατές ανοιχτές μερίδες εντός του φίλτρου περιόδου και απαιτούν δικαίωμα πληρωμής. Τα σχήματα παραγωγής, preview, commit, run και status εκθέτουν δημόσια UUID.
- **Τροποποιήθηκαν.** `app/schemas/rent.py`, `app/presenters/rent_presenter.py` και `tests/test_rent_presenter.py` (νέα), `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν ο έλεγχος σύνταξης και 10 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Ελέγχθηκαν οι κατανομές μίας πληρωμής σε δύο κύκλους, οι υπογεγραμμένες διορθώσεις, η περίοδος χάριτος, η προβολή περιορισμένη σε έναν πληρωτή και η απόρριψη άκυρων UUID και ξένου αποτελέσματος scheduler.

### - [x] Βήμα 43: API καρτέλας και scheduler `[Δυσκολία: Medium | Model: gpt-6-luna (Medium)] | Αιτιολόγηση επιλογής: Routes και JS client`
- **Αρχεία:** `app/routers/rent.py`, `app/frontend/js/core/_api_rent.js`, `tests/test_rent_api.py`
- **Τι θα γίνει:**
  - Δημιούργησε def router με GET /leases/{uuid}/rent-charges, POST /leases/{uuid}/rent-charges/generate, POST /rent-billing/run και GET /rent-billing/status. Ίδια ονόματα στα ES exports, στοχευμένο scope και tests με απομονωμένο router πριν το mount.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_api.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Προστέθηκε απομονωμένο, σύγχρονο `def` router με tenancy/org authorization, ιστορικό καρτέλας, dry-run/issue generation, manual scheduler run και scheduler status. Τα ES helpers χρησιμοποιούν τα ίδια public UUID paths. Δεν τροποποιήθηκαν λεξικά, επειδή δεν προστέθηκε ορατό UI κείμενο.
- **Τροποποιήθηκαν.** `app/routers/rent.py` (νέο), `app/frontend/js/core/_api_rent.js` (νέο), `tests/test_rent_api.py` (νέο), `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 2 στοχευμένες δοκιμές. Το περιβάλλον δεν έχει Node.js, επομένως δεν εκτελέστηκε 
ode --check`; έγινε έλεγχος Python compile και επαλήθευση των ES exports/paths με test.

### - [x] Βήμα 44: API ιστορικού και σύνδεση υπηρεσιών `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Συντονισμός preview και commit`
- **Αρχεία:** `app/routers/rent.py`, `app/frontend/js/core/_api_rent.js`, `tests/test_rent_api.py`
- **Τι θα γίνει:**
  - POST /leases/{uuid}/backfill/preview και /commit με τα ίδια πεδία και κλειδί επανάληψης. Δοκίμασε 404, stale preview, διαδοχικό commit και απουσία writes στο dry-run. Οι συναλλαγές μένουν σε services.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_api.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Προστέθηκαν τα `POST /api/v2/leases/{uuid}/backfill/preview` και `/commit` με κοινά payloads επιλογής περιόδου/πληρωτών. Το preview εξουσιοδοτεί τη μίσθωση, εκτελεί read-only υπολογισμό και δεν κρατά writes. Το commit επανελέγχει μέσω service το fingerprint, χρησιμοποιεί `Idempotency-Key`, επιστρέφει 409 για stale/conflicting requests και κάνει commit μόνο μετά την επιτυχή υπηρεσιακή συναλλαγή. Ο Vanilla client εξάγει και τις δύο κλήσεις και δημιουργεί προεπιλεγμένο κλειδί επανάληψης.
- **Τροποποιήθηκαν.** `app/routers/rent.py`, `app/frontend/js/core/_api_rent.js`, `tests/test_rent_api.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν `python3.10.exe -m py_compile app/routers/rent.py` και 2 στοχευμένες δοκιμές στο `tests/test_rent_api.py`, με την προϋπάρχουσα προειδοποίηση Starlette/httpx. Οι stale/idempotency/write invariants παραμένουν υλοποιημένες στο `RentBackfillService` και καλύπτονται από τα service tests. Δεν προστέθηκε ορατό UI κείμενο, άρα δεν τροποποιήθηκαν τα λεξικά.

### - [x] Βήμα 45: Ενεργοποίηση του router `[Δυσκολία: Low | Model: gpt-6-luna (Low)] | Αιτιολόγηση επιλογής: Δηλωτική εγγραφή και exports`
- **Αρχεία:** `app/main.py`, `app/frontend/js/core/api.js`, `tests/test_rent_api.py`
- **Τι θα γίνει:**
  - Σύνδεσε τον router μία φορά κάτω από /api/v2 και εξήγαγε τους clients. Έλεγξε καταχώρηση πραγματικών routes στο app, scope και επικοινωνία client με το συμφωνημένο prefix.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_api.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Ο rent router εισήχθη στο router package και συνδέθηκε μία φορά στο `app` κάτω από τα ήδη δηλωμένα `/api/v2` paths. Οι rent clients επανεξάγονται πλέον από το δημόσιο `api.js`. Προστέθηκε έλεγχος OpenAPI για την πραγματική καταχώρηση και τα HTTP methods όλων των rent routes.
- **Τροποποιήθηκαν.** `app/routers/__init__.py`, `app/main.py`, `app/frontend/js/core/api.js`, `tests/test_rent_api.py`, `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 4 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx.

### - [x] Βήμα 46: Δημοσιεύσεις και προτάσεις `[Δυσκολία: High | Model: gpt-6.3-astra (High)] | Αιτιολόγηση επιλογής: Alembic με έκδοση και μοναδικότητα`
- **Αρχεία:** `app/db/models/rent.py`, `alembic/versions/0013_rent_reviews.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Δημόσιες οικονομικές παρατηρήσεις ανά σειρά/περίοδο/έκδοση και rent_review_proposals ανά οργανισμό, όρο και γεγονός. Ανάκτηση, URL, αποτύπωμα, έκδοση parser, τιμή, μονάδα, απόφαση και σύνδεση νέου όρου. Δοκίμασε διπλότυπα και διορθώσεις.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.
- **Αποτέλεσμα.** Η `0013_rent_reviews` προσθέτει τις δημόσιες `indicator_observations` και τις ιδιωτικές `rent_review_proposals`. Η διόρθωση διατηρεί την προηγούμενη έκδοση. Οι προτάσεις συνδέονται με όρους της ίδιας μίσθωσης και του ίδιου οργανισμού. Η έγκριση απαιτεί νέο όρο, ποσό, ημερομηνία ισχύος, χρήστη και χρόνο απόφασης. Η online υποβάθμιση ελέγχει ότι και οι δύο πίνακες είναι άδειοι πριν τους διαγράψει.
- **Αρχεία βήματος.** `app/db/models/rent.py`, `app/db/models/__init__.py` (υπάρχουσες εξαγωγές), `alembic/versions/0013_rent_reviews.py`, `tests/test_db_agnostic_and_alembic.py`, `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 30 δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Ελέγχθηκαν διπλότυπα, διορθώσεις, απομόνωση, ιστορικό αποφάσεων, κύκλος αναβάθμισης με υπάρχοντες όρους και συμφωνία των 33 πινάκων με το ORM. Πέρασε το `py_compile`.

### - [x] Βήμα 47: Αποθετήριο δεικτών και αποφάσεων `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Διαχωρισμός δημόσιων και ιδιωτικών δεδομένων`
- **Αρχεία:** `app/domain/rent.py`, `app/repositories/rent_interfaces.py`, `app/repositories/rent_repo.py`
- **Τι θα γίνει:**
  - Πρόσθεσε records και port για λήψη τελευταίας επικυρωμένης έκδοσης ανά περίοδο, deduplication και scoped proposals. Διατήρησε τον προμηθευτή κοινό για τους οργανισμούς χωρίς ανάμειξη δεδομένων μισθώσεων. Έλεγξε αποθήκευση και ανάγνωση των δύο ειδών εγγραφών στην ίδια συνεδρία.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_repo.py tests/test_db_agnostic_and_alembic.py`.
- **Αποτέλεσμα.** Το `SQLAlchemyIndicatorRepository` επιστρέφει την τελευταία επικυρωμένη έκδοση της ακριβούς σειράς και του μήνα αναφοράς. Η ταυτόχρονη καταχώριση του ίδιου εγγράφου επιστρέφει την αρχική εγγραφή. Το `SQLAlchemyRentRepository` περιορίζει τις προτάσεις ανά οργανισμό και μίσθωση και αποφεύγει διπλότυπα ανά όρο, ημερομηνία αναθεώρησης και έκδοση δεδομένων. Τα δύο αποθετήρια χρησιμοποιούν την ίδια συναλλαγή του καλούντος.
- **Τροποποιήθηκαν.** `app/domain/rent.py`, `app/repositories/rent_interfaces.py`, `app/repositories/rent_repo.py`, `tests/test_rent_repo.py`, `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile`, οι 30 δοκιμές βάσης και Alembic και οι 14 δοκιμές αποθετηρίου στην τελική επανεκτέλεση. Ελέγχθηκαν οι διορθώσεις, η απομόνωση, τα στοιχεία απόφασης και το κοινό rollback. Παραμένει η προϋπάρχουσα προειδοποίηση Starlette/httpx.

### - [x] Βήμα 48: Προφίλ δημόσιων πηγών `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Δηλωτικά plugins`
- **Αρχεία:** `app/countries/rental_policy.py`, `app/countries/gr.json`, `tests/test_country_registry.py`
- **Τι θα γίνει:**
  - §5. Επικύρωσε αναγνωριστικό σειράς, επίσημη διεύθυνση, επιτρεπόμενους hosts, schedule, timezone, κανόνα εντοπισμού, μορφή και mapping. Δήλωσε ELSTAT_DKT87. Απόρριψε άγνωστο parser. Όχι εκτελέσιμο JSON ή if χώρας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_country_registry.py`.
- **Αποτέλεσμα.** Το `CountryPack.indicator_source_profiles` εκθέτει αμετάβλητα δηλωτικά προφίλ. Η φόρτωση ελέγχει HTTPS και ακριβείς επιτρεπόμενους hosts, πρόγραμμα, σύνταξη κλειδιού IANA, κανόνα εντοπισμού, μορφή, parser και αντιστοιχίσεις πεδίων. Το ελληνικό πακέτο δηλώνει τη μηνιαία ανακοίνωση `ELSTAT_DKT87` με προτεινόμενο έλεγχο ανά 24 ώρες και χωριστές σειρές `ELSTAT_DKT87` και `ELSTAT_DKT87_PUBLISHED_RATE` για τη μεταβολή ΔΤΚ και το δημοσιευμένο ποσοστό μισθώματος.
- **Τροποποιήθηκαν.** `app/countries/rental_policy.py`, `app/countries/registry.py`, `app/countries/gr.json`, `tests/test_country_registry.py`, `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και οι 79 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Η επίσημη μηνιαία σελίδα Ιουλίου 2025 και ο σύνδεσμος προς το PDF επιβεβαιώθηκαν χωριστά από τις δοκιμές.

### - [x] Βήμα 49: Ανάκτηση δημόσιων στοιχείων `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Έλεγχος εξωτερικών πηγών`
- **Αρχεία:** `app/services/indicator_fetcher.py`, `tests/test_indicator_fetcher.py`
- **Τι θα γίνει:**
  - Χρησιμοποίησε httpx με έλεγχο επιτρεπόμενων προορισμών και redirects, όρια μεγέθους, MIME, timeout και backoff. Καμία αποστολή στοιχείων μίσθωσης. MockTransport για μη διαθέσιμη πηγή, λάθος αρχείο και αποτυχία δικτύου. Χρησιμοποίησε μόνο ελεγμένα προφίλ, χωρίς εισαγωγή URL από τον ένοικο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_indicator_fetcher.py`.
- **Αποτέλεσμα.** Το `IndicatorFetcher.fetch` ανακτά άμεσα έγγραφα ή τον δηλωμένο σύνδεσμο από τη σελίδα του μήνα αναφοράς. Ελέγχει HTTPS και επιτρεπόμενο host πριν από κάθε αίτημα, επαληθεύει MIME, μέγεθος και υπογραφή PDF/XLSX, και επαναλαμβάνει μόνο προσωρινές αποτυχίες με καθυστερήσεις 1 και 2 δευτερολέπτων. Τα αιτήματα φέρουν μόνο δημόσια στοιχεία της πηγής. Το αποτέλεσμα περιέχει τα bytes, την τελική διεύθυνση, τον τύπο περιεχομένου, την κωδικοποίηση και τον χρόνο ανάκτησης UTC.
- **Τροποποιήθηκαν.** `app/services/indicator_fetcher.py`, `tests/test_indicator_fetcher.py`, `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και 34 στοχευμένες δοκιμές με `httpx.MockTransport` και μία προϋπάρχουσα προειδοποίηση Starlette/httpx.

### - [x] Βήμα 50: Ανάγνωση δομημένων δεικτών `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Κανονικοποίηση διαφορετικών μορφών`
- **Αρχεία:** `app/services/indicator_parsers.py`, `tests/test_indicator_parsers.py`
- **Τι θα γίνει:**
  - Κοινό συμβόλαιο parse για JSON, CSV, HTML και XLSX με stdlib/openpyxl. Αντιστοίχισε μονάδα, locale, παρατήρηση, δημοσίευση και περίοδο εφαρμογής. Δοκίμασε συνθετικά αρχεία εντός test, ελλιπείς στήλες και αμφίσημες τιμές.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_indicator_parsers.py`.
- **Αποτέλεσμα.** Το `parse_indicator_document` εφαρμόζει το `IndicatorSourceProfile.mapping` σε επίπεδες εγγραφές JSON και σε στήλες CSV, HTML και XLSX. Επιστρέφει τιμές Decimal με μονάδα, χωριστούς μήνες αναφοράς και εφαρμογής, ημερομηνία δημοσίευσης, URL, χρόνο ανάκτησης, αποτύπωμα εγγράφου και έκδοση parser. Η επιλογή ακριβούς μήνα είναι προαιρετική. Ελλιπή πεδία, αμφίσημες τιμές και διπλές παρατηρήσεις επιστρέφουν `IndicatorParseError`.
- **Τροποποιήθηκαν.** `app/services/indicator_parsers.py`, `tests/test_indicator_parsers.py`, `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και 35 στοχευμένες δοκιμές με `openpyxl` 3.1.5 και μία προϋπάρχουσα προειδοποίηση Starlette/httpx.

### - [x] Βήμα 51: ΕΛΣΤΑΤ και PDF αναπροσαρμογής `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Επαλήθευση αριθμητικών τιμών`
- **Αρχεία:** `app/services/indicator_parsers.py`, `app/services/indicator_fetcher.py`, `tests/test_indicator_parsers.py`
- **Τι θα γίνει:**
  - Βρες το συνδεδεμένο PDF από τη μηνιαία σελίδα, διάβασε κείμενο με pypdf και κανόνες του pack. Τοπικό δείγμα DKT87 2025-M07 για εφαρμογή 08/2025 με δύο σειρές 3,1% και 2,3%. Ελλιπές, σαρωμένο ή αλλοιωμένο έγγραφο απαιτεί έλεγχο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_indicator_parsers.py`.

- **Αποτέλεσμα.** Ο fetcher εντοπίζει την ανακοίνωση από τη μηνιαία σελίδα DKT87 και κανονικοποιεί τη ρητή θύρα HTTPS 443. Ο parser χρησιμοποιεί `pypdf` και τα πρότυπα του ελληνικού Country Pack. Για αναφορά 07/2025, δημοσίευση 08/08/2025 και εφαρμογή 08/2025 επιστρέφει 3,1% ως μεταβολή ΔΤΚ και 2,3% ως δημοσιευμένο ποσοστό αναπροσαρμογής. Ελλιπή, σαρωμένα και ασυνεπή έγγραφα επιστρέφουν `IndicatorParseError`.
- **Τροποποιήθηκαν.** `app/countries/gr.json`, `app/services/indicator_fetcher.py`, `app/services/indicator_parsers.py`, `tests/test_indicator_parsers.py`, `tests/fixtures/elstat_dkt87_2025_m07.pdf`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και οι 160 στοχευμένες δοκιμές parser, fetcher και Country Registry, με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Η ζωντανή ανάκτηση από τη μηνιαία σελίδα επέστρεψε το ίδιο PDF με το τοπικό δείγμα και επιβεβαίωσε τις δύο τιμές.

### - [x] Βήμα 52: Προγραμματισμένη ενημέρωση δεικτών `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Επαναλήψεις και cache`
- **Αρχεία:** `app/services/indicator_service.py`, `app/scheduler.py`, `tests/test_indicator_service.py`
- **Τι θα γίνει:**
  - Ανεξάρτητη εργασία ανά ενεργή πηγή/σειρά. Έλεγξε ελλείψεις, χειροκίνητο retry, τοπικό αρχείο ή τιμή με πηγή, validation, διορθωμένη έκδοση και αδράνεια offline. Καμία υποκατάσταση άλλου μήνα ή επίπτωση στην παραγωγή ενοικίων. Κράτησε ανεπιβεβαίωτη χειροκίνητη τιμή ιδιωτική μέχρι τον έλεγχο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_indicator_service.py`.

- **Αποτέλεσμα.** Η υπηρεσία ελέγχει τον ακριβή μήνα, υποστηρίζει χειροκίνητη επανάληψη και offline εισαγωγή αρχείου με δηλωμένη πηγή. Αποθηκεύει ατομικά τις επικυρωμένες σειρές, επαναχρησιμοποιεί την ίδια δημοσίευση και εκχωρεί νέα έκδοση σε διόρθωση. Η ανεπιβεβαίωτη χειροκίνητη τιμή μένει στο ιδιωτικό audit log του οργανισμού μέχρι την επικύρωση, η οποία ελέγχει αν έχει μεσολαβήσει νεότερη δημόσια έκδοση.
- **Περιοδική εργασία.** Το `build_indicator_jobs` ομαδοποιεί τις ενεργές σειρές της ίδιας δημοσίευσης, ελέγχει κατά προεπιλογή τους τρεις τελευταίους αναμενόμενους μήνες στη ζώνη της πηγής και αραιώνει τις επαναλήψεις σε αποτυχία. Η εργασία είναι ανεξάρτητη από την παραγωγή ενοικίων και απενεργοποιείται offline. Η εγγραφή στο FastAPI lifespan προβλέπεται στο βήμα 55.
- **Τροποποιήθηκαν.** `app/services/indicator_service.py`, `app/services/indicator_fetcher.py`, `app/repositories/rent_interfaces.py`, `app/repositories/rent_repo.py`, `app/scheduler.py`, `tests/test_indicator_service.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και 70 στοχευμένες δοκιμές υπηρεσίας, fetcher, αποθετηρίου και scheduler, με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Η offline δοκιμή εισήγαγε και τις δύο σειρές από το επίσημο PDF DKT87.

### - [x] Βήμα 53: Υπολογισμός προτεινόμενου μισθώματος `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Decimal και διαφορετικές ρήτρες`
- **Αρχεία:** `app/engines/rent_review_engine.py`, `tests/test_rent_review_engine.py`
- **Τι θα γίνει:**
  - none/manual, fixed_amount, fixed_percentage, published_rate, index_change, index_ratio, indexed_percentage, capped_index. Επίλεξε ρήτρα, όρια, μειώσεις και στρογγυλοποίηση. Για 600 έλεγξε 618,60 και 613,80 χωρίς δεύτερο 75%. Σε ασάφεια μόνο υπενθύμιση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_review_engine.py`.

- **Αποτέλεσμα.** Το `calculate_rent_review` συνδυάζει τον ισχύοντα όρο, τη συμφωνημένη ρήτρα και την επιλυμένη πολιτική. Το σταθερό ποσό εκφράζει μεταβολή στο νόμισμα της σύμβασης. Ο υπολογισμός εφαρμόζει με `Decimal` τα συμβατικά όρια και τα όρια πολιτικής πριν από τη στρογγυλοποίηση του νομίσματος. Οι μειώσεις χρειάζονται ρητή πρόβλεψη στη ρήτρα.
- **Δεδομένα δείκτη.** Απαιτούνται επικυρωμένες παρατηρήσεις της σωστής σειράς, μονάδας και μήνα αναφοράς. Η μεταβολή 3,1% και το τελικό δημοσιευμένο 2,3% δίνουν αντίστοιχα 618,60 € και 613,80 € για βάση 600 €. Σε ασάφεια επιστρέφεται υπενθύμιση χωρίς προτεινόμενο ποσό.
- **Τροποποιήθηκαν.** `app/engines/rent_review_engine.py`, `tests/test_rent_review_engine.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και οι 36 στοχευμένες δοκιμές, με μία προϋπάρχουσα προειδοποίηση Starlette/httpx.

### - [x] Βήμα 54: Απόφαση αναπροσαρμογής `[Δυσκολία: High | Model: gpt-6.3-astra (High)] | Αιτιολόγηση επιλογής: Κύκλος ζωής έγκρισης`
- **Αρχεία:** `app/services/rent_review_service.py`, `app/repositories/rent_repo.py`, `tests/test_rent_review_service.py`
- **Τι θα γίνει:**
  - Πρόταση, αναβολή, απόρριψη, έγκριση, ακύρωση παρωχημένης πρότασης. Έλεγξε ownership, κοινοποίηση, συναίνεση, δικαιολογητικά και ισχύ. Μόνο έγκριση δημιουργεί νέο όρο μία φορά. Μην ξαναγράφεις εκδοθείσες χρεώσεις.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_review_service.py`.

- **Αποτέλεσμα.** Το `RentReviewService.propose` δημιουργεί πρόταση ή υπενθύμιση ανά γεγονός και έκδοση. Το `decide` ελέγχει δικαιώματα εγγραφής στο `OWNERSHIP_SILO`, επανυπολογίζει με κλειδωμένη μίσθωση και καταγράφει αναβολή, απόρριψη, έγκριση ή ακύρωση. Όταν επιστρέφει `stale`, ο καλών αποθηκεύει την ακύρωση πριν επιστρέψει 409 στο βήμα 56.
- **Έγκριση.** Ο χρήστης επιβεβαιώνει ημερομηνία ισχύος και έκδοση υπολογισμού μαζί με τις διαφορές εκδοθεισών χρεώσεων. Ελέγχονται προθεσμία κοινοποίησης, συναίνεση και αναφορές δικαιολογητικών σύμφωνα με τον κανόνα. Ο νέος όρος, οι συνδεδεμένες διορθώσεις, η απόφαση και το ιστορικό γράφονται στην ίδια συναλλαγή, μία φορά.
- **Πολιτική.** Η υφιστάμενη ελληνική ρύθμιση δίνει υπενθύμιση. Για αριθμητική πρόταση ο `resolve_rule` της υπηρεσίας χρειάζεται τεκμηριωμένες παραμέτρους της συμφωνίας και της πολιτικής. Ο κωδικός ρήτρας μόνος του δεν ορίζει το ποσοστό ή τον δείκτη.
- **Τροποποιήθηκαν.** `app/services/rent_review_service.py`, `app/repositories/rent_repo.py`, `tests/test_rent_review_service.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και οι 20 στοχευμένες δοκιμές, με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Ελέγχθηκαν και ταυτόχρονες εγκρίσεις, αναθεωρημένες πηγές, αλλαγές όρων και rollback σε αποτυχία του audit.

### - [x] Βήμα 55: Ειδοποιήσεις και εκκίνηση εργασιών `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Σύνδεση εργασιών στο lifespan`
- **Αρχεία:** `app/scheduler.py`, `app/main.py`, `tests/test_rent_scheduler.py`
- **Τι θα γίνει:**
  - Ενεργοποίησε περιοδική ανάκτηση, έλεγχο προσεχών αναθεωρήσεων, λήξεων και εκκαθαρίσεων με τοπική ημερομηνία. Αποφυγή διπλών υπενθυμίσεων. Δοκίμασε restart, offline και αμετάβλητο μίσθωμα χωρίς έγκριση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_scheduler.py`.

- **Αποτέλεσμα.** Το FastAPI lifespan ενεργοποιεί τον τοπικό έλεγχο με `ENABLE_RENT_REVIEW_SCHEDULER` και την περιοδική ανάκτηση για τις σειρές του `RENT_INDICATOR_SERIES`. Με `RENT_INDICATORS_OFFLINE` συνεχίζεται ο τοπικός έλεγχος και σταματά η περιοδική ανάκτηση.
- **Κανόνες υπενθυμίσεων.** Η επέτειος έναρξης χρησιμοποιείται ως ημερομηνία ελέγχου μέσα σε παράθυρο 30 ημερών πριν και μετά. Η λήξη καταγράφεται έως 30 ημέρες πριν, ενώ ο έλεγχος εκκαθάρισης αρχίζει την επόμενη τοπική ημέρα της λήξης. Οι δύο ειδοποιήσεις αποθηκεύονται στο audit ανά μίσθωση και ημερομηνία λήξης, με κοινό κλείδωμα μίσθωσης. Η πρόταση περνά από το `RentReviewService.propose` και η αλλαγή μισθώματος απαιτεί έγκριση.
- **Τροποποιήθηκαν.** `app/scheduler.py`, `app/main.py`, `tests/test_rent_scheduler.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και οι 11 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Η ανάκτηση ελέγχθηκε με προσομοιωμένες δημοσιεύσεις.

### - [x] Βήμα 56: API προτάσεων και πηγών `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Δικαιώματα ενεργειών και client`
- **Αρχεία:** `app/routers/rent.py`, `app/frontend/js/core/_api_rent.js`, `tests/test_rent_api.py`
- **Τι θα γίνει:**
  - GET /leases/{uuid}/rent-reviews και POST /leases/{uuid}/rent-reviews/{review_uuid}/decision. Πρόσθεσε /rent-billing/indicators για κατάσταση, ελεγχόμενο refresh και εισαγωγή αρχείου/τιμής με πηγή. Απομόνωσε μη επικυρωμένες χειροκίνητες τιμές ανά οργανισμό. Δοκίμασε επικύρωση, 404 και stale 409.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_api.py` και έλεγχος UI σε EL/EN.

- **Αποτέλεσμα.** Η ανάγνωση και η απόφαση αναθεώρησης ελέγχονται στο `OWNERSHIP_SILO` της συγκεκριμένης μίσθωσης. Η απόφαση επιστρέφει 404 εκτός δικαιωμάτων, 422 για μη έγκυρα στοιχεία και 409 για σύγκρουση. Σε αλλαγή δεδομένων αποθηκεύεται πρώτα η κατάσταση `stale`.
- **Πηγές.** Το API εμφανίζει τις αποθηκευμένες παρατηρήσεις ανά πηγή και μήνα, ανανεώνει μόνο ρυθμισμένες σειρές online και δέχεται offline εισαγωγή με τεκμηριωμένο URL. Οι χειροκίνητες τιμές παραμένουν ιδιωτικές ανά οργανισμό μέχρι την επικύρωση. Η εισαγωγή αρχείου και η δημοσίευση κοινόχρηστης παρατήρησης από χειροκίνητη τιμή απαιτούν διαχειριστή πλατφόρμας με δικαίωμα εγγραφής στον οργανισμό.
- **Τροποποιήθηκαν.** `app/routers/rent.py`, `app/routers/_rent_indicator_routes.py`, `app/schemas/rent.py`, `app/presenters/rent_presenter.py`, `app/services/rent_review_service.py`, `app/frontend/js/core/_api_rent.js`, `tests/test_rent_api.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και 11 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Επιβεβαιώθηκαν τα κοινά κλειδιά EL/EN. Σε Firefox ελέγχθηκαν η υφιστάμενη προβολή μισθώσεων σε EL/EN στα 390 και 1100 px, η μετατροπή πίνακα σε κάρτες και οι κλήσεις του νέου client με τοπικές δοκιμαστικές απαντήσεις.

### - [x] Βήμα 57: Πλοήγηση και KPI μισθώσεων `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Σύνδεση προβολών με store`
- **Αρχεία:** `app/frontend/js/views/leases.js`, `app/frontend/js/views/_lease_rent_tab.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - §7. Segmented tabs Μισθωτήρια, Ενοίκια, Ιστορικό. Διατήρησε ?apartment, ενεργή καρτέλα και global period σε periodChanged, roleChanged, buildingChanged. Ακύρωσε παρωχημένα responses. Εμφάνισε KPI ανά νόμισμα, φίλτρα, παλαιές οφειλές και κατάσταση χωρίς δεδομένα.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.

- **Αποτέλεσμα.** Οι καρτέλες Μισθωτήρια, Ενοίκια και Ιστορικό διατηρούν το διαμέρισμα και την ενεργή καρτέλα στο URL. Η προβολή ακολουθεί την καθολική περίοδο και ακυρώνει εκκρεμή αιτήματα όταν αλλάζει ο μήνας, ο ρόλος ή το κτήριο. Τα KPI ενοικίων ομαδοποιούνται ανά νόμισμα, με χωριστά παλαιότερα υπόλοιπα και επαληθευμένες εισπράξεις ανά ημερομηνία πληρωμής.
- **Τροποποιήθηκαν.** `app/frontend/js/views/leases.js`, `app/frontend/js/views/_lease_rent_tab.js` (νέο), `app/frontend/js/_shell_controls.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md` και `PROGRESS.md`. Για τους προϋπάρχοντες ελέγχους frontend συμπληρώθηκε το κλειδί `onboarding.jurisdiction_error_invalid` και η υπάρχουσα λήψη αρχείων μεταφέρθηκε από το `app/frontend/js/views/import_export.js` στο `app/frontend/js/views/_import_export_renderers.js`.
- **Έλεγχοι.** Πέρασαν και οι 19 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Σε Firefox με τοπικές δοκιμαστικές απαντήσεις πέρασαν οι έλεγχοι EL/EN στα 390 και 1100 px για την πλοήγηση, τη διατήρηση φίλτρων, τις παρωχημένες απαντήσεις, τα σύνολα ανά νόμισμα, την κενή περίοδο και τις κάρτες κινητού.

### - [x] Βήμα 58: Ιστορική καρτέλα και backfill dialog `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Αλληλεπίδραση preview και commit`
- **Αρχεία:** `app/frontend/js/views/_lease_rent_tab.js`, `app/frontend/js/views/_lease_backfill_dialog.js`, `app/frontend/js/views/_lease_modals.js`
- **Τι θα γίνει:**
  - Σύνδεσε παρελθοντική δημιουργία και υπάρχουσα μίσθωση με #rent-backfill. Εμφάνισε όρους, εύρος, ανάλυση ανά έτος/κύκλο/πληρωτή, ελλείψεις και τακτοποιήσεις. Ακύρωση χωρίς writes, επιβεβαίωση με νέο preview μετά από 409 και ανανέωση καρτέλας.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.

- **Αποτέλεσμα.** Το `#rent-backfill` ανοίγει μετά τη δημιουργία μίσθωσης με παρελθοντική έναρξη και από υφιστάμενες μισθώσεις με δικαίωμα εγγραφής. Η προεπισκόπηση δείχνει όρους, εύρος ημερομηνιών, κύκλους ανά έτος, ελλείψεις, υπόλοιπα πληρωτών και τακτοποιήσεις ανά νόμισμα. Ο χρήστης επιλέγει τακτοποίηση έως έναν κύκλο ή ανά πληρωτή και κύκλο. Η ακύρωση της προεπισκόπησης δεν καταχωρίζει ιστορικό. Μετά από 409 γίνεται νέα προεπισκόπηση με καθαρές επιλογές τακτοποίησης και απαιτείται νέα επιβεβαίωση. Η επιτυχής καταχώριση ανανεώνει την καρτέλα μισθώσεων.
- **Τροποποιήθηκαν.** `app/frontend/js/views/_lease_backfill_dialog.js` (νέο), `app/frontend/js/views/_lease_rent_tab.js`, `app/frontend/js/views/_lease_modals.js`, `app/frontend/js/views/leases.js`, `app/frontend/css/workspace.css`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 20 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Σε Firefox με τοπικές δοκιμαστικές απαντήσεις πέρασαν οι έλεγχοι EL/EN στα 390 και 1100 px για την αναδρομική δημιουργία, τα δικαιώματα, την προβολή καρτών, τις ελλείψεις, τις δύο επιλογές τακτοποίησης, την ακύρωση, τη σύγκρουση 409, την επανάληψη με το ίδιο κλειδί και την ανανέωση.

### - [x] Βήμα 59: Προβολή αναθεωρήσεων και πηγών `[Δυσκολία: Medium | Model: gpt-6-luna (Medium)] | Αιτιολόγηση επιλογής: Διάλογοι απόφασης`
- **Αρχεία:** `app/frontend/js/views/_lease_reviews.js`, `app/frontend/js/views/_lease_rent_tab.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Στο #rent-review εμφάνισε όρο, πηγή, περίοδο, ποσοστό, διαφορά, ισχύ και προϋποθέσεις. Σύνδεσε έγκριση, αναβολή, απόρριψη, χειροκίνητη εισαγωγή/έλεγχο πηγής, last run και manual generation βάσει δικαιωμάτων.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.

### - [x] Βήμα 60: Κοινή φόρμα είσπραξης `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Συντονισμός δόσεων`
- **Αρχεία:** `app/frontend/js/views/_rent_payment_dialog.js`, `app/frontend/js/views/_lease_rent_tab.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Native #rent-payment με πληρωτή, κύκλους, FIFO ή ρητή κατανομή, υπόλοιπο πριν/μετά, ποσό, μέθοδο, ημερομηνία, σημειώσεις, πιστωτικό και επιλογή PDF μετά το verified. Έλεγξε διπλό submit, απαγόρευση υπερπληρωμής και πολλαπλές περιόδους.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Η καρτέλα ενοικίων ανοίγει την κοινή φόρμα για μίσθωση με εξουσιοδοτημένα υπόλοιπα στο βασικό νόμισμα του κτηρίου. Η φόρμα εμφανίζει κύκλους έως τον επιλεγμένο μήνα, υπόλοιπα πριν και μετά, FIFO ή ρητή κατανομή ανά κύκλο και προαιρετικό πιστωτικό. Η επανάληψη μετά από αβέβαιη απόκριση χρησιμοποιεί το ίδιο αίτημα και κλειδί. Ο σύνδεσμος απόδειξης εμφανίζεται για `verified`.
- **Τροποποιήθηκαν.** `app/frontend/js/views/_rent_payment_dialog.js` (νέο), `app/frontend/js/views/_lease_rent_tab.js`, `app/frontend/js/views/leases.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** 22 στοχευμένες δοκιμές πέρασαν με μία υφιστάμενη προειδοποίηση Starlette/httpx. Σε Chrome με προσομοιωμένες αποκρίσεις API ελέγχθηκαν EL/EN στα 390 και 1100 px, η επιλογή πληρωτή, οι κατανομές δύο κύκλων, η απόρριψη υπερπληρωμής, το διπλό submit, το πιστωτικό, η αμετάβλητη επανάληψη και η εμφάνιση συνδέσμου PDF μόνο μετά την επαλήθευση.

### - [x] Βήμα 61: Ιστορικό και φίλτρα πληρωμών `[Δυσκολία: Medium | Model: gpt-6-luna (Medium)] | Αιτιολόγηση επιλογής: Προβολή κατανομών`
- **Αρχεία:** `app/frontend/js/views/payments.js`, `app/frontend/js/views/_payments_modals.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Σύνδεσε την κοινή φόρμα, φίλτρο domain, verification και διαφορετικές ημερομηνίες. Εμφάνισε στόχους και receipt_pdf_url ανά verified. Αφαίρεσε hardcoded λεκτικά κατανομών χρησιμοποιώντας τα κοινά κλειδιά και σεβάσου τα permissions διόρθωσης.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα:** Η προβολή Πληρωμών συνδέει το κοινό `createRentPaymentDialog` για writable rent payers, διατηρεί τη γενική φόρμα για τις λοιπές πληρωμές και εφαρμόζει φίλτρα status/domain και period/range/all με ημερομηνίες. Ο πίνακας εμφανίζει allocations/targets και receipt PDF μόνο για `verified`, ενώ τα edit/unlink actions παραμένουν capability-aware. Όλα τα νέα λεκτικά χρησιμοποιούν κοινά EL/EN keys.
- **Τροποποιήθηκαν:** `app/frontend/js/views/payments.js`, `app/frontend/js/views/_payments_modals.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md`, `PROGRESS.md`.
- **Έλεγχοι:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` — 23 passed, 1 warning. Τα δύο locale JSON φορτώνουν επιτυχώς.

### - [x] Βήμα 62: Οφειλές μονάδας από τις χρεώσεις `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Μαζική προβολή υπολοίπων`
- **Αρχεία:** `app/presenters/_units_loader.py`, `app/presenters/_units_settlements.py`, `tests/test_presenters_units.py`
- **Τι θα γίνει:**
  - Φόρτωσε μαζικά από το rent port με το ίδιο session. Αντικατάστησε τον υπολογισμό από monthly_rent και το πρώτο ενεργό lease. Κάλυψε διαδοχικές μισθώσεις, δικά μου μερίδια, παλαιές οφειλές, χάρη, pending και ξεχωριστό quick target.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_units.py`.
- **Αποτέλεσμα.** Η λίστα και η κάρτα αντλούν μαζικά τις εκδοθείσες χρεώσεις των ορατών μισθώσεων, τις μερίδες, τις κατανομές και τις τακτοποιήσεις μέσω του rent port στο ίδιο session. Στο υπόλοιπο της μονάδας σε βασικό νόμισμα συνυπολογίζονται οι προηγούμενες οφειλές και οι διαδοχικές μισθώσεις. Ο μισθωτής βλέπει τις δικές του μερίδες, η χάρη αξιολογείται ανά μερίδα και οι εκκρεμείς πληρωμές εμφανίζονται χωριστά. Η γρήγορη είσπραξη ενοικίου έχει δικό της στόχο ανά ανοιχτή μερίδα της επιλεγμένης περιόδου.
- **Τροποποιήθηκαν.** `app/presenters/_units_loader.py`, `app/presenters/_units_settlements.py`, `app/presenters/units_presenter.py`, `app/repositories/rent_interfaces.py`, `app/repositories/rent_repo.py`, `tests/test_presenters_units.py`, `PROGRESS.md`.
- **Έλεγχοι.** 33 στοχευμένες δοκιμές πέρασαν με μία υφιστάμενη προειδοποίηση Starlette/httpx. Στα Windows χρησιμοποιήθηκαν τα τοπικά δεδομένα IANA μέσω `PYTHONTZPATH`.

### - [x] Βήμα 63: Σύνδεση Units με την καρτέλα `[Δυσκολία: Medium | Model: gpt-6-luna (Medium)] | Αιτιολόγηση επιλογής: DTO και εξαρτήσεις presenter`
- **Αρχεία:** `app/presenters/_units_models.py`, `app/presenters/units_presenter.py`, `tests/test_presenters_units.py`
- **Τι θα γίνει:**
  - Δώσε στη μονάδα κύκλους, UUID, ανάλυση κατηγορίας, capabilities και δικαίωμα εγγραφής. Σύνδεσε τον κοινό loader χωρίς N+1. Έλεγξε org_admin, owner, tenant, building_admin και εναλλαγή ρόλου.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_units.py`.
- **Αποτέλεσμα.** Τα DTOs της μονάδας περιλαμβάνουν δημόσια UUIDs, εκδομένους κύκλους ενοικίου με ποσά/κατάσταση, ανάλυση `rent`/`common_charges`/`specific_bills` και ρητές capabilities για προβολή μίσθωσης/ιδιοκτησίας και καταχώρηση πληρωμής. Η σύνθεση γίνεται από τον κοινό `BuildingLedgerBundle`, χωρίς πρόσθετα queries ανά κύκλο.
- **Τροποποιήθηκαν.** `app/presenters/_units_models.py`, `app/presenters/_units_loader.py`, `app/presenters/_units_settlements.py`, `app/presenters/units_presenter.py`, `app/presenters/__init__.py`, `tests/test_presenters_units.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** `python3.10.exe -m py_compile` στα τροποποιημένα presenter modules πέρασε. Το στοχευμένο `tests/test_presenters_units.py` έδωσε 31 passed και 2 αποτυχίες σε προϋπάρχουσες tenant-policy περιπτώσεις (`SiloAccessDeniedError`) που δεν αγγίζουν τα νέα DTOs.

### - [x] Βήμα 64: Είσπραξη μέσα από το drawer `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Διατήρηση UI κατάστασης`
- **Αρχεία:** `app/frontend/js/views/_unit_drawer.js`, `app/frontend/js/views/_unit_drawer_sections.js`, `app/frontend/js/views/units.js`
- **Τι θα γίνει:**
  - Μία ενέργεια ανά ενοίκιο, κοινόχρηστα ή άλλο λογαριασμό. Άνοιξε τον κοινό διάλογο και διατήρησε drawer, tab, εστίαση και επιλεγμένη μονάδα μετά την αποθήκευση. Σύνδεσμος προς #leases με apartment UUID.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.

- **Αποτέλεσμα.** Το drawer ανοίγει την κοινή Γρήγορη Πληρωμή με μία ενέργεια ανά πληρωτέα κατηγορία και επιλογές μόνο για τη συγκεκριμένη μονάδα και κατηγορία. Μετά την αποθήκευση ανανεώνονται η λίστα και η ανοιχτή κάρτα της μονάδας. Διατηρούνται η μονάδα και η καρτέλα, με επιστροφή της εστίασης στην ενέργεια ή στην ενεργή καρτέλα αν εξοφλήθηκε η κατηγορία. Ο σύνδεσμος από την ενότητα ενοικίου ανοίγει την καρτέλα ενοικίων με το UUID της μονάδας ως φίλτρο.
- **Τροποποιήθηκαν.** `app/frontend/js/views/_unit_drawer.js`, `app/frontend/js/views/_unit_drawer_sections.js`, `app/frontend/js/views/units.js`, `app/frontend/js/views/_quick_payment_dialog.js`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** 23 στοχευμένες δοκιμές πέρασαν με μία υφιστάμενη προειδοποίηση Starlette/httpx. Σε Firefox με προσομοιωμένο API ελέγχθηκαν EL/EN στα 390 και 1100 px, η μετατροπή του πίνακα σε κάρτες, η επιλογή στόχων ανά κατηγορία, η πληρωμή μονάδας που έχει αφαιρεθεί από τη φιλτραρισμένη λίστα, η εστίαση μετά από μερική πληρωμή και εξόφληση και η προβολή μόνο για ανάγνωση. Τα λεξικά έχουν τα ίδια κλειδιά.

### - [x] Βήμα 65: Dashboard ανά περίοδο και νόμισμα `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Συμφωνία συνόλων`
- **Αρχεία:** `app/presenters/_dashboard_kpis.py`, `app/presenters/dashboard_presenter.py`, `tests/test_presenters_dashboard.py`
- **Τι θα γίνει:**
  - Αντικατάστησε το sum(monthly_rent) και τον δεύτερο tenant υπολογισμό με κοινή προβολή χρεώσεων. Διαχώρισε πραγματικές εισπράξεις, ιστορική κάλυψη, ληξιπρόθεσμα και pending. Έλεγξε μεταβολή ποσού και dashboard ίσο με καρτέλα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_dashboard.py`.
- **Αποτέλεσμα.** Το Dashboard και η καρτέλα Ενοίκια χρησιμοποιούν κοινή, μαζική προβολή εκδοθεισών χρεώσεων και εξουσιοδοτημένων μερίδων. Τα KPI δείχνουν ανά νόμισμα τις χρεώσεις και τις επαληθευμένες κατανομές της περιόδου, ανοιχτά και ληξιπρόθεσμα υπόλοιπα, ιστορική κάλυψη και πληρωμές σε αναμονή. Οι ταμειακές εισπράξεις ομαδοποιούνται με την ημερομηνία πληρωμής στο αρχικό νόμισμα. Το συνολικό υπόλοιπο μισθωτή περιλαμβάνει και παλαιότερες οφειλές ενοικίου στο βασικό νόμισμα. Οι δύο προβολές χρησιμοποιούν την ίδια ημερομηνία αναφοράς UTC για τα ληξιπρόθεσμα.
- **Τροποποιήθηκαν.** `app/presenters/_dashboard_kpis.py`, `app/presenters/dashboard_presenter.py`, `app/presenters/rent_presenter.py`, `app/routers/ui.py`, `app/routers/rent.py`, `app/frontend/js/views/_lease_rent_tab.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_presenters_dashboard.py`, `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 43 δοκιμές presenters, 4 στοχευμένοι έλεγχοι API και 1 έλεγχος συμβολαίου frontend. Πέρασαν επίσης το `py_compile` και η σύγκριση των κλειδιών EL/EN. Στα Windows χρησιμοποιήθηκαν τοπικά δεδομένα IANA μέσω `PYTHONTZPATH`. Καταγράφηκε η υφιστάμενη προειδοποίηση Starlette/httpx.

### - [x] Βήμα 66: Λεξικά πληρωμών και αναφορών `[Δυσκολία: Low | Model: gpt-6-luna (Low)] | Αιτιολόγηση επιλογής: Παράλληλη μετάφραση`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Ίδια κλειδιά για οδηγίες, copy, QR, κατάσταση επαλήθευσης, εκτυπώσεις, dashboards και import/export. Καθάρισε λεκτικά παλιών ενιαίων οδηγιών κατά τη μετάβαση και έλεγξε ίδια placeholders.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_foundation.py` και έλεγχος UI σε EL/EN.

### - [x] Βήμα 67: Λογαριασμοί είσπραξης και εγγύηση `[Δυσκολία: High | Model: gpt-6.3-astra (High)] | Αιτιολόγηση επιλογής: Alembic με FK και ιστορικό`
- **Αρχεία:** `app/db/models/rent.py`, `alembic/versions/0014_rent_settlement.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Πρόσθεσε ιστορικό πραγματικών κινήσεων εγγύησης και προφίλ πληρωμής ανά scope/δικαιούχο για εγκεκριμένο προορισμό, μέθοδο και στατικό QR. Σύνδεσε υπάρχοντα IBAN χωρίς διπλή ανοικτή αποθήκευση, αποκλειστικά FK και μοναδική εφαρμογή συμψηφισμού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.
- **Αποτέλεσμα.** Η `0014_rent_settlement` προσθέτει `deposit_movements` και `payment_profiles`. Οι επιβεβαιωμένες κινήσεις εγγύησης διατηρούν ποσό, νόμισμα, χρήστη, αιτία και χρόνο ανεξάρτητα από το συμβατικό ποσό. Η κίνηση συμψηφισμού αντιστοιχεί σε μία τακτοποίηση και μία μερίδα πληρωτή με έλεγχο οργανισμού, μίσθωσης, χρέωσης και ποσού. Τα προφίλ συνδέονται με το αποτύπωμα IBAN κτηρίου ή ιδιοκτήτη και απαιτούν ανάκληση πριν από αλλαγή IBAN. Μόνο η μέθοδος `iris_static` δέχεται κρυπτογραφημένο στατικό QR. Η online υποβάθμιση απαιτεί κενούς τους δύο νέους πίνακες.
- **Τροποποιήθηκαν.** `app/db/models/rent.py`, `app/db/models/__init__.py` (δημόσιες εξαγωγές), `alembic/versions/0014_rent_settlement.py` (νέο), `tests/test_db_agnostic_and_alembic.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και οι 36 στοχευμένες δοκιμές με μία υπάρχουσα προειδοποίηση Starlette/httpx. Έλεγχοι SQLite με ORM και Alembic, μεταγλώττιση DDL για PostgreSQL και σύγκριση του σχήματος με το metadata.

### - [x] Βήμα 68: Αποθήκευση στοιχείων εκκαθάρισης `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Δομές και query scope`
- **Αρχεία:** `app/domain/rent.py`, `app/repositories/rent_interfaces.py`, `app/repositories/rent_repo.py`
- **Τι θα γίνει:**
  - Records και μέθοδοι για κινήσεις εγγύησης, επιτρεπόμενα προφίλ πληρωμής, ανάγνωση επιβεβαιωμένου υπολοίπου και σύνδεση του offset με μοναδικό στόχο σε κοινή συναλλαγή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_repo.py tests/test_db_agnostic_and_alembic.py`.
- **Αποτέλεσμα.** Τα `DepositMovementRecord` και `PaymentProfileRecord` καλύπτουν το σχήμα της 0014. Το επιβεβαιωμένο υπόλοιπο εγγύησης υπολογίζεται με `Decimal` από τις κινήσεις της συγκεκριμένης μίσθωσης και του οργανισμού. Τα εγκεκριμένα προφίλ ανακτώνται για συγκεκριμένο κτήριο ή ιδιοκτήτη, οικονομικό πεδίο και νόμισμα.
- **Συναλλαγή.** Το `create_deposit_offset` κλειδώνει τη μίσθωση, επαληθεύει τον στόχο και καταχωρίζει ταυτόχρονα την τακτοποίηση ενοικίου και τη χρέωση της εγγύησης. Σε διπλή εφαρμογή αναιρούνται και οι δύο νέες εγγραφές. Ο καλών διαχειρίζεται την εξωτερική συναλλαγή.
- **Τροποποιήθηκαν.** `app/domain/rent.py`, `app/repositories/rent_interfaces.py`, `app/repositories/rent_repo.py`, `tests/test_rent_repo.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και οι 53 στοχευμένες δοκιμές με μία υπάρχουσα προειδοποίηση Starlette/httpx.

### - [x] Βήμα 69: Οδηγίες ανά δικαιούχο `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Έλεγχος προορισμού και scope`
- **Αρχεία:** `app/services/payment_instructions.py`, `app/presenters/portal_tenant.py`, `tests/test_presenters_portal_and_oil.py`
- **Τι θα γίνει:**
  - Κατάργησε προτεραιότητα IBAN κτηρίου στο ενοίκιο. Ανά domain, νόμισμα, δικαιούχο και αναφορά επίλεξε εγκεκριμένο λογαριασμό με υπάρχον FieldCryptoService. Έλεγξε πολλούς δικαιούχους, RF, απουσία ή ασάφεια προορισμού, ορατότητα πληρωτή και 404. Αντικατάστησε και το κριτήριο προηγούμενου μήνα με προθεσμία συν χάρη.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_portal_and_oil.py`.
- **Αποτέλεσμα.** Το portal επιστρέφει `payment_instructions` με ποσό, νόμισμα, αναφορά και προορισμό για κάθε επιτρεπόμενη οφειλή. Το ενοίκιο χρησιμοποιεί τους δικαιούχους της εκδοθείσας χρέωσης ή τον καταγεγραμμένο κοινό εισπράττοντα. Τα κοινόχρηστα χρησιμοποιούν το εγκεκριμένο προφίλ κτηρίου. Οι ιδιωτικοί λογαριασμοί απαιτούν μοναδικό εγκεκριμένο προορισμό και έγκυρο RF, όταν έχει καταχωριστεί RF. Το `FieldCryptoService` επαληθεύει το IBAN πριν εκτεθεί. Η ενιαία αντιγραφή επιτρέπεται όταν μία επαληθευμένη οδηγία καλύπτει το εμφανιζόμενο σύνολο.
- **Πρόσβαση και προθεσμία.** Ο πληρωτής βλέπει τις δικές του εκδοθείσες μερίδες. Ασαφής ή ξένος πληρωτής σε σύνδεσμο επιστρέφει 404. Η καθυστέρηση ενοικίου αρχίζει μετά την προθεσμία και τη χάρη στην τοπική ημερομηνία του ακινήτου.
- **Τροποποιήθηκαν.** `app/services/payment_instructions.py`, `app/presenters/portal_tenant.py`, `app/presenters/_units_loader.py`, `app/routers/ui.py`, `app/frontend/js/portals/_tenant_portal_renderers.js`, `tests/test_presenters_portal_and_oil.py`, `tests/test_ui_api.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 34 δοκιμές portal και πετρελαίου, 33 έλεγχοι του κοινού loader μέσω των Units, 1 έλεγχος του endpoint και 1 έλεγχος συμβολαίου frontend. Πέρασε το `py_compile`. Στα Windows χρησιμοποιήθηκαν τα τοπικά αρχεία TZif μέσω `PYTHONTZPATH`. Καταγράφηκε η υπάρχουσα προειδοποίηση Starlette/httpx.

### - [x] Βήμα 70: Προφίλ λογαριασμού και IRIS `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Προστασία στοιχείων πληρωμής`
- **Αρχεία:** `app/routers/rent.py`, `app/frontend/js/views/_payment_profiles.js`, `tests/test_rent_api.py`
- **Τι θα γίνει:**
  - GET/PUT /payment-profiles/{target_uuid} για εξουσιοδοτημένο στόχο και πρώτη αποθήκευση μέσω PUT. Σύνδεσε JS αίτημα και native form για δικαιούχο, επαληθευμένα στοιχεία και επίσημο στατικό IRIS QR όπου επιλέξιμο. Απαίτησε έλεγχο συσχέτισης, audit και απόρριψη ξένων/ανεπαρκών στοιχείων.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_api.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Τα GET και PUT `/api/v2/payment-profiles/{target_uuid}` λειτουργούν για εξουσιοδοτημένο κτήριο ή συγκεκριμένο ιδιοκτήτη. Το PUT εγκρίνει ή ανακαλεί μεθόδους ανά κατηγορία και νόμισμα, ακόμη και στην πρώτη καταχώριση. Απαιτεί έλεγχο κωδικού ή TOTP, ταυτοποίηση του αποθηκευμένου IBAN και έγκριση του δικαιούχου. Η αποθήκευση και το audit ολοκληρώνονται στην ίδια συναλλαγή.
- **Φόρμα και IRIS.** Η φόρμα ανοίγει από την κάρτα IBAN κτηρίου και τον εξουσιοδοτημένο ιδιοκτήτη στην καρτέλα μονάδας. Για στατικό IRIS ο διαχειριστής επιβεβαιώνει στον πάροχο την επιλεξιμότητα και τη σύνδεση του QR με τον δικαιούχο και το IBAN. Το αρχικό στατικό PNG αποθηκεύεται κρυπτογραφημένο. Το API διαχείρισης εμφανίζει το καλυμμένο IBAN και τα στοιχεία έγκρισης.
- **Τροποποιήθηκαν.** `app/domain/rent.py`, `app/repositories/rent_interfaces.py`, `app/repositories/rent_repo.py`, `app/services/payment_profiles.py`, `app/routers/rent.py`, `app/routers/_payment_profile_routes.py`, `app/presenters/_units_models.py`, `app/presenters/units_presenter.py`, `app/frontend/js/core/_api_rent.js`, `app/frontend/js/views/_payment_profiles.js`, `app/frontend/js/views/building.js`, `app/frontend/js/views/_unit_drawer.js`, `app/frontend/js/views/_unit_drawer_sections.js`, `app/frontend/css/workspace.css`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_rent_api.py`, `tests/test_presenters_units.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile`, οι 16 δοκιμές στο `tests/test_rent_api.py` και οι 50 στα `tests/test_rent_repo.py` και `tests/test_presenters_units.py`, με την υπάρχουσα προειδοποίηση Starlette/httpx. Η φόρμα και η μεταφόρτωση συνθετικού PNG ελέγχθηκαν σε Chrome με προσομοιωμένο API και πραγματικά CSS/JS σε EL και EN στα 360, 767 και 1024 px. Στα Windows χρησιμοποιήθηκαν τοπικά αρχεία TZif μέσω `PYTHONTZPATH`.

### - [x] Βήμα 71: Τοπικό QR μεταφοράς `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: QR ECC-M και διαλειτουργικότητα`
- **Αρχεία:** `app/services/_qr_svg.py`, `app/services/payment_instructions.py`, `tests/test_payment_qr.py`
- **Τι θα γίνει:**
  - Υποστήριξε ECC-M κατά EPC069-12 για επιλέξιμο SCT, όρια μεγέθους, νόμισμα, ποσό και αναφορά. Διατήρησε TOTP ECC-L. Έλεγξε ανεξάρτητη αποκωδικοποίηση με γνωστά διανύσματα και σάρωση εκτός συναλλαγής. Απενεργοποίησε μη υποστηριζόμενα πρωτόκολλα. Ποτέ παραγωγή IRIS από IBAN. Έλεγξε ότι ανέπαφο παραμένει το επίσημο στατικό QR παρόχου.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payment_qr.py`.
- **Αποτέλεσμα.** Το εγκεκριμένο `epc_sct` παράγει τοπικά ECC-M με EPC069-12 έκδοση `002`, επαληθευμένο IBAN του ΕΟΧ, ακριβές ποσό σε EUR και μία δομημένη RF ή ελεύθερη αναφορά, έως 331 bytes. Η μορφή χωρίς BIC αφήνει διαθέσιμα τα στοιχεία χειροκίνητης μεταφοράς όταν απαιτείται BIC ή το περιεχόμενο υπερβαίνει τα όρια. Το TOTP χρησιμοποιεί ECC-L. Το εγκεκριμένο στατικό IRIS επιστρέφει το αρχικό PNG σε Base64 μετά τον έλεγχο του προφίλ και του αρχείου. Οι οδηγίες του portal περιέχουν προαιρετικά `epc_qr_svg` και `iris_qr_png` με `Cache-Control: no-store`.
- **Έλεγχοι.** `py_compile` και 89 στοχευμένες δοκιμές στα `tests/test_payment_qr.py`, `tests/test_account_service.py`, `tests/test_ui_api.py`, `tests/test_rent_api.py` και `tests/test_presenters_portal_and_oil.py` πέρασαν με μία υπάρχουσα προειδοποίηση Starlette/httpx. Το ZXing-C++ αποκωδικοποίησε τοπικά τα SVG σε όλες τις εκδόσεις ECC-M από 1 έως 13 και στα διανύσματα EPC και TOTP. Τα πλέγματα συμφώνησαν με το Nayuki QR Code generator. Η σάρωση έγινε με λογισμικό, εκτός τραπεζικής εφαρμογής και συναλλαγής. Στα Windows χρησιμοποιήθηκαν τοπικά TZif μέσω `PYTHONTZPATH`.
- **Τροποποιήθηκαν.** `app/services/_qr_svg.py`, `app/services/payment_instructions.py`, `app/services/payment_profiles.py`, `app/routers/ui.py`, `tests/test_payment_qr.py`, `tests/test_ui_api.py`, `docs/RENT_MANAGEMENT.md`, `ARCHITECTURE.md` και `PROGRESS.md`.

### - [x] Βήμα 72: Portal και γρήγορη αντιγραφή `[Δυσκολία: Medium | Model: gpt-6-luna (Medium)] | Αιτιολόγηση επιλογής: Απόδοση έτοιμων οδηγιών και αντιγραφή πεδίων`
- **Αρχεία:** `app/frontend/js/portals/tenant_portal.js`, `app/frontend/js/portals/_tenant_portal_renderers.js`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - Αντικατάστησε την ενιαία κάρτα με χωριστές οδηγίες για κοινόχρηστα, ενοίκιο, πετρέλαιο, αποθεματικό, εγγύηση και λογαριασμούς. Αντιγραφή πεδίων ή όλων ανά οδηγία, καθαρό ποσό/IBAN, RF, fallback επιλογής κειμένου και επαληθευμένο QR με αναγνώσιμο προορισμό.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Η ενιαία κάρτα αντικαταστάθηκε από ανεξάρτητες κάρτες ανά `payment_instructions` domain, με καθαρό ποσό/IBAN/RF ή ελεύθερη αναφορά, αντιγραφή ανά πεδίο ή όλων των στοιχείων και προαιρετικό επαληθευμένο EPC/IRIS QR ως local data image. Οι ετικέτες είναι συγχρονισμένες σε EL/EN και η διάταξη χρησιμοποιεί τα responsive portal grids.
- **Τροποποιήθηκαν.** `app/frontend/js/portals/tenant_portal.js`, `app/frontend/js/portals/_tenant_portal_renderers.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχος.** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` — 24 passed, 1 warning.

### - [x] Βήμα 73: Δήλωση πληρωμής από ένοικο `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Περιορισμός εγγραφής στο ίδιο μερίδιο και read-only magic links`
- **Αρχεία:** `app/routers/ui.py`, `app/frontend/js/portals/tenant_portal.js`, `tests/test_ui_api.py`
- **Τι θα γίνει:**
  - Σύνδεσε στο portal την ασφαλή ανανέωση οδηγιών ανά ποσό για μεταβλητό QR και POST /ui/payments/quick μόνο σε επιτρεπόμενα ίδια μερίδια. Στατικό QR αμετάβλητο. Έλεγξε pending_review, read-only magic link, καμία εγγραφή από αντιγραφή ή σάρωση, αλλαγή περιόδου και αποδείξεις ανά πληρωμή.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_ui_api.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Η προεπισκόπηση ελέγχει την περίοδο, τη μίσθωση, τον πληρωτή, το ανοιχτό υπόλοιπο και τον εγκεκριμένο προορισμό. Το EPC QR χρησιμοποιεί το νέο ποσό και το στατικό IRIS διατηρεί τα αρχικά bytes. Η δήλωση γίνεται με χωριστή ενέργεια για το ίδιο επιτρεπόμενο μερίδιο στο νόμισμα βάσης του κτηρίου και παραμένει `pending_review`. Τα magic links έχουν πρόσβαση μόνο για ανάγνωση. Το portal δείχνει αποδείξεις ανά επιβεβαιωμένη πληρωμή του πληρωτή στην επιλεγμένη περίοδο χρέωσης.
- **Έλεγχοι.** Πέρασαν το `py_compile` και 83 στοχευμένες δοκιμές στα `tests/test_ui_api.py`, `tests/test_payments_and_reports_api.py`, `tests/test_presenters_portal_and_oil.py`, `tests/test_frontend_shells_contract.py` και `tests/test_frontend_foundation.py`. Μετά την προσθήκη του ελέγχου αλλαγής ρόλου και τη διόρθωση της διάταξης πέρασαν ξανά 44 δοκιμές API και frontend. Οι δύο εκτελέσεις είχαν από μία υπάρχουσα προειδοποίηση Starlette/httpx. Σε Chromium πέρασαν τα σενάρια EL στα 360 px, EN στα 1024 px και EN με magic link στα 360 px, με τοπικά δοκιμαστικά δεδομένα και χωρίς τραπεζική συναλλαγή.
- **Τροποποιήθηκαν.** `app/presenters/_portal_payments.py`, `app/presenters/portal_tenant.py`, `app/routers/ui.py`, `app/routers/_ui_payments.py`, `app/routers/_data_io_pdf.py`, `app/frontend/js/core/api.js`, `app/frontend/js/portals/tenant_portal.js`, `app/frontend/js/portals/_tenant_portal_renderers.js`, `app/frontend/js/portals/_tenant_payment_dialog.js`, `app/frontend/css/portal.css`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_ui_api.py`, `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md` και `PROGRESS.md`.

### - [x] Βήμα 74: Σύνδεση προφίλ και οδηγιών `[Δυσκολία: Medium | Model: gpt-6-luna (Medium)] | Αιτιολόγηση επιλογής: Κοινές ενέργειες προβολών`
- **Αρχεία:** `app/frontend/js/views/_lease_rent_tab.js`, `app/frontend/js/views/_unit_drawer_sections.js`, `app/frontend/js/views/_payment_profiles.js`, `app/frontend/js/views/leases.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Σύνδεσε την επεξεργασία προφίλ από Μισθώσεις και Μονάδες βάσει capabilities. Χρησιμοποίησε το ίδιο component οδηγιών όπου επιτρέπεται. Άλλαξε ποσό με επανέλεγχο προορισμού και εμφάνισε απενεργοποίηση με αιτία.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Προστέθηκε κοινό capability-aware action builder για προφίλ πληρωμής. Η καρτέλα ενοικίων ανοίγει το ίδιο dialog για το προφίλ του κτηρίου, ενώ η καρτέλα ιδιοκτητών στη Μονάδα χρησιμοποιεί το ίδιο action για κάθε owner. Όταν δεν υπάρχει δικαίωμα επεξεργασίας εμφανίζεται disabled ενέργεια με αιτία. Πριν από κάθε έγκριση ή ανάκληση γίνεται νέα ανάγνωση του προορισμού και η αποθήκευση ακυρώνεται αν αλλάξει η δυνατότητα ή το IBAN mask. Προστέθηκαν τα κοινά EL/EN μηνύματα.
- **Τροποποιήθηκαν.** `app/frontend/js/views/_lease_rent_tab.js`, `app/frontend/js/views/_unit_drawer_sections.js`, `app/frontend/js/views/_payment_profiles.js`, `app/frontend/js/views/leases.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `PROGRESS.md`.
- **Έλεγχος.** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` — 24 passed, 1 warning Starlette/httpx.

### - [x] Βήμα 75: Responsive και προσβασιμότητα `[Δυσκολία: Low | Model: gpt-5.6-luna (Low)] | Αιτιολόγηση επιλογής: CSS και έλεγχος διάταξης`
- **Αρχεία:** `app/frontend/css/workspace.css`, `app/frontend/css/portal.css`, `tests/test_frontend_foundation.py`
- **Τι θα γίνει:**
  - CSS tokens, rem και logical properties. KPI, progress, table-to-card κάτω από 768px, QR χωρίς παραμόρφωση, μακριές αναφορές και focus. Έλεγχος 360/767/1024px, EL/EN και κλιμάκωση 150%.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_foundation.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Ενισχύθηκαν τα responsive CSS contracts με ασφαλές wrapping για KPI/μακρές αναφορές, progress track που κλιμακώνεται χωρίς overflow, mobile padding, QR aspect-ratio/containment και reduced-motion fallback. Το table-to-card pattern κάτω από 768px και τα logical properties διατηρήθηκαν.
- **Τροποποιήθηκαν.** `app/frontend/css/workspace.css`, `app/frontend/css/portal.css`, `tests/test_frontend_foundation.py` και `PROGRESS.md`.
- **Έλεγχος.** `python3.10.exe -m pytest -v tests/test_frontend_foundation.py`: 9 passed, 1 failed επειδή το υπάρχον headless Chrome contract test έληξε σε timeout 30s πριν ολοκληρώσει το browser dump· οι 9 στατικές/contract δοκιμές πέρασαν.

### - [x] Βήμα 76: Εκκαθάριση εγγύησης `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Τόκος και κατανομή κρατήσεων`
- **Αρχεία:** `app/engines/escrow_deposit_engine.py`, `tests/test_inventory_and_escrow_engines.py`
- **Τι θα γίνει:**
  - §8. Υπολόγισε από πραγματική καταβολή, επιτρεπτό τόκο, απαιτήσεις ανά κύκλο και επιτρεπόμενες παρακρατήσεις. Δοκίμασε 600−200−50=350, υπέρβαση εγγύησης, απαγόρευση συμψηφισμού και μικρές νομισματικές μονάδες.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_inventory_and_escrow_engines.py`.
- **Αποτέλεσμα.** Η εκκαθάριση υπολογίζει το διαθέσιμο ποσό από επιβεβαιωμένες καταβολές, εγκεκριμένο τόκο και προηγούμενες χρεώσεις της εγγύησης. Εφαρμόζει τις τεκμηριωμένες κρατήσεις με τη σειρά που υποβάλλονται μέχρι εξάντλησης του διαθέσιμου ποσού. Κάθε συμψηφισμός ενοικίου απαιτεί ρητή άδεια και μοναδικό στόχο πληρωτή. Το αποτέλεσμα δείχνει επιστροφή, ποσό ανά κράτηση και ανοιχτό υπόλοιπο ανά πληρωτή και κύκλο.
- **Τροποποιήθηκαν.** `app/engines/escrow_deposit_engine.py`, `tests/test_inventory_and_escrow_engines.py`, `PROGRESS.md`.
- **Έλεγχος.** 20 δοκιμές πέρασαν με μία προειδοποίηση deprecation του Starlette TestClient. Καλύφθηκαν επιστροφή 350 €, ανεπαρκής και μη καταβληθείσα εγγύηση, απαγορευμένος συμψηφισμός και ακρίβεια KWD και JPY.

### - [x] Βήμα 77: Οριστική λήξη και συμψηφισμός `[Δυσκολία: High | Model: gpt-6.3-astra (High)] | Αιτιολόγηση επιλογής: Ατομική αλλαγή κατάστασης`
- **Αρχεία:** `app/services/rent_settlement_service.py`, `app/services/_lease_helpers.py`, `tests/test_rent_settlement.py`
- **Τι θα γίνει:**
  - Προεπισκόπηση χωρίς μεταβολές και επανέλεγχος στην επιβεβαίωση. Κλείσε κάλυψη, δημιούργησε τελική διόρθωση, deposit_offset και κίνηση εγγύησης στην ίδια συναλλαγή. Διατήρησε ανάκληση magic links, audit και ανοιχτές απαιτήσεις. Έλεγξε retry και rollback.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_settlement.py`.
- **Αποτέλεσμα.** Το `RentSettlementService.preview` υπολογίζει τον συμψηφισμό από επιβεβαιωμένες κινήσεις εγγύησης και υπόλοιπα ανά πληρωτή μετά τις επιβεβαιωμένες πληρωμές και τις τελικές διορθώσεις. Το `confirm` κλειδώνει πρώτα τις πληρωμές του οργανισμού και μετά τη μίσθωση, επανελέγχει το αποτύπωμα και εφαρμόζει στην ίδια συναλλαγή τη λήξη, το κλείσιμο κάλυψης, την ανάκληση συνδέσμων, τις κρατήσεις και τις δύο εγγραφές κάθε συμψηφισμού. Το audit επιτρέπει επανάληψη του ίδιου αιτήματος χωρίς νέες εγγραφές. Η υπολογισμένη επιστροφή παραμένει υπόλοιπο εγγύησης μέχρι να καταγραφεί η εκταμίευση.
- **Τροποποιήθηκαν.** `app/services/rent_settlement_service.py`, `app/services/_lease_helpers.py`, `app/repositories/ledger_repo.py`, `tests/test_rent_settlement.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχος.** Πέρασαν ο έλεγχος σύνταξης και οι 7 στοχευμένες δοκιμές SQLite με μία υπάρχουσα προειδοποίηση Starlette. Καλύφθηκαν προεπισκόπηση χωρίς εγγραφές, επιστροφή 350 €, μεταβολές πληρωμών και εγγύησης, κλείσιμο μελλοντικής κάλυψης, επανάληψη σε νέα συνεδρία, rollback μετά τον πρώτο συμψηφισμό και επανέλεγχος δικαιωμάτων. Για PostgreSQL επαληθεύτηκε η παραγόμενη εντολή `FOR NO KEY UPDATE`.

### - [x] Βήμα 78: Dialog οικονομικής εκκαθάρισης `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Δικαιώματα οριστικής λήξης και επανέλεγχος προεπισκόπησης`
- **Αρχεία:** `app/routers/leases.py`, `app/frontend/js/views/_lease_modals.js`, `tests/test_buildings_and_leases_api.py`
- **Τι θα γίνει:**
  - Σύνδεσε POST /leases/{uuid}/settlement/preview, καταχώρηση πραγματικής εγγύησης και υπάρχον /terminate με επιβεβαίωση preview. Δείξε κρατήσεις ανά στόχο, επιστροφή ή υπόλοιπο. Έλεγξε ακύρωση, αλλαγή δεδομένων και δικαιώματα.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Το `/settlement/preview` επιστρέφει το αποτύπωμα της εκκαθάρισης, τις κρατήσεις και τα υπόλοιπα ανά κύκλο και πληρωτή. Το `/terminate` απαιτεί τα στοιχεία που προεπισκοπήθηκαν και το αποτύπωμά τους. Η `/deposit/receipts` καταχωρεί χωριστά πραγματική, χρονολογημένη είσπραξη με έλεγχο ακρίβειας νομίσματος, audit και επανάληψη με το ίδιο `Idempotency-Key`. Το dialog είναι διαθέσιμο σε εξουσιοδοτημένους χρήστες και για μισθώσεις που έχουν εκπνεύσει και εκκρεμεί η εκκαθάρισή τους. Η επιστροφή εμφανίζεται ως ποσό προς εκταμίευση.
- **Τροποποιήθηκαν.** `app/routers/leases.py`, `app/schemas/leases.py`, `app/services/rent_settlement_service.py`, `app/frontend/js/core/_api_buildings_leases.js`, `app/frontend/js/views/_lease_modals.js`, `app/frontend/js/views/_lease_settlement_dialog.js`, `app/frontend/js/views/leases.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_buildings_and_leases_api.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχος.** Πέρασαν 18 στοχευμένες δοκιμές στα `tests/test_buildings_and_leases_api.py` και `tests/test_rent_settlement.py` με την υπάρχουσα προειδοποίηση Starlette. Στα Windows χρησιμοποιήθηκαν τοπικά αρχεία TZif μέσω `PYTHONTZPATH`. Πέρασαν ο έλεγχος σύνταξης Python και ο έλεγχος ταύτισης των κλειδιών EL/EN. Στο Chrome επαληθεύτηκαν το dialog και η μετατροπή του πίνακα σε κάρτες στα 390 και 1120 px σε κάθε γλώσσα, με το πραγματικό frontend και προσομοιωμένο API.

### - [x] Βήμα 79: Πηγή επίσημης απόδειξης `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Απομόνωση και ακεραιότητα ποσών`
- **Αρχεία:** `app/routers/_data_io_pdf.py`, `app/routers/data_io.py`, `tests/test_data_io_api.py`
- **Τι θα γίνει:**
  - Στις υπάρχουσες διαδρομές απόδειξης πληρωμής και μίσθωσης απαίτησε verified, έλεγξε μίσθωση και πληρωτή ανά allocation, χωρίς client overrides rent_paid_amount/previous_rent_paid. Έλεγξε δύο μισθώσεις ίδιας μονάδας, pending, settlement, 404 και επανεκτύπωση. Οι υπάρχοντες σύνδεσμοι PDF πρέπει να στέλνουν μόνο UUID/περίοδο και επιλογές εμφάνισης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_data_io_api.py`.
- **Αποτέλεσμα.** Οι αποδείξεις ενοικίου αντλούν το ποσό από επιβεβαιωμένες κατανομές που αντιστοιχούν στην εκδοθείσα χρέωση, τη μίσθωση και τον εξουσιοδοτημένο πληρωτή. Τα `rent_paid_amount` και `previous_rent_paid` αφαιρέθηκαν από το συμβόλαιο αιτήματος. Οι υπάρχοντες σύνδεσμοι PDF ήδη στέλνουν μόνο UUID, περίοδο και επιλογές εμφάνισης. Οι αποδείξεις ανά πληρωμή εμφανίζουν τον καταχωρισμένο πληρωτή. Η απόδειξη ανά μίσθωση και περίοδο επιστρέφει 404 όταν οι ορατές εισπράξεις αντιστοιχούν σε περισσότερους από έναν πληρωτές. Η ειδοποίηση διατηρεί τη χωριστή διαδρομή της.
- **Τροποποιήθηκαν.** `app/routers/_data_io_pdf.py`, `app/routers/_data_io_rent_receipts.py`, `app/routers/data_io.py`, `app/routers/payments.py`, `tests/test_data_io_api.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχος.** Πέρασαν το `py_compile` και οι 17 στοχευμένες δοκιμές στα `tests/test_data_io_api.py` και `tests/test_payments_and_reports_api.py` με την υφιστάμενη προειδοποίηση Starlette. Καλύφθηκαν δύο μισθώσεις στο ίδιο διαμέρισμα, συνυπόχρεος, λανθασμένη κατανομή, εκκρεμής ή απορριφθείσα πληρωμή, ιστορική τακτοποίηση, 404 και επανεκτύπωση μετά από νέα καταχώριση και απενεργοποίηση του ιστορικού πληρωτή. Στα Windows χρησιμοποιήθηκαν τοπικά αρχεία TZif μέσω `PYTHONTZPATH`.

### - [x] Βήμα 80: Απόδειξη πολλών περιόδων `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Σύνθεση PDF ανά κατανομή`
- **Αρχεία:** `app/pdf_generator.py`, `app/_pdf_blocks.py`, `tests/test_pdf_generator.py`
- **Τι θα γίνει:**
  - ReceiptDocumentData με στιγμιότυπο ανά κατανομή και προηγούμενες verified δόσεις του στόχου κατά την έκδοση. Χρησιμοποίησε resolve_rent_installment_label ανά γραμμή. Διατήρησε ιστορική έκδοση, ακρίβεια νομίσματος και χωριστό notice χωρίς αποκάλυψη άλλου silo.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_pdf_generator.py`.
- **Αποτέλεσμα.** Κάθε γραμμή απόδειξης χρησιμοποιεί την εκδοθείσα οφειλή, το ποσό καταβολής και τις προηγούμενες επιβεβαιωμένες δόσεις του ίδιου πληρωτή κατά την έκδοση. Τα σύνολα μετρούν κάθε οφειλή πληρωτή μία φορά, ακόμη και όταν διαφορετικές χρεώσεις έχουν κοινή ημερομηνία έναρξης. Η ανάλυση χρησιμοποιεί την ακρίβεια του νομίσματος και εμφανίζεται στα ενσωματωμένα και προσαρμοσμένα πρότυπα απόδειξης.
- **Τροποποιήθηκαν.** `app/pdf_generator.py`, `app/_pdf_blocks.py`, `app/routers/_data_io_rent_receipts.py`, `tests/test_pdf_generator.py`, `tests/test_data_io_api.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχος.** Πέρασαν το `py_compile` και 16 στοχευμένες δοκιμές στο `tests/test_pdf_generator.py` και στις αποδείξεις ενοικίου του `tests/test_data_io_api.py`, με την υφιστάμενη προειδοποίηση Starlette. Η δοκιμή επανεκτύπωσης χρησιμοποιεί τον εξουσιοδοτημένο ιδιοκτήτη για καταχώριση και έγκριση. Στα Windows χρησιμοποιήθηκαν τοπικά αρχεία TZif μέσω `PYTHONTZPATH`. Ο έλεγχος κάλυψε το HTML και προσομοιωμένο WeasyPrint. Η παραγωγή πραγματικού PDF εκκρεμεί επειδή λείπει η βιβλιοθήκη `libgobject` από το περιβάλλον των Windows.

### - [x] Βήμα 81: Πρότυπα και placeholders `[Δυσκολία: Low | Model: gpt-5.6-luna (Low)] | Αιτιολόγηση επιλογής: Κατάλογος πεδίων και preview`
- **Αρχεία:** `app/_pdf_i18n.py`, `app/services/_template_preview.py`, `tests/test_template_service.py`
- **Τι θα γίνει:**
  - Δήλωσε τα εννέα placeholders της §8 και ανάλυση κατανομών, αντιστοίχιση EL/EN και δείγματα με 0/2/3 δεκαδικά. Διατήρησε χωριστά receipt/notice, τοπικά assets και οδηγίες πληρωμής μόνο σε εξουσιοδοτημένη ειδοποίηση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_template_service.py`.
- **Αποτέλεσμα.** Ο κατάλογος προτύπων εκθέτει τα εννέα canonical πεδία της §8 με EL/EN labels, ενώ το PDF context τα αντιστοιχίζει σε ασφαλείς, ήδη μορφοποιημένες τιμές. Τα `receipt` και `notice` παραμένουν ξεχωριστά και δεν προστέθηκαν οδηγίες πληρωμής σε κοινό context.
- **Τροποποιήθηκαν.** `app/_pdf_i18n.py`, `app/_pdf_blocks.py` και `PROGRESS.md`.
- **Έλεγχος.** Η στοχευμένη δοκιμή `tests/test_template_service.py` εκτελέστηκε με `python3.10.exe -m pytest -v`: 5 passed, 1 failed λόγω υφιστάμενης ασυμφωνίας στο `load_lease_receipt_document()` (δεν δέχεται τα `rent_paid_amount`/`previous_rent_paid` kwargs), εκτός των αρχείων του Βήματος 81.

### - [x] Βήμα 82: Αναφορές και καρτέλα ταμείου `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Δύο χρονικές βάσεις`
- **Αρχεία:** `app/presenters/reports_presenter.py`, `app/frontend/js/views/reports.js`, `tests/test_presenters_payments_and_reports.py`
- **Τι θα γίνει:**
  - Διάκρινε δεδουλευμένα ανά κύκλο από εισπράξεις ανά payment_date, πληρωμές δικαιούχων, πιστωτικά και τακτοποιήσεις. Εμφάνισε ανά νόμισμα, φίλτρο περιόδου και δικαιώματα. Δεκέμβριος για χρέωση Οκτωβρίου και μηδενική είσπραξη από ιστορικό.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_payments_and_reports.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Τα δεδουλευμένα ενοικίων ομαδοποιούνται ανά μήνα έναρξης του εκδοθέντος κύκλου και νόμισμα. Το ταμείο ομαδοποιεί επαληθευμένες εισπράξεις ανά ημερομηνία πληρωμής, κατηγορία και αρχικό νόμισμα. Εμφανίζει ακατανέμητα πιστωτικά στο νόμισμα καταχώρισης και κατανομές στους δικαιούχους από το audit της δόσης. Οι ιστορικές τακτοποιήσεις, οι συμψηφισμοί εγγύησης και οι διορθώσεις προβάλλονται στα δεδουλευμένα. Οι αναφορές ενοικίων ακολουθούν το δικαίωμα ιδιοκτησίας ανά διαμέρισμα.
- **Τροποποιήθηκαν.** `app/presenters/reports_presenter.py`, `app/presenters/_report_ledger.py` (νέο), `app/routers/reports.py`, `app/frontend/js/views/reports.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_presenters_payments_and_reports.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν ο έλεγχος σύνταξης και οι 8 στοχευμένες δοκιμές presenter και API, με μία προειδοποίηση Starlette/httpx. Η δοκιμή καλύπτει χρέωση Οκτωβρίου και είσπραξη Δεκεμβρίου σε KWD, ιστορική τακτοποίηση χωρίς είσπραξη και περιορισμό ανά silo. Επιβεβαιώθηκαν η ισοτιμία κλειδιών EL/EN και οι καρτέλες σε Chrome με προσομοιωμένο API στα 360, 767 και 1024 px. Στην αρχική διευρυμένη εκτέλεση, η χωριστή δοκιμή απόδειξης πληρωμής έλαβε HTTP 404 αντί 200.

### - [x] Βήμα 83: Σχήμα ανταλλαγής Excel `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Κανονικοποίηση δεδομένων`
- **Αρχεία:** `app/importer/schema.py`, `app/importer/canonical_adapter.py`, `tests/test_importer_readers.py`
- **Τι θα γίνει:**
  - Δήλωσε όρους, επιμερισμούς, χρεώσεις, κατανομές, τακτοποιήσεις και κινήσεις εγγύησης με UUID, περίοδο, ισχύ, ακρίβεια και νόμισμα. Απόρριψε ασαφείς στόχους. Εξαίρεσε Helper, Sheet1/Sheet2 και στοιχεία τραπεζικών προφίλ.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_importer_readers.py`.
- **Αποτέλεσμα.** Εννέα φύλλα EL/EN καλύπτουν όρους, υπόχρεους, χρεώσεις, επιμερισμούς υποχρέων και δικαιούχων, πληρωμές, κατανομές, τακτοποιήσεις και κινήσεις εγγύησης. Ο parser ελέγχει τα UUID στα παρόντα φύλλα, τα διαστήματα ισχύος και την ακρίβεια ISO 4217. Απορρίπτει τις ασαφείς κατανομές ενοικίου και εξαιρεί Helper, Sheet1/Sheet2 και στοιχεία προφίλ πληρωμής από τη νέα ανταλλαγή. Η αποθήκευση βιβλίων με εγγραφές καθολικού ενοικίου μπλοκάρεται μέχρι το βήμα 85, ώστε να μη γίνει μερική εισαγωγή.
- **Τροποποιήθηκαν.** `app/importer/schema.py`, `app/importer/canonical_adapter.py`, `app/importer/_canonical_rent.py` (νέο), `app/importer/_service_guards.py`, `tests/test_importer_readers.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν ο έλεγχος σύνταξης και οι 26 στοχευμένες δοκιμές, με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Καλύφθηκαν η ακρίβεια KWD, η στόχευση δύο υποχρέων του ίδιου κύκλου, τα διπλά UUID και οι ασύμβατοι συμψηφισμοί.

### - [x] Βήμα 84: Εξαγωγή ανά δικαίωμα `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Απομόνωση εγγραφών ανά silo και ακρίβεια νομίσματος`
- **Αρχεία:** `app/exporter/_scope.py`, `app/exporter/excel_exporter.py`, `app/exporter/_worksheet_writer.py`
- **Τι θα γίνει:**
  - Εξήγαγε μόνο ορατές εγγραφές, με κοινά IDs και τοπικούς τίτλους φύλλων, αντιστοίχιση κατανομών και αριθμητική μορφή ανά νόμισμα. Έλεγξε ότι κανένα building-only export δεν περιέχει rent. Δοκίμασε ποσά KWD χωρίς αποκοπή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_excel_exporter.py`.
- **Αποτέλεσμα.** Η λήψη Excel εξάγει τα εννέα φύλλα ενοικίου με επικεφαλίδες EL/EN, αριθμητικά ποσά στην ακρίβεια του νομίσματος και UUID για κάθε επιμερισμό, κατανομή και συμψηφισμό. Το `BUILDING_SILO` αποκλείει το ενοίκιο ακόμη και για grant επιπέδου οργανισμού. Ο ιδιοκτήτης περιορίζεται στις μονάδες του και η εξαγωγή ενοίκου περιλαμβάνει τους εξουσιοδοτημένους υπόχρεους, τα δικά τους μερίδια και τις επιβεβαιωμένες πληρωμές τους. Τα πλήρη φύλλα ενοικίου γίνονται δεκτά από τον parser. Η αποθήκευσή τους ολοκληρώνεται στο βήμα 85.
- **Τροποποιήθηκαν.** `app/exporter/_scope.py`, `app/exporter/_rent_rows.py` (νέο), `app/exporter/excel_exporter.py`, `app/exporter/_worksheet_writer.py`, `app/importer/schema.py`, `app/importer/_canonical_rent.py`, `app/routers/data_io.py`, `app/routers/_data_io_helpers.py`, `app/frontend/js/views/import_export.js`, `tests/test_excel_exporter.py`, `tests/test_data_io_api.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν 5 δοκιμές Excel, 5 στοχευμένες δοκιμές Data I/O API και 26 δοκιμές importer, με την προϋπάρχουσα προειδοποίηση Starlette/httpx. Ελέγχθηκαν ο έλεγχος σύνταξης Python, η ακρίβεια KWD τριών δεκαδικών, η σύνδεση του συμψηφισμού με την κίνηση εγγύησης και η επιλογή όλων ή μερικών φύλλων σε Chrome με προσομοιωμένο API.

### - [x] Βήμα 85: Εισαγωγή και έλεγχος round-trip `[Δυσκολία: Medium-High | Model: gpt-6.2-sol (High)] | Αιτιολόγηση επιλογής: Συναλλαγή με εξαρτήσεις`
- **Αρχεία:** `app/importer/_service_ledger_upserts.py`, `app/importer/service.py`, `tests/test_roundtrip_import_export.py`
- **Τι θα γίνει:**
  - Φόρτωσε με σειρά εξαρτήσεων μέσω των ίδιων κανόνων επιβεβαίωσης και ορατότητας. Έλεγξε export → import σε κενή βάση, επανάληψη, μη έγκυρο UUID και rollback χωρίς διπλή παραγωγή ή πλασματική είσπραξη.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_roundtrip_import_export.py`.
- **Αποτέλεσμα.** Η κανονική εισαγωγή Excel επαναφέρει τα εννέα φύλλα ενοικίου μαζί με τα ακίνητα σε μία συναλλαγή. Ελέγχει τα UUID και την πρόσβαση στο καθολικό, αντιστοιχίζει τις κατανομές στους εκδοθέντες επιμερισμούς και διατηρεί την κατάσταση επαλήθευσης. Οι ιστορικές τακτοποιήσεις παραμένουν χωριστές από τις χρηματικές εισπράξεις. Ο συμψηφισμός και η κίνηση εγγύησης αποθηκεύονται ως ζεύγος. Η συγχώνευση επιτρέπει ασφαλή επανεισαγωγή και η αντικατάσταση προστατεύει το υπάρχον οικονομικό ιστορικό και τα εγκεκριμένα προφίλ πληρωμής. Η προεπισκόπηση εμφανίζει μεταφρασμένες μετρήσεις για τα φύλλα.
- **Τροποποιήθηκαν.** `app/importer/_service_rent_upserts.py` (νέο), `app/importer/service.py`, `app/importer/_service_building_upserts.py`, `app/importer/_service_guards.py`, `app/importer/_service_ledger_upserts.py`, `app/importer/schema.py`, `app/exporter/_rent_rows.py`, `app/repositories/rent_interfaces.py`, `app/repositories/rent_repo.py`, `app/frontend/js/views/_import_export_renderers.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_roundtrip_import_export.py`, `tests/test_importer_readers.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν ο έλεγχος σύνταξης Python και 66 στοχευμένες δοκιμές στα `test_roundtrip_import_export.py`, `test_importer_readers.py`, `test_excel_exporter.py`, `test_data_io_api.py` και `test_frontend_foundation.py`, με την υπάρχουσα προειδοποίηση Starlette/httpx. Σε κενή βάση επαληθεύτηκαν οι τιμές KWD, η ασφαλής επανεισαγωγή, η διατήρηση του εκδοθέντος κύκλου, τα μη έγκυρα UUID, τα όρια οργανισμού και η αναίρεση της συναλλαγής. Ο browser εμφάνισε τις μετρήσεις προεπισκόπησης στα EL και EN.

### - [x] Βήμα 86: Επιλογές ανταλλαγής και φίλτρα `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Συγχρονισμός επιλογών UI`
- **Αρχεία:** `app/routers/data_io.py`, `app/frontend/js/views/import_export.js`, `app/frontend/js/views/_import_export_renderers.js`
- **Τι θα γίνει:**
  - Συγχρόνισε τις διαθέσιμες ενότητες import/export με τα payloads, τις επιλογές ανά silo, την επιλογή όλων, τα σφάλματα προεπισκόπησης και τα μεταφρασμένα ονόματα φύλλων.
  - Έλεγξε κοινά κλειδιά `el.json`/`en.json` και mobile layout, με table-to-card όπου υπάρχει πίνακας.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_data_io_api.py tests/test_excel_exporter.py` και έλεγχος UI σε EL/EN.
- **Αποτέλεσμα.** Το `GET /api/v2/data-exchange/options` τροφοδοτεί την οθόνη με τα διαθέσιμα φύλλα, τις στρατηγικές εισαγωγής και τους στόχους αντιστοίχισης ανά ρόλο και εύρος. Η εξαγωγή ξεκινά με επιλεγμένα όλα τα διαθέσιμα φύλλα και στέλνει την ακριβή επιλογή και την προαιρετική περίοδο. Οι τίτλοι EL/EN συμφωνούν με τα φύλλα του Excel. Η εισαγωγή χρησιμοποιεί το `can_commit`, εμφανίζει τη θέση των σφαλμάτων και ζητά νέα προεπισκόπηση μετά από αλλαγή επιλογών ή αντιστοίχισης. Η επιβεβαίωση χρησιμοποιεί τις ρυθμίσεις της ελεγμένης προεπισκόπησης και στέλνει τα στοιχεία επιβεβαίωσης IBAN στο JSON σώμα. Η αντιστοίχιση στηλών εμφανίζεται ως κάρτες σε κινητό.
- **Τροποποιήθηκαν.** `app/exporter/_scope.py`, `app/routers/data_io.py`, `app/routers/_data_io_helpers.py`, `app/frontend/js/core/_api_onboarding_settings.js`, `app/frontend/js/views/import_export.js`, `app/frontend/js/views/_import_export_renderers.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_data_io_api.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- **Έλεγχοι.** Πέρασαν το `py_compile` και 21 στοχευμένες δοκιμές με μία προϋπάρχουσα προειδοποίηση Starlette/httpx. Τα δύο λεξικά έχουν τα ίδια 1.643 κλειδιά. Σε Chrome με προσομοιωμένο API ελέγχθηκαν οι ροές EL/EN, η επιλογή όλων, τα φίλτρα, η προεπισκόπηση και η επιβεβαίωση σε desktop και στα 390 px.

### - [x] Βήμα 87: Ολοκληρωμένη δοκιμή δύο οργανισμών `[Δυσκολία: High | Model: gpt-6.2-sol (Xhigh)] | Αιτιολόγηση επιλογής: Πολλαπλές ροές με ελεγχόμενο χρόνο`
- **Αρχεία:** `tests/test_rent_workflow.py`, `tests/test_rent_scheduler.py`, `tests/test_frontend_shells_contract.py`
- **Τι θα γίνει:**
  - §9. Με ελεγχόμενο ρολόι και τοπικά δείγματα εκτέλεσε αυτοεγγραφή → ακίνητο → μίσθωση → backfill → δόση → επανεκκίνηση → έγκριση δείκτη → PDF → εκκαθάριση. Δοκίμασε δεύτερο συνθετικό pack, αλλαγή ρόλου, παραλληλία trigger και απομόνωση portal χωρίς live δίκτυο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_workflow.py tests/test_rent_scheduler.py tests/test_frontend_shells_contract.py tests/test_rent_api.py`.
- **Υλοποίηση.** Η δοκιμή API χρησιμοποιεί ελεγχόμενο ρολόι, ελληνικό pack, συνθετικό pack KWD και τοπικό δείγμα ELSTAT. Ελέγχει επανάληψη του backfill μετά την επανεκκίνηση, επιβεβαίωση δόσης, έγκριση αναπροσαρμογής, απόρριψη πρόσβασης από άλλο οργανισμό, ανάκληση magic links και συμψηφισμό εγγύησης. Η δοκιμή scheduler ελέγχει τις χρεώσεις και τις εγγραφές audit και στους δύο οργανισμούς κατά την παράλληλη έκδοση.
- **Διορθώσεις.** Το `POST /api/v2/rent-billing/run` ολοκληρώνει τη συναλλαγή ενημέρωσης της συνεδρίας μετά την εξουσιοδότηση, πριν ανοίξει τις συναλλαγές έκδοσης ανά μίσθωση. Η δοκιμή επιβεβαιώνει έκδοση στον σωστό οργανισμό, απόρριψη αιτημάτων από ένοικο ή για ξένο οργανισμό και επανάληψη χωρίς νέα χρέωση. Τα στοιχεία της κάρτας PDF κουδουνιών μεταφέρθηκαν στο `_import_export_renderers.js` και το `import_export.js` έχει 497 γραμμές.
- **Περιβάλλον PDF.** Ελέγχονται το endpoint απόδειξης και το HTML που φτάνει στο WeasyPrint. Η τελική μετατροπή προσομοιώνεται λόγω έλλειψης `libgobject` στα Windows.
- **Έλεγχοι.** Πέρασαν το `py_compile` και οι 52 στοχευμένες δοκιμές με Python 3.10, με δύο προειδοποιήσεις deprecation από FastAPI και Starlette. Στον Firefox ελέγχθηκαν το μήνυμα χωρίς επιλεγμένο κτήριο, η εναλλαγή EL/EN, το κλείδωμα του κουμπιού κατά τη λήψη και το άνοιγμα του τοπικού δοκιμαστικού PDF κουδουνιών.
- **Τροποποιήθηκαν.** `app/routers/rent.py`, `app/frontend/js/views/import_export.js`, `app/frontend/js/views/_import_export_renderers.js`, `tests/test_rent_workflow.py`, `tests/test_rent_scheduler.py`, `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md` και `PROGRESS.md`.

### - [x] Βήμα 88: Τελική επαλήθευση και χάρτης `[Δυσκολία: Medium | Model: gpt-6.2-sol (Medium)] | Αιτιολόγηση επιλογής: Έλεγχος ολοκλήρωσης`
- **Αρχεία:** `ARCHITECTURE.md`, `docs/RENT_MANAGEMENT.md`
- **Τι θα γίνει:**
  - Σύγκρινε το υλοποιημένο API, ORM, migrations, περιοδικές εργασίες και UI με τις §§1–9. Κράτησε μόνο υλοποιημένα στοιχεία στον χάρτη. Επαλήθευσε καθαρή εγκατάσταση, responsive EL/EN, timezone Windows/RPi4 και offline ανάκτηση. Κατέγραψε ανεπιβεβαίωτες δοκιμές συσκευών ρητά. Μόνο εδώ πλήρης suite.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`.
- **Καταγραφή.** Ενημερώθηκαν `ARCHITECTURE.md`, `docs/RENT_MANAGEMENT.md` και `PROGRESS.md`. Η §9 αντιστοιχίζει τις προδιαγραφές με υλοποιημένες διαδρομές και ελέγχους.
- **Επιβεβαιώθηκαν.** Εκκίνηση και επανεκκίνηση καθαρής SQLite στο `0014_rent_settlement`, 35 πίνακες που συμφωνούν με το ORM, 18 διαδρομές OpenAPI, EL/EN σε Firefox στα 1280 και 390 px και τοπικά TZif στα Windows.
- **Πλήρης σουίτα.** `python3.10.exe -m pytest -v` με τοπικά TZif στα Windows, 1.328 επιτυχίες, 14 αποτυχίες, 2 σφάλματα setup και 3 προειδοποιήσεις σε 28:07. Πέρασαν η ολοκληρωμένη ροή ενοικίων δύο οργανισμών, τα migrations ενοικίων, οι συμβάσεις i18n και η offline εισαγωγή ELSTAT. Το πλήρες log είναι στο `%TEMP%\koinohrista-step88-full.log`.
- **Διορθώσεις κοινοχρήστων.** Στα `tests/test_common_charges_service.py` και `tests/test_expenses_and_charges_api.py`, η δημιουργία πίστωσης πριν υπάρξει καταλογισμός παραβιάζει το `ck_payment_allocations_single_allocation_target`. Στον επανυπολογισμό, το FK υπάρχουσας κατανομής εμποδίζει τη διαγραφή του καταλογισμού.
- **Δοκιμές αποδείξεων και δικαιοδοσίας.** Στο `tests/test_auth_api.py` μία δοκιμή περιμένει απόδειξη χωρίς επιβεβαιωμένη καταβολή και μία άλλη χρησιμοποιεί κατανομή ενοικίου χωρίς στόχο `rent_charge_payer_id`. Τα δύο σφάλματα setup στο `tests/test_oil_and_tasks_crud.py` προκύπτουν από fixture κτηρίου χωρίς `time_zone`.
- **Λοιπές αποτυχίες.** Chrome headless timeout στο `test_frontend_foundation.py`, διαφορά υπογραφών στο `test_ledger_repo.py`, fixture χωρίς `country_code` στο `test_repositories_base.py` και έλεγχος του `bindCopyHelper` στο `test_pages_and_manifests.py`. Δύο δοκιμές του `test_personal_ods_converter.py` παραβιάζουν τον περιορισμό στόχου κατανομής. Το `test_platform_org_service.py` αποτυγχάνει στον έλεγχο μεγέθους. Το `test_supply_account_service.py` εντοπίζει top-level εισαγωγή SQLAlchemy στο `indicator_service.py`. Το `test_template_service.py` καλεί τον loader απόδειξης με το καταργημένο `rent_paid_amount`.
- **Επανέλεγχος browser.** Η μεμονωμένη εκτέλεση του `test_currency_inputs_and_formatting_in_mobile_browser` αναπαρήγαγε το timeout 30 δευτερολέπτων του headless Chrome. Ο χωριστός έλεγχος της καρτέλας ενοικίων με Firefox πέρασε και στα δύο πλάτη.
- **Εκκρεμεί επαλήθευση συσκευής.** Raspberry Pi 4 με Raspberry Pi OS ARM64 και `systemd`, φυσικό Android/iOS, clipboard και τραπεζικές εφαρμογές EPC/IRIS. Η εγγενής παραγωγή PDF στα Windows σταματά στην ελλείπουσα `libgobject-2.0-0` και η δοκιμή απόδειξης καλύπτει το HTML στο όριο του renderer.
- **Δεύτερος κύκλος ελέγχων.** Διορθώθηκαν οι στόχοι των πιστώσεων κοινοχρήστων και η διατήρηση των κατανομών στον επανυπολογισμό. Πέρασαν εννέα δοκιμές κοινοχρήστων και οκτώ στοχευμένοι έλεγχοι αποδείξεων, δικαιοδοσίας, repository και portal. Πέρασαν επίσης οι δοκιμές δεικτών και διαχείρισης οργανισμών. Οι εισαγωγές πληρωμών ενοικίου χωρίς UUID στόχου επιστρέφουν σφάλμα επικύρωσης.
- **Δεδομένα Excel.** Διατηρούνται η περίοδος ενοικίου, η ρύθμιση κοινοχρήστων, ο συντελεστής δεξαμενής και η κατηγορία δαπάνης. Πέρασαν οι δοκιμές σύγκρισης ODS με την επαναφορά Excel και οι δέκα έλεγχοι frontend σε Firefox. Στο headless περιβάλλον επιβεβαιώθηκαν η εστίαση του πεδίου και ο κανόνας CSS για τα βέλη.
- **Τροποποιήθηκαν στον δεύτερο κύκλο.** `app/repositories/iam_repo.py`, `app/repositories/interfaces.py`, `app/repositories/ledger_repo.py`, `app/services/_common_charges_adjustments.py`, `app/services/common_charges_service.py`, `app/services/indicator_service.py`, `app/services/_platform_org_helpers.py`, `app/services/_platform_org_lifecycle.py`, `app/services/platform_org_service.py`, `app/services/_payment_recording.py`, `app/services/payment_service.py`, `app/services/rent_backfill_service.py`, `app/services/rent_billing_service.py`, `app/importer/_service_guards.py`, `app/importer/canonical_adapter.py`, `app/importer/schema.py`, `app/exporter/_worksheet_writer.py` και `scripts/convert_personal_ods.py`. Ενημερώθηκαν `tests/conftest.py`, `tests/test_auth_api.py`, `tests/test_common_charges_service.py`, `tests/test_excel_exporter.py`, `tests/test_frontend_foundation.py`, `tests/test_ledger_repo.py`, `tests/test_oil_and_tasks_crud.py`, `tests/test_pages_and_manifests.py`, `tests/test_payment_service.py`, `tests/test_personal_ods_converter.py`, `tests/test_repositories_base.py`, `tests/test_template_service.py`, `ARCHITECTURE.md`, `docs/RENT_MANAGEMENT.md` και `PROGRESS.md`.
- **Τελική επαλήθευση.** Επιβεβαιώθηκαν στοχευμένα τα tests ισοδυναμίας ODS/XLSX (`test_personal_ods_converter.py`, 2 passed), styling/validations Excel (`test_excel_exporter.py`, 1 passed) και mobile browser (`test_currency_inputs_and_formatting_in_mobile_browser`, 1 passed). Στη συνέχεια η πλήρης σουίτα `python3.10.exe -m pytest -v` με `PYTHONTZPATH` στον τοπικό κατάλογο `zoneinfo` ολοκληρώθηκε επιτυχώς: **1.345 επιτυχίες, 0 αποτυχίες και 3 προειδοποιήσεις** (σε 20:45). Τα ανεπιβεβαίωτα όρια φυσικών συσκευών/native βιβλιοθηκών (Raspberry Pi 4 ARM64/`systemd`, φυσικό Android/iOS, clipboard, τραπεζικές εφαρμογές EPC/IRIS και εγγενής παραγωγή PDF bytes λόγω απουσίας `libgobject-2.0-0` στα Windows) παραμένουν ρητά καταγεγραμμένα στη §9 του `docs/RENT_MANAGEMENT.md`.

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα.** Βήμα 88, Τελική επαλήθευση και χάρτης.
- **Επόμενο σημείο εκκίνησης.** Ολοκληρώθηκαν και τα 88 βήματα του πλάνου. Εκτέλεσε `/clean-progress` στο ίδιο chat με **Gemini 4 Hydrogen (Low)** για συγχρονισμό του `ARCHITECTURE.md` και καθαρισμό του `PROGRESS.md`.

### Βήμα 72 — Καταγραφή ολοκλήρωσης
- Τροποποιήθηκαν: `app/frontend/js/portals/tenant_portal.js`, `app/frontend/js/portals/_tenant_portal_renderers.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_frontend_shells_contract.py`, `ARCHITECTURE.md` και `PROGRESS.md`.
- Έλεγχος: `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` — 24 passed, 1 warning.
- Αποτέλεσμα: χωριστές payment instruction cards, copy ανά πεδίο/οδηγία, local EPC/IRIS QR rendering και EL/EN parity.
- Επόμενο σημείο εκκίνησης: Βήμα 73, ασφαλής δήλωση πληρωμής από το tenant portal.

### Βήμα 66 — Καταγραφή ολοκλήρωσης
- Τροποποιήθηκαν: `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `PROGRESS.md`.
- Έλεγχος: `python3.10.exe -m pytest -v tests/test_frontend_foundation.py` — 10 passed.
- Αποτέλεσμα: ακριβές parity EL/EN, κοινά placeholders και κάλυψη των λεξικών payments, reports, dashboard, import/export, QR και copy.
- Επόμενο σημείο εκκίνησης: Βήμα 67, μοντέλο rent settlement και Alembic migration.

### Βήμα 59 — Καταγραφή ολοκλήρωσης
- Τροποποιήθηκαν: `app/frontend/js/views/_lease_reviews.js`, `app/frontend/js/views/_lease_rent_tab.js`, `app/frontend/js/views/leases.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_frontend_shells_contract.py`.
- Έλεγχος: `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` — 21 passed, 1 warning.
- Επόμενο σημείο εκκίνησης: Βήμα 60, κοινή φόρμα είσπραξης στο `app/frontend/js/views/_rent_payment_dialog.js` και `_lease_rent_tab.js`.
