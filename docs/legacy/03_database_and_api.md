# Κεφάλαιο 3: Σχεδιασμός Βάσης Δεδομένων (SQLite) & Προδιαγραφές REST API (FastAPI)

[← Επιστροφή στον Πίνακα Περιεχομένων](koinohrista.md) | [← Προηγούμενο: Επιχειρησιακή Λογική & Φόρμουλες](02_business_logic_and_formulas.md) | [Επόμενο: Frontend UI & Εκτυπώσεις PDF →](04_frontend_ui_and_pdf.md)

---

## Πίνακας Περιεχομένων Κεφαλαίου
1. [Αρχιτεκτονική Βάσης Δεδομένων (SQLite 3)](#1-αρχιτεκτονική-βάσης-δεδομένων-sqlite-3)
2. [Αναλυτικό Σχεσιακό Σχήμα Πινάκων (13 Πίνακες)](#2-αναλυτικό-σχεσιακό-σχήμα-πινάκων-13-πίνακες)
   - 2.1 [`buildings` (Κτήρια)](#21-buildings-κτήρια)
   - 2.2 [`apartments` (Διαμερίσματα & Ιδιοκτησίες)](#22-apartments-διαμερίσματα--ιδιοκτησίες)
   - 2.3 [`leases` (Ιστορικό Μισθωτηρίων & Ιδιοχρήσεων)](#23-leases-ιστορικό-μισθωτηρίων--ιδιοχρήσεων)
   - 2.4 [`utility_bills` (Λογαριασμοί Κοινοχρήστων)](#24-utility_bills-λογαριασμοί-κοινοχρήστων)
   - 2.5 [`monthly_settings` (Ρυθμίσεις Μήνα Κοινοχρήστων)](#25-monthly_settings-ρυθμίσεις-μήνα-κοινοχρήστων)
   - 2.6 [`tenant_payments` (Πληρωμές Ενοικιαστών)](#26-tenant_payments-πληρωμές-ενοικιαστών)
   - 2.7 [`receipts` (Εκδοθείσες Αποδείξεις & Μεταφορά Υπολοίπων)](#27-receipts-εκδοθείσες-αποδείξεις--μεταφορά-υπολοίπων)
   - 2.8 [`oil_purchases` (Αγορές Πετρελαίου)](#28-oil_purchases-αγορές-πετρελαίου)
   - 2.9 [`oil_purchase_allocations` (Χρεώσεις Ενοίκων ανά Αγορά Πετρελαίου)](#29-oil_purchase_allocations-χρεώσεις-ενοίκων-ανά-αγορά-πετρελαίου)
   - 2.10 [`oil_payments` (Πληρωμές & Προκαταβολές Πετρελαίου)](#210-oil_payments-πληρωμές--προκαταβολές-πετρελαίου)
   - 2.11 [`oil_tank_balances` (Υπόλοιπο Πετρελαίου Δεξαμενής)](#211-oil_tank_balances-υπόλοιπο-πετρελαίου-δεξαμενής)
   - 2.12 [`natural_gas_bills` (Λογαριασμοί Φυσικού Αερίου 4ου–5ου)](#212-natural_gas_bills-λογαριασμοί-φυσικού-αερίου-4ου5ου)
   - 2.13 [`document_templates` (Προσαρμόσιμα Πρότυπα Απόδειξης & Ειδοποίησης)](#213-document_templates-προσαρμόσιμα-πρότυπα-απόδειξης--ειδοποίησης)
3. [Διάγραμμα Σχέσεων (ER Overview) & Ευρετήρια (Indexes)](#3-διάγραμμα-σχέσεων-er-overview--ευρετήρια-indexes)
4. [Προδιαγραφές REST API Endpoints (FastAPI)](#4-προδιαγραφές-rest-api-endpoints-fastapi)
   - 4.1 [Κανόνες Επικοινωνίας & Χειρισμού Σφαλμάτων](#41-κανόνες-επικοινωνίας--χειρισμού-σφαλμάτων)
   - 4.2 [Endpoints Επισκόπησης (Dashboard) & Υπολογισμών Κοινοχρήστων](#42-endpoints-επισκόπησης-dashboard--υπολογισμών-κοινοχρήστων)
   - 4.3 [Endpoints Διαχείρισης Λογαριασμών, Πληρωμών & Αποδείξεων](#43-endpoints-διαχείρισης-λογαριασμών-πληρωμών--αποδείξεων)
   - 4.4 [Endpoints Διαχείρισης Πετρελαίου](#44-endpoints-διαχείρισης-πετρελαίου)
   - 4.5 [Endpoints Ενοικιαστών, Κουδουνιών & Φυσικού Αερίου](#45-endpoints-ενοικιαστών-κουδουνιών--φυσικού-αερίου)
   - 4.6 [Endpoints Παραγωγής PDF, Σχεδιαστή Εντύπων & Εισαγωγής Excel](#46-endpoints-παραγωγής-pdf-σχεδιαστή-εντύπων--εισαγωγής-excel)
   - 4.7 [Endpoints Παραμέτρων Συστήματος (Κτήρια/Διαμερίσματα) & Export Δεδομένων](#47-endpoints-παραμέτρων-συστήματος-κτήριαδιαμερίσματα--export-δεδομένων))

---

## 1. Αρχιτεκτονική Βάσης Δεδομένων (SQLite 3)

Η βάση δεδομένων υλοποιείται σε **SQLite 3** (`koinohrista.db`) μέσω **SQLAlchemy 2.0 ORM**. Για μέγιστη απόδοση, ακεραιότητα συναλλαγών (ACID) και αποφυγή κλειδωμάτων κατά τις ταυτόχρονες αναγνώσεις/εγγραφές:
* Κατά την εκκίνηση της σύνδεσης εκτελούνται υποχρεωτικά τα εξής SQLite `PRAGMA`:
  - `PRAGMA journal_mode=WAL;` (Write-Ahead Logging για μηδενική καθυστέρηση αναγνώσεων).
  - `PRAGMA foreign_keys=ON;` (Αυστηρός έλεγχος ακεραιότητας ξένων κλειδιών).
  - `PRAGMA synchronous=NORMAL;` (Βέλτιστη ισορροπία ταχύτητας και ασφάλειας εγγραφής).
* **Χειρισμός Χρηματικών Ποσών & Χιλιοστών:** Όλα τα χρηματικά ποσά αποθηκεύονται με τύπο `Numeric(10, 2)` (ή `Decimal` στην Python) και τα χιλιοστά/ποσοστά με `Numeric(8, 4)` (για ακρίβεια 4 δεκαδικών ψηφίων στους ενδιάμεσους υπολογισμούς, όπως στο `Sheet1`), αποφεύγοντας σφάλματα κινητής υποδιαστολής (`float`).
* **Χειρισμός Ημερομηνιών:** Αποθηκεύονται σε μορφή ISO-8601 (`YYYY-MM-DD`) μέσω του τύπου `Date` της SQLAlchemy.

---

## 2. Αναλυτικό Σχεσιακό Σχήμα Πινάκων (13 Πίνακες)

### 2.1 `buildings` (Κτήρια)
Αποθηκεύει τα κτήρια που διαχειρίζεται η εφαρμογή και καθορίζει αν συμμετέχουν στον υπολογισμό κοινοχρήστων και πετρελαίου (αντιστοιχεί στον πίνακα `Ενοικιαστές!B2:C3` του Excel).

| Πεδίο | Τύπος Δεδομένων | Περιορισμοί | Περιγραφή |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PK, AutoIncrement` | Μοναδικό αναγνωριστικό κτηρίου. |
| `name` | `String(100)` | `Unique, Not Null` | Ονομασία/Οδός κτηρίου (π.χ. `"Ευδόξου 26"`, `"Ποσειδώνος 65"`). |
| `city` | `String(50)` | `Not Null, Default "Αθήνα"` | Πόλη (χρησιμοποιείται στο κείμενο της απόδειξης). |
| `includes_utilities` | `Boolean` | `Not Null, Default True` | `True` αν εκδίδει κοινόχρηστα & πετρέλαιο, `False` αν αφορά μόνο ενοίκιο. |

### 2.2 `apartments` (Διαμερίσματα & Ιδιοκτησίες)
Αποθηκεύει τις επιμέρους ιδιοκτησίες κάθε κτηρίου, τα ονομαστικά χιλιοστά τους και τον ιδιοκτήτη τους.

| Πεδίο | Τύπος Δεδομένων | Περιορισμοί | Περιγραφή |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PK, AutoIncrement` | Μοναδικό αναγνωριστικό διαμερίσματος. |
| `building_id` | `Integer` | `FK -> buildings.id, Not Null` | Σύνδεση με το κτήριο. |
| `name` | `String(100)` | `Not Null` | Όνομα διαμερίσματος (π.χ. `"Ισόγειο"`, `"1ος εξωτερικό"`, `"Γκαράζ 1"`). |
| `sort_order` | `Integer` | `Not Null, Default 0` | Σειρά ταξινόμησης στους πίνακες & κουδούνια (1..11). |
| `owner_name` | `String(150)` | `Not Null` | Ονοματεπώνυμο ιδιοκτήτη (π.χ. `"Χατζηκωνσταντίνου Αντώνης"`). |
| `general_shares` | `Numeric(8, 4)` | `Not Null, Default 0.0000` | Ονομαστικά χιλιοστά γενικών κοινοχρήστων (άθροισμα `100.00` ανά κτήριο). |
| `heating_shares` | `Numeric(8, 4)` | `Not Null, Default 0.0000` | Ονομαστικά χιλιοστά θέρμανσης/πετρελαίου (άθροισμα `100.00` ανά κτήριο). |
| `rent_period_type` | `String(30)` | `Not Null, Default "calendar_month"` | `"calendar_month"` (1η–τέλος μήνα) ή `"mid_month_15"` (15η προηγ. – 15η τρέχοντος, για Ποσειδώνος 65). |
| `extra_doorbell_name` | `String(150)` | `Nullable` | Επιπλέον όνομα για την ετικέτα κουδουνιού (π.χ. σύζυγος/συγκάτοικος). |

*Unique Constraint:* `(building_id, name)`

### 2.3 `leases` (Ιστορικό Μισθωτηρίων & Ιδιοχρήσεων)
Αντιστοιχεί στον πίνακα `ΙΣΤΟΡΙΚΟ` του φύλλου `Ενοικιαστές` (γραμμές 24+). Καθορίζει ποιος κατοικεί ή χρησιμοποιεί κάθε ιδιοκτησία σε κάθε χρονική περίοδο.

| Πεδίο | Τύπος Δεδομένων | Περιορισμοί | Περιγραφή |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PK, AutoIncrement` | Μοναδικό αναγνωριστικό μισθωτηρίου. |
| `apartment_id` | `Integer` | `FK -> apartments.id, Not Null` | Σύνδεση με το διαμέρισμα. |
| `tenant_name` | `String(150)` | `Not Null` | Ονοματεπώνυμο ενοικιαστή ή ιδιοκτήτη (σε ιδιόχρηση). |
| `salutation_gender` | `String(20)` | `Nullable` | `"κύριος"` ή `"κυρία"` (για αυτόματη παραγωγή προσφώνησης στην αιτιατική). |
| `start_date` | `Date` | `Not Null` | Ημερομηνία έναρξης μίσθωσης. |
| `end_date` | `Date` | `Nullable` | Ημερομηνία λήξης μίσθωσης (`NULL` = ενεργή μίσθωση). |
| `monthly_rent` | `Numeric(10, 2)` | `Not Null, Default 0.00` | Συμφωνημένο μηνιαίο μίσθωμα σε ευρώ (`0.00` για ιδιοκατοίκιση/ιδιόχρηση). |
| `is_owner_occupied` | `Boolean` | `Not Null, Default False` | `True` αν αφορά ιδιοκατοίκιση ή ιδιόχρηση ιδιοκτήτη. |
| `notes` | `Text` | `Nullable` | Παρατηρήσεις μισθωτηρίου. |

### 2.4 `utility_bills` (Λογαριασμοί Κοινοχρήστων)
Αντιστοιχεί στο φύλλο `Λογαριασμοί κοινοχρήστων`.

| Πεδίο | Τύπος Δεδομένων | Περιορισμοί | Περιγραφή |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PK, AutoIncrement` | Μοναδικό αναγνωριστικό λογαριασμού. |
| `building_id` | `Integer` | `FK -> buildings.id, Not Null` | Σύνδεση με το κτήριο (Ευδόξου 26). |
| `billing_year` | `Integer` | `Not Null` | Έτος χρέωσης κοινοχρήστων (π.χ. `2026`). |
| `billing_month` | `Integer` | `Not Null` | Μήνας χρέωσης κοινοχρήστων (`1` έως `12`). |
| `description` | `String(255)` | `Not Null` | Περιγραφή δαπάνης (π.χ. `"ΔΕΗ εκκαθαριστικός..."`, `"Καθαρισμός..."`). |
| `bill_type` | `String(30)` | `Not Null` | `"Γενικό"` (κατανομή με `general_shares`) ή `"Πετρελαίου"` (κατανομή με `heating_shares`). |
| `bill_date` | `Date` | `Nullable` | Ημερομηνία έκδοσης/πληρωμής λογαριασμού. |
| `amount` | `Numeric(10, 2)` | `Not Null` | Ποσό λογαριασμού σε ευρώ. |
| `sort_order` | `Integer` | `Not Null, Default 0` | Σειρά εμφάνισης (τα `"Πετρελαίου"` μπαίνουν πάντα μετά τα `"Γενικό"`). |

### 2.5 `monthly_settings` (Ρυθμίσεις Μήνα Κοινοχρήστων)
Αντιστοιχεί στην επιλογή του κελιού `Sheet1.$I$22`, όπου ο διαχειριστής επιλέγει αν μια αγορά πετρελαίου θα ενσωματωθεί στον πίνακα κοινοχρήστων και στις αποδείξεις του συγκεκριμένου μήνα.

| Πεδίο | Τύπος Δεδομένων | Περιορισμοί | Περιγραφή |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PK, AutoIncrement` | Μοναδικό αναγνωριστικό. |
| `building_id` | `Integer` | `FK -> buildings.id, Not Null` | Σύνδεση με το κτήριο. |
| `billing_year` | `Integer` | `Not Null` | Έτος αναφοράς. |
| `billing_month` | `Integer` | `Not Null` | Μήνας αναφοράς (`1`–`12`). |
| `included_oil_purchase_id` | `Integer` | `FK -> oil_purchases.id, Nullable` | Η αγορά πετρελαίου που συμπεριλαμβάνεται στα κοινόχρηστα του μήνα (`NULL` = καμία). |

*Unique Constraint:* `(building_id, billing_year, billing_month)`

### 2.6 `tenant_payments` (Πληρωμές Ενοικιαστών)
Αντιστοιχεί στο φύλλο `Πληρωμές Ενοικιαστών`. Καταγράφει κάθε είσπραξη ενοικίου ή/και κοινοχρήστων που αφορά συγκεκριμένο μήνα μίσθωσης.

| Πεδίο | Τύπος Δεδομένων | Περιορισμοί | Περιγραφή |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PK, AutoIncrement` | Μοναδικό αναγνωριστικό πληρωμής. |
| `apartment_id` | `Integer` | `FK -> apartments.id, Not Null` | Σύνδεση με το διαμέρισμα. |
| `billing_year` | `Integer` | `Not Null` | Έτος ενοικίου/κοινοχρήστων που αφορά η πληρωμή. |
| `billing_month` | `Integer` | `Not Null` | Μήνας ενοικίου/κοινοχρήστων (`1`–`12`) που αφορά η πληρωμή. |
| `rent_payment_date` | `Date` | `Nullable` | Ημερομηνία καταβολής ενοικίου. |
| `rent_amount_paid` | `Numeric(10, 2)` | `Not Null, Default 0.00` | Ποσό ενοικίου που καταβλήθηκε. |
| `utilities_payment_date` | `Date` | `Nullable` | Ημερομηνία καταβολής κοινοχρήστων. |
| `utilities_amount_paid` | `Numeric(10, 2)` | `Not Null, Default 0.00` | Ποσό κοινοχρήστων που καταβλήθηκε (μπορεί να είναι και αρνητικό σε περίπτωση επιστροφής/συμψηφισμού δαπάνης ενοίκου). |
| `receipt_printed` | `Boolean` | `Not Null, Default False` | Ένδειξη αν έχει εκδοθεί απόδειξη (`Ναι`/`Όχι`). |
| `notes` | `Text` | `Nullable` | Παρατηρήσεις (π.χ. συμψηφισμοί επισκευών, δόσεις, ανάλυση πληρωμής πετρελαίου). |

### 2.7 `receipts` (Εκδοθείσες Αποδείξεις & Μεταφορά Υπολοίπων)
Αντιστοιχεί στο φύλλο `Αποδείξεις`. Κρατά το ιστορικό εκδοθεισών αποδείξεων και το **υπόλοιπο κοινοχρήστων (πλην πετρελαίου)** που μεταφέρεται στον επόμενο μήνα.

| Πεδίο | Τύπος Δεδομένων | Περιορισμοί | Περιγραφή |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PK, AutoIncrement` | Μοναδικό αναγνωριστικό απόδειξης. |
| `apartment_id` | `Integer` | `FK -> apartments.id, Not Null` | Σύνδεση με το διαμέρισμα. |
| `tenant_payment_id` | `Integer` | `FK -> tenant_payments.id, Nullable` | Σύνδεση με την εγγραφή πληρωμής (υλοποιεί τη λειτουργία `MetavasiStinPliromi`). |
| `billing_year` | `Integer` | `Not Null` | Έτος ενοικίου που αφορά η απόδειξη. |
| `billing_month` | `Integer` | `Not Null` | Μήνας ενοικίου (`1`–`12`) που αφορά η απόδειξη. |
| `tenant_name` | `String(150)` | `Not Null` | Όνομα ενοικιαστή κατά την έκδοση της απόδειξης. |
| `issue_date` | `Date` | `Not Null` | Ημερομηνία έκδοσης απόδειξης ($\max(\text{rent\_date}, \text{utilities\_date})$). |
| `carryover_balance` | `Numeric(10, 2)` | `Not Null, Default 0.00` | Υπόλοιπο κοινοχρήστων (όχι πετρελαίου) που μεταφέρεται στον επόμενο μήνα (`+` οφειλή ενοίκου, `-` πιστωτικό υπέρ ενοίκου). |
| `notes` | `Text` | `Nullable` | Παρατηρήσεις απόδειξης (π.χ. `"Του χάρισα 0,02€"`). |

*Unique Constraint:* `(apartment_id, billing_year, billing_month, issue_date)` (αποτροπή διπλοεγγραφών όπως στη macro `DimiourgiaApodeixis`).

### 2.8 `oil_purchases` (Αγορές Πετρελαίου)
Αντιστοιχεί στον αριστερό πίνακα (`Αγορά Πετρελαίου`, στήλες `A:I`) του φύλλου `Αγορές πετρελαίου`.

| Πεδίο | Τύπος Δεδομένων | Περιορισμοί | Περιγραφή |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PK, AutoIncrement` | Μοναδικό αναγνωριστικό αγοράς πετρελαίου. |
| `building_id` | `Integer` | `FK -> buildings.id, Not Null` | Σύνδεση με το κτήριο. |
| `purchase_date` | `Date` | `Not Null` | Ημερομηνία παραλαβής πετρελαίου. |
| `liters` | `Numeric(10, 2)` | `Not Null` | Ποσότητα σε λίτρα. |
| `level_before_cm` | `Numeric(6, 2)` | `Nullable` | Μέτρηση δεξαμενής σε εκατοστά πριν την παραλαβή. |
| `level_after_cm` | `Numeric(6, 2)` | `Nullable` | Μέτρηση δεξαμενής σε εκατοστά μετά την παραλαβή. |
| `price_per_liter` | `Numeric(8, 4)` | `Not Null` | Τιμή ανά λίτρο σε ευρώ (π.χ. `1.3680`). |
| `total_cost` | `Numeric(10, 2)` | `Not Null` | Συνολικό κόστος αγοράς ($\text{liters} \times \text{price\_per\_liter}$). |

### 2.9 `oil_purchase_allocations` (Χρεώσεις Ενοίκων ανά Αγορά Πετρελαίου)
Αντιστοιχεί στον δεξιό πίνακα (`Χρεώσεις Ενοίκων`, στήλες `M:S`) του φύλλου `Αγορές πετρελαίου`. Διατηρεί το ιστορικό χρέωσης κάθε ενοίκου ανά αγορά.

| Πεδίο | Τύπος Δεδομένων | Περιορισμοί | Περιγραφή |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PK, AutoIncrement` | Μοναδικό αναγνωριστικό χρέωσης. |
| `oil_purchase_id` | `Integer` | `FK -> oil_purchases.id, On Delete Cascade` | Σύνδεση με την αγορά πετρελαίου. |
| `apartment_id` | `Integer` | `FK -> apartments.id, Not Null` | Σύνδεση με το διαμέρισμα. |
| `tenant_or_owner_name` | `String(150)` | `Not Null` | Όνομα ενοικιαστή ή ιδιοκτήτη (αν το διαμέρισμα ήταν κλειστό). |
| `percentage` | `Numeric(8, 4)` | `Not Null` | Προσαρμοσμένο ποσοστό συμμετοχής (%) τη στιγμή της αγοράς. |
| `amount` | `Numeric(10, 2)` | `Not Null` | Χρεωθέν ποσό ($\text{total\_cost} \times \text{percentage} / 100$). |
| `notes` | `String(255)` | `Nullable` | Σημειώσεις (π.χ. `"κλειστό 2ος εξωτερικό"`). |

### 2.10 `oil_payments` (Πληρωμές & Προκαταβολές Πετρελαίου)
Αντιστοιχεί στο φύλλο `Πληρωμές πετρελαίου`.

| Πεδίο | Τύπος Δεδομένων | Περιορισμοί | Περιγραφή |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PK, AutoIncrement` | Μοναδικό αναγνωριστικό συναλλαγής. |
| `apartment_id` | `Integer` | `FK -> apartments.id, Not Null` | Σύνδεση με το διαμέρισμα. |
| `oil_purchase_id` | `Integer` | `FK -> oil_purchases.id, Nullable` | Αγορά πετρελαίου που αφορά (`NULL` αν πρόκειται για αδέσμευτη προκαταβολή πριν από αγορά). |
| `payment_type` | `String(30)` | `Not Null` | `"Προκαταβολή"` ή `"Πληρωμή"`. |
| `payment_date` | `Date` | `Not Null` | Ημερομηνία καταβολής. |
| `amount` | `Numeric(10, 2)` | `Not Null` | Ποσό καταβολής σε ευρώ. |
| `payer_name` | `String(150)` | `Nullable` | Όνομα καταθέτη (χρήσιμο όταν ο ένοικος αλλάζει). |
| `notes` | `Text` | `Nullable` | Παρατηρήσεις (π.χ. `"εικονική πληρωμή για κλειστό διαμέρισμα"`). |

### 2.11 `oil_tank_balances` (Υπόλοιπο Πετρελαίου Δεξαμενής)
Αντιστοιχεί στο φύλλο `Υπόλοιπο πετρελαίου`. Χρησιμοποιείται όταν μετράται το υπάρχον πετρέλαιο στη δεξαμενή (π.χ. κατά την είσοδο νέου ενοικιαστή σε κλειστό διαμέρισμα).

| Πεδίο | Τύπος Δεδομένων | Περιορισμοί | Περιγραφή |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PK, AutoIncrement` | Μοναδικό αναγνωριστικό εγγραφής υπολοίπου. |
| `oil_purchase_id` | `Integer` | `FK -> oil_purchases.id, Not Null` | Η αγορά αναφοράς βάσει της οποίας υπολογίζεται η τιμή λίτρου. |
| `measurement_date` | `Date` | `Not Null` | Ημερομηνία μέτρησης της δεξαμενής. |
| `remaining_cm` | `Numeric(6, 2)` | `Not Null` | Υπόλοιπο στη δεξαμενή σε εκατοστά (`cm`). |
| `remaining_liters` | `Numeric(10, 2)` | `Not Null` | Υπόλοιπο σε λίτρα ($\text{remaining\_cm} \times 20$). |
| `remaining_value` | `Numeric(10, 2)` | `Not Null` | Συνολική αξία υπολοίπου ($\text{remaining\_liters} \times \text{price\_per\_liter}$). |
| `apartment_id` | `Integer` | `FK -> apartments.id, Not Null` | Το διαμέρισμα που χρεώνεται συμμετοχή. |
| `tenant_name` | `String(150)` | `Not Null` | Όνομα νέου ενοικιαστή. |
| `percentage` | `Numeric(8, 4)` | `Not Null` | Ποσοστό συμμετοχής (π.χ. `17.0000`). |
| `charge_amount` | `Numeric(10, 2)` | `Not Null` | Ποσό συμμετοχής ενοίκου ($\text{remaining\_value} \times \text{percentage} / 100$). |
| `paid_date` | `Date` | `Nullable` | Ημερομηνία εφάπαξ εξόφλησης (`NULL` = εκκρεμής οφειλή). |

### 2.12 `natural_gas_bills` (Λογαριασμοί Φυσικού Αερίου 4ου–5ου)
Αντιστοιχεί στο φύλλο `Φυσικό αέριο`.

| Πεδίο | Τύπος Δεδομένων | Περιορισμοί | Περιγραφή |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PK, AutoIncrement` | Μοναδικό αναγνωριστικό λογαριασμού Φ.Α. |
| `bill_type` | `String(30)` | `Not Null` | `"Έναντι"` ή `"Εκκαθαριστικός"`. |
| `bill_date` | `Date` | `Not Null` | Ημερομηνία καταγραφής/μέτρησης ωρομετρητών. |
| `period_from` | `Date` | `Nullable` | Ημερομηνία έναρξης περιόδου λογαριασμού. |
| `period_to` | `Date` | `Nullable` | Ημερομηνία λήξης περιόδου λογαριασμού. |
| `meter_5th` | `Numeric(10, 2)` | `Not Null` | Ένδειξη ωρομετρητή 5ου ορόφου (ώρες). |
| `meter_4th` | `Numeric(10, 2)` | `Not Null` | Ένδειξη ωρομετρητή 4ου ορόφου (ώρες). |
| `issue_date` | `Date` | `Nullable` | Ημερομηνία έκδοσης λογαριασμού παρόχου. |
| `due_date` | `Date` | `Nullable` | Ημερομηνία λήξης πληρωμής λογαριασμού. |
| `amount` | `Numeric(10, 2)` | `Not Null, Default 0.00` | Συνολικό ποσό λογαριασμού (€). |
| `payment_date` | `Date` | `Nullable` | Ημερομηνία πληρωμής. |

### 2.13 `document_templates` (Προσαρμόσιμα Πρότυπα Απόδειξης & Ειδοποίησης)
Αποθηκεύει το μορφοποιημένο κείμενο/HTML με placeholders (`{{...}}`) που ορίζει ο χρήστης για κάθε τύπο εκτυπώσιμου εντύπου, ώστε η **Απόδειξη** και η **Ειδοποίηση Κοινοχρήστων** να διαμορφώνονται ανεξάρτητα αλλά να τροφοδοτούνται από τα ίδια δεδομένα ανά ένοικο.

| Πεδίο | Τύπος Δεδομένων | Περιορισμοί | Περιγραφή |
| :--- | :--- | :--- | :--- |
| `id` | `Integer` | `PK, AutoIncrement` | Μοναδικό αναγνωριστικό προτύπου. |
| `doc_type` | `String(30)` | `Unique, Not Null` | Τύπος εντύπου: `"receipt"` (Απόδειξη) ή `"notice"` (Ειδοποίηση Κοινοχρήστων). |
| `title` | `String(100)` | `Not Null` | Περιγραφικός τίτλος προτύπου. |
| `template_body` | `Text` | `Not Null` | Το κείμενο/HTML του εντύπου με placeholders (π.χ. `{{salutation_accusative}}`, `{{utilities_bills_table}}`). |
| `default_body` | `Text` | `Not Null` | Το αρχικό εργοστασιακό πρότυπο (για επαναφορά με 1 κλικ). |
| `updated_at` | `DateTime` | `Not Null` | Ημερομηνία και ώρα τελευταίας αποθήκευσης. |

---

## 3. Διάγραμμα Σχέσεων (ER Overview) & Ευρετήρια (Indexes)

```text
buildings (1) ──< (N) apartments (1) ──< (N) leases
   │                     │
   │                     ├──< (N) tenant_payments (1) ──< (0..1) receipts
   │                     ├──< (N) oil_purchase_allocations >── (1) oil_purchases
   │                     ├──< (N) oil_payments >────────────── (0..1) oil_purchases
   │                     └──< (N) oil_tank_balances >───────── (1) oil_purchases
   │
   ├──< (N) utility_bills
   └──< (N) monthly_settings >── (0..1) oil_purchases

document_templates (standalone configuration table: "receipt", "notice")
```

### Προτεινόμενα Ευρετήρια (Database Indexes) για Ταχύτητα < 2ms
* `idx_leases_apt_dates` on `leases(apartment_id, start_date, end_date)`
* `idx_bills_building_period` on `utility_bills(building_id, billing_year, billing_month)`
* `idx_payments_apt_period` on `tenant_payments(apartment_id, billing_year, billing_month)`
* `idx_receipts_apt_period` on `receipts(apartment_id, billing_year, billing_month, issue_date)`
* `idx_oil_alloc_purchase` on `oil_purchase_allocations(oil_purchase_id, apartment_id)`
* `idx_oil_payments_apt_purchase` on `oil_payments(apartment_id, oil_purchase_id)`

---

## 4. Προδιαγραφές REST API Endpoints (FastAPI)

### 4.1 Κανόνες Επικοινωνίας & Χειρισμού Σφαλμάτων
* Όλα τα endpoints επιστρέφουν αποκρίσεις JSON (`application/json`) με κωδικοποίηση UTF-8 (εξαιρούνται τα endpoints `/api/pdf/*` που επιστρέφουν `application/pdf`).
* Τα global query parameters **`year: int`** και **`month: int`** αποστέλλονται από το frontend σε κάθε αίτημα που εξαρτάται από την επιλεγμένη περίοδο.
* Σε περίπτωση επιχειρησιακού σφάλματος (π.χ. διπλοεγγραφή απόδειξης, αλληλοεπικαλυπτόμενο μισθωτήριο, μη έγκυρο αρχείο Excel), το API επιστρέφει HTTP `400 Bad Request` ή `409 Conflict` με JSON `{"detail": "<Κατανοητό ελληνικό μήνυμα σφάλματος>"}`.

### 4.2 Endpoints Επισκόπησης (Dashboard) & Υπολογισμών Κοινοχρήστων

* **`GET /api/dashboard?year={year}&month={month}`**
  - **Περιγραφή:** Τροφοδοτεί την αρχική σελίδα (Επισκόπηση).
  - **Response JSON:**
    ```json
    {
      "year": 2026,
      "month": 11,
      "month_name": "Νοέμβριος",
      "kpis": {
        "unpaid_rent_total": 300.00,
        "unpaid_utilities_total": 29.55,
        "pending_oil_total": 0.00
      },
      "included_oil_purchase": null,
      "rows": [
        {
          "apartment_id": 1,
          "building_name": "Ευδόξου 26",
          "apartment_name": "Ισόγειο",
          "status": "Α",
          "tenant_name": "Κοσσίδας Γιώργος",
          "lease_start": "2026-06-01",
          "lease_end": null,
          "monthly_rent": 300.00,
          "rent_paid_current_month": 300.00,
          "unpaid_rent": 0.00,
          "utilities_current_balance": -16.19,
          "utilities_unpaid": 0.00,
          "oil_charge": 0.00,
          "oil_paid": 0.00,
          "oil_unpaid": 0.00,
          "unused_oil_advances": 0.00,
          "tank_balance_due": 0.00
        }
      ]
    }
    ```

* **`GET /api/utilities/sheet?year={year}&month={month}&building_id={id}`**
  - **Περιγραφή:** Επιστρέφει τον πλήρη υπολογισμένο Πίνακα Κοινοχρήστων Ευδόξου 26 για τον επιλεγμένο μήνα, συμπεριλαμβανομένων των προσαρμοσμένων χιλιοστών, της επιβάρυνσης ιδιοκτήτη, των λογαριασμών του μήνα και των πληρωμών.

* **`PUT /api/utilities/settings?year={year}&month={month}`**
  - **Body:** `{"building_id": 1, "included_oil_purchase_id": 5}` (ή `null` για αφαίρεση).
  - **Περιγραφή:** Ενημερώνει ποια αγορά πετρελαίου συμπεριλαμβάνεται στα κοινόχρηστα του επιλεγμένου μήνα.

### 4.3 Endpoints Διαχείρισης Λογαριασμών, Πληρωμών & Αποδείξεων

* **Λογαριασμοί Κοινοχρήστων (`/api/bills`):**
  - `GET /api/bills?year={year}&month={month}&all_months={bool}`: Λίστα λογαριασμών.
  - `POST /api/bills`: Προσθήκη νέου λογαριασμού (ταξινομεί αυτόματα τους τύπου `"Πετρελαίου"` μετά τους `"Γενικό"`).
  - `PUT /api/bills/{id}`: Επεξεργασία λογαριασμού.
  - `DELETE /api/bills/{id}`: Διαγραφή λογαριασμού.

* **Πληρωμές Ενοικιαστών (`/api/payments`):**
  - `GET /api/payments?year={year}&month={month}&apartment_id={id}`: Λίστα πληρωμών (με δυναμικό υπολογισμό του συμβατικού ενοικίου της περιόδου).
  - `POST /api/payments`: Καταχώρηση νέας πληρωμής ενοικίου/κοινοχρήστων.
  - `PUT /api/payments/{id}`: Ενημέρωση πληρωμής.
  - `DELETE /api/payments/{id}`: Διαγραφή πληρωμής.
  - `POST /api/payments/{id}/create-receipt`: Εκτελεί τη λογική της macro `DimiourgiaApodeixis`:
    - **Body:** `{"carryover_balance": -16.19, "notes": ""}`
    - Ελέγχει διπλοεγγραφή βάσει `(apartment_id, billing_year, billing_month, max_payment_date)`. Αν υπάρχει, επιστρέφει `409 Conflict` με το `existing_receipt_id`.
    - Δημιουργεί την εγγραφή στον πίνακα `receipts` και θέτει `receipt_printed = True` στην πληρωμή.

* **Αποδείξεις (`/api/receipts`):**
  - `GET /api/receipts?year={year}&month={month}&apartment_id={id}`: Λίστα εκδοθεισών αποδείξεων (κάθε εγγραφή περιλαμβάνει και το `tenant_payment_id` για άμεση μετάβαση στην αντίστοιχη πληρωμή).
  - `PUT /api/receipts/{id}`: Επεξεργασία υπολοίπου ή παρατηρήσεων απόδειξης.
  - `DELETE /api/receipts/{id}`: Διαγραφή απόδειξης (και επαναφορά `receipt_printed = False` στην αντίστοιχη πληρωμή).

### 4.4 Endpoints Διαχείρισης Πετρελαίου

* **Αγορές Πετρελαίου (`/api/oil/purchases`):**
  - `GET /api/oil/purchases`: Επιστρέφει όλες τις αγορές με υπολογισμένα `total_cost`, `paid_by_tenants`, `remaining_amount`, `is_fully_paid` και τη λίστα `allocations` ανά διαμέρισμα.
  - `POST /api/oil/purchases`: Δημιουργεί νέα αγορά και **παράγει αυτόματα** τις εγγραφές `oil_purchase_allocations` εφαρμόζοντας τα προσαρμοσμένα χιλιοστά πετρελαίου (30%/70%) της ημερομηνίας αγοράς.
  - `PUT /api/oil/purchases/{id}`: Επεξεργασία αγοράς ή/και χειροκίνητη προσαρμογή των `allocations` ανά διαμέρισμα.
  - `DELETE /api/oil/purchases/{id}`: Διαγραφή αγοράς.

* **Πληρωμές & Προκαταβολές Πετρελαίου (`/api/oil/payments`):**
  - `GET /api/oil/payments?purchase_id={id}&unassigned_only={bool}`: Επιστρέφει τις συναλλαγές πετρελαίου, καθώς και τους συγκεντρωτικούς πίνακες: (α) *Άθροισμα προκαταβολών* και (β) *Άθροισμα πληρωμών* ανά διαμέρισμα.
  - `POST /api/oil/payments`: Καταχώρηση προκαταβολής (με `oil_purchase_id = null` ή επιλεγμένη αγορά) ή πληρωμής.
  - `PUT /api/oil/payments/{id}`: Ενημέρωση (π.χ. αντιστοίχιση αδέσμευτης προκαταβολής σε νέα αγορά).
  - `DELETE /api/oil/payments/{id}`: Διαγραφή συναλλαγής.

* **Υπόλοιπο Δεξαμενής (`/api/oil/tank-balances`):**
  - `GET /api/oil/tank-balances`: Επιστρέφει τις μετρήσεις υπολοίπου δεξαμενής και τις χρεώσεις συμμετοχής νέων ενοικιαστών.
  - `POST /api/oil/tank-balances`: Καταχώρηση μέτρησης εκατοστών (`remaining_cm`) και αυτόματος υπολογισμός λίτρων ($\times 20$), αξίας και ποσού συμμετοχής.
  - `PUT /api/oil/tank-balances/{id}`: Ενημέρωση (π.χ. συμπλήρωση `paid_date` όταν εξοφληθεί).
  - `DELETE /api/oil/tank-balances/{id}`: Διαγραφή εγγραφής.

### 4.5 Endpoints Ενοικιαστών, Κουδουνιών & Φυσικού Αερίου

* **Ενοικιαστές & Μισθωτήρια (`/api/leases`):**
  - `GET /api/leases/current?year={year}&month={month}`: Επιστρέφει τον πίνακα «Τρέχουσα Κατάσταση» (Ανοιχτό/Κλειστό, Ενοικιαστής, Προσφώνηση στην αιτιατική, Ενοίκιο €, Ολογράφως, Ιδιοκτήτης, Πρώτος μήνας ενοικιαστή).
  - `GET /api/leases/history`: Επιστρέφει το πλήρες ιστορικό μισθωτηρίων.
  - `POST /api/leases`: Προσθήκη νέου μισθωτηρίου.
  - `PUT /api/leases/{id}`: Επεξεργασία μισθωτηρίου (π.χ. συμπλήρωση `end_date` κατά τη λήξη).
  - `DELETE /api/leases/{id}`: Διαγραφή μισθωτηρίου.

* **Κουδούνια Εισόδου (`/api/doorbells`):**
  - `GET /api/doorbells?year={year}&month={month}`: Επιστρέφει τις 11 ετικέτες κουδουνιών της Ευδόξου 26 μορφοποιημένες βάσει των ενεργών ενοικιαστών του μήνα.
  - `PUT /api/doorbells/{apartment_id}`: Ενημερώνει το πεδίο `extra_doorbell_name` (π.χ. όνομα συζύγου).

* **Φυσικό Αέριο 4ου–5ου (`/api/gas`):**
  - `GET /api/gas`: Επιστρέφει όλους τους λογαριασμούς φυσικού αερίου με υπολογισμένες τις ώρες κατανάλωσης περιόδου, τα ποσοστά (%) και τα ποσά (€) για 4ο και 5ο όροφο.
  - `POST /api/gas` / `PUT /api/gas/{id}` / `DELETE /api/gas/{id}`: CRUD λογαριασμών φυσικού αερίου.

### 4.6 Endpoints Παραγωγής PDF, Σχεδιαστή Εντύπων & Εισαγωγής Excel

* **Παραγωγή PDF:**
  - `GET /api/pdf/receipt/{apartment_id}?year={year}&month={month}` $\rightarrow$ Επιστρέφει PDF Απόδειξης Είσπραξης (αποδίδοντας το αποθηκευμένο πρότυπο `"receipt"` με τα υπολογισμένα δεδομένα του ενοίκου).
  - `GET /api/pdf/notice/{apartment_id}?year={year}&month={month}` $\rightarrow$ Επιστρέφει PDF Ειδοποίησης Κοινοχρήστων (αποδίδοντας το αποθηκευμένο πρότυπο `"notice"` με τα υπολογισμένα δεδομένα του ενοίκου).
  - `GET /api/pdf/utilities-table?year={year}&month={month}` $\rightarrow$ Επιστρέφει PDF Πίνακα Κοινοχρήστων Ευδόξου 26.
  - `GET /api/pdf/doorbells?year={year}&month={month}` $\rightarrow$ Επιστρέφει PDF Ετικετών Κουδουνιών.
* **Σχεδιαστής Προτύπων (`/api/templates`):**
  - `GET /api/templates/{doc_type}` (`doc_type` $\in$ `{"receipt", "notice"}`) $\rightarrow$ Επιστρέφει το τρέχον κείμενο/HTML του προτύπου και τη λίστα όλων των διαθέσιμων placeholders με περιγραφές.
  - `PUT /api/templates/{doc_type}` $\rightarrow$ Αποθηκεύει το τροποποιημένο από τον χρήστη κείμενο/HTML προτύπου.
  - `POST /api/templates/{doc_type}/preview` $\rightarrow$ Δέχεται προσωρινό `template_body`, `apartment_id`, `year`, `month` και επιστρέφει rendered HTML προεπισκόπηση με πραγματικά δεδομένα.
  - `POST /api/templates/{doc_type}/reset` $\rightarrow$ Επαναφέρει το `template_body` στην αρχική εργοστασιακή τιμή (`default_body`).
* **Εισαγωγή από Excel:**
  - `POST /api/import/excel` (`multipart/form-data`, πεδίο `file`, query `dry_run: bool = False`) $\rightarrow$ Διαβάζει αρχείο `.ods`/`.xlsx`/`.xls`, δημιουργεί αυτόματο backup της βάσης και εισάγει τα δεδομένα επιστρέφοντας αναλυτική αναφορά πλήθους εγγραφών.
### 4.7 Endpoints Παραμέτρων Συστήματος (Κτήρια/Διαμερίσματα) & Export Δεδομένων

* **Διαχείριση Κτηρίων (`/api/buildings`):**
  - `GET /api/buildings` $\rightarrow$ Επιστρέφει τη λίστα όλων των κτηρίων με το πλήθος διαμερισμάτων ανά κτήριο.
  - `POST /api/buildings` $\rightarrow$ Προσθήκη νέου κτηρίου (`name`, `city`, `includes_utilities`).
  - `PUT /api/buildings/{id}` $\rightarrow$ Επεξεργασία στοιχείων κτηρίου.
  - `DELETE /api/buildings/{id}` $\rightarrow$ Διαγραφή κτηρίου (επιστρέφει `400 Bad Request` αν υπάρχουν συνδεδεμένα διαμερίσματα).

* **Διαχείριση Διαμερισμάτων (`/api/apartments`):**
  - `GET /api/apartments?building_id={id}` $\rightarrow$ Επιστρέφει τα διαμερίσματα (προαιρετικά φιλτραρισμένα ανά κτήριο), ταξινομημένα κατά `sort_order`.
  - `POST /api/apartments` $\rightarrow$ Προσθήκη νέου διαμερίσματος (`building_id`, `name`, `sort_order`, `owner_name`, `general_shares`, `heating_shares`, `rent_period_type`, `extra_doorbell_name`).
  - `PUT /api/apartments/{id}` $\rightarrow$ Επεξεργασία στοιχείων & χιλιοστών διαμερίσματος.
  - `DELETE /api/apartments/{id}` $\rightarrow$ Διαγραφή διαμερίσματος (επιστρέφει `400 Bad Request` αν υπάρχουν καταχωρημένα μισθωτήρια ή πληρωμές).

* **Εξαγωγή Δεδομένων (`/api/export`):**
  - `GET /api/export/excel?format=xlsx` (`format` $\in$ `{"xlsx", "ods"}`) $\rightarrow$ Εξάγει όλους τους πίνακες δεδομένων της βάσης σε ένα οργανωμένο αρχείο υπολογιστικού φύλλου με ξεχωριστά tabs (*Κτήρια & Διαμερίσματα*, *Μισθωτήρια*, *Λογαριασμοί Κοινοχρήστων*, *Πληρωμές Ενοικιαστών*, *Αποδείξεις*, *Αγορές Πετρελαίου*, *Χρεώσεις Πετρελαίου*, *Πληρωμές Πετρελαίου*, *Υπόλοιπο Δεξαμενής*, *Φυσικό Αέριο*).
  - `GET /api/export/database` $\rightarrow$ Δημιουργεί ασφαλές στιγμιότυπο (SQLite online backup API) και επιστρέφει το αρχείο `koinohrista_backup_YYYYMMDD_HHMMSS.db` για κατέβασμα.
