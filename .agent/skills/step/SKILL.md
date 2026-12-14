---
name: step
description: Εκτελεί το επόμενο ανοιχτό βήμα (ή συγκεκριμένο αριθμό βήματος) από το PROGRESS.md τηρώντας τους κανόνες οικονομίας tokens.
---

# Εκτέλεση Βήματος Redesign

## Οδηγίες Εκτέλεσης
1. **Ανάγνωση Context:** Διάβασε υποχρεωτικά πρώτα τα `AGENTS.md`, `ARCHITECTURE.md` και `PROGRESS.md`.
2. **Επιλογή Βήματος:**
   - Αν ο χρήστης έδωσε παράμετρο (π.χ. `/step 3`), εντόπισε το αντίστοιχο βήμα στο `PROGRESS.md`.
   - Αν δεν έδωσε παράμετρο (σκέτο `/step`), εντόπισε το **πρώτο μη ολοκληρωμένο (`[ ]`) βήμα** στο `PROGRESS.md`.
3. **Στοχευμένη Υλοποίηση:**
   - Διάβασε ΜΟΝΟ τα αρχεία που αναφέρονται στο συγκεκριμένο βήμα (και τα σχετικά τμήματα των `01_*.md`–`06_*.md` αν χρειάζονται μαθηματικοί τύποι).
   - Εφάρμοσε τις αλλαγές συγχρονισμένα σε backend (FastAPI/SQLite) και frontend (Vanilla JS/HTML/CSS).
4. **Έλεγχος & Ενημέρωση Κατάστασης:**
   - Βεβαιώσου ότι δεν υπάρχουν syntax/import errors.
   - Ενημέρωσε υποχρεωτικά το `PROGRESS.md` (σημείωσε `[x]` στο βήμα, γράψε ποια αρχεία τροποποιήθηκαν και τι μένει για το επόμενο).
   - Αν προστέθηκαν, διαγράφηκαν ή μετονομάστηκαν αρχεία, πίνακες ή API routes, ενημέρωσε συνοπτικά και το `ARCHITECTURE.md`.
5. **Αναφορά:** Δώσε στον χρήστη μια σύντομη περίληψη (3-5 bullet points) του τι έγινε, και:
   - Αν υπάρχει επόμενο `[ ]` βήμα στο `PROGRESS.md`, ανέφερε ρητά τον **τίτλο, το `[Δυσκολία: <level> | Model: <model> | Αιτιολόγηση επιλογής]` και τα αρχεία του επόμενου βήματος** ώστε ο χρήστης να ανοίξει νέο chat με το σωστό μοντέλο.
   - Αν ολοκληρώθηκαν όλα τα βήματα, πρότεινε στον χρήστη να τρέξει στο ίδιο chat `/clean-progress` με **Gemini 4 Hydrogen (Low)**.

## Testing Rules (Strict)
- **Python Executable:** ALWAYS run pytest using `python3.10.exe -m pytest -v` (NEVER `python -m pytest` or bare `pytest`).
- **Per-Step Testing:** At the end of each `/step`, DO NOT run the entire test suite during multi-step refactors. Instead:
  1. Update existing tests ONLY for the modules modified in the current step.
  2. Write new unit/integration tests covering any new endpoints, schemas, or business logic created in the current step.
  3. Run ONLY the targeted test file(s) for the current step (e.g., `python3.10.exe -m pytest tests/test_<module>.py -v`) and ensure they pass before marking the step complete.
- **Full Suite:** Run the full test suite (`python3.10.exe -m pytest -v`) only at the final step of a plan or when explicitly requested.

