# Koinohrista — Property, Rent & Utilities Management

A self-hosted web application for managing residential properties, leases, monthly shared utilities, unified expenses & supplies, heating oil tank settlements, recurring maintenance tasks, rent receipts, utility notices, and intercom/doorbell labels.

## Architecture & Tech Stack
* **Backend:** Python 3.10+, FastAPI, Uvicorn, SQLAlchemy 2.0, SQLite 3 (WAL mode), OpenPyXL / ODFPy / xlrd, Jinja2 + WeasyPrint.
* **Frontend:** Pure Vanilla HTML5, CSS3, and ES6+ Modules with built-in Greek/English i18n (zero external JS/CSS frameworks or Node.js dependencies).
* **Storage:** Local SQLite database (`koinohrista.db` in project root, or `$KOINOHRISTA_DATA_DIR` when configured) with online `.db` and 14-sheet `.xlsx` backups.

## Key Features
1. **Dashboard (`#/episkopisi`):** Monthly/yearly KPIs, building reserve fund tracking, active leases, unpaid rent/utilities, special-tracking expenses, and recurring reminders/To-Do tasks.
2. **Monthly Utilities Sheet (`#/koina`):** Automated distribution of regular and heating expenses (including the 30% owner / 70% active tenants redistribution rule for closed apartments) with carryover balances and PDF export.
3. **Supplies, Expenses & Heating Oil (`#/paroxes`):** Unified management of recurring supplies (with meter readings), 3-mode expenses (profile, apartments, owner-only), unsettled expense tracking, recurring schedules, and heating oil tank settlements.
4. **Tenant Payments, Receipts & Open Banking (`#/pliromes`):** FIFO/Pin/Advance payment settlement with receipt lock, PDF receipt/notice generation, and PSD2 Open Banking transaction matching.
5. **Properties & Leases (`#/akinita`, `#/enoikiastes`):** Full CRUD for buildings (with reserve fund), apartments, allocation profiles, deposits, lease renewals, and historical balances.
6. **Print Template Designer & Doorbell Labels (`#/schediasths`, `#/koudounia`):** Customizable HTML templates for receipts and notices (with signature upload and `.html` import/export) plus custom-sized (`mm`) doorbell label PDFs.
7. **Excel Import / Export & Backup (`#/excel`):** Round-trip 14-sheet `.xlsx` import/export, legacy spreadsheet migration, and safe SQLite online backup.

## Project Structure
See [ARCHITECTURE.md](ARCHITECTURE.md) for the complete file tree, database table map, and frontend-to-backend route mapping.

## Local Development Setup

### Prerequisites
* **Python 3.10+** (recommended: Python 3.11+)
* No Node.js, npm, or frontend build tools are required.

### Installation & Run (Linux / macOS / Standard Windows Python)
```bash
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload
```

### Installation & Run (Windows Store Python / OneDrive Dev)
When developing inside a OneDrive-synced folder on Windows, store the SQLite DB and logs outside OneDrive (e.g., `C:\temp\koinohrista`) and run without a venv:
```powershell
[Environment]::SetEnvironmentVariable("KOINOHRISTA_DATA_DIR", "C:\temp\koinohrista", "User")
py -3.10 -m pip install -r requirements.txt
py -3.10 -m uvicorn app.main:app --reload
or
python3.10.exe -m uvicorn app.main:app --port 8001 --reload --reload-dir app
```
Open `http://127.0.0.1:8000` in your browser.

### Encryption Master Key (`KOINOHRISTA_MASTER_KEY`)
Sensitive fields (building/owner IBANs, tax IDs, 2FA TOTP secrets, and connected supply credentials) are encrypted at rest via `FieldCryptoService` (`MultiFernet` + HKDF-SHA256). Saving or updating any of these fields requires `KOINOHRISTA_MASTER_KEY` to be set in the server environment.

1. **Generate a secure key:**
   ```powershell
   python3.10.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
2. **Set it before starting `uvicorn`:**
   * **Current PowerShell session only:**
     ```powershell
     $env:KOINOHRISTA_MASTER_KEY = "<PASTE_GENERATED_KEY_HERE>"
     ```
   * **Persistent Windows user environment variable (restart terminals/IDE afterwards):**
     ```powershell
     [Environment]::SetEnvironmentVariable("KOINOHRISTA_MASTER_KEY", "<PASTE_GENERATED_KEY_HERE>", "User")
     ```
   * **Linux / macOS:**
     ```bash
     export KOINOHRISTA_MASTER_KEY="<PASTE_GENERATED_KEY_HERE>"
     ```

> **Important:** Keep this key stable across restarts. If you ever rotate keys, pass comma-separated keys (`new_key,old_key`) so existing encrypted records remain readable.

### Inspecting Environment Variables
On startup, the application logs all Koinohrista environment variables (with sensitive values masked) and emits a warning if `KOINOHRISTA_MASTER_KEY` or IANA time zone data is missing.

To inspect the currently active environment variables in your shell:
* **Windows PowerShell:**
  ```powershell
  Get-ChildItem Env: | Where-Object { $_.Name -match 'KOINOHRISTA|DATABASE_URL|PYTHONTZPATH|AUTH_PROVIDER|DEPLOYMENT_MODE|ENABLE_|RENT_|BILL_CONNECTOR|DB_' } | Sort-Object Name
  # Or list every environment variable:
  Get-ChildItem Env: | Sort-Object Name
  ```
* **Linux / macOS:**
  ```bash
  env | grep -E 'KOINOHRISTA|DATABASE_URL|PYTHONTZPATH|AUTH_PROVIDER|DEPLOYMENT_MODE|ENABLE_|RENT_|BILL_CONNECTOR|DB_' | sort
  # Or list every environment variable:
  printenv | sort
  ```

### Time Zone Data (`PYTHONTZPATH`) on Windows
Property jurisdiction, rent billing cutoffs, DST transitions, and schedulers resolve IANA time zones (such as `Europe/Athens` and `UTC`) through Python's standard-library `zoneinfo` module. Because Windows does not ship system TZif files and `tzdata` is not pinned in `requirements.txt`, starting the app or running tests on Windows without local IANA data fails with `EngineValidationError: IANA time zone '...' is unavailable`.

Provide compiled TZif files using **one** of the following methods:

1. **Dedicated TZif directory via `PYTHONTZPATH` (recommended for isolated/shared TZif data):**
   Extract the open-source IANA `tzdata` package into a standalone folder outside OneDrive (e.g., `C:\temp\koinohrista_tzdata`):
   * **Standard Windows Python:**
     ```powershell
     python -m pip install --upgrade tzdata --target C:\temp\koinohrista_tzdata
     ```
   * **Windows Store Python (`python3.10.exe`):** Windows Store Python enables `install.user='yes'` in its default `pip` configuration, which causes `ERROR: Can not combine '--user' and '--target'`. Override `PIP_USER=0` for that command:
     ```powershell
     $env:PIP_USER = "0"; python3.10.exe -m pip install --upgrade tzdata --target C:\temp\koinohrista_tzdata; Remove-Item Env:PIP_USER
     ```
   Point `PYTHONTZPATH` to the `tzdata\zoneinfo` subdirectory inside the target folder (which directly contains `UTC`, `Europe\Athens`, etc. — e.g. if `--target C:\temp\koinohrista\tzdata` was used, the path is `C:\temp\koinohrista\tzdata\tzdata\zoneinfo`):
   * **Current PowerShell session only:**
     ```powershell
     $env:PYTHONTZPATH = "C:\temp\koinohrista_tzdata\tzdata\zoneinfo"
     ```
   * **Persistent user environment variable (restart terminals/IDE afterwards):**
     ```powershell
     [Environment]::SetEnvironmentVariable("PYTHONTZPATH", "C:\temp\koinohrista_tzdata\tzdata\zoneinfo", "User")
     ```
   *(Alternatively, you may point `PYTHONTZPATH` to any directory of compiled TZif files copied from a Linux/WSL `/usr/share/zoneinfo` tree. `PYTHONTZPATH` must always be an **absolute** path — relative paths are ignored by `zoneinfo` — and multiple directories can be separated with `;` on Windows or `:` on POSIX.)*

2. **Inside user site-packages (Windows Store Python without `--target`) or a local `.venv`:**
   If you install `tzdata` directly without `--target`:
   ```powershell
   python3.10.exe -m pip install --upgrade tzdata
   ```
   (or `pip install tzdata` inside a `.venv`), Python's `zoneinfo` finds the installed `tzdata` package automatically without setting `PYTHONTZPATH`.

Verify that `zoneinfo` resolves both `UTC` and `Europe/Athens` before running the server or tests:
```powershell
python3.10.exe -c "from zoneinfo import ZoneInfo; print(ZoneInfo('UTC'), ZoneInfo('Europe/Athens'))"
```

### Running Tests
```bash
pytest -v
# Windows Store Python (with PYTHONTZPATH configured as above):
python3.10.exe -m pytest -v
```

---

## Production Deployment on Raspberry Pi 4 (ARM64 / Raspberry Pi OS)

### 1. System Dependencies (WeasyPrint & Python)
WeasyPrint requires native Pango, Cairo, and GDK-PixBuf libraries on ARM64 Linux:
```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip tzdata \
  libpango-1.0-0 libpangocairo-1.0-0 libgdk-pixbuf-2.0-0 \
  libffi-dev shared-mime-info fonts-dejavu-core
```
*(The `tzdata` OS package provides `/usr/share/zoneinfo`, so `PYTHONTZPATH` does not need to be set on Raspberry Pi OS unless overriding with a custom TZif directory via `Environment="PYTHONTZPATH=/path/to/zoneinfo"` in the `systemd` unit.)*

### 2. Application & Persistent Data Setup
Keep the application code in `/opt/koinohrista` and persistent data (`koinohrista.db`, `logs/`) in `/var/lib/koinohrista`:
```bash
sudo mkdir -p /opt/koinohrista /var/lib/koinohrista/logs
sudo chown -R USER:USER /opt/koinohrista /var/lib/koinohrista

# Copy/clone project files into /opt/koinohrista, then create venv:
cd /opt/koinohrista
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```
*(Note: Ensure `httpx` and `PyJWT` are included in `requirements.txt` if Open Banking PSD2 is enabled).*

### 3. `systemd` Service (`/etc/systemd/system/koinohrista.service`)
Create the service unit file so Koinohrista starts automatically on boot and restarts on failure:
```ini
[Unit]
Description=Koinohrista Property & Utilities Management
After=network.target

[Service]
Type=simple
User=pi
Group=pi
WorkingDirectory=/opt/koinohrista
Environment="KOINOHRISTA_DATA_DIR=/var/lib/koinohrista"
Environment="KOINOHRISTA_MASTER_KEY=<your-generated-fernet-key>"
Environment="PYTHONUNBUFFERED=1"
ExecStart=/opt/koinohrista/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```
*(Important: Keep `--workers 1` with SQLite WAL mode to prevent write-lock contention on Raspberry Pi SD cards/SSDs).*

Enable and start the service:
```bash
sudo systemctl daemon-reload
sudo systemctl enable koinohrista
sudo systemctl start koinohrista
sudo systemctl status koinohrista
```

### 4. Updates & Backups
* **Deploy updates:** Copy updated files to `/opt/koinohrista` (or `git pull`), then run `sudo systemctl restart koinohrista`.
* **Database backup:** Download `/api/export/db` from the UI, or use SQLite's online backup command:
  ```bash
  sqlite3 /var/lib/koinohrista/koinohrista.db ".backup '/var/lib/koinohrista/backup_\$(date +%F).db'"
  ```
* **Logs:** View live service logs via `journalctl -u koinohrista -f` or `/var/lib/koinohrista/logs/app.log`.
