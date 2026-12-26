"""Tests for Koinohrista v2 Frontend Foundation:
- i18n JSON dictionary parity (`el.json` <-> `en.json`) & presenter key coverage
- Pure CSS3 Design System (`app/frontend/css/tokens.css`)
- Pure Vanilla ES6+ utility module (`app/frontend/js/utils.js`)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue
from threading import Thread

import pytest

from app.presenters.context import _NAV_SPECS_BY_ROLE, _ROLE_SHELL_MAP

ROOT_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT_DIR / "app" / "frontend"
LOCALES_DIR = FRONTEND_DIR / "locales"
TOKENS_CSS = FRONTEND_DIR / "css" / "tokens.css"
UTILS_JS = FRONTEND_DIR / "js" / "utils.js"


def test_currency_inputs_and_formatting_in_mobile_browser(tmp_path: Path) -> None:
    firefox = shutil.which("firefox")
    browser = next((path for name in ("chromium", "chromium-browser", "chrome", "msedge")
                    if (path := shutil.which(name))), None)
    if os.name == "nt":
        program_files = Path(os.environ["ProgramFiles"])
        firefox_path = program_files / "Mozilla Firefox/firefox.exe"
        firefox = firefox or (str(firefox_path) if firefox_path.is_file() else None)
        chrome = program_files / "Google/Chrome/Application/chrome.exe"
        edge = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft/Edge/Application/msedge.exe"
        browser = browser or next((str(path) for path in (chrome, edge) if path.is_file()), None)
    if not (firefox or browser):
        pytest.skip("Firefox or Chromium is required for the native input event checks")

    page = f"""<!doctype html>
<html lang="el"><meta charset="utf-8">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<link rel="stylesheet" href="/css/workspace.css">
<body>
  <input id="eur" inputmode="decimal" data-currency="EUR">
  <input id="jpy" inputmode="decimal" data-currency="JPY">
  <input id="kwd" inputmode="decimal" data-currency="KWD">
  <input id="default-amount" inputmode="decimal">
  <input id="override" inputmode="decimal" data-currency="KWD" data-currency-decimals="4"
    step="0.0025" min="-0.0040" max="0.0040">
  <input id="plain-decimal" inputmode="decimal">
  <input id="plain-numeric" inputmode="numeric">
  <table class="data-table"><thead><tr><th></th></tr></thead>
    <tbody><tr><td data-label="EUR"></td></tr></tbody></table>
  <script>
    const report = (message) => fetch("/result", {{ method: "POST", body: String(message) }});
    window.addEventListener("error", (event) => report(event.message || event.target.src), true);
    window.addEventListener("unhandledrejection", (event) => report(event.reason));
  </script>
  <script type="module">
    import {{ formatCurrency, formatDecimalDisplay, parseDecimalInput }} from "/js/utils.js";
    import {{ bindGlobalNumericAndCurrencyEnhancements }} from "/js/_shell_enhancements.js";
    import {{ registerLocaleDictionary, setLanguage }} from "/js/core/i18n.js";
    import {{ store }} from "/js/core/store.js";
    const byId = (id) => document.getElementById(id);
    const check = (actual, expected, label) => {{
      if (actual !== expected) throw new Error(label + ": " + actual + " !== " + expected);
    }};
    const paste = (input, text) => {{
      input.select();
      const clipboardData = new DataTransfer();
      clipboardData.setData("text/plain", text);
      const event = new ClipboardEvent("paste", {{ clipboardData, bubbles: true, cancelable: true }});
      if (event.clipboardData?.getData("text/plain") !== text) {{
        Object.defineProperty(event, "clipboardData", {{ value: clipboardData }});
      }}
      input.dispatchEvent(event);
    }};
    const type = (input, text) => {{
      input.dispatchEvent(new InputEvent("beforeinput", {{ bubbles: true }}));
      input.value = text;
      input.dispatchEvent(new InputEvent("input", {{ bubbles: true }}));
    }};
    const step = (input, key, shiftKey = false) => {{
      input.dispatchEvent(new KeyboardEvent("keydown", {{ key, shiftKey, bubbles: true }}));
    }};
    try {{
      bindGlobalNumericAndCurrencyEnhancements();
      const eur = byId("eur"), jpy = byId("jpy"), kwd = byId("kwd"), override = byId("override");
      for (const [locale, separator] of [["el", ","], ["en", "."]]) {{
        registerLocaleDictionary(locale, {{ meta: {{ dir: "ltr" }} }});
        await setLanguage(locale, {{ hydrate: false }});
        check(formatCurrency("12.34", "JPY", locale).includes(separator), false, "JPY precision");
        check(formatCurrency("12", "EUR", locale).includes("12" + separator + "00"), true, "EUR precision");
        check(formatCurrency("12", "KWD", locale).includes("12" + separator + "000"), true, "KWD precision");
        check(formatCurrency("1.2345", "KWD", locale, {{ decimals: 4 }}).includes("1" + separator + "2345"),
          true, "explicit precision");
        store.applyUiContext({{ base_currency: "JPY" }});
        const defaultAmount = byId("default-amount");
        paste(defaultAmount, "10");
        step(defaultAmount, "ArrowUp");
        check(defaultAmount.value, "11", "workspace currency default");
        check(defaultAmount.parentElement.querySelector(".currency-input-suffix").textContent,
          new Intl.NumberFormat(locale, {{ style: "currency", currency: "JPY" }})
            .formatToParts(0).find((part) => part.type === "currency").value, "updated currency suffix");
        paste(jpy, formatCurrency("1234", "JPY", locale));
        check(jpy.value, "1234", "pasted grouped integer");
        type(jpy, "1234.1");
        check(jpy.value, "1234", "JPY rejects fractional typing");
        step(jpy, "ArrowUp");
        check(jpy.value, "1235", "JPY keyboard step");
        paste(eur, formatCurrency("1234.56", "EUR", locale));
        check(eur.value, "1234" + separator + "56", "pasted EUR");
        paste(eur, "12" + separator + "345");
        check(eur.value, "1234" + separator + "56", "excess pasted precision");
        paste(eur, "1" + (separator === "," ? "." : ",") + "234");
        check(eur.value, "1234" + separator + "56", "ambiguous paste never changes amount");
        paste(eur, "99 USD");
        check(eur.value, "1234" + separator + "56", "mismatched currency paste");
        type(eur, "1" + (separator === "," ? "." : ",") + "23");
        check(eur.value, "1" + separator + "23", "alternate decimal key");
        paste(kwd, "1.234");
        check(kwd.value, "1" + separator + "234", "pasted canonical decimal");
        const large = "9007199254740993.125";
        check(formatDecimalDisplay(large, locale, {{ decimals: 3, useGrouping: false }}),
          "9007199254740993" + separator + "125", "ungrouped decimal for editable fields");
        paste(kwd, formatCurrency(large, "KWD", locale));
        check(parseDecimalInput(kwd.value), large, "exact pasted large amount");
        kwd.parentElement.querySelector("button").dispatchEvent(new PointerEvent("pointerdown"));
        check(JSON.stringify({{ amount: parseDecimalInput(kwd.value) }}),
          '{{"amount":"9007199254740993.126"}}', "pointer step and API string");
        paste(override, "0");
        step(override, "ArrowDown", true);
        check(parseDecimalInput(override.value), "-0.0040", "shift step and lower bound");
        step(override, "ArrowUp", true);
        check(parseDecimalInput(override.value), "0.0040", "shift step and upper bound");

        // Cursor-position order stepping (EUR, plain decimal, plain numeric)
        const setCaret = (input, pos) => {{
          input.focus();
          input.setSelectionRange(pos, pos);
        }};
        type(eur, "1234" + separator + "56");
        setCaret(eur, 1);
        step(eur, "ArrowUp");
        check(eur.value, "2234" + separator + "56", "EUR thousands step up");
        check(eur.selectionStart, 1, "EUR thousands caret preserved");
        step(eur, "ArrowDown");
        check(eur.value, "1234" + separator + "56", "EUR thousands step down");
        setCaret(eur, 4);
        step(eur, "ArrowUp");
        check(eur.value, "1235" + separator + "56", "EUR units step up");
        check(eur.selectionStart, 4, "EUR units caret preserved");
        step(eur, "ArrowDown");
        check(eur.value, "1234" + separator + "56", "EUR units step down");
        setCaret(eur, 7);
        step(eur, "ArrowUp");
        check(eur.value, "1234" + separator + "57", "EUR hundredths step up");
        check(eur.selectionStart, 7, "EUR hundredths caret preserved");
        step(eur, "ArrowDown");
        check(eur.value, "1234" + separator + "56", "EUR hundredths step down");
        type(eur, "9234" + separator + "56");
        setCaret(eur, 1);
        step(eur, "ArrowUp");
        check(eur.value, "10234" + separator + "56", "EUR thousands carry over");
        check(eur.selectionStart, 2, "EUR thousands carry caret");
        step(eur, "ArrowUp");
        check(eur.value, "11234" + separator + "56", "EUR repeated thousands step");

        const plainDec = byId("plain-decimal");
        type(plainDec, "1234" + separator + "56");
        setCaret(plainDec, 1);
        step(plainDec, "ArrowUp");
        check(plainDec.value, "2234" + separator + "56", "plain decimal thousands");
        setCaret(plainDec, 4);
        step(plainDec, "ArrowUp");
        check(plainDec.value, "2235" + separator + "56", "plain decimal units");
        setCaret(plainDec, 7);
        step(plainDec, "ArrowUp");
        check(plainDec.value, "2235" + separator + "57", "plain decimal hundredths");
        setCaret(plainDec, 1);
        plainDec.parentElement.querySelector("button").dispatchEvent(new PointerEvent("pointerdown"));
        check(plainDec.value, "3235" + separator + "57", "plain decimal pointer thousands");

        const plainNum = byId("plain-numeric");
        type(plainNum, "1234");
        setCaret(plainNum, 1);
        step(plainNum, "ArrowUp");
        check(plainNum.value, "2234", "plain numeric thousands");
        setCaret(plainNum, 4);
        step(plainNum, "ArrowUp");
        check(plainNum.value, "2235", "plain numeric units");
      }}
      check(innerWidth < 768, true, "mobile viewport");
      check(getComputedStyle(document.querySelector("thead")).display, "none", "table-to-card");
      check(kwd.parentElement.getBoundingClientRect().right <= innerWidth, true, "input fits viewport");
      window.focus();
      kwd.focus();
      await new Promise((resolve) => requestAnimationFrame(resolve));
      const wrapper = kwd.parentElement;
      check(document.activeElement, kwd, "keyboard focus");
      if (document.hasFocus()) {{
        check(getComputedStyle(wrapper.querySelector(".numeric-step-btns")).pointerEvents,
          "auto", "focus steppers");
      }} else {{
        // Headless windows can route input to the focused element while the document remains inactive.
        const baseStyle = [...document.styleSheets].find((sheet) => sheet.href?.endsWith("/css/base.css"));
        const focusRule = [...baseStyle.cssRules].find((rule) =>
          rule.selectorText === ".numeric-input-wrap:focus-within .numeric-step-btns");
        check(focusRule?.style.pointerEvents, "auto", "focus steppers style");
      }}
      await report("passed");
    }} catch (error) {{
      await report(error.message);
    }}
  </script>
</body></html>"""
    results: Queue[str] = Queue()

    class CurrencyFixtureHandler(SimpleHTTPRequestHandler):
        extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".js": "text/javascript"}

        def do_GET(self) -> None:
            if self.path != "/":
                super().do_GET()
                return
            body = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            if self.path != "/result":
                self.send_error(404)
                return
            result = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
            self.send_response(204)
            self.end_headers()
            results.put(result)

    profile = tmp_path / "profile"
    profile.mkdir()
    browser_environment = dict(os.environ)
    if firefox:
        (profile / "user.js").write_text(
            'user_pref("network.proxy.type", 0);\n'
            'user_pref("network.manage-offline-status", false);\n',
            encoding="utf-8",
        )
        browser_environment.update(MOZ_HEADLESS_WIDTH="540", MOZ_HEADLESS_HEIGHT="760")
        command = [firefox, "-headless", "-no-remote", "-profile", str(profile)]
    else:
        command = [browser, "--headless", "--no-first-run", "--no-default-browser-check",
                   "--disable-background-networking", "--window-size=540,760", f"--user-data-dir={profile}"]

    with ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(CurrencyFixtureHandler, directory=FRONTEND_DIR),
    ) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            with subprocess.Popen(
                [*command, f"http://127.0.0.1:{server.server_port}/"], env=browser_environment,
            ) as child:
                try:
                    result = results.get(timeout=60)
                finally:
                    if child.poll() is None:
                        child.terminate()
        finally:
            server.shutdown()
            worker.join()
    assert result == "passed", result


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

    finance_v2_keys = {
        "finance_v2.section_title",
        "finance_v2.provider_payments_title",
        "finance_v2.provider_payment_source",
        "finance_v2.submeter_label",
        "finance_v2.submeter_rollover_limit",
        "finance_v2.collection_mode_label",
        "finance_v2.payer_credit_title",
        "finance_v2.payer_credit_reserved",
        "finance_v2.manual_offset_title",
        "finance_v2.advances_title",
        "finance_v2.receipt_allocation_fifo",
        "finance_v2.receipt_surplus_preview",
        "finance_v2.aria_payer_card",
        "finance_v2.aria_status_badge",
        "finance_v2.error_unauthorized_silo",
        "finance_v2.error_currency_mismatch",
        "finance_v2.error_insufficient_credit",
        "finance_v2.error_double_settlement",
        "finance_v2.error_amount_exceeds_balance",
    }
    assert finance_v2_keys.issubset(el_flat.keys())
    assert finance_v2_keys.issubset(en_flat.keys())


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
        ".progress-track",
        "overflow-wrap: anywhere",
        "@media (prefers-reduced-motion: reduce)",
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
        ".portal-payment-qr",
        "aspect-ratio: 1",
        "object-fit: contain",
        "@media (max-width: 47.9375rem)",
    ):
        assert token in portal_css, f"Missing {token!r} in portal.css"

    assert ".portal-payment-qr" in portal_css
    assert "inline-size: min(12rem, 100%)" in portal_css


def test_step17_oil_expense_reserve_i18n_and_mobile_card_contract() -> None:
    el_data = json.loads((LOCALES_DIR / "el.json").read_text(encoding="utf-8"))
    en_data = json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8"))
    el_flat = _flatten_keys(el_data)
    en_flat = _flatten_keys(en_data)

    required_keys = {
        "expenses.col_allocations",
        "expenses.entry_direction_charge",
        "expenses.entry_direction_refund",
        "expenses.manual_override_badge",
        "expenses.desync_warning",
        "oil_settlement.title_move_in",
        "oil_settlement.title_move_out",
        "oil_settlement.method_fifo_layers",
        "oil_settlement.layers_title",
        "oil_settlement.payers_title",
        "oil_settlement.reserve_movements_title",
        "oil_settlement.manual_override_warning",
        "reserve_fund.title",
        "reserve_fund.manual_override_warning",
        "reserve_fund.col_date",
        "reserve_fund.col_status",
        "reserve_fund.source_type_oil_move_out_offset",
    }
    assert required_keys.issubset(el_flat)
    assert required_keys.issubset(en_flat)
    for key in required_keys:
        assert el_flat[key].strip() and en_flat[key].strip()

    workspace_css = (FRONTEND_DIR / "css" / "workspace.css").read_text(encoding="utf-8")
    for token in (
        ".data-table td[data-label]::before",
        "@media (max-width: 47.9375rem)",
        ".data-table tr",
        ".data-table .badge",
        "overflow-wrap: anywhere",
        "white-space: normal",
    ):
        assert token in workspace_css, f"Missing responsive table contract token: {token!r}"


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


def test_table_date_column_sorting_in_browser(tmp_path: Path) -> None:
    sort_js = FRONTEND_DIR / "js" / "core" / "_table_sort.js"
    assert sort_js.is_file()
    assert len(sort_js.read_text(encoding="utf-8").splitlines()) <= 450

    firefox = shutil.which("firefox")
    browser = next((path for name in ("chromium", "chromium-browser", "chrome", "msedge")
                    if (path := shutil.which(name))), None)
    if os.name == "nt":
        program_files = Path(os.environ["ProgramFiles"])
        firefox_path = program_files / "Mozilla Firefox/firefox.exe"
        firefox = firefox or (str(firefox_path) if firefox_path.is_file() else None)
        chrome = program_files / "Google/Chrome/Application/chrome.exe"
        edge = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft/Edge/Application/msedge.exe"
        browser = browser or next((str(path) for path in (chrome, edge) if path.is_file()), None)
    if not (firefox or browser):
        pytest.skip("Firefox or Chromium is required for the table date sort browser checks")

    page = """<!doctype html>
<html lang="el"><meta charset="utf-8">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<link rel="stylesheet" href="/css/workspace.css">
<body>
  <table id="t-el" class="data-table">
    <thead><tr><th>Τίτλος</th><th>Ημερομηνία</th><th>Ποσό</th></tr></thead>
    <tbody>
      <tr data-id="b"><td>Β</td><td>15/03/2026</td><td>10,00 €</td></tr>
      <tr data-id="dash"><td>Κενό</td><td>—</td><td>0,00 €</td></tr>
      <tr data-id="a"><td>Α</td><td>02/01/2026</td><td>20,00 €</td></tr>
      <tr data-id="c"><td>Γ</td><td>2026-02-10</td><td>30,00 €</td></tr>
    </tbody>
  </table>
  <table id="t-range" class="data-table">
    <thead><tr><th>Περίοδος</th></tr></thead>
    <tbody>
      <tr data-id="r2"><td>01/12/2026 — 31/12/2026</td></tr>
      <tr data-id="r1"><td>01/05/2026 — Αορίστου</td></tr>
    </tbody>
  </table>
  <script>
    const report = (message) => fetch("/result", { method: "POST", body: String(message) });
    window.addEventListener("error", (event) => report(event.message || event.target.src), true);
    window.addEventListener("unhandledrejection", (event) => report(event.reason));
  </script>
  <script type="module">
    import { enhanceSortableDateColumns, parseDateSortValue } from "/js/core/_table_sort.js";
    import { registerLocaleDictionary, setLanguage } from "/js/core/i18n.js";
    const check = (actual, expected, label) => {
      if (actual !== expected) throw new Error(label + ": " + actual + " !== " + expected);
    };
    const rowOrder = (tableId) =>
      Array.from(document.querySelectorAll("#" + tableId + " tbody tr")).map((tr) => tr.dataset.id).join(",");
    try {
      registerLocaleDictionary("el", {
        meta: { dir: "ltr" },
        actions: { sort_by_date: "Ταξινόμηση κατά ημερομηνία" },
        expenses: { status_future: "Μελλοντική" },
        reserve_fund: { not_available: "—" },
        leases: { open_ended: "Αορίστου" },
      });
      await setLanguage("el", { hydrate: false });
      enhanceSortableDateColumns(document);

      const ths = document.querySelectorAll("#t-el thead th");
      check(ths[0].querySelector(".table-sort-btn"), null, "non-date text col has no sort btn");
      check(ths[2].querySelector(".table-sort-btn"), null, "non-date amount col has no sort btn");
      const dateBtn = ths[1].querySelector(".table-sort-btn");
      check(Boolean(dateBtn), true, "date col has sort btn");
      check(dateBtn.querySelectorAll("svg path").length, 2, "two-arrow svg");
      check(ths[1].textContent.trim(), "Ημερομηνία", "th textContent preserved");

      dateBtn.click();
      check(ths[1].getAttribute("aria-sort"), "ascending", "1st click aria-sort");
      check(rowOrder("t-el"), "a,c,b,dash", "1st click asc order");

      dateBtn.click();
      check(ths[1].getAttribute("aria-sort"), "descending", "2nd click aria-sort");
      check(rowOrder("t-el"), "b,c,a,dash", "2nd click desc order");

      dateBtn.click();
      check(ths[1].getAttribute("aria-sort"), "ascending", "3rd click alternates back to asc");
      check(rowOrder("t-el"), "a,c,b,dash", "3rd click asc order");

      const rangeBtn = document.querySelector("#t-range thead th .table-sort-btn");
      check(Boolean(rangeBtn), true, "range col has sort btn");
      rangeBtn.click();
      check(rowOrder("t-range"), "r1,r2", "range asc order");

      check(parseDateSortValue("03/04/2026", "el"), Date.UTC(2026, 3, 3), "el DD/MM/YYYY");
      check(parseDateSortValue("03/04/2026", "en"), Date.UTC(2026, 2, 4), "en MM/DD/YYYY");
      await report("passed");
    } catch (error) {
      await report(error.message);
    }
  </script>
</body></html>"""
    results: Queue[str] = Queue()

    class SortFixtureHandler(SimpleHTTPRequestHandler):
        extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".js": "text/javascript"}

        def do_GET(self) -> None:
            if self.path != "/":
                super().do_GET()
                return
            body = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            if self.path != "/result":
                self.send_error(404)
                return
            result = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
            self.send_response(204)
            self.end_headers()
            results.put(result)

    profile = tmp_path / "profile"
    profile.mkdir()
    browser_environment = dict(os.environ)
    if firefox:
        (profile / "user.js").write_text(
            'user_pref("network.proxy.type", 0);\n'
            'user_pref("network.manage-offline-status", false);\n',
            encoding="utf-8",
        )
        command = [firefox, "-headless", "-no-remote", "-profile", str(profile)]
    else:
        command = [browser, "--headless", "--no-first-run", "--no-default-browser-check",
                   "--disable-background-networking", f"--user-data-dir={profile}"]

    with ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(SortFixtureHandler, directory=FRONTEND_DIR),
    ) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            with subprocess.Popen(
                [*command, f"http://127.0.0.1:{server.server_port}/"],
                env=browser_environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ) as proc:
                try:
                    assert results.get(timeout=30) == "passed"
                finally:
                    proc.terminate()
                    proc.wait(timeout=10)
        finally:
            server.shutdown()
            worker.join(timeout=5)


