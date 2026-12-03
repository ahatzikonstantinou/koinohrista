# Κοινόχρηστα

Εφαρμογή διαχείρισης ακινήτων, ενοικίων και κοινοχρήστων.

## Εκτέλεση

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
uvicorn app.main:app --reload
```
