---
name: create-plan
description: "Μετατροπή των αποφάσεων από το /discuss ή /perf-audit σε δομημένο, ατομικό πλάνο υλοποίησης μέσα στο PROGRESS.md, έτοιμο για εκτέλεση ανά βήμα με /step."
metadata:
  short-description: "Μετατροπή των αποφάσεων από το /discuss ή /perf-audit σε δομημένο, ατομικό πλάνο υλοποί..."
---

# Δημιουργία Πλάνου Υλοποίησης (`PROGRESS.md`)

## Οδηγίες Εκτέλεσης

1. **Έλεγχος Κατάστασης `PROGRESS.md`:**
   - Διάβασε το `PROGRESS.md`. Αν υπάρχουν ανολοκλήρωτα βήματα, ρώτησε τον χρήστη πριν τα αντικαταστήσεις. Αν είναι καθαρό (όπως μετά από `/clean-progress`), γράψε απευθείας το νέο πλάνο.

2. **Δομή & Ομαδοποίηση Βημάτων (Vertical Slicing & Token Economy):**
   - **Έξυπνο Μέγεθος Βημάτων:**
     - **Σύνθετα/Μεγάλα αρχεία (`High` / `Very High` ή αρχεία `>300` γραμμών όπως engines, migrations, πολύπλοκα JS views):** Αυστηρά **1–3 αρχεία** ανά βήμα.
     - **Μικρά/Δηλωτικά αρχεία (`Low` / `Medium`, συνολικά `<250` γραμμές αλλαγών):** Ομαδοποίησε έως **4–5 συναφή αρχεία** σε ένα βήμα (π.χ. `schema.py` + `router.py` + `api.js` + `el.json`/`en.json`) ώστε να μειωθούν τα ανοίγματα νέων chats.
   - **Κάθετη Ομαδοποίηση (Vertical Slices):** Προτίμησε ομαδοποίηση ανά λειτουργική ροή (π.χ. DB/Service → API/UI/i18n → Consolidated Tests & `ARCHITECTURE.md`) αντί για υπερβολικά κατακερματισμένα οριζόντια βήματα.
   - **Ενσωμάτωση Spec (Zero Doc-Hunting):** Γράψε τους ακριβείς μαθηματικούς τύπους, ονόματα πεδίων, endpoints και ενότητες του `ARCHITECTURE.md` απευθείας μέσα στο βήμα, ώστε το `/step` να μην χρειάζεται να ψάχνει στα `01_*.md`–`06_*.md`.

3. **Εκτίμηση Βαθμού Δυσκολίας (Provider-Agnostic):**
   Αξιολόγησε την **πραγματική λογική πολυπλοκότητα** κάθε βήματος (όχι απλώς το πλήθος γραμμών) και ανάθεσε έναν από τους 5 βαθμούς δυσκολίας:
   - **`Low` (Boilerplate & Δηλωτικά Αρχεία):** i18n (`el.json`/`en.json`), CSS (`tokens.css`/`workspace.css`), `schemas/*.py`, `api.js` wrappers, `ARCHITECTURE.md` & contract tests.
   - **`Medium` (Standard CRUD, UI & Unit Tests — Προεπιλογή για 70–80% των βημάτων):** Standard CRUD services, `def` routers, Presenters, Vanilla ES6+ views/modals (`<500` γρ.), SQLAlchemy queries & unit/API tests.
   - **`Medium-High` (Ασφάλεια, Δικαιώματα & Μαθηματικοί Υπολογισμοί):** IAM / 3-Silo RBAC / 2FA & `FieldCryptoService`, `Decimal` αλγόριθμοι (`1000‰`, proration, FIFO allocations) & SSRF/OCR sanitization pipelines.
   - **`High` (Schema Migrations, Engines & Multi-File Refactors):** Alembic migrations (`render_as_batch=True`, constraints, FKs), state machines (`BreakGlass`, `Handover`, `OwnershipTransfer`), νέες πολυπαραγοντικές μηχανές (`app/engines/`) & σύνθετα multi-file refactors.
   - **`Very High` (Αρχιτεκτονική & Δύσκολα Bugs):** Επίμονα concurrency/race-condition bugs ή βαθιές αρχιτεκτονικές αναδιαρθρώσεις.

   - **Μορφή ετικέτας στον τίτλο κάθε βήματος:**
     `[Δυσκολία: Low|Medium|Medium-High|High|Very High] | Αιτιολόγηση επιλογής: <Σύντομη τεχνική αιτιολόγηση>`

4. **Πρότυπο Εγγραφής στο `PROGRESS.md`:**
   Γράψε το `PROGRESS.md` ακριβώς με την παρακάτω δομή:

   ```markdown
   # PROGRESS.md — <Τίτλος Ενότητας>

   > **Επιλεγμένη Αρχιτεκτονική:** <Σύνοψη 2–3 γραμμών των αποφάσεων που ενέκρινε ο χρήστης>
   >
   > **Κανόνες Εκτέλεσης (`/step`):**
   > - Εκτέλεση ενός βήματος τη φορά.
   > - Στο τέλος κάθε βήματος: έλεγχος syntax / στοχευμένων tests (`python3.10.exe -m pytest ...`), ενημέρωση `[x]` στο παρόν αρχείο, καταγραφή τροποποιημένων αρχείων, ενημέρωση «Τρέχουσα Κατάσταση» και ενημέρωση `ARCHITECTURE.md` όταν αλλάζουν πίνακες/endpoints/αρχεία.

   ---

   ## Πλάνο Υλοποίησης (<N> Ατομικά Βήματα)

   ### - [ ] Βήμα 1: <Σαφής Τίτλος Βήματος> `[Δυσκολία: Low|Medium|Medium-High|High|Very High] | Αιτιολόγηση επιλογής: <Σύντομη τεχνική αιτιολόγηση>`
   - **Αρχεία:** `path/to/file1`, `path/to/file2`
   - **Context (Στοχευμένο):** `ARCHITECTURE.md` (§<ενότητα>) *(μόνο αν χρειάζεται)*
   - **Τι θα γίνει:**
     - <Συγκεκριμένες τεχνικές οδηγίες, ακριβείς τύποι/ονόματα πεδίων, endpoints, HTML ids/classes, JS functions>
     - *(Αν αφορά UI)* Συγχρονισμός `el.json` & `en.json` και έλεγχος mobile layout (table-to-card).
   - **Επαλήθευση:** `[Fast Syntax: py_compile / node --check]` ή `[Pytest: python3.10.exe -m pytest tests/test_<relevant>.py -v]` *(βάλε pytest ΜΟΝΟ σε βήματα backend/logic ή στο συγκεντρωτικό βήμα tests)*.

   ### - [ ] Βήμα 2: ...

   ---

   ## Τρέχουσα Κατάσταση
   - **Τελευταίο ολοκληρωμένο βήμα:** Κανένα (νέο πλάνο).
   - **Επόμενο βήμα:** Βήμα 1 (`<αρχεία>`, `[Δυσκολία: Medium]` — `<σύντομη περιγραφή>`).
   ```

5. **Αυστηροί Περιορισμοί & Τελική Παρουσίαση στον Χρήστη:**
   - **Μην τροποποιήσεις κανένα αρχείο κώδικα** (`app/`, `templates/`, `tests/`). Ενημέρωσε **μόνο** το `PROGRESS.md`.
   - Κράτα το `PROGRESS.md` συμπυκνωμένο και τεχνικά ακριβές.
   - Στο τέλος της απάντησής σου προς τον χρήστη, παρουσίασε υποχρεωτικά έναν **πίνακα σύνοψης** όλων των βημάτων με τις εξής στήλες:
     `| Βήμα | Δυσκολία | Είδος Απαίτησης | Αιτιολόγηση Επιλογής |`
   - Κλείσε προτείνοντας στον χρήστη να τρέξει **`/choose-model-effort`** (ή την εντολή *Choose Models & Efforts* του Autopilot) πριν ξεκινήσει το `/step`.
