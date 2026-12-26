# PROGRESS.md — Δαπάνες, μετρητές, εισπράξεις και πιστωτικό πληρωτή

> **Επιλεγμένη Αρχιτεκτονική:** §9 του `docs/FINAL_SYSTEM_ARCHITECTURE.md` και σενάρια αποδοχής στο `docs/FINANCE_MANUAL.md`. Χωριστή πληρωμή παρόχου, επιμερισμός κόστους και είσπραξη ανά μηνιαία ή αυτοτελή απαίτηση.
> Ανεξάρτητες πιστώσεις ανά οικονομική σχέση, δεσμευμένες προκαταβολές και αυστηρή απομόνωση τριών silos. Καθαρή εγκατάσταση χωρίς συμβατότητα με παλιές συμβάσεις.
>
> **Κανόνες Εκτέλεσης (`/step` — Optimized Token & Speed Rules):**
> - **Ελάχιστο Context:** Διάβασε πρώτα **μόνο** το `PROGRESS.md`. Διάβασε το `AGENTS.md` **μόνο** αν δημιουργείς νέα αρχεία ή γράφεις νέα tests. Διάβασε **μόνο** την αναφερόμενη § του `ARCHITECTURE.md` (ποτέ ολόκληρο).
> - **Αυστηρά Σταθερά Όρια:** Vanilla ES6+ χωρίς frameworks/build steps, FOSS-only, `pathlib.Path`, `def` endpoints (όχι `async def`), zero hardcoded strings (πάντα ταυτόχρονη ενημέρωση `el.json` & `en.json`), soft limit `<450` γραμμές ανά active logic file, `data-guide-id` ποτέ μέσα σε `<dialog>`/portals, `404` Zero Enumeration.
> - **Tiered Επαλήθευση:**
>   - `[Tier 1: Fast Static]` (UI/CSS/HTML/i18n/schemas): **Μην τρέχεις `pytest`**. Τρέξε μόνο `python3.10.exe -m py_compile <py_files>` και έλεγχο JSON (`el.json`/`en.json`).
>   - `[Tier 2: Targeted Pytest]` (Presenters/Services/Engines/Routers/Tests): Τρέξε `python3.10.exe -m pytest -v <target_test_file>`.
>   - `[Tier 3: Full Suite]` (Τελικό βήμα): `python3.10.exe -m pytest -v`.
> - **Κλείσιμο Βήματος:** Ενημέρωση `[x]` στο `PROGRESS.md`, καταγραφή αλλαγών στην «Τρέχουσα Κατάσταση», ενημέρωση `ARCHITECTURE.md` (μόνο αν αλλάξουν routes/πίνακες/αρχεία) και **copy-paste prompt block** για το επόμενο chat.

---

## Πλάνο Υλοποίησης (56 Ατομικά Βήματα — 38 Ολοκληρωμένα + 18 Ενοποιημένα)

### - [x] Βήμα 1: Διπλή εξουσιοδότηση `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Διασταύρωση ρόλων`
- **Αρχεία:** `app/iam/policy_engine.py`, `tests/test_silo_policy_engine.py`
- **Τι θα γίνει:**
  - Πρόσθεσε έλεγχο ανάγνωσης και εγγραφής στα δύο silos για ίδιο οργανισμό, κτήριο, ενεργό δικαίωμα ιδιοκτήτη, διαμέρισμα και δικαιούχο. Δοκίμασε org_admin μόνο, άλλο ακίνητο, λήξη και ανάκληση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_silo_policy_engine.py`.

### - [x] Βήμα 2: Οικονομική ταυτότητα `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σχέσεις πληρωτή`
- **Αρχεία:** `app/domain/ledger.py`, `app/domain/building.py`, `tests/test_domain_types.py`
- **Τι θα γίνει:**
  - Όρισε κλειδί σχέσης, διακριτό καταβάλλοντα και τρόπο είσπραξης, συμμετοχές submeter και στιγμιότυπα μέτρησης. Έλεγξε συνιδιοκτήτη και συγκάτοικο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_domain_types.py`.

### - [x] Βήμα 3: Συμβόλαια κινήσεων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Τύποι εγγραφών`
- **Αρχεία:** `app/domain/ledger.py`, `app/repositories/interfaces.py`, `tests/test_domain_types.py`
- **Τι θα γίνει:**
  - Πρόσθεσε εγγραφές παρόχου, απαιτήσεων, πηγών πίστωσης, δεσμεύσεων και αντιλογισμών με νόμισμα και σταθερά αναγνωριστικά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_domain_types.py`.

### - [x] Βήμα 4: Μετρητές και συμμετοχές `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Σύνθετα FK`
- **Αρχεία:** `app/db/models/building.py`, `alembic/versions/0016_metering.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Σχήμα προφίλ, φυσικού μετρητή, μετρήσεων και αντικαταστάσεων, βάση χωρίς δαπάνη, μοναδικότητα συμμετοχής και όρια κτηρίου. Έλεγξε αναβάθμιση και υποβάθμιση κενής βάσης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

### - [x] Βήμα 5: Δαπάνη και απαίτηση `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Περιορισμοί στόχων`
- **Αρχεία:** `app/db/models/ledger.py`, `alembic/versions/0017_expenses.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Σύνδεσε μετρήσεις, πληρωμές προμηθευτή, δικαιούχο, πηγή χρημάτων και πολλούς υπόχρεους. Επέβαλε αποκλειστικότητα μηνιαίας και αυτοτελούς χρέωσης, κατάργησε κατηγορία και παλαιές σημαίες στο τελικό σχήμα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

### - [x] Βήμα 6: Είσπραξη και πιστώσεις `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Ακεραιότητα καθολικού`
- **Αρχεία:** `app/db/models/ledger.py`, `alembic/versions/0018_credits.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Όρισε κοινή ταυτότητα είσπραξης με κατανομές ανά πεδίο, πηγές και χρήσεις πίστωσης, αντιλογισμούς, αντικριστές εγγραφές, FK ανά οργανισμό και μοναδικότητα επανάληψης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

### - [x] Βήμα 7: Δεσμευμένες προκαταβολές `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Κύκλος εκκαθάρισης`
- **Αρχεία:** `app/db/models/ledger.py`, `alembic/versions/0019_advances.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Σύνδεσε αίτημα, αναλογίες, δεσμευμένες καταβολές και πραγματική αγορά με μοναδική εκκαθάριση. Έλεγξε καθαρή εγκατάσταση μέχρι head και απαγόρευση διπλής σύνδεσης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

### - [x] Βήμα 8: Αποθήκευση μετρήσεων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Αντιστοίχιση ORM`
- **Αρχεία:** `app/repositories/_building_mappers.py`, `app/repositories/building_repo.py`, `tests/test_building_repo.py`
- **Τι θα γίνει:**
  - Διάβασε συμμετοχές και προεπιλογή είσπραξης. Ανάκτησε ιστορικό μετρητή κατά ημερομηνία χωρίς διαρροή σε άλλο κτήριο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_building_repo.py`.

### - [x] Βήμα 9: Αντιστοίχιση εγγραφών δαπανών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ευθυγράμμιση domain και ORM mappers`
- **Αρχεία:** `app/domain/ledger.py`, `app/repositories/_ledger_mappers.py`, `tests/test_domain_types.py`
- **Τι θα γίνει:**
  - Ευθυγράμμισε εγγραφές δαπάνης, αναλογιών κόστους/απαιτήσεων, πληρωμών προμηθευτή, εισπράξεων, εκκαθαρίσεων προκαταβολών και αντικριστών εγγραφών με το σχήμα 0017–0019 και τους pure ORM mappers (χωρίς τα καταργημένα πεδία `category`/`include_in_monthly_sheet`/`track_settlement` στο ORM mapping).
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_domain_types.py`.

### - [x] Βήμα 10: Αποθήκευση δαπανών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σύνδεση αναλογιών`
- **Αρχεία:** `app/repositories/interfaces.py`, `app/repositories/ledger_repo.py`, `tests/test_ledger_repo.py`
- **Τι θα γίνει:**
  - Χαρτογράφησε δαπάνη, κόστος ανά διαμέρισμα, οριστικές απαιτήσεις, προμηθευτή και πληρωμές στη θύρα και τον προσαρμογέα καθολικού. Δοκίμασε ομαδική ανάγνωση και πλήρη επαναφόρτωση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_ledger_repo.py`.

### - [x] Βήμα 11: Καθολικό ανά σχέση `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Περιορισμός πρόσβασης`
- **Αρχεία:** `app/repositories/finance_repo.py`, `app/repositories/interfaces.py`, `tests/test_finance_repo.py`
- **Τι θα γίνει:**
  - Υλοποίησε φιλτραρισμένη ανάκτηση πριν από άθροιση, κλείδωμα πηγών και καταγραφή εισπράξεων, πιστώσεων, προκαταβολών και αντίστροφων εγγραφών. Έλεγξε ξένη σχέση και νόμισμα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_finance_repo.py`.

### - [x] Βήμα 12: Κανόνες προφίλ `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Επικύρωση μελών`
- **Αρχεία:** `app/services/_property_helpers.py`, `app/services/property_service.py`, `tests/test_property_service.py`
- **Τι θα γίνει:**
  - Ενοποίησε σε submeter. Δέξου μοναδικά επιλεγμένα διαμερίσματα του κτηρίου, χωρίς ενδείξεις ή ποσοστό κλειστού. Διατήρησε τον έλεγχο 1000‰ για χιλιοστά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_property_service.py`.

### - [x] Βήμα 13: Σχήματα προφίλ `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Δηλωτικά πεδία`
- **Αρχεία:** `app/schemas/property.py`, `app/services/_property_auth.py`, `tests/test_buildings_and_leases_api.py`
- **Τι θα γίνει:**
  - Εναρμόνισε είσοδο και έξοδο για συμμετοχές, μετρητή, αρχική ένδειξη και τρόπο είσπραξης. Αφαίρεσε το metered και τις ενδείξεις από τα μερίδια.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py`.

### - [x] Βήμα 14: Υπολογισμός μετρητών `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Ακρίβεια Decimal`
- **Αρχεία:** `app/engines/allocation_engine.py`, `tests/test_allocation_engine.py`
- **Τι θα γίνει:**
  - Επέκτεινε allocate_metered_utility με όριο μηδενισμού και διατήρησε αντικατάσταση, έναντι και εκκαθαριστικό. Έλεγξε 9998→5, άγνωστη βάση, μηδενική χρήση και τα έξι ποσά του εγχειριδίου.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_allocation_engine.py`.

### - [x] Βήμα 15: Έκδοση μετρήσεων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ιστορική συνέπεια`
- **Αρχεία:** `app/services/meter_service.py`, `app/services/expense_service.py`, `tests/test_expense_service.py`
- **Τι θα γίνει:**
  - Προεπισκόπηση και αποθήκευση των ίδιων ενδείξεων, βάσεων και μελών. Έλεγξε αλλαγή ενοίκου, νέα συμμετοχή, διόρθωση και απαγόρευση σιωπηρής επανέκδοσης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_expense_service.py`.

### - [x] Βήμα 16: Χρέωση περιόδου `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Άθροιση ανά υπόχρεο`
- **Αρχεία:** `app/engines/billing_cycle_engine.py`, `app/engines/split_ledger_engine.py`, `tests/test_billing_cycle_engine.py`
- **Τι θα γίνει:**
  - Πέρασε τις υπολογισμένες αναλογίες στην κατάσταση. Έκδωσε έναν στόχο ανά περίοδο, διαμέρισμα και υπόχρεο, χωρίς αυτοτελείς δαπάνες ή κατανομές είσπραξης σε γραμμές.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_billing_cycle_engine.py`.

### - [x] Βήμα 17: Αυτοτελείς απαιτήσεις `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Κατανομή με ακρίβεια`
- **Αρχεία:** `app/engines/_split_ledger_payers.py`, `app/services/_expense_allocations.py`, `tests/test_split_ledger_engine.py`
- **Τι θα γίνει:**
  - Επίλυσε ιδιοκτήτες ή μισθωτές της περιόδου ανά διαμέρισμα ακόμη και για προφίλ πολλών μονάδων. Έλεγξε 50/50, ημερομηνίες και υπόλοιπα στρογγυλοποίησης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_split_ledger_engine.py`.

### - [x] Βήμα 18: Ενιαία δαπάνη `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ροή έκδοσης`
- **Αρχεία:** `app/services/expense_service.py`, `app/services/_expense_files.py`, `tests/test_expense_service.py`
- **Τι θα γίνει:**
  - Δέξου προφίλ ή μία μονάδα, προεπιλογή με αλλαγή πριν την έκδοση, πρόχειρο, επαναλαμβανόμενη και διαχωρισμό. Αφαίρεσε ειδική παρακολούθηση και ελεύθερη κατηγορία.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_expense_service.py`.

### - [x] Βήμα 19: Πάροχος και διορθώσεις `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Χωριστές πληρωμές`
- **Αρχεία:** `app/services/expense_service.py`, `app/services/provider_payments.py`, `tests/test_expense_service.py`
- **Τι θα γίνει:**
  - Κατάγραψε μερικές καταβολές, προσωπική χρηματοδότηση και αναγνωρισμένο έξοδο τρίτου με πηγή. Συμφώνησε 70+30 χωρίς μεταβολή εισπράξεων, διόρθωση με αντίστροφη εγγραφή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_expense_service.py`.

### - [x] Βήμα 20: Μηνιαία οριστικοποίηση `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σταθερή έκδοση`
- **Αρχεία:** `app/services/common_charges_service.py`, `app/services/_common_charges_adjustments.py`, `tests/test_common_charges_service.py`
- **Τι θα γίνει:**
  - Σύνδεσε μηνιαία απαίτηση με ανάλυση κόστους και ρητές διορθώσεις. Έλεγξε δεύτερη έκδοση, προγενέστερα υπόλοιπα και 8 € έναντι 20 €.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_common_charges_service.py`.

### - [x] Βήμα 21: Κατανομή εισπράξεων `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: FIFO πολλών στόχων`
- **Αρχεία:** `app/engines/receipt_engine.py`, `app/services/_payment_allocations.py`, `tests/test_receipt_engine.py`
- **Τι θα γίνει:**
  - Υλοποίησε δόσεις, FIFO και χειροκίνητη επιλογή ανά επιλέξιμη σχέση, κοινό εισπράττοντα και νόμισμα. Έλεγξε 30+40+30, 3×500 και πλεόνασμα ακριβώς μία φορά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_receipt_engine.py`.

### - [x] Βήμα 22: Δικαιώματα εισπράξεων `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Έλεγχος ανά στόχο`
- **Αρχεία:** `app/services/_payment_auth.py`, `app/services/payment_service.py`, `tests/test_payment_service.py`
- **Τι θα γίνει:**
  - Επανέλεγξε κάθε στόχο και δικαιούχο στην επιβεβαίωση. Κάλυψε χωριστό καταβάλλοντα, απαγόρευση άλλου διαμερίσματος και απόρριψη όλου του αιτήματος αν λήξει ρόλος.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payment_service.py`.

### - [x] Βήμα 23: Ενιαία καταβολή `[Δυσκολία: High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Σύνθετη συναλλαγή`
- **Αρχεία:** `app/services/_payment_recording.py`, `app/services/_payment_replay.py`, `tests/test_payment_service.py`
- **Τι θα γίνει:**
  - Κατάγραψε μία επιβεβαιωμένη είσπραξη με πολλούς στόχους και υπόλοιπο πίστωσης. Έλεγξε 451,04 €, επανάληψη, προσωρινή καταβολή, αποτυχία τελευταίας γραμμής και αναίρεση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payment_service.py`.

### - [x] Βήμα 24: Ελεύθερο πιστωτικό `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Όρια και ισότητες`
- **Αρχεία:** `app/services/credit_service.py`, `app/services/_payment_reconcile.py`, `tests/test_credit_service.py`
- **Τι θα γίνει:**
  - Υλοποίησε δημιουργία από όλες τις πηγές, διάθεση, επιστροφή και αντιλογισμό. Κλείδωσε πηγή και απαίτηση. Έλεγξε διπλή χρήση, 50−32 και μηδενικό καθαρό με ανοικτή οφειλή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_credit_service.py`.

### - [x] Βήμα 25: Αυτόματοι συμψηφισμοί `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Απομόνωση υπολοίπων`
- **Αρχεία:** `app/services/common_charges_service.py`, `app/services/rent_billing_service.py`, `tests/test_credit_service.py`
- **Τι θα γίνει:**
  - Εφάρμοσε FIFO μόνο σε κοινόχρηστα προς κοινόχρηστα και ενοίκιο ίδιας μίσθωσης και δικαιούχου. Έλεγξε 18−12−6, συγκατοίκους και αποκλεισμό δεσμευμένων.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_credit_service.py`.

### - [x] Βήμα 26: Χειροκίνητος συμψηφισμός `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Δύο δικαιοδοσίες`
- **Αρχεία:** `app/services/credit_service.py`, `app/services/inter_silo_settlement.py`, `tests/test_credit_service.py`
- **Τι θα γίνει:**
  - Επίλεξε πηγή, στόχο, ποσό και προαιρετική σημείωση. Κατάγραψε ατομικά και τις δύο πλευρές, διακριτή απόδοση μετρητών, καμία μεταφορά μεταξύ προσώπων ή διαμερισμάτων. Δοκίμασε αναίρεση σε σφάλμα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_credit_service.py`.

### - [x] Βήμα 27: Κύκλος προκαταβολής `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Μεταβάσεις κατάστασης`
- **Αρχεία:** `app/services/advance_service.py`, `app/engines/advance_engine.py`, `tests/test_advance_service.py`
- **Τι θα γίνει:**
  - Πρόχειρο, έκδοση, μερική είσπραξη, δέσμευση, ακύρωση και μοναδική εκκαθάριση από πραγματικές καταβολές. Έλεγξε 1.000/800/950 → 15 πίστωση, 180 οφειλή, 15 πίστωση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_advance_service.py`.

### - [x] Βήμα 28: Αγορά πετρελαίου `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σύνδεση αποθήκης`
- **Αρχεία:** `app/services/_oil_purchase_allocations.py`, `app/services/oil_service.py`, `tests/test_oil_and_lease_services.py`
- **Τι θα γίνει:**
  - Σύνδεσε προκαταβολή με αγορά και προέλευση χρεώσεων αντί κατηγορίας. Έλεγξε μία ενημέρωση δεξαμενής, αποθεματικό και απουσία διπλής χρέωσης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_oil_and_lease_services.py`.

### - [x] Βήμα 29: Αποχώρηση `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Εκκρεμότητες μίσθωσης`
- **Αρχεία:** `app/services/rent_settlement_service.py`, `app/services/_rent_oil_closeout.py`, `tests/test_rent_settlement.py`
- **Τι θα γίνει:**
  - Εμφάνισε πιστώσεις, υπόλοιπα, δεσμεύσεις και πετρέλαιο του συγκεκριμένου πληρωτή. Εγγύηση μόνο μέσω εκκαθάρισης. Δοκίμασε αλλαγή μίσθωσης χωρίς μεταφορά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_settlement.py`.

### - [x] Βήμα 30: Λεξικά διεπαφής `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Συγχρονισμός κλειδιών`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_frontend_foundation.py`
- **Τι θα γίνει:**
  - Πρόσθεσε κοινά κλειδιά για §9, μηνύματα σφαλμάτων και προσβάσιμες ετικέτες και των δύο γλωσσών. Έλεγξε ισότητα συνόλων και παραμέτρων.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_foundation.py` και έλεγχος UI σε δύο γλώσσες.

### - [x] Βήμα 31: Προβολή προφίλ `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Δεδομένα φόρμας`
- **Αρχεία:** `app/presenters/building_presenter.py`, `app/frontend/js/views/_building_profiles_helpers.js`, `tests/test_presenters_building_and_leases.py`
- **Τι θα γίνει:**
  - Απόδωσε επιλογές submeter, μέλη και προεπιλογή. Έλεγξε αλλαγή μεθόδου χωρίς υπολειπόμενες τιμές ή κλειστό ποσοστό.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_building_and_leases.py` και έλεγχος UI σε δύο γλώσσες.

### - [x] Βήμα 32: API και φόρμα προφίλ `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σύνδεση UI`
- **Αρχεία:** `app/routers/buildings.py`, `app/frontend/js/core/_api_buildings_leases.js`, `app/frontend/js/views/_building_profiles_tab.js`
- **Τι θα γίνει:**
  - Συγχρόνισε δημιουργία και επεξεργασία με checkbox ανά διαμέρισμα, προεπιλογή είσπραξης και χωριστή καταχώρηση βάσης μετρητή. Άνοιξε ξανά αποθηκευμένο προφίλ.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py` και έλεγχος UI σε δύο γλώσσες.

### - [x] Βήμα 33: Σχήματα οικονομικών πράξεων `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Δηλωτικό API`
- **Αρχεία:** `app/schemas/ledger.py`, `app/schemas/finance.py`, `tests/test_expenses_and_charges_api.py`
- **Τι θα γίνει:**
  - Όρισε ρητούς τύπους αιτημάτων και αποκρίσεων για έκδοση, μετρήσεις, πάροχο, είσπραξη, προκαταβολή, συμψηφισμό, επιστροφή και αντιλογισμό. Έλεγξε αποκλειστικά πεδία και όρια ποσών.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_expenses_and_charges_api.py`.

### - [x] Βήμα 34: Προβολή δαπανών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σύνολα παρόχων`
- **Αρχεία:** `app/presenters/expenses_presenter.py`, `app/presenters/common_charges_presenter.py`, `tests/test_presenters_expenses_and_charges.py`
- **Τι θα γίνει:**
  - Προβολή προφίλ, τρόπου, βάσεων και πληρωτέου προμηθευτή. Αφαίρεσε παλιές καταστάσεις, εξάρτηση από κατηγορία και απόδοση εισπράξεων ανά τιμολόγιο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_expenses_and_charges.py`.

### - [x] Βήμα 35: Φόρμα δαπάνης `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Μετρήσεις ανά μέλος`
- **Αρχεία:** `app/routers/expenses.py`, `app/frontend/js/core/_api_ledger.js`, `app/frontend/js/views/_expenses_modals.js`
- **Τι θα γίνει:**
  - Συγχρόνισε POST /api/v2/expenses, επεξεργασία, διαχωρισμό και προεπισκόπηση. Εμφάνισε τύπο, συμμετέχοντες, βάση, μέτρηση, ποσοστό και ποσό. Σύγκρινε αποτέλεσμα με §3 οδηγού.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_expenses_and_charges_api.py` και έλεγχος UI σε δύο γλώσσες.

### - [x] Βήμα 36: Λίστα και πάροχος `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ενέργειες δαπάνης`
- **Αρχεία:** `app/routers/expenses.py`, `app/frontend/js/core/_api_ledger.js`, `app/frontend/js/views/expenses.js`
- **Τι θα γίνει:**
  - Πρόσθεσε POST /api/v2/expenses/{uuid}/provider-payments και ενέργειες έκδοσης και διόρθωσης. Σύνδεσε φίλτρα, διάλογο και μερική πληρωμή με επαναφόρτωση της περιόδου.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_expenses_and_charges_api.py` και έλεγχος UI σε δύο γλώσσες.

### - [x] Βήμα 37: Κάρτες κοινοχρήστων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Προβολές ποσών`
- **Αρχεία:** `app/frontend/js/views/_expenses_renderers.js`, `app/frontend/js/views/_common_charges_renderers.js`, `app/frontend/js/views/common_charges.js`
- **Τι θα γίνει:**
  - Προβολές Όλες, Απλήρωτες, Πληρωμένες και μηνιαίες απαιτήσεις με εμφανές υπόλοιπο. Έλεγξε επιλογή περιόδου και ενέργειες μόνο όπου επιτρέπονται.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε δύο γλώσσες.

### - [x] Βήμα 38: Καρτέλα πληρωτή `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Απόκρυψη στοιχείων`
- **Αρχεία:** `app/presenters/payments_presenter.py`, `app/presenters/_report_ledger.py`, `tests/test_presenters_payments_and_reports.py`
- **Τι θα γίνει:**
  - Φίλτρα πριν από σύνολα, πιστωτικό ανά δικαιούχο, δεσμευμένα χωριστά και ιστορικό με δυνατότητες ανά πράξη. Δοκίμασε ανίχνευση ξένης οφειλής από ποσό ή περιγραφή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_payments_and_reports.py`.

### - [x] Βήμα 39: Ανείσπρακτα & Προκαταβολές (Routers + Views) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ενοποίηση UI & routes ανείσπρακτων/προκαταβολών`
- **Αρχεία:** `app/routers/_ui_payments.py`, `app/routers/expenses.py`, `app/frontend/js/core/_api_ledger.js`, `app/frontend/js/views/payments.js`, `app/frontend/js/views/expenses.js`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §2 & §8 (`PaymentsPresenter` / `AdvanceService` endpoints)
- **Τι θα γίνει:**
  - Σύνδεσε καρτέλα «Ανείσπρακτα» στο `payments.js` με φίλτρα `Όλα | Κοινόχρηστα | Αυτοτελείς | Προκαταβολές`, διαμέρισμα, πρόσωπο/ιδιότητα, ανοιχτές περιόδους και άμεση είσπραξη (`_ui_payments.py`).
  - Δήλωσε στατικές διαδρομές `/api/v2/expenses/advances` πριν από δυναμικά `/{expense_uuid}` στο `expenses.py` (πρόχειρο, έκδοση, μερική είσπραξη, αγορά, εκκαθάριση, ακύρωση) και σύνδεσε στο `_api_ledger.js` και `expenses.js`.
  - Διατήρησε `<450` γραμμές ανά `.js`/`.py`, συγχρονισμένα κλειδιά σε `el.json` & `en.json` και responsive cards (`<768px`).
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_ui_api.py tests/test_expenses_and_charges_api.py`.

### - [x] Βήμα 40: Ενιαίος Διάλογος Είσπραξης, Πιστώσεων & Συμψηφισμών `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Ενιαίο API/UI πληρωμών, credits & dual-silo`
- **Αρχεία:** `app/routers/payments.py`, `app/frontend/js/core/_api_ledger.js`, `app/frontend/js/views/_payments_modals.js`, `tests/test_payments_and_reports_api.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §6 (`PaymentService`, `CreditService`, `InterSiloSettlementService`) & §8
- **Τι θα γίνει:**
  - Συγχρόνισε `POST /api/v2/payments` (καταβάλλων, επιλογή FIFO ή ρητών περιόδων/στόχων, πρόβλεψη πλεονάσματος πίστωσης, επιβεβαίωση, αντιλογισμός, απόδειξη).
  - Σύνδεσε `/api/v2/payments/credits` & inter-silo settlements (εφαρμογή ελεύθερης πίστωσης, επιστροφή, χειροκίνητος συμψηφισμός `building`↔`ownership`, απόδοση μετρητών) με αυστηρό Zero Enumeration (404 σε ξένο UUID) και επανέλεγχο πριν από εγγραφή.
  - Κάλυψε API tests για πολλούς στόχους, απουσία ξένων πεδίων, άρνηση διαλόγου και αλλαγή δικαιωμάτων.
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_payments_and_reports_api.py`.

### - [x] Βήμα 41: Σύντομες Εισπράξεις & Διάλογοι Μίσθωσης `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συνέπεια quick/rent/settlement dialogs`
- **Αρχεία:** `app/frontend/js/views/_quick_payment_dialog.js`, `app/frontend/js/views/_rent_payment_dialog.js`, `app/frontend/js/views/_lease_settlement_dialog.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §9 (`_quick_payment_dialog.js`, `_rent_payment_dialog.js`, `_lease_settlement_dialog.js`)
- **Τι θα γίνει:**
  - Ενοποίησε επιλογή στόχων, `Idempotency-Key` και επιτρεπόμενων ενεργειών με την κύρια καρτέλα (`payments.js`).
  - Στο `_lease_settlement_dialog.js`, εμφάνισε τις εκκρεμότητες του συγκεκριμένου πληρωτή (πιστώσεις, δεσμευμένες προκαταβολές, ανοικτό πετρέλαιο, εγγύηση μόνο μέσω εκκαθάρισης) και απέτρεψε άνοιγμα διαλόγου χωρίς δικαίωμα.
- **Επαλήθευση:** `[Tier 1: Fast Static]` έλεγχος JSON (`el.json`/`en.json`), `<450` γραμμών και selectors (καλύπτεται από pytest στο Βήμα 54).

### - [x] Βήμα 42: Πύλη Ενοίκου & Εντολές Πληρωμής `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Ιδιωτικότητα συγκατοίκων & εκδοθέντες στόχοι`
- **Αρχεία:** `app/presenters/_portal_payments.py`, `app/presenters/portal_tenant.py`, `app/frontend/js/portals/_tenant_portal_renderers.js`, `app/frontend/js/portals/_tenant_payment_dialog.js`, `tests/test_presenters_portal_and_oil.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §8 & §9 (Tenant Portal)
- **Τι θα γίνει:**
  - Περιόρισε αναλογίες, ιστορικό, ελεύθερες/δεσμευμένες πιστώσεις και αποδείξεις αυστηρά στο `lease_payer_id` του αιτούντος (Zero Enumeration μεταξύ συγκατοίκων).
  - Αντικατάστησε παλαιούς τύπους δαπάνης με εκδοθέντες στόχους (`target_uuid`), απέτρεψε εξόφληση ξένης αναλογίας και έλεγξε σενάριο δύο συγκατοίκων με αντίθετα υπόλοιπα.
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_presenters_portal_and_oil.py`.

### - [x] Βήμα 43: Καρτέλα & Προβολές Διαμερίσματος `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Διακριτές σχέσεις ανά υπόχρεο`
- **Αρχεία:** `app/presenters/_units_assessments.py`, `app/presenters/_units_settlements.py`, `app/presenters/units_presenter.py`, `app/frontend/js/views/_units_renderers.js`, `app/frontend/js/views/_unit_drawer.js`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §9 & §11 (`UnitsPresenter` & Unit Drawer)
- **Τι θα γίνει:**
  - Κατάργησε εξαρτήσεις από `category` στα presenters διαμερίσματος και παρουσίασε οφειλές/πιστώσεις αυστηρά ανά υπόχρεο (`lease_payer_id` / `unit_owner_id`), χωρίς συμψηφισμό διαφορών μεταξύ διαφορετικών προσώπων.
  - Ευθυγράμμισε `_units_renderers.js` και `_unit_drawer.js` με τα διακριτά υπόλοιπα και απέκλεισε απαγορευμένους διαλόγους.
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_presenters_units.py`.

### - [x] Βήμα 44: Αναφορές, Μισθώσεις & Πίνακας Ελέγχου `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Προέλευση δαπάνης & απομόνωση KPIs`
- **Αρχεία:** `app/presenters/reports_presenter.py`, `app/presenters/leases_presenter.py`, `app/presenters/_dashboard_kpis.py`, `app/presenters/_dashboard_actions.py`, `tests/test_presenters_payments_and_reports.py`, `tests/test_presenters_dashboard.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §8 (`ReportsPresenter`, `LeasesPresenter`, Dashboard)
- **Τι θα γίνει:**
  - Στο `reports_presenter.py` & `leases_presenter.py`: ομαδοποίηση ανά προφίλ ή άμεση χρέωση, αντικατάσταση `category == "oil"` / `"electricity"` με ρητή σχέση/προφίλ (`origin_type` / `allocation_profile_id`) και αθροίσματα ανά νόμισμα.
  - Στο `_dashboard_kpis.py` & `_dashboard_actions.py`: διαχωρισμός απλήρωτων παρόχων από ανείσπρακτα, ελεύθερων από δεσμευμένα, και ενέργειες βάσει επιτρεπόμενου στόχου (έλεγχος διαχειριστή χωρίς ιδιοκτησία).
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_presenters_payments_and_reports.py tests/test_presenters_dashboard.py`.

### - [x] Βήμα 45: UI Πίνακα Ελέγχου, Διαλόγου Πετρελαίου & Προσβασιμότητα CSS `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Καθαρό Frontend UI & WCAG`
- **Αρχεία:** `app/frontend/js/views/dashboard.js`, `app/frontend/js/views/_oil_settlement_dialog.js`, `app/frontend/css/tokens.css`, `app/frontend/css/workspace.css`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §9 (Frontend & Accessibility)
- **Τι θα γίνει:**
  - Ενημέρωσε `dashboard.js` και `_oil_settlement_dialog.js` ώστε να καταναλώνουν τα καθαρά ViewModels του Βήματος 44 χωρίς παλιά πεδία ειδικής παρακολούθησης.
  - Έλεγξε στο `tokens.css` & `workspace.css` contrast (light/dark/high-contrast), ορατό `:focus-visible`, κείμενο + σχήμα (όχι μόνο χρώμα) και mobile cards στα `360px` / tables στα `1024px`.
- **Επαλήθευση:** `[Tier 1: Fast Static]` έλεγχος `<450` γραμμών στα JS, συγχρονισμός `el.json`/`en.json` και απουσία hardcoded strings.

### - [x] Βήμα 46: Πεδία & Πρότυπα Εκτύπωσης PDF `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Στιγμιότυπα εγγράφων & διάταξη`
- **Αρχεία:** `app/_pdf_building_docs.py`, `app/services/template_service.py`, `app/routers/_data_io_pdf.py`, `app/services/_template_preview.py`, `templates/pdf/notice.html`, `templates/pdf/receipt.html`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §8 (`pdf_generator.py`, `TemplateService`)
- **Τι θα γίνει:**
  - Παροχή χωριστών placeholders για ειδοποιητήριο (`notice`), απόδειξη (`receipt`) και καρτέλα, με ανάλυση κόστους, εφαρμοσμένη πίστωση και απόκρυψη ανεπίτρεπτων στοιχείων.
  - Ενημέρωση `notice.html` (περίοδος, προηγούμενο, συμψηφισμός, πληρωτέο) και `receipt.html` (ποσό, πραγματικοί στόχοι, πλεόνασμα) για καθαρή ασπρόμαυρη εκτύπωση και παραδείγματα προεπισκόπησης.
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_template_service.py tests/test_pdf_generator.py`.

### - [x] Βήμα 47: Εισαγωγή Παραστατικών & Ingestion UI/API `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συμφωνία προχείρων & φόρμας OCR`
- **Αρχεία:** `app/ingestion/service.py`, `app/ingestion/_service_helpers.py`, `app/routers/_ingestion_helpers.py`, `app/frontend/js/views/_ingestion_drawer_lines.js`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §6 & §9 (Ingestion)
- **Τι θα γίνει:**
  - Σύνδεσε τα πρόχειρα από OCR / επιμερισμό αρχείου με τους νέους τύπους στόχου (`collection_mode`, `allocation_profile_id` / `apartment_id`, επιβεβαίωση δικαιούχου), χωρίς αυτόματη εξόφληση.
  - Συγχρόνισε payload και επιλογείς στο `_ingestion_drawer_lines.js` χωρίς παλαιά `category`/`track_settlement` flags.
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_ingestion_service.py tests/test_ingestion_api.py`.

### - [x] Βήμα 48: Μηχανές & Υπηρεσίες Περιόδων & Πετρελαίου `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Καθαρισμός παλιών flags`
- **Αρχεία:** `app/engines/_billing_annual.py`, `app/engines/_billing_recurring.py`, `app/engines/_billing_rules.py`, `app/services/_common_charges_helpers.py`, `app/engines/__init__.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §7 (`billing_cycle_engine.py`, `engines/__init__.py`)
- **Τι θα γίνει:**
  - Εφάρμοσε `collection_mode` σε ετήσιες προβολές και επαναλήψεις, απαίτησε νέες ενδείξεις σε κάθε μετρούμενη δαπάνη, αφαίρεσε παλαιές σημαίες από `_billing_rules.py`/`_common_charges_helpers.py` και συγχρόνισε το δημόσιο API στο `app/engines/__init__.py`.
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_billing_cycle_engine.py tests/test_common_charges_service.py`.

### - [x] Βήμα 49: Εκκαθάριση Δεξαμενής, Προέλευση Πετρελαίου & Εντολές Πληρωμής `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ρητές σχέσεις πετρελαίου & QR targets`
- **Αρχεία:** `app/engines/_oil_tank_settlements.py`, `app/services/_oil_settlement_debts.py`, `app/services/_oil_helpers.py`, `app/services/_oil_settlement_helpers.py`, `app/services/payment_instructions.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §6 & §7 (`oil_settlement_service.py`, `payment_instructions.py`)
- **Τι θα γίνει:**
  - Διαχώρισε πραγματική οφειλή από επιμερισμένο κόστος και διόρθωση στις εκκαθαρίσεις δεξαμενής· αντικατάστησε σημαίες με ρητές σχέσεις αγοράς/εκκαθάρισης.
  - Συγχρόνισε το `payment_instructions.py` με τον νέο στόχο οφειλής και τον επιτρεπόμενο δικαιούχο (έλεγχος διαφορετικών προορισμών).
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_oil_and_lease_services.py tests/test_payment_qr.py`.

### - [x] Βήμα 50: Κανόνες Αρχείου & Smart Importer `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σχήμα μεταφοράς & αφαίρεση παλιών πεδίων`
- **Αρχεία:** `app/importer/schema.py`, `app/importer/canonical_adapter.py`, `app/importer/_smart_extractors.py`, `app/importer/_smart_synonyms.py`, `tests/test_importer_readers.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §7 (`app/importer/`)
- **Τι θα γίνει:**
  - Όρισε σταθερές αναφορές για μέλη `submeter`, μετρήσεις, οφειλές, πληρωμές, δικαιούχους, πιστώσεις και εκκαθαρίσεις· απόρριψε διπλούς στόχους και αμφίσημες συνδέσεις.
  - Εναρμόνισε Smart extractors/synonyms για `collection_mode` και πηγή, αποφεύγοντας συμπεράσματα από τίτλους και αγνοώντας `Helper`/`Sheet1`/`Sheet2`.
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_importer_readers.py`.

### - [x] Βήμα 51: Εξαγωγή Excel & Όρια Απομόνωσης `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Silo scoping & submeter export`
- **Αρχεία:** `app/exporter/excel_exporter.py`, `app/exporter/_worksheet_writer.py`, `app/exporter/_scope.py`, `tests/test_excel_exporter.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §7 (`app/exporter/`)
- **Τι θα γίνει:**
  - Φίλτραρε νέες σχέσεις (πιστώσεις, προκαταβολές, μετρητές) στο `_scope.py` πριν την εξαγωγή.
  - Εξήγαγε επιτρεπόμενες εγγραφές και σχέσεις με `submeter`, πραγματικά ποσά και ιστορικό, αποτρέποντας διαρροές ξένων γραμμών/UUIDs.
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_excel_exporter.py`.

### - [x] Βήμα 52: Αποθήκευση & Προεπισκόπηση Εισαγωγής `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Επανέλεγχος δικαιωμάτων & idempotent upserts`
- **Αρχεία:** `app/importer/_service_building_upserts.py`, `app/importer/_service_ledger_upserts.py`, `app/importer/_service_oil_upserts.py`, `app/importer/service.py`, `app/importer/_service_guards.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §7 (`app/importer/service.py`)
- **Τι θα γίνει:**
  - Εφάρμοσε μοναδικά μέλη `submeter`, χρονικές βάσεις, δεσμευμένες προκαταβολές (χωρίς νέα αγορά) και εισαγωγή μέσω των ίδιων κανόνων έκδοσης/πίστωσης με αμετάβλητη επανεισαγωγή.
  - Δέσμευσε εύρος, σχέσεις και προειδοποιήσεις στο preview· απόρριψε αλλοιωμένες αναφορές και αυθαίρετα IAM grants με πλήρη επαναφορά σε σφάλμα.
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_data_io_api.py tests/test_roundtrip_import_export.py`.

### - [x] Βήμα 53: Μετατροπέας ODS — Φυσικό Αέριο & Ιστορικές Κινήσεις `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Ακριβής αντιστοίχιση Ευδόξου & προσήμων`
- **Αρχεία:** `scripts/_personal_expenses.py`, `scripts/_personal_ledger.py`, `scripts/convert_personal_ods.py`, `tests/test_personal_ods_converter.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §7 & §9.7 (`scripts/convert_personal_ods.py`)
- **Τι θα γίνει:**
  - Δημιούργησε προφίλ `submeter` φυσικού αερίου από επικεφαλίδες 4ου και Γκαρσονιέρας, αρχική βάση και έξι αυτοτελείς χρεώσεις μισθωτών (`506,70 €` σύνολο: `184,14 €` στον 4ο και `322,56 €` στη Γκαρσονιέρα).
  - Κατάγραψε τεκμηριωμένες πιστώσεις/συμψηφισμούς αντί εικονικών ποσών, διατήρησε δόσεις και σήμανε τις 6 κινήσεις (`107,03 €`), την απόκλιση Ισογείου (`15,26 €` vs `16,32 €`) και ασαφείς πληρωμές για έλεγχο.
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_personal_ods_converter.py`.

### - [x] Βήμα 54: Συγκεντρωτικά Συμβόλαια API & UI `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Επαλήθευση φορμών, εισπράξεων & selectors`
- **Αρχεία:** `tests/test_buildings_and_leases_api.py`, `tests/test_expenses_and_charges_api.py`, `tests/test_ui_api.py`, `tests/test_frontend_shells_contract.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §10 (Contract Suites)
- **Τι θα γίνει:**
  - Πρόσθεσε API tests για συμμετοχές `submeter`, μεταβολές μετρητών, μερική πληρωμή παρόχου, εκκαθάριση προκαταβολής (Βήματα 32, 35, 36, 39) και έλεγχο αρνήσεων/selectors σε δύο γλώσσες (Βήματα 37, 41, 43).
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py tests/test_expenses_and_charges_api.py tests/test_ui_api.py tests/test_frontend_shells_contract.py`.

### - [x] Βήμα 55: Ισοδυναμία ODS & XLSX Roundtrip `[Δυσκολία: High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Ολοκληρωμένη επαλήθευση μεταφοράς`
- **Αρχεία:** `tests/test_personal_ods_converter.py`, `tests/test_roundtrip_import_export.py`
- **Context (Στοχευμένο):** `ARCHITECTURE.md` §10 (`test_roundtrip_import_export.py`)
- **Τι θα γίνει:**
  - Σε προσωρινές βάσεις σύγκρινε direct import και παραγόμενο XLSX δύο φορές (με συνθετικά fixtures και διαθέσιμο πρωτότυπο ODS), επαληθεύοντας ιστορικό, υπόλοιπα, δημιουργία ενεργών ιδιοκτητών μόνο με ρητή έγκριση και μηδέν εγγραφές στην πραγματική βάση.
- **Επαλήθευση:** `[Tier 2: Targeted Pytest]` `python3.10.exe -m pytest -v tests/test_personal_ods_converter.py tests/test_roundtrip_import_export.py`.

### - [x] Βήμα 56: Τελική Αποδοχή, Καθαρισμός & Ενημέρωση Τεκμηρίωσης `[Δυσκολία: High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Διασταύρωση §9, οδηγού & πλήρης σουίτα`
- **Αρχεία:** `tests/test_finance_workflow.py`, `docs/FINANCE_MANUAL.md`, `docs/FINAL_SYSTEM_ARCHITECTURE.md`, `ARCHITECTURE.md`
- **Context (Στοχευμένο):** `docs/FINAL_SYSTEM_ARCHITECTURE.md` §9 & `docs/FINANCE_MANUAL.md`
- **Τι θα γίνει:**
  - Γράψε end-to-end tests αποδοχής (`test_finance_workflow.py`) για κάθε σενάριο της §9 και του εγχειριδίου (ταυτόχρονη χρήση πίστωσης, αναίρεση, αρνήσεις API/UI/PDF/XLSX).
  - Έλεγξε όλο το codebase για υπολείμματα παλιών συμβολαίων (`include_in_monthly_sheet`, `track_settlement`, `bill_type`), ενημέρωσε `FINANCE_MANUAL.md` και `ARCHITECTURE.md` και τρέξε όλη τη σουίτα.
- **Επαλήθευση:** `[Tier 3: Full Suite]` `python3.10.exe -m pytest -v`.

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Βήμα 56 (Ολοκληρώθηκαν και τα **56/56** βήματα!).
  - **Νέα σουίτα αποδοχής:** `tests/test_finance_workflow.py` (6/6 passed — πλήρης επαλήθευση §9 & `docs/FINANCE_MANUAL.md`: draft/mode switch/lock, `70+30` provider payments + reversal + third-party credit, 6 λογαριασμοί φυσικού αερίου Ευδόξου `506,70 € = 184,14 + 322,56` + rollover `9998→5=7` + correction, partial `8/20`, FIFO `30+40+30`, combined `451,04 €` receipt HTML/PDF & reversal, προκαταβολή πετρελαίου `1.000/800/950 → +15/180/+15` + cancellation, πίστωση `50−32=18→12→6→20(14)` + concurrent 2-thread lock guard + `100 €` inter-silo settlements/cash/reversal + roommate isolation + API/UI/PDF/XLSX denials).
  - **Πραγματικά bugs & wiring gaps που εντοπίστηκαν και διορθώθηκαν:** `finance_repo` wiring σε `app/routers/{buildings,leases,common_charges,rent,payments,_ui_payments}.py`, surplus `CreditSourceRecord` sync & unconsumed reversal guard σε `app/services/{payment_service,_payment_recording}.py`, `combined` receipt PDF/HTML (`evaluate_dual_silo`, multi-domain lines, multi-apartment standalone submeter bills) στο `app/routers/_data_io_pdf.py`, canonical `collection_mode`/`status`/`silo` στα `app/schemas/ledger.py`, `app/routers/{expenses,_expenses_helpers}.py`, `app/frontend/js/views/_expenses_modals.js`, και `collection_mode == "standalone"` guard στο `app/exporter/_scope.py`.
  - **Τεκμηρίωση & Legacy Audit:** Ενημερώθηκαν `docs/FINANCE_MANUAL.md`, `docs/FINAL_SYSTEM_ARCHITECTURE.md`, `ARCHITECTURE.md` (συμπερ. ακριβούς καταγραφής των remaining compat shims vs meter-reading `bill_type` και των 10 service files >500 γραμμών).
  - **Πλήρης σουίτα:** Αρχικό `python3.10.exe -m pytest -v --tb=short` → `1,505 passed, 3 failed, 1 skipped, 4 warnings` (`14m23s`). Διορθώθηκαν και οι 3 αστοχίες (`tests/test_presenters_portal_and_oil.py` ×2, `tests/test_supply_account_service.py` ×1) και επαληθεύτηκαν πράσινες (**1,508 passed, 0 failed, 1 skipped**).
- **Επόμενο βήμα:** Όλα τα βήματα (56/56) ολοκληρώθηκαν! Εκτέλεσε `/clean-progress` με **Δυσκολία (Low)** για συγχρονισμό και καθαρισμό του `PROGRESS.md`.
- **Προετοιμασία 23/12/2026:** [x] Καταγραφή αποφάσεων και εγχειριδίου. Αρχεία `docs/FINAL_SYSTEM_ARCHITECTURE.md`, `docs/FINANCE_MANUAL.md`, `ARCHITECTURE.md`, `PROGRESS.md`, `docs/plans/PROGRESS_20261223_finance.md`.
- **Εκκρεμότητες:** Καμία στο πλάνο. Προαιρετικό test για το πρωτότυπο `single_file.ods` παραλείπεται (`skipped`) όσο λείπει από το workspace. Μελλοντική προαιρετική εργασία: πλήρης αφαίρεση των remaining Excel/API compat shims (`include_in_monthly_sheet`/`track_settlement`/expense `bill_type`) και διάσπαση των 10 service modules >500 γραμμών (allowlist στο `tests/test_supply_account_service.py`).

---

<details>
<summary>Προηγούμενη κατάσταση (Βήμα 38)</summary>

- **Τελευταίο ολοκληρωμένο βήμα:** Βήμα 38 (`app/presenters/payments_presenter.py`, `app/presenters/_report_ledger.py`, `tests/test_presenters_payments_and_reports.py`).

</details>

<details>
<summary>Προηγούμενη κατάσταση και έλεγχοι πριν από το νέο πλάνο</summary>

### Πλάνο Υλοποίησης

#### Τρέχουσα Κατάσταση

##### Έλεγχος προφίλ με μετρητές

- [x] Ελέγχθηκαν το πρωτότυπο `single_file.ods`, το `koinihrista_corrected.xlsx` και η διαδρομή προφίλ και δαπανών. Το XLSX έχει έξι δαπάνες αερίου χωρίς προφίλ, με ενδείξεις μόνο στις σημειώσεις. Η ανεξάρτητη εκτέλεση της `allocate_metered_utility` με τις επτά μετρήσεις του ODS έδωσε 322,56 € στη Γκαρσονιέρα και 184,14 € στον 4ο. Αλλαγή μόνο στο `PROGRESS.md`.
- Επόμενο βήμα υλοποίησης είναι η ενοποίηση της μεθόδου σε `submeter`, η επιλογή συμμετοχής ανά διαμέρισμα και η αποθήκευση μετρήσεων ανά δαπάνη με αρχική ένδειξη αναφοράς. Να ελεγχθούν οι δύο διαδρομές εισαγωγής χωρίς αυτόματη αλλαγή υπόχρεου ή ένταξη στα μηνιαία κοινόχρηστα.

##### Εισαγωγή πολλών κτηρίων από το UI

- [x] Εύρος οργανισμού ως προεπιλογή για τον διαχειριστή οργανισμού, με ελληνικό και αγγλικό μήνυμα για γραμμές εκτός του επιλεγμένου κτηρίου.
- [x] Προαιρετική δημιουργία ενεργών λογαριασμών ιδιοκτητών μέσω τυπικής εισαγωγής με συγχώνευση σε επίπεδο οργανισμού. Η προεπισκόπηση δεσμεύει την επιλογή και οι λογαριασμοί, οι συνδέσεις ιδιοκτησίας και οι ρόλοι αποθηκεύονται στην ίδια συναλλαγή με την εισαγωγή.
- [x] Πέρασαν και τα 52 στοχευμένα τεστ των `tests/test_data_io_api.py`, `tests/test_frontend_shells_contract.py` και `tests/test_personal_ods_converter.py`. Το `koinihrista_corrected.xlsx` επαληθεύτηκε σε προσωρινή βάση με 670 εγγραφές, 171 κινήσεις, 2 ενεργούς ιδιοκτήτες, 12 ρόλους διαμερίσματος και επανεισαγωγή χωρίς διπλοεγγραφές.
- Αρχεία — `app/importer/_owner_accounts.py`, `app/importer/_service_building_upserts.py`, `app/importer/_service_guards.py`, `app/importer/schema.py`, `app/importer/service.py`, `app/routers/data_io.py`, `app/routers/_data_io_helpers.py`, `app/frontend/js/core/_api_onboarding_settings.js`, `app/frontend/js/views/import_export.js`, `app/frontend/js/views/_import_export_renderers.js`, `app/frontend/locales/{el,en}.json`, `tests/test_data_io_api.py`, `ARCHITECTURE.md`, `PROGRESS.md`.

##### 23/12/2026 — Προσωπική μετατροπή ODS

- [x] Ανάγνωση των διπλών επικεφαλίδων, αναγνώριση πραγματικών πληρωμών, δόσεων και συμψηφισμών.
- [x] Σύνδεση των 19 ιστορικών μισθώσεων και ιδιοχρήσεων με 19 υπόχρεους, 12 διαμερίσματα και τις ιδιοκτησίες. Στο direct import δημιουργούνται 2 ενεργοί χρήστες χωρίς κωδικό με 12 ρόλους ιδιοκτήτη. Το XLSX δεν εκχωρεί πρόσβαση.
- [x] Επιβεβαίωση σε προσωρινές βάσεις με το διορθωμένο `single_file.ods`. Σταθερά 171 κινήσεις μετά από δύο εισαγωγές. 81 εισπράξεις ενοικίων (31.280 EUR), 83 κατανομές σε 82 περιόδους ανά μίσθωση, 57 κινήσεις κοινοχρήστων και 33 πετρελαίου. Έλεγχος ισοδυναμίας direct/XLSX για δεδομένα ακινήτων και οικονομικές εγγραφές.
- Αρχεία — `scripts/convert_personal_ods.py`, `scripts/_personal_cells.py`, `scripts/_personal_properties.py`, `scripts/_personal_expenses.py`, `scripts/_personal_ledger.py`, `scripts/_personal_iam.py`, `scripts/_personal_import.py`, `app/importer/_service_ledger_upserts.py`, `tests/test_personal_ods_converter.py`, `ARCHITECTURE.md`, `PROGRESS.md`.

- [x] `python3.10.exe -m pytest -v tests/test_personal_ods_converter.py tests/test_roundtrip_import_export.py --tb=short` — 20 passed, 1 Starlette deprecation warning.

#### Σημείο Εκκίνησης

Για εισαγωγή στο UI χρησιμοποίησε το ανανεωμένο `koinihrista_corrected.xlsx` και τη φόρμα `app/frontend/js/views/import_export.js:renderImportForm` με «Όλα τα προσβάσιμα ακίνητα», τυπική εισαγωγή, συγχώνευση και επιλεγμένη δημιουργία λογαριασμών ιδιοκτητών.

Πριν από εισαγωγή στην πραγματική βάση, έλεγχος με `scripts/convert_personal_ods.py:parse_personal_ods` και `app/importer/_service_ledger_upserts.py:recalculate_statements`. Λείπουν δαπάνες Ιανουαρίου–Φεβρουαρίου 2026 για 6 εισπράξεις (107,03 EUR). Οι συμψηφισμοί κλείνουν τις υπολογισμένες χρεώσεις και διατηρούν το πρόσημο και το διαθέσιμο ιστορικό υπόλοιπο στις παρατηρήσεις, χωρίς αυτόματο λογαριασμό αποθεματικού ενοικιαστή. Ισόγειο Δεκεμβρίου 2026 — το v2 υπολογίζει 15,26 EUR, ενώ η σημείωση αναφέρει 16,32 EUR και 0,13 EUR υπόλοιπο. Δεν έγινε εισαγωγή σε πραγματική βάση.

</details>
