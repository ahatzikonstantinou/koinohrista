# FINAL_SYSTEM_ARCHITECTURE.md — Πλήρης Αποσυνδεδεμένη Αρχιτεκτονική (DB-Agnostic, Auth-Decoupled, UI-Independent) - v2
**Έργο:** Multi-Tenant, Cross-Border, Modular & Adaptive Property / Building Management Web App (`koinohrista` Evolution)  
**Tech Stack (Αυστηρά FOSS / Χωρίς Node.js/SPA Frameworks):**  
- **Backend Framework:** Python 3.11+, FastAPI (`def` endpoints), Pydantic v2, Jinja2, WeasyPrint  
- **Database Abstraction (ORM / Repository Layer):** SQLAlchemy 2.0 Core & ORM + Alembic (100% DB-Agnostic: SQLite 3 WAL σε Dev/RPi4, PostgreSQL/MySQL/MariaDB σε Cloud χωρίς αλλαγή κώδικα)  
- **Auth & Identity Provider (Pluggable IAM):** Αποσυνδεδεμένο `AuthProvider` interface (Local Built-in Auth/Passkeys/2FA ή εξωτερικό FOSS IAM όπως Keycloak / Authentik / Ory Kratos)  
- **Frontend:** Vanilla HTML5, CSS3 (Design Tokens, `rem` fluid typography, RTL-ready), Vanilla JavaScript (ES6+ Modules, Zero Build Step)  

---

## 1. FastAPI & Στρατηγική Αποσύνδεσης (Decoupling)

### Γιατί ΜΕΝΟΥΜΕ σε FastAPI + SQLAlchemy (και ΟΧΙ μετάβαση σε Django ή σε άλλο framework):
* **Απολύτως Καθαρή Σχεδίαση (Zero Technical Debt / Clean-Slate v2):** Δεν διατηρείται καμία συμβατότητα προς τα πίσω (zero backward compatibility) με v1 κώδικα, βάση, tests ή παλιά σχεδίαση. Η επιλογή FastAPI + SQLAlchemy 2.0 γίνεται συνειδητά για καθαρή, αποσυνδεδεμένη Hexagonal αρχιτεκτονική από λευκό χαρτί.
* **Συντήρηση & Ελαφρότητα (Raspberry Pi 4 / Local Deploy):** Το Django είναι "βαρύ" monolith που επιβάλλει το δικό του τρόπο σκέψης (Django ORM, Django Admin, Django Templates, συχνές major αναβαθμίσεις που σπάνε τρίτα πακέτα). Το FastAPI + SQLAlchemy είναι αρθρωτό, ελαφρύ, αστραπιαίο σε ARM/Raspberry Pi 4 και έχει ελάχιστα dependencies.
* **Το μόνο που έλειπε από το FastAPI ήταν το έτοιμο Auth/Users/Roles της Django** — το οποίο λύνουμε καθαρά με το **Pluggable Identity & RBAC Layer (Ενότητα 3)**, ώστε η διαχείριση χρηστών/ρόλων να είναι εντελώς ανεξάρτητη από τον επιχειρησιακό πυρήνα!

### Οι 3 Άξονες Πλήρους Ανεξαρτησίας (Hexagonal / Ports & Adapters Architecture)
1. **Database Independence (ORM + Repository Pattern):** Ο επιχειρησιακός πυρήνας (`app/engines/`) δεν γράφει *ποτέ* raw SQL και δεν γνωρίζει αν από κάτω τρέχει SQLite, PostgreSQL ή MariaDB. Η αλλαγή βάσης γίνεται **μόνο με αλλαγή του `DATABASE_URL`** στο `.env`.
2. **Auth & RBAC Independence (Pluggable `IdentityProvider` & `PolicyEngine`):** Η αυθεντικοποίηση (Login, Passkeys, 2FA, Magic Links) και η διαχείριση χρηστών/ρόλων ζουν σε ξεχωριστό υποσύστημα (`app/iam/`). Οι μηχανές της εφαρμογής δέχονται μόνο ένα τυποποιημένο `ActorContext` (ποιος είναι ο χρήστης και ποια scopes έχει), χωρίς να νοιάζονται πώς έγινε το login.
3. **UI Independence (`UI Presenter / ViewModel Layer`):** Το frontend είναι 100% αποκομμένο από τη βάση και τη λογική. Επικοινωνεί μόνο μέσω σταθερών JSON contracts που παράγει το `app/presenters/`, επιτρέποντας ολικό επανασχεδιασμό UI (ή ακόμα και native mobile app στο μέλλον) χωρίς καμία αλλαγή στον πυρήνα.

```text
┌───────────────────────────────────────────────────────────────────────────────────┐
│               1. PRESENTATION LAYER (100% Ανεξάρτητο UI - Vanilla JS)             │
│   Adaptive Cards / Desktop Data Grid / Magic Link Portal / Accessibility (`rem`)  │
└─────────────────────────────────────────┬─────────────────────────────────────────┘
                                          │ JSON ViewModels (Zero Dead UI)
                                          ▼
┌───────────────────────────────────────────────────────────────────────────────────┐
│                  2. UI PRESENTER & API GATEWAY (app/presenters/ & routers/)       │
└───────────────────┬─────────────────────────────────────────┬─────────────────────┘
                    │ (Ελέγχει Ταυτότητα & Silos)             │ (Εκτελεί Λογική)
                    ▼                                         ▼
┌───────────────────────────────────────┐   ┌───────────────────────────────────────┐
│  3. DECOUPLED IAM & RBAC (app/iam/)   │   │  4. PURE DOMAIN ENGINES (app/engines/)│
│  • Pluggable AuthProvider:            │   │  • Split_Ledger / Allocation          │
│    - LocalSQLAuth (Built-in FOSS)     │   │  • Billing_Cycle (Actual vs Advance)  │
│    - OIDCExternalAuth (Keycloak/      │   │  • Inventory_Settlement (Oil/Fuel)    │
│      Authentik — Zero core changes)   │   │  • Handover / Escrow / Thresholds     │
│  • Silo Policy Engine (RBAC)          │   │  • Country_Packs (GR, ES, IT, DE, UK) │
└───────────────────┬───────────────────┘   └───────────────────┬───────────────────┘
                    │                                         │
                    └────────────────────┬────────────────────┘
                                         ▼ (Mέσω Interfaces / Repositories)
┌───────────────────────────────────────────────────────────────────────────────────┐
│            5. DB-AGNOSTIC ORM & REPOSITORY LAYER (SQLAlchemy 2.0 + Alembic)       │
│   • Αυστηρά ANSI SQL / SQLAlchemy ORM types (Καμία χρήση SQLite-specific SQL)    │
│   • Αλλαγή βάσης ΜΟΝΟ μέσω DATABASE_URL (sqlite:///... <-> postgresql://...)      │
└───────────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Επίπεδο 5: DB-Agnostic ORM & Repository Layer (Αλλαγή Βάσης Χωρίς Αλλαγή Κώδικα)

Για να μπορεί η εφαρμογή να μεταβεί από **SQLite** (τοπικά / Raspberry Pi 4) σε **PostgreSQL** ή **MariaDB/MySQL** (cloud / multi-tenant scaling) **χωρίς να αλλάξει ούτε μία γραμμή επιχειρησιακού κώδικα**, επιβάλλονται οι εξής 5 αυστηροί κανόνες στον AI Agent:

### 2.1 Κανόνες Απόλυτης Ανεξαρτησίας Βάσης (Strict DB-Agnostic Rules)
1. **Απαγόρευση Raw SQL & DB-Specific Dialects:**
   * Απαγορεύονται ρητά εντολές όπως `sqlite3.connect()`, `PRAGMA` μέσα στον κώδικα λογικής, `strftime()`, `INSERT OR IGNORE`, `AUTOINCREMENT` ή PostgreSQL-only `JSONB`/`ARRAY`.
   * Όλες οι προσβάσεις στη βάση γίνονται **αποκλειστικά μέσω SQLAlchemy 2.0 ORM** (`select()`, `insert()`, `update()`, `delete()`).
2. **DB-Agnostic Τύποι Δεδομένων (`app/db/types.py`):**
   * **Primary Keys:** Χρήση `Integer` (SQLAlchemy `Identity()` / standard `primary_key=True`, που μεταφράζεται αυτόματα σε `INTEGER PRIMARY KEY` στην SQLite, `SERIAL/IDENTITY` στην PostgreSQL και `AUTO_INCREMENT` στην MySQL) + `String(36)` για `public_uuid` (UUIDv4).
   * **Χρηματικά Ποσά & Ποσοστά:** Χρήση `Numeric(precision=14, scale=4)` (αντιστοιχίζεται αυτόματα σε Python `Decimal` από τη SQLAlchemy χωρίς απώλεια ακρίβειας float).
   * **Ημερομηνίες & Ώρες:** Χρήση `DateTime(timezone=True)` (πάντα UTC) και `Date`.
   * **Δομημένα Δεδομένα (JSON):** Χρήση του γενικού `sqlalchemy.JSON` (όχι `postgresql.JSONB`), το οποίο η SQLAlchemy χειρίζεται αυτόματα σε SQLite, PostgreSQL και MySQL.
3. **Engine-Specific Tuning ΜΟΝΟ στο Boot (`app/database.py`):**
   * Το `app/database.py` διαβάζει το `DATABASE_URL` από το περιβάλλον (`env`). Μόνο αν `engine.dialect.name == "sqlite"`, ενεργοποιεί μέσω SQLAlchemy event listener τα `PRAGMA journal_mode=WAL;` και `PRAGMA foreign_keys=ON;`. Για PostgreSQL/MySQL χρησιμοποιεί connection pooling (`pool_size`, `max_overflow`).
4. **Repository Pattern (`app/repositories/`):**
   * Οι μηχανές (`app/engines/`) **δεν καλούν απευθείας `db.query(...)`**. Καλούν μεθόδους από Repositories (π.χ. `LedgerRepository.get_unpaid_charges(unit_uuid)`), τα οποία επιστρέφουν καθαρά Domain Objects / Pydantic DTOs.
5. **Database Migrations με Alembic (`alembic/`):**
   * Όλες οι αλλαγές σχημάτων γίνονται μέσω **Alembic** (`render_as_batch=True` για πλήρη συμβατότητα και με SQLite και με PostgreSQL), καταργώντας τα χειροκίνητα `ALTER TABLE` scripts.

---

## 3. Επίπεδο 3: Αποσυνδεδεμένο Σύστημα Χρηστών, Ρόλων & Ταυτότητας (`app/iam/`)

Για να είναι η διαχείριση χρηστών, ρόλων και δικαιωμάτων **100% ανεξάρτητη από τον πυρήνα της εφαρμογής** (και να μπορείς όποτε θελήσεις να συνδέσεις έναν εξωτερικό FOSS Identity Provider όπως **Keycloak** ή **Authentik**, ή να χρησιμοποιείς τον ενσωματωμένο ελαφρύ μηχανισμό), το σύστημα χωρίζεται σε δύο διεπαφές (Interfaces):

### 3.1 Pluggable Authentication (`AuthProvider` Interface)
Ο πυρήνας της εφαρμογής **δεν γνωρίζει** πώς πιστοποιήθηκε ο χρήστης (κωδικός, Passkey, 2FA, Magic Link ή εξωτερικό OIDC/Keycloak). Δέχεται μόνο ένα `ActorContext`:

```python
# app/iam/interfaces.py
class ActorContext(BaseModel):
    user_uuid: str
    organization_uuid: str
    active_role: str               # 'building_admin', 'unit_owner', 'tenant', 'co_host', etc.
    user_locale_pack: dict         # Γλώσσα, νόμισμα αναφοράς, φορολογική κατοικία, messaging
    is_magic_link: bool = False
    magic_link_scope: dict | None = None
```

* **Υλοποίηση Α (Default — `LocalBuiltInAuthProvider`):** Ελαφρύ, αυτόνομο module (Argon2id hashing, TOTP 2FA, WebAuthn Passkeys, 256-bit Magic Links, Ψηφιακός Κληρονόμος / Emergency Delegate) αποθηκευμένο σε δικό του schema/πίνακες (`iam_*`).
* **Υλοποίηση Β (Optional External — `OIDCAuthProvider`):** Αν στο μέλλον συνδέσεις Keycloak, Authentik ή Ory Kratos, αλλάζεις απλώς `AUTH_PROVIDER=oidc` στο `.env` — ο πυρήνας της εφαρμογής (`app/engines/`) δεν αλλάζει ούτε κατά ένα χαρακτήρα!

### 3.2 Ανεξάρτητος Έλεγχος Δικαιωμάτων & Data Silos (`SiloPolicyEngine`)
Τα δικαιώματα ελέγχονται **κεντρικά** μέσω FastAPI Dependencies (`Depends(require_silo_access(...))`) πριν καν κληθεί η επιχειρησιακή λογική:
* **3 Αυστηρά Σιλό:**
  1. `BUILDING_SILO`: Κοινόχρηστα, αποθεματικό, πετρέλαιο, παράδοση-παραλαβή διαχείρισης.
  2. `OWNERSHIP_SILO`: Ενοίκια, μισθωτήρια συμβόλαια, εγγυήσεις, ιδιωτικές επισκευές, Ε2/φορολογικά.
  3. `TENANCY_SILO`: Υπόλοιπα ενοικίου & κοινοχρήστων ενοίκου.
* **Κανόνας Διαχωρισμού:**
  * `Building_Admin` -> Πρόσβαση **μόνο** στο `BUILDING_SILO`. Οποιοδήποτε αίτημα στο `OWNERSHIP_SILO` (ενοίκια) επιστρέφει `404 Not Found` (Zero Enumeration). Λαμβάνει μόνο Silo-safe projection σε `ownership_transfers` (νέο όνομα/ποσοστό/ημερομηνία ισχύος, χωρίς συμβολαιογραφικά/φορολογικά δεδομένα).
  * `Unit_Owner` -> Πλήρης πρόσβαση στο `OWNERSHIP_SILO` του διαμερίσματός του + **`Read-Only` πρόσβαση** στο `BUILDING_SILO` και στην κατάσταση εξόφλησης κοινοχρήστων του ενοίκου του. Σε συνδυασμό επικαρπίας/ψιλής κυριότητας (`usufruct` vs `bare_ownership`), ο επικαρπωτής ασκεί τα ενεργά δικαιώματα είσπραξης/εκπροσώπησης, ενώ ο ψιλός κύριος έχει ιστορική/μεταβιβαστική προβολή.
  * `Property_Manager` (Unit-Scoped Delegation) -> Εξουσιοδοτημένος από `Unit_Owner` μέσω `iam_user_roles` (`scope_type='unit'`, `granted_by_user_id`) για διαχείριση `OWNERSHIP_SILO` συγκεκριμένου διαμερίσματος· ανακαλείται **αυτόματα** κατά την ολοκλήρωση `ownership_transfers` του διαμερίσματος.
  * `Emergency_Delegate` (Break-Glass State Machine) -> Αποκτά πρόσβαση μόνο μετά από ελεγχόμενη ενεργοποίηση (`iam_emergency_delegations`: `inactive -> pending_grace -> active`) λόγω παρατεταμένης αδράνειας (`emergency_inactivity_days`) ή επαληθευμένου αιτήματος, με υποχρεωτική ειδοποίηση κατόχου, περίοδο χάριτος (grace period) και πλήρες `iam_audit_logs`.
  * `Insurance Silos (3-Silo Explicit FKs)` -> Οι ασφαλιστικές καλύψεις (`insurance_policies`) απομονώνονται αυστηρά ανά σιλό: `building_id` (`BUILDING_SILO`), `apartment_id` (`OWNERSHIP_SILO`), `lease_id` (`TENANCY_SILO`), επιστρέφοντας `404 Not Found` σε διασταυρούμενη πρόσβαση.

---

## 4. Δομή Φακέλων Εφαρμογής (Clean Decoupled Structure)

```text
koinohrista/
├── AGENTS.md / ARCHITECTURE.md / PROGRESS.md
├── alembic/                               # DB-Agnostic Migrations (SQLite & PostgreSQL compatible)
├── docs/
│   ├── PRD_v3.md                          # Τελικές λειτουργικές προδιαγραφές
│   ├── V2_TRANSITION_ROADMAP.md           # Οδηγός μετάβασης 2 Κυμάτων
│   └── FINAL_SYSTEM_ARCHITECTURE.md       # Αυτό το έγγραφο
├── app/
│   ├── main.py                            # FastAPI app, CSP Security Headers, Rate Limiter
│   ├── database.py                        # DB-Agnostic SQLAlchemy Engine & Session Factory (DATABASE_URL)
│   ├── db/
│   │   ├── types.py                       # Cross-DB custom types (UTCDateTime, MoneyDecimal, UUIDString)
│   │   └── models/                        # SQLAlchemy 2.0 Declarative Models (iam_*, core_*, audit_*)
│   ├── repositories/                      # Data Access Layer (Απομονώνει τα queries από τις μηχανές)
│   │   ├── base.py                        # Generic CRUD Repository
│   │   ├── ledger_repo.py                 # Queries χρεώσεων, πληρωμών, allocations, multi-currency
│   │   ├── building_repo.py               # Queries κτηρίων, διαμερισμάτων, χιλιοστών, πετρελαίου
│   │   └── iam_repo.py                    # Queries χρηστών, ρόλων, magic links, audit logs
│   ├── iam/                               # Ανεξάρτητο Υποσύστημα Χρηστών, Ρόλων & Ασφάλειας
│   │   ├── interfaces.py                  # ActorContext & BaseAuthProvider contract
│   │   ├── local_provider.py              # Built-in FOSS Auth (Argon2, 2FA, Magic Links, Heir Delegate)
│   │   ├── oidc_provider.py               # External IAM adapter (Keycloak / Authentik)
│   │   ├── policy_engine.py               # SiloGuard (Building vs Ownership vs Tenancy RBAC)
│   │   └── crypto.py                      # AES-256 (Fernet) για IBAN/ΑΦΜ + HMAC IBAN Lock
│   ├── countries/                         # Declarative Country Packs (JSON configs — zero Python logic)
│   │   ├── registry.py                    # Cascade Merger (Property_Country -> Building -> Unit + User_Locale)
│   │   ├── gr.json / es.json / it.json / de.json / uk.json / us.json
│   ├── engines/                           # 100% Pure Python Business Engines (Zero SQL, Zero HTTP, Zero UI)
│   │   ├── split_ledger_engine.py         # Χρεώσεις (Περίοδος Κοινοχρήστων vs Ειδικές `specific_bill`), Πληρωμές, Co-tenants, Co-owners (owner-charged splits & FX), Benefits, Withholding Tax
│   │   ├── allocation_engine.py           # Κοινόχρηστα (per_mill, per_occupant, per_sqm, per_sqft, equal, 30/70) & παροχές με μετρητές (`allocate_metered_utility` + αντικατάσταση μετρητή)
│   │   ├── billing_cycle_engine.py        # monthly_actual (GR/ES/IT) vs annual_budget_advance (DE/FR/US)
│   │   ├── escrow_deposit_engine.py       # Εγγυήσεις (DPS/TDS, τόκοι Mietkaution) & Αποθεματικό
│   │   ├── inventory_settlement_engine.py # Πετρέλαιο (FIFO/Avg, cm->L, ανεξάρτητο Move-Out & Move-In)
│   │   ├── handover_engine.py             # Πρωτόκολλο Παράδοσης-Παραλαβής Διαχείρισης, Διαμερίσματος & Ownership Transfers
│   │   ├── threshold_cap_engine.py        # Airbnb Night Caps (90/120d) & Πλαφόν μικροεπισκευών
│   │   └── compliance_scheduler_engine.py # Πιστοποιητικά (CP12, ΠΕΑ), Λήξεις Ασφαλιστηρίων, GDPR auto-purge, Emergency Delegate Break-Glass
│   ├── plugins/                           # Extensible Plugin Registries
│   │   ├── tax_exporters/                 # BaseTaxExporter -> gr_e2.py, es_irpf.py, it_sdi.py, uk_mtd.py
│   │   ├── payment_links/                 # BasePaymentProvider -> sepa_open_banking.py, gr_iris.py, copy_helper.py
│   │   ├── notifications/                 # BaseNotifier -> web_share.py, telegram.py, email_smtp.py
│   │   ├── bill_connectors/               # BaseUtilityPortalConnector -> gr_dei_common.py, gr_eydap_common.py, email_imap.py (pluggable ανά χώρα/πάροχο)
│   │   └── ocr/                           # BaseOcrProvider -> gemini_httpx.py (2.5 Flash-Lite), local_fallback.py, deterministic_pdf.py & ISO 11649 RF validator
│   ├── presenters/                        # UI-Presenter / ViewModel Layer (100% Ανεξάρτητο UI)
│   │   ├── context.py                     # Resolves UI Context (Role, Device, Density, PropertyPack, UserLocale)
│   │   ├── dashboard_presenter.py         # Action-oriented ViewModels (Zero Dead UI)
│   │   ├── units_presenter.py             # Comfortable Cards vs Compact Data Grid + Side Drawer
│   │   └── magic_portal_presenter.py      # Tenant/Cleaner/Accountant/Broker ViewModels + Trust Banner
│   ├── routers/                           # Thin FastAPI REST Endpoints (Auth -> Engine -> Presenter)
│   └── frontend/                          # Pure Vanilla HTML5 / CSS3 / ES6+ Modules (Local assets only)
```

---

## 5. Διπλή Παραμετροποίηση & Επαναχρησιμοποίηση Modules (GR vs ES vs IT vs DE)

Το ίδιο σύνολο μηχανών (`app/engines/`) εξυπηρετεί οποιαδήποτε χώρα μέσω του συνδυασμού **Property Country Context** (κανόνες ακινήτου) και **User Locale Context** (προτιμήσεις προσώπου):

| Παράμετρος | Ελλάδα (`gr.json`) | Ισπανία (`es.json`) | Ιταλία (`it.json`) | Γερμανία (`de.json`) | Κοινή Μηχανή που Εκτελείται |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Κατανομή Κοινοχρήστων** | `per_mill` (Χιλιοστά Γενικά, Θέρμανσης, Ανελκυστήρα) | `per_mill` (*Cuota de participación* βάση 100%) | `per_mill` (*Millesimi*) + `per_occupant` (Νερό/άτομο) | `per_sqm` (Εμβαδόν) + `per_occupant` + `submeter` | `allocation_engine.py` |
| **Κύκλος Χρέωσης** | `monthly_actual` (Μηνιαίος απολογισμός) | `monthly_actual` ή `annual_budget_advance` | `annual_budget_advance` (*Preventivo* + *Consuntivo*) | `annual_budget_advance` (*Hausgeld* + *Jahresabrechnung*) | `billing_cycle_engine.py` |
| **Καύσιμα / Πετρέλαιο** | `heating_oil_tank: true` (Ανεξάρτητο Move-out / Move-in) | `heating_oil_tank: false` (Εξαφανίζεται από το UI) | `heating_oil_tank: false` (ή ενεργοποίηση ανά κτήριο) | `heating_oil_tank: false` | `inventory_settlement_engine.py` |
| **Φόροι & Παρακρατήσεις** | Ψηφιακό τέλος 3,6% (επαγγ.), Ε2 / myDATA, ΑΜΑ | Παρακράτηση IRPF 19% (εταιρικοί μισθωτές), VUT | *Cedolare Secca* (10%/21%), SDI, CIN | *Mietkaution* (έντοκη εγγύηση), *Kleinreparatur* πλαφόν | `split_ledger_engine.py` & `escrow_deposit_engine.py` |
| **Επικοινωνία & Πληρωμή** | `User_Locale`: Ελληνικά, Viber/SMS, IRIS / Copy-Helper | `User_Locale`: Ισπανικά, WhatsApp, SEPA / Bizum | `User_Locale`: Ιταλικά, WhatsApp, SEPA / PagoPA | `User_Locale`: Γερμανικά, WhatsApp/Email, SEPA Direct | `magic_portal_presenter.py` & `plugins/` |

---

## 6. DB-Agnostic ORM Μοντέλο (SQLAlchemy 2.0 — Κύριοι Νέοι Πίνακες)

Όλοι οι πίνακες ορίζονται σε **καθαρή SQLAlchemy 2.0 ORM** χωρίς κανένα ιδίωμα συγκεκριμένης βάσης:

* **IAM Schema (`iam_*` — Ανεξάρτητο υποσύστημα χρηστών & ρόλων):**
  * `iam_organizations`: `id`, `public_uuid`, `name`, `subscription_tier`
  * `iam_users`: `id`, `public_uuid`, `email`, `phone_e164`, `password_hash`, `totp_secret_enc`, `webauthn_json`, `locale_country_code`, `ui_language`, `reporting_currency`, `tax_residence_country`, `preferred_messaging`, `font_scale_pct` (`100|120|140`), `theme_mode` (`light|dark|high_contrast`), `ui_preferences_json`, `emergency_delegate_email`, `emergency_inactivity_days`, `last_active_at`
  * `iam_user_roles`: `id`, `organization_id`, `user_id`, `scope_type` (`organization|building|unit|lease`), `scope_id`, `role` (`building_admin|unit_owner|co_owner|property_manager|tenant|field_staff|accountant|agent`), `is_read_only`, `granted_by_user_id`, `expires_at`, `revoked_at`, `revocation_reason`
  * `iam_emergency_delegations`: `id`, `public_uuid`, `organization_id`, `grantor_user_id`, `delegate_email`, `delegate_user_id` (nullable), `scope_type`, `scope_id`, `status` (`inactive|pending_grace|active|revoked|expired`), `inactivity_threshold_days`, `triggered_at`, `grace_ends_at`, `activated_at`, `revoked_at`, `revocation_reason` (Break-Glass state machine)
  * `iam_magic_links`: `id`, `token_hash` (SHA-256), `organization_id`, `user_id`, `scope_type`, `scope_id`, `permissions_json`, `expires_at`, `revoked_at`
  * `iam_audit_logs`: `id`, `organization_id`, `actor_user_id`, `actor_magic_link_id`, `ip_address`, `action`, `entity_type`, `entity_uuid`, `old_value_json`, `new_value_json`, `created_at` (Append-only)
* **Core Domain Schema (Καθαρό Clean-Slate v2 SQLAlchemy 2.0 Schema μέσω Alembic — χωρίς legacy v1 πίνακες):**
  * `buildings`: `+public_uuid`, `+organization_id`, `+country_code`, `+base_currency`, `+billing_model`, `+module_overrides_json`, `+iban_encrypted`, `+iban_hmac`, `+beneficiary_name`
  * `apartments`: `+public_uuid`, `+unit_mode` (`long_term|short_term|hybrid`), `+occupant_count`, `+str_night_cap`, `+str_license_number`, `+ical_import_url`, `+property_identifiers_json` (country-agnostic μητρώα π.χ. ΚΑΕΚ/ΑΤΑΚ/Referencia Catastral), `+utility_meters_json` (παροχές/μετρητές ΔΕΗ, ΕΥΔΑΠ, Φ.Α., ίντερνετ)
  * `unit_owners`: `id`, `apartment_id`, `user_id`, `ownership_share_pct` (`Numeric(6,2)`), `ownership_type` (`full_ownership|bare_ownership|usufruct`), `valid_from` (`Date`), `valid_to` (`Date`, nullable), `acquisition_reason` (`initial|purchase|inheritance|gift_grant|other`), `deed_reference`, `payout_iban_encrypted` *(χρησιμοποιείται τόσο για διανομή εσόδων όσο και για αυτόματο επιμερισμό εισερχόμενων πληρωμών/χρεώσεων όταν `payer_responsibility='owner'` — ακόμα και χωρίς ενεργό `lease_id`· σε `usufruct` vs `bare_ownership`, ο επικαρπωτής φέρει τα δικαιώματα είσπραξης/εκπροσώπησης)*
  * `ownership_transfers`: `id`, `public_uuid`, `organization_id`, `apartment_id`, `transfer_type` (`sale|inheritance|donation|usufruct_grant|usufruct_termination`), `effective_date`, `deed_reference`, `from_owners_snapshot_json`, `to_owners_snapshot_json`, `auto_revoked_roles_count`, `silo_projection_summary`, `status` (`draft|completed|cancelled`), `created_by_user_id`, `created_at` *(με Silo-safe projection προς `BUILDING_SILO` και αυτόματη ανάκληση unit-scoped `property_manager` & magic links του απερχόμενου ιδιοκτήτη)*
  * `lease_payers`: `id`, `lease_id`, `user_id` (nullable για κρατικά επιδόματα), `payer_name`, `payer_role`, `charge_category`, `split_type`, `split_value` (`Numeric(14,4)`), `grace_days`, `preferred_currency`
  * `common_charge_statements` και `common_charge_assessments` — μία κατάσταση ανά κτήριο και περίοδο, μία οφειλή ανά διαμέρισμα και υπόχρεο. Η §9 ορίζει τους τρόπους είσπραξης, τις αυτοτελείς απαιτήσεις, τα υπόλοιπα και την απομόνωση δεδομένων.
  * `lease_deposit_accounts`: `id`, `lease_id`, `holder_type` (`landlord|escrow_bank|government_scheme`), `scheme_name`, `scheme_reference`, `principal_amount` (`Numeric(14,4)`), `accrued_interest` (`Numeric(14,4)`), `compliance_deadline`
  * `management_handovers`: `id`, `public_uuid`, `building_id`, `outgoing_user_id`, `incoming_user_id`, `handover_timestamp`, `cash_balance`, `bank_balance`, `reserve_fund_balance`, `unpaid_dues_snapshot_json`, `unpaid_bills_snapshot_json`, `fuel_liters_snapshot`, `fuel_value_snapshot`, `outgoing_signature_svg`, `incoming_signature_svg`, `pdf_archive_path`, `status`
  * `building_announcements`: `id`, `public_uuid`, `organization_id`, `building_id`, `title`, `body`, `category` (`maintenance|utility_shutoff|assembly|general`), `pinned_until` (`UTCDateTime`, nullable), `delivery_channels_json`, `created_by_user_id`, `created_at` *(αυστηρά στο `BUILDING_SILO` — Read-Only ορατότητα σε `Unit_Owner` και `Tenant` Magic Link/PWA + ιστορικό αποδεικτικού για Handover)*
  * `compliance_certificates`: `id`, `scope_type`, `scope_id`, `cert_type`, `issue_date`, `expiry_date`, `document_path`, `auto_purge_at`
  * `insurance_policies`: `id`, `public_uuid`, `organization_id`, `building_id` (nullable FK -> `BUILDING_SILO`), `apartment_id` (nullable FK -> `OWNERSHIP_SILO`), `lease_id` (nullable FK -> `TENANCY_SILO`), `insurer_name`, `policy_number`, `coverage_type` (`building_fire_quake|landlord_content|tenant_liability|other`), `start_date`, `expiry_date`, `premium_amount` (`Numeric(14,4)`), `currency`, `tax_incentive_eligible` (`Boolean`, country-agnostic), `document_path`, `status` *(αυστηρός 3-Silo διαχωρισμός μέσω explicit FKs — ακριβώς 1 scope FK ενεργό ανά συμβόλαιο)*
  * `insurance_claims`: `id`, `public_uuid`, `organization_id`, `policy_id` (FK), `incident_date`, `description`, `claimed_amount` (`Numeric(14,4)`), `approved_payout_amount` (`Numeric(14,4)`), `deductible_amount` (`Numeric(14,4)`), `accounting_treatment` (`e2_neutral_indemnity|expense_offset`), `dossier_zip_path`, `status` (`open|submitted|settled|closed`) *(Ε2-neutral λογιστικός συμψηφισμός αποζημίωσης + 1-Click PDF/ZIP dossier)*
  * `utility_supply_accounts` (Φάση 9): `id`, `public_uuid`, `organization_id`, `scope_type` (`building|apartment`), `scope_id`, `provider_code` (π.χ. `gr_dei_common`, `gr_eydap_common`, `email_imap`), `supply_category`, `identifier_config_enc` (παραμετρικά αναγνωριστικά π.χ. 12ψήφιος αρ. συμβολαίου ΔΕΗ, 7 πρώτα ψηφία Α.Μ. ΕΥΔΑΠ, ή tokens), `polling_enabled`, `polling_interval_hours` (24–72h με jitter), `last_checked_at`, `last_external_bill_id`, `last_status` (`ok|no_new_bill|blocked_captcha|parse_error|disabled`), `consecutive_failures` (auto-pause στα 5), `notify_target_role`, `notify_user_id`
  * `ocr_monthly_quotas` (Φάση 9): `id`, `organization_id`, `scope_type` (`building|apartment`), `scope_id`, `year`, `month`, `used_count`, `limit_count` (`25`/κτήριο, `15`/διαμέρισμα), `updated_at` (`UNIQUE(organization_id, scope_type, scope_id, year, month)`)
  * `bill_ingestion_jobs` (Φάση 9): `id`, `public_uuid`, `organization_id`, `scope_type`, `scope_id`, `source_type` (`camera_ocr|email_inbox|provider_api`), `file_sha256` (dedup), `staging_file_path` (TTL 24h), `parser_tier` (`deterministic|ai_ocr`), `extracted_payload_json`, `validation_warnings_json`, `status` (`pending_review|confirmed|discarded|failed`), `linked_expense_bill_id`, `created_by_user_id`, `created_at`, `expires_at`
  * `tenant_payments` & `shared_supply_bills`: `+currency_original`, `+amount_original`, `+exchange_rate_to_base`, `+withholding_tax_amount`, `+verification_status` (`verified|pending_review|rejected`), `+receipt_file_metadata_flag`· επιπλέον στα `shared_supply_bills` (`expense_bills`): `+common_charge_statement_id`, `+receipt_document_path` (upload απόδειξης/παραστατικού παρόχου μαζί με `provider_paid_date`), και (Φάση 9) `+contract_number`, `+payment_reference_code` (RF/SEPA/PagoPA), `+ingestion_source`, `+verification_status`· και στις πληρωμές: γενικευμένος υπόχρεος (`lease_payer_id` / `unit_owner_id`) & `common_charge_assessment_id`.

---

## 7. Ασφάλεια (AI-Threat Defense) & Εμπειρία Χρήστη (UI/UX & Native HTML5 Architecture)

### 7.1 Ασφάλεια & AI-Threat Defense (Zero-Trust Guardrails)
1. **Zero Enumeration & Tenant Isolation:** Όλα τα API routes δέχονται μόνο `public_uuid` (UUIDv4). Κάθε repository query φιλτράρει υποχρεωτικά βάσει `organization_id` και `SiloPolicyEngine`, επιστρέφοντας `404 Not Found` (όχι `403`) σε μη εξουσιοδοτημένα σιλό.
2. **Anti-Phishing & IBAN Integrity:** Κρυπτογράφηση IBAN (`Fernet` AES-256) + `HMAC-SHA256` lock + υποχρεωτικό 2FA για αλλαγή IBAN + **Trust Banner** (εξατομικευμένο ιστορικό πληρωμών ενοίκου στο Magic Link) + PWA (`manifest.json`) για αποθήκευση ως εικονίδιο στο κινητό.
3. **Unified Bill Ingestion, Pluggable Portal Connectors & Sandboxed AI OCR (Φάση 9):**
   - **Pluggable Portal/API/Email Connectors (`app/plugins/bill_connectors/`):** Περιοδικός έλεγχος (24–72h με jitter, ελαφρύ `httpx` — ποτέ headless browser στο RPi4) για πύλες δημόσιας προβολής χωρίς login (π.χ. `gr_dei_common` με 12ψήφιο Αρ. Συμβολαίου, `gr_eydap_common` με 7 πρώτα ψηφία Α.Μ.), διεθνή e-invoicing APIs και IMAP Email Forwarding. **Αυστηρή πολιτική anti-bot/CAPTCHA:** ποτέ παράκαμψη CAPTCHA/WAF — σε εντοπισμό block γίνεται `last_status='blocked_captcha'`, auto-pause μετά από 5 αποτυχίες, ειδοποίηση χρήστη και graceful fallback σε Email/Photo Upload.
   - **2-Tier Parsing (Deterministic-First → AI Fallback):** Tier 1 (δωρεάν, 0 quota) για δομημένα JSON/XML ή γνωστά text PDF formats· Tier 2 (`BaseOcrProvider` plugin: `GeminiOcrProvider` με Gemini 2.5 Flash-Lite & Structured Outputs via `httpx`, ή FOSS `LocalOcrProvider` / `DisabledOcrProvider` για 100% offline λειτουργία) για άγνωστα PDF και φωτογραφίες κινητού (client-side `<canvas>` resize `<=1200px`, JPEG 0.82).
   - **Validation, Quotas & Human-in-the-Loop:** Μαθηματική επαλήθευση κωδικού πληρωμής RF (**ISO 11649 / Mod 97** country-aware), έλεγχος `due_date >= issue_date`, SHA-256 deduplication, atomic μηνιαία quotas ανά οντότητα (`25`/κτήριο, `15`/διαμέρισμα — χρέωση μόνο σε επιτυχή AI κλήση), staging αρχείο TTL 24h που μεταφέρεται στο `ExpenseBill.receipt_document_path` κατά το confirm, υποστήριξη **1-to-N Split Τιμολογίου** (διαχωρισμός 1 παραστατικού σε πολλαπλά `ExpenseBill` εντός του ίδιου Silo, π.χ. κοινόχρηστοι χώροι + επιμέρους διαμερίσματα, με έλεγχο αθροίσματος και κοινό `receipt_document_path`), και υποχρεωτική κατάσταση `pending_review` με στοχευμένη ειδοποίηση στον αρμόδιο ρόλο του Silo (`Building_Admin` ή `Unit_Owner`/`Property_Manager`). Zero tool-calling & έλεγχος PDF/EXIF metadata (anti-prompt-injection / anti-deepfake).

---

### 7.2 UI Design System & Βασικές Σχεδιαστικές Αρχές (Για τον AI Coding Agent)
Το UI της εφαρμογής (`app/frontend/`) δεν πρέπει να μοιάζει με ψυχρό λογιστικό πρόγραμμα ή παλιό κρατικό σύστημα, αλλά ούτε και να κουράζει με περιττά εφέ. Ο AI Coding Agent **πρέπει να εφαρμόσει αυστηρά** τις παρακάτω 5 σχεδιαστικές αρχές:

#### 1. Modular Bento Grid Layout & Οπτική Ιεραρχία
* **Bento-Style Δομή (Comfortable Mode & Dashboards):** Οι πληροφορίες οργανώνονται σε ανεξάρτητες, αρθρωτές κάρτες (**Bento Boxes**) με γενναιόδωρο εσωτερικό χώρο (`padding: 1.25rem` έως `1.5rem`), στρογγυλεμένες γωνίες (`border-radius: 1rem` / `16px`), διακριτικό περίγραμμα (`1px solid var(--border-subtle)`) και απαλή σκίαση (όχι βαριές μαύρες σκιές).
* **1 Κάρτα = 1 Ξεκάθαρος Σκοπός:** Κάθε Bento κάρτα απαντά σε μία ερώτηση (π.χ. *«Τι εκκρεμεί σήμερα»*, *«Υπόλοιπο Ταμείου & Πετρελαίου»*, *«Κατάσταση Διαμ. Α2»*). Ποτέ πάνω από 3–4 βασικά στοιχεία ανά κάρτα.
* **Adaptive Density (Bento Cards vs Compact Data Grid):**
  * Για **1–4 διαμερίσματα** (ή από επιλογή χρήστη): Εμφάνιση σε **Bento Cards** (μεγάλες, ευανάγνωστες κάρτες).
  * Για **5–50+ διαμερίσματα** (πολυκατοικίες/Co-hosts): Εμφάνιση σε **Compact List / Desktop Data Grid** με μπάρα αναζήτησης/φίλτρων στην κορυφή (π.χ. *«Ληξιπρόθεσμα πρώτα»*) και **Side Drawer** (πλαϊνό συρτάρι λεπτομερειών χωρίς αλλαγή σελίδας).
  * Κουμπί εναλλαγής `[ ⊞ Κάρτες | ☰ Λίστα ]` με αυτόματη απομνημόνευση ανά οθόνη *και* ανά κτήριο (`preferences[user_id][screen][building_id]`).

#### 2. Ευχάριστη, Ξεκούραστη & Προσβάσιμη Χρωματική Παλέτα (`tokens.css`)
Απαγορεύεται το καθαρό εκτυφλωτικό λευκό (`#FFFFFF`) στο φόντο και το σκληρό μαύρο (`#000000`) στο κείμενο (εκτός από το ειδικό *High Contrast Mode*). Όλα τα χρώματα ορίζονται αποκλειστικά μέσω CSS Custom Properties (Design Tokens):
* **Light Mode (Default — Warm & Calm):**
  * *Καμβάς Φόντου (`--bg-canvas`):* Απαλό θερμό υπόλευκο / γκρι της πέτρας (`#F8FAFC` ή `#F6F7F9`) ώστε να ξεχωρίζουν καθαρά οι κάρτες.
  * *Επιφάνεια Καρτών (`--bg-surface`):* Καθαρό λευκό (`#FFFFFF`) με λεπτό περίγραμμα (`#E2E8F0`).
  * *Κύριο Κείμενο (`--text-primary`):* Βαθύ ανθρακί (`#1E293B`) για μέγιστη αναγνωσιμότητα χωρίς θάμβωση.
  * *Δευτερεύον Κείμενο (`--text-secondary`):* Ισορροπημένο γκρι (`#475569` — αυστηρά WCAG AA+ contrast ≥ 4.5:1).
* **Primary & Semantic Accent Colors (Ήρεμα & Κατανοητά):**
  * *Primary Action (`--color-primary`):* Βαθύ ήρεμο πετρόλ / indigo (`#0F766E` ή `#2563EB`) που εμπνέει εμπιστοσύνη και ηρεμία.
  * *Εξοφλημένο / OK (`--color-success`):* Απαλό σμαραγδί (`#15803D` κείμενο σε `#DCFCE7` pill badge).
  * *Εκκρεμεί / Προς Έλεγχο (`--color-warning`):* Ζεστό κεχριμπαρί (`#B45309` κείμενο σε `#FEF3C7` pill badge).
  * *Ληξιπρόθεσμο / Βλάβη (`--color-danger`):* Απαλό κοραλλί-κόκκινο (`#B91C1C` κείμενο σε `#FEE2E2` pill badge — ποτέ επιθετικό neon κόκκινο).
* **Dark Mode & High Contrast Mode:**
  * *Dark Mode:* Βαθύ slate (`#0F172A` φόντο, `#1E293B` κάρτες, `#F1F5F9` κείμενο) για άνετη βραδινή χρήση.
  * *High Contrast Mode (για ηλικιωμένους / μειωμένη όραση):* Καθαρό λευκό φόντο (`#FFFFFF`), κατάμαυρο κείμενο (`#000000`) και έντονα περιγράμματα `2px solid #000000` σε κάθε κάρτα, input και κουμπί.

#### 3. Γρήγορα Κουμπιά, Μηδενική Τριβή & Smart Defaults (1-Tap Actions)
* **Ελάχιστος Στόχος Αφής `48x48px` (`3rem`):** Κάθε κουμπί, toggle, checkbox και link πλοήγησης πρέπει να έχει ύψος τουλάχιστον `3rem` (`48px`) και απόσταση τουλάχιστον `0.5rem` (`8px`) από το διπλανό του, ώστε ηλικιωμένοι χρήστες ή χρήστες με το ένα χέρι εν κινήσει να μην πατούν ποτέ λάθος κουμπί.
* **Action-Oriented Κουμπιά με Ρήμα + Αντικείμενο:** Όχι ασαφή κουμπιά «Υποβολή» ή «OK». Χρήση ξεκάθαρων ετικέτών: `[+ Καταχώρηση Πληρωμής]`, `[📷 Φωτογραφία Απόδειξης]`, `[📋 Αντιγραφή IBAN]`, `[📤 Αποστολή στο Viber]`.
* **Smart Pre-filling (Προσυμπλήρωση):** Όταν ο χρήστης πατάει «Καταχώρηση Πληρωμής» πάνω στην κάρτα ενός ενοίκου, η φόρμα ανοίγει με προσυμπληρωμένο το ακριβές οφειλόμενο ποσό, τη σημερινή ημερομηνία και τον συνήθη τρόπο πληρωμής — ο χρήστης χρειάζεται **μόνο 1 πάτημα επιβεβαίωσης**.
* **Thumb-Friendly Mobile Navigation:** Στο κινητό, τα 3–4 βασικά tabs βρίσκονται στο κάτω μέρος της οθόνης (Bottom Nav Bar) μαζί με ένα κεντρικό ευδιάκριτο κουμπί **`+` (Quick Action)** για τις συχνότερες κινήσεις (Νέα Πληρωμή, Σκανάρισμα Απόδειξης, Αναφορά Βλάβης).
* **Smart Copy-Helpers στο Magic Link Ενοίκου:** Μεγάλα κουμπιά 1-πατήματος `[Αντιγραφή IBAN]`, `[Αντιγραφή Ποσού]`, `[Αντιγραφή Αιτιολογίας]` που αλλάζουν αμέσως σε πράσινο `✓ Αντιγράφηκε!` για 2 δευτερόλεπτα.

#### 4. Εύκολο, Καθαρό UI (Zero Dead UI & Progressive Disclosure)
* **Zero Dead UI:** Το `Presenter` φιλτράρει το ViewModel πριν φτάσει στο frontend. Αν ένα κτήριο δεν έχει δεξαμενή πετρελαίου ή ένα διαμέρισμα δεν έχει παρακράτηση φόρου, τα αντίστοιχα πεδία, καρτέλες και φίλτρα **δεν εμφανίζονται καθόλου** (ποτέ γκριζαρισμένα/disabled στοιχεία που μπερδεύουν).
* **Progressive Disclosure (Σταδιακή Αποκάλυψη):** Οι φόρμες δείχνουν αρχικά μόνο τα 3–4 απαραίτητα πεδία (π.χ. *Ποσό, Ημερομηνία, Διαμέρισμα*). Οι προχωρημένες επιλογές (π.χ. *Ισοτιμία Ξένου Νομίσματος, Παρακράτηση Φόρου, Σημειώσεις*) κρύβονται σε πτυσσόμενο `<details>` με τίτλο *«Περισσότερες επιλογές (Προαιρετικό)»*.
* **Ρευστή Τυπογραφία (`rem` Scaling):** Όλες οι διαστάσεις κειμένων, καρτών και αποστάσεων γράφονται αυστηρά σε `rem` (ποτέ σταθερά `px`). Ο διακόπτης μεγέθους γραμματοσειράς (`100%` | `120%` | `140%`) στην κορυφή προσαρμόζει αναλογικά όλο το UI χωρίς οριζόντιο scroll ή κομμένες λέξεις (`flex-wrap: wrap`).
* **RTL-Ready CSS Logical Properties:** Υποχρεωτική χρήση `margin-inline-start`, `padding-inline-end`, `inset-inline` αντί για `left`/`right`, ώστε η εφαρμογή να λειτουργεί αυτόματα και σε γλώσσες δεξιά-προς-αριστερά (`dir="rtl"`).

#### 5. Ευχάριστη Εμπειρία Χρήστη (Delightful UX & Psychological Safety)
* **Άμεση Οπτική Ανταπόκριση (Micro-interactions):** Κάθε ενέργεια δίνει καθαρό, διακριτικό feedback (π.χ. ομαλή μετάβαση κατάστασης σε `200ms`, πράσινο checkmark κατά την αποθήκευση, skeleton loaders αντί για παγωμένες οθόνες).
* **Δίχτυ Ασφαλείας Λαθών (8s Undo Toast & Idempotency):** Οι ηλικιωμένοι ή βιαστικοί χρήστες φοβούνται μην «χαλάσουν» κάτι. Κάθε καταχώρηση ή αλλαγή συνοδεύεται από μπάρα ειδοποίησης στο κάτω μέρος για 8 δευτερόλεπτα με μεγάλο κουμπί **`[Αναίρεση / Undo]`**, ενώ τα κουμπιά κλειδώνουν προσωρινά μετά το 1ο πάτημα (Idempotency) ώστε να μην γίνονται διπλοκαταχωρήσεις.
* **Ανθρώπινα, Κατανοητά Μηνύματα:** Καμία εμφάνιση τεχνικών κωδικών (π.χ. `Error 422` ή `NullPointer`). Τα μηνύματα μιλούν απλά και καθοδηγητικά (π.χ. *«Το άθροισμα των χιλιοστών είναι 980‰ αντί για 1000‰ — λείπουν 20‰»*).
* **Empty States με Καθοδήγηση:** Όταν μια λίστα είναι άδεια (π.χ. νέο κτήριο), εμφανίζεται φιλική κάρτα με 1 μεγάλο κουμπί δράσης (*«Δεν υπάρχουν ακόμα διαμερίσματα. Προσθέστε το 1ο διαμέρισμα σε 30 δευτερόλεπτα»*).

### 7.3 Native HTML5 First & Vanilla Architecture Rules (`app/frontend/`)
Για μέγιστη ταχύτητα σε κινητά και Raspberry Pi 4, μηδενικό κόστος συντήρησης (χωρίς `node_modules`, React, Vue ή βαριές βιβλιοθήκες UI) και κορυφαία εγγενή προσβασιμότητα (Screen Readers / πληκτρολόγιο), ο AI Coding Agent **πρέπει να αξιοποιεί στο έπακρο τα εγγενή στοιχεία (Native Elements) της HTML5 και τα Browser APIs**:

1. **Modals, Drawers & Confirmations με `<dialog>`:**
   * Χρήση του native `<dialog>` element (`dialog.showModal()`) για φόρμες γρήγορης καταχώρησης, παράθυρα επιβεβαίωσης και Side Drawers. Παρέχει αυτόματα focus-trap, κλείσιμο με το πλήκτρο `Esc`, `::backdrop` styling και πλήρη προσβασιμότητα χωρίς εξωτερικό JS.
2. **Πτυσσόμενα Τμήματα (Accordions) με `<details>` & `<summary>`:**
   * Χρήση native `<details>` / `<summary>` για τις προχωρημένες επιλογές φορμών (Progressive Disclosure), την ανάλυση δαπανών κοινοχρήστων ανά κατηγορία και τις συχνές ερωτήσεις ενοίκων — λειτουργεί ακαριαία με 0 γραμμές JavaScript.
3. **Tooltips & Quick Menus με Native `popover` API:**
   * Χρήση του standard HTML `popover="auto"` attribute για επεξηγήσεις όρων (π.χ. *«Τι είναι τα χιλιοστά θέρμανσης;»*) και μενού επιλογών κάρτας, με αυτόματο κλείσιμο όταν ο χρήστης πατήσει εκτός.
4. **Έξυπνα Φορμαρισμένα `<input>` για Mobile Πληκτρολόγια:**
   * `type="number" inputmode="decimal" step="0.01"` για χρηματικά ποσά και μετρήσεις πετρελαίου (ανοίγει αμέσως το αριθμητικό πληκτρολόγιο στο κινητό).
   * `type="tel" autocomplete="tel"` για τηλέφωνα ενοίκων/τεχνικών.
   * `type="date"` για ημερομηνίες (χρησιμοποιεί τον native επιλογέα ημερομηνίας του iOS/Android).
   * `<datalist>` για γρήγορη αυτόματη συμπλήρωση επαναλαμβανόμενων προμηθευτών (π.χ. ΔΕΗ, ΕΥΔΑΠ, Συνεργείο Καθαρισμού) χωρίς βαριά custom dropdowns.
   * Native HTML5 validation attributes (`required`, `min`, `max`, `pattern`) συνδυασμένα με φιλικά ελληνικά/τοπικά μηνύματα μέσω `setCustomValidity()`.
5. **Σημασιολογική Δομή (Semantic HTML5):**
   * Αυστηρή χρήση `<header>`, `<nav>`, `<main>`, `<section>`, `<article>` (για κάθε Bento κάρτα), `<table>` (με `<thead>`, `<tbody>`, `scope="col"` για το Compact Data Grid) και `<output>` (για live υπολογισμούς π.χ. μετατροπή cm δεξαμενής σε λίτρα και ευρώ σε πραγματικό χρόνο).
6. **Native Browser APIs (Zero Third-Party SDKs):**
   * **Web Share API (`navigator.share`):** Για αποστολή ειδοποιητηρίων/Magic Links απευθείας στο Viber, WhatsApp, Telegram ή Email από το κινητό του διαχειριστή με 1 πάτημα και μηδενικό κόστος API.
   * **Clipboard API (`navigator.clipboard.writeText`):** Για τα κουμπιά `[Αντιγραφή IBAN / Ποσού / Αιτιολογίας]`.
   * **Camera Capture (`<input type="file" accept="image/*;capture=camera">`):** Για άμεση φωτογράφιση αποδείξεων και βλαβών από το κινητό.
   * **HTML5 Canvas (`<canvas>`):** Αποκλειστικά για την ελαφριά ψηφιακή υπογραφή (touch signature pad) στα πρωτόκολλα παράδοσης-παραλαβής διαχείρισης και διαμερίσματος.
7. **Single Installation — Multi-Shell / Portal Architecture (Main App + Minimal Portals):**
   * **1 Backend Installation (1 FastAPI process, 1 βάση, 1 `tokens.css`, 1 `locales/`):** Δεν τρέχουν ξεχωριστά deployments/processes ανά ρόλο (ελαχιστοποίηση operational overhead σε RPi4, μηδενική πολυπλοκότητα CORS/cookies, κοινό Design System & i18n). Η απομόνωση δεδομένων επιβάλλεται ήδη στο API μέσω `SiloPolicyEngine` (404 Zero Enumeration).
   * **Main Workspace Shell (`/`):** Εξυπηρετεί τους ρόλους διαχείρισης (`Building_Admin`, `Unit_Owner`, `Co_Owner`, `Property_Manager` / Airbnb Co-host, `Accountant`). Ο server-side `Presenter` διαμορφώνει δυναμικά το navigation/widgets (Zero Dead UI) και ο browser φορτώνει lazy ES6+ modules (`import('./views/...')`) μόνο για τον ενεργό ρόλο.
   * **Minimal Portal Shells (`/portal/tenant`, `/portal/field`, `/portal/agent`):** Ξεχωριστά ελαφριά HTML entrypoints χωρίς admin sidebar/βαριά menus, με δικό τους εστιασμένο JS bundle (1–2 ES6 modules) και ξεχωριστό **PWA `manifest.json`** (`scope` & `start_url` ανά portal) ώστε να εγκαθίστανται ως αυτόνομα εικονίδια στο κινητό.
   * **Multi-Role Workspace Switcher (1 Ενεργό Workspace τη φορά):** Χρήστες με πολλαπλούς ρόλους στο ίδιο account (π.χ. *Ένοικος + Διαχειριστής* ή *Ιδιοκτήτης + Διαχειριστής + Μεσίτης*) μοιράζονται 1 session cookie και εναλλάσσουν context με 1 κλικ μέσω **Workspace Switcher** στο Top Bar (`roleChanged` event), αποφεύγοντας ανάμειξη δεδομένων/οθονών (π.χ. ασφαλής προβολή `/portal/agent` μπροστά σε πελάτη). Ο switcher (και το διακριτικό `[← Επιστροφή στη Διαχείριση]` μέσα στα Minimal Portals) εμφανίζεται **αποκλειστικά** σε χρήστες με ≥2 ρόλους — οι μονο-ρολικοί χρήστες δεν τον βλέπουν ποτέ.
   * **Future-Proof Extraction:** Επειδή όλα τα shells καταναλώνουν αποκλειστικά το decoupled `/api/v2/*` & `/api/v2/ui/*`, αν στο μέλλον ένας ρόλος (π.χ. πλήρες 2-way Airbnb Channel Manager ή public white-label site Μεσίτη) απαιτήσει ξεχωριστό domain/deployment, αποσπάται μόνο το frontend shell χωρίς αλλαγές στο backend.

---

### 7.4 Silo-Scoped Excel Roundtrip, Smart Import, Παραμετροποιήσιμα Themes & Security Guardrails (`app/exporter/`, `app/importer/`)

1. **Human-Readable Roundtrip Export/Import (Canonical `.xlsx`) & Smart Import:**
   - **Standard Roundtrip:** Εξαγωγή σε ευανάγνωστο, επαγγελματικά μορφοποιημένο `.xlsx` (8 ανθρώπινα φύλλα με φυσικά κλειδιά `Οδός`, `Διαμέρισμα`, `Ημερομηνία` + κρυφό `_koinohrista_meta`) και επανεισαγωγή μέσω κοινού `WorkbookBundle` σε 1 ατομικό DB transaction + `iam_audit_logs`.
   - **Smart Import (100% FOSS/Offline):** Deterministic rule-based heuristic mapper (αυτόματη ανίχνευση header row, δίγλωσσα συνώνυμα `el`/`en`, value-type inference, αγνόηση `Helper`/`Sheet1`/`Sheet2`) με υποχρεωτικό **Dry-Run Preview** και προαιρετικά `mapping_overrides` από τον χρήστη (χωρίς εξωτερικά AI APIs).
   - **Παραμετροποιήσιμα `ExcelTheme` (`app/exporter/_styles.py`):** JSON-serializable theme config (4 built-in presets + custom admin themes, επιλογή `?theme=` από κάθε χρήστη) με αυστηρό **6-ψήφιο HEX validation (`^#[0-9A-Fa-f]{6}$`)** ώστε να μην αποτυγχάνει η `openpyxl`.

2. **Δικαιώματα Silo-Scoped Export/Import & 8 Υποχρεωτικές Δικλείδες Ασφαλείας:**
   - **Export ανά Περσόνα (`ExportScope`):** Κάθε περσόνα εξάγει αυστηρά ό,τι επιτρέπει το Silo της (`BUILDING_SILO`, `OWNERSHIP_SILO`, `TENANCY_SILO`), με προαιρετικά φίλτρα κτηρίου/διαμερίσματος/ενοτήτων.
   - **Αυστηρός Διαχωρισμός `Org_Admin` vs `Building_Admin`:**
     - `Org_Admin`: Δικαίωμα **Full Org Replace** (`replace_scope`), Single-Building Replace & `append_upsert`.
     - `Building_Admin`: Περιορίζεται αυστηρά σε **Single-Building Replace** (μόνο για τα δικά του κτήρια) & `append_upsert`.
     - `Unit_Owner` / `Property_Manager`: Μόνο `OWNERSHIP_SILO` scoped import για τα δικά τους διαμερίσματα.
     - `Tenant`: **Μόνο Export** (απαγορεύεται το import).
   - **IBAN / ΑΦΜ Masking & Round-Trip Protection:** Απαγορεύεται η εξαγωγή plain-text IBAN/ΑΦΜ στο Excel (πάντα masked, π.χ. `GR16 **** **** 1234`). Κατά το import, masked τιμές (`****`) διατηρούν το υπάρχον κρυπτογραφημένο πεδίο στη ΒΔ· αλλαγή σε νέο πραγματικό IBAN μέσω Excel μπλοκάρεται εκτός ρητού 2FA step-up.
   - **Formula Injection Sanitization:** Κατά το export, κάθε string που ξεκινά από `=`, `+`, `-`, `@` (ή `\t`, `\r`) προτάσσεται με `'` για αποτροπή εκτέλεσης φορμουλών στο Excel/Calc.
   - **DoS / Zip Bomb Guard (RPi4 RAM Protection):** Πριν το άνοιγμα `.xlsx`/`.ods` ελέγχονται: μέγιστο μέγεθος αρχείου (`<= 10MB`), μέγιστο αποσυμπιεσμένο μέγεθος ZIP (`<= 50MB`) και όριο γραμμών ανά φύλλο (`<= 5.000`).
   - **Zero Enumeration Errors:** Γραμμές εκτός Silo/δικαιωμάτων απορρίπτονται με γενικό μήνυμα (*«Μη έγκυρος ή μη εξουσιοδοτημένος κωδικός διαμερίσματος/κτηρίου»*) χωρίς να αποκαλύπτουν την ύπαρξη ξένων εγγραφών.
   - **Idempotent Natural/Match Keys (`append_upsert`):** Σαφή match keys ανά οντότητα (`public_uuid` ή σύνθετο natural key) ώστε επανεισαγωγή του ίδιου αρχείου να μην δημιουργεί διπλοεγγραφές.
   - **Dry-Run Preview Token (TTL 10 min) & State Hash:** Επαλήθευση στο `commit()` για αποτροπή race conditions μεταξύ Dry-Run και Commit.

---

### 7.5 Interactive Contextual Guide / Wizard System (`app/guide/`, `app/presenters/guide_presenter.py`, `app/frontend/js/guide/`)

Σύστημα διαδραστικού οδηγού βήμα-βήμα (100% Vanilla HTML5/CSS3/ES6+, μηδέν εξωτερικές βιβλιοθήκες) για σταδιακή εκπαίδευση αρχάριων και ηλικιωμένων χρηστών σε πολύπλοκες ροές, πλήρως ευθυγραμμισμένο με τα 3 Data Silos και το **Zero Dead UI**:

1. **Ενσωμάτωση, Προβολές & Mobile Viewport Safety:**
   - **Toggle:** Μόνιμο κουμπί `[ ? ]` στο Top Sticky Bar (αθέατο από προεπιλογή). Δεν ενεργοποιείται ως sticky wizard bar στις Zero-Friction οθόνες (`Tenant` Magic Link, `Field_Staff`), όπου χρησιμοποιούνται μόνο `popover="auto"` και στατικές `guide_only` κάρτες.
   - **Top Sticky Overlay (χωρίς δεξί docking):** Αποφεύγει τη σύγκρουση με το Side Drawer του Data Grid.
   - **Compact Mode (Default):** Σε Desktop (2 γραμμές) εμφανίζει Breadcrumb (`Μενού → Υπομενού`), `Βήμα X/Y`, `Προηγούμενο`/`Επόμενο`, `[ ◎ Εστίαση ]` και `Expand`. Σε Mobile (`< 768px`, με `120%–140%` `rem` scaling) περιορίζεται αυστηρά σε **1 γραμμή** (`Βήμα X/Y` + `[◎]` + `[‹]` `[›]` + `[▾]`) και κάνει **auto-minimize** σε floating pill όταν ανοίγει το virtual keyboard (`visualViewport` resize) ή γίνεται focus σε `<input>`.
   - **Expanded Mode:** Επεκτείνεται κατακόρυφα με 2 Tabs (*«Ενεργός Οδηγός + Pre-flight Check»* & *«Σχετικά με τη Σελίδα & Κατάλογος»* — απλοποιείται σε ενιαία λίστα χωρίς tabs όταν ο ρόλος έχει `< 2` διαθέσιμους οδηγούς).
2. **Πλοήγηση, Σταθερά Hooks & Spotlight Pulse:**
   - **Ακαριαία πλοήγηση & `data-guide-id` Contract:** Τα κουμπιά `Προηγούμενο`/`Επόμενο` πλοηγούν ακαριαία στο `route` του βήματος (χωρίς εύθραυστα async menu animations) και στοχεύουν αποκλειστικά σταθερά `data-guide-id="..."` attributes (ποτέ εύθραυστους CSS selectors) που επαληθεύονται από contract test.
   - **Κανόνας `<dialog>` Top Layer:** Επειδή το native `<dialog>.showModal()` ανεβαίνει στο browser Top Layer πάνω από κάθε sticky bar, τα wizard steps στοχεύουν στοιχεία του κύριου DOM (π.χ. κουμπί ανοίγματος φόρμας ή inline ενότητα) και ποτέ πεδία μέσα σε `showModal()` modal.
   - **Εστίαση & Προσβασιμότητα:** Αυτόματο άνοιγμα γονικού `<details>` (`open = true`), native `scrollIntoView({ behavior: 'smooth', block: 'center' })` με CSS `scroll-margin-top: var(--guide-offset-top)`, και **3-cycle Spotlight Pulse** (~3s → σταθερό ευδιάκριτο `outline`, σεβασμός `@media (prefers-reduced-motion: reduce)`), που σβήνει μόλις ο χρήστης αλληλεπιδράσει με το στοιχείο.
3. **Server-Side Zero Dead UI, Smart Pre-flight & Scoped Resume:**
   - **Declarative `app/guide/workflows.json`:** Πεδία `id`, `mode` (`"interactive"` | `"guide_only"`), `allowed_roles`, `allowed_silos`, `required_modules` (σε επίπεδο workflow **και** μεμονωμένου step, π.χ. `has_oil_tank`), `billing_models`, `related_routes`, `has_preflight`, και `steps` με nullable `target_guide_id` (για off-app βήματα όπως PWA installation iOS/Android, Email Forwarding, ή πολυήμερη Break-Glass αναμονή).
   - **`GuidePresenter` (`app/presenters/guide_presenter.py`):** Εκτελεί server-side φιλτράρισμα (`GET /api/v2/guide/catalog`) βάσει `ActorContext ∩ EffectiveConfig` (Zero Dead UI & Zero Enumeration) και εκτελεί τους πραγματικούς **Smart Pre-flight Checks** (`GET /api/v2/guide/preflight`) πάνω στα Repositories/Engines, επιστρέφοντας `ok | warn | block` με `fix_route` & `fix_guide_id` (καμία επιχειρησιακή λογική στο JS).
   - **Scoped Resume State:** Αποθήκευση προόδου στο `localStorage` με σύνθετο κλειδί `(user_uuid, active_role, building_uuid)` και αυτόματο reset σε `roleChanged` event ώστε να αποτρέπονται cross-Silo `404` μεταβάσεις.

---

### 7.6 Onboarding, User/Role Lifecycle, Custom PDF Templates & Subscription Guard (`Φάση 5F-1 & 5F-2`)

1. **Alembic `0005` (`org_admin`, `is_platform_admin`, `document_templates`, Subscriptions):**
   - Προσθήκη `'org_admin'` στο `iam_user_roles.role` (και στο `SiloPolicyEngine`), `is_platform_admin` στο `iam_users`, πεδία συνδρομής/χάριτος στο `iam_organizations` (`subscription_status`, `trial_ends_at`, `grace_ends_at`, `current_period_ends_at`, `max_buildings`, `max_units`, `billing_customer_id`) και νέο πίνακα `document_templates` (`receipt`/`notice`, `organization|building|owner` cascade).
2. **Self-Hosted vs SaaS (`SubscriptionPolicyGuard` & `ENABLE_SELF_REGISTRATION`):**
   - `DEPLOYMENT_MODE=self_hosted|saas` (default `self_hosted` για RPi4: `SubscriptionPolicyGuard` no-op, `ENABLE_SELF_REGISTRATION=false` -> HTTP `404`).
   - Σε `saas`: `expired|suspended` -> HTTP `402` σε writes/OCR με διατήρηση Read-Only & Export `.xlsx`. Το `grant-grace-period` εκτελείται από `is_platform_admin` ή CLI (`python -m app.cli grant-grace`) με `IamAuditLog`.
3. **First-Run Setup, Invite-to-Claim & Magic Link Lifecycle:**
   - **First-Run (`iam_users == 0`):** Web `/setup` (`setup.html`) + `POST /api/v2/auth/first-run-setup` (auto-login, default Dual-Role `building_admin + unit_owner`, μόνιμο `404` μόλις υπάρξει χρήστης) + CLI `python -m app.cli create-admin`.
   - **User Lifecycle:** `org_admin` CRUD, GDPR ανωνυμοποίηση (`deleted_<uuid>@anonymized.local`, διατήρηση append-only `iam_audit_logs`), **Invite-to-Claim** (`/claim` + `POST /api/v2/auth/claim-invite`), **Magic Link Upgrade** (`POST /api/v2/auth/upgrade-magic-link` χωρίς απώλεια ιστορικού), auto-revocation magic links στη λήξη μίσθωσης/ρόλου & **1-click Rotate** στην καρτέλα χρήστη (zero plaintext tokens στη ΒΔ).
4. **2FA TOTP, Dual-Role Combined Receipt Preview & Server-Side IBAN Step-Up:**
   - Pure-Python SVG QR (`_qr_svg.py`) για 2FA TOTP, `TemplateService` με 1-σέλιδη συνδυασμένη Απόδειξη (`Μέρος Α: Ενοίκιο + Μέρος Β: Κοινόχρηστα`) & server-side `totp_code`/`current_password` step-up στο `data_io.py`.
   - **Frontend (5F-2):** `setup.html`/`claim.html`, `GET /` -> `303 /setup` όταν `iam_users == 0`, `import_export.js`, `settings.js` (+ 3 tab modules: Profile/2FA, IBAN/Templates/Dual-Role Preview, IAM Users/Invites/Magic Links με copy-paste box & `[Νέο Link / Επανέκδοση]`), `tenant_portal.js` upgrade CTA, `data-guide-id` εκτός `<dialog>` & συγχρονισμένα `el.json`/`en.json`.

---

## 8. Σταδιακό Πλάνο Υλοποίησης για τον AI Coding Agent (2 Κύματα — βλ. `docs/V2_TRANSITION_ROADMAP.md`)

Η μετάβαση εκτελείται σε **2 Κύματα** για ταχύτερη παράδοση λειτουργικού MVP που αντικαθιστά το Excel:
- **Κύμα 1 (MVP):** Βήμα 1 (DB-Agnostic + Alembic + Repositories) → Βήμα 2 (Decoupled IAM + 3 Data Silos) → Βήμα 3 (Pure Engines + `gr.json` + Excel Importer) → Βήμα 4 (UI Presenters + Adaptive UI + Magic Link Portal + Interactive Contextual Guide / Wizard System).
- **Κύμα 2 (Επεκτάσεις):** Management Handover PDF, Multi-Currency/Co-owners/Lease Payers, επιπλέον Country Packs (`es`, `it`, `de`, `uk`, `us`), Airbnb iCal/Field Staff & Sandboxed AI OCR.

## 9. Ενιαία οικονομική διαχείριση — υλοποιημένος σχεδιασμός (αποδοχή 25/12/2026)

Η ενότητα ορίζει τη συμπεριφορά-στόχο και υπερισχύει παλαιότερων προδιαγραφών για δαπάνες, μετρητές, υπόλοιπα και εισπράξεις. Η υλοποίηση ολοκληρώθηκε και επαληθεύτηκε από τη σουίτα αποδοχής (`tests/test_finance_workflow.py`, Alembic head `0019_advances`). Οι κολόνες `category`, `include_in_monthly_sheet` και `track_settlement` έχουν αφαιρεθεί από τη βάση δεδομένων (`0017_expenses`), με περιορισμένες συμβατότητες εισόδου/εξόδου στα `ExpenseBillRecord`/`ExpenseBillRow`/API schemas για υπάρχοντα `.xlsx` αρχεία (`ARCHITECTURE.md` §10). Βλ. [εγχειρίδιο και αριθμητικά παραδείγματα](FINANCE_MANUAL.md) και [πλάνο υλοποίησης](../PROGRESS.md).

### 9.1 Τρία ανεξάρτητα ερωτήματα

| Ερώτημα | Πηγή αλήθειας | Κανόνας |
|---|---|---|
| Τι οφείλω στον προμηθευτή; | Δαπάνη και πραγματικές πληρωμές προς πάροχο | Υπόλοιπο θετικό → Απλήρωτη, μηδέν → Πληρωμένη |
| Πώς κατανέμεται το κόστος; | Προφίλ κτηρίου ή ένα συγκεκριμένο διαμέρισμα, κανόνας υπόχρεου, στοιχεία περιόδου | Επιμερισμός πρώτα ανά διαμέρισμα και μετά ανά πληρωτή |
| Τι περιμένω να εισπράξω; | Εκδοθείσα απαίτηση και εφαρμοσμένες εισπράξεις ή πιστώσεις | Υπόλοιπο θετικό → Ανείσπρακτη, μηδέν → Εξοφλημένη |

Το πρόχειρο δεν δημιουργεί απαίτηση. Η έκδοση οριστικοποιεί τα δεδομένα υπολογισμού και τον υπόχρεο. Η μερική κάλυψη φαίνεται στα ποσά, η καθυστέρηση προκύπτει από τη λήξη. Δεν δημιουργούνται πρόσθετες καταστάσεις ούτε χειροκίνητα πεδία εξόφλησης. Καταγράφονται ημερομηνία, ποσό, πληρωτής και πηγή χρηματοδότησης κάθε καταβολής σε πάροχο, συμπεριλαμβανομένων προσωπικών χρημάτων διαχειριστή.

### 9.2 Ενιαία δαπάνη και απαιτήσεις

- Τίτλος, κτήριο, ημερομηνίες, περίοδος, ποσό και νόμισμα, πάροχος, στόχος κατανομής, ευθύνη ιδιοκτήτη ή μισθωτή, δικαιούχος και τρόπος είσπραξης. Το προφίλ προτείνει τρόπο, με αλλαγή ανά δαπάνη πριν την έκδοση. Η οικονομική σχέση καθορίζει το silo. Αυτοτελής χρέωση μπορεί να ανήκει και στη διαχείριση.
- Καταργούνται η ελεύθερη κατηγορία δαπάνης, ο τύπος ειδικής παρακολούθησης και το ζεύγος include_in_monthly_sheet / track_settlement. Η προέλευση πετρελαίου, αποθεματικού, επιστροφής ή διόρθωσης προκύπτει από ρητή σχέση με την πράξη. Δεν συνάγεται από τίτλο. Αναφορές ανά προφίλ με χωριστή ένδειξη άμεσης χρέωσης. Διατηρούνται άσχετες ταξινομήσεις, π.χ. κανόνες συμμετοχής μισθωτών.
- **Μέσω κοινοχρήστων**. Μία κατάσταση ανά κτήριο και περίοδο, μία συγκεντρωτική απαίτηση ανά διαμέρισμα και υπόχρεο. Οι γραμμές κόστους τεκμηριώνουν το ποσό στο ειδοποιητήριο. Δεν δέχονται κατανομές εισπράξεων, ούτε εμφανίζουν ανείσπρακτο ανά τιμολόγιο.
- **Αυτοτελώς**. Μία δαπάνη μπορεί να αφορά πολλά διαμερίσματα. Κάθε αναλογία υπόχρεου αποκτά ανεξάρτητη απαίτηση με λήξη και ιστορικό. Απαγορεύεται παράλληλη χρέωση της ίδιας αναλογίας μέσω κοινοχρήστων. Νέα έκδοση, μεταβολή προφίλ ή αλλαγή ενοίκου δεν ξαναγράφει παλαιά ποσά. Διορθώσεις με συνδεδεμένες διαφορές και αντιλογισμούς.
- Κλειδί οικονομικής σχέσης είναι οργανισμός, κτήριο, διαμέρισμα, συγκεκριμένος πληρωτής και ιδιότητα, μίσθωση με lease_payer_id ή σχέση ιδιοκτησίας με unit_owner_id, δικαιούχος, silo και νόμισμα. Ισχύει η σχέση της περιόδου με τις αντίστοιχες αναλογίες συγκατοίκων ή συνιδιοκτητών. Ο πραγματικός καταβάλλων, ο υπόχρεος και ο χρήστης καταχώρησης διακρίνονται. Δεν απαιτείται λογαριασμός IAM για ιστορικό πληρωτή.

### 9.3 Μετρητές

1. Κοινός κωδικός submeter σε DB, API, UI και αρχεία. Το προφίλ περιέχει επιλεγμένα διαμερίσματα με checkbox, χωρίς χιλιοστά, ποσοστό κλειστού, ενδείξεις ή κατανάλωση. Τουλάχιστον ένας μοναδικός συμμετέχων του ίδιου κτηρίου. Οι υπόλοιπες μέθοδοι διατηρούν τους κανόνες τους.
2. Ανά φυσικό μετρητή τηρούνται ταυτότητα, μονάδα, αρχική ένδειξη με ημερομηνία και προαιρετικό όριο μηδενισμού. Η αρχική μέτρηση δεν δημιουργεί χρηματική κίνηση. Στη δαπάνη καταγράφονται τύπος, διάστημα, ημερομηνία μέτρησης και τρέχουσες ενδείξεις μόνο των συμμετεχόντων. Η προεπισκόπηση δείχνει αναφορά, διαφορά, ποσοστό και ποσό. Η έκδοση παγώνει τη σύνθεση, τις μετρήσεις και το αποτέλεσμα.
3. Η allocate_metered_utility υπολογίζει το έναντι από την αμέσως προηγούμενη ένδειξη και τον εκκαθαριστικό από τον προηγούμενο εκκαθαριστικό ή την αρχική μέτρηση. Χρησιμοποιείται το καταχωρισμένο ποσό του λογαριασμού χωρίς δεύτερη αφαίρεση του έναντι. Για αναδίπλωση ισχύει όριο − προηγούμενη + τρέχουσα. Για αντικατάσταση συνδέονται τελική παλιού και αρχική νέου. Η συνέχεια ελέγχεται ανά φυσικό μετρητή πριν την επιλογή βάσης.
4. Προτεινόμενη ασφαλής συμπεριφορά σε ελλιπή βάση, ανεξήγητη μείωση, μεταβολή συμμετοχής χωρίς αφετηρία ή μη μηδενικό ποσό με μηδενική συνολική κατανάλωση είναι επιστροφή για έλεγχο πριν την έκδοση. Decimal, ακρίβεια νομίσματος, κατανομή υπολοίπων με σταθερή σειρά για ακριβές άθροισμα.

### 9.4 Εισπράξεις και πιστωτικό πληρωτή

Η πραγματική είσπραξη έχει μία ταυτότητα, καταβάλλοντα, ημερομηνία, μέθοδο και ποσό. Μπορεί να καλύψει πολλές εκδοθείσες οφειλές με επιλέξιμο κοινό δικαιούχο είσπραξης και επαρκή δικαιώματα. Οι επιμέρους κατανομές διατηρούν τον στόχο τους, ακόμη και μεταξύ διαφορετικών πεδίων πληρωμής. Επιτρέπονται δόσεις. Για πολλές περιόδους εφαρμόζεται FIFO εντός επιλεγμένης σχέσης με δυνατότητα ρητής επιλογής περιόδων. Η απόδειξη αναλύει τους πραγματικούς στόχους και το τυχόν πλεόνασμα.

| Έλεγχος συμφωνίας μετά τους αντιλογισμούς | Ταυτότητα |
|---|---|
| Επιβεβαιωμένη είσπραξη | Ποσό = κατανομές, συμπεριλαμβανομένων προκαταβολών, + νέα ελεύθερη πίστωση από την είσπραξη |
| Εκδοθείσα οφειλή | Χρέωση ± διορθώσεις = εφαρμοσμένες εισπράξεις + συμψηφισμοί + ανεξόφλητο |
| Πίστωση | Αρχικό ποσό = χρησιμοποιημένο + επιστραφέν + διαθέσιμο |
| Καθαρή θέση ίδιας σχέσης και νομίσματος | Ανείσπρακτα − διαθέσιμη πίστωση, χωρίς δεσμευμένα ποσά |

Μόνο η καθαρή θέση μπορεί να είναι αρνητική. Μηδενική διαφορά δεν εξοφλεί εκκρεμείς απαιτήσεις. Τα σύνολα αφορούν μόνο επιτρεπόμενα δεδομένα και παρουσιάζονται ανά νόμισμα ή με ρητή αποθηκευμένη ισοτιμία. Η εκκρεμής ή απορριφθείσα είσπραξη δεν αυξάνει το διαθέσιμο.

Το καθολικό πιστώσεων τηρεί αμετάβλητες κινήσεις με πηγή (υπερπληρωμή, προπληρωμή, εκκαθάριση, αναγνωρισμένο έξοδο τρίτου, διόρθωση ή αρχικό υπόλοιπο), ημερομηνία, χρήστη και αντιστοιχίσεις χρήσης, επιστροφής ή αντιλογισμού. Κάθε μη χρηματική πίστωση τεκμηριώνεται από ισόποση αντίστοιχη πράξη. Απαγορεύονται εικονικές εισπράξεις, διπλή χρήση, αρνητικό διαθέσιμο και μεταφορά μεταξύ πληρωτών ή διαμερισμάτων. Τρίτος μπορεί να πληρώσει εξαρχής για κατονομαζόμενο υπόχρεο.

- Αυτόματη χρήση ελεύθερης πίστωσης κοινοχρήστων για κοινόχρηστα και ενοικίου για ενοίκιο της ίδιας μίσθωσης και δικαιούχου. FIFO στις επιλέξιμες χρεώσεις. Άλλες επιτρεπτές χρήσεις, ιδίως αυτοτελείς, με ρητή επιλογή.
- Μεταξύ ιδιοκτησίας και διαχείρισης απαιτείται χειροκίνητη πράξη από εξουσιοδοτημένο χρήστη για την ίδια σχέση πληρωτή και διαμερίσματος. Αρκεί καταχώρηση κατόπιν συνεννόησης με προαιρετική σημείωση. Καταγράφονται ατομικά στην ίδια συναλλαγή η χρήση πίστωσης, η κάλυψη της απαίτησης και οι ισόποσες αντικριστές εγγραφές μεταξύ των δύο πλευρών. Η πραγματική απόδοση χρημάτων παρακολουθείται χωριστά.
- Κλείδωμα και επανέλεγχος υπολοίπων κατά την εγγραφή, μοναδικό κλειδί επανάληψης, πλήρης αναίρεση σε σφάλμα και συσχετισμένος αντιλογισμός. Ταυτόχρονες αιτήσεις δεν μπορούν να καταναλώσουν δύο φορές την ίδια πίστωση. Εφαρμόζονται οι ίδιοι κανόνες σε UI, API και εισαγωγές.

### 9.5 Προκαταβολές και εκκαθάριση

Πρόχειρο αίτημα για συγκεκριμένο σκοπό → έκδοση ανά υπόχρεο βάσει προφίλ → είσπραξη δεσμευμένη για τον σκοπό → σύνδεση πραγματικού κόστους → εκκαθάριση. Ανά υπόχρεο η τελική διαφορά ισούται με πραγματική αναλογία μείον όσα πράγματι καταβλήθηκαν. Η εκκαθάριση αντικαθιστά οικονομικά την αρχική απαίτηση με τεκμηριωμένη διόρθωση, χωρίς δεύτερη πλήρη χρέωση. Θετική διαφορά παραμένει ανείσπρακτη, αρνητική δημιουργεί ελεύθερη πίστωση κατά απόλυτη αξία. Η επιστροφή ή ακύρωση διατηρεί τη σύνδεση με την πηγή.

Το δεσμευμένο ποσό, το αποθεματικό κτηρίου, η εγγύηση μίσθωσης και το ελεύθερο πιστωτικό παραμένουν διακριτά. Η αγορά πετρελαίου ενημερώνει μία φορά τις ποσότητες και το κόστος δεξαμενής. Κατά την αποχώρηση εμφανίζονται όλες οι εκκρεμότητες του συγκεκριμένου πληρωτή. Η εγγύηση χρησιμοποιείται μόνο με τη διαδικασία εκκαθάρισης μίσθωσης.

### 9.6 Δικαιώματα και απομόνωση

| Πεδίο | Ορατότητα και ενέργειες |
|---|---|
| BUILDING_SILO | Διαχείριση κοινοχρήστων, αυτοτελών του κτηρίου, παρόχων, προκαταβολών, πιστώσεων και αποθεματικού εντός δικαιοδοσίας |
| OWNERSHIP_SILO | Ιδιωτικές δαπάνες, συμβάσεις, ενοίκια, εγγυήσεις και πιστώσεις στη συγκεκριμένη ιδιοκτησία |
| TENANCY_SILO | Μόνο προσωπικές αναλογίες, καταβολές και πιστώσεις του εξουσιοδοτημένου πληρωτή, χωρίς στοιχεία συγκατοίκων |
| Συνδυαστικές πράξεις | Μόνο κοινή εξουσιοδότηση διαχειριστή του συγκεκριμένου κτηρίου και ενεργού ιδιοκτήτη του συγκεκριμένου διαμερίσματος, με δικαίωμα επί του δικαιούχου |

Ο ενεργός ρόλος συνεχίζει να περιορίζει τις συνήθεις προβολές. Ειδικός έλεγχος επαληθεύει και τις δύο εξουσιοδοτήσεις για ενιαία καρτέλα διαχείρισης, συνδυαστικά σύνολα, αποδείξεις, είσπραξη ή συμψηφισμό. Δικαιώματα ανάγνωσης για προβολή και εγγραφής και στις δύο πλευρές για πράξη. Το org_admin μόνο του, άσχετη ιδιοκτησία, ανάθεση μόνο ανάγνωσης ή ληγμένη σχέση δεν επαρκούν. Ο ιδιοκτήτης διατηρεί πρόσβαση στις δικές του αναλογίες κοινοχρήστων. Ο ενοικιαστής μπορεί να βλέπει τη δική του ενοποιημένη εικόνα χωρίς διαχειριστικά δικαιώματα.

Έλεγχος σε repository πριν από άθροιση, service κατά την πράξη, API πριν την προβολή και ξανά κατά την επιβεβαίωση. Αποφυγή αποκάλυψης ύπαρξης ξένου πόρου. Περιορισμοί και σε πλήθη, ιστορικό, περιγραφές, προεπισκοπήσεις, ειδοποιήσεις, PDF και αρχεία. Απαγορευμένα πεδία απουσιάζουν από την απόκριση. Φόρμες, διαδρομές και διάλογοι χωρίς δικαίωμα δεν ανοίγουν ούτε απευθείας. Μόνο ανάγνωση όπου επιτρέπεται. Απενεργοποίηση με εξήγηση μόνο για προσωρινά ελλιπείς προϋποθέσεις επιτρεπόμενης πράξης.

### 9.7 Προβολές, ανταλλαγή και αποδοχή

- «Δαπάνες» με Όλες / Απλήρωτες / Πληρωμένες προς πάροχο. «Ανείσπρακτα» με Όλα / Κοινόχρηστα / Αυτοτελείς οφειλές / Προκαταβολές και άμεση είσπραξη. Ενοίκια στη δική τους ροή και στην επιτρεπόμενη καρτέλα. Φίλτρα κτηρίου, περιόδου, διαμερίσματος, πληρωτή, προφίλ και τρόπου. Προβολή παλαιών υπολοίπων ακόμη και όταν επιλέγεται νεότερη περίοδος.
- Καρτέλα με ιστορικό, εισπράξεις, δημιουργία και χρήση πιστώσεων, επιστροφή, εκτύπωση. Χωριστά πρότυπα notice και receipt. Κείμενο και σχήμα για κάθε κατάσταση, επαρκής αντίθεση φωτεινότητας, καμία πληροφορία μόνο με χρώμα. Τοπικά el/en, Vanilla JS, κοινή περίοδος, κάρτες σε κινητό.
- Direct ODS και παραγόμενο XLSX αναπαριστούν τα ίδια προφίλ, ενδείξεις, τρόπους είσπραξης, δικαιούχους, πληρωτές, κινήσεις, πιστώσεις και συνδέσεις με σταθερές ταυτότητες. Επανεισαγωγή χωρίς διπλοεγγραφές. Καμία εισαγωγή Helper ή Sheet1/Sheet2. Διατηρείται η ελεγχόμενη δημιουργία ενεργών IAM χρηστών μόνο για μοναδικούς ιδιοκτήτες. Το αρχείο δεν απονέμει δικαιώματα.
- Στην Ευδόξου το «Φυσικό αέριο» αφορά αποκλειστικά 4ο και Γκαρσονιέρα, αυτοτελώς στους αντίστοιχους μισθωτές. Μία βάση και έξι λογαριασμοί συνολικά 506,70 €, από τα οποία 184,14 € στον 4ο και 322,56 € στη Γκαρσονιέρα. Εισαγωγή εξοφλήσεων μόνο με τεκμηριωμένη σημασία πεδίου. Αμφίβολες κινήσεις, άγνωστη πηγή πιστωτικού και διαφορές συμφωνίας εμφανίζονται στην προεπισκόπηση χωρίς επινόηση πληρωμών ή αυτόματο κλείσιμο.

---

## 10. Αποσύνδεση Διαχειριστή–Ιδιοκτήτη, Κύκλος Κοινοχρήστων & Multi-Role Workspace (Εγκεκριμένος Σχεδιασμός 27/12/2026)

Η ενότητα συμπληρώνει και υπερισχύει προηγούμενων συμβάσεων όσον αφορά την κατάσταση κατοίκησης, τη χρέωση κοινοχρήστων ανά διαμέρισμα, τον κύκλο έκδοσης, την ταυτόχρονη ενεργοποίηση ρόλων και τη σύνδεση διαχειριστή–ιδιοκτήτη.

### 10.1 Κατάσταση Κατοίκησης στο `BUILDING_SILO` & Στοιχεία Επικοινωνίας
* **Πραγματική απομόνωση `BUILDING_SILO` από `leases`:** Ο διαχειριστής πολυκατοικίας δεν γνωρίζει ούτε χρειάζεται μισθωτήρια (`leases`) για να καθορίσει αν ένα διαμέρισμα είναι ανοιχτό (`Α`) ή κλειστό (`Κ`) στον κανόνα 30%/70%.
* Νέος πίνακας `apartment_occupancy_periods` (αυστηρά στο `BUILDING_SILO`): `id`, `public_uuid`, `organization_id`, `building_id`, `apartment_id`, `status` (`occupied | vacant | owner_occupied`), `valid_from` (`Date`), `valid_to` (`Date`, nullable), `occupant_display_name`, `contact_email`, `contact_phone`, `postal_address`, `preferred_delivery` (`email | print | messaging`), `notes`.
* Στοιχεία επικοινωνίας στο `unit_owners`: προστίθενται `contact_email`, `contact_phone`, `postal_address`, `preferred_delivery` ώστε ο διαχειριστής να εκδίδει/αποστέλλει ειδοποιητήρια χωρίς να απαιτείται λογαριασμός `iam_users`.
* Η `resolve_apartment_occupancy()` διαβάζει αποκλειστικά `apartment_occupancy_periods`. Αν ένα διαμέρισμα είναι `vacant` (`Κ`), οι δαπάνες ενοίκου μεταφέρονται αυτόματα στον ιδιοκτήτη με το `closed_unit_owner_pct` του προφίλ (π.χ. 30%/70%, ή 100% για δαπάνες αμιγώς ιδιοκτήτη). Όταν συνδεδεμένος ιδιοκτήτης ενημερώνει μισθωτήριο, μπορεί προαιρετικά να εκπέμπεται Silo-safe πρόταση ενημέρωσης προς τον διαχειριστή χωρίς έκθεση όρων ή ενοικίου.

### 10.2 Κοινόχρηστα ανά Διαμέρισμα (Όχι ανά Συγκάτοικο)
* Τα μηνιαία κοινόχρηστα εκδίδονται **ανά διαμέρισμα** (έως 1 `CommonChargeAssessment` για την ευθύνη `tenant` και έως 1 για την ευθύνη `owner` ανά περίοδο), **ποτέ** επιμερισμένα ανά συγκάτοικο (`lease_payers`).
* Ο επιμερισμός συγκατοίκων (`lease_payers`) αφορά αποκλειστικά το `OWNERSHIP_SILO` / `TENANCY_SILO` (ενοίκια και τυχόν ιδιωτικές συμφωνίες).

### 10.3 Κύκλος Έκδοσης Κοινοχρήστων (`draft → issued`) & Πολιτική Διορθώσεων
* Υπάρχουν **μόνο 2 καταστάσεις** για το `CommonChargeStatement`:
  1. **`draft` (Προεπισκόπηση):** Όσο δεν έχουν αποσταλεί ειδοποιητήρια, ο διαχειριστής κάνει ελεύθερα προσθήκες, διορθώσεις και επανυπολογισμούς.
  2. **`issued` (Εκδόθηκαν & Απεστάλησαν Ειδοποιητήρια):** Το σημείο χωρίς επιστροφή (`issued_at`, `revision_number` αρχικά `1`), καθώς οι ένοικοι μπορεί ήδη να στέλνουν τραπεζικές μεταφορές.
* **Ρύθμιση κτηρίου `post_issue_correction_mode`:**
  * **`reissue` (Default):** Επιτρέπει διόρθωση & επανέκδοση (`revision_number + 1`) με νέα αποστολή ειδοποιητηρίων και πλήρες `iam_audit_logs`, διατηρώντας τυχόν ήδη καταχωρημένες εισπράξεις ως έναντι.
  * **`carryover_adjustment` (Αυστηρή λογιστική):** Κλειδώνει οριστικά την περίοδο και μεταφέρει αυτόματα τις διαφορές με επεξηγηματική σημείωση στα κοινόχρηστα του επόμενου μήνα.

#### Μελλοντική επέκταση της έκδοσης κοινοχρήστων

1. **Πρώτη προτεραιότητα — περιοδικότητα ανά κτήριο.** Η έκδοση πραγματικών δαπανών καλύπτει ρητό διάστημα από–έως, με μηνιαία προεπιλογή. Ο διαχειριστής μπορεί να αλλάξει τη συχνότητα στο τέλος ενός κύκλου ή μέσα σε ανοιχτό κύκλο, ορίζοντας ημερομηνία έναρξης ισχύος. Στη δεύτερη περίπτωση, η εφαρμογή παρουσιάζει τη συντομότερη μεταβατική περίοδο μέχρι την προηγουμένη και τον νέο κύκλο από την ημερομηνία ισχύος. Το ανοιχτό προσχέδιο επανυπολογίζεται για τη νέα κάλυψη. Η εκδομένη κάλυψη διατηρείται και οι περίοδοι ελέγχονται για κενά, επικαλύψεις και διπλή ένταξη δαπάνης. Η κατανομή λαμβάνει υπόψη τα στοιχεία κατοίκησης, μετρήσεων και υπόχρεου που αντιστοιχούν σε κάθε δαπάνη της περιόδου.
2. **Δεύτερη προτεραιότητα — προκαταβολές βάσει προϋπολογισμού και ετήσια εκκαθάριση.** Ο εγκεκριμένος προϋπολογισμός κατανέμεται ανά ιδιοκτησία και εκδίδεται σε δόσεις. Ο απολογισμός υπολογίζει το πραγματικό μερίδιο της ιδιοκτησίας και τη διαφορά από τις εκδοθείσες προκαταβολές. Οι πληρωμές και οι ανεξόφλητες δόσεις παρακολουθούνται χωριστά από τη διαφορά εκκαθάρισης. Ο κύκλος των δόσεων και ο χειρισμός του τελικού υπολοίπου εξαρτώνται από τους ισχύοντες κανόνες του κτηρίου και της δικαιοδοσίας. Η εκκαθάριση ανακτήσιμων χρεώσεων από τον εκμισθωτή προς τον μισθωτή παραμένει χωριστή, όπως περιγράφεται για τη Γαλλία στη §11.1.

Η περιοδικότητα και η βάση χρέωσης είναι ανεξάρτητες ρυθμίσεις. Οι δύο επεκτάσεις καταγράφονται για μελλοντική υλοποίηση.

| Προτεραιότητα | Ποιον εξυπηρετεί | Σενάριο και δικαιοδοσία |
|---|---|---|
| 1 — Περιοδικότητα ανά κτήριο | Διαχειριστή ελληνικής πολυκατοικίας που θέλει λιγότερες εκδόσεις | **Ελλάδα, παράδειγμα πρακτικής που αναφέρθηκε.** Ο διαχειριστής εξοφλεί τους λογαριασμούς κάθε μήνα από τα διαθέσιμα του κτηρίου και εκδίδει μία κατάσταση πραγματικών δαπανών ανά εξάμηνο. |
| 1 — Αλλαγή περιοδικότητας | Διαχειριστή που αλλάζει τη συχνότητα σε ήδη ανοιχτό κύκλο | **Ελλάδα, παράδειγμα μετάβασης.** Με ανοιχτό κύκλο Ιανουαρίου–Ιουνίου και μηνιαία έκδοση από 1 Απριλίου, προηγείται μεταβατική κατάσταση Ιανουαρίου–Μαρτίου και ακολουθούν μηνιαίες καταστάσεις από τον Απρίλιο. |
| 2 — Προκαταβολές και απολογισμός | Γάλλο διαχειριστή συνιδιοκτησίας και ιδιοκτήτες | **Γαλλία.** Ο διαχειριστής εκδίδει προκαταβολές προς τους ιδιοκτήτες βάσει εγκεκριμένου προϋπολογισμού, κατά κανόνα ανά τρίμηνο ή στην περίοδο που ορίζει η συνέλευση. Η έγκριση των λογαριασμών οριστικοποιεί τη διαφορά. Για τον ιδιοκτήτη που εκμισθώνει υπάρχει χωριστό σενάριο στη §11.1. [Service Public — Χρεώσεις συνιδιοκτησίας](https://www.service-public.gouv.fr/particuliers/vosdroits/F2590) |
| 2 — Προκαταβολές και απολογισμός | Γερμανό διαχειριστή και συνιδιοκτήτες | **Γερμανία.** Οι ιδιοκτήτες αποφασίζουν τις προκαταβολές βάσει του ετήσιου οικονομικού σχεδίου. Ο ετήσιος απολογισμός οδηγεί σε συμπληρωματικές χρεώσεις ή προσαρμογές των προκαταβολών. [WEG §28](https://www.gesetze-im-internet.de/woeigg/__28.html) |
| 2 — Ετήσια χρέωση βάσει προϋπολογισμού | Ιρλανδική εταιρεία διαχείρισης ιδιοκτητών | **Ιρλανδία, παραλλαγή.** Η εταιρεία επιβάλλει ετήσια χρέωση υπηρεσιών βάσει εγκεκριμένης εκτίμησης. Τυχόν πλεόνασμα λαμβάνεται υπόψη στη χρέωση του επόμενου έτους. [Multi-Unit Developments Act, §18](https://www.irishstatutebook.ie/eli/2011/act/2/section/18/enacted/en/html) |

Για Ιταλία, Ισπανία, Πορτογαλία και Κύπρο έχει εξεταστεί η βάση επιμερισμού ανά ιδιοκτησία. Ο κύκλος έκδοσης και οι απαιτήσεις των ειδοποιητηρίων χρειάζονται χωριστή επαλήθευση πριν καταγραφούν ως σενάρια τοπικής έκδοσης.

### 10.4 Multi-Role Workspace (Checkboxes) & Απομόνωση Portals
* Το `ActorContext` μεταβαίνει από ένα `active_role: str` σε `active_roles: tuple[str, ...]` (αποθηκευμένο ως `active_roles_json` στο `iam_sessions`).
* **Sticky Header Multiselect:** Οι management ρόλοι (`org_admin`, `building_admin`, `unit_owner`, `co_owner`, `property_manager`, `accountant`) ενεργοποιούνται **ταυτόχρονα με checkboxes** (smart default στο login: όλοι οι ενεργοί management ρόλοι του χρήστη στον οργανισμό).
* Οι εξειδικευμένες πύλες (`tenant`, `field_staff`, `agent`, `emergency_delegate`) παραμένουν αποκλειστική εναλλαγή Πύλης (ξεχωριστό shell), ώστε να μην αναμειγνύεται ποτέ το management workspace με το tenant/field portal.
* Το `SiloPolicyEngine` και οι Presenters αξιολογούν την ένωση των `active_roles` ανά στόχο (resource): π.χ. ιδιοκτήτης-διαχειριστής έχει και `BUILDING_SILO` και `OWNERSHIP_SILO` στο δικό του διαμέρισμα, αλλά **μόνο** `BUILDING_SILO` στα υπόλοιπα διαμερίσματα της πολυκατοικίας.

### 10.5 Ενοποιημένη Ροή Κοινοχρήστων, Μετονομασία «Εισπράξεις» & Καρτέλα Διαμερίσματος
* **Ενιαία σελίδα «Κοινόχρηστα»** με 3 tabs στη φυσική χρονική ροή: *(1) Δαπάνες* (μαζί με *Πληρωμές Παρόχων*) | *(2) Έκδοση & Ειδοποιητήρια* | *(3) Εισπράξεις* (1-click εξόφληση σε πρώτο πλάνο, Progressive Disclosure για πιστωτικά/αντιλογισμούς/συμψηφισμούς).
* Καθολική μετονομασία της ενότητας «Πληρωμές» σε **«Εισπράξεις»** (ενώ οι εισπράξεις ενοικίων εντάσσονται φυσικά στα «Μισθωτήρια & Ενοίκια»).
* **Ρολο-κεντρική Καρτέλα Διαμερίσματος:**
  * *Διαχειριστής:* Κατάσταση κατοίκησης (Ανοιχτό/Κλειστό + ημερομηνία), στοιχεία επικοινωνίας ιδιοκτήτη/ενοίκου, προφίλ/χιλιοστά, οφειλές & εισπράξεις κοινοχρήστων.
  * *Ιδιοκτήτης:* Μισθωτήρια & ενοίκια, ιδιωτικά έξοδα διαμερίσματος με απλή 1-step ροή *«Πληρώθηκε από ένοικο → Συμψηφισμός με ενοίκιο»* (`third_party_expense`), και read-only σύνοψη εξόφλησης κοινοχρήστων.

### 10.6 Οργανισμός (SaaS Tenant), Σύνδεση Διαχειριστή–Ιδιοκτήτη & Μελλοντικό Extension
* **`iam_organizations` = SaaS Tenant** (Εταιρεία Διαχείρισης White-Label ή Προσωπικός Χώρος), με αυστηρή απομόνωση `organization_id` σε όλους τους πυρήνες (`app/engines/`). Προστίθεται ρύθμιση `allow_address_discovery` (default `False`, πάντα απενεργοποιημένη σε white-label tenants).
* **Φάση 1 (Σύνδεση εντός Tenant — Α + προαιρετικό Β):**
  * **Κωδικός Σύνδεσης Διαμερίσματος (`unit_join_codes`):** Εκδίδεται από τον διαχειριστή (με λήξη, κατάλληλος και για εκτύπωση στο ειδοποιητήριο) ώστε ο ιδιοκτήτης να συνδεθεί απευθείας στο διαμέρισμά του χωρίς διπλοεγγραφή κτηρίου.
  * **Opt-in Discovery (`building_link_requests`):** Όταν `allow_address_discovery=True` και ένας νέος χρήστης εισάγει διεύθυνση που ήδη υπάρχει, εμφανίζεται **ουδέτερο μήνυμα** (Zero Enumeration — χωρίς ονόματα ή στοιχεία τρίτων) με επιλογή αποστολής αιτήματος σύνδεσης ή αυτόνομης συνέχειας.
* **Μελλοντικό Extension (Γ — Federated Cross-Org Silo Link):** Για μελλοντική κοινή SaaS πλατφόρμα όπου ένας ιδιοκτήτης διατηρεί δικό του Personal Workspace (`OWNERSHIP_SILO`) ανεξάρτητα από εναλλασσόμενες εταιρείες διαχείρισης (`BUILDING_SILO`), προβλέπεται μελλοντικός read-only projection adapter (`apartment_building_links`) χωρίς cross-org SQL joins στον πυρήνα των engines.

## 11. Επιμερισμός ενοικίου και μηνιαίων κοινοχρήστων μεταξύ συγκατοίκων

### 11.1 Προεπιλεγμένη ροή ανά διαμέρισμα

Η έκδοση κοινοχρήστων έχει ως μονάδα το διαμέρισμα και λειτουργεί ανεξάρτητα από την ύπαρξη μίσθωσης ή συγκατοίκων. Ο υπολογισμός εφαρμόζει τα προφίλ, τους συντελεστές ή τις μετρήσεις της πολυκατοικίας και αποθηκεύει την ανάλυση των δαπανών που αναλογούν στο διαμέρισμα. Ο επιμερισμός μεταξύ συγκατοίκων είναι προαιρετικό δεύτερο στάδιο και ενεργοποιείται για τη συγκεκριμένη μίσθωση.

| Στάδιο | Διαχειριστής πολυκατοικίας | Ιδιοκτήτης |
|---|---|---|
| Δημιουργία διαμερίσματος | Καταχωρίζει ένα διαμέρισμα, τα προφίλ και τους συντελεστές του. Στα στοιχεία κατοίκησης καταχωρίζει, εφόσον υπάρχει, την επαφή για τα ειδοποιητήρια. | Συνδέεται με το διαμέρισμα και καταχωρίζει τα μισθωτήρια στην περιοχή «Μισθωτήρια & Ενοίκια», εφόσον τη χρησιμοποιεί. |
| Επιμερισμός μόνο ενοικίου | Συνεχίζει τη ροή κοινοχρήστων ανά διαμέρισμα. | Σε ξεχωριστά συμβόλαια καταχωρίζει το συμφωνημένο ποσό σε κάθε μίσθωση. Σε κοινό μισθωτήριο ορίζει το ποσοστό ενοικίου κάθε προσώπου στην ενότητα «Μισθωτές». |
| Έκδοση κοινοχρήστων | Εκδίδει μία κατάσταση και ένα ειδοποιητήριο ανά διαμέρισμα. Στον πίνακα κοινοχρήστων εμφανίζεται μία γραμμή για το διαμέρισμα. | Βλέπει τη σύνοψη κοινοχρήστων του διαμερίσματός του με τα υφιστάμενα δικαιώματα πρόσβασης. |
| Είσπραξη κοινοχρήστων | Καταχωρίζει μία ή περισσότερες καταβολές έναντι της ίδιας οφειλής του διαμερίσματος. Η κατάσταση δείχνει ένα συνολικό υπόλοιπο. | Χειρίζεται χωριστά τις εισπράξεις ενοικίου. Τυχόν συνεννόηση των συγκατοίκων για το ποιος θα καταβάλει το ενιαίο ποσό δεν απαιτεί επιμερισμό στην εφαρμογή. |

Η έκδοση και η είσπραξη ανά διαμέρισμα έχουν τα ίδια βήματα όταν υπάρχει επιμερισμός μόνο ενοικίου, όταν δεν υπάρχει επιμερισμός και όταν δεν υπάρχει καταχωρισμένη μίσθωση. Για παράδειγμα, ενοίκιο 600 € με ποσοστά 60/40 δίνει μερίδια 360 € και 240 €. Τα μηνιαία κοινόχρηστα των 80 € εκδίδονται ως μία οφειλή του διαμερίσματος.

#### Γαλλία — σημείωση για μελλοντική υποστήριξη

Στη γαλλική συνιδιοκτησία ο διαχειριστής (`syndic`) χρεώνει τον ιδιοκτήτη ανά ιδιοκτησία. Ο υπόχρεος προς το κτήριο μπορεί να ορίζεται αυτόματα από τον κανόνα δικαιοδοσίας. Ο εκμισθωτής χειρίζεται χωριστά τις ανακτήσιμες χρεώσεις. Για μισθώσεις με προκαταβολές, μια μελλοντική μαζική ετήσια εκκαθάριση θα μπορούσε να εισάγει την ανακτήσιμη ανάλυση ανά ιδιοκτησία από τον απολογισμό του διαχειριστή, να εφαρμόζει τα συμβατικά μερίδια και να συμψηφίζει τις προκαταβολές. Όπου επιτρέπεται και συμφωνείται πάγιο, εφαρμόζεται το ποσό της σύμβασης. Η λειτουργία είναι εκτός του τρέχοντος πλάνου. [Χρεώσεις συνιδιοκτησίας](https://www.service-public.gouv.fr/particuliers/vosdroits/F2590) · [Ανακτήσιμες μισθωτικές χρεώσεις](https://www.service-public.gouv.fr/particuliers/vosdroits/F947) · [Συγκατοίκηση](https://www.service-public.gouv.fr/particuliers/vosdroits/F34661?lang=fr)

### 11.2 Προαιρετική ροή επιμερισμού κοινοχρήστων

1. Ο διαχειριστής εκδίδει τη μηνιαία κατάσταση του διαμερίσματος με τις κανονικές γραμμές δαπάνης. Η έκδοση στο `BUILDING_SILO` ολοκληρώνεται χωρίς ανάγνωση μισθωτηρίων και κανόνων συγκατοίκων.
2. Ο ιδιοκτήτης, ή εξουσιοδοτημένος χρήστης του `OWNERSHIP_SILO`, ενεργοποιεί τον επιμερισμό στη συγκεκριμένη μίσθωση και ορίζει τις κατηγορίες, τους συμμετέχοντες και τα μερίδια. Η ανάλυση υπολογίζεται πάνω στην εκδομένη κατάσταση του διαμερίσματος. Όπου δεν υπάρχει κανόνας, η χρέωση παραμένει στο διαμέρισμα. Ένας ρητά καταχωρισμένος γενικός κανόνας κοινοχρήστων εφαρμόζεται μόνο στις κατηγορίες χωρίς ειδικό κανόνα.
3. Όταν η κατανομή αφορά τη συνεννόηση της μίσθωσης, η ανάλυση ανά συγκάτοικο παραμένει στην πλευρά του ιδιοκτήτη. Η πολυκατοικία εισπράττει έναντι του ενιαίου υπολοίπου. Τα μερίδια δεν δημιουργούν δεύτερη εισπρακτέα οφειλή για το ίδιο ποσό.
4. Η απευθείας είσπραξη από συγκεκριμένο συγκάτοικο εκ μέρους της πολυκατοικίας απαιτεί ρητή, περιορισμένη ανάθεση. Ο διαχειριστής βλέπει μόνο όσα χρειάζονται για την είσπραξη, δηλαδή πρόσωπο, ποσό, εκδομένη χρέωση και υπόλοιπο. Η ανάθεση δεν δίνει πρόσβαση στο μισθωτήριο, στους συμβατικούς κανόνες ή στις υπόλοιπες συμμετοχές. Ο παραλήπτης ειδοποίησης, ο καταβάλλων και ο υπόχρεος μπορούν να είναι διαφορετικά πρόσωπα. Η κοινή ευθύνη, όπου πράγματι έχει οριστεί, αντιστοιχεί σε ένα κοινό υπόλοιπο.

### 11.3 Κανόνες, επικύρωση και ιστορικό

- Ο πληρωτής ανήκει στη μίσθωση και μπορεί να συμμετέχει σε πολλούς κανόνες. Κάθε σύνολο κανόνων αφορά μία κατηγορία και περίοδο ισχύος και έχει κοινό τύπο υπολογισμού. Οι τιμές ορίζονται ανά συμμετέχοντα. Οι κατηγορίες δαπάνης ταυτοποιούνται από τις εκδομένες γραμμές ή από ρητή αντιστοίχιση σε σταθερά αναγνωριστικά. Οι περιγραφές δαπανών χρησιμοποιούνται για εμφάνιση.
- Στον πλήρη ποσοστιαίο επιμερισμό το άθροισμα είναι 100%. Ο υπολογισμός γίνεται σε ελάχιστες νομισματικές μονάδες με καθοριστική κατανομή του υπολοίπου στρογγυλοποίησης. Για σταθερά ποσά, η επικύρωση στην έκδοση συγκρίνει το άθροισμα με την πραγματική χρέωση. Ακάλυπτο υπόλοιπο παραμένει στο διαμέρισμα ή αποδίδεται σε ρητά δηλωμένο πληρωτή σύμφωνα με τον κανόνα. Υπέρβαση απορρίπτεται. Για πλήρη επιμερισμό ενοικίου εφαρμόζονται οι κανόνες κάλυψης του ενοικίου.
- Ελέγχονται ολόκληρο το σύνολο συμμετοχών, οι διπλοεγγραφές, οι επικαλύψεις, η ενεργή περίοδος των πληρωτών και η μοναδική εφαρμογή κανόνα σε κάθε χρέωση. Όταν περισσότερες μισθώσεις ή μεταβολές μέσα στην περίοδο κάνουν ασαφή την εφαρμογή ενός κανόνα κοινοχρήστων, η βασική οφειλή εκδίδεται και ο ιδιοκτήτης καλείται να επιλύσει την ασάφεια πριν εκδώσει ατομικά πληρωτέα ποσά.
- Η επιβεβαίωση ατομικών μεριδίων αποθηκεύει έκδοση κατάστασης, γραμμή πηγής, κανόνα, ποσό, περίοδο και πληρωτή. Επανέκδοση και διορθώσεις διατηρούν το ιστορικό και συμφωνούν με τις υπάρχουσες εισπράξεις και πιστώσεις. Η μεταβολή κανόνα επηρεάζει μελλοντικούς υπολογισμούς από την ημερομηνία ισχύος του.
- Η μετάβαση διατηρεί την υφιστάμενη συμπεριφορά των κανόνων ενοικίου και των αυτοτελών δαπανών. Οι παλιές επιλογές «Όλες οι χρεώσεις» και «Κοινόχρηστα» δεν ενεργοποιούν αυτόματα τον νέο επιμερισμό της μηνιαίας κατάστασης.

### 11.4 Φόρμα, πίνακας και ειδοποιητήρια

Η ενότητα «Μισθωτές» στη δημιουργία και επεξεργασία μίσθωσης εμφανίζει ονοματεπώνυμο, προαιρετικό email και τηλέφωνο, και ποσοστό ενοικίου ανά μισθωτή. Ένας μισθωτής έχει 100%. Για περισσότερους, το άθροισμα των θετικών ποσοστών είναι ακριβώς 100%. Τα «Ίσα μερίδια» μοιράζουν το σύνολο, για παράδειγμα 33,33%, 33,33% και 33,34%. Το API αποθηκεύει τη σύνθεση ως ενιαία αλλαγή στην ίδια συναλλαγή με τη μίσθωση. Οι υπάρχοντες αναλυτικοί κανόνες παραμένουν διαθέσιμοι για τις περιόδους που κάλυπταν. Μια νέα σύνθεση λήγει τους παλιούς κανόνες από την ημερομηνία ισχύος, εφόσον το επιτρέπουν οι ήδη εκδομένες χρεώσεις.

Η κύρια ενότητα του μισθωτηρίου συγκεντρώνει τις ημερομηνίες έναρξης και λήξης, το μηνιαίο ενοίκιο, την εγγύηση, το νόμισμα, τον κύκλο και την αναλογία χρέωσης και την ημέρα πληρωμής. Η αποθήκευση διακρίνει τη διόρθωση της εγγραφής από την τροποποίηση της ίδιας συμφωνίας. Η παράταση της λήξης καταχωρίζεται από την ίδια φόρμα επεξεργασίας. Η νέα μίσθωση καταχωρίζει χωριστή σύμβαση. Η αλλαγή του ενοικίου μπορεί να καταχωριστεί ως νέος όρος της ίδιας σύμβασης από τη συμφωνημένη ημερομηνία. [Ροή αποθήκευσης και ιστορικό δηλώσεων](#13-αλλαγές-μίσθωσης-και-υπενθυμίσεις-δηλώσεων)

Στην επεξεργασία, κάθε μισθωτής εμφανίζεται αρχικά με όνομα και ποσοστό. Η ανάπτυξη της γραμμής εμφανίζει τα πεδία διόρθωσης. Σύνθεση που συνδέεται με εκδομένη κάλυψη ή έχει ήδη μεταγενέστερο διάστημα ισχύος επιτρέπει στη φόρμα διόρθωση στοιχείων επικοινωνίας. Η διαγραφή διαθέσιμης εγγραφής χρησιμοποιείται για διόρθωση, εφόσον παραμένει τουλάχιστον ένας μισθωτής και η διαγραφή δεν θίγει συνδεδεμένα δεδομένα. Το «Ιστορικό μισθωτών» εμφανίζει τις προηγούμενες συμμετοχές. Στην είσπραξη, ο καταλογισμός παραμένει στην επιλεγμένη οφειλή και το όνομα του καταβάλλοντος καταγράφεται ως πληροφορία της πληρωμής.

Ο βασικός πίνακας έχει μία γραμμή ανά διαμέρισμα. Για 80 € συνολικά, με θέρμανση 50 € επιμερισμένη 70/30 και καθαριότητα 30 € χωρίς επιμερισμό, η ανάλυση είναι **30 € ενιαία χρέωση, 35 € μερίδιο Α και 15 € μερίδιο Β**. Η ανάπτυξη της γραμμής δείχνει τα μερίδια μόνο στο εξουσιοδοτημένο κοινό. Οι υπογραμμές αναλύουν το σύνολο των 80 € και δεν προστίθενται ξανά σε αυτό.

Όταν εκδίδεται ατομικό ειδοποιητήριο, το ίδιο έγγραφο εμφανίζει «Χρέωση διαμερίσματος», «Χρέωση ενοίκου» και σαφές «Πληρωτέο από εσάς». Το ενιαίο ποσό του διαμερίσματος εμφανίζεται ενημερωτικά, εκτός αν η εξόφλησή του ζητείται ρητά από τον παραλήπτη. Κοινή χρέωση χωρίς επιμερισμό δεν υποδηλώνει ίσα μερίδια. Στη βασική ροή αρκεί το ενιαίο ειδοποιητήριο του διαμερίσματος.

## 12. Έλεγχος ιστορικού ενοικίων

### 12.1 Σκοπός και πρόσβαση

Ο **Έλεγχος ιστορικού ενοικίων** συμφωνεί τις χρεώσεις και τα υπόλοιπα μιας συγκεκριμένης μίσθωσης πριν αρχίσει ή συνεχιστεί η αυτόματη έκδοση. Χρησιμοποιείται, για παράδειγμα, όταν καταχωρίζεται σήμερα μίσθωση που ξεκίνησε παλαιότερα, όταν λείπουν χρεώσεις από προηγούμενες περιόδους ή όταν χρειάζεται να αποτυπωθεί ιστορικό υπόλοιπο που έχει ήδη διευθετηθεί εκτός εφαρμογής. Ο εξουσιοδοτημένος χρήστης ανοίγει τη φόρμα από τη γραμμή της μίσθωσης στα **Μισθωτήρια**. Η προεπισκόπηση και η επιβεβαίωση απαιτούν δικαίωμα εγγραφής στη συγκεκριμένη μίσθωση στο `OWNERSHIP_SILO`.

### 12.2 Προεπισκόπηση, κύκλοι και προέλευση των ποσών

1. Τα **Από** και **Έως και** ορίζουν δύο ημερομηνίες που περιλαμβάνονται στο διάστημα. Η εφαρμογή δείχνει κάθε ολόκληρο κύκλο χρέωσης που τέμνει το διάστημα. Σε μηνιαία μίσθωση, η επιλογή 01/06–29/12 περιλαμβάνει τους επτά κύκλους Ιουνίου έως Δεκεμβρίου και εμφανίζει τον τελευταίο έως 31/12.
2. Η **Προεπισκόπηση** υπολογίζει ξανά τους κύκλους, εμφανίζει το διάστημα και το πλήθος τους και αφήνει το καθολικό ανέπαφο. Με τις ίδιες επιλογές και τα ίδια αποθηκευμένα στοιχεία, εμφανίζονται τα ίδια αποτελέσματα ακόμη και σε κύκλους **Προς έκδοση**. Η ένδειξη **Έχει εκδοθεί** χρησιμοποιεί την ήδη αποθηκευμένη χρέωση και τα μερίδιά της. Η ένδειξη **Προς έκδοση** χρησιμοποιεί τους ιστορικούς όρους και τους πληρωτές ή κανόνες επιμερισμού που ίσχυαν στον κύκλο.
3. Αναπτύσσοντας το έτος και τη γραμμή ενός κύκλου εμφανίζονται τα μερίδια, οι κατανομές πληρωμών, οι τακτοποιήσεις και τα υπόλοιπα ανά πληρωτή. Δύο γραμμές με το ίδιο εμφανιζόμενο όνομα μπορούν να προκύψουν από διαφορετικές εγγραφές πληρωτή ή αλλαγή κανόνα μέσα στον κύκλο. Για να εξακριβωθεί αν άλλαξε μισθωτής, ελέγχονται το ιστορικό μισθωτών, οι ημερομηνίες ισχύος και οι κανόνες της μίσθωσης. Για παράδειγμα, τα 270,97 € και 29,03 € μπορούν να προκύψουν από επιμερισμό χρέωσης 300 € σε 28 και 3 ημέρες μήνα 31 ημερών.

Τα σύνολα αφορούν τη συγκεκριμένη μίσθωση, τους εμφανιζόμενους κύκλους και το αντίστοιχο νόμισμα.

| Πεδίο | Τι δείχνει |
|---|---|
| Χρεώσεις | Το άθροισμα των εκδομένων και προς έκδοση χρεώσεων. |
| Επιβεβαιωμένες πληρωμές | Τα επιβεβαιωμένα ποσά πληρωμών που έχουν κατανεμηθεί στους κύκλους. |
| Εκκρεμείς πληρωμές | Τα κατανεμημένα ποσά που περιμένουν έλεγχο. Μειώνουν το υπόλοιπο όταν επιβεβαιωθούν. |
| Υφιστάμενες τακτοποιήσεις | Το καθαρό ποσό των ήδη καταχωρισμένων τακτοποιήσεων και των πιστώσεων που έχουν εφαρμοστεί στις χρεώσεις. |
| Προτεινόμενη τακτοποίηση | Το θετικό υπόλοιπο που θα κλείσει για τους επιλεγμένους κύκλους ή πληρωτές εφόσον γίνει επιβεβαίωση. |
| Ανοιχτό υπόλοιπο μετά την τακτοποίηση | Το άθροισμα των θετικών υπολοίπων που θα συνεχίσουν να οφείλονται μετά τις προτεινόμενες τακτοποιήσεις. |
| Πίστωση | Το άθροισμα των πλεονασμάτων ανά γραμμή πληρωτή στους εμφανιζόμενους κύκλους, όταν οι επιβεβαιωμένες πληρωμές και τα ήδη εφαρμοσμένα ποσά υπερβαίνουν τη χρέωση. |
| Μη κατανεμημένες χρεώσεις | Η διαφορά ανάμεσα στις χρεώσεις και στο άθροισμα των μεριδίων. Μηδέν σημαίνει πλήρη κατανομή. |
| Νέες εισπράξεις | Πάντα μηδέν στη φόρμα ιστορικού. Οι πραγματικές εισπράξεις καταχωρίζονται από τις **Πληρωμές**. |

### 12.3 Επιλογή και καταχώριση τακτοποιήσεων

Η **Προεπισκόπηση** υπολογίζει τη χρέωση που λείπει και τη δείχνει ως **Προς έκδοση**. Η **Επιβεβαίωση ιστορικού** δημιουργεί την εγγραφή χρέωσης του παρελθόντος ενοικίου. Από τη στιγμή της έκδοσης, η χρέωση μπορεί:

- Να **εξοφληθεί με καταχωρισμένη πληρωμή**. Με μερική πληρωμή παραμένει ανεξόφλητο μόνο το υπόλοιπο.
- Να **κλείσει με ιστορική τακτοποίηση**, αν το υπόλοιπο είχε ήδη διευθετηθεί εκτός εφαρμογής. Η τακτοποίηση μπορεί να καταχωριστεί στην ίδια επιβεβαίωση που εκδίδει τη χρέωση.
- Να **παραμείνει ανεξόφλητη** και να εμφανίζεται στο ανοιχτό υπόλοιπο που βλέπει ο ιδιοκτήτης.

- **Έκδοση με ανοιχτό υπόλοιπο.** Άφησε **Χωρίς αυτόματη τακτοποίηση** και τα τετράγωνα κενά. Η επιβεβαίωση εκδίδει όποιες επιλέξιμες χρεώσεις λείπουν και αφήνει ανεξόφλητα τα αντίστοιχα υπόλοιπα.
- **Μαζική τακτοποίηση.** Το μενού **Μαζική τακτοποίηση έως και τον κύκλο** προτείνει να κλείσουν όλα τα επιλέξιμα θετικά υπόλοιπα της προεπισκόπησης μέχρι και τον επιλεγμένο κύκλο.
- **Μεμονωμένη τακτοποίηση.** Με **Χωρίς αυτόματη τακτοποίηση**, άνοιξε την περίοδο χρέωσης και τσέκαρε τη γραμμή στη στήλη **Τακτοποίηση υπολοίπου**. Το τετράγωνο εμφανίζεται μόνο σε επιλέξιμες γραμμές με θετικό υπόλοιπο. Η επιλογή καλύπτει ολόκληρο το υπόλοιπο της συγκεκριμένης γραμμής.
- Μετά από αλλαγή επιλογής, πάτησε πάλι **Προεπισκόπηση**. Έλεγξε ανά πληρωτή την **Προτεινόμενη τακτοποίηση** και το **Υπόλοιπο μετά**. Για δύο ανοιχτές γραμμές 270,97 € και 29,03 €, η επιλογή μόνο της πρώτης προτείνει τακτοποίηση 270,97 € και αφήνει ανοιχτά 29,03 €.
- Με την **Επιβεβαίωση ιστορικού** εκδίδονται οι χρεώσεις που λείπουν και αποθηκεύονται οι επιλεγμένες ιστορικές τακτοποιήσεις στην ίδια συναλλαγή με την ενημέρωση της αυτόματης κάλυψης. Οι υφιστάμενες πληρωμές παραμένουν καταχωρισμένες. Η τακτοποίηση εμφανίζεται στην καρτέλα **Ενοίκια → Χρεώσεις ενοικίου**, στη στήλη **Τακτοποιήσεις** της αντίστοιχης περιόδου, και στον επόμενο έλεγχο στις **Υφιστάμενες τακτοποιήσεις**.

Η ιστορική τακτοποίηση κλείνει ήδη διευθετημένο υπόλοιπο χωρίς είσπραξη. Εκκρεμείς πληρωμές ελέγχονται από τη ροή πληρωμών. Κύκλος με ασυνεπείς όρους ή ελλιπή κατανομή εμφανίζει την αιτία στην προεπισκόπηση και η επιβεβαίωση απαιτεί πλήρη, εκδόσιμα δεδομένα. Ο διακομιστής επανελέγχει την προεπισκόπηση πριν από την εγγραφή. Αν τα δεδομένα έχουν αλλάξει, η φόρμα ζητά νέο έλεγχο.

**Παράδειγμα πριν και μετά την επιβεβαίωση.** Στην προεπισκόπηση ο κύκλος του Δεκεμβρίου 2026 εμφανίζεται **Προς έκδοση** με χρέωση 300 €. Αν επιβεβαιώσεις με τα κουτάκια τακτοποίησης κενά, δημιουργείται η εγγραφή χρέωσης στην οποία θα συνδεθούν οι εισπράξεις. Η επιβεβαίωση σε επιστρέφει στη λίστα μισθωτηρίων, όπου συνεχίζεις να βλέπεις την ίδια σύμβαση. Για να δεις τη νέα εγγραφή, επίλεξε **Δεκέμβριος 2026** στον επιλογέα περιόδου και άνοιξε **Ενοίκια → Χρεώσεις ενοικίου**. Εκεί εμφανίζεται η χρέωση των 300 € και, εφόσον δεν έχει καταχωριστεί πληρωμή ή εφαρμοστεί πίστωση, ανοιχτό υπόλοιπο 300 €. Όταν εισπράξεις τα χρήματα, καταχώρισε την πληρωμή έναντι αυτής της οφειλής.

Για άμεσο έλεγχο, άνοιξε ξανά το ιστορικό για το ίδιο διάστημα. Ο Δεκέμβριος πρέπει πλέον να δείχνει **Έχει εκδοθεί**. Οι κύκλοι που είχαν ήδη εκδοθεί διατηρούν τις υπάρχουσες εγγραφές τους. Χωρίς επιλογή τακτοποίησης, τα υπόλοιπά τους παραμένουν ίδια. Αν μετά από μήνυμα επιτυχίας ο Δεκέμβριος εξακολουθεί να εμφανίζεται **Προς έκδοση** στο ίδιο διάστημα, χρειάζεται έλεγχος της καταχώρισης.

### 12.4 Ισχύς όρου, κάλυψη και αυτόματη έκδοση

Η **ισχύς του όρου** ορίζει πότε εφαρμόζονται το ποσό και οι κανόνες του μισθώματος. Η **κάλυψη αυτόματης έκδοσης** ορίζει για ποιες περιόδους επιτρέπεται η αυτόματη δημιουργία χρεώσεων που λείπουν. **Σε αναμονή** σημαίνει ότι ο όρος δεν έχει ακόμη εγκεκριμένο διάστημα αυτόματης κάλυψης. Η **Νέα κάλυψη αυτόματης έκδοσης** στην προεπισκόπηση δείχνει ποιο διάστημα θα αποθηκευτεί με την επιβεβαίωση.

Για παράδειγμα, ένας όρος ορίζει 300 € μηνιαίως από 01/06/2026 χωρίς ημερομηνία λήξης. Αν ελεγχθούν όλοι οι κύκλοι από τον Ιούνιο έως τον τελευταίο κύκλο που μπορεί ήδη να εκδοθεί, η επιβεβαίωση μπορεί να εγκρίνει κάλυψη από **01/06/2026 – Αορίστου**. Τα δύο διαστήματα έχουν τότε ίδιες ημερομηνίες για διαφορετικό λόγο. Οι ημερομηνίες του όρου περιγράφουν τη συμφωνία και οι ημερομηνίες της κάλυψης επιτρέπουν την αυτόματη έκδοση μέσα σε αυτήν. Έλεγχος που σταματά πριν από τον τελευταίο εκδόσιμο κύκλο μπορεί να εγκρίνει μόνο πεπερασμένο διάστημα, οπότε οι ημερομηνίες διαφέρουν.

Ο προγραμματισμένος έλεγχος εκδίδει μόνο χρεώσεις που λείπουν, καλύπτονται από εγκεκριμένο όρο και έχουν φτάσει στην ημερομηνία έκδοσής τους. Ο προεπιλεγμένος ελληνικός κανόνας ορίζει έκδοση στην αρχή του κύκλου. Όταν ο έλεγχος έχει ενεργοποιηθεί με `ENABLE_RENT_BILLING_SCHEDULER`, εκτελείται στην εκκίνηση της εφαρμογής και κατόπιν ανά ώρα από προεπιλογή. Το διάστημα ρυθμίζεται με `RENT_BILLING_SCHEDULER_INTERVAL_SECONDS`.

[Σχεδιασμός και συμβάσεις διαχείρισης ενοικίων](RENT_MANAGEMENT.md)


## 13. Αλλαγές μίσθωσης και υπενθυμίσεις δηλώσεων

### 13.1 Μία φόρμα και επιλογές κατά την αποθήκευση

Οι απλές αλλαγές στοιχείων επικοινωνίας και σημειώσεων αποθηκεύονται από την ίδια φόρμα. Για συμβατικά πεδία η σύνοψη ζητά την πρόθεση του χρήστη και δείχνει τις διαθέσιμες επιλογές ανάλογα με τη μεταβολή. Η διόρθωση εφαρμόζεται στον υπάρχοντα όρο. Η τροποποίηση ισχύει από την επιλεγμένη ημερομηνία. Η παράταση μεταβάλλει τη λήξη. Η λύση οδηγεί στην υπάρχουσα οικονομική εκκαθάριση και μια χωριστή σύμβαση στη φόρμα νέας μίσθωσης. Η προεπισκόπηση δείχνει τις επιπτώσεις στις ήδη εκδομένες χρεώσεις πριν από την εγγραφή.

| Μεταβολή | Επιλογές στην αποθήκευση |
|---|---|
| Το μηνιαίο ενοίκιο αλλάζει από 300 € σε 330 € | **Διόρθωση καταχώρισης** αν το ποσό ήταν λάθος ή **Τροποποίηση συμφωνίας** αν συμφωνήθηκε νέο ποσό στην ίδια μίσθωση. Για χωριστή συμφωνία, η **Νέα μίσθωση** ανοίγει τη φόρμα με προσυμπληρωμένο ακίνητο, ποσό και νόμισμα. |
| Συμπληρώνεται προηγουμένως κενή ημερομηνία λήξης | **Διόρθωση καταχώρισης** για παράλειψη, **Τροποποίηση συμφωνίας** για νέα συμφωνημένη λήξη, ή **Λύση μίσθωσης** για τερματισμό. |
| Μετατίθεται αργότερα μόνο η υπάρχουσα λήξη | Διατίθεται και **Παράταση μίσθωσης**. |

### 13.2 Κανόνες myAADE και αποθήκευση

Το ελληνικό Country Pack στο `app/countries/gr.json` περιέχει την ενότητα `lease_filing`. Ο πρώτος εφαρμοστέος κανόνας συνδυάζει την πρόθεση με τα πεδία που πράγματι μεταβλήθηκαν. Καλύπτει τροποποιητική δήλωση για αλλαγή του μισθώματος, νέα δήλωση όπου εφαρμόζεται για στοιχεία μισθωτή, απλή παράταση σύμφωνα με την Α.1139/2020, αρχική δήλωση και δήλωση λύσης. Χωρίς τεκμηριωμένο κανόνα, εμφανίζεται προτροπή ελέγχου. Η υποβολή πραγματοποιείται στην αρμόδια αρχή. [ΑΑΔΕ — Μισθωτήρια ακινήτων](https://aade.gr/polites/eisodima/misthotiria-akiniton)

Στο παράδειγμα των 330 €, η **Τροποποίηση συμφωνίας** από 01/01/2027 κρατά τον προηγούμενο όρο των 300 € για τη δική του περίοδο, καταγράφει τον νέο όρο και προτείνει **Τροποποιητική δήλωση μίσθωσης** με προαιρετική υπενθύμιση. Αν αλλάζουν μαζί το μίσθωμα και η λήξη, ο κανόνας αξιολογεί τη συνολική αλλαγή. Για απλή παράταση που καλύπτεται από τον ελληνικό κανόνα, η σύνοψη δείχνει ότι δεν απαιτείται νέα υποβολή.

Η επιβεβαίωση αποθηκεύει την αλλαγή, τις προηγούμενες και τις νέες τιμές, την ημερομηνία ισχύος, την έκδοση κανόνα και την επιλογή υπενθύμισης στην ίδια συναλλαγή. Η αρχική δήλωση και η δήλωση λύσης μπορούν επίσης να αποκτήσουν υπενθύμιση από τις αντίστοιχες φόρμες. Τα γεγονότα `lease.filing_history` είναι αμετάβλητα. Κάθε ολοκλήρωση ή αλλαγή χαρακτηρισμού προσθέτει νέα εγγραφή για το ίδιο αναγνωριστικό αλλαγής.

### 13.3 Επισκόπηση, ολοκλήρωση και διόρθωση χαρακτηρισμού

Οι **Εκκρεμείς ενέργειες μισθώσεων** στην Επισκόπηση του ιδιοκτήτη αφορούν τις μισθώσεις του επιλεγμένου κτιρίου στις οποίες υπάρχει δικαίωμα εγγραφής. Εμφανίζονται ανεξάρτητα από τον επιλεγμένο μήνα. Το πάτημα ανοίγει τη φόρμα του μισθωτηρίου με ανοιχτό το **Ιστορικό αλλαγών και δηλώσεων** και εστίαση στη συγκεκριμένη γραμμή. Η **Ημερομηνία ολοκλήρωσης** προεπιλέγεται στην τρέχουσα τοπική ημερομηνία του ακινήτου και μπορεί να διορθωθεί πριν επιλεγεί **Η ενέργεια ολοκληρώθηκε**. Τότε καταγράφεται η δηλωμένη ημερομηνία και η υπενθύμιση παύει να εμφανίζεται στην Επισκόπηση.

Η **Καταχώριση ως διόρθωση** χρησιμοποιείται όταν είχε επιλεγεί κατά λάθος τροποποίηση ή παράταση. Αλλάζει τον χαρακτηρισμό της γραμμής και κλείνει την υπενθύμιση που εκκρεμεί. Αν είχε καταγραφεί ολοκλήρωση, διατηρείται η αρχική ημερομηνία και εμφανίζεται εκκρεμότητα ελέγχου. Με την επιλογή **Ο έλεγχος ολοκληρώθηκε** καταγράφεται χωριστά και η ημερομηνία του ελέγχου. Αλλαγή στο ποσό ή στην ημερομηνία ισχύος περνά από τη φόρμα μίσθωσης και τον έλεγχο των εκδομένων χρεώσεων.
