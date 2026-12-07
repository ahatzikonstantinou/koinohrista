# Κεφάλαιο 6: Open Banking (PSD2) & Αυτόματη Αντιστοίχιση Πληρωμών — Σχεδίαση & Επεξήγηση

[← Προηγούμενο: Κεφάλαιο 5 — Μηχανισμός Εισαγωγής Δεδομένων](05_migration_and_user_guide.md) | [↑ Επιστροφή στον Πίνακα Περιεχομένων](koinohrista.md)

---

Το παρόν έγγραφο περιγράφει την αρχιτεκτονική, το μοντέλο δεδομένων, τις ροές λειτουργίας και τους κανόνες ασφαλείας της ενσωμάτωσης **Open Banking (PSD2)** στην εφαρμογή **Koinohrista**.

---

## 6.1 Αρχιτεκτονική & Διαχωρισμός Περιβαλλόντων

Η υλοποίηση βασίζεται στον αυστηρό διαχωρισμό του κώδικα **Production (Enable Banking PSD2)** από τον κώδικα **Local Dev Mock**, ώστε σε εγκατάσταση παραγωγής να απενεργοποιείται πλήρως με μία μόνο μεταβλητή περιβάλλοντος (`ENABLE_MOCK_BANKING=false`).

```text
app/
├── database.py                        # Idempotent migrations (_migrate_open_banking)
├── models/models.py                   # ORM models (BankConnection, BankTransaction & νέες στήλες)
├── main.py                            # Εγγραφή routers (conditional mount για mock_router)
├── routers/
│   ├── open_banking.py                # Καθαρό Production Enable Banking API + Smart Matcher
│   ├── open_banking_mock.py           # Απομονωμένο Dev Mock API (connect & simulate)
│   ├── management.py                  # Απόδοση rent_reference_code & notice_reference_code στα PDF
│   └── export.py                      # Εξαγωγή Excel με τις νέες στήλες
├── importer.py                        # Εισαγωγή Excel με διατήρηση κωδικών & source
└── frontend/
    ├── css/style.css                  # Όλα τα styles συγκεντρωμένα (χωρίς inline <style> στα JS)
    ├── locales/{el,en}.json           # Πλήρης υποστήριξη i18n
    └── js/views/
        ├── payments.js                # Tab «Τραπεζική Σύνδεση & Κινήσεις», source icons & helper codes
        ├── banking_mock.js            # Απομονωμένο UI προσομοίωσης εμβασμάτων (Dev only)
        ├── tenants.js                 # Στήλη «Κωδικός Πληρωμής» (RENT-...) με 1-click αντιγραφή
        └── templates_editor.js        # Chips placeholders {{rent_reference_code}} & {{notice_reference_code}}
```

---

## 6.2 Μοντέλο Βάσης Δεδομένων

### 6.2.1 Νέοι Πίνακες
1. **`bank_connections`**: Αποθηκεύει τις εξουσιοδοτημένες συνδέσεις λογαριασμών (PSD2 consents διάρκειας 90 ημερών).
   - `session_id` (UNIQUE), `account_uid`, `iban`, `aspsp_name`, `aspsp_country`, `consent_expires_at`, `last_synced_at`, `is_active`.
2. **`bank_transactions`**: Αποθηκεύει τις εισερχόμενες τραπεζικές πιστώσεις (`CRDT`).
   - `transaction_id` (UNIQUE — αποτρέπει διπλοεγγραφές σε επαναλαμβανόμενα sync), `booking_date`, `amount`, `currency`, `remittance_info`, `debtor_name`.
   - Πεδία αντιστοίχισης: `matched_type` (`rent` / `utilities`), `matched_apartment_id`, `matched_year`, `matched_month`, `confidence_score` (`0`–`100`).
   - Κατάσταση (`status`): `pending_review` -> `matched` ή `ignored`.

### 6.2.2 Νέες Στήλες σε Υπάρχοντες Πίνακες
- **`leases.rent_reference_code`**: Μοναδικός πάγιος κωδικός ενοικίου ανά μισθωτήριο, μορφής `RENT-B{building_id}-A{apartment_id}-{100 + lease_id}` (π.χ. `RENT-B1-A2-101`).
- **`receipts.notice_reference_code`**: Μοναδικός μηνιαίος κωδικός ειδοποίησης κοινοχρήστων, μορφής `KOIN-B{building_id}-A{apartment_id}-{YY}{MM}` (π.χ. `KOIN-B1-A2-2612`).
- **`tenant_payments.source`**: Προέλευση καταχώρησης (`manual`, `open_banking`, `excel_import`).
- **`tenant_payments.bank_transaction_id`**: Συνδέει την εγγραφή πληρωμής με τη συγκεκριμένη συναλλαγή του `bank_transactions` για ασφαλή ανάκληση.

---

## 6.3 Αλγόριθμος Smart Matching (`match_incoming_transaction`)

Κάθε εισερχόμενο έμβασμα περνά από κανονικοποίηση κειμένου (κεφαλαία, αφαίρεση ελληνικών τόνων μέσω Unicode `NFKD`, συμπύκνωση κενών) και αξιολογείται ιεραρχικά:

| Προτεραιότητα | Κριτήριο Εντοπισμού | Τύπος | Βεβαιότητα |
| :---: | :--- | :---: | :---: |
| **1** | Εντοπισμός μοτίβου `RENT-B\d+-A(\d+)-\d+` στην αιτιολογία | `rent` | **100%** |
| **2** | Εντοπισμός μοτίβου `KOIN-B\d+-A(\d+)-(\d{2})(\d{2})` στην αιτιολογία | `utilities` | **100%** |
| **3** | Ταύτιση επωνύμου ενεργού ενοικιαστή + ακριβές ποσό μηνιαίου ενοικίου (`±0.05€`) | `rent` | **85%** |
| **4** | Ταύτιση επωνύμου ενεργού ενοικιαστή χωρίς ακριβές ποσό (ανίχνευση λέξης `ΚΟΙΝ`/`KOIN`) | `rent` / `utilities` | **65%** |
| **5** | Καμία ταύτιση (π.χ. επιστροφή φόρου, άσχετο έμβασμα) | `None` | **0%** |

---

## 6.4 Κύκλος Ζωής Τραπεζικών Συναλλαγών & Κανόνες Ασφαλείας

```text
   [Εισερχόμενο Έμβασμα]
             │
             ▼
    ┌─────────────────┐   Αγνόηση (Ignore)    ┌─────────────┐
    │ pending_review  │ ────────────────────► │   ignored   │
    │  (Εκκρεμείς)    │ ◄──────────────────── │ (Αγνοημένες)│
    └────────┬────────┘  Επαναφορά (Restore)  └─────────────┘
             │
             │ Επιβεβαίωση Είσπραξης (Confirm)
             ▼
    ┌─────────────────┐
    │     matched     │ ──► Δημιουργία/ενημέρωση γραμμής στο tenant_payments (source='open_banking')
    │ (Επιβεβαιωμένες)│
    └────────┬────────┘
             │
             ├─► Αν receipt_printed == 0 ──► Επιτρέπεται «Ανάκληση» (Unconfirm -> pending_review)
             └─► Αν receipt_printed == 1 ──► ΚΛΕΙΔΩΜΕΝΟ (disabled κουμπί + HTTP 409 Conflict)
```

### Βασικοί Κανόνες Ακεραιότητας
1. **Ανεξάρτητες Εγγραφές Πληρωμών:** Κάθε επιβεβαιωμένη τραπεζική κίνηση καταχωρείται ως ξεχωριστή γραμμή πληρωμής (αξιοποιώντας κενή αρχική γραμμή μήνα μόνο αν υπάρχει), ώστε πολλαπλές καταθέσεις εντός του ίδιου μήνα να διατηρούν την ακριβή ημερομηνία και αιτιολογία τους.
2. **Προστασία Εκδοθείσας Απόδειξης:** Εφόσον για μια πληρωμή έχει ήδη εκδοθεί Απόδειξη (`receipt_printed = 1`), η ανάκληση (`POST /api/banking/transactions/{id}/unconfirm`) μπλοκάρεται τόσο στο UI όσο και στο backend (`HTTP 409`), απαιτώντας πρώτα τη διαγραφή της απόδειξης.

---

## 6.5 Λειτουργίες Διεπαφής Χρήστη (UI / UX) & Έντυπα

- **Πληρωμές & Αποδείξεις (`payments.js`):**
  - **Καρτέλα «Τραπεζική Σύνδεση & Κινήσεις»:** Ένδειξη ενεργής σύνδεσης & λήξης 90 ημερών, φίλτρα προβολής (*Εκκρεμείς / Επιβεβαιωμένες / Αγνοημένες*), έγχρωμα badges βεβαιότητας (`100%`, `85%`, `0%`) και ενέργειες 1-κλικ.
  - **Δείκτες Προέλευσης Πληρωμής:** Εικονίδια μπροστά από κάθε ποσό (`🖐️` Χειροκίνητη, `🏛️` Open Banking, `📊` Εισαγωγή από Excel) με υβριδικό tooltip (hover σε desktop, tap με auto-dismiss 2.8s σε smartphone) και υπόμνημα κάτω από τον πίνακα.
  - **Helper Στήλη Κωδικών:** Οι κωδικοί `RENT-...` και `KOIN-...` εμφανίζονται στις helper στήλες με αντιγραφή 1-κλικ.
  - **Ταξινόμηση:** Ο πίνακας πληρωμών ταξινομείται αυτόματα ανά Κτήριο και έπειτα ανά Διαμέρισμα.
- **Ενοικιαστές (`tenants.js`):** Στήλη «Κωδικός Πληρωμής» με badge και κουμπί αντιγραφής.
- **PDF Ειδοποιήσεις & Σχεδιαστής (`management.py`, `pdf_generator.py`, `templates_editor.js`):** Αυτόματη εκτύπωση των κωδικών `KOIN-...` και `RENT-...` στο κάτω μέρος της ειδοποίησης κοινοχρήστων (`{{notice_ref_block}}`).
- **Excel Backup / Import (`export.py`, `importer.py`):** Πλήρης διατήρηση των `rent_reference_code`, `notice_reference_code` και `source` σε εξαγωγή και επανεισαγωγή `.xlsx`.

---

## 6.6 Μετάβαση σε Περιβάλλον Παραγωγής (Production)

1. **Απενεργοποίηση Dev Mock:** Στο `.env` του server παραγωγής ορίστε `ENABLE_MOCK_BANKING=false`. Το backend δεν φορτώνει καθόλου το `open_banking_mock.py` και το frontend δεν κάνει ποτέ import το `banking_mock.js`.
2. **Ρύθμιση Enable Banking (PSD2):**
   - Δημιουργία RSA key pair (`openssl genrsa -out enable_banking_private.pem 2048` & εξαγωγή public key).
   - Καταχώρηση εφαρμογής στο Enable Banking Control Panel με HTTPS Redirect URI (`https://<domain>/api/banking/callback`).
   - Ορισμός μεταβλητών `.env`: `ENABLE_BANKING_APP_ID`, `ENABLE_BANKING_PRIVATE_KEY_PATH`, `ENABLE_BANKING_REDIRECT_URI`.

---

## 6.7 Οδηγός Χρήσης για τον Διαχειριστή (User Guide)

### 6.7.1 Τι δίνετε στους ενοικιαστές
1. **Πάγιος Κωδικός Ενοικίου (`RENT-...`):**
   - Βρίσκεται στη σελίδα **Ενοικιαστές** (στήλη *«Κωδικός Πληρωμής»*) και στις **Helper στήλες** των Πληρωμών.
   - Τον δίνετε μία φορά στον ενοικιαστή (π.χ. στην υπογραφή του μισθωτηρίου) ώστε να τον βάζει πάγια στην αιτιολογία κατάθεσης του ενοικίου.
2. **Μηνιαίος Κωδικός Κοινοχρήστων (`KOIN-...`):**
   - Παράγεται και τυπώνεται **αυτόματα** στο κάτω μέρος κάθε **Ειδοποίησης Κοινοχρήστων (PDF)** μαζί με υπενθύμιση του κωδικού ενοικίου.
   - Ο ενοικιαστής βλέπει τον κωδικό πάνω στο ειδοποιητήριο και τον γράφει στην αιτιολογία του web banking.

### 6.7.2 Καθημερινός έλεγχος & επιβεβαίωση πληρωμών
1. Μεταβείτε στις **Πληρωμές & Αποδείξεις** -> καρτέλα **Τραπεζική Σύνδεση & Κινήσεις**.
2. Πατήστε **Συγχρονισμός Κινήσεων** για να αντληθούν τα νέα εισερχόμενα εμβάσματα της τράπεζας.
3. Στην προβολή **Εκκρεμείς**:
   - **Πράσινο `100%`:** Το σύστημα αναγνώρισε τον κωδικό `RENT-...` ή `KOIN-...` και προεπέλεξε το σωστό διαμέρισμα και είδος πληρωμής. Πατάτε απλώς **Επιβεβαίωση Είσπραξης**.
   - **Κίτρινο `85%` / `65%`:** Ο ενοικιαστής ξέχασε τον κωδικό, αλλά το σύστημα τον αναγνώρισε από το επώνυμο και το ποσό. Ελέγχετε αν πρόκειται για Ενοίκιο ή Κοινόχρηστα και πατάτε **Επιβεβαίωση Είσπραξης**.
   - **Κόκκινο `0%`:** Άσχετο έμβασμα (π.χ. επιστροφή φόρου ή δική σας μεταφορά). Πατάτε **Αγνόηση** ώστε να φύγει από τις εκκρεμείς.
4. **Διόρθωση λάθους:**
   - Αν αγνοήσατε κατά λάθος μια κίνηση: πατάτε **Αγνοημένες** -> **Επαναφορά**.
   - Αν επιβεβαιώσατε λάθος κίνηση: πατάτε **Επιβεβαιωμένες** -> **Ανάκληση** (αφαιρεί αυτόματα την εγγραφή από τις πληρωμές, αρκεί να μην έχετε εκδώσει ακόμη Απόδειξη).
5. **Ανανέωση Συγκατάθεσης (κάθε 90 ημέρες):**
   - Βάσει ευρωπαϊκής οδηγίας PSD2, η πρόσβαση στον τραπεζικό λογαριασμό λήγει κάθε **90 ημέρες**. Όταν πλησιάζει η ημερομηνία λήξης που αναγράφεται στην πράσινη μπάρα κατάστασης, πατάτε **Σύνδεση Τράπεζας (PSD2)** για ανανέωση.

---

## 6.8 Οδηγός Εγκατάστασης σε Server Παραγωγής (Production)

Για να συνδέσετε πραγματικούς ελληνικούς τραπεζικούς λογαριασμούς (Εθνική, Πειραιώς, Alpha Bank, Eurobank), απαιτείται δημόσιο **HTTPS domain** (το Enable Banking δεν επιτρέπει `http://` redirects σε production).

### Βήμα 1: Δημιουργία ζεύγους κλειδιών RSA (2048-bit)
Στον server σας (ή τοπικά πριν το upload), εκτελέστε:
```bash
openssl genrsa -out enable_banking_private.pem 2048
openssl rsa -in enable_banking_private.pem -pubout -out enable_banking_public.pem
chmod 600 enable_banking_private.pem
```
> **Ασφάλεια:** Μην ανεβάσετε ποτέ το `enable_banking_private.pem` σε δημόσιο Git repository (προσθέστε `*.pem` και `.env` στο `.gitignore`).

### Βήμα 2: Ρύθμιση Εφαρμογής στο Enable Banking Control Panel
1. Συνδεθείτε στο **Enable Banking Control Panel** (`enablebanking.com`) και δημιουργήστε νέα εφαρμογή (**Production**).
2. Ανεβάστε το δημόσιο κλειδί **`enable_banking_public.pem`**.
3. Ορίστε ως **Redirect URI**:
   ```text
   https://yourdomain.gr
   ```
4. Αντιγράψτε το **Application ID** (UUID) που θα σας δοθεί.

### Βήμα 3: Ρύθμιση `.env` στον Server Παραγωγής
Δημιουργήστε ή ενημερώστε το αρχείο `.env` στον ριζικό φάκελο της εφαρμογής:
```env
ENABLE_MOCK_BANKING=false
ENABLE_BANKING_APP_ID=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
ENABLE_BANKING_PRIVATE_KEY_PATH=/opt/koinohrista/enable_banking_private.pem
ENABLE_BANKING_REDIRECT_URI=https://yourdomain.gr
```

### Βήμα 4: Reverse Proxy με HTTPS (Caddy ή Nginx)

#### Επιλογή Α: Caddy (Αυτόματο Let's Encrypt SSL σε 5 γραμμές)
Στο `/etc/caddy/Caddyfile`:
```caddyfile
koinohrista.yourdomain.gr {
    reverse_proxy 127.0.0.1:8000
}
```

#### Επιλογή Β: Nginx + Certbot
Στο `/etc/nginx/sites-available/koinohrista`:
```nginx
server {
    server_name koinohrista.yourdomain.gr;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }
}
```
Ενεργοποίηση SSL: `sudo certbot --nginx -d koinohrista.yourdomain.gr`

### Βήμα 5: Εκκίνηση Υπηρεσίας (Systemd)
Εκτελέστε τον Uvicorn πίσω από τον proxy (χωρίς `--reload` σε production):
```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 2
```