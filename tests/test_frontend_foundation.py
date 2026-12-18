"""Tests for Koinohrista v2 Frontend Foundation:
- i18n JSON dictionary parity (`el.json` <-> `en.json`) & presenter key coverage
- Pure CSS3 Design System (`app/frontend/css/tokens.css`)
- Pure Vanilla ES6+ utility module (`app/frontend/js/utils.js`)
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from app.presenters.context import _NAV_SPECS_BY_ROLE, _ROLE_SHELL_MAP

ROOT_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT_DIR / "app" / "frontend"
LOCALES_DIR = FRONTEND_DIR / "locales"
TOKENS_CSS = FRONTEND_DIR / "css" / "tokens.css"
UTILS_JS = FRONTEND_DIR / "js" / "utils.js"


def _flatten_keys(obj: dict, prefix: str = "") -> dict[str, object]:
    flat: dict[str, object] = {}
    for key, value in obj.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            flat.update(_flatten_keys(value, path))
        else:
            flat[path] = value
    return flat


def test_locales_exist_and_have_exact_key_parity() -> None:
    el_path = LOCALES_DIR / "el.json"
    en_path = LOCALES_DIR / "en.json"
    assert el_path.is_file()
    assert en_path.is_file()

    el_data = json.loads(el_path.read_text(encoding="utf-8"))
    en_data = json.loads(en_path.read_text(encoding="utf-8"))

    el_flat = _flatten_keys(el_data)
    en_flat = _flatten_keys(en_data)

    assert set(el_flat.keys()) == set(en_flat.keys())
    assert len(el_flat) >= 150

    for key, el_val in el_flat.items():
        en_val = en_flat[key]
        assert isinstance(el_val, str) and el_val.strip(), f"Empty/non-str in el.json: {key}"
        assert isinstance(en_val, str) and en_val.strip(), f"Empty/non-str in en.json: {key}"
        assert set(re.findall(r"\{[a-zA-Z0-9_]+\}", el_val)) == set(
            re.findall(r"\{[a-zA-Z0-9_]+\}", en_val)
        ), f"Placeholder mismatch between el.json and en.json for {key}"

    assert el_data["meta"]["code"] == "el"
    assert en_data["meta"]["code"] == "en"
    assert el_data["meta"]["dir"] == "ltr"
    assert en_data["meta"]["dir"] == "ltr"
    assert set(el_data["currencies"].keys()) == set(en_data["currencies"].keys())

    organization_and_invite_keys = {
        "settings.platform_status_trialing",
        "settings.platform_status_grace",
        "settings.platform_action_reactivate",
        "settings.platform_reactivated",
        "settings.platform_active_organization_readonly",
        "settings.iam_invite_link_copy",
        "settings.iam_invite_status_pending",
        "settings.iam_invite_status_expired",
        "settings.iam_invite_status_revoked",
        "settings.iam_invite_status_none",
        "settings.scope_organization",
        "settings.scope_building",
        "settings.scope_unit",
        "settings.scope_lease",
        "settings.scope_select_building",
        "settings.scope_select_unit",
        "settings.scope_select_lease",
        "settings.scope_resource_required",
    }
    assert organization_and_invite_keys.issubset(el_flat.keys())
    assert "settings.platform_status_trial" not in el_flat

    legacy_unit_mill_keys = {
        "unit_crud.general_mills",
        "unit_crud.heating_mills",
        "unit_crud.common_mills",
        "unit_crud.elevator_mills",
    }
    assert not (legacy_unit_mill_keys & el_flat.keys())
    assert not (legacy_unit_mill_keys & en_flat.keys())
    assert el_flat["unit_crud.allocation_profiles_notice"]
    assert en_flat["unit_crud.allocation_profiles_notice"]

    oil_calculator_keys = {
        "heating_oil_whatif.allocation_profile_label",
        "heating_oil_whatif.allocation_profile_required",
        "heating_oil_whatif.currency_label",
        "heating_oil_whatif.calculation_currency",
        "heating_oil_whatif.invalid_decimal",
    }
    assert oil_calculator_keys.issubset(el_flat.keys())


def test_locales_cover_presenter_shells_roles_and_navigation() -> None:
    el_data = json.loads((LOCALES_DIR / "el.json").read_text(encoding="utf-8"))

    expected_shells = {shell for shell, _ in _ROLE_SHELL_MAP.values()}
    assert expected_shells.issubset(el_data["shells"].keys())

    expected_roles = set(_ROLE_SHELL_MAP.keys())
    assert expected_roles.issubset(el_data["roles"].keys())

    expected_nav_ids = {spec[0] for specs in _NAV_SPECS_BY_ROLE.values() for spec in specs}
    assert expected_nav_ids.issubset(el_data["nav"].keys())

    required_sections = {
        "meta",
        "currencies",
        "shells",
        "roles",
        "nav",
        "workspace_switcher",
        "period",
        "accessibility",
        "density",
        "status",
        "actions",
        "dashboard",
        "units",
        "unit_card",
        "auth",
        "topbar",
        "errors",
        "quick_payment",
        "undo_toast",
        "heating_oil_whatif",
        "tenant_portal",
    }
    assert required_sections.issubset(el_data.keys())


def test_tokens_css_design_system_rules_and_no_external_frameworks() -> None:
    assert TOKENS_CSS.is_file()
    css = TOKENS_CSS.read_text(encoding="utf-8")

    # Zero external CDN or prohibited CSS frameworks
    lowered = css.lower()
    for forbidden in ("bootstrap", "tailwind", "bulma", "materialize", "http://", "https://"):
        assert forbidden not in lowered, f"Forbidden token in tokens.css: {forbidden}"

    # 2-axis theme & accent selectors
    for selector in (
        '[data-theme="light"]',
        '[data-theme="dark"]',
        '[data-theme="high_contrast"]',
        '[data-theme="high_contrast"][data-accent]',
        '[data-accent="warm"]',
        '[data-accent="calm"]',
        '[data-accent="custom"]',
        '[data-font-scale="100"]',
        '[data-font-scale="120"]',
        '[data-font-scale="140"]',
    ):
        assert selector in css, f"Missing selector in tokens.css: {selector}"

    # Warm & Calm default accents + High Contrast 2px #000000 lock
    assert "#C2410C" in css
    assert "#0F766E" in css
    assert "2px solid #000000" in css
    assert "--accent-custom-hex" in css
    assert "--accent-custom-text" in css

    # Touch targets & Contextual Guide tokens
    assert "--touch-target-min: 3rem;" in css
    assert "--touch-gap-min: 0.5rem;" in css
    assert "--topbar-height:" in css
    assert "--guide-bar-height:" in css
    assert "--guide-offset-top:" in css
    assert "[data-guide-id]" in css
    assert "scroll-margin-top: var(--guide-offset-top);" in css

    # CSS Logical Properties & reduced motion
    for logical_prop in (
        "margin-inline-start:",
        "margin-inline-end:",
        "padding-inline-start:",
        "padding-inline-end:",
        "inset-block-start:",
        "inset-inline-start:",
        "inset-inline-end:",
    ):
        assert logical_prop in css, f"Missing CSS logical property: {logical_prop}"
    assert "@media (prefers-reduced-motion: reduce)" in css


def test_utils_js_exports_and_pure_es6_standards() -> None:
    assert UTILS_JS.is_file()
    js = UTILS_JS.read_text(encoding="utf-8")

    # Zero Node/CommonJS/framework dependencies
    for forbidden in (
        "require(",
        "module.exports",
        "exports.",
        "from 'react'",
        'from "react"',
        "from 'vue'",
        'from "vue"',
        "jQuery",
        "$(",
        "Alpine",
        "htmx",
    ):
        assert forbidden not in js, f"Forbidden pattern in utils.js: {forbidden}"

    # Required ES6 exported functions
    required_exports = (
        "parseDecimalInput",
        "formatDecimalDisplay",
        "formatCurrency",
        "computeContrastTextColor",
        "applyAccessibilityPreferences",
    )
    for fn_name in required_exports:
        assert re.search(rf"\bexport\s+function\s+{fn_name}\s*\(", js), (
            f"Missing ES6 export function: {fn_name}"
        )

    # Alignment with tokens.css attribute & CSS custom property contracts
    for token in (
        "data-theme",
        "data-accent",
        "data-font-scale",
        "high_contrast",
        "--accent-custom-hex",
        "--accent-custom-hover",
        "--accent-custom-subtle",
        "--accent-custom-text",
        "Intl.NumberFormat",
        "0.2126",
        "0.7152",
        "0.0722",
    ):
        assert token in js, f"Missing expected contract token in utils.js: {token}"

    # Basic delimiter balance sanity check
    assert js.count("{") == js.count("}")
    assert js.count("(") == js.count(")")


def test_design_system_stylesheets_logical_properties_and_no_frameworks() -> None:
    css_dir = FRONTEND_DIR / "css"
    stylesheets = ("base.css", "workspace.css", "portal.css")
    physical_lr_pattern = re.compile(
        r"(?<![\w-])(?:margin-left|margin-right|padding-left|padding-right|border-left|border-right|left|right)\s*:"
        r"|text-align\s*:\s*(?:left|right)\b"
    )

    for name in stylesheets:
        path = css_dir / name
        assert path.is_file(), f"Missing stylesheet: {name}"
        css = path.read_text(encoding="utf-8")
        lowered = css.lower()

        # Zero external frameworks or CDN links
        for forbidden in ("bootstrap", "tailwind", "bulma", "materialize", "foundation", "http://", "https://"):
            assert forbidden not in lowered, f"Forbidden token {forbidden!r} in {name}"

        # Balanced CSS braces & parentheses
        assert css.count("{") == css.count("}"), f"Unbalanced braces in {name}"
        assert css.count("(") == css.count(")"), f"Unbalanced parentheses in {name}"

        # No hardcoded physical left/right properties (RTL-ready logical properties only)
        assert not physical_lr_pattern.search(lowered), (
            f"Hardcoded physical left/right property found in {name}"
        )

    base_css = (css_dir / "base.css").read_text(encoding="utf-8")
    for token in (
        "var(--touch-target-min)",
        "var(--guide-offset-top)",
        "dialog.dialog-drawer",
        "[popover]",
        "details.disclosure",
        ".skeleton",
    ):
        assert token in base_css, f"Missing {token!r} in base.css"

    workspace_css = (css_dir / "workspace.css").read_text(encoding="utf-8")
    for token in (
        ".topbar",
        ".sidebar",
        ".mobile-nav",
        ".mobile-more-popover",
        ".mobile-more-nav-item",
        ".fab-quick-action",
        ".fab-action-popover",
        ".bento-grid",
        ".data-table",
        "td[data-label]::before",
        ".undo-toast",
        "@media (max-width: 47.9375rem)",
        "@media (min-width: 64rem)",
    ):
        assert token in workspace_css, f"Missing {token!r} in workspace.css"

    portal_css = (css_dir / "portal.css").read_text(encoding="utf-8")
    for token in (
        ".portal-header",
        ".portal-shell",
        ".trust-banner--verified",
        ".trust-banner--unverified",
        ".copy-helper-btn",
        '[data-copied="true"]',
        ".pwa-install-card",
    ):
        assert token in portal_css, f"Missing {token!r} in portal.css"


def test_core_js_modules_exist_pure_es6_dag_and_cohesion_limits() -> None:
    core_dir = FRONTEND_DIR / "js" / "core"
    required_files = ("api.js", "i18n.js", "store.js", "ui_primitives.js", "_ui_dom.js")
    for name in required_files:
        path = core_dir / name
        assert path.is_file(), f"Missing core JS module: {name}"
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 450, f"Core JS module {name} exceeds 450-line soft limit ({len(lines)} lines)"

    js_files = sorted((FRONTEND_DIR / "js").rglob("*.js"))
    import_re = re.compile(r"""(?:import|export)\s+(?:[^;"']*\s+from\s+)?["']([^"']+)["']""")
    forbidden_tokens = (
        "require(",
        "module.exports",
        "exports.",
        "from 'react'",
        'from "react"',
        "from 'vue'",
        'from "vue"',
        "jQuery",
        "$(",
        "Alpine",
        "htmx",
        ".innerHTML",
        ".outerHTML",
        "insertAdjacentHTML(",
        "http://",
        "https://",
    )

    graph: dict[Path, list[Path]] = {}
    for js_file in js_files:
        content = js_file.read_text(encoding="utf-8")
        for forbidden in forbidden_tokens:
            assert forbidden not in content, f"Forbidden token {forbidden!r} in {js_file.name}"

        assert content.count("{") == content.count("}"), f"Unbalanced '{{}}' in {js_file.name}"
        assert content.count("(") == content.count(")"), f"Unbalanced '()' in {js_file.name}"
        assert content.count("[") == content.count("]"), f"Unbalanced '[]' in {js_file.name}"

        deps: list[Path] = []
        for match in import_re.finditer(content):
            spec = match.group(1)
            assert spec.startswith("./") or spec.startswith("../"), (
                f"Non-relative/external ES6 import {spec!r} in {js_file.name}"
            )
            resolved = (js_file.parent / spec).resolve()
            assert resolved.is_file(), f"Broken ES6 import {spec!r} in {js_file.name}"
            assert resolved.is_relative_to(FRONTEND_DIR.resolve()), f"Escaping import {spec!r}"
            deps.append(resolved)
        graph[js_file.resolve()] = deps

    # Verify acyclic ES6 module dependency graph (DAG)
    visiting: set[Path] = set()
    visited: set[Path] = set()

    def _dfs(node: Path) -> None:
        if node in visited:
            return
        assert node not in visiting, f"Circular ES6 import involving {node.name}"
        visiting.add(node)
        for dep in graph.get(node, ()):
            _dfs(dep)
        visiting.remove(node)
        visited.add(node)

    for node in graph:
        _dfs(node)


def test_core_js_exports_i18n_keys_and_runtime_contracts() -> None:
    core_dir = FRONTEND_DIR / "js" / "core"
    el_flat = _flatten_keys(json.loads((LOCALES_DIR / "el.json").read_text(encoding="utf-8")))
    en_flat = _flatten_keys(json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8")))

    # Every static t("...") key used in core JS must exist in both el.json and en.json
    t_key_re = re.compile(r"""\bt\(\s*["']([a-zA-Z0-9_.-]+)["']""")
    for js_file in sorted(core_dir.glob("*.js")):
        text = js_file.read_text(encoding="utf-8")
        for match in t_key_re.finditer(text):
            key = match.group(1)
            assert key in el_flat, f"Missing i18n key {key!r} (referenced in {js_file.name}) in el.json"
            assert key in en_flat, f"Missing i18n key {key!r} (referenced in {js_file.name}) in en.json"

    i18n_js = (core_dir / "i18n.js").read_text(encoding="utf-8")
    for fn_name in (
        "normalizeLanguage",
        "getLanguage",
        "registerLocaleDictionary",
        "loadLocale",
        "setLanguage",
        "onLanguageChange",
        "t",
        "hasKey",
        "hydrateDom",
        "formatLocalizedMonth",
        "formatLocalizedDate",
    ):
        assert re.search(rf"\bexport\s+(?:async\s+)?function\s+{fn_name}\s*\(", i18n_js), (
            f"Missing export {fn_name} in i18n.js"
        )
    for token in ("/static/locales", "data-i18n", "data-i18n-aria", "data-i18n-placeholder", "textContent"):
        assert token in i18n_js, f"Missing {token!r} in i18n.js"

    api_js = (core_dir / "api.js").read_text(encoding="utf-8")
    api_http_js = (core_dir / "_api_http.js").read_text(encoding="utf-8")
    api_onboarding_settings_js = (core_dir / "_api_onboarding_settings.js").read_text(encoding="utf-8")
    assert "export class ApiError" in api_http_js
    assert "ApiError" in api_js
    for fn_name in (
        "generateIdempotencyKey",
        "mapHttpErrorToMessage",
        "setUnauthorizedHandler",
        "withButtonLock",
        "apiRequest",
        "apiGet",
        "apiPost",
        "apiPatch",
    ):
        assert re.search(rf"\bexport\s+(?:async\s+)?function\s+{fn_name}\s*\(", api_http_js), (
            f"Missing export {fn_name} in _api_http.js"
        )
        assert fn_name in api_js, f"Missing re-export {fn_name} in api.js"
    for fn_name in (
        "login",
        "logout",
        "fetchUiContext",
        "fetchDashboard",
        "fetchUnits",
        "fetchUnitCard",
        "fetchTenantPortal",
        "switchWorkspace",
        "patchUiPreferences",
        "previewHeatingOilWhatIf",
        "recordQuickPayment",
    ):
        assert re.search(rf"\bexport\s+(?:async\s+)?function\s+{fn_name}\s*\(", api_js), (
            f"Missing export {fn_name} in api.js"
        )
    for fn_name in (
        "fetchPlatformOrganizations",
        "createPlatformOrganization",
        "updatePlatformOrganization",
        "deletePlatformOrganization",
        "grantPlatformOrgSelfAdmin",
        "switchOrganization",
    ):
        assert re.search(
            rf"\bexport\s+(?:async\s+)?function\s+{fn_name}\s*\(",
            api_onboarding_settings_js,
        ), f"Missing platform organization wrapper {fn_name}"
    assert 'export * from "./_api_onboarding_settings.js"' in api_js
    for token in (
        'credentials: "same-origin"',
        "Idempotency-Key",
        "cryptoObj.randomUUID",
        "cryptoObj.getRandomValues",
        "fetchInit.keepalive = true",
        "aria-busy",
        "authRequired",
        "/api/v2/auth/login",
        "/api/v2/auth/logout",
        "/api/v2/ui/context",
        "/api/v2/ui/dashboard",
        "/api/v2/ui/units",
        "/api/v2/ui/portal/tenant",
        "/api/v2/ui/workspace/switch",
        "/api/v2/ui/preferences",
        "/api/v2/ui/heating-oil/what-if",
        "/api/v2/ui/payments/quick",
        "/api/v2/iam/organizations",
        "/api/v2/auth/switch-organization",
    ):
        assert token in api_http_js or token in api_js or token in api_onboarding_settings_js, (
            f"Missing contract token {token!r} in api.js/_api_http.js/_api_onboarding_settings.js"
        )

    store_js = (core_dir / "store.js").read_text(encoding="utf-8")
    assert "export const PREFS_STORAGE_KEY" in store_js
    assert "export const store" in store_js
    for fn_name in (
        "loadCachedAccessibilityPreferences",
        "saveCachedAccessibilityPreferences",
        "hydrateCachedAccessibilityPreferences",
        "createStore",
    ):
        assert re.search(rf"\bexport\s+function\s+{fn_name}\s*\(", store_js), (
            f"Missing export {fn_name} in store.js"
        )
    for token in (
        "periodChanged",
        "buildingChanged",
        "roleChanged",
        "viewChanged",
        "densityChanged",
        "accessibilityChanged",
        "contextUpdated",
        "applyAccessibilityPreferences",
        "localStorage",
        "hydrateCachedAccessibilityPreferences();",
    ):
        assert token in store_js, f"Missing contract token {token!r} in store.js"

    ui_js = (core_dir / "ui_primitives.js").read_text(encoding="utf-8")
    dom_js = (core_dir / "_ui_dom.js").read_text(encoding="utf-8")
    assert "export const UNDO_DELAY_MS = 8000;" in ui_js
    for fn_name in (
        "getToastContainer",
        "showToast",
        "scheduleUndoCommit",
        "flushPendingUndoCommits",
        "getPendingUndoCount",
    ):
        assert re.search(rf"\bexport\s+function\s+{fn_name}\s*\(", ui_js), (
            f"Missing export {fn_name} in ui_primitives.js"
        )
    for fn_name in (
        "createEl",
        "setChildren",
        "renderSkeleton",
        "setupDialog",
        "openDialog",
        "closeDialog",
        "copyText",
        "showCopiedFeedback",
        "bindCopyHelper",
        "canWebShare",
        "shareContent",
    ):
        assert re.search(rf"\bexport\s+(?:async\s+)?function\s+{fn_name}\s*\(", dom_js), (
            f"Missing export {fn_name} in _ui_dom.js"
        )
        assert fn_name in ui_js, f"Missing re-export {fn_name} in ui_primitives.js"

    for token in (
        "visibilitychange",
        "visibilityState",
        "pagehide",
        "keepalive: true",
        "idempotencyKey",
        'data-undo-action": "cancel"',
        '"undo-toast"',
        '"undo-toast-progress"',
    ):
        assert token in ui_js, f"Missing contract token {token!r} in ui_primitives.js"

    for token in (
        "dialog.showModal",
        "data-dialog-close",
        'data-copied", "true"',
        "navigator.clipboard",
        "nav.share",
        "AbortError",
    ):
        assert token in dom_js, f"Missing contract token {token!r} in _ui_dom.js"


def test_lazy_views_dashboard_and_units_contracts() -> None:
    views_dir = FRONTEND_DIR / "js" / "views"
    required_modules = (
        "dashboard.js",
        "units.js",
        "building.js",
        "_building_profiles_tab.js",
        "_building_oil_tab.js",
        "leases.js",
        "_lease_modals.js",
        "_unit_crud_modals.js",
        "_heating_oil_renderers.js",
        "_units_renderers.js",
        "_unit_drawer.js",
        "_unit_drawer_sections.js",
        "_quick_payment_dialog.js",
    )
    el_flat = _flatten_keys(json.loads((LOCALES_DIR / "el.json").read_text(encoding="utf-8")))
    en_flat = _flatten_keys(json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8")))
    t_key_re = re.compile(r"""\bt\(\s*["']([a-zA-Z0-9_.-]+)["']""")

    texts: dict[str, str] = {}
    for name in required_modules:
        path = views_dir / name
        assert path.is_file(), f"Missing lazy view module: {name}"
        content = path.read_text(encoding="utf-8")
        lines = content.splitlines()
        assert len(lines) <= 450, f"View module {name} exceeds 450-line soft limit ({len(lines)} lines)"
        assert 'type="number"' not in content and 'type: "number"' not in content, (
            f"Forbidden numeric input type=number found in {name}"
        )
        for match in t_key_re.finditer(content):
            key = match.group(1)
            assert key in el_flat, f"Missing i18n key {key!r} (referenced in {name}) in el.json"
            assert key in en_flat, f"Missing i18n key {key!r} (referenced in {name}) in en.json"
        texts[name] = content

    # Never place data-guide-id attributes inside <dialog> modules
    for dialog_mod in ("_unit_drawer.js", "_unit_drawer_sections.js", "_quick_payment_dialog.js"):
        assert "data-guide-id" not in texts[dialog_mod], (
            f"Forbidden data-guide-id inside <dialog> module {dialog_mod}"
        )

    # Dashboard contracts: Zero Dead UI oil card, KPIs, pending actions, periodChanged, guide hooks
    for token in (
        "export async function mount",
        "fetchDashboard",
        "periodChanged",
        "has_oil_tank",
        "oil_summary",
        "dashboard-header",
        "dashboard-kpis",
        "dashboard-pending-actions",
    ):
        assert token in texts["dashboard.js"], f"Missing {token!r} in dashboard.js"

    # Adaptive Units contracts: Bento vs Compact Grid, PATCH preferences, quickPaymentRequested
    for token in (
        "export async function mount",
        "fetchUnits",
        "patchUiPreferences",
        "periodChanged",
        "quickPaymentRequested",
        "bento_cards",
        "compact_grid",
        "units-density-toggle",
        "units-bento-grid",
    ):
        assert token in texts["units.js"], f"Missing {token!r} in units.js"

    for token in ("data-label", "units-compact-grid", "unit-summary-card", "unit-quick-action"):
        assert token in texts["_units_renderers.js"], f"Missing {token!r} in _units_renderers.js"

    for token in ("fetchUnitCard", "dialog-drawer", "unpaid_period_assessments", "specific_bills"):
        assert token in texts["_unit_drawer.js"], f"Missing {token!r} in _unit_drawer.js"
    for token in ("expense_breakdown", "details", "summary", "payer_settlements"):
        assert token in texts["_unit_drawer_sections.js"], f"Missing {token!r} in _unit_drawer_sections.js"

    for token in (
        'inputmode: "decimal"',
        "parseDecimalInput",
        "scheduleUndoCommit",
        "/api/v2/ui/payments/quick",
        "details",
        "disclosure",
    ):
        assert token in texts["_quick_payment_dialog.js"], (
            f"Missing {token!r} in _quick_payment_dialog.js"
        )

    # Building & Heating Oil Bidirectional & What-If contracts
    assert "export async function mount" in texts["building.js"]
    assert "has_oil_tank" in texts["building.js"]
    for token in (
        "previewHeatingOilWhatIf",
        "parseDecimalInput",
        'inputmode: "decimal"',
    ):
        assert token in texts["_building_oil_tab.js"], f"Missing {token!r} in _building_oil_tab.js"

    for token in ('"output"', "data-label", "heating-oil-disabled", "renderOilOutputs"):
        assert token in texts["_heating_oil_renderers.js"], (
            f"Missing {token!r} in _heating_oil_renderers.js"
        )


def test_minimal_tenant_portal_modules_cohesion_and_i18n_coverage() -> None:
    portals_js_dir = FRONTEND_DIR / "js" / "portals"
    el_flat = _flatten_keys(json.loads((LOCALES_DIR / "el.json").read_text(encoding="utf-8")))
    en_flat = _flatten_keys(json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8")))
    t_key_re = re.compile(r"""\bt\(\s*["']([a-zA-Z0-9_.-]+)["']""")

    for name in ("tenant_portal.js", "_tenant_portal_renderers.js"):
        path = portals_js_dir / name
        assert path.is_file(), f"Missing portal JS module: {name}"
        content = path.read_text(encoding="utf-8")
        lines = content.splitlines()
        assert len(lines) <= 450, f"Portal JS module {name} exceeds 450-line soft limit ({len(lines)} lines)"
        assert 'type="number"' not in content and 'type: "number"' not in content
        for match in t_key_re.finditer(content):
            key = match.group(1)
            assert key in el_flat, f"Missing i18n key {key!r} (referenced in {name}) in el.json"
            assert key in en_flat, f"Missing i18n key {key!r} (referenced in {name}) in en.json"

