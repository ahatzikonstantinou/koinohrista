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

3. **Επιλογή Effort & Μοντέλου (Απόφαση Agent βάσει Διαθέσιμου Roster & Benchmarks):**
   Αξιολόγησε την **πραγματική λογική πολυπλοκότητα** (όχι το πλήθος γραμμών ή τυπικών CRUD endpoints) και επέλεξε το χαμηλότερο επαρκές ζεύγος **Μοντέλο + Effort**:

   | Επίπεδο Δυσκολίας | Προτεινόμενο Μοντέλο & Effort | Intelligence | Ταχύτητα | Κόστος (1M) | Κριτήρια Επιλογής |
   | :--- | :--- | :---: | :---: | :---: | :--- |
   | **1. Low** *(Boilerplate)* | **Gemini 4 Hydrogen (`Low`)** | ~38 | ~180 tok/s | $1.50 / $7.50 | Μηχανικές αλλαγές & δηλωτικά αρχεία: i18n (`el.json`/`en.json`), CSS (`tokens.css`/`workspace.css`), `schemas/*.py`, `api.js` wrappers, route cleanups, `ARCHITECTURE.md` & contract tests. |
   | **2. Medium** *(Default)* | **Gemini 4 Hydrogen (`Medium`)** | 41 | ~164 tok/s | $1.50 / $7.50 | **Προεπιλογή για το 70–80% των `/step`:** Standard CRUD services & `def` routers, Presenters, Vanilla ES6+ views/modals (`<500` γρ.), SQLAlchemy queries & unit/API tests. |
   | **3. Medium-High** *(Security / Math)* | **Gemini 4 Hydrogen (`High`)** | 51 | ~168 tok/s | $1.50 / $7.50 | **Μόνο** για κρίσιμους κανόνες: IAM / 3-Silo RBAC / 2FA & `FieldCryptoService`, μεμονωμένους `Decimal` αλγορίθμους (`1000‰`, Mod 97) & SSRF/OCR sanitization pipelines. |
   | **4. High** *(Complex Refactor)* | **Gemini 4 Hydrogen (`Xhigh`)** | 54 | ~169 tok/s | $1.50 / $7.50 | Πολύπλοκο multi-file refactoring ή δύσκολα integration tests με listeners/mocks, χωρίς αλλαγή σχήματος ΒΔ. |
   | **5. High** *(Migrations / State)* | **Gemini 4 Neon (`Medium`)** | 55 | ~99 tok/s | $3.00 / $15.00 | **Μόνο** σε 3 περιπτώσεις: (α) **Alembic migrations** (`render_as_batch=True`, constraints, FKs), (β) **State machines** (`BreakGlass`, `Handover`, `OwnershipTransfer`), (γ) νέα **πολυπαραγοντική μηχανή** (`app/engines/` με multi-currency/FIFO/escrow). |
   | **6. Very High** *(Architecture)* | **Gemini 4 Neon (`High` / `Xhigh`)** | 60–62 | ~100 tok/s | $3.00 / $15.00 | Αποκλειστικά για **`/discuss`**, **`/create-plan`** και επίμονα concurrency/race-condition bugs. |
   | — | **Gemini 4 Carbon** | — | Πολύ αργό | Πολύ ακριβό | **Ποτέ** σε `/step`. Μόνο ως κλιμάκωση αν αποτύχει το `Neon (Xhigh)` ή για πλήρες **Security/Architecture Audit**. |
   | — | **Claude Sonnet 5.5 (`High`)** | — | — | Περιορισμένο | **Ποτέ** από προεπιλογή· μόνο ως 2η γνώμη σε κολλημένα bugs. |

   - **Quota Guardrails:**
     1. **Ξεκίνα από το `Hydrogen (Medium)`:** Ρίξε σε `Low` αν είναι μηχανικό/δηλωτικό· ανέβασε σε `High` μόνο αν υπάρχει ρίσκο ασφαλείας, κρυπτογραφίας ή `Decimal` υπολογισμών.
     2. **Ποτέ `Neon (Low)`:** Το `Hydrogen (High)` είναι εξυπνότερο (51 vs 44), ταχύτερο και κοστίζει τα μισά tokens.
   - **Μορφή ετικέτας στον τίτλο κάθε βήματος:**
     `[Δυσκολία: Low|Medium|Medium-High|High|Very High | Model: <Μοντέλο (Effort)>] | Αιτιολόγηση επιλογής: <Σύντομη τεχνική αιτιολόγηση>`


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
   - **Επόμενο βήμα:** Βήμα 1 (`<αρχεία>`, `[Δυσκολία: Medium | Model: Gemini 4 Hydrogen (Medium)]` — `<σύντομη περιγραφή>`).


5. **Αυστηροί Περιορισμοί & Τελική Παρουσίαση στον Χρήστη:**
   - **Μην τροποποιήσεις κανένα αρχείο κώδικα** (`app/`, `templates/`, `tests/`). Ενημέρωσε **μόνο** το `PROGRESS.md`.
   - Κράτα το `PROGRESS.md` συμπυκνωμένο και τεχνικά ακριβές.
   - Στο τέλος της απάντησής σου προς τον χρήστη, παρουσίασε υποχρεωτικά έναν **πίνακα σύνοψης** όλων των βημάτων με τις εξής στήλες:
     `| Βήμα | Μοντέλο | Effort | Δυσκολία | Είδος Απαίτησης | Αιτιολόγηση Επιλογής |`
   - Κλείσε προτείνοντας στον χρήστη να ανοίξει **νέο chat** (επιλέγοντας το προτεινόμενο μοντέλο & effort του Βήματος 1) και να εκτελέσει `/step`.