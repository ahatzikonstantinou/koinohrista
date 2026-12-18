# ARCHITECTURE.md — Χάρτης Πλοήγησης (Koinohrista v2)

> Συμπυκνωμένος χάρτης (< 250 γραμμές). Οι λεπτομερείς επιχειρησιακές προδιαγραφές βρίσκονται στα `docs/FINAL_SYSTEM_ARCHITECTURE.md`, `docs/PRD_v3.md`, `docs/V2_TRANSITION_ROADMAP.md` και `docs/01_*.md`–`docs/06_Open_Banking.md`.

## 1. Στόχος & Stack

- Clean-slate v2 εφαρμογή διαχείρισης ακινήτων, ενοικίων και κοινοχρήστων.
- Backend: Python 3.11+, FastAPI, Uvicorn, SQLAlchemy 2.0, Alembic, Pydantic.
- Database: DB-agnostic SQLAlchemy μέσω `DATABASE_URL`; dev/RPi4 SQLite 3 με WAL και foreign keys.
- Frontend: HTML5, CSS3, Vanilla ES6+ modules, native `<dialog>`, χωρίς build step/frameworks.
- FOSS-only, τοπικά static assets, offline-capable LAN operation.
- Windows dev -> Raspberry Pi 4 ARM64 production; `pathlib.Path` για paths.

## 2. Runtime & Entry Points

- `app/main.py`: FastAPI app, lifespan, logging, exception handlers, `/health`, `/static`, routers.
- `app/database.py`: engine/session factory, dialect guard για SQLite PRAGMAs, Alembic upgrade.
- `app/cli.py`: headless admin/grace CLI.
- `app/routers/pages.py`: HTML/PWA shell routes.
- `app/routers/auth.py`: login/logout, organization switch, magic-link routes.
- `app/routers/iam_admin.py` + `_iam_platform_org_routes.py`: IAM, platform organizations.
- `app/routers/settings.py`: profile, password, 2FA, templates.
- `app/routers/buildings.py`, `leases.py`, `expenses.py`, `common_charges.py`, `payments.py`, `reports.py`: domain APIs.
- `app/routers/ingestion.py`, `_supply_accounts_routes.py`: bill ingestion and supply connectors.
- `app/routers/ui.py`: thin UI context/dashboard/units/portal endpoints.
- `app/routers/data_io.py`: import/export/PDF.

## 3. Database & Domain

- SQLAlchemy 2.0 Core + IAM + Ingestion + Templates schema.
- 26 ORM models: core property/ledger (incl. `BuildingTask`), 7 IAM, 3 ingestion, document templates.
- Alembic migrations `0001`–`0009` στο `alembic/versions/`.
- `app/db/models/`: SQLAlchemy models, append-only audit guard.
- `app/db/types.py`: DB-agnostic decorators (`MoneyDecimal`, `UTCDateTime`, `UUIDString`).
- `app/domain/`: immutable/slotted records for building, IAM, ingestion, ledger.
- Public UUIDs only at API/UI boundaries.
- No raw SQLite-specific queries in business logic.

## 4. Hexagonal Ports & Repositories

- `app/repositories/interfaces.py`: building/ledger repository ports.
- `app/repositories/iam_interfaces.py`: IAM repository port.
- `app/repositories/ingestion_interfaces.py`: ingestion repository port.
- `app/repositories/building_repo.py`: SQLAlchemy building adapter.
- `app/repositories/ledger_repo.py`: SQLAlchemy ledger adapter.
- `app/repositories/iam_repo.py`: SQLAlchemy IAM adapter.
- `app/repositories/ingestion_repo.py`: SQLAlchemy ingestion adapter.
- Repository methods are scoped by organization and return domain records.

## 5. IAM, Security & Policy

- `app/iam/interfaces.py`: `ActorContext`, auth provider port, session/magic-link DTOs.
- `app/iam/_auth_helpers.py`: Argon2, token hashing, UTC, locale helpers.
- `app/iam/step_up.py`: shared password/TOTP step-up verification.
- `app/iam/local_provider.py`: built-in auth provider.
- `app/iam/dependencies.py`: FastAPI auth/current actor/platform-org dependencies.
- `app/iam/policy_engine.py`: 3-Silo policy engine.
- `app/iam/_policy_break_glass.py`, `_policy_magic_links.py`: policy helpers.
- `app/iam/crypto.py`: MultiFernet AES-256, HKDF, HMAC IBAN lock.
- `app/iam/magic_links.py`: invite/claim/magic-link lifecycle.
- `app/iam/subscription_guard.py`: SaaS quota/status guard; self-hosted no-op.
- Zero Enumeration: denied resources return HTTP 404.

## 6. Application Services

- Pure hexagonal services under `app/services/`; no top-level SQLAlchemy/FastAPI imports.
- `property_service.py`: buildings, allocation profiles, apartments, unit owners.
- `lease_service.py`: leases, renewals, termination, lease payers.
- `account_service.py`: profile/password/2FA.
- `iam_admin_service.py`: IAM users, roles, GDPR, magic links.
- `platform_org_service.py`: platform organization CRUD, initial admin, soft delete, self-recovery.
- `_platform_org_lifecycle.py`: platform organization reactivation and self-admin lifecycle operations.
- `common_charges_service.py`, `expense_service.py`, `payment_service.py`: ledger workflows.
- `onboarding_service.py`, `setup_service.py`: first-run and invite flows.
- `template_service.py`: receipt/notice templates.
- `supply_account_service.py`: encrypted connector configuration and sync.
- `oil_service.py`: oil purchases, tank balances (create/update/delete + FIFO), What-If.
- `building_task_service.py`: building tasks CRUD (`BUILDING_SILO` RBAC + Zero Enumeration).

## 7. Calculation Engines & Importer

- `app/engines/`: pure stateless calculations, zero framework/DB imports.
- `allocation_engine.py`: occupancy and expense/meter allocation.
- `billing_cycle_engine.py`: monthly/annual billing.
- `split_ledger_engine.py`: consolidated assessments, 1-to-N split, carryover.
- `inventory_settlement_engine.py`: oil tank and FIFO/weighted-average settlement.
- `escrow_deposit_engine.py`: deposits and compliance.
- `app/importer/`: canonical workbook schema, XLSX/ODS readers, parser, atomic commit.
- `scripts/convert_personal_ods.py`: legacy personal ODS migration.
- Helper sheets/columns and `Sheet1`/`Sheet2` are excluded.

## 8. Presenters & API Contracts

- `app/presenters/`: pure view models for UI context, dashboard, units, settings, reports, ingestion.
- `app/schemas/`: Pydantic v2 request/response schemas, UUID-only and masked outputs.
- `app/routers/`: thin `def` endpoints; business logic stays in services.
- `GET /api/v2/settings/context`: capabilities, deployment/subscription status.
- `POST /api/v2/auth/switch-organization`: current session organization/role mutation.
- `GET/POST /api/v2/iam/organizations`: platform organization list/create.
- `PATCH/DELETE /api/v2/iam/organizations/{org_uuid}`: update/soft-delete.
- `POST /api/v2/iam/organizations/{org_uuid}/grant-self-admin`: self-recovery.
- `POST /api/v2/iam/organizations/{org_uuid}/reactivate`: audited step-up reactivation for dormant organizations.
- `GET /api/v2/iam/users`: organization-user summaries include `pending_invite_status` (`none|pending|expired|revoked`) and safe active magic-link metadata; default filtering retains only active users plus active pending org-admin invites.
- Platform organization endpoints require `actor.is_platform_admin is True`; otherwise 404.
- Apartment create/update/out contracts exclude legacy mill fields; allocation shares are exposed only through allocation-profile contracts and strict schemas reject legacy mill keys.

## 9. Frontend

- `app/frontend/index.html`: main workspace shell.
- `app/frontend/setup.html`, `claim.html`: onboarding shells.
- `app/frontend/css/`: tokens, base, workspace, portal.
- `app/frontend/js/core/`: i18n, same-origin API, store, DOM primitives.
- `app/frontend/js/main_shell.js`, `_shell_controls.js`, `_shell_mobile_nav.js`, `_shell_enhancements.js`: shell orchestration, mobile drawer, numeric/currency helpers.
- `app/frontend/js/views/`: lazy-loaded workspace views.
- `app/frontend/js/views/settings.js` + `_settings_platform_tab.js`: platform org settings.
- `app/frontend/js/views/_settings_iam_*`: IAM management.
- `app/frontend/js/views/tasks.js`, `_unit_*`, `_lease_*`, `_expenses_*`, `_payments_*`: domain UI.
- `app/frontend/js/views/ingestion.js` + `_ingestion_*`: ingestion/supply UI.
- `app/frontend/js/_fab_action_menu.js`: capability-aware mobile FAB action menu.
- `app/frontend/js/main_shell.js`: global locale-aware decimal input sanitizer and currency suffix decorator.
- `app/frontend/js/portals/`: minimal tenant portal.
- `app/frontend/locales/{el,en}.json`: synchronized i18n keys.
- Responsive table-to-card at `<768px`; sticky global period context.
- Sticky topbar includes month `‹`/`›` steppers, 1-click `EL`/`EN` toggle, `<768px` collapsible summary bar, and `<1024px` hamburger slide-over drawer (`#mobile-nav-drawer`); desktop sidebar scrolls independently (`sticky`).
- Top bar organization switcher is visible only for platform admins with >=2 active orgs.
- Native dialogs are used for create/edit/delete flows.
- `data-guide-id` belongs only in main workspace DOM, never inside dialogs/portals.

## 10. Testing & Verification

- Tests live in `tests/`.
- Strict executable: `python3.10.exe -m pytest -v`.
- Per-step: targeted test files only.
- Final/full plan: full suite.
- Contract tests cover frontend frameworks/CDNs, i18n, JS size, dialogs, guide hooks, PWA, and hardcoded UI strings.
- Service/API tests cover platform-admin 404 gate, soft delete, exact-name confirmation, step-up, self-recovery, session mutation, and repository signatures.
- Current verified state: **722 passed, 1 warning**.

## 11. Current Architecture Notes

- Platform organization management is implemented through `PlatformOrgService`, thin FastAPI routes, settings capability, Settings tab, and top-bar switcher.
- Organization switching mutates the current `IamSession` atomically and preserves the active role when valid.
- Platform organization deletion is soft (`is_active=False`), requires exact name plus step-up, and blocks active-session deletion.
- Platform organization reactivation is an audited, platform-admin-only step-up operation through `POST /api/v2/iam/organizations/{org_uuid}/reactivate`; it does not expose an editable `is_active` toggle.
- Alembic migration `0006_remove_apartment_mills.py` moves legacy apartment weights into `AllocationProfileShare` records, normalizes active profile coverage to 1000.0000‰, and removes the three apartment mill columns.
- Allocation Profiles are the sole source of truth for general/heating/elevator allocations; importer/exporter, oil What-If, calculation engines, API contracts and UI controls use profile shares rather than apartment mill fields.
- Unit card contracts no longer expose per-apartment general/heating/elevator mill fields; allocation shares remain in Allocation Profile contracts and calculation workflows.
- Building view preserves active main tab and oil sub-tab across period changes, presenting Heating Oil via 3 segmented sub-tabs (Calculator/Preview, Purchases, Tank Balances); Apartment CRUD omits legacy utility meter fields.
- Settings IAM tab is restricted to `org_admin` (`can_manage_org_users`); user creation and role grants infer `scope_type` automatically from the selected role across all organization resources.
- Mobile navigation uses a topbar hamburger slide-over drawer (`<1024px`) paired with a capability-aware FAB action popover; the Reports view implements the canonical `mount({root, context, store, navigate})` shell contract.
- Alembic `0007` drops `apartments.utility_meters_json`; Alembic `0008` adds `previous_reading`, `current_reading`, and `rollover_max` to `allocation_profile_shares` with `allocation_method="metered"` and country-filtered allocation methods.
- Heating oil tank balances support audited `PATCH`/`DELETE` with automatic `cm -> liters` and FIFO recalculation; Building Tasks (`BuildingTask`, Alembic `0009`, `/api/v2/buildings/{uuid}/tasks*`, `tasks.js`) provide building-level task tracking (`BUILDING_SILO`: admin R/W, owner read-only, tenant 404).
- Expenses (`expenses.js`) and Payments (`payments.js`) support the 3-mode period quick filter (`period`, `range` with `date_from`/`date_to`, `all`) across presenters, routers, and UI toolbars.
