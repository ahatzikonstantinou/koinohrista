# PROGRESS.md — Φάση 5B: Bill Ingestion Service, 1-to-N Split & `pending_review` UI/API

> **Επιλεγμένη Αρχιτεκτονική:**
> - **Backend (`IngestionService` + `/api/v2/ingestion/*`):** Upload παραστατικού με lazy TTL cleanup (>24h για προστασία SD στο RPi4), 2-Tier OCR extraction (Tier 1 `pypdf`/JSON/XML με 0 quota, Tier 2 με grace handling όταν `quota == 0`), ουρά `pending_review`, `confirm` με `1-to-N Split` εντός του ίδιου Silo (αυστηρός έλεγχος αθροίσματος `Decimal`), επιλογή `include_in_monthly_sheet` vs `specific_bill`, μεταφορά αρχείου στο `ExpenseBill.receipt_document_path` και append-only `iam_audit_logs`. Όλα τα endpoints προστατεύονται από `SiloPolicyEngine` (404 Zero Enumeration).
> - **Presenter & Frontend:** `IngestionPresenter` + Vanilla JS view στο Main Workspace Shell (`/`) με αυστηρό Zero Dead UI (απόκρυψη σε `DisabledOcrProvider` ή `Tenant`/`Field_Staff`), client-side `<canvas>` resize (`<=1200px`, JPEG `0.82`) **μόνο για εικόνες** (τα `.pdf` ανεβαίνουν αυτούσια `<=5 MB`), διακριτικό AI OCR quota badge (`ok` / `warning` / `exhausted` χωρίς μπλοκάρισμα), `pending_review` drawer και φόρμα `1-to-N Split` με `parseDecimalInput` & πλήρες i18n (`el.json`/`en.json`).

---

## Πλάνο Υλοποίησης (7 Ατομικά Βήματα)

1. Βήμα 1: `IngestionService` Core — Upload, Lazy TTL Cleanup & 2-Tier Extraction
2. Βήμα 2: `IngestionService` — Confirm, 1-to-N Split, Discard & Audit Logs
3. Βήμα 3: FastAPI Ingestion Router (`/api/v2/ingestion/*`)
4. Βήμα 4: `IngestionPresenter` (Zero Dead UI & Quota Status)
5. Βήμα 5: Frontend Ingestion View, `<canvas>` Resize & Quota Badge + i18n
6. Βήμα 6: `pending_review` Drawer, `1-to-N Split` Form & Main Shell Integration
7. Βήμα 7: Τελική Επαλήθευση, Full Test Suite & `ARCHITECTURE.md`
