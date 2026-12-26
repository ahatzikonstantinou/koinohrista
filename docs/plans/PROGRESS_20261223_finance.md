# PROGRESS.md — Δαπάνες, μετρητές, εισπράξεις και πιστωτικό πληρωτή

> **Επιλεγμένη Αρχιτεκτονική:** §9 του `docs/FINAL_SYSTEM_ARCHITECTURE.md` και σενάρια αποδοχής στο `docs/FINANCE_MANUAL.md`. Χωριστή πληρωμή παρόχου, επιμερισμός κόστους και είσπραξη ανά μηνιαία ή αυτοτελή απαίτηση.
> Ανεξάρτητες πιστώσεις ανά οικονομική σχέση, δεσμευμένες προκαταβολές και αυστηρή απομόνωση τριών silos. Καθαρή εγκατάσταση χωρίς συμβατότητα με παλιές συμβάσεις.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά. Διάβασε πρώτα ARCHITECTURE.md. Οι διαδρομές νέων αρχείων και οι αριθμοί Alembic είναι προτάσεις, έλεγξε το τρέχον head. Χρησιμοποίησε προσωρινές βάσεις και batch migrations.
> - Στο τέλος κάθε βήματος: έλεγχος syntax και στοχευμένων tests με `python3.10.exe -m pytest -v`, ενημέρωση [x] μόνο μετά από επιτυχία, καταγραφή αλλαγών και αποτελέσματος στην «Τρέχουσα Κατάσταση», επόμενο σημείο και ενημέρωση ARCHITECTURE.md για αρχεία, πίνακες ή endpoints. Πλήρης σουίτα μόνο στο τελευταίο βήμα.
> - Κάθε βήμα ορίζει έως τρία αρχεία έργου πέρα από τις υποχρεωτικές καταγραφές προόδου. Πρόσθεσε τα σενάρια στο αναφερόμενο test όταν περιλαμβάνεται στα αρχεία. Για πρόσθετο απαιτούμενο αρχείο ή εξάρτηση χώρισε πρώτα το βήμα στο ενεργό πλάνο. Μην αφήσεις σπασμένο συμβόλαιο ή προσωρινό adapter. Διατήρησε συγχρονισμένα API, JS, HTML selectors και λεξικά. Οι αλλαγές ΒΔ ελέγχονται μαζί με τα συμβόλαια πελάτη που επηρεάζουν.
> - Οι συστάσεις μοντέλων ακολουθούν το roster του create-plan. Οι διαδρομές και σύνδεσμοι στο ιστορικό αντίγραφο αναφέρονται στη ρίζα του έργου.

---

## Πλάνο Υλοποίησης (74 Ατομικά Βήματα)

### - [ ] Βήμα 1: Διπλή εξουσιοδότηση `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Διασταύρωση ρόλων`
- **Αρχεία:** `app/iam/policy_engine.py`, `tests/test_silo_policy_engine.py`
- **Τι θα γίνει:**
  - Πρόσθεσε έλεγχο ανάγνωσης και εγγραφής στα δύο silos για ίδιο οργανισμό, κτήριο, ενεργό δικαίωμα ιδιοκτήτη, διαμέρισμα και δικαιούχο. Δοκίμασε org_admin μόνο, άλλο ακίνητο, λήξη και ανάκληση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_silo_policy_engine.py`.

### - [ ] Βήμα 2: Οικονομική ταυτότητα `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σχέσεις πληρωτή`
- **Αρχεία:** `app/domain/ledger.py`, `app/domain/building.py`, `tests/test_domain_types.py`
- **Τι θα γίνει:**
  - Όρισε κλειδί σχέσης, διακριτό καταβάλλοντα και τρόπο είσπραξης, συμμετοχές submeter και στιγμιότυπα μέτρησης. Έλεγξε συνιδιοκτήτη και συγκάτοικο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_domain_types.py`.

### - [ ] Βήμα 3: Συμβόλαια κινήσεων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Τύποι εγγραφών`
- **Αρχεία:** `app/domain/ledger.py`, `app/repositories/interfaces.py`, `tests/test_domain_types.py`
- **Τι θα γίνει:**
  - Πρόσθεσε εγγραφές παρόχου, απαιτήσεων, πηγών πίστωσης, δεσμεύσεων και αντιλογισμών με νόμισμα και σταθερά αναγνωριστικά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_domain_types.py`.

### - [ ] Βήμα 4: Μετρητές και συμμετοχές `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Σύνθετα FK`
- **Αρχεία:** `app/db/models/building.py`, `alembic/versions/0016_metering.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Σχήμα προφίλ, φυσικού μετρητή, μετρήσεων και αντικαταστάσεων, βάση χωρίς δαπάνη, μοναδικότητα συμμετοχής και όρια κτηρίου. Έλεγξε αναβάθμιση και υποβάθμιση κενής βάσης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

### - [ ] Βήμα 5: Δαπάνη και απαίτηση `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Περιορισμοί στόχων`
- **Αρχεία:** `app/db/models/ledger.py`, `alembic/versions/0017_expenses.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Σύνδεσε μετρήσεις, πληρωμές προμηθευτή, δικαιούχο, πηγή χρημάτων και πολλούς υπόχρεους. Επέβαλε αποκλειστικότητα μηνιαίας και αυτοτελούς χρέωσης, κατάργησε κατηγορία και παλαιές σημαίες στο τελικό σχήμα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

### - [ ] Βήμα 6: Είσπραξη και πιστώσεις `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Ακεραιότητα καθολικού`
- **Αρχεία:** `app/db/models/ledger.py`, `alembic/versions/0018_credits.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Όρισε κοινή ταυτότητα είσπραξης με κατανομές ανά πεδίο, πηγές και χρήσεις πίστωσης, αντιλογισμούς, αντικριστές εγγραφές, FK ανά οργανισμό και μοναδικότητα επανάληψης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

### - [ ] Βήμα 7: Δεσμευμένες προκαταβολές `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Κύκλος εκκαθάρισης`
- **Αρχεία:** `app/db/models/ledger.py`, `alembic/versions/0019_advances.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - Σύνδεσε αίτημα, αναλογίες, δεσμευμένες καταβολές και πραγματική αγορά με μοναδική εκκαθάριση. Έλεγξε καθαρή εγκατάσταση μέχρι head και απαγόρευση διπλής σύνδεσης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_db_agnostic_and_alembic.py`.

### - [ ] Βήμα 8: Αποθήκευση μετρήσεων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Αντιστοίχιση ORM`
- **Αρχεία:** `app/repositories/_building_mappers.py`, `app/repositories/building_repo.py`, `tests/test_building_repo.py`
- **Τι θα γίνει:**
  - Διάβασε συμμετοχές και προεπιλογή είσπραξης. Ανάκτησε ιστορικό μετρητή κατά ημερομηνία χωρίς διαρροή σε άλλο κτήριο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_building_repo.py`.

### - [ ] Βήμα 9: Αποθήκευση δαπανών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σύνδεση αναλογιών`
- **Αρχεία:** `app/repositories/_ledger_mappers.py`, `app/repositories/ledger_repo.py`, `tests/test_ledger_repo.py`
- **Τι θα γίνει:**
  - Χαρτογράφησε δαπάνη, κόστος ανά διαμέρισμα, οριστικές απαιτήσεις, προμηθευτή και πληρωμές. Δοκίμασε ομαδική ανάγνωση και πλήρη επαναφόρτωση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_ledger_repo.py`.

### - [ ] Βήμα 10: Καθολικό ανά σχέση `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Περιορισμός πρόσβασης`
- **Αρχεία:** `app/repositories/finance_repo.py`, `app/repositories/interfaces.py`, `tests/test_finance_repo.py`
- **Τι θα γίνει:**
  - Υλοποίησε φιλτραρισμένη ανάκτηση πριν από άθροιση, κλείδωμα πηγών και καταγραφή εισπράξεων, πιστώσεων, προκαταβολών και αντίστροφων εγγραφών. Έλεγξε ξένη σχέση και νόμισμα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_finance_repo.py`.

### - [ ] Βήμα 11: Κανόνες προφίλ `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Επικύρωση μελών`
- **Αρχεία:** `app/services/_property_helpers.py`, `app/services/property_service.py`, `tests/test_property_service.py`
- **Τι θα γίνει:**
  - Ενοποίησε σε submeter. Δέξου μοναδικά επιλεγμένα διαμερίσματα του κτηρίου, χωρίς ενδείξεις ή ποσοστό κλειστού. Διατήρησε τον έλεγχο 1000‰ για χιλιοστά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_property_service.py`.

### - [ ] Βήμα 12: Σχήματα προφίλ `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Δηλωτικά πεδία`
- **Αρχεία:** `app/schemas/property.py`, `app/services/_property_auth.py`, `tests/test_buildings_and_leases_api.py`
- **Τι θα γίνει:**
  - Εναρμόνισε είσοδο και έξοδο για συμμετοχές, μετρητή, αρχική ένδειξη και τρόπο είσπραξης. Αφαίρεσε το metered και τις ενδείξεις από τα μερίδια.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py`.

### - [ ] Βήμα 13: Υπολογισμός μετρητών `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Ακρίβεια Decimal`
- **Αρχεία:** `app/engines/allocation_engine.py`, `tests/test_allocation_engine.py`
- **Τι θα γίνει:**
  - Επέκτεινε allocate_metered_utility με όριο μηδενισμού και διατήρησε αντικατάσταση, έναντι και εκκαθαριστικό. Έλεγξε 9998→5, άγνωστη βάση, μηδενική χρήση και τα έξι ποσά του εγχειριδίου.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_allocation_engine.py`.

### - [ ] Βήμα 14: Έκδοση μετρήσεων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ιστορική συνέπεια`
- **Αρχεία:** `app/services/meter_service.py`, `app/services/expense_service.py`, `tests/test_expense_service.py`
- **Τι θα γίνει:**
  - Προεπισκόπηση και αποθήκευση των ίδιων ενδείξεων, βάσεων και μελών. Έλεγξε αλλαγή ενοίκου, νέα συμμετοχή, διόρθωση και απαγόρευση σιωπηρής επανέκδοσης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_expense_service.py`.

### - [ ] Βήμα 15: Χρέωση περιόδου `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Άθροιση ανά υπόχρεο`
- **Αρχεία:** `app/engines/billing_cycle_engine.py`, `app/engines/split_ledger_engine.py`, `tests/test_billing_cycle_engine.py`
- **Τι θα γίνει:**
  - Πέρασε τις υπολογισμένες αναλογίες στην κατάσταση. Έκδωσε έναν στόχο ανά περίοδο, διαμέρισμα και υπόχρεο, χωρίς αυτοτελείς δαπάνες ή κατανομές είσπραξης σε γραμμές.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_billing_cycle_engine.py`.

### - [ ] Βήμα 16: Αυτοτελείς απαιτήσεις `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Κατανομή με ακρίβεια`
- **Αρχεία:** `app/engines/_split_ledger_payers.py`, `app/services/_expense_allocations.py`, `tests/test_split_ledger_engine.py`
- **Τι θα γίνει:**
  - Επίλυσε ιδιοκτήτες ή μισθωτές της περιόδου ανά διαμέρισμα ακόμη και για προφίλ πολλών μονάδων. Έλεγξε 50/50, ημερομηνίες και υπόλοιπα στρογγυλοποίησης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_split_ledger_engine.py`.

### - [ ] Βήμα 17: Ενιαία δαπάνη `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ροή έκδοσης`
- **Αρχεία:** `app/services/expense_service.py`, `app/services/_expense_files.py`, `tests/test_expense_service.py`
- **Τι θα γίνει:**
  - Δέξου προφίλ ή μία μονάδα, προεπιλογή με αλλαγή πριν την έκδοση, πρόχειρο, επαναλαμβανόμενη και διαχωρισμό. Αφαίρεσε ειδική παρακολούθηση και ελεύθερη κατηγορία.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_expense_service.py`.

### - [ ] Βήμα 18: Πάροχος και διορθώσεις `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Χωριστές πληρωμές`
- **Αρχεία:** `app/services/expense_service.py`, `app/services/provider_payments.py`, `tests/test_expense_service.py`
- **Τι θα γίνει:**
  - Κατάγραψε μερικές καταβολές, προσωπική χρηματοδότηση και αναγνωρισμένο έξοδο τρίτου με πηγή. Συμφώνησε 70+30 χωρίς μεταβολή εισπράξεων, διόρθωση με αντίστροφη εγγραφή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_expense_service.py`.

### - [ ] Βήμα 19: Μηνιαία οριστικοποίηση `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σταθερή έκδοση`
- **Αρχεία:** `app/services/common_charges_service.py`, `app/services/_common_charges_adjustments.py`, `tests/test_common_charges_service.py`
- **Τι θα γίνει:**
  - Σύνδεσε μηνιαία απαίτηση με ανάλυση κόστους και ρητές διορθώσεις. Έλεγξε δεύτερη έκδοση, προγενέστερα υπόλοιπα και 8 € έναντι 20 €.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_common_charges_service.py`.

### - [ ] Βήμα 20: Κατανομή εισπράξεων `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: FIFO πολλών στόχων`
- **Αρχεία:** `app/engines/receipt_engine.py`, `app/services/_payment_allocations.py`, `tests/test_receipt_engine.py`
- **Τι θα γίνει:**
  - Υλοποίησε δόσεις, FIFO και χειροκίνητη επιλογή ανά επιλέξιμη σχέση, κοινό εισπράττοντα και νόμισμα. Έλεγξε 30+40+30, 3×500 και πλεόνασμα ακριβώς μία φορά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_receipt_engine.py`.

### - [ ] Βήμα 21: Δικαιώματα εισπράξεων `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Έλεγχος ανά στόχο`
- **Αρχεία:** `app/services/_payment_auth.py`, `app/services/payment_service.py`, `tests/test_payment_service.py`
- **Τι θα γίνει:**
  - Επανέλεγξε κάθε στόχο και δικαιούχο στην επιβεβαίωση. Κάλυψε χωριστό καταβάλλοντα, απαγόρευση άλλου διαμερίσματος και απόρριψη όλου του αιτήματος αν λήξει ρόλος.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payment_service.py`.

### - [ ] Βήμα 22: Ενιαία καταβολή `[Δυσκολία: High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Σύνθετη συναλλαγή`
- **Αρχεία:** `app/services/_payment_recording.py`, `app/services/_payment_replay.py`, `tests/test_payment_service.py`
- **Τι θα γίνει:**
  - Κατάγραψε μία επιβεβαιωμένη είσπραξη με πολλούς στόχους και υπόλοιπο πίστωσης. Έλεγξε 451,04 €, επανάληψη, προσωρινή καταβολή, αποτυχία τελευταίας γραμμής και αναίρεση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payment_service.py`.

### - [ ] Βήμα 23: Ελεύθερο πιστωτικό `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Όρια και ισότητες`
- **Αρχεία:** `app/services/credit_service.py`, `app/services/_payment_reconcile.py`, `tests/test_credit_service.py`
- **Τι θα γίνει:**
  - Υλοποίησε δημιουργία από όλες τις πηγές, διάθεση, επιστροφή και αντιλογισμό. Κλείδωσε πηγή και απαίτηση. Έλεγξε διπλή χρήση, 50−32 και μηδενικό καθαρό με ανοικτή οφειλή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_credit_service.py`.

### - [ ] Βήμα 24: Αυτόματοι συμψηφισμοί `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Απομόνωση υπολοίπων`
- **Αρχεία:** `app/services/common_charges_service.py`, `app/services/rent_billing_service.py`, `tests/test_credit_service.py`
- **Τι θα γίνει:**
  - Εφάρμοσε FIFO μόνο σε κοινόχρηστα προς κοινόχρηστα και ενοίκιο ίδιας μίσθωσης και δικαιούχου. Έλεγξε 18−12−6, συγκατοίκους και αποκλεισμό δεσμευμένων.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_credit_service.py`.

### - [ ] Βήμα 25: Χειροκίνητος συμψηφισμός `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Δύο δικαιοδοσίες`
- **Αρχεία:** `app/services/credit_service.py`, `app/services/inter_silo_settlement.py`, `tests/test_credit_service.py`
- **Τι θα γίνει:**
  - Επίλεξε πηγή, στόχο, ποσό και προαιρετική σημείωση. Κατάγραψε ατομικά και τις δύο πλευρές, διακριτή απόδοση μετρητών, καμία μεταφορά μεταξύ προσώπων ή διαμερισμάτων. Δοκίμασε αναίρεση σε σφάλμα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_credit_service.py`.

### - [ ] Βήμα 26: Κύκλος προκαταβολής `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Μεταβάσεις κατάστασης`
- **Αρχεία:** `app/services/advance_service.py`, `app/engines/advance_engine.py`, `tests/test_advance_service.py`
- **Τι θα γίνει:**
  - Πρόχειρο, έκδοση, μερική είσπραξη, δέσμευση, ακύρωση και μοναδική εκκαθάριση από πραγματικές καταβολές. Έλεγξε 1.000/800/950 → 15 πίστωση, 180 οφειλή, 15 πίστωση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_advance_service.py`.

### - [ ] Βήμα 27: Αγορά πετρελαίου `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σύνδεση αποθήκης`
- **Αρχεία:** `app/services/_oil_purchase_allocations.py`, `app/services/oil_service.py`, `tests/test_oil_and_lease_services.py`
- **Τι θα γίνει:**
  - Σύνδεσε προκαταβολή με αγορά και προέλευση χρεώσεων αντί κατηγορίας. Έλεγξε μία ενημέρωση δεξαμενής, αποθεματικό και απουσία διπλής χρέωσης.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_oil_and_lease_services.py`.

### - [ ] Βήμα 28: Αποχώρηση `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Εκκρεμότητες μίσθωσης`
- **Αρχεία:** `app/services/rent_settlement_service.py`, `app/services/_rent_oil_closeout.py`, `tests/test_rent_settlement.py`
- **Τι θα γίνει:**
  - Εμφάνισε πιστώσεις, υπόλοιπα, δεσμεύσεις και πετρέλαιο του συγκεκριμένου πληρωτή. Εγγύηση μόνο μέσω εκκαθάρισης. Δοκίμασε αλλαγή μίσθωσης χωρίς μεταφορά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_rent_settlement.py`.

### - [ ] Βήμα 29: Λεξικά διεπαφής `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Συγχρονισμός κλειδιών`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`, `tests/test_frontend_foundation.py`
- **Τι θα γίνει:**
  - Πρόσθεσε κοινά κλειδιά για §9, μηνύματα σφαλμάτων και προσβάσιμες ετικέτες και των δύο γλωσσών. Έλεγξε ισότητα συνόλων και παραμέτρων.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_foundation.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 30: Προβολή προφίλ `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Δεδομένα φόρμας`
- **Αρχεία:** `app/presenters/building_presenter.py`, `app/frontend/js/views/_building_profiles_helpers.js`, `tests/test_presenters_building_and_leases.py`
- **Τι θα γίνει:**
  - Απόδωσε επιλογές submeter, μέλη και προεπιλογή. Έλεγξε αλλαγή μεθόδου χωρίς υπολειπόμενες τιμές ή κλειστό ποσοστό.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_building_and_leases.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 31: API και φόρμα προφίλ `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σύνδεση UI`
- **Αρχεία:** `app/routers/buildings.py`, `app/frontend/js/core/_api_buildings_leases.js`, `app/frontend/js/views/_building_profiles_tab.js`
- **Τι θα γίνει:**
  - Συγχρόνισε δημιουργία και επεξεργασία με checkbox ανά διαμέρισμα, προεπιλογή είσπραξης και χωριστή καταχώρηση βάσης μετρητή. Άνοιξε ξανά αποθηκευμένο προφίλ.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 32: Σχήματα οικονομικών πράξεων `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Δηλωτικό API`
- **Αρχεία:** `app/schemas/ledger.py`, `app/schemas/finance.py`, `tests/test_expenses_and_charges_api.py`
- **Τι θα γίνει:**
  - Όρισε ρητούς τύπους αιτημάτων και αποκρίσεων για έκδοση, μετρήσεις, πάροχο, είσπραξη, προκαταβολή, συμψηφισμό, επιστροφή και αντιλογισμό. Έλεγξε αποκλειστικά πεδία και όρια ποσών.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_expenses_and_charges_api.py`.

### - [ ] Βήμα 33: Προβολή δαπανών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σύνολα παρόχων`
- **Αρχεία:** `app/presenters/expenses_presenter.py`, `app/presenters/common_charges_presenter.py`, `tests/test_presenters_expenses_and_charges.py`
- **Τι θα γίνει:**
  - Προβολή προφίλ, τρόπου, βάσεων και πληρωτέου προμηθευτή. Αφαίρεσε παλιές καταστάσεις, εξάρτηση από κατηγορία και απόδοση εισπράξεων ανά τιμολόγιο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_expenses_and_charges.py`.

### - [ ] Βήμα 34: Φόρμα δαπάνης `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Μετρήσεις ανά μέλος`
- **Αρχεία:** `app/routers/expenses.py`, `app/frontend/js/core/_api_ledger.js`, `app/frontend/js/views/_expenses_modals.js`
- **Τι θα γίνει:**
  - Συγχρόνισε POST /api/v2/expenses, επεξεργασία, διαχωρισμό και προεπισκόπηση. Εμφάνισε τύπο, συμμετέχοντες, βάση, μέτρηση, ποσοστό και ποσό. Σύγκρινε αποτέλεσμα με §3 οδηγού.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_expenses_and_charges_api.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 35: Λίστα και πάροχος `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ενέργειες δαπάνης`
- **Αρχεία:** `app/routers/expenses.py`, `app/frontend/js/core/_api_ledger.js`, `app/frontend/js/views/expenses.js`
- **Τι θα γίνει:**
  - Πρόσθεσε POST /api/v2/expenses/{uuid}/provider-payments και ενέργειες έκδοσης και διόρθωσης. Σύνδεσε φίλτρα, διάλογο και μερική πληρωμή με επαναφόρτωση της περιόδου.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_expenses_and_charges_api.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 36: Κάρτες κοινοχρήστων `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Προβολές ποσών`
- **Αρχεία:** `app/frontend/js/views/_expenses_renderers.js`, `app/frontend/js/views/_common_charges_renderers.js`, `app/frontend/js/views/common_charges.js`
- **Τι θα γίνει:**
  - Προβολές Όλες, Απλήρωτες, Πληρωμένες και μηνιαίες απαιτήσεις με εμφανές υπόλοιπο. Έλεγξε επιλογή περιόδου και ενέργειες μόνο όπου επιτρέπονται.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 37: Καρτέλα πληρωτή `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Απόκρυψη στοιχείων`
- **Αρχεία:** `app/presenters/payments_presenter.py`, `app/presenters/_report_ledger.py`, `tests/test_presenters_payments_and_reports.py`
- **Τι θα γίνει:**
  - Φίλτρα πριν από σύνολα, πιστωτικό ανά δικαιούχο, δεσμευμένα χωριστά και ιστορικό με δυνατότητες ανά πράξη. Δοκίμασε ανίχνευση ξένης οφειλής από ποσό ή περιγραφή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_payments_and_reports.py`.

### - [ ] Βήμα 38: Ανείσπρακτα `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Πλοήγηση και φίλτρα`
- **Αρχεία:** `app/routers/_ui_payments.py`, `app/frontend/js/core/_api_ledger.js`, `app/frontend/js/views/payments.js`
- **Τι θα γίνει:**
  - Σύνδεσε καρτέλα και λίστα με Όλα, Κοινόχρηστα, Αυτοτελείς, Προκαταβολές. Εμφάνισε διαμέρισμα, πρόσωπο και ιδιότητα, ανοιχτές περιόδους και άμεση είσπραξη.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_ui_api.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 39: Διάλογος είσπραξης `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Πολλαπλές οφειλές`
- **Αρχεία:** `app/routers/payments.py`, `app/frontend/js/core/_api_ledger.js`, `app/frontend/js/views/_payments_modals.js`
- **Τι θα γίνει:**
  - Συγχρόνισε POST /api/v2/payments, επιβεβαίωση και αντιλογισμό με καταβάλλοντα, επιλογή FIFO ή περιόδων, πρόβλεψη πλεονάσματος και απόδειξη.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payments_and_reports_api.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 40: Διάλογος πιστώσεων `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Άρνηση πρόσβασης`
- **Αρχεία:** `app/routers/payments.py`, `app/frontend/js/core/_api_ledger.js`, `app/frontend/js/views/_payments_modals.js`
- **Τι θα γίνει:**
  - Σύνδεσε /api/v2/payments/credits και ενέργειες εφαρμογής, επιστροφής και απόδοσης. Έλεγξε απόκρυψη και απευθείας κλήση με ξένο UUID, επανέλεγχο πριν από εγγραφή.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payments_and_reports_api.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 41: Διάλογος προκαταβολών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ροή αγοράς`
- **Αρχεία:** `app/routers/expenses.py`, `app/frontend/js/core/_api_ledger.js`, `app/frontend/js/views/expenses.js`
- **Τι θα γίνει:**
  - Σύνδεσε /api/v2/expenses/advances με πρόχειρο, έκδοση, αγορά, εκκαθάριση και ακύρωση. Δήλωσε στατικές διαδρομές πριν από δυναμικά UUID. Δοκίμασε μερική κάλυψη.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_expenses_and_charges_api.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 42: Σύντομες εισπράξεις `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συνέπεια διαλόγων`
- **Αρχεία:** `app/frontend/js/views/_quick_payment_dialog.js`, `app/frontend/js/views/_rent_payment_dialog.js`, `app/frontend/js/views/_lease_settlement_dialog.js`
- **Τι θα γίνει:**
  - Ενοποίησε επιλογή στόχων και επιτρεπόμενων ενεργειών με κύρια καρτέλα. Δοκίμασε κλείσιμο μίσθωσης και μη προσβάσιμο διάλογο χωρίς δικαίωμα.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 43: Πύλη ενοίκου `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Ιδιωτικότητα συγκατοίκων`
- **Αρχεία:** `app/presenters/_portal_payments.py`, `app/frontend/js/portals/_tenant_portal_renderers.js`, `tests/test_presenters_portal_and_oil.py`
- **Τι θα γίνει:**
  - Περιόρισε αναλογίες, ιστορικό, πιστώσεις και αποδείξεις στο δικό του lease_payer_id. Δοκίμασε δύο συγκατοίκους με αντίθετα υπόλοιπα.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_portal_and_oil.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 44: Καρτέλα διαμερίσματος `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Διακριτές σχέσεις`
- **Αρχεία:** `app/presenters/_units_assessments.py`, `app/presenters/_units_settlements.py`, `tests/test_presenters_units.py`
- **Τι θα γίνει:**
  - Κατάργησε εξαρτήσεις από κατηγορία και παρουσίασε οφειλές ανά υπόχρεο, χωρίς καθαρισμό διαφορών μεταξύ προσώπων.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_units.py`.

### - [ ] Βήμα 45: Αναφορές και μισθώσεις `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Προέλευση δαπάνης`
- **Αρχεία:** `app/presenters/reports_presenter.py`, `app/presenters/leases_presenter.py`, `tests/test_presenters_payments_and_reports.py`
- **Τι θα γίνει:**
  - Ομαδοποίησε ανά προφίλ ή άμεση χρέωση. Αντικατάστησε αναγνώριση πετρελαίου από κατηγορία με ρητή σχέση. Έλεγξε αθροίσματα ανά νόμισμα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_payments_and_reports.py`.

### - [ ] Βήμα 46: Πίνακας ελέγχου `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Απομόνωση συνόλων`
- **Αρχεία:** `app/presenters/_dashboard_kpis.py`, `app/frontend/js/views/dashboard.js`, `tests/test_presenters_dashboard.py`
- **Τι θα γίνει:**
  - Χώρισε απλήρωτα από ανείσπρακτα και ελεύθερα από δεσμευμένα. Έλεγξε ίδιο αποτέλεσμα για χρήστη χωρίς πρόσβαση όταν αλλάζουν ξένα δεδομένα.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_dashboard.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 47: Πεδία εκτύπωσης `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Στιγμιότυπα εγγράφων`
- **Αρχεία:** `app/_pdf_building_docs.py`, `app/services/template_service.py`, `tests/test_template_service.py`
- **Τι θα γίνει:**
  - Δώσε χωριστά placeholders ειδοποιητηρίου, απόδειξης και καρτέλας. Έλεγξε ανάλυση κόστους, εφαρμοσμένη πίστωση και απόκρυψη ανεπίτρεπτων στοιχείων.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_template_service.py`.

### - [ ] Βήμα 48: Πρότυπα PDF `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Διάταξη εκτύπωσης`
- **Αρχεία:** `templates/pdf/notice.html`, `templates/pdf/receipt.html`, `tests/test_pdf_generator.py`
- **Τι θα γίνει:**
  - Εμφάνισε στο notice περίοδο, προηγούμενο, συμψηφισμό και πληρωτέο, στο receipt ποσό, στόχους και πλεόνασμα. Έλεγξε ασπρόμαυρη εκτύπωση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_pdf_generator.py`.

### - [ ] Βήμα 49: Προσβασιμότητα `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Low)] | Αιτιολόγηση επιλογής: Αντίθεση και κινητό`
- **Αρχεία:** `app/frontend/css/tokens.css`, `app/frontend/css/workspace.css`, `tests/test_frontend_foundation.py`
- **Τι θα γίνει:**
  - Έλεγξε σκούρο και ανοιχτό, λέξεις και σχήματα, ορατή εστίαση, κάρτες στα 360px και πίνακες στα 1024px χωρίς εξάρτηση από χρώμα.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_foundation.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 50: Κανόνες αρχείου `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Σχήμα μεταφοράς`
- **Αρχεία:** `app/importer/schema.py`, `app/importer/canonical_adapter.py`, `tests/test_importer_readers.py`
- **Τι θα γίνει:**
  - Όρισε σταθερές αναφορές για μέλη, μετρήσεις, οφειλές, πληρωμές, δικαιούχους, πιστώσεις και εκκαθαρίσεις. Απόρριψε διπλούς στόχους και αμφίσημη σύνδεση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_importer_readers.py`.

### - [ ] Βήμα 51: Εναλλακτική εισαγωγή `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Αφαίρεση παλιών πεδίων`
- **Αρχεία:** `app/importer/_smart_extractors.py`, `app/importer/_smart_synonyms.py`, `tests/test_importer_readers.py`
- **Τι θα γίνει:**
  - Εναρμόνισε αναγνώριση προφίλ, τρόπου και πηγής. Απόφυγε συμπεράσματα από τίτλους και παράλειψε βοηθητικές στήλες.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_importer_readers.py`.

### - [ ] Βήμα 52: Ανάγνωση παραστατικών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συνέπεια εισόδων`
- **Αρχεία:** `app/routers/_ingestion_helpers.py`, `app/services/_expense_files.py`, `tests/test_expense_service.py`
- **Τι θα γίνει:**
  - Εναρμόνισε πρόχειρα από OCR και επιμερισμό αρχείου με το ενιαίο σχήμα. Έλεγξε ότι απαιτείται ρητός στόχος και δεν δημιουργείται αυτόματη εξόφληση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_expense_service.py`.

### - [ ] Βήμα 53: Εξαγωγή Excel `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Περιορισμός δεδομένων`
- **Αρχεία:** `app/exporter/excel_exporter.py`, `app/exporter/_worksheet_writer.py`, `tests/test_excel_exporter.py`
- **Τι θα γίνει:**
  - Εξήγαγε επιτρεπόμενες εγγραφές και σχέσεις με submeter, πραγματικά ποσά και ιστορικό. Έλεγξε διαρροές από ξένες γραμμές και αναγνωριστικά.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_excel_exporter.py`.

### - [ ] Βήμα 54: Φυσικό αέριο ODS `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Αντιστοίχιση φύλλου`
- **Αρχεία:** `scripts/_personal_expenses.py`, `scripts/convert_personal_ods.py`, `tests/test_personal_ods_converter.py`
- **Τι θα γίνει:**
  - Δημιούργησε προφίλ από επικεφαλίδες 4ου και Γκαρσονιέρας, αρχική βάση και έξι αυτοτελείς χρεώσεις μισθωτών. Έλεγξε 184,14 + 322,56 και διάκριση εξοφλήσεων.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_personal_ods_converter.py`.

### - [ ] Βήμα 55: Ιστορικές κινήσεις `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Συμφωνία προσήμων`
- **Αρχεία:** `scripts/_personal_ledger.py`, `scripts/convert_personal_ods.py`, `tests/test_personal_ods_converter.py`
- **Τι θα γίνει:**
  - Τεκμηριωμένες πιστώσεις και συμψηφισμοί αντί εικονικών ποσών. Διατήρησε δόσεις και ομαδοποιήσεις, σήμανε 107,03 €, απόκλιση Ισογείου και ασαφείς πληρωμές για έλεγχο.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_personal_ods_converter.py`.

### - [ ] Βήμα 56: Αποθήκευση εισαγωγής `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Αναφορές και επανάληψη`
- **Αρχεία:** `app/importer/_service_building_upserts.py`, `app/importer/_service_ledger_upserts.py`, `tests/test_roundtrip_import_export.py`
- **Τι θα γίνει:**
  - Εφάρμοσε μοναδικά μέλη submeter, χρονικές βάσεις και εισαγωγή μέσω των ίδιων κανόνων έκδοσης και πίστωσης. Έλεγξε αμετάβλητες δεύτερες εισαγωγές.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_roundtrip_import_export.py`.

### - [ ] Βήμα 57: Προεπισκόπηση και αποδοχή `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Επανέλεγχος δικαιωμάτων`
- **Αρχεία:** `app/importer/service.py`, `app/importer/_service_guards.py`, `tests/test_data_io_api.py`
- **Τι θα γίνει:**
  - Δέσμευσε εύρος, σχέσεις και προειδοποιήσεις στο preview. Απόρριψε αλλοιωμένες αναφορές και αυθαίρετα IAM grants, έλεγξε ανάκληση ρόλου και πλήρη επαναφορά σε σφάλμα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_data_io_api.py`.

### - [ ] Βήμα 58: Ετήσιες καταστάσεις `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Κοινός κανόνας περιόδου`
- **Αρχεία:** `app/engines/_billing_annual.py`, `app/engines/_billing_recurring.py`, `tests/test_billing_cycle_engine.py`
- **Τι θα γίνει:**
  - Εφάρμοσε τρόπο είσπραξης σε ετήσιες προβολές και επαναλήψεις. Απαίτησε νέες ενδείξεις σε κάθε μετρούμενη δαπάνη.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_billing_cycle_engine.py`.

### - [ ] Βήμα 59: Κανόνες έκδοσης `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συνέπεια ελέγχων`
- **Αρχεία:** `app/engines/_billing_rules.py`, `app/services/_common_charges_helpers.py`, `tests/test_common_charges_service.py`
- **Τι θα γίνει:**
  - Αφαίρεσε παλιές σημαίες και έλεγξε ίδια επιλογή δαπανών στην προεπισκόπηση και την έκδοση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_common_charges_service.py`.

### - [ ] Βήμα 60: Εκκαθάριση δεξαμενής `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συνέπεια οφειλών`
- **Αρχεία:** `app/engines/_oil_tank_settlements.py`, `app/services/_oil_settlement_debts.py`, `tests/test_oil_and_lease_services.py`
- **Τι θα γίνει:**
  - Διαχώρισε πραγματική οφειλή από επιμερισμένο κόστος και διόρθωση. Έλεγξε αποχώρηση με μερικές εισπράξεις.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_oil_and_lease_services.py`.

### - [ ] Βήμα 61: Προέλευση πετρελαίου `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ρητές συνδέσεις`
- **Αρχεία:** `app/services/_oil_helpers.py`, `app/services/_oil_settlement_helpers.py`, `tests/test_oil_and_lease_services.py`
- **Τι θα γίνει:**
  - Αντικατάστησε σημαίες με σχέσεις αγοράς και εκκαθάρισης, διατηρώντας χειροκίνητες διορθώσεις.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_oil_and_lease_services.py`.

### - [ ] Βήμα 62: Εντολές πληρωμής `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ταυτότητα στόχου`
- **Αρχεία:** `app/engines/__init__.py`, `app/services/payment_instructions.py`, `tests/test_payment_qr.py`
- **Τι θα γίνει:**
  - Συγχρόνισε δημόσιες εξαγωγές μηχανών και στοιχεία εντολής με οφειλή και επιτρεπόμενο δικαιούχο. Έλεγξε διαφορετικούς προορισμούς.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payment_qr.py`.

### - [ ] Βήμα 63: Ενοικιαστής και πληρωμή `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Προσωπικές αναλογίες`
- **Αρχεία:** `app/presenters/portal_tenant.py`, `app/frontend/js/portals/_tenant_payment_dialog.js`, `tests/test_presenters_portal_and_oil.py`
- **Τι θα γίνει:**
  - Αντικατάστησε παλαιό τύπο δαπάνης με εκδοθέντα στόχο. Έλεγξε ότι δεν προσφέρεται εξόφληση ξένης αναλογίας.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_portal_and_oil.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 64: Προβολές μονάδας `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Ενιαία εμφάνιση`
- **Αρχεία:** `app/presenters/units_presenter.py`, `app/frontend/js/views/_units_renderers.js`, `app/frontend/js/views/_unit_drawer.js`
- **Τι θα γίνει:**
  - Ευθυγράμμισε καρτέλες με διακριτά υπόλοιπα και έλεγξε την απουσία απαγορευμένων διαλόγων.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_units.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 65: Ενέργειες πίνακα `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Πλοήγηση κατά ρόλο`
- **Αρχεία:** `app/presenters/_dashboard_actions.py`, `app/frontend/js/views/_oil_settlement_dialog.js`, `tests/test_presenters_dashboard.py`
- **Τι θα γίνει:**
  - Σύνδεσε διαθέσιμες ενέργειες με επιτρεπόμενο στόχο χωρίς πεδία ειδικής παρακολούθησης. Έλεγξε διαχειριστή χωρίς ιδιοκτησία.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_presenters_dashboard.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 66: Προεπισκόπηση PDF `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συμφωνία εκτύπωσης`
- **Αρχεία:** `app/routers/_data_io_pdf.py`, `app/services/_template_preview.py`, `tests/test_pdf_generator.py`
- **Τι θα γίνει:**
  - Ενημέρωσε τις πηγές των υφιστάμενων εκτυπώσεων και των παραδειγμάτων χωρίς αλλαγή διαδρομής. Έλεγξε ίδια σύνολα με αντίστοιχη καρτέλα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_pdf_generator.py`.

### - [ ] Βήμα 67: Εισαγωγή παραστατικού `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συμφωνία προχείρων`
- **Αρχεία:** `app/ingestion/service.py`, `app/ingestion/_service_helpers.py`, `tests/test_ingestion_service.py`
- **Τι θα γίνει:**
  - Σύνδεσε προσχέδιο με νέο τύπο στόχου, επιβεβαίωση δικαιούχου και προεπισκόπηση ποσών πριν εκδοθεί.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_ingestion_service.py`.

### - [ ] Βήμα 68: Γραμμές παραστατικού `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συγχρονισμός φόρμας`
- **Αρχεία:** `app/routers/_ingestion_helpers.py`, `app/frontend/js/views/_ingestion_drawer_lines.js`, `tests/test_ingestion_api.py`
- **Τι θα γίνει:**
  - Συγχρόνισε υφιστάμενο payload και επιλογείς εισαγωγής χωρίς παλαιά flags. Έλεγξε χωριστή και μηνιαία γραμμή.
  - Έλεγξε συγχρονισμό el.json / en.json, selectors, πληκτρολόγιο και κάρτες κινητού.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_ingestion_api.py` και έλεγχος UI σε δύο γλώσσες.

### - [ ] Βήμα 69: Όρια αρχείων `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Έλεγχος εξαγωγής`
- **Αρχεία:** `app/exporter/_scope.py`, `app/importer/_service_oil_upserts.py`, `tests/test_roundtrip_import_export.py`
- **Τι θα γίνει:**
  - Φίλτραρε νέες σχέσεις πριν την εξαγωγή και έλεγξε επανεισαγωγή δεσμευμένων προκαταβολών χωρίς νέα αγορά ή διαρροή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_roundtrip_import_export.py`.

### - [ ] Βήμα 70: Συμβόλαια φορμών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Έλεγχος εισόδου`
- **Αρχεία:** `tests/test_buildings_and_leases_api.py`, `tests/test_expenses_and_charges_api.py`
- **Τι θα γίνει:**
  - Κάλυψε βήματα 31, 34, 35 και 41 με API tests για συμμετοχές, μεταβολές μετρητών, μερική πληρωμή και εκκαθάριση.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_buildings_and_leases_api.py tests/test_expenses_and_charges_api.py`.

### - [ ] Βήμα 71: Συμβόλαια εισπράξεων `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Αρνήσεις ανά ρόλο`
- **Αρχεία:** `tests/test_payments_and_reports_api.py`, `tests/test_ui_api.py`
- **Τι θα γίνει:**
  - Κάλυψε βήματα 38–40 με έλεγχο πολλών στόχων, απουσίας ξένων πεδίων, άρνησης διαλόγου και αλλαγής δικαιωμάτων μετά την προβολή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_payments_and_reports_api.py tests/test_ui_api.py`.

### - [ ] Βήμα 72: Συμβόλαια προβολών `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Συνέπεια επιλογέων`
- **Αρχεία:** `tests/test_frontend_shells_contract.py`, `tests/test_presenters_units.py`
- **Τι θα γίνει:**
  - Κάλυψε βήματα 36, 42 και 64 με έλεγχο των νέων selectors, δύο γλωσσών και διακριτών ρόλων στην ίδια μονάδα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_frontend_shells_contract.py tests/test_presenters_units.py`.

### - [ ] Βήμα 73: Ισοδυναμία ODS και XLSX `[Δυσκολία: High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Σύνθετη ολοκλήρωση`
- **Αρχεία:** `tests/test_personal_ods_converter.py`, `tests/test_roundtrip_import_export.py`
- **Τι θα γίνει:**
  - Σε προσωρινές βάσεις σύγκρινε direct και XLSX δύο φορές, με συνθετικά fixtures και διαθέσιμο πρωτότυπο. Έλεγξε ιστορικό, υπόλοιπα, δύο ιδιοκτήτες μόνο με έγκριση, καμία πραγματική εγγραφή.
- **Επαλήθευση:** `python3.10.exe -m pytest -v tests/test_personal_ods_converter.py tests/test_roundtrip_import_export.py`.

### - [ ] Βήμα 74: Τελική αποδοχή `[Δυσκολία: High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Διασταύρωση ροών`
- **Αρχεία:** `tests/test_finance_workflow.py`, `docs/FINANCE_MANUAL.md`, `docs/FINAL_SYSTEM_ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Έλεγξε §9 και κάθε παράδειγμα οδηγού, ταυτόχρονη χρήση πίστωσης, αναίρεση, αρνήσεις API/UI/PDF/XLSX, κινητό και πληκτρολόγιο. Αναζήτησε υπολείμματα παλιών συμβολαίων, ενημέρωσε τον οδηγό με τα πραγματικά ονόματα και κατέγραψε τα αποτελέσματα.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`.

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο).
- **Επόμενο βήμα:** Βήμα 1 (`app/iam/policy_engine.py`, `tests/test_silo_policy_engine.py`, `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (High)]` — ταυτόχρονη εξουσιοδότηση για συγκεκριμένη σχέση).
- **Προετοιμασία 23/12/2026:** [x] Καταγραφή αποφάσεων και εγχειριδίου. Αρχεία `docs/FINAL_SYSTEM_ARCHITECTURE.md`, `docs/FINANCE_MANUAL.md`, `ARCHITECTURE.md`, `PROGRESS.md`, `docs/plans/PROGRESS_20261223_finance.md`. Καμία υλοποίηση στο παρόν στάδιο.
- **Εκκρεμότητες:** Βήματα 54–57 και 73 για αντιπαραβολή πραγματικού ODS και XLSX. Οι έξι εισπράξεις χωρίς στόχο και η διαφορά Δεκεμβρίου παραμένουν προς συμφωνία.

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
