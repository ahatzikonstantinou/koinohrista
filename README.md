# Koinohrista — Property, Rent & Utilities Management

A self-hosted web application for managing residential properties, leases, monthly shared utilities, heating oil deliveries, hourly-metered natural gas bills, rent receipts, utility notices, and intercom/doorbell labels.

## Architecture & Tech Stack
* **Backend:** Python 3.11+, FastAPI, SQLAlchemy 2.0, SQLite 3 (WAL mode), OpenPyXL, WeasyPrint.
* **Frontend:** Pure Vanilla HTML5, CSS3, and ES6+ Modules (zero external JS/CSS frameworks or Node.js dependencies).
* **Storage:** Local SQLite database (`koinohrista.db` in the project root) with automatic schema migrations and online `.db` backups.


## Key Features
1. **Dashboard (`#/episkopisi`):** Monthly and yearly overview of active leases, unpaid rent, utility balances, heating oil charges, prepayments, and tank balance shares.
2. **Monthly Utilities Sheet (`#/koina`):** Automated distribution of general and heating expenses (including the 30% owner / 70% active tenants redistribution rule for closed apartments) with PDF export.
3. **Utility Bills & Tenant Payments (`#/logariasmoi`, `#/pliromes`):** Full tracking of monthly expenses, partial or full rent/utility payments, and receipt history.
4. **Heating Oil Management (`#/petrelaio`):** Fuel purchases with centimeter level tracking, immutable per-tenant charge snapshots, payment/prepayment linking, and tank residual measurements.
5. **Natural Gas Billing (`#/aerio`):** Proportional cost splitting for interim (*Έναντι*) and clearing (*Εκκαθαριστικός*) bills based on apartment hour-meter readings.
6. **Properties & Leases (`#/akinita`, `#/enoikiastes`):** Full CRUD for buildings, apartments (with `includes_utilities` support), and non-overlapping tenant lease histories.
7. **Print Template Designer & Doorbell Labels (`#/schediasths`, `#/koudounia`):** Customizable HTML templates for rent receipts and utility notices (with signature upload and `.html` import/export) plus custom-sized (`mm`) doorbell label printing.
8. **Excel Import / Export & Backup (`#/excel`):** Round-trip `.xlsx` import/export and safe SQLite online backup.

## Project Structure
```text
koinohrista/
├── app/
│   ├── main.py              # FastAPI application & static file serving
│   ├── database.py          # SQLite engine (WAL mode) & auto-migrations
│   ├── calculator.py        # Core calculation engine for utilities, oil & gas
│   ├── importer.py          # Excel (.xlsx) workbook importer
│   ├── pdf_generator.py     # HTML/PDF rendering for receipts, notices & labels
│   ├── models/models.py     # SQLAlchemy 2.0 ORM models
│   ├── routers/             # REST API routers
│   └── frontend/            # Vanilla HTML5, CSS3 & ES6+ Modules
├── koinohrista.db           # Local SQLite database (git-ignored)
└── requirements.txt
```

## Execute
```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload
```
