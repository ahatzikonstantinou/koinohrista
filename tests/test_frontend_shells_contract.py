"""Cross-cutting Frontend Shells Contract Tests (Phase 4B, Step 12).

Verifies across all files in `app/frontend/`:
- Pure Vanilla Web Standards (zero React/Vue/jQuery/Bootstrap/Tailwind/Node/CDN)
- Decimal input contract (`inputmode="decimal"` + `parseDecimalInput`, never `type="number"`)
- `data-guide-id` placement (present in main workspace DOM, absent inside `<dialog>` modals & minimal portals)
- Complete i18n key resolution across ALL HTML and JS files against `el.json` and `en.json`
- ES6+ module size soft-limit (`<= MAX_LINES` lines) & delimiter sanity
- Independent PWA manifests (`scope`, `start_url`, local icons) & shell CSS isolation
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT_DIR / "app" / "frontend"
JS_DIR = FRONTEND_DIR / "js"
CSS_DIR = FRONTEND_DIR / "css"
LOCALES_DIR = FRONTEND_DIR / "locales"
MAX_LINES = 500

def _all_files(suffixes: tuple[str, ...]) -> list[Path]:
    return sorted(
        p for p in FRONTEND_DIR.rglob("*") if p.is_file() and p.suffix.lower() in suffixes
    )


def _has_nested_str(data: dict, dotted_key: str) -> bool:
    cur: object = data
    for part in dotted_key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False
        cur = cur[part]
    return isinstance(cur, str) and bool(cur.strip())


def test_no_forbidden_frameworks_or_external_cdns_anywhere() -> None:
    forbidden_tokens = (
        "from 'react'",
        'from "react"',
        "from 'vue'",
        'from "vue"',
        "from 'svelte'",
        'from "svelte"',
        "from 'solid-js'",
        'from "solid-js"',
        "from 'preact'",
        'from "preact"',
        "angular",
        "alpinejs",
        "htmx",
        "jquery",
        "bootstrap",
        "tailwind",
        "bulma",
        "materialize",
        "require(",
        "module.exports",
    )
    url_pattern = re.compile(r"https?://", re.IGNORECASE)

    for path in _all_files((".html", ".css", ".js")):
        text = path.read_text(encoding="utf-8")
        # Strip block/line comments in CSS/JS so prose like "context bootstrap" doesn't false-positive
        if path.suffix.lower() in (".css", ".js"):
            text = re.sub(r"/\*[\s\S]*?\*/", "", text)
            if path.suffix.lower() == ".js":
                text = re.sub(r"(?m)^\s*//.*$", "", text)
        lowered = text.lower()
        rel = path.relative_to(FRONTEND_DIR)

        for token in forbidden_tokens:
            assert token not in lowered, f"Forbidden framework/Node token {token!r} in {rel}"

        # Strip allowed W3C SVG namespace if any before checking for external URLs
        cleaned = lowered.replace("http://www.w3.org/2000/svg", "")
        assert not url_pattern.search(cleaned), f"External HTTP/HTTPS URL found in {rel}"


def test_decimal_inputs_use_text_inputmode_decimal_and_never_type_number() -> None:
    number_input_pattern = re.compile(
        r"""type\s*[:=]\s*["']number["']""",
        re.IGNORECASE,
    )
    for path in _all_files((".html", ".js")):
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(FRONTEND_DIR)
        assert not number_input_pattern.search(text), (
            f"Forbidden type='number' found in {rel}; use type='text' inputmode='decimal'"
        )

    quick_pay_js = (JS_DIR / "views" / "_quick_payment_dialog.js").read_text(encoding="utf-8")
    assert "inputmode" in quick_pay_js.lower()
    assert "decimal" in quick_pay_js
    assert "parseDecimalInput" in quick_pay_js

    oil_tab_js = (JS_DIR / "views" / "_building_oil_tab.js").read_text(encoding="utf-8")
    oil_renderers_js = (JS_DIR / "views" / "_heating_oil_renderers.js").read_text(encoding="utf-8")
    assert "parseDecimalInput" in oil_tab_js
    assert "decimal" in oil_renderers_js
    assert "allocation_profile_uuid" in oil_tab_js
    assert "data-calc-field" in oil_tab_js
    assert "oil-calc-field-btn" in oil_tab_js
    assert "AbortController" in oil_tab_js
    assert "requestSequence" in oil_tab_js


def test_apartment_dialogs_and_drawer_do_not_expose_apartment_mills() -> None:
    unit_files = (
        JS_DIR / "views" / "_unit_crud_modals.js",
        JS_DIR / "views" / "_unit_drawer.js",
    )
    legacy_mill_tokens = (
        "general_mills",
        "heating_mills",
        "elevator_mills",
    )

    for path in unit_files:
        text = path.read_text(encoding="utf-8")
        for token in legacy_mill_tokens:
            assert token not in text, f"Legacy mill field {token!r} found in {path.name}"

    crud_text = unit_files[0].read_text(encoding="utf-8")
    assert "allocation_profiles_notice" not in crud_text


def test_data_guide_id_hooks_only_in_main_workspace_dom_never_in_modals_or_portals() -> None:
    index_html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    assert 'data-guide-id="guide-toggle-btn"' in index_html

    # Main HTML <dialog> modals must never contain data-guide-id
    for dialog_block in re.findall(r"<dialog\b.*?</dialog>", index_html, flags=re.DOTALL):
        assert "data-guide-id" not in dialog_block

    # Main workspace views must expose data-guide-id hooks in the main DOM
    for view_name in ("dashboard.js", "units.js", "building.js", "leases.js", "ingestion.js"):
        view_text = (JS_DIR / "views" / view_name).read_text(encoding="utf-8")
        assert "data-guide-id" in view_text, f"Expected data-guide-id hook in {view_name}"

    # Modal/drawer modules must NEVER set data-guide-id inside <dialog>
    for modal_module in (
        JS_DIR / "views" / "_unit_drawer.js",
        JS_DIR / "views" / "_unit_drawer_sections.js",
        JS_DIR / "views" / "_quick_payment_dialog.js",
        JS_DIR / "views" / "_oil_settlement_dialog.js",
        JS_DIR / "views" / "_oil_settlement_dialog_form.js",
        JS_DIR / "views" / "_ingestion_drawer.js",
        JS_DIR / "views" / "_ingestion_drawer_lines.js",
        JS_DIR / "views" / "_ingestion_supply_modal.js",
    ):
        modal_text = modal_module.read_text(encoding="utf-8")
        assert "data-guide-id" not in modal_text, (
            f"Modal/drawer module {modal_module.name} must not contain data-guide-id"
        )

    # Minimal portals must not include the sticky [ ? ] wizard bar
    tenant_html = (FRONTEND_DIR / "portals" / "tenant.html").read_text(encoding="utf-8")
    assert "guide-toggle-btn" not in tenant_html
    assert "data-guide-id" not in tenant_html
    for portal_js in (JS_DIR / "portals").glob("*.js"):
        portal_text = portal_js.read_text(encoding="utf-8")
        assert "guideToggleRequested" not in portal_text
        assert "data-guide-id" not in portal_text


def test_all_html_and_js_i18n_keys_resolve_in_both_el_and_en() -> None:
    el_data = json.loads((LOCALES_DIR / "el.json").read_text(encoding="utf-8"))
    en_data = json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8"))

    referenced_keys: set[str] = set()

    for html_path in _all_files((".html",)):
        html_text = html_path.read_text(encoding="utf-8")
        referenced_keys.update(
            re.findall(
                r"""data-i18n(?:-(?:aria|placeholder|title))?=["']([a-zA-Z0-9_.-]+)["']""",
                html_text,
            )
        )

    for js_path in _all_files((".js",)):
        js_text = js_path.read_text(encoding="utf-8")
        referenced_keys.update(
            re.findall(r"""\bt\(\s*["']([a-zA-Z0-9_.-]+)["']""", js_text)
        )

    assert len(referenced_keys) >= 50
    static_keys = {k for k in referenced_keys if not k.endswith((".", "_"))}
    missing_el = sorted(k for k in static_keys if not _has_nested_str(el_data, k))
    missing_en = sorted(k for k in static_keys if not _has_nested_str(en_data, k))
    assert not missing_el, f"Missing keys in el.json: {missing_el}"
    assert not missing_en, f"Missing keys in en.json: {missing_en}"


def test_lease_tabs_preserve_route_and_cancel_outdated_requests() -> None:
    leases = (JS_DIR / "views" / "leases.js").read_text(encoding="utf-8")
    shell_controls = (JS_DIR / "_shell_controls.js").read_text(encoding="utf-8")
    assert '.split("?", 1)[0]' in shell_controls
    for tab in ("leases", "rent", "history"):
        assert f'{tab}: "rent_ledger.{tab}"' in leases
    for event in ("periodChanged", "roleChanged", "buildingChanged"):
        assert f'store.on("{event}"' in leases
    assert 'params.set("apartment", apartment)' in leases
    assert 'params.set("tab", tab)' in leases
    assert "activeController?.abort()" in leases
    assert leases.count("if (!isCurrent()) return") >= 2
    assert 'role: "tabpanel"' in leases
    assert '"aria-selected"' in leases


def test_lease_oil_lifecycle_summary_and_settlement_dialog_contract() -> None:
    views = JS_DIR / "views"
    leases = (views / "leases.js").read_text(encoding="utf-8")
    settlement = (views / "_lease_settlement_dialog.js").read_text(encoding="utf-8")
    oil = (views / "_oil_settlement_dialog.js").read_text(encoding="utf-8")

    assert "createOilSettlementDialog" in leases
    assert "lease_move_in_btn" in leases and "lease_move_out_btn" in leases
    assert "settlementType: \"move_in\"" in leases
    assert "settlementType: \"move_out\"" in leases
    assert "onOilSettlement" not in settlement
    assert '"lease-oil-ledger"' in settlement
    assert "oil_settlements" not in settlement and "open_oil_expenses" in settlement
    assert "fetchOilSettlements" in oil and "updateOilSettlement" in oil


def test_rent_tab_distinguishes_charge_period_from_cash_date() -> None:
    rent = (JS_DIR / "views" / "_lease_rent_tab.js").read_text(encoding="utf-8")
    assert "windowStart, windowEnd }, { signal }" in rent
    assert 'scope: "range"' in rent
    assert 'dateFrom: windowStart, dateTo, verificationStatus: "verified"' in rent
    assert 'payment.payment_domain !== "rent"' in rent
    assert "total.currency" in rent
    assert 'className: "data-table"' in rent
    assert '"data-label": t(columns[index])' in rent

    fields = {
        "amount_due", "verified_paid", "settled", "pending_payment", "outstanding", "overdue",
        "earlier_outstanding", "earlier_overdue", "leases", "rent", "history",
    }
    el, en = (
        json.loads((LOCALES_DIR / f"{language}.json").read_text(encoding="utf-8"))["rent_ledger"]
        for language in ("el", "en")
    )
    assert el.keys() == en.keys()
    assert fields <= el.keys()


def test_rent_payment_dialog_reuses_payment_api_and_responsive_cycles() -> None:
    views = JS_DIR / "views"
    leases = (views / "leases.js").read_text(encoding="utf-8")
    rent = (views / "_lease_rent_tab.js").read_text(encoding="utf-8")
    dialog = (views / "_rent_payment_dialog.js").read_text(encoding="utf-8")

    assert "createRentPaymentDialog" in leases
    assert "rentPayment.open" in leases and "rentPayment.destroy()" in leases
    assert '"aria-controls": "rent-payment"' in rent
    assert "payable_currencies" in rent
    assert 'createEl("dialog", { id: "rent-payment"' in dialog
    assert 'className: "data-table"' in dialog and '"data-label": headers[index]' in dialog
    assert 'type: "text", inputmode: "decimal"' in dialog
    assert "target.payer_uuid === payer.value" in dialog
    assert "selected_amounts: explicit ? selected : null" in dialog
    assert "remaining !== 0n" in dialog and "applied <= balance" in dialog
    assert "current.busy || current.saved" in dialog
    assert "createPayment(payload, { idempotencyKey })" in dialog
    assert dialog.index('payment.verification_status === "verified"') < dialog.index(
        "receipt.href = getPaymentReceiptPdfUrl(payment.public_uuid)"
    )
    el, en = (
        json.loads((LOCALES_DIR / f"{language}.json").read_text(encoding="utf-8"))["rent_payment"]
        for language in ("el", "en")
    )
    assert el.keys() == en.keys()
    assert {"fifo", "explicit", "credit", "balance_before", "balance_after"} <= el.keys()


def test_rent_reviews_render_sources_and_decision_contract() -> None:
    rent = (JS_DIR / "views" / "_lease_rent_tab.js").read_text(encoding="utf-8")
    reviews = (JS_DIR / "views" / "_lease_reviews.js").read_text(encoding="utf-8")
    api = (JS_DIR / "core" / "_api_rent.js").read_text(encoding="utf-8")
    assert 'id: "rent-review"' in reviews
    for token in ("clause_code", "series_code", "reference_period", "difference", "effective_from"):
        assert token in reviews
    for decision in ("approved", "deferred", "rejected"):
        assert decision in reviews
    assert "required_documents" in reviews
    assert "confirmed_version" in reviews
    assert "fetchRentTabOverview" in rent
    assert "renderLeaseReviews" in rent
    assert "onReviewChanged" in rent
    assert "decideRentReview" in api
    el, en = (
        json.loads((LOCALES_DIR / f"{language}.json").read_text(encoding="utf-8"))["rent_ledger"]
        for language in ("el", "en")
    )
    assert el.keys() == en.keys()
    review_keys = {
        "review_approve", "review_defer", "review_reject", "review_term", "review_source",
        "review_period", "review_difference", "review_effective_from", "review_evidence",
        "review_unavailable", "review_none",
    }
    assert review_keys <= el.keys()


def test_lease_backfill_dialog_and_locales_contract() -> None:
    views = JS_DIR / "views"
    leases = (views / "leases.js").read_text(encoding="utf-8")
    form = (views / "_lease_modals.js").read_text(encoding="utf-8")
    dialog = (views / "_lease_backfill_dialog.js").read_text(encoding="utf-8")

    assert '"aria-controls": "rent-backfill"' in leases
    assert "ls.can_write && !ls.is_owner_occupied" in leases
    assert "onBackdatedCreated(backdatedLease" in form
    assert 'id: "rent-backfill"' in dialog
    assert "previewRentBackfill(session.leaseUuid, payload" in dialog
    assert "commitRentBackfill(session.leaseUuid, plan.payload" in dialog
    assert "preview_fingerprint: preview.fingerprint" in dialog
    assert "idempotencyKey: plan.idempotencyKey" in dialog
    assert "loadPreview({ stale: true })" in dialog
    assert '"data-label": t(columns[index])' in dialog

    el, en = (
        json.loads((LOCALES_DIR / f"{language}.json").read_text(encoding="utf-8"))["rent_backfill"]
        for language in ("el", "en")
    )
    assert el.keys() == en.keys()
    literal_keys = set(re.findall(r'(?:label|key)\("([a-z_]+)"', dialog))
    assert literal_keys <= el.keys()
    for locale_key in en:
        assert en[locale_key] and el[locale_key]
        assert set(re.findall(r"\{\w+\}", en[locale_key])) == set(re.findall(r"\{\w+\}", el[locale_key]))


def test_mobile_more_navigation_uses_native_popover_and_preserves_routes() -> None:
    mobile_nav_js = (JS_DIR / "_shell_mobile_nav.js").read_text(encoding="utf-8")
    shell_controls_js = (JS_DIR / "_shell_controls.js").read_text(encoding="utf-8")

    assert 'id: "mobile-nav-drawer"' in mobile_nav_js
    assert 'id: "mobile-drawer-nav"' in mobile_nav_js
    assert 'id: "hamburger-menu-btn"' in mobile_nav_js
    assert 'drawerEl.close()' in shell_controls_js
    assert 'aria-current": isActive ? "page"' in shell_controls_js


def test_mobile_fab_is_a_capability_aware_action_menu() -> None:
    index_html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    main_shell_js = (JS_DIR / "main_shell.js").read_text(encoding="utf-8")
    fab_menu_js = (JS_DIR / "_fab_action_menu.js").read_text(encoding="utf-8")
    expenses_js = (JS_DIR / "views" / "expenses.js").read_text(encoding="utf-8")

    assert 'id="fab-action-popover"' in index_html
    assert 'popover="auto"' in index_html
    assert 'id="fab-action-menu"' in index_html
    assert 'popovertarget="fab-action-popover"' in index_html
    assert "topbar.action_record_payment" in fab_menu_js
    assert "topbar.action_new_expense" in fab_menu_js
    assert "topbar.action_scan_bill" in fab_menu_js
    assert 'expenseCreateRequested' in fab_menu_js
    assert 'globalThis.location.hash = "#ingestion"' in fab_menu_js
    assert 'PENDING_EXPENSE_CREATE_KEY' in expenses_js


def test_js_modules_size_soft_limit_and_delimiter_balance() -> None:
    js_files = _all_files((".js",))
    assert len(js_files) >= 15

    for js_path in js_files:
        text = js_path.read_text(encoding="utf-8")
        rel = js_path.relative_to(FRONTEND_DIR)
        line_count = len(text.splitlines())
        assert line_count <= MAX_LINES, f"JS module {rel} exceeds {MAX_LINES} lines ({line_count})"
        assert text.count("{") == text.count("}"), f"Unbalanced braces in {rel}"
        assert text.count("(") == text.count(")"), f"Unbalanced parentheses in {rel}"


def test_shells_css_isolation_and_pwa_manifests_contract() -> None:
    index_html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    tenant_html = (FRONTEND_DIR / "portals" / "tenant.html").read_text(encoding="utf-8")

    # Main workspace uses workspace.css (not portal.css); Tenant portal uses portal.css (not workspace.css)
    assert "/static/css/workspace.css" in index_html
    assert "/static/css/portal.css" not in index_html
    assert "/static/css/portal.css" in tenant_html
    assert "/static/css/workspace.css" not in tenant_html

    # No inline <script> blocks in HTML entrypoints
    assert "<script>" not in index_html.lower()
    assert "<script>" not in tenant_html.lower()

    # Manifests are independent and reference existing local SVG icons
    main_manifest = json.loads((FRONTEND_DIR / "manifest.json").read_text(encoding="utf-8"))
    tenant_manifest = json.loads(
        (FRONTEND_DIR / "portals" / "tenant.manifest.json").read_text(encoding="utf-8")
    )
    assert main_manifest["start_url"] == "/"
    assert main_manifest["scope"] == "/"
    assert tenant_manifest["start_url"] == "/portal/tenant"
    assert tenant_manifest["scope"] == "/portal/tenant"
    assert main_manifest["scope"] != tenant_manifest["scope"]

    for manifest in (main_manifest, tenant_manifest):
        for icon in manifest["icons"]:
            src = icon["src"]
            assert src.startswith("/static/")
            icon_file = FRONTEND_DIR / src.removeprefix("/static/")
            assert icon_file.is_file(), f"Missing manifest icon file: {icon_file}"


def test_ingestion_view_canvas_resize_and_zero_dead_ui_contracts() -> None:
    ingestion_js = (JS_DIR / "views" / "ingestion.js").read_text(encoding="utf-8")
    renderers_js = (JS_DIR / "views" / "_ingestion_renderers.js").read_text(encoding="utf-8")

    # Image-only <canvas> resize (<=1200px, JPEG 0.82) and PDF direct bypass (<=5 MB)
    for token in (
        "MAX_UPLOAD_BYTES = 5 * 1024 * 1024",
        "MAX_IMAGE_DIMENSION = 1200",
        "JPEG_QUALITY = 0.82",
        "isPdfFile",
        "isResizableImageFile",
        "resizeImageWithCanvas",
        "prepareIngestionFile",
        '"image/jpeg"',
        '"image/png"',
        '"image/webp"',
        '"application/pdf"',
        'doc.createElement("canvas")',
        "canvas.toBlob",
        "fetchIngestionContext",
        "uploadIngestionBill",
        "fetchPendingIngestionJobs",
        "discardIngestionJob",
        "periodChanged",
        "ingestion-header",
        "ingestion-pending-list",
    ):
        assert token in ingestion_js, f"Missing {token!r} in views/ingestion.js"

    # Zero Dead UI quota badge states (ok|warning|exhausted) & hidden when !aiOcrEnabled
    for token in (
        "renderUnavailableIngestionView",
        "renderQuotaBadge",
        "renderPendingJobsList",
        "buildIngestionUploadCard",
        "!aiOcrEnabled || !quota",
        "badge-warning",
        "badge-danger",
        "data-quota-state",
        "data-label",
        'capture: "environment"',
        "ingestion-upload-card",
        "ingestion-camera-btn",
    ):
        assert token in renderers_js, f"Missing {token!r} in views/_ingestion_renderers.js"


def test_ingestion_drawer_split_and_shell_integration_contracts() -> None:
    drawer_js = (JS_DIR / "views" / "_ingestion_drawer.js").read_text(encoding="utf-8")
    drawer_lines_js = (JS_DIR / "views" / "_ingestion_drawer_lines.js").read_text(encoding="utf-8")
    main_shell_js = (JS_DIR / "main_shell.js").read_text(encoding="utf-8")
    index_html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    workspace_css = (CSS_DIR / "workspace.css").read_text(encoding="utf-8")

    for token in (
        "createIngestionDrawerController",
        "dialog-drawer",
        "confirmIngestionJob",
        "discardIngestionJob",
        "computeSplitSumState",
        'inputmode: "decimal"',
    ):
        assert token in drawer_js, f"Missing {token!r} in views/_ingestion_drawer.js"

    for token in (
        "parseDecimalInput",
        "decimalStrToCents",
        "computeSplitSumState",
        "validateAndBuildConfirmPayload",
        'inputmode: "decimal"',
        "COLLECTION_MODES",
        "BENEFICIARY_TYPES",
        "collection_mode",
        "beneficiary_type",
        "allocation_profile_uuid",
        "apartment_uuid",
    ):
        assert token in drawer_lines_js, f"Missing {token!r} in views/_ingestion_drawer_lines.js"
    for legacy_token in ("include_in_monthly_sheet", "specific_bill", "monthly_sheet"):
        assert legacy_token not in drawer_lines_js, f"Legacy token {legacy_token!r} must not remain in _ingestion_drawer_lines.js"

    assert 'id="shell-dialog-host"' in index_html
    assert '"ingestion"' in main_shell_js
    assert "ingestionReviewRequested" in main_shell_js
    assert "./views/_ingestion_drawer.js" in main_shell_js

    for css_token in (
        ".ingestion-dropzone",
        ".ingestion-split-line",
        ".ingestion-split-grid",
        ".ingestion-sum-bar",
        "dialog.dialog-drawer.ingestion-drawer",
        "max-width: 47.9375rem",
    ):
        assert css_token in workspace_css, f"Missing {css_token!r} in css/workspace.css"


def test_supply_accounts_ui_and_country_aware_modal_contracts() -> None:
    ingestion_js = (JS_DIR / "views" / "ingestion.js").read_text(encoding="utf-8")
    supply_js = (JS_DIR / "views" / "_ingestion_supply_accounts.js").read_text(encoding="utf-8")
    modal_js = (JS_DIR / "views" / "_ingestion_supply_modal.js").read_text(encoding="utf-8")
    api_js = (JS_DIR / "core" / "api.js").read_text(encoding="utf-8")
    workspace_css = (CSS_DIR / "workspace.css").read_text(encoding="utf-8")

    for fn in (
        "fetchBillConnectors",
        "fetchSupplyAccounts",
        "createSupplyAccount",
        "updateSupplyAccount",
        "deleteSupplyAccount",
        "syncSupplyAccount",
        "unpauseSupplyAccount",
    ):
        assert fn in api_js, f"Missing {fn!r} in core/api.js"

    for token in (
        "fetchSupplyAccounts",
        "buildSupplyAccountsSection",
        "createSupplyAccountModalController",
        "handleSyncSupplyAccount",
        "handleUnpauseSupplyAccount",
        "handleDeleteSupplyAccount",
    ):
        assert token in ingestion_js, f"Missing {token!r} in views/ingestion.js"

    for token in (
        "data-table-wrap",
        "data-label",
        "masked_config",
        "blocked_captcha",
        "ingestion-supply-accounts",
        "ingestion-supply-add-btn",
        "syncSupplyAccount",
        "unpauseSupplyAccount",
        "deleteSupplyAccount",
    ):
        assert token in supply_js, f"Missing {token!r} in views/_ingestion_supply_accounts.js"

    for token in (
        "fetchBillConnectors",
        "createSupplyAccount",
        "config_fields",
        "supply-account-modal",
        "supply_no_connectors",
    ):
        assert token in modal_js, f"Missing {token!r} in views/_ingestion_supply_modal.js"

    assert ".supply-masked-list" in workspace_css
    assert ".supply-modal-grid" in workspace_css


def test_phase5e_ledger_views_contract() -> None:
    """Phase 5E views must stay <= MAX_LINES lines, use periodChanged, data-guide-id outside <dialog>, and decimal inputs."""
    phase5e_files = (
        "expenses.js",
        "_expenses_modals.js",
        "common_charges.js",
        "_common_charges_renderers.js",
        "payments.js",
        "_payments_modals.js",
        "reports.js",
    )
    for name in phase5e_files:
        path = JS_DIR / "views" / name
        assert path.exists(), f"Missing Phase 5E view module: {name}"
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) <= MAX_LINES, f"{name} exceeds {MAX_LINES}-line soft limit ({len(lines)} lines)"

    for modal_name in ("_expenses_modals.js", "_payments_modals.js"):
        modal_text = (JS_DIR / "views" / modal_name).read_text(encoding="utf-8")
        modal_no_comments = re.sub(r"/\*[\s\S]*?\*/", "", modal_text)
        assert "data-guide-id" not in modal_no_comments, f"data-guide-id must not appear inside {modal_name}"
        assert "parseDecimalInput" in modal_text
        assert "decimal" in modal_text

    reports_text = (JS_DIR / "views" / "reports.js").read_text(encoding="utf-8")
    mount = re.search(r"export\s+async\s+function\s+mount\s*\(\s*\{([^}]+)\}\s*\)", reports_text)
    assert mount is not None, "Missing the async Reports shell mount"
    arguments = {name.strip() for name in mount[1].split(",") if name.strip()}
    assert {"root", "context", "store"} <= arguments
    assert "mount(container, ctx)" not in reports_text
    assert "fetchReportSummary" in reports_text
    assert "periodChanged" in reports_text
    assert "export_xlsx_url" in reports_text
    assert "data-guide-id" in reports_text
    assert "data-label" in reports_text


def test_payments_history_filters_targets_and_rent_entry_contract() -> None:
    payments = (JS_DIR / "views" / "payments.js").read_text(encoding="utf-8")
    leases = (JS_DIR / "views" / "leases.js").read_text(encoding="utf-8")
    modals = (JS_DIR / "views" / "_payments_modals.js").read_text(encoding="utf-8")
    rent_dialog = (JS_DIR / "views" / "_rent_payment_dialog.js").read_text(encoding="utf-8")
    for token in (
        "verificationStatus",
        "DOMAIN_SPECS",
        "payment_domain === domain",
        "dateFrom",
        "dateTo",
        "buildAllocationTargets",
        "payments.col_allocations",
        'item.verification_status === "verified" && item.receipt_pdf_url',
        "can_edit",
    ):
        assert token in payments, f"Missing payments history token: {token}"
    for token in (
        "allocationTargetLabel",
        "payments.allocations_title",
        "payments.action_unlink",
        "payments.updated_toast",
        "payments.field_notes",
    ):
        assert token in modals, f"Missing payment modal token: {token}"
    assert "createPayment(payload, { idempotencyKey })" in rent_dialog
    assert "createRentPaymentDialog(" in leases and "rentPayment.open(" in leases
    for language in ("el", "en"):
        locale = json.loads((LOCALES_DIR / f"{language}.json").read_text(encoding="utf-8"))["payments"]
        assert {"col_allocations", "modal_edit_title", "allocations_title", "allocation_target_rent"} <= locale.keys()


def test_phase5f2_onboarding_data_io_settings_and_portal_contract() -> None:
    """Phase 5F-2 shells, views, modals, and portal upgrade CTA contracts."""
    required_files = (
        FRONTEND_DIR / "setup.html",
        FRONTEND_DIR / "claim.html",
        JS_DIR / "setup.js",
        JS_DIR / "claim.js",
        JS_DIR / "core" / "_api_onboarding_settings.js",
        JS_DIR / "views" / "import_export.js",
        JS_DIR / "views" / "_import_export_renderers.js",
        JS_DIR / "views" / "settings.js",
        JS_DIR / "views" / "_settings_profile_tab.js",
        JS_DIR / "views" / "_settings_templates_tab.js",
        JS_DIR / "views" / "_settings_iam_tab.js",
        JS_DIR / "views" / "_settings_iam_modals.js",
    )
    for path in required_files:
        assert path.is_file(), f"Missing Phase 5F-2 file: {path.relative_to(FRONTEND_DIR)}"

    for shell_name in ("setup.html", "claim.html"):
        html_text = (FRONTEND_DIR / shell_name).read_text(encoding="utf-8")
        assert "<script>" not in html_text.lower()
        assert "/static/css/tokens.css" in html_text
        assert "/static/css/base.css" in html_text
        assert "/static/css/workspace.css" not in html_text

    import_export_js = (JS_DIR / "views" / "import_export.js").read_text(encoding="utf-8")
    settings_js = (JS_DIR / "views" / "settings.js").read_text(encoding="utf-8")
    iam_modals_js = (JS_DIR / "views" / "_settings_iam_modals.js").read_text(encoding="utf-8")
    iam_modals_no_comments = re.sub(r"/\*[\s\S]*?\*/", "", iam_modals_js)
    assert "data-guide-id" in import_export_js
    assert "data-guide-id" in settings_js
    assert "data-guide-id" not in iam_modals_no_comments

    tenant_portal_js = (JS_DIR / "portals" / "tenant_portal.js").read_text(encoding="utf-8")
    tenant_renderers_js = (JS_DIR / "portals" / "_tenant_portal_renderers.js").read_text(encoding="utf-8")
    assert "upgradeMagicLink" in tenant_portal_js
    assert "is_magic_link" in tenant_renderers_js
    assert "renderUpgradeCard" in tenant_renderers_js


def test_manual_payment_shows_amount_editor_only_for_selected_periods() -> None:
    modals = (JS_DIR / "views" / "_payments_modals.js").read_text(encoding="utf-8")
    for token in (
        'const amountEditor = createEl("div", { hidden: true }, [input]);',
        "amountEditor.hidden = !checkbox.checked",
        "input.disabled = !checkbox.checked",
        "if (!checkbox.checked) continue;",
        "payload.selected_amounts = selectedAmounts;",
    ):
        assert token in modals


def test_tenant_portal_payment_instruction_cards_contract() -> None:
    """The tenant portal renders each payment destination independently and copyably."""
    renderers = (JS_DIR / "portals" / "_tenant_portal_renderers.js").read_text(encoding="utf-8")
    portal = (JS_DIR / "portals" / "tenant_portal.js").read_text(encoding="utf-8")
    dialog = (JS_DIR / "portals" / "_tenant_payment_dialog.js").read_text(encoding="utf-8")
    assert '"data-portal-section": "payment-instructions"' in dialog
    assert "data-payment-instruction" in dialog
    assert "payment_instructions" in dialog
    assert "epc_qr_svg" in dialog and "iris_qr_png" in dialog
    assert "copy_instruction" in dialog
    assert "encodeURIComponent(instruction.epc_qr_svg)" in dialog
    assert "renderPaymentInstructionsCard(vm, lang, {" in portal
    assert "previewTenantPaymentInstructions" in dialog
    assert "recordQuickPayment" in dialog
    assert "writable_payer_uuids" in dialog
    assert "payment_receipts" in renderers
    assert "receipt_pdf_url" in renderers

    locales = []
    for language in ("el", "en"):
        locale = json.loads((LOCALES_DIR / f"{language}.json").read_text(encoding="utf-8"))["tenant_portal"]
        locales.append(locale)
    required = {
        "common_charges_instruction", "rent_instruction", "heating_oil_instruction",
        "reserve_fund_instruction", "deposit_instruction", "private_bill_instruction",
        "copy_instruction", "qr_alt", "no_instructions",
        "payment_options", "amount_in_currency", "preview_amount", "declare_payment",
        "declare_payment_hint", "payment_declared", "iris_qr_alt", "iris_qr_hint", "receipt_for_payment",
    }
    assert required <= locales[0].keys() and required <= locales[1].keys()

    main_shell_js = (JS_DIR / "main_shell.js").read_text(encoding="utf-8")
    shell_controls_js = (JS_DIR / "_shell_controls.js").read_text(encoding="utf-8")
    assert "routeToViewId" in shell_controls_js
    assert "subscriptionRequired" in main_shell_js


def test_platform_organization_switcher_shell_contract() -> None:
    store_js = (JS_DIR / "core" / "store.js").read_text(encoding="utf-8")
    controls_js = (JS_DIR / "_shell_controls.js").read_text(encoding="utf-8")
    main_shell_js = (JS_DIR / "main_shell.js").read_text(encoding="utf-8")

    for token in (
        "organizationSwitcher",
        "setOrganizationSwitcher",
        "can_manage_platform_orgs",
    ):
        assert token in store_js, f"Missing store organization switcher token: {token}"

    for token in (
        "renderOrganizationSwitcher",
        "organization-switcher-wrap",
        "organization-switcher-select",
        'data-guide-id": "organization-switcher',
        't("settings.platform_name_label")',
    ):
        assert token in controls_js, f"Missing shell controls organization switcher token: {token}"

    for token in (
        "fetchPlatformOrganizations",
        "switchOrganization",
        "buildingContextRefreshRequested",
        "can_manage_platform_orgs",
    ):
        assert token in main_shell_js, f"Missing main shell organization switcher token: {token}"


def test_platform_organization_settings_tab_contract() -> None:
    tab_js = (JS_DIR / "views" / "_settings_platform_tab.js").read_text(encoding="utf-8")

    for token in (
        "createFormDialog",
        "dialog.open(triggerBtn)",
        "dialog.destroy",
        'data-guide-id": "settings-platform-orgs"',
        "grant_self_org_admin",
        "reactivatePlatformOrganization",
        "platform-org-reactivate-dialog",
        "buildCopyLinkBanner",
        "pending_invite_status",
        "settings-platform-invite-link",
    ):
        assert token in tab_js, f"Missing platform settings contract token: {token}"

    assert tab_js.count('data-guide-id": "settings-platform-orgs"') == 1
    for hardcoded_ui_pattern in (
        r"""text\s*:\s*["'][^"×]+["']""",
        r"""placeholder\s*:\s*["'][^"']+["']""",
        r"""aria-label\s*:\s*["'][^"']+["']""",
        r"""title\s*:\s*["'][^"']+["']""",
    ):
        assert not re.search(hardcoded_ui_pattern, tab_js), (
            f"Hardcoded UI string found in _settings_platform_tab.js: {hardcoded_ui_pattern}"
        )


def test_iam_scope_resource_select_contract() -> None:
    modal_js = (JS_DIR / "views" / "_settings_iam_modals.js").read_text(encoding="utf-8")

    for token in (
        "scopeTypeForRole",
        "createIamUser",
        "grantIamRole",
        "issueMagicLink",
    ):
        assert token in modal_js, f"Missing IAM modal contract token: {token}"

    assert 'type: "text", id: "iam-cu-suuid"' not in modal_js
    assert 'type: "text", id: "iam-gr-suuid"' not in modal_js
    assert 'type: "text", id: "iam-ml-suuid"' not in modal_js


def test_oil_settlement_dialog_and_api_client_contract() -> None:
    api_buildings_js = (JS_DIR / "core" / "_api_buildings_leases.js").read_text(encoding="utf-8")
    api_js = (JS_DIR / "core" / "api.js").read_text(encoding="utf-8")
    dialog_js = "\n".join(
        (JS_DIR / "views" / name).read_text(encoding="utf-8")
        for name in ("_oil_settlement_dialog.js", "_oil_settlement_dialog_form.js")
    )

    expected_helpers = (
        "previewMoveInOilSettlement",
        "confirmMoveInOilSettlement",
        "previewMoveOutOilSettlement",
        "confirmMoveOutOilSettlement",
        "fetchOilSettlements",
        "fetchOilSettlement",
        "updateOilSettlement",
        "fetchReserveFundSummary",
        "fetchReserveFundEntries",
        "createReserveFundEntry",
        "updateReserveFundEntry",
        "deleteReserveFundEntry",
    )
    for fn in expected_helpers:
        assert fn in api_buildings_js, f"Missing {fn!r} in core/_api_buildings_leases.js"
        assert fn in api_js, f"Missing {fn!r} re-export in core/api.js"

    for token in (
        "createOilSettlementDialog",
        'id: "oil-settlement-modal"',
        'inputmode: "decimal"',
        "parseDecimalInput",
        "setTimeout",
        "AbortController",
        "requestSequence",
        "oil_purchase_allocation",
        "formatLocalizedDate(layer.purchase_date, lang)",
        "data-lease-payer-uuid",
        "manual_override",
        "alert-warning",
        "preview_fingerprint",
        "generateIdempotencyKey",
        "onSaved",
        "data-label",
    ):
        assert token in dialog_js, f"Missing oil settlement dialog contract token: {token}"

    assert "data-guide-id" not in dialog_js
    assert "location.hash" not in dialog_js
    assert "history.pushState" not in dialog_js
    assert "history.replaceState" not in dialog_js

    for hardcoded_ui_pattern in (
        r"""text\s*:\s*["'][^"×]+["']""",
        r"""placeholder\s*:\s*["'][^"']+["']""",
        r"""aria-label\s*:\s*["'][^"']+["']""",
        r"""title\s*:\s*["'][^"']+["']""",
    ):
        assert not re.search(hardcoded_ui_pattern, dialog_js), (
            f"Hardcoded UI string found in oil settlement dialog modules: {hardcoded_ui_pattern}"
        )

    el, en = (
        json.loads((LOCALES_DIR / f"{language}.json").read_text(encoding="utf-8"))["oil_settlement"]
        for language in ("el", "en")
    )
    assert el.keys() == en.keys()
    assert {
        "title_move_in", "title_move_out", "title_edit_move_in", "title_edit_move_out",
        "manual_override_toggle", "manual_override_warning", "layers_title", "payers_title",
        "reserve_movements_title", "share_source_oil_purchase_allocation",
    } <= el.keys()


def test_expenses_and_building_reserve_ui_contract() -> None:
    expenses = (JS_DIR / "views" / "expenses.js").read_text(encoding="utf-8")
    expense_renderers = (JS_DIR / "views" / "_expenses_renderers.js").read_text(encoding="utf-8")
    building_view = (JS_DIR / "views" / "building.js").read_text(encoding="utf-8")
    reserve_tab = (JS_DIR / "views" / "_building_reserve_tab.js").read_text(encoding="utf-8")
    reserve_modal = (JS_DIR / "views" / "_building_reserve_modal.js").read_text(encoding="utf-8")
    info_modals = (JS_DIR / "views" / "_building_info_modals.js").read_text(encoding="utf-8")

    expenses_contract = expenses + expense_renderers
    for token in (
        "data-expense-allocation-uuid",
        "entry_direction",
        "manual_override",
        "desync_warning",
        "createOilSettlementDialog",
        "action_edit_oil_settlement",
        "onSaved: () => loadAndRender()",
    ):
        assert token in expenses_contract, f"Missing Expenses UI contract token: {token}"
    for token in ("renderReserveFundSection", "building-tab-reserve"):
        assert token in building_view, f"Missing building reserve tab token: {token}"
    for token in (
        "fetchReserveFundSummary",
        "updateBuilding",
        "reserve_fund_target",
        "building-reserve-fund-target-form",
        "building-reserve-fund-summary",
        "contribution",
        "withdrawal",
        "offset_recovery",
        "manual_override",
    ):
        assert token in reserve_tab, f"Missing Reserve Fund UI contract token: {token}"
    for token in ("createReserveFundEntry", "updateReserveFundEntry", "manual_override", "alert-warning"):
        assert token in reserve_modal, f"Missing Reserve Fund modal token: {token}"
    assert "createReserveFundEntryDialog" in info_modals
    assert all(len(path.read_text(encoding="utf-8").splitlines()) <= MAX_LINES for path in (
        JS_DIR / "views" / "_building_reserve_tab.js",
        JS_DIR / "views" / "_building_reserve_modal.js",
    ))

    el = json.loads((LOCALES_DIR / "el.json").read_text(encoding="utf-8"))
    en = json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8"))
    assert el["expenses"].keys() == en["expenses"].keys()
    assert el["reserve_fund"].keys() == en["reserve_fund"].keys()


def test_workspace_management_roles_and_exclusive_portals_contract() -> None:
    html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    controls = (JS_DIR / "_shell_controls.js").read_text(encoding="utf-8")
    api = (JS_DIR / "core" / "api.js").read_text(encoding="utf-8")
    assert 'popovertarget="workspace-roles-popover"' in html
    assert re.search(r'<[^>]+id="workspace-roles-popover"[^>]+\bpopover(?=[\s=>])', html)
    assert 'id="workspace-role-select"' not in html
    for token in (
        "management_role_options", "portal_options", 'type: "checkbox"',
        'name="workspace_active_role"]:checked', "disabled: isSoleActive",
        "applyRolesUpdate(selected)", "applyRolesUpdate([opt.role]", "updateActiveRoles(nextRoles)",
    ):
        assert token in controls, token
    for token in ("/auth/active-roles", 'method: "PUT"', "active_roles: activeRoles"):
        assert token in api, token


def test_unified_common_charges_tabs_and_collections_labels_contract() -> None:
    workflow = (JS_DIR / "views" / "common_charges.js").read_text(encoding="utf-8")
    shell = (JS_DIR / "main_shell.js").read_text(encoding="utf-8")
    assert re.findall(r'\{ id: "(\w+)", label: "([\w.]+)", mount: (\w+) \}', workflow) == [
        ("expenses", "finance_v2.tab_expenses_list", "mountExpensesTab"),
        ("issue", "common_charges.tab_issue", "mountIssueTab"),
        ("collections", "nav.payments", "mountCollectionsTab"),
    ]
    for token in ('role: "tablist"', 'role: "tabpanel"', '"aria-selected"', "ArrowLeft",
                  "ArrowRight", 'params.get("tab")', "#common-charges?tab=${tab.id}"):
        assert token in workflow, token
    for token in ('viewId === "expenses" ? "expenses" : "collections"',
                  'params.set("tab", tab)', '#common-charges?${params}'):
        assert token in shell, token
    for locale, label in (("el", "Εισπράξεις"), ("en", "Collections")):
        messages = json.loads((LOCALES_DIR / f"{locale}.json").read_text(encoding="utf-8"))
        assert messages["nav"]["payments"] == label


def test_collections_subtabs_and_bilingual_credit_labels_contract() -> None:
    from app.domain.ledger import CREDIT_SOURCE_TYPES

    payments = (JS_DIR / "views" / "payments.js").read_text(encoding="utf-8")
    for token in (
        '["uncollected", "history", "credits"]', 'role: "tablist"', 'role: "tabpanel"',
        "ArrowLeft", "ArrowRight", "renderPanel[activeTab]()", "finance_v2.inter_silo_help",
        "finance_v2.credit_source_${src.source_type}", "finance_v2.offset_silo_${st.from_silo}",
        "finance_v2.offset_silo_${st.to_silo}",
    ):
        assert token in payments
    assert 'createEl("details"' not in payments
    for language in ("el", "en"):
        locale = json.loads((LOCALES_DIR / f"{language}.json").read_text(encoding="utf-8"))
        for key in ("tab_uncollected", "tab_history", "tab_credits", "inter_silo_help",
                    "offset_silo_building", "offset_silo_ownership",
                    *(f"credit_source_{source}" for source in CREDIT_SOURCE_TYPES)):
            assert locale["finance_v2"][key]
        assert "advanced_tools" not in locale["payments"]


def test_common_charges_filters_and_bilingual_selectors_contract() -> None:
    """The issuance tab owns status filters and their keyboard interaction."""
    issue_js = (JS_DIR / "views" / "_common_charges_issue.js").read_text(encoding="utf-8")
    renderers_js = (JS_DIR / "views" / "_common_charges_renderers.js").read_text(encoding="utf-8")
    for token in (
        "STATUS_FILTER_KEYS",
        'role: "tablist"',
        '"aria-selected"',
        "ArrowRight",
        "ArrowLeft",
        "filterApartmentsByStatus",
        "buildApartmentsTable",
        "onShareNotice: shareNotice",
        "common-charges-filters",
    ):
        assert token in issue_js, f"Missing _common_charges_issue.js token: {token}"
    for token in (
        '["all", "unpaid", "paid"]',
        "data-settlement-status",
        "data-assessment-uuid",
        "common_charges.apartment_total",
        "common-charges-apartments-table",
        "aria_status_badge",
    ):
        assert token in renderers_js, f"Missing _common_charges_renderers.js token: {token}"

    el = json.loads((LOCALES_DIR / "el.json").read_text(encoding="utf-8"))
    en = json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8"))
    assert el["common_charges"].keys() == en["common_charges"].keys()
    assert el["finance_v2"].keys() == en["finance_v2"].keys()
    assert {"filter_all", "filter_unpaid", "filter_paid"} <= el["common_charges"].keys()
    assert "col_reserve" not in el["common_charges"]
    assert el["common_charges"]["occupancy_open"] == "Ανοικτό"
    assert el["common_charges"]["occupancy_closed"] == "Κλειστό"
    assert el["rent_ledger"]["leases"] == "Μισθώσεις"
    assert el["payments"]["add_btn"] == el["payments"]["modal_create_title"] == "Είσπραξη"
    assert el["finance_v2"]["expense_record_payment_action"] == el["finance_v2"]["expense_record_payment_title"] == "Είσπραξη"
    assert "buildAssessmentsTable" not in issue_js
    assert "common_charges.col_heating" not in renderers_js


def test_quick_payment_and_lease_settlement_dialogs_contract() -> None:
    """Step 41: Quick payment advance_commitment support & lease settlement payer isolation/guards."""
    quick_js = (JS_DIR / "views" / "_quick_payment_dialog.js").read_text(encoding="utf-8")
    settle_js = (JS_DIR / "views" / "_lease_settlement_dialog.js").read_text(encoding="utf-8")
    for token in (
        "advance_commitment",
        "advance_request_uuid",
        "common_charge_assessment",
        "specific_bill",
        "expense_allocation",
        "scheduleUndoCommit",
        "parseDecimalInput",
    ):
        assert token in quick_js, f"Missing _quick_payment_dialog.js token: {token}"
    assert "data-guide-id" not in quick_js

    for token in (
        'id: "lease-oil-ledger"',
        "renderPayerSummaries",
        "renderOpenOilPreview",
        "open_oil_expenses",
        "free_credit_label",
        "earmarked_advances_label",
        "deposit_only_via_settlement",
        "lease.can_write === false",
        "error_unauthorized_silo",
        "generateIdempotencyKey",
    ):
        assert token in settle_js, f"Missing _lease_settlement_dialog.js token: {token}"
    assert "data-guide-id" not in settle_js

    el = json.loads((LOCALES_DIR / "el.json").read_text(encoding="utf-8"))
    en = json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8"))
    assert el["lease_settlement"].keys() == en["lease_settlement"].keys()
    assert el["quick_payment"].keys() == en["quick_payment"].keys()
    assert {
        "payer_summaries_title",
        "open_oil_preview_title",
        "free_credit_label",
        "earmarked_advances_label",
        "deposit_only_via_settlement",
    } <= el["lease_settlement"].keys()


def test_unit_drawer_payer_balances_and_no_legacy_flags_contract() -> None:
    """Step 43: Unit drawer presents isolated per-obligor balances without legacy bill flags."""
    drawer_js = (JS_DIR / "views" / "_unit_drawer.js").read_text(encoding="utf-8")
    sections_js = (JS_DIR / "views" / "_unit_drawer_sections.js").read_text(encoding="utf-8")
    assert "buildPayerBalancesSection" in drawer_js
    assert "can_record_payment" in drawer_js
    assert "payer_balances" in sections_js
    assert "free_credit_available" in sections_js
    assert "restricted_credit_amount" in sections_js

    for legacy in ("include_in_monthly_sheet", "track_settlement", "bill_type"):
        assert legacy not in drawer_js, f"Legacy token {legacy!r} found in _unit_drawer.js"
        assert legacy not in sections_js, f"Legacy token {legacy!r} found in _unit_drawer_sections.js"
    assert "data-guide-id" not in drawer_js
    assert "data-guide-id" not in sections_js

    el = json.loads((LOCALES_DIR / "el.json").read_text(encoding="utf-8"))
    en = json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8"))
    assert el["unit_card"].keys() == en["unit_card"].keys()
    assert el["tenant_portal"].keys() == en["tenant_portal"].keys()


def test_oil_purchase_linked_tank_levels_ui_contract() -> None:
    """Linked tank levels on oil purchases, bidirectional cm<->L conversion, and cross-navigation."""
    modals_js = (JS_DIR / "views" / "_building_oil_modals.js").read_text(encoding="utf-8")
    tables_js = (JS_DIR / "views" / "_building_oil_tables.js").read_text(encoding="utf-8")
    tab_js = (JS_DIR / "views" / "_building_oil_tab.js").read_text(encoding="utf-8")
    base_css = (CSS_DIR / "base.css").read_text(encoding="utf-8")

    for token in (
        "tankDimensions",
        'createLevelPair("before",',
        'createLevelPair("after",',
        "level_before_cm",
        "liters_before",
        "level_after_cm",
        "liters_after",
        "before_balance",
        "after_balance",
        "linked_balance_type_locked",
    ):
        assert token in modals_js, f"Missing {token!r} in _building_oil_modals.js"
    assert "data-guide-id" not in re.sub(r"/\*[\s\S]*?\*/", "", modals_js)

    for token in (
        "source_purchase_uuid",
        "purchase_before",
        "purchase_after",
        "onNavigateToPurchase",
        "onNavigateToBalance",
        "data-purchase-uuid",
        "data-balance-uuid",
        "delete_linked_balance_disabled",
        "data-label",
    ):
        assert token in tables_js, f"Missing {token!r} in _building_oil_tables.js"

    for token in (
        "tankDimensions",
        "onNavigateToBalance",
        "onNavigateToPurchase",
        "scrollIntoView",
        "is-highlighted",
    ):
        assert token in tab_js, f"Missing {token!r} in _building_oil_tab.js"

    assert ".is-highlighted" in base_css

    el = json.loads((LOCALES_DIR / "el.json").read_text(encoding="utf-8"))["oil_crud"]
    en = json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8"))["oil_crud"]
    assert el.keys() == en.keys()
    required_keys = {
        "tank_levels_section",
        "level_before_label",
        "level_after_label",
        "level_before_col",
        "level_after_col",
        "level_after_lt_before",
        "invalid_level_value",
        "measurement_type_col",
        "type_purchase_before",
        "type_purchase_after",
        "linked_purchase_btn",
        "go_to_purchase_title",
        "no_linked_purchase_title",
        "go_to_balance_title",
        "delete_linked_balance_disabled",
        "linked_balance_type_locked",
    }
    assert required_keys <= el.keys()


def test_advance_expense_selection_and_owner_confirmation_contract() -> None:
    views = JS_DIR / "views"
    expenses = (views / "expenses.js").read_text(encoding="utf-8")
    advances = (views / "_expenses_advances.js").read_text(encoding="utf-8")
    settlement = (views / "_expenses_advances_settle.js").read_text(encoding="utf-8")
    assert 'let advanceScope = "all"' in expenses
    assert 'expense_bill_uuid: expenseSelect.value' in advances
    assert '"data-field": "purpose_type"' not in advances
    for token in ("bill.bill_date == null", 'scope: "all"', 'collectionMode: "standalone"',
                  "deleteAdvanceRequest", "window.confirm", "req.can_delete", "missingBreakdown"):
        assert token in advances
    for dialog in (advances, settlement):
        assert "openDialog(dialog)" in dialog
        assert '"dialog-footer"' in dialog
        assert ".toFixed(" not in dialog
        assert "withOwnerConfirmation" in dialog
    assert "confirmed_owner_apartments" in settlement
    assert "actual_total_amount: actual" in settlement


def test_oil_single_bill_credit_advances_and_expense_payment_ui_contract() -> None:
    """Credit apply modal supports earmarked advances and Expenses supports standalone payment recording."""
    credit_modals = (JS_DIR / "views" / "_payments_credit_modals.js").read_text(encoding="utf-8")
    expenses_js = (JS_DIR / "views" / "expenses.js").read_text(encoding="utf-8")
    expenses_renderers = (JS_DIR / "views" / "_expenses_renderers.js").read_text(encoding="utf-8")

    for token in (
        "matchingAdvancesForParty",
        "vm.earmarked_advances",
        "remaining_requested",
        "advance_request_payer",
        "advance_commitment_uuid",
        "applyCredit(",
    ):
        assert token in credit_modals, f"Missing {token!r} in _payments_credit_modals.js"

    for token in (
        "getOpenStandaloneAllocations",
        "record-expense-payment",
        "openExpensePaymentDialog",
        "parseDecimalInput",
        "specific_bill",
        "expense-linked-payment",
        "createPayment(",
    ):
        assert token in expenses_renderers, f"Missing {token!r} in _expenses_renderers.js"

    assert "openExpensePaymentDialog" in expenses_js

    el = json.loads((LOCALES_DIR / "el.json").read_text(encoding="utf-8"))["finance_v2"]
    en = json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8"))["finance_v2"]
    assert el.keys() == en.keys()
    assert {
        "credit_target_advance_label",
        "expense_record_payment_action",
        "expense_record_payment_title",
        "expense_payment_allocation_label",
        "expense_payment_no_open_allocations",
    } <= el.keys()


