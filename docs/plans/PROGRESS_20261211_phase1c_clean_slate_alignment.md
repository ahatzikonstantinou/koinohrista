# PROGRESS.md — Κύμα 1, Φάση 1C: Clean-Slate Ευθυγράμμιση Schema (Θέματα Α/Β/Γ), Docs & Καθαρισμός v1 Καταλοίπων

> **Επιλεγμένη Αρχιτεκτονική:** **Επιλογή 1 — Early Schema + Phased Delivery (Zero Technical Debt / Clean-Slate v2).**
> 1. Κλειδώνουμε από τώρα στον πυρήνα (`app/domain/`, `app/db/models/`, `BuildingRepository`, clean baseline `0001_v2_core_schema.py`) τα country-agnostic πεδία του `Apartment` (`property_identifiers_json`, `utility_meters_json`) και τα temporal ownership πεδία του `UnitOwner` (`valid_from`, `valid_to`, `ownership_type IN ('full_ownership', 'bare_ownership', 'usufruct')`, `acquisition_reason`, `deed_reference`).
> 2. Καθαρίζουμε τα τελευταία v1 κατάλοιπα (`app/i18n_loader.py` χωρίς `SystemSetting`/SQLAlchemy, `app/greek_utils.py` typo, παλιά Prompts 1A/1B στο roadmap).
> 3. Ενσωματώνουμε στα docs (`FINAL_SYSTEM_ARCHITECTURE.md`, `V2_TRANSITION_ROADMAP.md`) το Θέμα Β εξ αρχής στις Φάσεις 2A–2B (`iam_user_roles` delegations + `iam_emergency_delegations` + `SiloPolicyEngine`), τα metadata Α/Γ στη Φάση 3A (`gr.json`), και τα βαριά workflows στο Κύμα 2 (Φάση 5B: Transfer/Inheritance Wizard, Φάση 6B: Insurance Policies & Claims PDF+ZIP Dossier, Φάση 8: Compliance/Break-Glass Scheduler).
>
> **Κανόνες Εκτέλεσης (`/step`):**
> - Εκτέλεση ενός βήματος τη φορά.
> - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

---

## Πλάνο Υλοποίησης (6 Ατομικά Βήματα)

### - [ ] Βήμα 1: Ενημέρωση `docs/FINAL_SYSTEM_ARCHITECTURE.md` & `docs/V2_TRANSITION_ROADMAP.md` (Θέματα Α, Β, Γ — Επιλογή 1) `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Αμιγώς τεκμηρίωση σε 2 markdown αρχεία βάσει των ήδη εγκεκριμένων αρχιτεκτονικών αποφάσεων`
- **Αρχεία:** `docs/FINAL_SYSTEM_ARCHITECTURE.md`, `docs/V2_TRANSITION_ROADMAP.md`
- **Τι θα γίνει:**
  - `docs/FINAL_SYSTEM_ARCHITECTURE.md` (§3, §4, §6):
    - Προσθήκη `property_identifiers_json` & `utility_meters_json` στο `apartments`, temporal πεδίων (`valid_from`, `valid_to`, `ownership_type: full_ownership|bare_ownership|usufruct`, `acquisition_reason`, `deed_reference`) στο `unit_owners` και του πίνακα `ownership_transfers` (Θέμα Α — με Silo-safe projection προς `BUILDING_SILO` και κανόνα `usufruct` vs `bare_ownership`).
    - Επέκταση `iam_user_roles` με `granted_by_user_id`, `revoked_at`, `revocation_reason`, προσθήκη πίνακα `iam_emergency_delegations` (Break-Glass state machine) και τεκμηρίωση unit-scoped `property_manager` + αυτόματης ανάκλησης σε `ownership_transfers` (Θέμα Β).
    - Προσθήκη πινάκων `insurance_policies` (3-Silo με explicit FKs `building_id`/`apartment_id`/`lease_id` + country-agnostic `tax_incentive_eligible`) και `insurance_claims` (Ε2-neutral λογιστικός συμψηφισμός + 1-Click PDF/ZIP dossier) (Θέμα Γ).
  - `docs/V2_TRANSITION_ROADMAP.md`:
    - Προσθήκη **Φάσης 1C** στο Checklist του Κύματος 1.
    - Καθαρισμός των παλιών Prompts 1A/1B από legacy αναφορές («υπάρχοντες 30 πίνακες», «κρατώντας τα υπάρχοντα routers και τις 13 test suites»).
    - Ενημέρωση Prompts **2A** (`granted_by_user_id`/`revoked_at`, `iam_emergency_delegations`), **2B** (unit-scoped `property_manager`, Break-Glass policy, 3-Silo `insurance_policies` rules) και **3A** (`gr.json` metadata για `property_identifiers`, `utility_meters`, `insurance_rules`, `usufruct`/`bare_ownership` στο `split_ledger_engine`).
    - Προσθήκη **Φάσης 5B** (Ownership Transfer & Inheritance Wizard — Θέμα Α + auto-revocation Θέματος Β) και **Φάσης 6B** (Insurance Policies & Claims Dossier — Θέμα Γ) + ενημέρωση **Φάσης 8** (Emergency Delegate inactivity trigger & λήξεις ασφαλιστηρίων) στο Κύμα 2.
- **Επαλήθευση:** Έλεγχος συνοχής markdown links & απουσίας legacy backward-compatibility αναφορών.

### - [ ] Βήμα 2: Καθαρισμός v1 Καταλοίπων (`app/i18n_loader.py` & `app/greek_utils.py`) `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Αφαίρεση σπασμένου v1 SQLAlchemy import (SystemSetting), διόρθωση πληθυντικού/no-op στο greek_utils.py και νέα unit tests`
- **Αρχεία:** `app/i18n_loader.py`, `app/greek_utils.py`, `tests/test_locale_utils.py`
- **Τι θα γίνει:**
  - `app/i18n_loader.py`: Αφαίρεση `from sqlalchemy.orm import Session`, `from app.models.models import SystemSetting`, `get_system_currency()` και `set_system_currency()`. Μετατροπή σε 100% pure locale/currency formatting helper (`SUPPORTED_CURRENCIES`, `list_available_locales`, `load_locale`, `re_sanitize_code`, `amount_in_words`) χωρίς καμία εξάρτηση από DB/ORM.
  - `app/greek_utils.py`: Διόρθωση typo στην ονομαστική πληθυντικού (`"εκατομμύρια"` αντί `"εκατομμυρίες"`, `"δισεκατομμύρια"` αντί `"δισεκατομμυρίων"`) και αφαίρεση του no-op `if decimal_amount != ...: text = text`.
  - `tests/test_locale_utils.py`: Δημιουργία καθαρών unit tests (zero SQLAlchemy imports στο `i18n_loader.py`, `re_sanitize_code`, `amount_in_words`, `amount_to_greek_words` ονομαστική/γενική για χιλιάδες/εκατομμύρια/δισεκατομμύρια, `format_salutation_accusative`).
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_locale_utils.py -v`

### - [ ] Βήμα 3: Επέκταση Pure Domain Records (`app/domain/building.py`) & Unit Tests `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Προσθήκη country-agnostic JSON & temporal ownership πεδίων σε 2 frozen dataclasses με ενημέρωση unit tests`
- **Αρχεία:** `app/domain/building.py`, `tests/test_domain_types.py`
- **Τι θα γίνει:**
  - `ApartmentRecord`: Προσθήκη `property_identifiers: dict[str, Any] = field(default_factory=dict)` και `utility_meters: dict[str, Any] = field(default_factory=dict)`.
  - `UnitOwnerRecord`: Ενημέρωση default `ownership_type: str = "full_ownership"` + προσθήκη `valid_from: date | None = None`, `valid_to: date | None = None`, `acquisition_reason: str = "initial"`, `deed_reference: str | None = None` + `@property def is_current(self) -> bool` (`self.is_active and self.valid_to is None`).
  - `tests/test_domain_types.py`: Ενημέρωση & προσθήκη unit tests για τα νέα πεδία, defaults, `is_current`, immutability και zero framework imports.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_domain_types.py -v`

### - [ ] Βήμα 4: Επέκταση ORM Schema (`app/db/models/building.py`) & Clean-Slate Ανανέωση Alembic Baseline (`0001_v2_core_schema.py`) `[Δυσκολία: Medium-High | Model: Gemini 4 Hydrogen (Xhigh)] | Αιτιολόγηση επιλογής: Προσθήκη DB-agnostic JSON/Date στηλών & CheckConstraints, clean-slate αναγέννηση του Alembic baseline και επαλήθευση upgrade/downgrade parity`
- **Αρχεία:** `app/db/models/building.py`, `alembic/versions/0001_v2_core_schema.py`, `tests/test_db_agnostic_and_alembic.py`
- **Τι θα γίνει:**
  - `Apartment` (`apartments`): Προσθήκη `property_identifiers: Mapped[dict[str, Any]]` (`"property_identifiers_json"`, `sa.JSON`, `nullable=False`, `default=dict`) και `utility_meters: Mapped[dict[str, Any]]` (`"utility_meters_json"`, `sa.JSON`, `nullable=False`, `default=dict`).
  - `UnitOwner` (`unit_owners`): Ενημέρωση default `ownership_type` σε `"full_ownership"` + προσθήκη `valid_from` (`Date`, indexed, nullable), `valid_to` (`Date`, indexed, nullable), `acquisition_reason` (`String(32)`, nullable=False, default `"initial"`), `deed_reference` (`String(120)`, nullable) + 3 DB-agnostic `CheckConstraint`s:
    - `ownership_type IN ('full_ownership', 'bare_ownership', 'usufruct')`
    - `acquisition_reason IN ('initial', 'purchase', 'inheritance', 'gift_grant', 'other')`
    - `valid_to IS NULL OR valid_from IS NULL OR valid_to >= valid_from`
  - Clean-slate αναγέννηση του `alembic/versions/0001_v2_core_schema.py` (zero legacy migrations, 100% parity με `Base.metadata`).
  - Ενημέρωση `tests/test_db_agnostic_and_alembic.py` ώστε να ελέγχει round-trip των νέων JSON/Date στηλών, τα νέα `CheckConstraint`s και τον κύκλο `upgrade head -> check -> downgrade base -> upgrade head`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_db_agnostic_and_alembic.py -v`

### - [ ] Βήμα 5: Ενημέρωση `BuildingRepository` (Ports, Mappers, Temporal Queries) & Tests `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (High)] | Αιτιολόγηση επιλογής: Επέκταση ORM<->Domain mappers, dict isolation και temporal φίλτρου ιδιοκτητών με integration tests`
- **Αρχεία:** `app/repositories/interfaces.py`, `app/repositories/_building_mappers.py`, `app/repositories/building_repo.py`, `tests/test_building_repo.py`
- **Τι θα γίνει:**
  - `app/repositories/_building_mappers.py`: Προσθήκη `property_identifiers`, `utility_meters` στα `Apartment` field specs (με `dict(...)` copy isolation) και `valid_from`, `valid_to`, `acquisition_reason`, `deed_reference` στα `UnitOwner` field specs.
  - `app/repositories/interfaces.py` & `app/repositories/building_repo.py`: Προσθήκη προαιρετικής παραμέτρου `on_date: date | None = None` στη `list_unit_owners(...)` για temporal ανάκτηση ενεργών ιδιοκτητών σε συγκεκριμένη ημερομηνία (`(valid_from IS NULL OR valid_from <= on_date) AND (valid_to IS NULL OR valid_to >= on_date)`).
  - `tests/test_building_repo.py`: Ενημέρωση signature parity check + νέα integration tests για JSON round-trip/immutability στο `Apartment`, `ownership_type`/`acquisition_reason` constraints και temporal `list_unit_owners(on_date=...)`.
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_building_repo.py tests/test_repositories_base.py -v`

### - [ ] Βήμα 6: Συγχρονισμός `ARCHITECTURE.md`, Τσεκάρισμα Φάσης 1C & Full Test Suite `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)] | Αιτιολόγηση επιλογής: Μηχανική ενημέρωση τεκμηρίωσης αρχιτεκτονικής, checklist roadmap και εκτέλεση πλήρους test suite`
- **Αρχεία:** `ARCHITECTURE.md`, `docs/V2_TRANSITION_ROADMAP.md`
- **Τι θα γίνει:**
  - Ενημέρωση `ARCHITECTURE.md` (καθαρό `app/i18n_loader.py` χωρίς DB coupling, νέα πεδία `Apartment`/`UnitOwner`, νέο `tests/test_locale_utils.py`).
  - Τσεκάρισμα `[x]` στη Φάση 1C στο `docs/V2_TRANSITION_ROADMAP.md`.
  - Εκτέλεση ολόκληρης της test suite (`python3.10.exe -m pytest -v`) και επιβεβαίωση 0 failures.
- **Επαλήθευση:** `python3.10.exe -m pytest -v`

---

## Τρέχουσα Κατάσταση
- **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο — Φάση 1C).
- **Επόμενο βήμα:** Βήμα 1 (`docs/FINAL_SYSTEM_ARCHITECTURE.md`, `docs/V2_TRANSITION_ROADMAP.md`, `[Δυσκολία: Low | Model: Gemini 4 Hydrogen (Medium)]` — Ενημέρωση αρχιτεκτονικής & roadmap με Θέματα Α, Β, Γ βάσει Επιλογής 1 και καθαρισμός παλιών Prompts 1A/1B).
