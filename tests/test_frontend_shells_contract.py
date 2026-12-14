"""Cross-cutting Frontend Shells Contract Tests (Phase 4B, Step 12).

Verifies across all files in `app/frontend/`:
- Pure Vanilla Web Standards (zero React/Vue/jQuery/Bootstrap/Tailwind/Node/CDN)
- Decimal input contract (`inputmode="decimal"` + `parseDecimalInput`, never `type="number"`)
- `data-guide-id` placement (present in main workspace DOM, absent inside `<dialog>` modals & minimal portals)
- Complete i18n key resolution across ALL HTML and JS files against `el.json` and `en.json`
- ES6+ module size soft-limit (`<= 450` lines) & delimiter sanity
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

    oil_js = (JS_DIR / "views" / "heating_oil.js").read_text(encoding="utf-8")
    oil_renderers_js = (JS_DIR / "views" / "_heating_oil_renderers.js").read_text(encoding="utf-8")
    assert "parseDecimalInput" in oil_js
    assert "decimal" in oil_renderers_js


def test_data_guide_id_hooks_only_in_main_workspace_dom_never_in_modals_or_portals() -> None:
    index_html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    assert 'data-guide-id="guide-toggle-btn"' in index_html

    # Main HTML <dialog> modals must never contain data-guide-id
    for dialog_block in re.findall(r"<dialog\b.*?</dialog>", index_html, flags=re.DOTALL):
        assert "data-guide-id" not in dialog_block

    # Main workspace views must expose data-guide-id hooks in the main DOM
    for view_name in ("dashboard.js", "units.js", "heating_oil.js", "ingestion.js"):
        view_text = (JS_DIR / "views" / view_name).read_text(encoding="utf-8")
        assert "data-guide-id" in view_text, f"Expected data-guide-id hook in {view_name}"

    # Modal/drawer modules must NEVER set data-guide-id inside <dialog>
    for modal_module in (
        JS_DIR / "views" / "_unit_drawer.js",
        JS_DIR / "views" / "_unit_drawer_sections.js",
        JS_DIR / "views" / "_quick_payment_dialog.js",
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
    missing_el = sorted(k for k in referenced_keys if not _has_nested_str(el_data, k))
    missing_en = sorted(k for k in referenced_keys if not _has_nested_str(en_data, k))
    assert not missing_el, f"Missing keys in el.json: {missing_el}"
    assert not missing_en, f"Missing keys in en.json: {missing_en}"


def test_js_modules_size_soft_limit_and_delimiter_balance() -> None:
    js_files = _all_files((".js",))
    assert len(js_files) >= 15

    for js_path in js_files:
        text = js_path.read_text(encoding="utf-8")
        rel = js_path.relative_to(FRONTEND_DIR)
        line_count = len(text.splitlines())
        assert line_count <= 450, f"JS module {rel} exceeds 450 lines ({line_count})"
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
        "include_in_monthly_sheet",
        "specific_bill",
        "monthly_sheet",
        "allocation_profile_uuid",
        "apartment_uuid",
    ):
        assert token in drawer_lines_js, f"Missing {token!r} in views/_ingestion_drawer_lines.js"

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
