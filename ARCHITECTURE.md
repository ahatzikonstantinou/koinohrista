# ARCHITECTURE.md — Χάρτης Πλοήγησης Κώδικα (Koinohrista v2 — Clean-Slate Μετάβαση)

> Συμπυκνωμένος χάρτης πλοήγησης (< 250 γραμμές). Για αρχιτεκτονικές & επιχειρησιακές προδιαγραφές v2 συμβουλευτείτε τα `docs/FINAL_SYSTEM_ARCHITECTURE.md`, `docs/PRD_v3.md`, `docs/V2_TRANSITION_ROADMAP.md` και `docs/01_*.md`–`docs/06_Open_Banking.md`. Τα αρχεία **500+ γραμμών** σημειώνονται με **`[500+]`**.

---

## 1. Πραγματικό Δέντρο Αρχείων (Μετά τη Φάση 5C — Pluggable Portal & Email Connectors)

```text
koinohrista/
├── AGENTS.md / README.md / requirements.txt   # Κανόνες AI, οδηγίες εκκίνησης/RPi4 systemd deploy & εξαρτήσεις Python (+alembic, argon2-cffi, cryptography)
├── alembic.ini & alembic/                     # DB-agnostic Alembic config (`env.py` -> `app.db.models`, `render_as_batch=True`, `versions/0001_v2_core_schema.py`, `versions/0002_iam_foundation.py`, `versions/0003_security_audit_and_crypto.py`, `versions/0004_bill_ingestion_core.py`)
├── koinohrista.db                             # Βάση SQLite 3 (WAL mode) & logs/ — προεπιλογή στο root ή στο $KOINOHRISTA_DATA_DIR
├── app/
│   ├── __init__.py                            # Package marker (1 λ.)
│   ├── main.py                                # Minimal v2 FastAPI app, lifespan (`init_database()` + `ENABLE_BILL_CONNECTOR_SCHEDULER`), logging middleware, global exception handler, `/static` mount (`_HardenedStaticFiles`), `GET /health`, `auth_router`, `data_io_router`, `ingestion_router`, `ui_router` & `pages_router`
│   ├── database.py                            # DB-agnostic engine factory (`DATABASE_URL`, `create_db_engine`), dialect-guarded SQLite PRAGMAs, `NAMING_CONVENTION`, `Base`, `SessionLocal`, `get_db` & `init_database()` (`_run_alembic_upgrade_head`)
│   ├── countries/                             # Declarative Country Packs (zero DB/framework deps)
│   │   ├── __init__.py                        # Public exports (`CountryPack`, `EffectiveConfig`, `CountryRegistry`, `ModuleDisabledError`, `require_module_enabled`, `validate_property_identifiers`)
│   │   ├── gr.json                            # Ελλάδα: προεπιλογές (EUR, monthly_actual, 30%/70%, 3.6%), property_identifiers (ΚΑΕΚ/ΑΤΑΚ), utility_meters, insurance_rules (ΕΝΦΙΑ)
│   │   └── registry.py                        # Cascade resolver (`CountryPack -> Building -> Unit -> User_Locale`), `has_oil_tank` guard (HTTP 400) & metadata validator
│   ├── db/
│   │   ├── __init__.py                        # Package marker
│   │   ├── types.py                           # DB-agnostic SQLAlchemy TypeDecorators (`MoneyDecimal`, `UTCDateTime`, `UUIDString`)
│   │   └── models/                            # Καθαρό v2 DB-agnostic SQLAlchemy 2.0 Core + IAM + Ingestion Schema (24 ORM models)
│   │       ├── __init__.py                    # Re-exports όλων των 24 v2 ORM μοντέλων + `AuditLogImmutableError`
│   │       ├── building.py [500+]             # Building (+iban_encrypted/iban_hmac), Apartment (+country-agnostic JSONs), UnitOwner (+temporal ownership, CheckConstraints & payout_iban_encrypted/hmac), AllocationProfile(+Share), Lease, LeasePayer, OilPurchase, OilTankBalance
│   │       ├── ingestion.py                   # UtilitySupplyAccount (identifier_config_enc, polling 24–72h), OcrMonthlyQuota (UNIQUE scope+period), BillIngestionJob (non-unique scoped SHA-256 index, status/expires_at)
│   │       ├── iam.py                         # IamOrganization, IamUser, IamUserRole, IamEmergencyDelegation, IamMagicLink, IamSession, IamAuditLog (+append-only ORM guards)
│   │       └── ledger.py                      # CommonChargeStatement, CommonChargeAssessment, ExpenseBill (+contract_number, payment_reference_code, ingestion_source, verification_status), Payment, PaymentAllocation
│   ├── domain/
│   │   ├── __init__.py                        # Re-exports όλων των pure domain dataclasses (zero framework imports)
│   │   ├── building.py                        # Frozen/slotted domain records: Building, Apartment (+property_identifiers/utility_meters), UnitOwner (+temporal valid_from/to, is_current), AllocationProfile(+Share), Lease, LeasePayer, OilTankBalance, OilPurchase
│   │   ├── iam.py                             # Frozen/slotted IAM domain records: IamOrganizationRecord, IamUserRecord, IamUserRoleRecord, IamEmergencyDelegationRecord, IamMagicLinkRecord, IamSessionRecord, IamAuditLogRecord
│   │   ├── ingestion.py                       # Frozen/slotted Bill Ingestion records: UtilitySupplyAccountRecord, OcrMonthlyQuotaRecord, OcrQuotaStatus, BillIngestionJobRecord + quota (25/15), status/source constants & SUPPLY_ACCOUNT_AUDIT_EVENTS
│   │   └── ledger.py                          # Frozen/slotted domain records: CommonChargeStatement, CommonChargeAssessment, ExpenseBill (+contract_number, payment_reference_code, ingestion_source, verification_status), Payment, PaymentAllocation
│   ├── engines/                               # Pure stateless domain calculation engines (zero SQLAlchemy / FastAPI / Repository imports)
│   │   ├── __init__.py                        # Public exports (`_common`, `allocation_engine`, `billing_cycle_engine`, `split_ledger_engine`, `inventory_settlement_engine` & `escrow_deposit_engine` API)
│   │   ├── _common.py                         # Exception hierarchy (400/422), `quantize_money` (`ROUND_HALF_UP`), `zero_if_dust` (`|x| <= 0.01`), `allocate_with_largest_remainder` & `to_decimal`
│   │   ├── _billing_rules.py                  # `validate_expense_bill` (future `bill_date=None`, `reminder_start_date` bounds) & shared profile/bill allocation helpers
│   │   ├── _billing_recurring.py              # Απλοποιημένη παραγωγή επαναλαμβανόμενων δαπανών (`RecurringWindow`, `RecurringExpenseTemplate`, `generate_recurring_expenses` βάσει `title`)
│   │   ├── _billing_annual.py                 # `reconcile_annual_budget_advance` (`annual_budget_advance` DE/FR/US: προκαταβολές vs απολογισμός, dust & verification guard)
│   │   ├── _split_ledger_payers.py            # Γενικευμένος επιμερισμός υποχρέων (`split_owner_liability` εξαιρώντας `bare_ownership`, `split_tenant_liability`, FX & `resolve_payment_credit` guard)
│   │   ├── allocation_engine.py [500+]        # `resolve_apartment_occupancy` (`Α`/`Κ`, `is_first_month`), `allocate_expense` (`per_mill` 30%/70%, `per_occupant`, `per_sqm`, `per_sqft`, `equal`) & `allocate_metered_utility` (παροχές με μετρητές & αντικατάσταση μετρητή §2.7)
│   │   ├── billing_cycle_engine.py            # Public facade & `build_monthly_actual_statement` (`monthly_actual` GR/ES/IT, §2.3.3 ordering & 0% line hiding)
│   │   ├── escrow_deposit_engine.py           # Εγγυήσεις (`landlord|escrow_bank|government_scheme`, απλός/σύνθετος τόκος `Mietkaution`, προθεσμίες συμμόρφωσης, εκκαθάριση επιστροφής) & Αποθεματικό Κτηρίου
│   │   ├── inventory_settlement_engine.py [500+] # Πετρέλαιο: `has_oil_tank` guard (400), αμφίδρομος υπολογισμός & What-If preview, `cm -> liters`, FIFO/Weighted-Avg αποτίμηση, ανεξάρτητο Move-Out/Move-In & προκαταβολές
│   │   └── split_ledger_engine.py [500+]      # Public facade: consolidated period assessments (`build_period_assessments`, `reconcile_assessments`), `specific_bill`, carryover (`|B_next|<=0.01`) & λεκτικά ενοικίου (§2.2.3)
│   ├── exporter/                              # Styled Human-Readable Roundtrip `.xlsx` Exporter (zero SQLAlchemy/FastAPI/Pydantic deps)
│   │   ├── __init__.py                        # Public exports (`ExcelExporter`, `ExportScope`, `ExcelTheme`, presets & sanitizers)
│   │   ├── _styles.py                         # JSON-serializable `ExcelTheme` (strict 6-digit HEX validation), 4 presets & `WorkbookStyles`
│   │   ├── _scope.py                          # `ExportScope` (Silo/building/unit/lease/section filters) & IBAN/ΑΦΜ masking helpers
│   │   ├── _worksheet_writer.py               # `SHEET_COLUMNS` specs, formula-injection sanitization & styled openpyxl writer
│   │   └── excel_exporter.py                  # `ExcelExporter` (`export_organization_to_xlsx` via Repo Ports & `export_bundle_to_xlsx`)
│   ├── frontend/                              # Pure Vanilla Web Standards UI Foundation (zero frameworks, zero Node/build step)
│   │   ├── index.html                         # Main Workspace HTML5 shell (`/`, Top Bar, Sidebar/Mobile Nav, Accessibility popover, Login `<dialog>`)
│   │   ├── manifest.json                      # Main Workspace PWA manifest (`start_url: "/"`, `scope: "/"`)
│   │   ├── css/
│   │   │   ├── tokens.css                     # Design System Tokens (`light|dark|high_contrast`, `warm|calm|custom`, `rem` 100/120/140%, `3rem` touch targets, Logical Properties, `--guide-offset-top`)
│   │   │   ├── base.css                       # Base reset, `rem` typography, Logical Properties, touch targets, `<dialog>`/`.dialog-drawer`/`[popover]`/`<details>`, skeleton loaders
│   │   │   ├── workspace.css                  # Sticky Top Bar, Sidebar/Mobile Bottom Nav + FAB, Bento Grid vs Table-to-Card (`<768px`), Heating Oil What-If & 8s Undo Toast
│   │   │   └── portal.css                     # Minimal Portal stylesheet: Anti-Phishing Trust Banner, 1-tap Copy-Helpers (`✓`), zero admin chrome
│   │   ├── icons/{app-icon,tenant-icon}.svg   # Τοπικά SVG PWA εικονίδια για Main Workspace & Tenant Portal
│   │   ├── js/
│   │   │   ├── utils.js                       # Pure ES6+ helpers (`parseDecimalInput`, `formatDecimalDisplay`, `formatCurrency`, `computeContrastTextColor`, `applyAccessibilityPreferences`)
│   │   │   ├── _shell_controls.js             # Main Shell DOM bindings, period/building/switcher/nav renderers, accessibility popover & login helpers
│   │   │   ├── main_shell.js                  # Main Workspace Shell orchestrator, auto-redirect (`shell_url !== "/"`), lazy `./views/*.js` router & `initMainShell()`
│   │   │   ├── views/                         # Lazy-loaded ES6+ workspace views
│   │   │   │   ├── dashboard.js               # Silo-scoped Bento KPIs, Pending Actions & conditional `OilSummaryCard` (`periodChanged`)
│   │   │   │   ├── heating_oil.js & _heating_oil_renderers.js # Αμφίδρομος υπολογιστής πετρελαίου (`inputmode="decimal"`/`<output>`), What-If & Zero Dead UI
│   │   │   │   ├── ingestion.js & _ingestion_renderers.js     # Upload/Camera `<canvas>` resize (`<=1200px`/0.82 images only), PDF `<=5MB`, Quota Badge & `pending_review`
│   │   │   │   ├── _ingestion_supply_accounts.js & _ingestion_supply_modal.js # Συνδεδεμένες Παροχές (Table-to-Card, masked badges, sync/unpause/delete) & country-aware `<dialog>` modal
│   │   │   │   ├── _ingestion_drawer.js & _ingestion_drawer_lines.js # Native `<dialog class="dialog-drawer">` 1-to-N Split Review (`parseDecimalInput`, `monthly_sheet` vs `specific_bill`)
│   │   │   │   ├── units.js & _units_renderers.js             # Adaptive Units (`bento_cards` 1-4 vs `compact_grid` 5+, `PATCH /preferences`, Table-to-Card `<768px`)
│   │   │   │   ├── _unit_drawer.js            # Native `<dialog class="dialog-drawer">` Side Drawer controller (zero `data-guide-id` in modal)
│   │   │   │   ├── _unit_drawer_sections.js   # Owners, Rent, Period Assessments (`<details>` read-only breakdown) & Specific Bills builders
│   │   │   │   └── _quick_payment_dialog.js   # Smart Pre-filled Quick Payment `<dialog>` (`inputmode="decimal"`, `<details>` disclosure, 8s Undo Toast)
│   │   │   ├── portals/                       # Minimal Portal ES6+ shells (zero admin chrome)
│   │   │   │   ├── tenant_portal.js           # Tenant Portal orchestrator (`/portal/tenant`, `periodChanged`, multi-role return & PWA install prompt)
│   │   │   │   └── _tenant_portal_renderers.js # Pure DOM builders για Anti-Phishing Trust Banner, 1-tap Copy-Helpers (`2s ✓`), `<details>` & PDFs
│   │   │   └── core/                          # Shared Vanilla ES6+ Core (unidirectional DAG, zero external deps)
│   │   │       ├── i18n.js                    # Loader `/static/locales/{lang}.json`, `t(key, params)` & DOM hydration (`data-i18n`, `data-i18n-aria`)
│   │   │       ├── api.js                     # Same-origin `fetch` client, `Idempotency-Key` (`randomUUID`/`getRandomValues`), i18n error mapping & `withButtonLock`
│   │   │       ├── store.js                   # Global Period (`periodChanged`), Building, Active Role (`roleChanged`), Context & `localStorage` FOUC cache
│   │   │       ├── _ui_dom.js                 # Safe DOM builders (`createEl`, `renderSkeleton`), native `<dialog>` helpers, Copy-Helper (`2s ✓`) & Web Share
│   │   │       └── ui_primitives.js           # Facade + 8s Delayed-Commit Undo Toast (`Idempotency-Key` + `keepalive` flush on `visibilitychange`/`pagehide`)
│   │   ├── locales/{el,en}.json               # Συγχρονισμένα δίγλωσσα λεξικά i18n (`meta`, `currencies`, `shells`, `roles`, `nav`, `dashboard`, `units`, `unit_card`, `auth`, `topbar`, `errors`, `quick_payment`, `undo_toast`, `heating_oil_whatif`, `tenant_portal`, `ingestion`)
│   │   └── portals/                           # Minimal Portal HTML entrypoints & ανεξάρτητα PWA manifests
│   │       ├── tenant.html                    # Minimal Tenant Portal HTML5 shell (`/portal/tenant`, `portal.css`, `popover="auto"`, zero admin chrome)
│   │       └── tenant.manifest.json           # Ανεξάρτητο Tenant Portal PWA manifest (`start_url: "/portal/tenant"`, `scope: "/portal/tenant"`)
│   ├── iam/                                   # Αποσυνδεδεμένο IAM υποσύστημα (εξαρτάται μόνο από IAMRepositoryPort, zero SQLAlchemy/FastAPI στα interfaces/provider)
│   │   ├── __init__.py                        # Public exports (`ActorContext`, `BaseAuthProvider`, `LocalBuiltInAuthProvider`, `BreakGlassService`, `MagicLinkService`, `SiloPolicyEngine`, DTOs/enums, εξαιρέσεις & lazy FastAPI dependencies)
│   │   ├── interfaces.py                      # Immutable Pydantic v2 `ActorContext`, `IssuedSession`, `IssuedMagicLink`, exceptions & `@runtime_checkable BaseAuthProvider`
│   │   ├── _auth_helpers.py                   # `Argon2PasswordService`, SHA-256 256-bit token helpers, UTC & user locale pack builders
│   │   ├── _policy_break_glass.py             # Pure Break-Glass policy evaluation, κληρονομικότητα grantor & υποχρεωτικό audit logging (`break_glass_access`)
│   │   ├── _policy_magic_links.py             # Pure magic-link policy validation & scope bounding helpers για `SiloPolicyEngine`
│   │   ├── break_glass.py                     # `BreakGlassService` state machine (`inactive -> pending_grace -> active`, `-> revoked`, `-> expired`) + transition audit logs
│   │   ├── crypto.py                          # `FieldCryptoService` (`MultiFernet` AES-256 + HKDF-SHA256 domain separation & `HMAC-SHA256` IBAN Lock, key rotation)
│   │   ├── magic_links.py                     # `MagicLinkService` (έκδοση, resolution & ανάκληση 256-bit magic links)
│   │   ├── local_provider.py [500+]           # `LocalBuiltInAuthProvider` (Argon2id login + transparent rehash, stateful sessions, magic links & Break-Glass facade)
│   │   ├── policy_engine.py                   # Pure `SiloPolicyEngine` (`BUILDING_SILO`/`OWNERSHIP_SILO`/`TENANCY_SILO`, `property_manager`, Break-Glass & `resolve_insurance_silo` XOR)
│   │   └── dependencies.py                    # FastAPI Auth & Silo Dependencies (`get_iam_repository`, `get_building_repository`, `get_auth_provider`, `get_silo_policy_engine`, `get_current_actor` [+magic link via cookie], `require_silo_access`, `require_insurance_silo_access` με 404 Zero Enumeration)
│   ├── importer/                              # Canonical Workbook Schema, FOSS Readers, Canonical Parser & Atomic Commit Service
│   │   ├── __init__.py                        # Public exports schema constants, DTOs, readers, canonical adapter & lazy service exports
│   │   ├── schema.py                          # `WorkbookBundle`, 10 frozen row dataclasses, `CANONICAL_SHEETS` (8 φύλλα), `_koinohrista_meta` (`2.0`) & Preview/Commit DTOs
│   │   ├── _cell_parsers.py                   # `clean_cell_value`, spreadsheet error filter, `parse_decimal_cell`, `parse_date_cell`, `parse_bool_cell` (el/en)
│   │   ├── readers.py                         # Unified `.xlsx`/`.ods`/`.xls` reader (`read_spreadsheet`) & DoS/Zip-Bomb guards (`<=10MB`, `<=50MB` ZIP, `<=5.000` rows)
│   │   ├── canonical_adapter.py [500+]        # `CanonicalExcelAdapter`: `_koinohrista_meta` validation, 8-sheet roundtrip parsing & natural-key cross-ref validation (zero DB/framework deps)
│   │   ├── _smart_synonyms.py [500+]          # Bilingual (`el`/`en`) synonyms, tonos/abbrev normalization, legacy/Helper filters & `ColumnProfile` value-pattern profiler (zero DB/framework deps)
│   │   ├── _smart_extractors.py [500+]        # Normalized Smart Import row extractors (`el`/`en` months, `Α`/`Κ`, dual rent+utilities payments, split oil, summary skip)
│   │   ├── smart_adapter.py [500+]            # `SmartHeuristicAdapter`: 15-row & 2-row merged header detection, sheet/column scoring, `ImportPreview` & `mapping_overrides`
│   │   ├── _service_guards.py [500+]          # Silo RBAC authorization (`Org_Admin`/`Building_Admin`/`Unit_Owner`/`Tenant`), Zero Enumeration, IBAN/ΑΦΜ roundtrip protection & 10-min `PreviewTokenStore`
│   │   ├── _service_building_upserts.py [500+] # Idempotent building-domain upserts (buildings, apartments, owners, allocation profiles, leases, oil) via `BuildingRepositoryPort`
│   │   ├── _service_ledger_upserts.py         # Idempotent ledger upserts (expense bills, payments, carryovers) & pure `app/engines/` statement recalculation
│   │   └── service.py [500+]                  # `WorkbookImportService`: dry-run `preview()` & single-transaction atomic `commit()` (`append_upsert`/`replace_scope`, `IamAuditLog`, rollback)
│   ├── ingestion/                             # Pure validation, RPi4 security guards & hexagonal IngestionService
│   │   ├── __init__.py                        # Public exports (`inspect_and_guard_file`, `validate_*`, lazy `IngestionService`)
│   │   ├── file_guards.py [500+]              # Magic bytes (`%PDF-`/JPEG/PNG, αγνόηση Content-Type), `<=5 MB`, SHA-256, PDF/EXIF sanitization & `receipt_file_metadata_flag`
│   │   ├── _service_helpers.py                # Pure DTOs (`ConfirmBillLine`, `ConfirmIngestionResult`, `DiscardIngestionResult`), exceptions & `Decimal` 1-to-N Split helpers
│   │   ├── service.py [500+]                  # `IngestionService`: lazy 24h TTL staging cleanup, SHA-256 dedup, 2-Tier OCR, `list_pending_reviews`, `confirm_job` & `discard_job`
│   │   └── validators.py                      # ISO 11649 / Mod 97 RF validation (country-aware), `due_date >= issue_date`, `Decimal > 0` & `ValidationWarning`
│   ├── repositories/
│   │   ├── __init__.py                        # Re-exports `BuildingRepositoryPort`, `LedgerRepositoryPort`, `IAMRepositoryPort`, `IngestionRepositoryPort` & lazy adapters
│   │   ├── interfaces.py                      # Hexagonal Ports (`@runtime_checkable` `BuildingRepositoryPort`, `LedgerRepositoryPort` με pure domain types)
│   │   ├── iam_interfaces.py                  # Hexagonal IAM Port (`@runtime_checkable` `IAMRepositoryPort`, zero framework deps)
│   │   ├── ingestion_interfaces.py            # Hexagonal Ingestion Port (`@runtime_checkable` `IngestionRepositoryPort`: 17 μέθοδοι, zero framework deps)
│   │   ├── base.py                            # Generic SQLAlchemy 2.0 `BaseRepository` (`select()`, CRUD, tenant isolation & shared ORM/record helpers)
│   │   ├── _building_mappers.py               # Pure ORM <-> domain record mappers & field specs για `SQLAlchemyBuildingRepository`
│   │   ├── building_repo.py                   # `SQLAlchemyBuildingRepository` adapter (`BuildingRepositoryPort`: 42 μέθοδοι, `selectinload`, temporal `on_date` owners, tenant isolation)
│   │   ├── _ledger_mappers.py                 # Pure ORM <-> domain record mappers & field specs για `SQLAlchemyLedgerRepository` (+4 ingestion πεδία `ExpenseBill`)
│   │   ├── ledger_repo.py [500+]              # `SQLAlchemyLedgerRepository` adapter (`LedgerRepositoryPort`: 27 μέθοδοι, statements/assessments, specific/future bills, multi-currency/verification, aggregates)
│   │   ├── _iam_mappers.py                    # Pure ORM <-> domain record mappers & email normalization για `SQLAlchemyIAMRepository`
│   │   ├── iam_repo.py                        # `SQLAlchemyIAMRepository` adapter (`IAMRepositoryPort`: 36 μέθοδοι, orgs/users/roles/delegations/magic links/sessions/append-only audit logs)
│   │   ├── _ingestion_mappers.py              # Pure ORM <-> domain record mappers & scope/period/SHA-256 helpers για `SQLAlchemyIngestionRepository`
│   │   └── ingestion_repo.py                  # `SQLAlchemyIngestionRepository` adapter (`IngestionRepositoryPort`: supply accounts, atomic OCR quotas, active-only SHA-256 dedup & TTL jobs)
│   ├── greek_utils.py                         # Ελληνικές προσφωνήσεις, μήνες (ονομ./γεν./αιτ.) & ποσά ολογράφως
│   ├── i18n_loader.py                         # Pure locale/currency formatting helper (locales/*.json, `num2words`, locale-aware `format_salutation`, zero DB deps)
│   ├── _pdf_i18n.py                           # Δίγλωσσα (`el`/`en`) labels PDF, `PLACEHOLDER_CATALOG`, μορφοποίηση & ασφαλής αντικατάσταση `{{...}}`/CSS
│   ├── _pdf_blocks.py                         # Shared receipt/notice context & HTML block builders (`utilities_bills_table`, `rent_breakdown_table`, `oil_*`, `signatures_block`)
│   ├── _pdf_building_docs.py                  # Building-wide PDF builders: Πίνακας Κοινοχρήστων (`MonthlyActualStatement` + `PeriodAssessments`/balances) & Κουδούνια (§2.6)
│   ├── pdf_generator.py                       # Clean-slate v2 PDF/HTML generator (Receipts, Notices, Utilities Table & Doorbells πάνω σε domain records, `app/engines/` & lazy WeasyPrint)
│   ├── plugins/                               # Pure extensible plugin packages (zero SQLAlchemy/FastAPI deps)
│   │   ├── __init__.py                        # Plugins package marker
│   │   ├── bill_connectors/                   # Pluggable Country-Aware Bill Connectors & SSRF/Redirect Guard
│   │   │   ├── __init__.py                    # `BillConnectorRegistry`, default εγγραφές (`gr_dei_common`, `gr_eydap_common`, `email_imap`) & `list_connectors_for_country(...)`
│   │   │   ├── base.py                        # `BaseBillConnector` ABC, `ConnectorResult`, `ConnectorAttachment` & `mask_secret_value`
│   │   │   ├── ssrf.py                        # `validate_public_host`, `validate_public_url`, `httpx` SSRF/redirect hooks (`timeout=15.0`)
│   │   │   ├── _portal_helpers.py             # Pure-`httpx` streaming poller (`<=5 MB`), anti-CAPTCHA/WAF detector (`blocked_captcha`) & PDF/JSON/HTML extractors
│   │   │   ├── _imap_helpers.py               # Pure IMAP S-expression `BODYSTRUCTURE`/`RFC822.SIZE` preflight parser (`<=5 MB`) & MIME attachment extractor
│   │   │   ├── email_imap.py                  # `EmailImapConnector` (`*`, `IMAP4_SSL` + `ssl.create_default_context()`, SSRF guard, `UIDVALIDITY:UID` dedup, masking)
│   │   │   └── gr_dei_common.py & gr_eydap_common.py # Connectors Ελλάδας (`GR`): ΔΕΗ (12ψήφιος Αρ. Συμβολαίου `1234********`) & ΕΥΔΑΠ (7 πρώτα ψηφία Α.Μ. `123****`)
│   │   └── ocr/                               # 2-Tier Bill OCR plugins (`BaseOcrProvider`, Tier 1 JSON/XML/pypdf & Tier 2 Gemini/Local/Disabled)
│   │       ├── __init__.py                    # Public exports + `create_ocr_provider(...)` factory (`OCR_PROVIDER` env, default `"disabled"`)
│   │       ├── interfaces.py                  # Strict Pydantic v2 DTOs, exceptions (`OcrError`, `OcrProviderUnavailableError`, `OcrQuotaExceededError`, `OcrExtractionFailedError`) & `@runtime_checkable BaseOcrProvider`
│   │       ├── _tier1_structured.py           # Shared provider/category inference, XXE-guarded XML & JSON extractors, `build_validated_result`
│   │       ├── tier1_deterministic.py         # `Tier1DeterministicParser` (0 quota) + `parse_bill_text` για JSON/XML & ψηφιακά PDFs (ΔΕΗ/ΕΥΔΑΠ) via `pypdf`
│   │       ├── gemini_provider.py             # `GeminiOcrProvider` (Gemini 2.5 Flash-Lite via `httpx`, `mode: "NONE"`, strict JSON schema & anti-prompt-injection)
│   │       └── local_provider.py              # `LocalOcrProvider` (`shutil.which("tesseract")`, safe `subprocess.run`, graceful manual fallback) & `DisabledOcrProvider`
│   ├── presenters/                            # Pure Hexagonal UI Presenters (zero SQLAlchemy / FastAPI deps)
│   │   ├── __init__.py                        # Re-exports ViewModels, `UIContextPresenter`, `DashboardPresenter`, `UnitsPresenter`, `TenantPortalPresenter`, `HeatingOilWhatIfPresenter` & `IngestionPresenter`
│   │   ├── _helpers.py                        # Shared pure Silo scope resolver (`BuildingSiloScope`), `CountryRegistry` & density helpers
│   │   ├── _dashboard_models.py               # Frozen Pydantic v2 ViewModels (`DashboardViewModel`, `DashboardKpiCard`, `PendingActionItem`, `OilSummaryCard`)
│   │   ├── _dashboard_kpis.py                 # Silo-scoped Bento KPI builders & `OilSummaryCard` (`inventory_settlement_engine`)
│   │   ├── _dashboard_actions.py              # Silo-filtered pending actions (overdue assessments, `specific_bill`, `reminder_start_date`, `pending_review`)
│   │   ├── _units_models.py                   # Frozen Pydantic v2 ViewModels (`UnitsListViewModel`, `UnitSummaryItem`, `UnitCardViewModel`, `UnpaidPeriodAssessmentItem`, `SpecificBillDueItem`, `StatementExpenseBreakdownLine`)
│   │   ├── _units_loader.py                   # `BuildingLedgerBundle`, unit-level `OWNERSHIP_SILO` resolution & repo data pre-indexing
│   │   ├── _units_assessments.py              # Read-only statement expense breakdown (§2.3.3) & period assessment evaluators (`bare_ownership` exclusion)
│   │   ├── _units_settlements.py              # Tracked `specific_bill` per-payer settlements (`settle_specific_bill`), rent summary & `smart_prefill_amount` quick action
│   │   ├── context.py [500+]                  # `UIContextPresenter` (Main vs Minimal Portals, Multi-Role Switcher, Zero Dead UI, Adaptive Density & Accessibility)
│   │   ├── dashboard_presenter.py             # `DashboardPresenter` facade & public exports
│   │   ├── heating_oil_whatif.py              # `HeatingOilWhatIfPresenter` (`OilWhatIfRequest`, `OilWhatIfViewModel`, `OilWhatIfApartmentShare`: αμφίδρομος υπολογισμός & live κατανομή 30%/70% χωρίς ΒΔ + `has_oil_tank` 400 guard)
│   │   ├── ingestion.py                       # `IngestionPresenter` (`IngestionContextViewModel`, `OcrQuotaBadgeViewModel`: Zero Dead UI, quota `ok|warning|exhausted` & Silo split options)
│   │   ├── portal_tenant.py                   # `TenantPortalPresenter` (`TenantPortalViewModel`, `TrustBannerViewModel`, `CopyHelpersViewModel`: αυστηρό `TENANCY_SILO`, HMAC IBAN Lock, last payment proof & multi-role return link)
│   │   └── units_presenter.py [500+]          # `UnitsPresenter` (`present_units_list` & `present_unit_card`) facade & public exports
│   ├── routers/                               # Σύγχρονα (`def`) FastAPI v2 API & Pages routers με `SiloPolicyEngine` & `public_uuid`
│   │   ├── __init__.py                        # Re-exports `auth_router`, `data_io_router`, `ingestion_router`, `pages_router` & `ui_router`
│   │   ├── auth.py                            # `POST /api/v2/auth/login|logout` (`HttpOnly; SameSite=Strict` cookie + `Secure` HTTPS/prod) & `GET /m/{token}` (`303` redirect + `Referrer-Policy: no-referrer`)
│   │   ├── pages.py                           # `PORTAL_SHELLS` registry & routes (`GET /`, `GET /manifest.json`, `GET /portal/tenant`, `GET /portal/tenant/manifest.json`) με security headers
│   │   ├── _data_io_helpers.py                # Pydantic DTOs, `StagedPreviewStore` (TTL 10'), JSON overrides & Silo-aware `ExportScope` resolver
│   │   ├── _data_io_pdf.py                    # Repository -> `app/engines/` loaders για building/lease PDFs & HTTP 503 fallback
│   │   ├── data_io.py                         # `GET /api/v2/export/xlsx`, `POST /api/v2/import/preview|commit` & `GET /api/v2/.../pdf/*` endpoints
│   │   ├── _ingestion_deps.py                 # Shared FastAPI dependency factories για `IngestionService`, `SupplyAccountService`, `BillConnectorRegistry` & `FieldCryptoService`
│   │   ├── _ingestion_helpers.py [500+]       # Ingestion Pydantic DTOs (`public_uuid` only), Silo write guards & `apartment_uuid`/`allocation_profile_uuid` resolution
│   │   ├── _supply_accounts_helpers.py [500+] # Silo authorization, HTTP 429/409/422 mapping & UUID/masked mappers για Connectors & Supply Accounts
│   │   ├── _supply_accounts_routes.py         # Sub-router: `GET /connectors`, `GET/POST /supply-accounts`, `PATCH/DELETE /supply-accounts/{account_uuid}`, `POST .../sync|unpause`
│   │   ├── ingestion.py                       # `GET /api/v2/ingestion/context|pending`, `POST /api/v2/ingestion/upload|{job_id}/confirm|discard` + `supply_accounts_router` (`def` + `SiloPolicyEngine` 404)
│   │   ├── _ui_payment_allocations.py [500+]  # Silo-authorized Quick Payment allocation planning & assessment/statement reconciliation
│   │   ├── _ui_payments.py                    # Quick Payment DTOs, `Decimal` validation, `Idempotency-Key` replay/409 guard & `IamAuditLog`
│   │   └── ui.py [500+]                       # Thin UI endpoints: `GET /api/v2/ui/context|dashboard|units|units/{apartment_uuid}|portal/tenant`, `POST /api/v2/ui/workspace/switch|heating-oil/what-if|payments/quick`, `PATCH /api/v2/ui/preferences`
│   ├── schemas/                               # Pydantic v2 API Request/Response Schemas (UUID-only & masked outputs)
│   │   ├── __init__.py                        # Re-exports ingestion/supply account schemas
│   │   └── ingestion.py                       # `ConnectorOut`, `ConnectorsListResponse`, `SupplyAccount{Create,Update}Request`, `SupplyAccount{Out,ListResponse,DeleteResponse,SyncResponse}`
│   ├── services/                              # Hexagonal application services (zero top-level SQLAlchemy/FastAPI deps)
│   │   ├── __init__.py                        # Public exports (`SupplyAccountService`, `run_due_connector_polls`, DTOs & exceptions)
│   │   ├── _supply_account_helpers.py         # Pure DTOs, cooldown/jitter helpers, Silo notification rules & country/connector validators
│   │   ├── _supply_account_poller.py          # Connector execution, state machine (`blocked_captcha`/5x auto-pause), Silo notifications & `run_due_connector_polls_impl`
│   │   └── supply_account_service.py          # `SupplyAccountService` (CRUD, `FieldCryptoService` `supply_credentials`, `masked_config`, 15m cooldown `429`, audits)
│   └── logging_config.py                      # Structured JSON RotatingFileHandler (logs/app.log) + console logger
├── scripts/convert_personal_ods.py [500+]     # Απομονωμένο one-off CLI utility εκτός `app/` για `single_file.ods` (`--to-xlsx`, `--import-direct`, `--verify-parity`)
├── templates/pdf/{receipt,notice,utilities_table,doorbells}.html # Jinja2 PDF templates Απόδειξης, Ειδοποίησης, Πίνακα Κοινοχρήστων & Κουδουνιών
├── tests/
│   ├── conftest.py                            # Clean-slate pytest fixtures (`alembic_template_db`, `db_engine`, `db_session`, `default_org`, `second_org`, `client`)
│   ├── test_allocation_engine.py [500+]       # Unit tests `app/engines/allocation_engine.py` (occupancy `Α`/`Κ`, Ευδόξου 26 30%/70%, `per_occupant`/`per_sqm`/`per_sqft`/`equal`, `allocate_metered_utility` & αντικατάσταση μετρητή, AST purity)
│   ├── test_auth_api.py                       # Integration & security tests `app/routers/auth.py` (login/logout, cookie flags `HttpOnly`/`SameSite=Strict`/`Secure`, `GET /m/{token}` `303` redirect, `Referrer-Policy: no-referrer` & 3-Silo enforcement)
│   ├── test_bill_connectors_base.py, test_bill_connectors_portals.py & test_bill_connectors_imap.py # Unit, SSRF/TLS/redirect, anti-CAPTCHA/WAF, IMAP preflight, country registry & AST purity tests `app/plugins/bill_connectors/`
│   ├── test_billing_cycle_engine.py [500+]    # Unit tests `app/engines/billing_cycle_engine.py` (`validate_expense_bill` future/`reminder_start_date`, recurring, `monthly_actual` §2.3.3, `annual_budget_advance`, AST purity)
│   ├── test_country_registry.py               # Unit tests `app/countries/` (`gr.json`, cascade overrides, `has_oil_tank=False` HTTP 400 guard, metadata validation, zero framework deps)
│   ├── test_data_io_api.py [500+]             # Integration tests FastAPI v2 `data_io` endpoints (auth/404 Zero Enumeration, Silo export, roundtrip/smart preview+commit, stale 409, PDFs)
│   ├── test_domain_types.py                   # Unit tests pure domain dataclasses (immutability, slots, zero SQLAlchemy/FastAPI deps)
│   ├── test_engines_purity.py                 # AST purity guard tests για όλα τα modules σε `app/engines/` & `app/countries/` (zero SQLAlchemy/FastAPI/Repositories/IAM/DB imports)
│   ├── test_excel_exporter.py [500+]          # Unit/integration tests `app/exporter/` (6-digit HEX themes, styling/validations, IBAN/ΑΦΜ masking, formula injection, ExportScope Silos)
│   ├── test_frontend_foundation.py [500+]     # Validation tests i18n parity (`el.json`<->`en.json`), `tokens.css` Design System & `utils.js` ES6 exports
│   ├── test_frontend_shells_contract.py       # Cross-cutting contract tests (zero frameworks/CDNs, `inputmode="decimal"`, `data-guide-id` placement, i18n resolution, JS <= 450 lines, manifests)
│   ├── test_repositories_base.py              # Unit/integration tests για Repository Ports (zero framework deps) & `BaseRepository` CRUD/tenant isolation
│   ├── test_building_repo.py [500+]           # Integration tests `SQLAlchemyBuildingRepository` (42-method parity, eager loading, leases, oil, isolation)
│   ├── test_ledger_repo.py [500+]             # Integration tests `SQLAlchemyLedgerRepository` (27-method parity, statements, co-owners/tenants, specific/future bills, multi-currency, aggregates)
│   ├── test_iam_repo.py [500+]                # Integration tests `SQLAlchemyIAMRepository` (36-method parity, zero framework imports στο port, roles/delegations/magic links/sessions, FK cascade/set-null)
│   ├── test_ingestion_api.py [500+]           # Integration & 3-Silo security tests `/api/v2/ingestion/*` (401/404 Zero Enumeration, file guards, 2-Tier OCR, 1-to-N Split, discard, Break-Glass)
│   ├── test_ingestion_presenter.py [500+]     # Unit, 3-Silo, Zero Dead UI, Quota states (`ok|warning|exhausted`) & AST purity tests `IngestionPresenter`
│   ├── test_ingestion_repo.py                 # Integration & concurrency tests `SQLAlchemyIngestionRepository` (17-method parity, zero framework imports, supply accounts, atomic OCR quotas, active SHA-256 dedup/retry, TTL)
│   ├── test_ingestion_service.py [500+]       # Integration/unit tests `IngestionService` (2-tier extraction, quota grace fallback, SHA-256 dedup, 24h TTL, confirm/1-to-N split, discard & audits)
│   ├── test_ingestion_validators.py           # Unit, RPi4 security (magic bytes, 5MB, PDF/EXIF/zlib sanitization, prompt injection) & AST purity tests `app/ingestion/`
│   ├── test_ocr_tier1.py                      # Unit, XXE/PDF security, DTO validation & AST purity tests `app/plugins/ocr/` (JSON, XML/UBL/myDATA, ΔΕΗ/ΕΥΔΑΠ PDFs)
│   ├── test_ocr_providers.py                  # Unit, sandboxing (`httpx.MockTransport`, `mode: "NONE"`), error-mapping & Tesseract fallback tests `GeminiOcrProvider`/`LocalOcrProvider`/`DisabledOcrProvider`
│   ├── test_iam_auth.py [500+]                # Unit/integration tests `app/iam/` (zero SQLAlchemy/FastAPI imports, `ActorContext`, Argon2id + transparent rehash, sessions, magic links, Break-Glass)
│   ├── test_iam_crypto.py                     # Unit tests `app/iam/crypto.py` (HKDF domain separation, MultiFernet IBAN/ΑΦΜ/TOTP, HMAC IBAN Lock, key rotation, zero framework imports)
│   ├── test_iam_dependencies.py [500+]        # Integration tests FastAPI `TestClient` για IAM & Silo dependencies (`get_current_actor`, `require_silo_access`, `require_insurance_silo_access`: 404 Zero Enumeration, 3 Silos, `property_manager`, Break-Glass audit, Insurance XOR)
│   ├── test_importer_readers.py               # Unit tests `app/importer/` schema, el/en cell parsers, `.xlsx`/`.ods`/`.xls` readers & DoS/Zip-Bomb/max-rows guards
│   ├── test_personal_ods_converter.py [500+]  # Unit/CLI/Parity tests `scripts/convert_personal_ods.py` (synthetic 15-sheet `.ods`, `--to-xlsx`, `--import-direct`, `--verify-parity`)
│   ├── test_roundtrip_import_export.py [500+] # Integration tests `CanonicalExcelAdapter` & `WorkbookImportService` (roundtrip parity, `append_upsert` idempotency, Silo RBAC, IBAN 2FA step-up, Preview TTL/state hash, atomic rollback)
│   ├── test_smart_importer.py [500+]          # Benchmark & unit/e2e tests `SmartHeuristicAdapter` (legacy `.ods` dual payments/bills, English messy `.xlsx`, value-pattern inference `Α`/`Κ`/dates/`€`, `mapping_overrides` & `WorkbookImportService`)
│   ├── test_inventory_and_escrow_engines.py [500+] # Unit tests `inventory_settlement_engine.py` & `escrow_deposit_engine.py` (`has_oil_tank` 400 guard, bidirectional/What-If, cm->L, FIFO/Weighted-Avg, Move-Out/Move-In, advances, Mietkaution, compliance, reserve fund, AST purity)
│   ├── test_pages_and_manifests.py            # Integration tests για `/static` mount, `PORTAL_SHELLS` registry (`GET /`, `/portal/tenant`), security headers & ανεξάρτητα PWA manifests
│   ├── test_silo_policy_engine.py [500+]      # Full policy matrix tests (`SiloPolicyEngine` 3 Silos, RBAC, Magic Links, Break-Glass audit/transitions, Insurance XOR, cross-org, zero imports)
│   ├── test_split_ledger_engine.py [500+]     # Unit tests `app/engines/split_ledger_engine.py` (mixed `full_ownership`+`usufruct` vs `bare_ownership`, co-tenants/subsidy, consolidated assessments, `specific_bill`, FX/verification guard, carryover, §2.2.3, AST purity)
│   ├── test_supply_account_service.py [500+]  # Unit/integration tests `app/services/supply_account_service.py` (AST purity, `FieldCryptoService`, country guard, 15m cooldown 429, auto-pause/unpause, Silo notifications, `run_due_connector_polls`)
│   ├── test_supply_accounts_api.py [500+]     # Integration & 3-Silo security tests `/api/v2/ingestion/connectors|supply-accounts*` + lifespan scheduler (`ENABLE_BILL_CONNECTOR_SCHEDULER`)
│   ├── test_locale_utils.py                   # Unit tests για `app/i18n_loader.py` (+`format_salutation`), `app/greek_utils.py` & `app/engines/_common.py`
│   ├── test_pdf_generator.py [500+]           # Unit tests `app/pdf_generator.py` (`el`/`en` receipts, notices, utilities table, doorbells §2.6, 0%/1ος μήνας, `{{...}}` SSTI/XSS & mocked WeasyPrint)
│   ├── test_presenters_context.py [500+]      # Unit, Silo, Zero Dead UI & AST purity tests `app/presenters/context.py`
│   ├── test_presenters_dashboard.py [500+]    # Unit, 3-Silo isolation, Decimal KPI, Pending Actions, Oil Summary & AST purity tests `DashboardPresenter`
│   ├── test_presenters_portal_and_oil.py [500+] # Unit, 3-Silo, Anti-Phishing Trust Banner, IBAN HMAC Lock, What-If Oil & AST purity tests `TenantPortalPresenter` & `HeatingOilWhatIfPresenter`
│   ├── test_presenters_units.py [500+]        # Unit, Adaptive Density, Sorting, 2-Section Unit Card, `usufruct`/`bare_ownership`, 3-Silo & AST purity tests `UnitsPresenter`
│   ├── test_ui_api.py [500+]                  # Integration tests FastAPI v2 `ui` endpoints (auth, 404 Zero Enumeration, Silos, workspace switch, preferences persistence & validation)
│   ├── test_db_agnostic_and_alembic.py [500+] # Tests DB-agnostic custom types, `configure_sqlite`, `create_db_engine`, 24 v2+IAM+Ingestion ORM models, FK enforcement, `IamAuditLog` immutability, ingestion constraints & Alembic `0001<->0002<->0003<->0004`/parity
└── docs/                                      # Κεντρική τεκμηρίωση προδιαγραφών v2 & legacy (`V2_TRANSITION_ROADMAP.md`, `FINAL_SYSTEM_ARCHITECTURE.md`, `PRD_v3.md`, `01_*.md`–`06_*.md`)
```

---

## 2. Κατάσταση Βάσης Δεδομένων, Engines, Presenters & API (Φάση 5C Ολοκληρωμένη)

- **Βάση Δεδομένων:** Το καθαρό v2 SQLAlchemy 2.0 Core + IAM + Ingestion Schema (24 ORM μοντέλα — +3 ingestion `utility_supply_accounts`, `ocr_monthly_quotas`, `bill_ingestion_jobs` μέσω `0004_bill_ingestion_core.py`, που επεκτείνει και το `expense_bills`; 21 βασικά: 14 core `buildings`, `apartments`, `unit_owners`, `allocation_profiles`, `allocation_profile_shares`, `leases`, `lease_payers`, `oil_purchases`, `oil_tank_balances`, `common_charge_statements`, `common_charge_assessments`, `expense_bills`, `payments`, `payment_allocations` + 7 IAM `iam_organizations`, `iam_users`, `iam_user_roles`, `iam_emergency_delegations`, `iam_magic_links`, `iam_sessions`, `iam_audit_logs`) καλύπτεται από τα Alembic migrations `alembic/versions/0001_v2_core_schema.py`, `alembic/versions/0002_iam_foundation.py`, `alembic/versions/0003_security_audit_and_crypto.py` και `alembic/versions/0004_bill_ingestion_core.py` (`iam_audit_logs` append-only ORM guards + IBAN crypto στήλες σε `buildings`/`unit_owners`, `organization_id` `NOT NULL` `RESTRICT` FK στους org-scoped domain πίνακες, `user_id` `SET NULL` FK σε `unit_owners`/`lease_payers`).
- **Domain, IAM, SiloPolicyEngine, Country Packs & Hexagonal Repositories:** Τα pure immutable dataclasses (`app/domain/`), τα `@runtime_checkable` ports (`app/repositories/interfaces.py`, `app/repositories/iam_interfaces.py`, `app/repositories/ingestion_interfaces.py`), οι SQLAlchemy 2.0 adapters (`SQLAlchemyBuildingRepository`, `SQLAlchemyLedgerRepository`, `SQLAlchemyIAMRepository`, `SQLAlchemyIngestionRepository`), το αποσυνδεδεμένο IAM/Crypto/Policy layer (`app/iam/`: `ActorContext`, `BaseAuthProvider`, `LocalBuiltInAuthProvider`, `BreakGlassService`, `MagicLinkService`, `FieldCryptoService` [+"supply_credentials" HKDF], `SiloPolicyEngine`, `_policy_break_glass.py`, `_policy_magic_links.py`), τα FastAPI auth & 3-Silo dependencies (`app/iam/dependencies.py`: `get_iam_repository`, `get_building_repository`, `get_auth_provider`, `get_silo_policy_engine`, `get_current_actor`, `require_silo_access`, `require_insurance_silo_access` με HTTP 404 Zero Enumeration) και το pure `app/countries/` (`gr.json`, `CountryRegistry`, `ModuleDisabledError` HTTP 400 guard) είναι υλοποιημένα και καλυμμένα (μαζί με Engines, Importer, Presenters, UI, Ingestion/OCR & Bill Connectors) από **541 passed** tests στο `tests/`.
- **Bill Ingestion, 2-Tier OCR & 1-to-N Split (Φάσεις 5A & 5B Ολοκληρωμένες):** Pure guards/validators (`app/ingestion/file_guards.py`, `validators.py`, `_service_helpers.py`: magic bytes, `<=5 MB`, PDF/EXIF sanitization, ISO 11649 Mod 97 RF, `Decimal` 1-to-N Split), hexagonal `IngestionService` (`app/ingestion/service.py`: lazy 24h TTL staging cleanup, SHA-256 active dedup, 2-Tier extraction με grace fallback σε `pending_review`, `confirm_job` 1-to-N Split εντός του ίδιου Silo / `include_in_monthly_sheet` vs `specific_bill` / μεταφορά αρχείου & append-only `iam_audit_logs`, `discard_job`), pure `app/plugins/ocr/` (Tier 1 `Tier1DeterministicParser` 0-quota JSON/XML/`pypdf`, Tier 2 `GeminiOcrProvider` via `httpx` `mode: "NONE"`, `LocalOcrProvider`, `DisabledOcrProvider`) & `SQLAlchemyIngestionRepository` (atomic quotas `25`/`15`).
- **Pluggable Portal & Email Connectors (Φάση 5C Ολοκληρωμένη):** Country-aware `BillConnectorRegistry` (`app/plugins/bill_connectors/`: `gr_dei_common`, `gr_eydap_common`, `email_imap`), υποχρεωτικό SSRF/redirect guard (`validate_public_host`/`validate_public_url` με `ipaddress` + DNS resolution, `timeout=15.0`, `<=5 MB`), anti-CAPTCHA/WAF detection (`blocked_captcha`), read-only `IMAP4_SSL` (`UIDVALIDITY:UID` dedup), `SupplyAccountService` (`app/services/`: `FieldCryptoService` `supply_credentials` HKDF, credential masking, 15m cooldown `429`, 5x/CAPTCHA auto-pause, Silo-scoped notifications & `iam_audit_logs`) και προαιρετικός lifespan scheduler (`ENABLE_BILL_CONNECTOR_SCHEDULER`, `asyncio.Semaphore(1)`, `run_due_connector_polls`).
- **Pure Calculation Engines (`app/engines/` — Φάση 3A Ολοκληρωμένη):** `allocation_engine.py` (occupancy `Α`/`Κ`, `allocate_expense`, `allocate_metered_utility` με υποστήριξη αντικατάστασης μετρητή), `billing_cycle_engine.py` (`_billing_rules.py`, `_billing_recurring.py`, `_billing_annual.py`: μελλοντικές/επαναλαμβανόμενες δαπάνες, `monthly_actual` §2.3.3 & `annual_budget_advance`), `split_ledger_engine.py` (`_split_ledger_payers.py`: consolidated period assessments, `specific_bill`, co-owners/usufruct/co-tenants, FX & verification guards, carryover & §2.2.3), `inventory_settlement_engine.py` (`has_oil_tank` guard 400, αμφίδρομος υπολογισμός & What-If, `cm -> liters`, FIFO/Weighted-Avg, Move-Out/Move-In, προκαταβολές) & `escrow_deposit_engine.py` (εγγυήσεις/τόκοι `Mietkaution`, προθεσμίες συμμόρφωσης, εκκαθάριση επιστροφής & αποθεματικό κτηρίου) με zero framework/DB imports (επαληθευμένα από `tests/test_engines_purity.py`).
- **API Endpoints & HTML/PWA Shells:** Εκτίθενται το `GET /health` (`app/main.py`), το `/static` mount (`app/frontend/`), τα HTML/Manifest routes μέσω `PORTAL_SHELLS` (`app/routers/pages.py`: `GET /`, `GET /manifest.json`, `GET /portal/tenant`, `GET /portal/tenant/manifest.json`), τα Auth/Magic-Link endpoints (`app/routers/auth.py`: `POST /api/v2/auth/login`, `POST /api/v2/auth/logout`, `GET /m/{token}` με `HttpOnly; SameSite=Strict` cookies & `303` redirect), τα v2 Data I/O + PDF endpoints (`app/routers/data_io.py`): `GET /api/v2/export/xlsx`, `POST /api/v2/import/preview`, `POST /api/v2/import/commit`, `GET /api/v2/buildings/{building_uuid}/pdf/utilities-table`, `GET /api/v2/buildings/{building_uuid}/pdf/doorbells`, `GET /api/v2/leases/{lease_uuid}/pdf/receipt`, `GET /api/v2/leases/{lease_uuid}/pdf/notice`, τα Bill Ingestion & Supply Account endpoints (`app/routers/ingestion.py` + `_supply_accounts_routes.py`: `GET /api/v2/ingestion/context|pending|connectors|supply-accounts`, `POST /api/v2/ingestion/upload|{job_id}/confirm|discard|supply-accounts|supply-accounts/{account_uuid}/sync|unpause`, `PATCH/DELETE /api/v2/ingestion/supply-accounts/{account_uuid}`), και τα Thin UI endpoints (`app/routers/ui.py` + `_ui_payments.py`/`_ui_payment_allocations.py`): `GET /api/v2/ui/context`, `GET /api/v2/ui/dashboard`, `GET /api/v2/ui/units`, `GET /api/v2/ui/units/{apartment_uuid}`, `GET /api/v2/ui/portal/tenant`, `POST /api/v2/ui/heating-oil/what-if`, `POST /api/v2/ui/payments/quick` (με `Idempotency-Key` & `IamAuditLog`), `POST /api/v2/ui/workspace/switch`, `PATCH /api/v2/ui/preferences` (όλα με `get_current_actor`, 3-Silo `SiloPolicyEngine` 404 Zero Enumeration & `public_uuid`).
- **Presenters & Frontend Foundation (Φάση 4A + Φάση 4B + Φάση 5B Ολοκληρωμένες):** Pure hexagonal `app/presenters/` (`UIContextPresenter` για shells/Zero Dead UI/Multi-Role Switcher/density/accessibility, `DashboardPresenter` για Silo-scoped Bento KPIs/pending actions/oil summary, `UnitsPresenter` για adaptive λίστα/2-section unit card, `TenantPortalPresenter` για `TENANCY_SILO`/Trust Banner/HMAC IBAN Copy-Helpers, `HeatingOilWhatIfPresenter` για αμφίδρομο What-If πετρελαίου & `IngestionPresenter` για Zero Dead UI Bill Ingestion & AI OCR Quota Badge), καθώς και Vanilla Web Standards CSS/i18n/ES6+ Core, Main Workspace Shell (`index.html`, `tokens.css`, `base.css`, `workspace.css`, `portal.css`, `locales/{el,en}.json`, `js/utils.js`, `js/_shell_controls.js`, `js/main_shell.js`, `js/core/{i18n,api,store,_ui_dom,ui_primitives}.js`), Lazy Views (`js/views/{dashboard,heating_oil,_heating_oil_renderers,ingestion,_ingestion_renderers,_ingestion_supply_accounts,_ingestion_supply_modal,_ingestion_drawer,_ingestion_drawer_lines,units,_units_renderers,_unit_drawer,_unit_drawer_sections,_quick_payment_dialog}.js`) & Minimal Tenant Portal Shell (`portals/tenant.html`, `portals/tenant.manifest.json`, `js/portals/{tenant_portal,_tenant_portal_renderers}.js`).

---

## 3. Ευρετήριο Τεκμηρίωσης (`docs/` & `AGENTS.md`)

- [AGENTS.md](./AGENTS.md) — Υποχρεωτική πολιτική Open Source, απαγορεύσεις frameworks/Node, κανόνες Windows→RPi4, DB-Agnostic και context economy.
- [docs/V2_TRANSITION_ROADMAP.md](./docs/V2_TRANSITION_ROADMAP.md) — Οδηγός μετάβασης σε 2 Κύματα από v1 σε v2.
- [docs/FINAL_SYSTEM_ARCHITECTURE.md](./docs/FINAL_SYSTEM_ARCHITECTURE.md) — Πλήρης αποσυνδεδεμένη αρχιτεκτονική v2 (DB-Agnostic, IAM/Silos, Engines, Presenters).
- [docs/PRD_v3.md](./docs/PRD_v3.md) — Τελικές λειτουργικές προδιαγραφές, περσόνες, ασφάλεια & UI/UX v2.
- [docs/PERSONAS_AND_SCENARIOS.md](./docs/PERSONAS_AND_SCENARIOS.md) — Αναλυτικός οδηγός των 11 περσόνων, χαρτογράφηση σε IAM ρόλους/Silos και σενάρια χρήσης (happy paths & edge cases).
- [docs/01_excel_analysis_and_macros.md](./docs/01_excel_analysis_and_macros.md) — Ανάλυση φύλλων Calc/Excel & αποκλεισμός `Helper`/`Sheet1`/`Sheet2`.
- [docs/02_business_logic_and_formulas.md](./docs/02_business_logic_and_formulas.md) — Μαθηματικοί τύποι: ενεργά μισθωτήρια (`Α`/`Κ`), ελληνικές προσφωνήσεις & ολογράφως, κανόνας 30%/70%, πετρέλαιο/δεξαμενή, μεταφορά υπολοίπων, κουδούνια, Φ.Α.
- [docs/06_Open_Banking.md](./docs/06_Open_Banking.md) — PSD2 Enable Banking vs Dev Mock & Smart Matcher.
