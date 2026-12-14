# PROGRESS.md — Κύμα 1 · Φάση 3B: Roundtrip Excel Export/Import, Smart Import, Personal ODS Converter & PDF Alignment

> **Αρχειοθετημένο Αντίγραφο Πλάνου:** `2026-12-12` (αμετάβλητο ιστορικό).
>
> **Επιλεγμένη Αρχιτεκτονική:** Καθαρή clean-slate v2 σχεδίαση με **0 technical debt**: (1) Κοινό `WorkbookBundle` ενδιάμεσο μοντέλο με ανθρώπινα φυσικά κλειδιά (`Οδός`, `Διαμέρισμα`, `Ημερομηνία`), (2) **Core App (2 γενικά modes μόνο)**: Silo-Scoped Human-Readable Roundtrip Export/Import (`.xlsx` με παραμετροποιήσιμο `ExcelTheme` & `append_upsert | replace_scope` μέσω Repositories + Engines + `IamAuditLog`) και **Smart Import** (deterministic rule-based heuristic mapper με Dry-Run Preview & user mapping overrides, 100% FOSS/offline), (3) **Απομονωμένο one-off CLI script** (`scripts/convert_personal_ods.py`) εκτός `app/` που μετατρέπει το `single_file.ods` σε Canonical `.xlsx` **και** υποστηρίζει απευθείας import μέσω Repositories + parity verification, (4) Clean-slate `app/pdf_generator.py` + ευθυγράμμιση `templates/pdf/` & v2 `data_io` endpoints με `SiloPolicyEngine` + `public_uuid` και πλήρη θωράκιση ασφαλείας (Zip Bomb, Formula Injection, IBAN masking/roundtrip, Zero Enumeration, Dry-Run TTL).

---

## Πλάνο Υλοποίησης (8 Ατομικά Βήματα)

### - [ ] Βήμα 1: Canonical Workbook Schema & Unified Spreadsheet Reader `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Καθαρά pure dataclasses και FOSS parsers (.xlsx/.ods/.xls) χωρίς DB transactions ή πολύπλοκο state.`
- **Αρχεία:** `app/importer/schema.py`, `app/importer/readers.py`, `tests/test_importer_readers.py`
- **Τι θα γίνει:**
  - Δημιουργία pure frozen dataclasses στο `app/importer/schema.py`: `WorkbookBundle`, `BuildingRow`, `ApartmentRow`, `OwnerRow`, `AllocationShareRow`, `LeaseRow`, `ExpenseBillRow`, `PaymentRow`, `OilPurchaseRow`, `OilTankBalanceRow`, `CarryoverRow`, καθώς και DTOs προεπισκόπησης (`ImportPreview`, `SheetMappingPreview`, `ColumnMappingSuggestion`, `ImportWarning`, `ImportCommitResult`).
  - Ορισμός των σταθερών ονομάτων των 8 human-readable φύλλων (`CANONICAL_SHEETS`) και του `_koinohrista_meta` (`schema_version`).
  - Υλοποίηση `app/importer/readers.py` με κοινό API ανάγνωσης `.xlsx` (`openpyxl`), `.ods` (`odfpy`) και `.xls` (`xlrd`) σε normalized 2D cell grids, μαζί με parsers ελληνικών/αγγλικών τύπων (`parse_decimal_cell`, `parse_date_cell`, `parse_bool_cell`) που αγνοούν σφάλματα υπολογιστικού φύλλου (`#DIV/0!`, `#VALUE!`, `#REF!`, `#N/A`).
  - **DoS / Zip Bomb Guard:** Έλεγχος πριν το άνοιγμα `.xlsx`/`.ods` για μέγιστο μέγεθος αρχείου (`<= 10MB`), μέγιστο αποσυμπιεσμένο μέγεθος ZIP (`<= 50MB`) και όριο γραμμών ανά φύλλο (`<= 5.000` γραμμές) για προστασία της RAM του Raspberry Pi 4.
  - Στοχευμένα unit tests στο `tests/test_importer_readers.py` (συμπεριλαμβανομένων Zip Bomb / max-rows guards).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_importer_readers.py -v`

### - [ ] Βήμα 2: Human-Readable Roundtrip Excel Exporter & Configurable Themes `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Καθαρή μετατροπή v2 domain records σε styled openpyxl workbook με JSON-serializable themes και Silo-scoped φιλτράρισμα.`
- **Αρχεία:** `app/exporter/__init__.py`, `app/exporter/_styles.py`, `app/exporter/excel_exporter.py`, `tests/test_excel_exporter.py`
- **Τι θα γίνει:**
  - Υλοποίηση `app/exporter/_styles.py`: JSON-serializable `ExcelTheme` dataclass με **αυστηρό 6-ψήφιο HEX validation (`^#[0-9A-Fa-f]{6}$`)** ώστε η `openpyxl` να μην πετάει `ValueError`, 4 built-in presets (`corporate_navy`, `emerald_clean`, `warm_minimal`, `high_contrast`) + υποστήριξη custom admin theme.
  - Υλοποίηση `ExcelExporter` (`export_organization_to_xlsx` με `ExportScope` ανά Silo/κτήριο/διαμέρισμα/ενότητα & `export_bundle_to_xlsx`) που παράγει επαγγελματικό `.xlsx` με 8 καθαρά φύλλα + κρυφό `_koinohrista_meta`, zebra striping, borders, AutoFilter, Freeze Panes, χρωματιστά tabs, Print Page Setup, auto-fit πλάτη και dropdown validations.
  - **Security Guardrails κατά το Export:**
    - **Masked IBAN / ΑΦΜ:** Ποτέ plain-text IBAN ή ΑΦΜ στο Excel — πάντα masked (π.χ. `GR16 **** **** 1234`).
    - **Formula Injection Sanitization:** Κάθε string που ξεκινά από `=`, `+`, `-`, `@` (ή `\t`, `\r`) προτάσσεται με `'` ώστε να μην εκτελείται ως φόρμουλα στο Excel/Calc.
  - Στοχευμένα tests στο `tests/test_excel_exporter.py` (συμπεριλαμβανομένων 6-digit HEX validation, IBAN masking, Formula Injection & `ExportScope`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_excel_exporter.py -v`

### - [ ] Βήμα 3: Canonical Roundtrip Parser & Atomic Replace Commit Service `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Ατομικό multi-table replace transaction με FK-safe διαγραφή, επανυπολογισμό Decimal statements & εγγύηση rollback χωρίς απώλεια δεδομένων.`
- **Αρχεία:** `app/importer/canonical_adapter.py`, `app/importer/service.py`, `app/importer/__init__.py`, `tests/test_roundtrip_import_export.py`
- **Τι θα γίνει:**
  - Υλοποίηση `CanonicalExcelAdapter` στο `app/importer/canonical_adapter.py`: επικύρωση `_koinohrista_meta`, parsing των 8 human-readable φύλλων σε `WorkbookBundle`, έλεγχος cross-references φυσικών κλειδιών (`Οδός`, `Διαμέρισμα`, `Ημερομηνία`) και παραγωγή δομημένων `ImportWarning`/errors.
  - Υλοποίηση `WorkbookImportService` στο `app/importer/service.py` με `preview()` (dry-run χωρίς εγγραφή στη ΒΔ) και `commit(bundle, import_scope, mode='append_upsert'|'replace_scope', preview_token=...)` σε **1 ατομικό DB transaction** (εγγραφή μέσω `SQLAlchemyBuildingRepository` / `SQLAlchemyLedgerRepository` $\rightarrow$ ανακατασκευή statements μέσω `app/engines/` $\rightarrow$ καταγραφή `IamAuditLog`). Πλήρες rollback σε οποιοδήποτε σφάλμα.
  - **Security & Integrity Guardrails κατά το Import:**
    - **Διαχωρισμός `Org_Admin` vs `Building_Admin`:** `replace_scope` σε επίπεδο οργανισμού επιτρέπεται **αποκλειστικά σε `Org_Admin`**· ο `Building_Admin` περιορίζεται αυστηρά σε **Single-Building Replace** (μόνο για τα δικά του κτήρια)· ο `Unit_Owner`/`Property_Manager` μόνο σε `OWNERSHIP_SILO`· ο `Tenant` απαγορεύεται να κάνει import.
    - **IBAN / ΑΦΜ Round-Trip Protection:** Masked τιμές (`****`) διατηρούν το υπάρχον κρυπτογραφημένο IBAN/ΑΦΜ στη ΒΔ (δεν αντικαθίστανται με αστεράκια)· αλλαγή σε νέο πραγματικό IBAN μέσω Excel μπλοκάρεται εκτός αν υπάρχει ρητό 2FA step-up flag.
    - **Zero Enumeration Errors:** Γραμμές εκτός Silo/δικαιωμάτων επιστρέφουν γενικό μήνυμα (*«Μη έγκυρος ή μη εξουσιοδοτημένος κωδικός διαμερίσματος/κτηρίου»*) χωρίς αποκάλυψη ύπαρξης ξένων εγγραφών.
    - **Idempotent Match Keys για `append_upsert`:** Ρητά natural/match keys ανά οντότητα (`public_uuid` αν υπάρχει, αλλιώς σύνθετο natural key π.χ. `(building_address, apartment_name, year, month, date, amount)`) ώστε επανεισαγωγή του ίδιου αρχείου να μην παράγει διπλοεγγραφές.
    - **Dry-Run Preview Token (TTL 10 λεπτά) & State Hash:** Επαλήθευση στο `commit()` για αποφυγή race conditions μεταξύ Preview και Commit.
  - Καθαρά exports στο `app/importer/__init__.py`.
  - Integration tests στο `tests/test_roundtrip_import_export.py` (roundtrip parity, `append_upsert` idempotency, `Org_Admin` vs `Building_Admin` vs `Unit_Owner` vs `Tenant` guards, masked IBAN preservation, expired/stale preview token & atomic rollback).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_roundtrip_import_export.py -v`

### - [ ] Βήμα 4: Smart Import Heuristic Mapper & Dry-Run Preview `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Πολύπλοκη deterministic λογική scoring κεφαλίδων/συνωνύμων, ανίχνευση multi-row headers, value-type inference και resolution user overrides.`
- **Αρχεία:** `app/importer/smart_adapter.py`, `tests/test_smart_importer.py`
- **Τι θα γίνει:**
  - Υλοποίηση `SmartHeuristicAdapter` στο `app/importer/smart_adapter.py` (100% FOSS/offline, zero external AI):
    - Αυτόματος εντοπισμός header row (σάρωση πρώτων ~15 γραμμών, χειρισμός multi-row headers, αγνόηση `Helper` στηλών, `Sheet1`/`Sheet2`, `Επισκόπηση`, `Οδηγίες χρήσης`).
    - Δίγλωσσα λεξικά συνωνύμων (`el`/`en`) + fuzzy token scoring για ταξινόμηση φύλλων και στηλών.
    - Value-pattern & type inference (`dd/mm/yyyy`, `€`/κόμμα-δεκαδικά, `Α`/`Κ`, ονόματα διαμερισμάτων) όταν οι κεφαλίδες είναι ασαφείς.
    - Παραγωγή `ImportPreview` με confidence score (`0.0–1.0`) ανά φύλλο/στήλη, sample rows, warnings, και εφαρμογή προαιρετικών `mapping_overrides` του χρήστη για μετατροπή σε `WorkbookBundle`.
  - Benchmark & unit tests στο `tests/test_smart_importer.py` με fixtures βασισμένα στα πραγματικά φύλλα `Λογαριασμοί κοινοχρήστων` & `Πληρωμές Ενοικιαστών` του `single_file.ods`, καθώς και αγγλικά/τυχαία Excel + user override tests.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_smart_importer.py -v`

### - [ ] Βήμα 5: Standalone One-Off Personal ODS Converter & Parity CLI Utility `[Δυσκολία: High | Model: Gemini 4 Neon (Medium)] | Αιτιολόγηση επιλογής: Ανάγνωση του ιδιόμορφου 15-sheet single_file.ods (multi-row headers, ελληνικές συμβάσεις, πετρέλαιο/Φ.Α.) και επαλήθευση 100% parity μεταξύ .xlsx roundtrip και απευθείας DB import.`
- **Αρχεία:** `scripts/convert_personal_ods.py`, `tests/test_personal_ods_converter.py`
- **Τι θα γίνει:**
  - Δημιουργία απομονωμένου CLI script `scripts/convert_personal_ods.py` (εκτός `app/`, ώστε να μπορεί να διαγραφεί μετά τη μία χρήση χωρίς technical debt).
  - Parsing των λειτουργικών φύλλων του `single_file.ods` (`Ενοικιαστές`, `Λογαριασμοί κοινοχρήστων`, `Πληρωμές Ενοικιαστών`, `Αποδείξεις`, `Αγορές πετρελαίου`, `Πληρωμές πετρελαίου`, `Υπόλοιπο πετρελαίου`, `Κουδούνια`, `Φυσικό αέριο`, με ρητό αποκλεισμό `Sheet1`, `Sheet2`, `Επισκόπηση`, `Οδηγίες χρήσης`, `Απόδειξη` & όλων των `Helper` στηλών) σε `WorkbookBundle`.
  - Υποστήριξη 3 CLI flags:
    - `--to-xlsx <out.xlsx>`: Εξαγωγή του `WorkbookBundle` σε Canonical Human-Readable `.xlsx` μέσω `ExcelExporter`.
    - `--import-direct`: Απευθείας εισαγωγή του `WorkbookBundle` στη ΒΔ μέσω `WorkbookImportService` (Repositories).
    - `--verify-parity`: Εκτέλεση και των δύο διαδρομών (Direct DB Import vs. ODS $\rightarrow$ Canonical `.xlsx` $\rightarrow$ Standard Import) σε απομονωμένη/in-memory βάση και σύγκριση ότι παράγουν απολύτως ταυτόσημη κατάσταση ΒΔ.
  - Στοχευμένα tests στο `tests/test_personal_ods_converter.py` με synthetic `.ods` fixture που αναπαράγει τη δομή του `single_file.ods` + έλεγχος parity.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_personal_ods_converter.py -v`

### - [ ] Βήμα 6: Clean-Slate v2 PDF Generator (Receipts & Notices) & Template Alignment `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Standard Jinja2 + WeasyPrint rendering πάνω στα έτοιμα pure engines και locale helpers.`
- **Αρχεία:** `app/pdf_generator.py`, `templates/pdf/receipt.html`, `templates/pdf/notice.html`, `tests/test_pdf_generator.py`
- **Τι θα γίνει:**
  - Υλοποίηση `app/pdf_generator.py` απευθείας πάνω σε v2 pure domain records, `split_ledger_engine` / `billing_cycle_engine`, `greek_utils.py` και `i18n_loader.py` (locale-aware προσφωνήσεις & ποσά ολογράφως, `pathlib.Path` για Windows/RPi4, zero v1 imports).
  - Υποστήριξη προσαρμόσιμων `{{...}}` placeholders για Απόδειξη (`receipt`) και Ειδοποίηση (`notice`) (ασφαλές Jinja2 rendering) με διαχωρισμό `render_*_html()` και `render_*_pdf()` για γρήγορο testing.
  - Ευθυγράμμιση `templates/pdf/receipt.html` και `templates/pdf/notice.html` με τα v2 πεδία (κτήριο, διαμέρισμα, συγκεντρωτική χρέωση περιόδου, μερίδιο συγκάτοικου/συνιδιοκτήτη, μεταφορά υπολοίπου, `el`/`en` labels).
  - Unit tests στο `tests/test_pdf_generator.py` για αποδείξεις & ειδοποιήσεις.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_pdf_generator.py -v`

### - [ ] Βήμα 7: PDF Utilities Table & Doorbells Alignment `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Επέκταση του PDF generator και ευθυγράμμιση 2 HTML templates με dynamic building data.`
- **Αρχεία:** `app/pdf_generator.py`, `templates/pdf/utilities_table.html`, `templates/pdf/doorbells.html`, `tests/test_pdf_generator.py`
- **Τι θα γίνει:**
  - Προσθήκη `render_utilities_table_html/pdf` (κατανάλωση `MonthlyActualStatement` & `PeriodAssessment` από `app/engines/`, απόκρυψη γραμμών 0% §2.3.3, δυναμικός τίτλος κτηρίου αντί για hardcoded `ΕΥΔΟΞΟΥ 26`) και `render_doorbells_html/pdf` (από ενεργά `Apartment` + `Lease` domain records) στο `app/pdf_generator.py`.
  - Ευθυγράμμιση `templates/pdf/utilities_table.html` (δυναμικός τίτλος, v2 στήλες) και `templates/pdf/doorbells.html`.
  - Επέκταση `tests/test_pdf_generator.py` με tests για πίνακα κοινοχρήστων & ετικέτες κουδουνιών.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_pdf_generator.py -v`

### - [ ] Βήμα 8: v2 Data I/O & PDF API Endpoints, Full Test Suite & Docs Sync `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Standard σύγχρονα FastAPI def endpoints με υπάρχοντα IAM/Silo dependencies, τελική επαλήθευση full suite και συγχρονισμός docs.`
- **Αρχεία:** `app/routers/data_io.py`, `app/main.py`, `tests/test_data_io_api.py`, `ARCHITECTURE.md`, `docs/V2_TRANSITION_ROADMAP.md`
- **Τι θα γίνει:**
  - Υλοποίηση σύγχρονων (`def`) FastAPI endpoints στο `app/routers/data_io.py` με `get_current_actor`, `SiloPolicyEngine` (404 Zero Enumeration) και `public_uuid`:
    - `GET /api/v2/export/xlsx` (query params: `theme`, `building_uuid`, `apartment_uuid`, `sections`, Silo-filtered ανά περσόνα)
    - `POST /api/v2/import/preview` (`mode=standard|smart`, `import_strategy=append_upsert|replace_scope`, `building_uuid`, multipart upload με 10MB guard $\rightarrow$ επιστρέφει `ImportPreview` + `preview_token` 10-min TTL)
    - `POST /api/v2/import/commit` (`preview_token`, `mode=standard|smart`, `import_strategy`, `building_uuid`, προαιρετικό `mapping_overrides` JSON, strict `Org_Admin` vs `Building_Admin` vs `OWNERSHIP_SILO` checks, `Tenant` blocked)
    - `GET /api/v2/buildings/{building_uuid}/pdf/utilities-table` & `/doorbells`
    - `GET /api/v2/leases/{lease_uuid}/pdf/receipt` & `/notice`
  - Καταχώρηση router στο `app/main.py`.
  - Integration tests στο `tests/test_data_io_api.py` (auth/silo 404 guards, roundtrip export/import API, smart preview/commit API, PDF downloads).
  - Εκτέλεση **ολόκληρου του test suite** (`python3.10.exe -m pytest -v`) και ενημέρωση `ARCHITECTURE.md` + `docs/V2_TRANSITION_ROADMAP.md` (ολοκλήρωση Φάσης 3B).
- **Επαλήθευση:** `python3.10.exe -m pytest -v`
