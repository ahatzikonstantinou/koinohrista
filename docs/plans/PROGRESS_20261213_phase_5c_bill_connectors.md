# PROGRESS.md — Φάση 5C: Pluggable Portal & Email Connectors

> **Επιλεγμένη Αρχιτεκτονική:** Ελαφρύ `asyncio` background task στο FastAPI `lifespan` (flag `ENABLE_BILL_CONNECTOR_SCHEDULER`, `False` στα tests) με σειριακή εκτέλεση (`Semaphore(1)`) μέσω `asyncio.to_thread()` και αυτόνομη συνάρτηση `run_due_connector_polls(...)`. Υποχρεωτικό SSRF/redirect guard (`ipaddress` + DNS resolution) σε `IMAP4_SSL` και `httpx`, country-aware connectors (`supported_countries`), credential masking στο API/UI, manual `POST .../sync` με 15m cooldown και υποχρεωτικό audit logging στο `iam_audit_logs`.
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (7 Ατομικά Βήματα)

### - [ ] Βήμα 1: `BaseBillConnector`, SSRF/Redirect Guard & Country-Aware Registry `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)]` | Αιτιολόγηση επιλογής: Καθαρό interface, `ipaddress` DNS guard και registry φιλτραρίσματος ανά χώρα
- **Αρχεία:** `app/plugins/__init__.py`, `app/plugins/bill_connectors/__init__.py`, `app/plugins/bill_connectors/base.py`, `app/plugins/bill_connectors/ssrf.py`, `tests/test_bill_connectors_base.py`
- **Τι θα γίνει:**
  - Δημιουργία `ssrf.py`: `validate_public_host(host, port)` με `socket.getaddrinfo()` + `ipaddress.ip_address()` (αποκλεισμός private, loopback, link-local, multicast, reserved, unspecified) και ασφαλές `httpx` redirect event hook (`timeout=15.0`).
  - Δημιουργία `base.py`: `ConnectorResult` dataclass (`status`, `external_bill_id`, `attachments`, `error_message`), `BaseBillConnector` ABC με `provider_code`, `supported_countries: tuple[str, ...]`, `fetch_bills(...)` και `mask_config(...)`.
  - Δημιουργία `bill_connectors/__init__.py`: registry & `list_connectors_for_country(country_code)`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_bill_connectors_base.py -v`

### - [ ] Βήμα 2: Portal Connectors (`gr_dei_common`, `gr_eydap_common`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)]` | Αιτιολόγηση επιλογής: Υλοποίηση 2 pure-`httpx` connectors με anti-CAPTCHA/WAF detection και mock tests
- **Αρχεία:** `app/plugins/bill_connectors/gr_dei_common.py`, `app/plugins/bill_connectors/gr_eydap_common.py`, `tests/test_bill_connectors_portals.py`
- **Τι θα γίνει:**
  - `gr_dei_common`: `supported_countries = ("GR",)`, validation 12ψήφιου Αρ. Συμβολαίου, `httpx` client με SSRF/redirect guard (`timeout=15.0`), ανίχνευση CAPTCHA/WAF (`blocked_captcha`), `mask_config` (π.χ. `1234********`).
  - `gr_eydap_common`: `supported_countries = ("GR",)`, validation 7 πρώτων ψηφίων Α.Μ., `httpx` client με SSRF/redirect guard (`timeout=15.0`), ανίχνευση CAPTCHA/WAF, `mask_config`.
  - Εγγραφή και των δύο στο `bill_connectors/__init__.py` registry.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_bill_connectors_portals.py -v`

### - [ ] Βήμα 3: `email_imap` Connector (`IMAP4_SSL` + Pipeline 5B) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)]` | Αιτιολόγηση επιλογής: Ασφαλής IMAP4_SSL σύνδεση, pre-download size check `<= 5 MB` και unit tests
- **Αρχεία:** `app/plugins/bill_connectors/email_imap.py`, `tests/test_bill_connectors_imap.py`
- **Τι θα γίνει:**
  - `email_imap`: `supported_countries = ("*",)`, υποχρεωτικό `validate_public_host()` πριν από `imaplib.IMAP4_SSL` με `ssl.create_default_context()` και timeout `15.0`.
  - Έλεγχος `RFC822.SIZE` / `BODYSTRUCTURE` πριν τη λήψη attachments (`<= 5 MB`), εξαγωγή PDF/εικόνων και επιστροφή τους ως `ConnectorResult` για δρομολόγηση στο `IngestionService` (magic bytes, SHA-256 dedup, 2-Tier parsing → `pending_review`).
  - `mask_config` (π.χ. `****@domain.com`, ποτέ password).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_bill_connectors_imap.py -v`

### - [ ] Βήμα 4: `SupplyAccountService` & `run_due_connector_polls(...)` `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)]` | Αιτιολόγηση επιλογής: State machine auto-pause, κρυπτογράφηση `FieldCryptoService`, audit logs, cooldown & testable polling
- **Αρχεία:** `app/services/supply_account_service.py`, `tests/test_supply_account_service.py`
- **Τι θα γίνει:**
  - CRUD για `UtilitySupplyAccount` με κρυπτογράφηση `identifier_config_enc` μέσω `FieldCryptoService`, country validation μέσω `CountryRegistry` και υποχρεωτικό audit logging (`iam_audit_logs` για `create`, `update`, `unpause`, `manual_sync`).
  - `sync_supply_account(...)`: έλεγχος 15m cooldown (`HTTP 429`), εκτέλεση connector, προώθηση attachments στο `IngestionService`, ενημέρωση `last_status` / `consecutive_failures` (auto-pause στα 5 ή σε `blocked_captcha`) και στοχευμένη ειδοποίηση ανά Silo (`notify_target_role`/`notify_user_id`).
  - Αυτόνομη συνάρτηση `run_due_connector_polls(session_factory, ...)` για ντετερμινιστικό έλεγχο ώριμων λογαριασμών (`last_checked_at + polling_interval_hours + jitter <= now`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_supply_account_service.py -v`

### - [ ] Βήμα 5: API Endpoints & Lifespan Scheduler `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)]` | Αιτιολόγηση επιλογής: Standard FastAPI `def` endpoints, masked schemas και `asyncio` lifespan task
- **Αρχεία:** `app/schemas/ingestion.py`, `app/routers/ingestion.py`, `app/main.py`, `tests/test_supply_accounts_api.py`
- **Τι θα γίνει:**
  - `GET /api/v2/ingestion/connectors` (προαιρετικό `building_id` για country filtering).
  - `GET/POST /api/v2/ingestion/supply-accounts`, `PATCH/DELETE /api/v2/ingestion/supply-accounts/{account_uuid}` (επιστροφή μόνο `masked_config`, ποτέ plaintext).
  - `POST /api/v2/ingestion/supply-accounts/{account_uuid}/sync` (15m cooldown → `429`) & `POST .../unpause`.
  - Στο `app/main.py` (`lifespan`): εκκίνηση `asyncio.create_task` μόνο όταν `ENABLE_BILL_CONNECTOR_SCHEDULER=true` (`False` στα tests), εκτέλεση `run_due_connector_polls` με `Semaphore(1)` μέσω `asyncio.to_thread()`, καθαρή ακύρωση στο shutdown.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_supply_accounts_api.py -v`

### - [ ] Βήμα 6: Frontend UI Παροχών & i18n (`el.json`/`en.json`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)]` | Αιτιολόγηση επιλογής: Vanilla JS UI στο `ingestion.js` με country-aware επιλογέα, masked preview & Table-to-Card
- **Αρχεία:** `app/frontend/js/views/ingestion.js`, `app/frontend/js/views/_ingestion_renderers.js`, `app/frontend/locales/el.json`, `app/frontend/locales/en.json`
- **Τι θα γίνει:**
  - Προσθήκη ενότητας «Συνδεδεμένες Παροχές» στο `ingestion.js`: λίστα παροχών (Table-to-Card `<768px`) με `masked_config`, status badge (`ok`, `blocked_captcha`, `disabled`), κουμπί «Έλεγχος Τώρα» (`POST .../sync`) και «Επανενεργοποίηση» (`POST .../unpause`).
  - Modal/form προσθήκης παροχής που φέρνει μόνο τους connectors της χώρας του κτηρίου (`GET /connectors?building_id=...` — Zero Dead UI).
  - Πλήρης συγχρονισμός κλειδιών i18n σε `el.json` και `en.json`.
- **Επαλήθευση:** Έλεγχος φόρτωσης `/`, αλλαγής κτηρίου/χώρας, δημιουργίας/sync παροχής και mobile layout.

### - [ ] Βήμα 7: Τελική Επαλήθευση & Ενημέρωση `ARCHITECTURE.md` `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)]` | Αιτιολόγηση επιλογής: Πλήρης εκτέλεση test suite και συγχρονισμός χάρτη αρχιτεκτονικής
- **Αρχεία:** `ARCHITECTURE.md`
- **Τι θα γίνει:**
  - Εκτέλεση πλήρους suite: `python3.10.exe -m pytest -v`.
  - Ενημέρωση `ARCHITECTURE.md` με τα νέα αρχεία (`app/plugins/bill_connectors/`, `app/services/supply_account_service.py`) και τα νέα endpoints.
- **Επαλήθευση:** `python3.10.exe -m pytest -v` (100% pass).

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο).
- **Επόμενο βήμα:** Βήμα 1 (`app/plugins/bill_connectors/{base.py,ssrf.py,__init__.py}`, `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)]` — `BaseBillConnector`, SSRF/Redirect Guard & Country-Aware Registry).
