---
name: step
description: Εκτελεί το επόμενο ανοιχτό βήμα (ή συγκεκριμένο αριθμό βήματος) από το PROGRESS.md τηρώντας τους κανόνες οικονομίας tokens.
---

# Εκτέλεση Βήματος Redesign

## Οδηγίες Εκτέλεσης
1. **Στοχευμένη Ανάγνωση Context (Token Economy):**
   - Διάβασε πρώτα **μόνο** το `PROGRESS.md`.
   - Διάβασε το `AGENTS.md` **μόνο** αν το βήμα δημιουργεί νέα αρχεία, migrations ή γράφει νέα tests (παράλειψέ το σε `Low` ή καθαρά UI/CSS/i18n edits).
   - Διάβασε **μόνο** την ενότητα του `ARCHITECTURE.md` που αναφέρεται στο πεδίο `Context` του βήματος (όχι ολόκληρο το αρχείο).
2. **Επιλογή Βήματος:**
   - Αν ο χρήστης έδωσε παράμετρο (π.χ. `/step 3`), εντόπισε το αντίστοιχο βήμα στο `PROGRESS.md`.
   - Αν δεν έδωσε παράμετρο (σκέτο `/step`), εντόπισε το **πρώτο μη ολοκληρωμένο (`[ ]`) βήμα** στο `PROGRESS.md`.
3. **Στοχευμένη Υλοποίηση:**
   - Διάβασε ΜΟΝΟ τα αρχεία που αναφέρονται στο συγκεκριμένο βήμα (και τα σχετικά τμήματα των `01_*.md`–`06_*.md` **μόνο** αν λείπει κάποιος τύπος από το `PROGRESS.md`).
   - Εφάρμοσε τις αλλαγές συγχρονισμένα σε backend (FastAPI/SQLite) και frontend (Vanilla JS/HTML/CSS).
4. **Έλεγχος & Ενημέρωση Κατάστασης:**
   - Εκτέλεσε τον έλεγχο που ορίζει το πεδίο **Επαλήθευση** του βήματος (δες `Testing Rules` παρακάτω).
   - Ενημέρωσε υποχρεωτικά το `PROGRESS.md` (σημείωσε `[x]` στο βήμα, γράψε ποια αρχεία τροποποιήθηκαν και τι μένει για το επόμενο).
   - Αν προστέθηκαν, διαγράφηκαν ή μετονομάστηκαν αρχεία, πίνακες ή API routes, ενημέρωσε συνοπτικά το `ARCHITECTURE.md` (στο ίδιο βήμα ή στο τελευταίο βήμα ενοποίησης).
5. **Αναφορά & Copy-Paste Prompt Επόμενου Chat:** Δώσε στον χρήστη μια σύντομη περίληψη (3–5 bullet points) του τι έγινε, και:
   - Αν υπάρχει επόμενο `[ ]` βήμα στο `PROGRESS.md`, δώσε **ένα έτοιμο copy-paste code block** στο τέλος με τη μορφή:
     ```text
     /step <N> — [Model: <model> (<level>)] — Αρχεία: <files>
     ```
     μαζί με τη σύντομη αιτιολόγηση, ώστε ο χρήστης να ανοίξει αμέσως νέο chat με το σωστό μοντέλο.
   - Αν ολοκληρώθηκαν όλα τα βήματα, πρότεινε στον χρήστη να τρέξει στο ίδιο chat `/clean-progress` με **Δυσκολία (Low)**.

## Testing Rules (Strict)
## Testing Rules (Tiered & Fast)
- **Python Executable:** ALWAYS run Python/pytest using `python3.10.exe` (NEVER `python` or bare `pytest`).
- **Tier 1 — Fast Static Gate (`Low` steps, schemas/wrappers, CSS/HTML/i18n/JS UI steps):**
  - **DO NOT write or run `pytest`** on these steps.
  - Run only instant syntax/JSON validation on modified files:
    - Python: `python3.10.exe -m py_compile <modified_py_files>`
    - JS: `node --check <modified_js_files>` (if Node is available)
    - JSON (`el.json`/`en.json`): `python3.10.exe -m json.tool <file> > NUL`
- **Tier 2 — Targeted `pytest` Gate (`Medium+` Backend Logic, DB/Migrations, Engines, API Routers, or dedicated Testing steps):**
  1. Update existing tests ONLY for the modules modified in the current step (or batch them into the plan's dedicated test step).
  2. Write focused unit/integration tests covering new endpoints or business logic.
  3. Run ONLY the targeted test file(s): `python3.10.exe -m pytest tests/test_<module>.py -v`.
- **Tier 3 — Full Suite:** Run `python3.10.exe -m pytest -v` **only** at the final step of the plan or when explicitly requested.


