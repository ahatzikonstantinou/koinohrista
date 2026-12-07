# PROGRESS.md — Διορθώσεις UI, Απλοποίηση Παροχών/Προφίλ & Ενιαία Στυλ Πινάκων

> **Αρχειοθετημένο αντίγραφο πλάνου (2026-12-06).**
> **Επιλεγμένη Αρχιτεκτονική:**
> - **Μοντέλο Κατανομής:** Τρόπος κατανομής & συμμετέχοντα διαμερίσματα ορίζονται αποκλειστικά στο `AllocationProfile` (2 καθαροί τρόποι: `Χιλιοστά / Σταθερό %` με προαιρετικό checkbox μειωμένης συμμετοχής κλειστών & παραμετροποιήσιμο `closed_owner_pct`, και `Ενδείξεις Μετρητή`). Καταργούνται οι «Τύποι Παροχής» από το UI και οι εικονικοί μετρητές «Χωρίς Μετρητή» (`supply_type_id` & `meter_type_id` nullable· ο μετρητής επιλέγεται μόνο σε προφίλ μετρητή).
> - **Καθημερινή Καταχώρηση (`Δαπάνες & Παροχές`):** Multi-select φίλτρα παροχών, φίλτρο περιόδου (Τρέχουσα / Από–Έως / Όλες), δυναμικό πεδίο `Τύπος` (`Έναντι` / `Εκκαθαριστικός`) μόνο για παροχές μετρητή, διόρθωση κενού live preview, expandable γραμμή «Ανάλυση ▾» (+ «Ανάπτυξη όλων») με εσωτερικό πινακάκι & mobile-friendly tooltips στα badges (`Πίνακας`, `⛽`).
> - **Ενιαίο UI Πινάκων:** Κοινή κλάση `.data-table` (ύφος `Κτήρια & Διαμερίσματα`) σε `Δαπάνες`, `Κουδούνια`, `Πληρωμές` και `Ιστορικό Αποδείξεων`, ήρεμο 2-row header με `<th rowspan="2">` για «Ενέργειες» και διαγραφή διπλού `<td>` παρατηρήσεων στο `payments.js`.

---

## Πλάνο Υλοποίησης (10 Ατομικά Βήματα)

### - [ ] Βήμα 1: Βάση Δεδομένων & ORM Models — Παραμετροποιήσιμα Κλειστά `%` & Nullable `supply_type_id`/`meter_type_id` `[Effort: Medium]`
- **Αρχεία:** `app/models/models.py`, `app/database.py`
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_unified_supplies_and_profiles.py -v`

### - [ ] Βήμα 2: Υπολογιστική Μηχανή — Δυναμικό `closed_owner_pct` & `apartment_name` στο `breakdown` `[Effort: Medium]`
- **Αρχεία:** `app/calculator.py`, `tests/test_unified_supplies_and_profiles.py`
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_unified_supplies_and_profiles.py -v`

### - [ ] Βήμα 3: Schemas & API Router — Multi-select `supply_ids`, Φίλτρο Περιόδου Από–Έως & Απλοποίηση Παροχών `[Effort: Medium]`
- **Αρχεία:** `app/schemas.py`, `app/routers/shared_supplies.py`, `tests/test_unified_supplies_and_profiles.py`
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_unified_supplies_and_profiles.py -v`

### - [ ] Βήμα 4: Export & Import Excel — Συγχρονισμός με `closed_owner_pct` & Nullable `supply_type_id`/`meter_type_id` `[Effort: Medium]`
- **Αρχεία:** `app/routers/export.py`, `app/importer.py`
- **Επαλήθευση:** `python3.10.exe -m pytest tests/test_export.py tests/test_importer.py -v`

### - [ ] Βήμα 5: Ενιαίο Design System Πινάκων (`.data-table`) & Mobile-Friendly Tooltips (`.ui-tooltip-badge`) `[Effort: Low]`
- **Αρχεία:** `app/frontend/css/style.css`

### - [ ] Βήμα 6: Διεθνοποίηση (`el.json` & `en.json`) — Νέα Κλειδιά UI & Καθαρισμός Άχρηστων `[Effort: Low]`
- **Αρχεία:** `app/frontend/locales/el.json`, `app/frontend/locales/en.json`

### - [ ] Βήμα 7: Frontend `Δαπάνες & Παροχές` — Καρτέλα 1 (Καθημερινή Καταχώρηση) `[Effort: Medium]`
- **Αρχεία:** `app/frontend/js/views/shared_supplies.js`

### - [ ] Βήμα 8: Frontend `Δαπάνες & Παροχές` — Καρτέλα 2 (Παραμετροποίηση Προφίλ, Παροχών & Μετρητών) `[Effort: Medium]`
- **Αρχεία:** `app/frontend/js/views/shared_supplies.js`

### - [ ] Βήμα 9: Frontend `Πληρωμές & Αποδείξεις` — Διαγραφή Διπλού `<td>`, Ενιαίο `.data-table` & `<th rowspan="2">` `[Effort: Low]`
- **Αρχεία:** `app/frontend/js/views/payments.js`

### - [ ] Βήμα 10: Frontend `Κουδούνια` & `Κτήρια`, Ενημέρωση `ARCHITECTURE.md` & Πλήρης Test Suite `[Effort: Low]`
- **Αρχεία:** `app/frontend/js/views/doorbells.js`, `app/frontend/js/views/properties.js`, `ARCHITECTURE.md`
- **Επαλήθευση:** `python3.10.exe -m pytest -v`
