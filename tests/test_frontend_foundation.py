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


def _run_frontend_browser_page(tmp_path: Path, page: str, *, width: int = 540) -> None:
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
        pytest.skip("Firefox or Chromium is required for the frontend browser checks")

    results: Queue[str] = Queue()

    class FrontendFixtureHandler(SimpleHTTPRequestHandler):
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
        browser_environment.update(MOZ_HEADLESS_WIDTH=str(width), MOZ_HEADLESS_HEIGHT="760")
        command = [firefox, "-headless", "-no-remote", "-profile", str(profile)]
    else:
        command = [browser, "--headless", "--no-first-run", "--no-default-browser-check",
                   "--disable-background-networking", f"--window-size={width},760", f"--user-data-dir={profile}"]

    with ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(FrontendFixtureHandler, directory=FRONTEND_DIR),
    ) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            with subprocess.Popen(
                [*command, f"http://127.0.0.1:{server.server_port}/"], env=browser_environment,
            ) as child:
                try:
                    result = results.get(timeout=120)
                finally:
                    if child.poll() is None:
                        child.terminate()
        finally:
            server.shutdown()
            worker.join()
    assert result == "passed", result

def test_full_collection_requires_confirmation_in_browser(tmp_path: Path) -> None:
    _run_frontend_browser_page(tmp_path, """<!doctype html><meta charset="utf-8"><main></main>
<script type="module">
const nativeFetch = fetch.bind(window);
try {
  const { setLanguage } = await import("/js/core/i18n.js");
  await setLanguage("el", { fetchImpl: url => nativeFetch(url.replace("/static/", "/")) });
  const { renderUncollectedSection } = await import("/js/views/_payments_uncollected.js");
  let posts = 0, refreshed = 0, message = "";
  window.fetch = async () => { posts++; return Response.json({}); };
  window.confirm = text => { message = text; return false; };
  document.querySelector("main").append(renderUncollectedSection({
    vm: { open_receivables: [{
      target_type: "common_charge_assessment", target_uuid: "assessment", collection_mode: "common_charges",
      apartment_uuid: "apartment", apartment_name: "A1", payer_name: "Payer", payer_responsibility: "tenant",
      billing_year: 2026, billing_month: 12, amount_due: 25, balance_due: 25, currency: "EUR", can_record_payment: true,
    }] },
    state: { year: 2026, month: 12 },
    filters: { kind: "all", apartmentUuid: "", party: "", period: "current" },
    pendingCollections: new Map(), onCommitted: () => { refreshed++; },
  }));
  const button = document.querySelector('[data-action="collect-in-full"]');
  button.click();
  await new Promise(resolve => setTimeout(resolve, 30));
  if (posts || refreshed || button.disabled || !message.includes("Payer") || !message.includes("A1")) {
    throw Error("Cancelled collection must leave the debt untouched and identify the payer");
  }
  window.confirm = () => true;
  button.click();
  await new Promise(resolve => setTimeout(resolve, 50));
  if (posts !== 1 || refreshed !== 1) throw Error("Confirmation must record and refresh once");
  await nativeFetch("/result", { method: "POST", body: "passed" });
} catch (error) {
  await nativeFetch("/result", { method: "POST", body: String(error) + error.stack });
}
</script>""")


@pytest.mark.parametrize("width", [390, 1100])
def test_collection_history_groups_filters_and_localizes_unnamed_payer(tmp_path: Path, width: int) -> None:
    _run_frontend_browser_page(tmp_path, """
<!doctype html><meta charset="utf-8">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<link rel="stylesheet" href="/css/workspace.css">
<main></main>
<script type="module">
const postResult = globalThis.fetch.bind(globalThis);
try {
  const { setLanguage, t } = await import("/js/core/i18n.js");
  await setLanguage("el", { fetchImpl: url => fetch(url.replace("/static/", "/")) });
  const { mountCollectionsTab } = await import("/js/views/payments.js");
  const importedUuid = "0493aff8-64d1-4274-8e88-9a7a78e4436a";
  const importedReference = `CC-202612-${importedUuid}`;
  globalThis.fetch = async () => Response.json({
    can_write: true,
    items: [{
      payment_date: "2026-12-01", payer_type: "tenant", payment_domain: "common_charges",
      payment_method: "cash", verification_status: "verified", amount_base: 20,
      can_edit: true, has_linked_records: true, can_delete: false,
      reference_code: "BANK-42",
    }, {
      payment_date: "2026-12-02", payer_type: "tenant", payment_domain: "common_charges",
      payment_method: "cash", verification_status: "verified", amount_base: 35,
      public_uuid: importedUuid, reference_code: importedReference, payer_name: "Named Tenant",
    }],
  });
  const root = document.querySelector("main");
  const state = { buildingUuid: "building", year: 2026, month: 12, activeRole: "building_admin" };
  mountCollectionsTab({ root, store: { getState: () => state, on: () => () => {} } });
  for (let attempt = 0; attempt < 50 && !root.querySelector("#collections-tab-history"); attempt++) {
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  const checkHelp = () => {
    const buttons = [...root.querySelectorAll(".field-help-btn")];
    if (!buttons.length || buttons.some(b => !b.querySelector("svg"))) throw new Error("Missing info icon");
    for (const popover of root.querySelectorAll("[popover]")) {
      if (getComputedStyle(popover).display !== "none") throw new Error("Help visible without request");
    }
  };
  const addPayment = () => root.querySelector('[data-guide-id="payments-add-btn"]');
  if (addPayment()?.textContent !== t("payments.add_btn")) throw new Error("Missing add payment action");
  root.querySelector("#collections-tab-credits").click();
  checkHelp();
  root.querySelector('[popovertarget="credit-actions-help"]').click();
  if (!root.querySelector("#credit-actions-help:popover-open")) throw new Error("Missing credit help");
  root.querySelector("#collections-tab-history").click();
  if (!root.querySelector("tbody button[disabled]")) throw new Error("Linked payment must block deletion");
  const labels = () => [...root.querySelectorAll(".filter-pill")].map(btn => btn.textContent);
  if (labels().includes(t("payments.domain_rent"))) throw new Error("Building manager sees rent");
  if (!root.querySelector(".history-filter-divider")) throw new Error("Missing filter divider");
  if (!root.querySelector("tbody").textContent.includes(t("payments.payer_type_tenant"))) {
    throw new Error("Missing localized payer role");
  }
  const payerCells = [...root.querySelectorAll("tbody tr")].map(row => row.cells[2].textContent);
  if (!payerCells.includes("Named Tenant") || payerCells.some(cell => cell.includes(importedReference))) {
    throw new Error("Imported collection must show the name without its internal reference");
  }
  if (!payerCells.some(cell => cell.includes("BANK-42"))) throw new Error("Missing bank reference");
  state.activeRole = "org_admin";
  root.querySelector("#collections-tab-uncollected").click();
  root.querySelector("#collections-tab-history").click();
  const expected = ["common_charges", "rent", "private_bill"].map(key => t(`payments.domain_${key}`));
  if (JSON.stringify(labels().slice(-3)) !== JSON.stringify(expected)) throw new Error("Wrong domain order");
  await setLanguage("en", { fetchImpl: url => postResult(url.replace("/static/", "/")) });
  root.querySelector("#collections-tab-uncollected").click();
  if (addPayment()?.textContent !== t("payments.add_btn")) throw new Error("Add payment action should update language");
  await postResult("/result", { method: "POST", body: "passed" });
} catch (error) {
  await postResult("/result", { method: "POST", body: `${error.message}\n${error.stack}` });
}
</script>
""", width=width)


def test_lease_month_boundaries_oil_history_and_provider_dialog(tmp_path: Path) -> None:
    _run_frontend_browser_page(tmp_path, """<!doctype html>
<meta charset="utf-8">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<link rel="stylesheet" href="/css/workspace.css">
<main></main>
<script type="module">
const post = globalThis.fetch.bind(globalThis);
try {
  const { setLanguage, t } = await import("/js/core/i18n.js");
  await setLanguage("el", { fetchImpl: url => fetch(url.replace("/static/", "/")) });
  const { mount } = await import("/js/views/leases.js");
  const { openProviderPaymentsDialog } = await import("/js/views/_expenses_provider_dialog.js");
  const { buildBalancesTable } = await import("/js/views/_building_oil_tables.js");
  const { renderOilTab } = await import("/js/views/_building_oil_tab.js");
  const { createUnitDrawerController } = await import("/js/views/_unit_drawer.js");
  const check = (condition, message) => { if (!condition) throw new Error(message); };
  const root = document.querySelector("main");
  const state = { buildingUuid: "b", year: 2026, month: 12 };
  const handlers = {};
  const lease = (id, from, to) => ({
    public_uuid: id, apartment_uuid: "apt", apartment_name: "A1", start_date: from, end_date: to,
    tenant_name: id, status: to ? "terminated" : "active", write_capabilities: {}, monthly_rent: 300, deposit_amount: 0,
    can_write: id === "last", oil_settlements: [{ public_uuid: "s", settlement_date: "2026-12-01",
      net_amount: 75, currency: "EUR", settlement_type: "move_in" }],
  });
  globalThis.fetch = async () => Response.json({
    apartments: [{ public_uuid: "apt", name: "A1" }], building_uuid: "b", property_today: "2027-01-15",
    active_leases: [lease("last", "2026-12-31", null), lease("future", "2027-01-01", null)],
    past_leases: [lease("first", "2026-09-01", "2026-12-01"), lease("past", "2026-01-01", "2026-11-30")],
  });
  const cleanup = mount({ root, store: {
    getState: () => state, on: (event, fn) => { handlers[event] = fn; return () => {}; },
  } });
  const find = id => root.querySelector(`tr[data-lease-uuid="${id}"]`);
  for (let attempt = 0; attempt < 50 && !find("last"); attempt++) await new Promise(resolve => setTimeout(resolve, 20));
  check(find("last") && find("first") && !find("past") && !find("future"), "Month overlap");
  check(!find("last").textContent.includes(t("oil_settlement.list_title")), "Settlement history shown on lease");
  state.month = 11;
  handlers.periodChanged();
  await new Promise(resolve => setTimeout(resolve, 20));
  check(!find("last") && find("first") && find("past"), "Sticky month change");
  cleanup();
  const readings = buildBalancesTable([{
    measured_at: "2026-12-01T10:00:00Z", measurement_type: "move_in", apartment_name: "A1",
    liters: 123, estimated_value: 345,
  }], "el", false, null, "b", null, { onNavigateToPurchase: () => {} });
  check(!readings.textContent.includes("A1") && readings.textContent.includes("345")
    && readings.textContent.includes(t("oil_crud.move_measurement")), "Measurements must show tank data apart from the apartment");
  check(readings.querySelector("button [aria-hidden]").textContent === "→", "Missing purchase navigation arrow");
  const settlementUrls = [];
  const settlement = {
    public_uuid: "settlement", apartment_uuid: "apt", settlement_type: "move_in",
    settlement_date: "2026-09-03", net_amount: 81.25, currency: "EUR", status: "settled",
    payers: [{ payer_name: "Payer Name" }],
  };
  let activeRole = "building_admin";
  globalThis.fetch = async (input) => {
    const url = new URL(input, location.href);
    if (url.pathname.endsWith("/oil-settlements")) {
      settlementUrls.push(url);
      return Response.json([settlement]);
    }
    return Response.json({
      building_uuid: "b", building_name: "Building", apartment_uuid: "apt", apartment_name: "A1",
      active_role: activeRole, effective_role: activeRole, show_manager_tabs: true, base_currency: "EUR",
      can_view_oil_settlements: activeRole === "building_admin",
    });
  };
  const oilHost = document.createElement("section");
  root.append(oilHost);
  const cleanupOil = renderOilTab({
    host: oilHost, detail: { building_uuid: "b", apartments: [{ public_uuid: "apt", name: "A1" }] },
    state, canEdit: false, dialogHost: root, activeSubTab: "settlements",
  });
  const waitFor = async (predicate) => {
    for (let attempt = 0; attempt < 50 && !predicate(); attempt++) await new Promise(resolve => setTimeout(resolve, 20));
    return predicate();
  };
  check(await waitFor(() => oilHost.querySelector("tbody tr")), "Building history did not load");
  check(oilHost.textContent.includes("A1") && oilHost.textContent.includes("Payer Name")
    && !settlementUrls[0].searchParams.has("apartment_uuid"), "Building history must be building-wide");
  cleanupOil();
  const drawer = createUnitDrawerController({ hostContainer: root, store: { getPeriod: () => state } });
  drawer.open("apt", null, { tab: "oil-settlements" });
  check(await waitFor(() => root.querySelector("#unit-card-panel tbody tr")), "Manager's apartment history did not load");
  check(settlementUrls[1].searchParams.get("apartment_uuid") === "apt", "Apartment filter missing");
  activeRole = "unit_owner";
  drawer.open("apt", null, { tab: "oil-settlements" });
  check(await waitFor(() => root.querySelector('#unit-card-tab-occupancy[aria-selected="true"]')), "Owner fallback missing");
  check(settlementUrls.length === 2 && !root.querySelector("#unit-card-tab-oil-settlements"), "Owner can access oil history");
  drawer.destroy();
  globalThis.fetch = async () => Response.json({ bill_amount: 42, paid_amount: 2, outstanding_amount: 40 });
  await openProviderPaymentsDialog({ dialogHost: root, item: { title: "Test", public_uuid: "test", can_write: true } });
  const dialog = root.querySelector("dialog");
  check(dialog.querySelectorAll("dl dd").length === 3 && !dialog.querySelector(".badge"), "Provider totals");
  check(dialog.querySelector(".dialog-header [data-dialog-close]").textContent === "×", "Provider dismissal");
  check(getComputedStyle(dialog.querySelector(".dialog-footer")).justifyContent === "flex-end", "Provider footer");
  dialog.dispatchEvent(new MouseEvent("click", { clientX: -1, clientY: -1 }));
  check(!dialog.open, "Provider backdrop dismissal");
  await post("/result", { method: "POST", body: "passed" });
} catch (error) {
  await post("/result", { method: "POST", body: error.message + error.stack });
}
</script>""")


def test_rent_tab_links_collections_to_charges_and_shows_receipts_in_totals(tmp_path: Path) -> None:
    _run_frontend_browser_page(tmp_path, """<!doctype html>
<meta charset="utf-8">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<link rel="stylesheet" href="/css/workspace.css">
<body>
<script type="module">
  try {
    const { fetchRentTab, renderRentTab } = await import("/js/views/_lease_rent_tab.js");
    const { buildUnitsCompactGrid } = await import("/js/views/_units_renderers.js");
    const lease = { public_uuid: "lease", apartment_uuid: "unit", apartment_name: "Unit A", tenant_name: "Tenant" };
    const charge = { public_uuid: "feb", currency: "EUR", coverage_from: "2026-02-01",
      coverage_to: "2026-03-01", amount_due: 300, verified_paid: 40, settled: 0,
      pending_payment: 0, outstanding: 260, overdue: 260 };
    const payment = { buildingUuid: "building", year: 2026, month: 2, windowEnd: "2026-03-01" };
    let selected;
    let profileSelected;
    document.body.append(...renderRentTab({
      year: 2026, month: 2, totals: new Map([["EUR", { ...charge,
        earlier_outstanding: 80, earlier_overdue: 80 }]]), cashTotals: new Map([["EUR", 91.25]]),
      rows: [{ lease, charge, payable: true }, { lease, charge: { ...charge, outstanding: 0 }, payable: false }],
      earlierRows: [{ lease, charge: { ...charge, public_uuid: "jan" }, payable: true }],
      payment, reviews: [], profileDestinations: [{ apartment_uuid: "unit", owner_uuid: "owner", owner_name: "Owner" }],
    }, { currency: "EUR", lang: "en", onPayment: (options) => { selected = options; },
      onPaymentProfiles: (uuid) => { profileSelected = uuid; } }));
    const metrics = document.querySelectorAll(".summary-metrics dd");
    if (metrics.length !== 9 || !metrics[8].textContent.includes("91.25")) throw Error("Receipt tile missing");
    if (document.querySelectorAll(".summary-metrics dt button[popovertarget]").length !== 9
      || !document.querySelector('#rent-review button[popovertarget="rent-review-help"]')) throw Error("Missing help controls");
    for (const label of document.querySelectorAll(".summary-metrics dt")) {
      const bounds = label.getBoundingClientRect();
      const icon = label.querySelector("button").getBoundingClientRect();
      if (Math.abs(bounds.right - icon.right) > 1 || Math.abs(bounds.top - icon.top) > 1) {
        throw Error("Help icon must align to the upper-right of its metric");
      }
    }
    const toolbar = document.querySelector(".lease-list-section .view-toolbar");
    const tableTop = toolbar.nextElementSibling.getBoundingClientRect().top;
    const toolbarGap = tableTop - toolbar.getBoundingClientRect().bottom;
    if (!toolbar.querySelector("h3")
      || toolbarGap > parseFloat(getComputedStyle(toolbar.parentElement).rowGap) + 1) {
      throw Error("Rent charge heading and density toggle must share a compact toolbar");
    }
    const rows = [...document.querySelectorAll("tbody tr")];
    if (rows[1].querySelector("button")) throw Error("Settled row exposes a collection action");
    rows[0].querySelector("button").click();
    if (selected.chargeUuid !== "feb" || selected.currency !== "EUR") throw Error("Wrong selected charge");
    rows[0].querySelectorAll("button")[1].click();
    if (profileSelected !== "owner" || rows[2].querySelectorAll("button").length !== 1) throw Error("Wrong profile placement");
    if (rows[2].closest("details").open) throw Error("Earlier charges are not collapsed");
    const grid = buildUnitsCompactGrid([{
      apartment_uuid: "unit", apartment_name: "Unit A", has_linked_owner: false,
      category_breakdown: [{ category: "rent", can_record_payment: true }],
    }], { base_currency: "EUR" }, "en", {
      onOpenDrawer: (uuid) => { selected = `drawer-${uuid}`; }, onRentCollection: (uuid) => { selected = uuid; },
    });
    if (!grid.querySelector('button.unit-owner-warning[title]')) throw Error("Missing owner warning");
    grid.querySelector("tbody td:last-child button").click();
    if (selected !== "drawer-unit") throw Error("Unit card should be the first row action");
    grid.querySelector("tbody td:last-child button:last-child").click();
    if (selected !== "unit") throw Error("Wrong apartment selected for rent collection");
    const nativeFetch = window.fetch;
    let finishReceipts, submitted;
    window.fetch = (input, options) => {
      const url = new URL(input, location.href);
      if (url.pathname.endsWith("/rent-tab")) {
        return Promise.resolve(Response.json({ items: [], profile_destinations: [] }));
      }
      if (url.pathname.endsWith("/payments") && url.searchParams.get("payment_domain") === "rent") {
        return new Promise((resolve) => { finishReceipts = resolve; });
      }
      if (url.pathname.endsWith("/rent-charges")) {
        return Promise.resolve(Response.json({
          as_of: "2026-02-20",
          targets: [
            { target_uuid: "jan", payer_uuid: "payer", currency: "EUR",
              period_start: "2026-01-01", period_end: "2026-02-01", outstanding: "100.00" },
            { target_uuid: "feb", payer_uuid: "payer", currency: "EUR",
              period_start: "2026-02-01", period_end: "2026-03-01", outstanding: "300.00" },
          ],
          charges: [{ payers: [{ payer_uuid: "payer", payer_name: "One Payer" }] }],
        }));
      }
      if (url.pathname.endsWith("/payments") && options.method === "POST") {
        submitted = JSON.parse(options.body);
        return Promise.resolve(Response.json({ verification_status: "verified", public_uuid: "receipt" }));
      }
      return nativeFetch.call(window, input, options);
    };
    const view = await fetchRentTab({ state: payment });
    if (!view.cashPending || !finishReceipts) throw Error("Receipts should load independently");
    finishReceipts(Response.json({ items: [{ currency_original: "EUR", amount_original: "91.25" }] }));
    if ((await view.receipts).cashTotals.get("EUR") !== 91.25) throw Error("Incorrect receipt amount");
    const { createRentPaymentDialog } = await import("/js/views/_rent_payment_dialog.js");
    const controller = createRentPaymentDialog({ hostContainer: document.body, formatCoverage: (start) => start });
    await controller.open({ ...payment, lease, currency: "EUR", chargeUuid: "feb" });
    const dialog = document.querySelector("#rent-payment");
    const payer = dialog.querySelector("#rent-payment-payer-name");
    if (!payer.readOnly || payer.value !== "One Payer"
      || !dialog.querySelector("#rent-payment-payer").closest(".field").hidden) throw Error("Single payer should be read-only");
    const amount = dialog.querySelector("#rent-payment-amount");
    const balance = dialog.querySelector("#rent-payment-balance");
    const allocationMode = dialog.querySelector("#rent-payment-allocation");
    amount.value = "240.00";
    amount.dispatchEvent(new Event("input", { bubbles: true }));
    if (!/60[.,]00/.test(balance.value)) throw Error("Partial collection should leave 60 due");
    allocationMode.value = "fifo";
    allocationMode.dispatchEvent(new Event("change"));
    if (!/160[.,]00/.test(balance.value) || dialog.querySelectorAll("tbody tr").length !== 2) {
      throw Error("FIFO should include both unpaid cycles");
    }
    allocationMode.value = "explicit";
    allocationMode.dispatchEvent(new Event("change"));
    if (dialog.querySelectorAll("tbody input:not([disabled])").length !== 2) {
      throw Error("Manual mode should expose the cycle amounts");
    }
    allocationMode.value = "selected_charge";
    allocationMode.dispatchEvent(new Event("change"));
    amount.value = "350.00";
    amount.dispatchEvent(new Event("input", { bubbles: true }));
    dialog.querySelector("form").requestSubmit();
    if (submitted?.lease_payer_uuid !== "payer" || submitted.amount_base !== "350.00"
      || submitted.selected_amounts.feb !== "300.00" || submitted.credit_amount !== "50.00") {
      throw Error("Receipt must allocate 300 and carry 50 as credit");
    }
    controller.destroy();
    window.fetch = nativeFetch;
    await fetch("/result", { method: "POST", body: "passed" });
  } catch (error) {
    await fetch("/result", { method: "POST", body: String(error.stack || error) });
  }
</script>
""")


def test_scoped_collection_dialog_filters_targets_and_prefills_the_requested_charge(tmp_path: Path) -> None:
    _run_frontend_browser_page(tmp_path, """<!doctype html>
<meta charset="utf-8">
<body>
<script type="module">
  const nativeFetch = window.fetch.bind(window);
  try {
    const { openCreatePaymentDialog } = await import("/js/views/_payments_modals.js");
    const host = document.createElement("div");
    document.body.append(host);
    const receivable = {
      apartment_uuid: "apt", target_type: "common_charge_assessment", collection_mode: "common_charges",
      currency: "EUR", silo: "building", beneficiary_uuid: "building", payer_responsibility: "tenant",
      lease_uuid: "lease-1", lease_payer_uuid: "payer-1", payer_name: "Former payer",
      can_record_payment: true, billing_year: 2026,
    };
    const vm = {
      building_uuid: "building", base_currency: "EUR",
      apartments: ["apt", "another-unit"].map((id) => ({ public_uuid: id, name: id, can_write: true, payers: [] })),
      open_receivables: [
        { ...receivable, target_uuid: "first", billing_month: 3, balance_due: 25 },
        { ...receivable, target_uuid: "preferred", billing_month: 4, balance_due: 40 },
        { ...receivable, lease_payer_uuid: "payer-2", target_uuid: "other-payer", billing_month: 4, balance_due: 30 },
        { ...receivable, target_uuid: "read-only", balance_due: 60, can_record_payment: false },
        { ...receivable, apartment_uuid: "another-unit", target_uuid: "read-only-elsewhere", balance_due: 60, can_record_payment: false },
        { ...receivable, target_type: "expense_allocation", collection_mode: "standalone",
          target_uuid: "expense-share", billing_month: 2, balance_due: 75 },
      ],
    };
    let payload;
    window.fetch = (input, options) => {
      if (new URL(input, location.href).pathname === "/api/v2/payments" && options.method === "POST") {
        payload = JSON.parse(options.body);
        return Promise.resolve(Response.json({ verification_status: "pending_review" }));
      }
      return nativeFetch(input, options);
    };
    const open = (opts) => new Promise((resolve) => {
      openCreatePaymentDialog({ dialogHost: host, vm, onCommitted: resolve, ...opts });
    });
    const commonDone = open({ collectionType: "common_charge_assessment", preferredTargetUuid: "preferred" });
    const mode = host.querySelector('[data-field="payment-mode"]');
    const apartment = host.querySelector('[data-field="payment-apartment"]');
    const targets = [...host.querySelectorAll('input[data-target-uuid]')];
    if (apartment.options.length !== 1 || mode.value !== "manual" || targets.length !== 2
        || !targets.find((item) => item.dataset.targetUuid === "preferred")?.checked) {
      throw Error("Scoped collection must preselect only the requested payer's eligible assessment");
    }
    mode.value = "fifo";
    mode.dispatchEvent(new Event("change"));
    host.querySelector("form").requestSubmit();
    if (payload?.target_type !== "common_charge_assessment" || payload.lease_payer_uuid !== "payer-1"
        || payload.selected_amounts?.first !== "25.00" || payload.selected_amounts.preferred !== "15.00") {
      throw Error("FIFO must use only eligible assessments for the selected payer");
    }
    await commonDone;
    payload = undefined;
    const standaloneDone = open({ collectionType: "specific_bill", lockedApartmentUuid: "apt" });
    host.querySelector("form").requestSubmit();
    if (payload?.target_type !== "specific_bill" || payload.selected_amounts?.["expense-share"] !== "75.00"
        || Object.keys(payload.selected_amounts).length !== 1) {
      throw Error("Standalone collection must post the expense allocation UUID");
    }
    await standaloneDone;
    await nativeFetch("/result", { method: "POST", body: "passed" });
  } catch (error) {
    await nativeFetch("/result", { method: "POST", body: String(error.stack || error) });
  }
</script>
""")


def test_unit_owner_warning_opens_the_current_owner_form_and_focuses_email(tmp_path: Path) -> None:
    _run_frontend_browser_page(tmp_path, """<!doctype html>
<meta charset="utf-8">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<link rel="stylesheet" href="/css/workspace.css">
<body>
<script type="module">
  const nativeFetch = window.fetch.bind(window);
  try {
    const { buildUnitsCompactGrid } = await import("/js/views/_units_renderers.js");
    const { createUnitDrawerController } = await import("/js/views/_unit_drawer.js");
    const card = { apartment_uuid: "unit", apartment_name: "Unit A", building_uuid: "building",
      building_name: "Building", reference_date: "2026-02-20", occupancy_kind: "vacant",
      can_edit_ownership_fields: true, can_view_ownership_fields: true, owners: [] };
    const oldOwner = { public_uuid: "old", full_name: "Former owner", valid_to: "2026-01-31" };
    const owner = { public_uuid: "owner", full_name: "Current owner", valid_from: "2026-02-01",
      ownership_type: "full_ownership", ownership_pct: "100", email: null };
    let activeOwners = [];
    window.fetch = (input, options) => {
      const { pathname } = new URL(input, location.href);
      if (pathname === "/api/v2/ui/units/unit") return Promise.resolve(Response.json(card));
      if (pathname.endsWith("/apartments/unit/owners")) {
        return Promise.resolve(Response.json([oldOwner, ...activeOwners]));
      }
      return nativeFetch(input, options);
    };
    const drawer = createUnitDrawerController({
      hostContainer: document.body, store: { getPeriod: () => ({ year: 2026, month: 1 }) },
      getPaymentTargetTypes: () => new Set(),
    });
    const table = buildUnitsCompactGrid([{ ...card, has_linked_owner: false }], {}, "en", {
      onLinkOwner: (uuid, trigger) => drawer.open(uuid, trigger, { tab: "occupancy", linkOwner: true }),
    });
    document.body.append(table);
    const warning = table.querySelector("button.unit-owner-warning");
    const warningRect = warning.getBoundingClientRect();
    const nameRect = warning.nextElementSibling.getBoundingClientRect();
    if (warningRect.right > nameRect.left || warningRect.bottom <= nameRect.top || warningRect.top >= nameRect.bottom) {
      throw Error("Owner warning must be to the left of the apartment name");
    }
    const waitFor = async (selector) => {
      const end = Date.now() + 5000;
      while (Date.now() < end) {
        const element = document.querySelector(selector);
        if (element) return element;
        await new Promise((resolve) => setTimeout(resolve, 25));
      }
      throw Error("Missing " + selector);
    };
    const checkForm = async (expectedName) => {
      const email = await waitFor("#owner-crud-modal[open] #owner-crud-email");
      if (!document.querySelector("#unit-card-drawer[open]")) throw Error("Apartment card must stay open");
      if (document.querySelector("#owner-crud-name").value !== expectedName) throw Error("Wrong owner form");
      if (document.activeElement !== email || getComputedStyle(email).outlineStyle !== "solid") {
        throw Error("The link email must be focused and outlined");
      }
      if (email.hasAttribute("aria-invalid")) throw Error("The visual cue must not claim a validation error");
    };
    warning.click();
    await checkForm("");
    document.querySelector("#owner-crud-modal").close();
    drawer.close();
    await new Promise((resolve) => setTimeout(resolve, 30));
    activeOwners = [owner];
    warning.click();
    await checkForm(owner.full_name);
    drawer.destroy();
    await nativeFetch("/result", { method: "POST", body: "passed" });
  } catch (error) {
    await nativeFetch("/result", { method: "POST", body: String(error.stack || error) });
  }
</script>
""")


@pytest.mark.parametrize("width", (540, 1100))
def test_rent_backfill_refreshes_existing_cycles_after_reopening_in_browser(tmp_path: Path, width: int) -> None:
    page = """<!doctype html>
<meta charset="utf-8">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<link rel="stylesheet" href="/css/workspace.css">
<main></main>
<script type="module">
import { createLeaseBackfillDialog } from "/js/views/_lease_backfill_dialog.js";
import { decorateLocaleDateInput } from "/js/core/_date_inputs.js";
import { loadLocale } from "/js/core/i18n.js";

const originalFetch = window.fetch;
const requests = [];
const check = (condition, message) => { if (!condition) throw new Error(message); };
const idle = async (form) => {
  for (let attempt = 0; form.getAttribute("aria-busy") === "true" && attempt < 100; attempt++) {
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  check(form.getAttribute("aria-busy") === "false", "Preview is still busy");
};
window.fetch = (url, options) => {
  if (!String(url).endsWith("/backfill/preview")) return originalFetch(url, options);
  requests.push(JSON.parse(options.body));
  const term = {
    valid_from: "2026-06-01", coverage_from: "2026-06-01",
    monthly_amount: 300, currency: "EUR", billing_cycle: "monthly",
    due_day: 1, proration_strategy: "actual_days",
  };
  return Promise.resolve(Response.json({
    cycles: [{
      period: { period_start: "2026-06-01", coverage_from: "2026-06-01", coverage_to: "2026-07-01" },
      issued_charge_uuid: "issued", currency: "EUR", amount_due: 300,
      payers: [{ payer_uuid: "payer-1", amount_due: 300, balance_before: 300, balance_after: 300 }],
    }],
    terms: [term], coverage_updates: [term], fingerprint: "a".repeat(64),
    totals: [{
      currency: "EUR", charges: 300, verified_paid: 300, outstanding: 0, pending_payment: 0,
      existing_settled: 0, proposed_settlement: 0, credit: 0, unassigned: 0, new_cash_received: 0,
    }],
  }));
};
let result = "passed";
try {
  await loadLocale("el", { basePath: "/locales" });
  const host = document.querySelector("main");
  const controller = createLeaseBackfillDialog({ hostContainer: host });
  const lease = { public_uuid: "lease-1", start_date: "2026-06-01" };
  const dialog = host.querySelector("dialog");
  const form = dialog.querySelector("form");
  const end = dialog.querySelector("#rent-backfill-through");
  controller.open(lease, "2026-07-01");
  await idle(form);
  dialog.querySelectorAll('input[type="date"]').forEach((input) => decorateLocaleDateInput(input));
  const wrapper = end.parentElement;
  dialog.close();
  controller.open(lease, "2026-06-30");
  await idle(form);
  check(end.parentElement === wrapper && wrapper.isConnected, "Reopening detached the visible date controls");
  check(wrapper.querySelector(".locale-date-display").value.includes("30"), "Reopened date did not update");

  const display = wrapper.querySelector(".locale-date-display");
  display.value = "20/06/2026";
  display.dispatchEvent(new Event("input", { bubbles: true }));
  const preview = form.querySelector('button[type="submit"]');
  check(form.querySelector(".backfill-filters").contains(preview), "Preview is separated from its filters");
  if (innerWidth >= 768) {
    const center = (element) => {
      const { top, height } = element.getBoundingClientRect();
      return top + height / 2;
    };
    const select = form.querySelector("#rent-backfill-settlement");
    check(Math.abs(center(preview) - center(select)) < 2, "Preview is not centered on the controls");
    check(Math.abs(center(preview) - center(display)) < 2, "Preview is not centered on the date controls");
  }
  preview.click();
  await idle(form);
  check(requests.length === 3 && requests.at(-1).window_end === "2026-06-21", "Edited date did not refresh issued cycles");
  check(form.querySelector('[role="status"]').textContent.includes("20/06/2026"), "Preview did not show the updated range");
  check(!form.querySelector(".dialog-footer .btn-primary").disabled, "Issued cycles blocked confirmation");
  check(form.querySelector(".backfill-facts dt")?.nextElementSibling?.tagName === "DD", "Summary lacks labeled values");
  form.querySelector(".backfill-section details").open = true;
  form.querySelector(".backfill-cycle").open = true;
  for (const id of [
    "through", "settlement_limit", "coverage", "confirm", "preview", "select-2026-06-01",
    "EUR-proposed_settlement", "EUR-outstanding", "EUR-pending_payment", "EUR-existing_settled",
    "EUR-credit", "EUR-unassigned", "EUR-new_cash_received",
  ]) {
    const target = `rent-backfill-${id}-help`;
    form.querySelector(`button[popovertarget="${target}"]`).click();
    const popover = document.getElementById(target);
    check(popover.matches(":popover-open"), `Help for ${id} did not open`);
    check(popover.querySelector("p").textContent.length > 30, `Explanation for ${id} is missing`);
    popover.querySelector('button[popovertargetaction="hide"]').click();
    check(!popover.matches(":popover-open"), `Help for ${id} did not close`);
  }
  check(form.querySelector(".backfill-filters").scrollWidth <= form.querySelector(".backfill-filters").clientWidth,
    "Filters overflow at mobile width");
} catch (error) {
  result = String(error);
}
await originalFetch("/result", { method: "POST", body: result });
</script>
"""
    _run_frontend_browser_page(tmp_path, page, width=width)


@pytest.mark.parametrize("width", [390, 1180])
def test_lease_settlement_compact_preview_in_browser(tmp_path: Path, width: int) -> None:
    page = """<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<link rel="stylesheet" href="/css/workspace.css">
<main></main>
<script type="module">
import { setLanguage, t } from "/js/core/i18n.js";
import { createLeaseSettlementDialog } from "/js/views/_lease_settlement_dialog.js";

const originalFetch = window.fetch;
const host = document.querySelector("main");
const check = (condition, message) => { if (!condition) throw new Error(message); };
const waitFor = async (condition, message) => {
  for (let attempt = 0; attempt < 100; attempt++) {
    if (condition()) return;
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  throw new Error(message);
};
let result = "passed";
try {
  await setLanguage("el", { fetchImpl: (path) => originalFetch(path.replace("/static/", "/")) });
  const payerSummaries = Array.from({ length: 10 }, (_, index) => ({
    payer_name: `Μισθωτής ${index + 1}`,
    payer_role: index === 0 ? "primary_tenant" : "roommate",
    currency: "EUR", open_rent_balance: "15.00", open_oil_balance: "0.00",
  }));
  window.fetch = () => Promise.resolve(Response.json({
    currency: "EUR", fingerprint: "review", principal_amount: "100", accrued_interest: "0",
    available_deposit: "100", refund_to_tenant: "75", additional_owed_by_tenant: "0",
    rent_balances: [], applied_items: [], lease_change: { corrections: [] },
    payer_summaries: payerSummaries, open_oil_expenses: [],
  }));
  const controller = createLeaseSettlementDialog({ hostContainer: host });
  controller.open({
    public_uuid: "lease-1", start_date: "2026-01-01", currency: "EUR",
    can_write: true, payers: [], apartment_name: "B2", tenant_name: "Μισθωτής",
  }, "2026-03-10");
  const action = host.querySelector(".dialog-footer .btn-primary");
  const period = host.querySelector("#lease-term-date").closest("details");
  check(period.matches(".card.lease-form-section") && !period.open, "Lease details do not match the edit form");
  check(host.querySelector("#lease-term-notes").closest("details.card"), "Notes are missing a lease form section");
  action.click();
  await waitFor(() => action.classList.contains("btn-danger"), "Preview did not render");
  check(host.querySelector(".settlement-result").innerText.includes(t("lease_settlement.refund")), "Refund is not visible");
  const table = host.querySelector("table");
  const details = table.closest("details");
  check(details.matches(".card.lease-form-section") && !details.open && table.getClientRects().length === 0,
    "Payer breakdown is missing a collapsed lease form section");
  details.querySelector("summary").click();
  check(table.rows.length === 11 && table.getClientRects().length > 0, "Payer breakdown did not open");
  check(table.textContent.includes(t("leases.payer_role_primary_tenant")) &&
    table.textContent.includes(t("leases.payer_role_roommate")) &&
    !/primary_tenant|roommate/.test(table.textContent), "Payer roles were not translated");
  const receiptAmount = host.querySelector("#settlement-receipt-amount");
  receiptAmount.value = "20";
  receiptAmount.dispatchEvent(new Event("input", { bubbles: true }));
  check(action.classList.contains("btn-danger"), "Receipt draft invalidated the settlement preview");
  host.querySelector("#lease-term-notes").dispatchEvent(new Event("input", { bubbles: true }));
  check(action.classList.contains("btn-primary"), "Input edit did not invalidate the settlement preview");
  controller.destroy();
} catch (error) {
  result = String(error);
}
await originalFetch("/result", { method: "POST", body: result });
</script>
"""
    _run_frontend_browser_page(tmp_path, page, width=width)


@pytest.mark.parametrize("width", [550, 1180])
def test_oil_settlement_preview_fits_dialog_in_browser(tmp_path: Path, width: int) -> None:
    page = """<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<link rel="stylesheet" href="/css/workspace.css">
<main></main>
<script type="module">
import { setLanguage } from "/js/core/i18n.js";
import { createOilSettlementDialog } from "/js/views/_oil_settlement_dialog.js";

const check = (condition, message) => { if (!condition) throw new Error(message); };
let result = "passed";
try {
  await setLanguage("el", { fetchImpl: (path) => fetch(path.replace("/static/", "/")) });
  const host = document.querySelector("main");
  const preview = {
    currency: "EUR", remaining_liters: "700", gross_amount: "93.42", net_amount: "93.42",
    effective_share_pct: "11.14", effective_unit_price: "1.198", tank_total_value: "838.60",
    layers: [{
      purchase_date: "2026-12-18", liters_used: "700", unit_price: "1.198", layer_tank_value: "838.60",
      share_pct: "11.14", share_source: "oil_purchase_allocation", tenant_liters: "77.98", tenant_amount: "93.42",
    }],
    payers: [{ payer_name: "Γιώργος Παπαδόπουλος", split_pct: "100", gross_amount: "93.42", net_amount: "93.42" }],
  };
  for (const settlementType of ["move_in", "move_out"]) {
    const controller = createOilSettlementDialog({ hostContainer: host });
    await controller.open({ settlementType, settlement: preview, initialManualOverride: true });
    const dialog = host.querySelector("#oil-settlement-modal");
    const wrappers = [...dialog.querySelectorAll(".data-table-wrap")];
    check(wrappers.length === 2, "Both preview tables should be present");
    check(dialog.scrollWidth <= dialog.clientWidth + 1, "The dialog scrolls horizontally");
    if (innerWidth > 1000) {
      check(dialog.clientWidth > 900, "The desktop dialog is too narrow");
      check(wrappers.every((table) => table.scrollWidth <= table.clientWidth + 1),
        "The desktop preview clips a table");
    }
    controller.destroy();
  }
} catch (error) {
  result = String(error);
}
await fetch("/result", { method: "POST", body: result });
</script>
"""
    _run_frontend_browser_page(tmp_path, page, width=width)


def test_lease_filing_preview_and_reminder_completion_in_browser(tmp_path: Path) -> None:
    page = """<!doctype html>
<meta charset="utf-8">
<main></main>
<script type="module">
import { createLeaseFilingReview, leaseEditChoices, leaseFilingHistory } from "/js/views/_lease_filing.js";

const originalFetch = window.fetch;
const host = document.querySelector("main");
const calls = [];
const check = (condition, message) => { if (!condition) throw new Error(message); };
const waitFor = async (condition, message) => {
  for (let attempt = 0; attempt < 100; attempt++) {
    if (condition()) return;
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  throw new Error(message);
};
const today = "2026-03-10";
const lease = { public_uuid: "lease-1", start_date: "2026-01-01", end_date: null, can_write: true };
const filing = {
  intent: "amendment", before: { monthly_rent: "300" }, after: { monthly_rent: "330" },
  action: "amendment_filing", authority: "myAADE",
};
const row = { ...filing, uuid: "change-1", effective_from: today, status: "pending" };
window.fetch = (url, options) => {
  const body = options.body ? JSON.parse(options.body) : null;
  calls.push(body);
  if (String(url).endsWith("/filing-history")) return Promise.resolve(Response.json([row]));
  if (String(url).endsWith("/change-1")) {
    return Promise.resolve(Response.json({ ...row, status: "completed", completed_on: body.completed_on }));
  }
  if (body.dry_run) return Promise.resolve(Response.json({ filing, charge_uuids: [], corrections: [] }));
  return Promise.resolve(Response.json(lease));
};
let result = "passed";
try {
  check(!leaseEditChoices(lease, { end_date: null, notes: "note" }, false).length, "Notes should save directly");
  const choices = leaseEditChoices(lease, { end_date: "2027-01-01" }, false);
  check(choices.join() === "correction,amendment,termination", "Blank end date should offer three interpretations");
  let saved = false;
  const review = createLeaseFilingReview(host);
  const payload = { monthly_rent: "330", end_date: null };
  review.open({ lease, payload, today, saved: () => { saved = true; } }, leaseEditChoices(lease, payload, false));
  const intent = host.querySelector("#lease-filing-intent");
  intent.value = "amendment";
  intent.dispatchEvent(new Event("change"));
  const reminder = host.querySelector("#lease-filing-reminder");
  await waitFor(() => !reminder.parentElement.hidden, "Amendment preview did not offer a reminder");
  reminder.checked = true;
  host.querySelector('button[type="submit"]').click();
  await waitFor(() => saved, "Confirmed amendment was not saved");
  check(calls.at(-1).filing_reminder && calls.at(-1).confirmed_preview.filing.action === "amendment_filing",
    "Save did not carry the displayed advice and reminder");
  const history = leaseFilingHistory({ lease, today, selected: row.uuid, signal: new AbortController().signal });
  host.append(history);
  await waitFor(() => history.querySelector("#filing-complete-change-1"), "Linked history did not open");
  check(history.querySelector("#filing-date-change-1").value === today, "Completion date should default to today");
  history.querySelector("#filing-complete-change-1").click();
  await waitFor(() => !history.querySelector("#filing-complete-change-1"), "Completed reminder stayed open");
  check(calls.at(-1).completed_on === today, "Completion date was not submitted");
  review.destroy();
} catch (error) {
  result = String(error);
}
await originalFetch("/result", { method: "POST", body: result });
</script>
"""
    _run_frontend_browser_page(tmp_path, page)


def test_lease_tenant_fields_in_mobile_browser(tmp_path: Path) -> None:
    page = """<!doctype html>
<meta charset="utf-8">
<main></main>
<script type="module">
import { createLeaseTenantFields } from "/js/views/_lease_tenant_fields.js";
import { createLeaseFormDialog } from "/js/views/_lease_modals.js";
const host = document.querySelector("main");
const assert = (ok, message) => { if (!ok) throw new Error(message); };
try {
  const draft = createLeaseTenantFields({ propertyToday: "2026-12-29", countryCode: "GR" });
  host.replaceChildren(draft.element);
  const input = (id, value) => {
    const field = document.getElementById(id);
    field.value = value;
    field.dispatchEvent(new Event("input", { bubbles: true }));
  };
  assert(document.querySelector("#lease-tenant-0-share").readOnly, "one tenant's share should be readonly");
  assert(draft.payload().tenants[0].percentage === "100", "one tenant gets 100%");
  input("lease-tenant-0-name", "First Tenant");
  const buttons = () => [...host.querySelectorAll("button")];
  buttons().find((button) => button.textContent.includes("tenant_add") || button.textContent.includes("συνμισθωτή")).click();
  input("lease-tenant-1-name", "Second Tenant");
  assert(draft.validationIssue().field.id === "lease-tenant-1-share", "identify the incomplete share");
  buttons().find((button) => button.textContent.includes("equal_shares") || button.textContent.includes("Ίσα μερίδια")).click();
  assert(!draft.validationIssue() && draft.payload().tenants.every((tenant) => tenant.percentage === "50"), "equal split");
  input("lease-tenant-0-share", "62.5");
  input("lease-tenant-1-share", "37.5");
  assert(!draft.validationIssue() && draft.payload().tenants.map((tenant) => tenant.percentage).join() === "62.5,37.5",
    "save the contractual percentages");
  const lease = {
    start_date: "2026-01-01", payers: [
      { public_uuid: "1", payer_name: "First Tenant", payer_role: "primary_tenant",
        charge_category: "rent", is_active: true, split_value: "50", has_linked_records: true },
      { public_uuid: "2", payer_name: "Second Tenant", payer_role: "roommate",
        charge_category: "rent", is_active: true, split_value: "50" },
    ],
  };
  const edit = createLeaseTenantFields({ lease, propertyToday: "2026-12-29", countryCode: "GR" });
  host.replaceChildren(edit.element);
  const tenantCards = [...host.querySelectorAll("details.card")];
  assert(tenantCards.length === 2 && tenantCards.every((card) => !card.open), "saved tenants start collapsed");
  tenantCards[1].querySelector("summary").click();
  assert(tenantCards[1].open, "the tenant summary opens its editing controls");
  assert(buttons()[0].disabled && !buttons()[1].disabled, "linked tenant must be protected");
  buttons()[1].click();
  assert(edit.payload().tenants[0].percentage === "100", "remaining tenant should receive 100%");
  const issued = createLeaseTenantFields({
    lease: { ...lease, issued_rent_coverage_to: "2027-01-01" }, propertyToday: "2026-12-29",
  });
  host.replaceChildren(issued.element);
  assert(document.querySelector("#lease-tenant-0-name").readOnly, "issued tenant identity must be protected");
  assert(document.querySelector("#lease-tenant-0-share").readOnly, "issued tenant share must be protected");
  assert(!host.querySelector("button"), "editing issued rent offers no tenant replacement");
  input("lease-tenant-0-email", "corrected@example.com");
  assert(!issued.validationIssue(), "contact correction is allowed");
  assert(issued.payload().tenants[0].contact_email === "corrected@example.com", "send corrected contact");
  assert(!("tenant_change_from" in issued.payload()), "editing does not schedule a new composition");
  const formLease = {
    ...lease, apartment_name: "A1", monthly_rent: 300, end_date: "2026-12-31",
    active_term: { valid_from: lease.start_date, billing_cycle: "monthly", due_day: 1 },
  };
  const form = createLeaseFormDialog({ hostContainer: host });
  form.open({ lease: formLease, apartments: [], propertyToday: "2026-12-29" });
  const details = host.querySelector("#lease-monthly-rent").closest("details");
  for (const id of ["lease-start-date", "lease-currency", "lease-billing-cycle", "lease-proration", "lease-due-day"]) {
    assert(details.querySelector(`#${id}`), `Missing ${id} from the main lease fields`);
  }
  assert(!host.querySelector("#lease-clause-code, #lease-rent-terms, #lease-effective-from"),
    "Editing has no separate terms or future change fields");
  form.destroy();
  await fetch("/result", { method: "POST", body: "passed" });
} catch (error) {
  await fetch("/result", { method: "POST", body: error.stack || String(error) });
}
</script>
"""
    _run_frontend_browser_page(tmp_path, page)


def test_currency_inputs_and_sticky_topbar_in_mobile_browser(tmp_path: Path) -> None:
    page = f"""<!doctype html>
<html lang="el"><meta charset="utf-8">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<link rel="stylesheet" href="/css/workspace.css">
<body>
  <header id="test-topbar" class="topbar">
    <div id="test-controls" class="topbar-controls" style="min-block-size: 8rem"></div>
  </header>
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
    import {{ syncMobileTopbarSummary }} from "/js/_shell_mobile_nav.js";
    import {{ createApartmentCrudDialog }} from "/js/views/_unit_crud_modals.js";
    import {{ createPaymentProfilesDialog }} from "/js/views/_payment_profiles.js";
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
      syncMobileTopbarSummary({{ topbarControls: byId("test-controls") }});
      const topbar = byId("test-topbar");
      const toggle = byId("topbar-mobile-toggle");
      const height = () => Math.ceil(topbar.getBoundingClientRect().height);
      const layoutHeight = () => document.documentElement.style.getPropertyValue("--topbar-height");
      const compactHeight = height();
      for (let cycle = 0; cycle < 2; cycle++) {{
        toggle.click();
        check(height() > compactHeight, true, "expanded sticky bar");
        check(layoutHeight(), height() + "px", "expanded sticky offset");
        toggle.click();
        check(height(), compactHeight, "collapsed sticky bar returns to initial height");
        check(layoutHeight(), compactHeight + "px", "collapsed sticky offset");
      }}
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
      const apartmentHost = document.createElement("div");
      document.body.append(apartmentHost);
      const apartmentForm = createApartmentCrudDialog({{ hostContainer: apartmentHost }});
      const apartment = {{
        apartment_uuid: "apt", apartment_name: "A1", occupant_count: 2,
        property_identifiers: {{ kaek: "123456789012", atak: "12345678901", property_number: "A1" }},
      }};
      for (const canEditOwnershipFields of [false, true]) {{
        apartmentForm.openEdit({{
          buildingUuid: "building", apartment, canEditBuildingFields: false,
          canViewOwnershipFields: true, canEditOwnershipFields,
        }});
        for (const field of ["kaek", "atak", "occupants", "prop-num"]) {{
          const input = byId("apt-crud-" + field);
          check(Boolean(input), true, "ownership field visible: " + field);
          check(input.disabled, !canEditOwnershipFields, "ownership field writable: " + field);
        }}
        check(byId("apt-crud-kaek").value, apartment.property_identifiers.kaek, "existing KAEK");
        apartmentHost.querySelector("dialog").close();
      }}
      apartmentForm.destroy();
      const nativeFetch = window.fetch;
      const english = await nativeFetch("/locales/en.json").then((response) => response.json());
      registerLocaleDictionary("en", english);
      const profileTarget = {{
        target_uuid: "test-owner", currency: "EUR", can_edit: true,
        iban_masked: "GR••0695", beneficiary_name: "Test Owner", profiles: [{{
          method: "bank_transfer", currency: "EUR", covers_all: false,
          beneficiary_name: "Test Owner", approved_at: "2026-12-01T10:00:00Z",
        }}],
      }};
      let submitted;
      window.fetch = (url, options) => {{
        if (!String(url).includes("/payment-profiles/test-owner")) return nativeFetch(url, options);
        if (options?.method === "PUT") {{
          submitted = JSON.parse(options.body);
          profileTarget.profiles = [{{
            method: "bank_transfer", currency: submitted.currency, covers_all: true,
            beneficiary_name: "Test Owner", approved_at: "2026-12-01T10:00:00Z",
          }}];
        }}
        return Promise.resolve(new Response(JSON.stringify(profileTarget), {{ headers: {{ "Content-Type": "application/json" }} }}));
      }};
      const profileForm = createPaymentProfilesDialog({{ hostContainer: apartmentHost }});
      await profileForm.open("test-owner");
      const profileDialog = byId("payment-profiles");
      check(byId("payment-profile-domain"), null, "profile has no category selector");
      const coverageHint = () => [...profileDialog.querySelectorAll("p")]
        .find((paragraph) => paragraph.textContent === english.payment_profiles.partial_coverage);
      check(coverageHint()?.hidden, false, "show partial coverage before reapproval");
      byId("payment-profile-iban").value = "test@example.com";
      check(byId("payment-profile-iban").checkValidity(), false, "reject email autofill in IBAN");
      byId("payment-profile-iban").value = "GR1601101250000000012300695";
      byId("payment-profile-current_password").value = "fixture";
      profileDialog.querySelector('fieldset input[type="checkbox"]').checked = true;
      profileDialog.querySelector("form").requestSubmit();
      for (let frame = 0; frame < 120 && !coverageHint()?.hidden; frame++) {{
        await new Promise((resolve) => requestAnimationFrame(resolve));
      }}
      check(Object.keys(submitted || {{}}).sort().join(","), "approval,currency,current_password", "one approval request");
      check(profileDialog.querySelector("ul[aria-live] li").textContent.includes("Test Owner"), true, "approval shown immediately");
      check(coverageHint()?.hidden, true, "hide partial coverage after reapproval");
      profileForm.close();
      await profileForm.open("test-owner");
      check(profileDialog.querySelectorAll("ul[aria-live] li").length, 1, "one method after reopening");
      profileForm.destroy();
      window.fetch = nativeFetch;
      await report("passed");
    }} catch (error) {{
      await report(error.message);
    }}
  </script>
</body></html>"""
    _run_frontend_browser_page(tmp_path, page)


def test_common_charges_apartment_totals_and_notices_in_browser(tmp_path: Path) -> None:
    page = """<!doctype html>
<html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<link rel="stylesheet" href="/css/workspace.css">
<main></main>
<script>
  const reportFetch = window.fetch.bind(window);
  const report = (result) => reportFetch("/result", { method: "POST", body: String(result) });
  window.addEventListener("error", (event) => report(event.message || event.target.src), true);
  window.addEventListener("unhandledrejection", (event) => report(event.reason));
</script>
<script type="module">
  import { loadLocale } from "/js/core/i18n.js";
  import { buildApartmentsTable, buildSummaryCards } from "/js/views/_common_charges_renderers.js";
  const check = (condition, message) => { if (!condition) throw new Error(message); };
  const host = document.querySelector("main");
  await loadLocale("en", { basePath: "/locales" });
  const query = (selector) => host.querySelector(selector);
  const row = { apartment_uuid: "unit", apartment_name: "A1", total_charge: 80 };
  const draft = { apartments: [row], total_amount: 80, base_currency: "EUR" };
  host.replaceChildren(buildSummaryCards(draft, "en"), buildApartmentsTable(draft, "en", {}));
  check(query(".summary-metric dd").textContent === "€80.00", "one apartment total");
  check(host.querySelectorAll("tbody tr").length === 1, "one apartment row");
  check(getComputedStyle(query("tbody tr")).display === "block", "mobile apartment card");
  const vm = {
    apartments: [{ ...row, occupancy_code: "Κ", balance: 50, previous_balance: 11 }],
    assessments: [
      { apartment_uuid: "unit", payer_name: "Alice", payer_responsibility: "owner", amount_due: 30,
        balance: 0, status: "paid", notice_pdf_url: "/owner?year=2026" },
      { apartment_uuid: "unit", payer_name: "Bob", payer_responsibility: "tenant", amount_due: 50,
        balance: 50, status: "unpaid", notice_pdf_url: "/tenant?year=2026" },
    ],
  };
  host.replaceChildren(buildApartmentsTable(vm, "en", {}));
  const [unit, owner, tenant] = host.querySelectorAll("tbody tr");
  check(unit.textContent.includes("Closed") && unit.textContent.includes("€11.00"), "apartment balance and occupancy");
  check(owner.cells[0].textContent.includes("Alice") && owner.cells[0].textContent.includes("A1")
    && owner.cells[1].textContent === "€30.00" && owner.cells[2].textContent === "€0.00"
    && owner.querySelector("a").pathname === "/owner", "owner notice, amount and balance");
  check(tenant.cells[0].textContent.includes("Bob") && tenant.cells[2].textContent === "€50.00"
    && tenant.querySelector("a").pathname === "/tenant" && !tenant.textContent.includes("€11.00"), "tenant amount and notice");
  await report("passed");
</script>"""
    _run_frontend_browser_page(tmp_path, page)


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
    assert "unit_crud.allocation_profiles_notice" not in el_flat
    assert "unit_crud.allocation_profiles_notice" not in en_flat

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
        # A local createElementNS namespace is an identifier, not an external asset.
        network_checked = content.replace('"http://www.w3.org/2000/svg"', '""')
        for forbidden in forbidden_tokens:
            assert forbidden not in network_checked, f"Forbidden token {forbidden!r} in {js_file.name}"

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
        "_unit_collections.js",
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
        assert len(lines) <= 500, f"View module {name} exceeds the 500-line limit ({len(lines)} lines)"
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

    for token in ("fetchUnitCard", "dialog-wide", "unpaid_period_assessments", "specific_bills"):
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


def test_advance_draft_selects_future_expense_saves_and_dismisses_in_browser(tmp_path: Path) -> None:
    _run_frontend_browser_page(tmp_path, """<!doctype html>
<meta charset="utf-8">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<link rel="stylesheet" href="/css/workspace.css">
<body><div id="dialogs"></div>
<script type="module">
  const nativeFetch = window.fetch.bind(window);
  const report = (body) => nativeFetch("/result", { method: "POST", body });
  const check = (condition, message) => { if (!condition) throw Error(message); };
  try {
    const { setLanguage, t } = await import("/js/core/i18n.js");
    const { parseDecimalInput } = await import("/js/utils.js");
    const { bindGlobalNumericAndCurrencyEnhancements } = await import("/js/_shell_enhancements.js");
    const { openAdvanceDraftDialog } = await import("/js/views/_expenses_advances.js");
    await setLanguage("el", { fetchImpl: (path) => nativeFetch(path.replace("/static/", "/")) });
    bindGlobalNumericAndCurrencyEnhancements();
    const bill = {
      public_uuid: "repair", building_uuid: "building", title: "Επισκευή", base_currency: "EUR",
      currency_original: "EUR", amount_base: "142.75", entry_direction: "charge", silo: "building",
      status: "draft", collection_mode: "standalone", billing_year: 2027, billing_month: 2,
      bill_date: null, due_date: "2027-02-15", payer_responsibility: "owner", allocations: [],
      allocation_profile_uuid: "profile", allocation_profile_name: "Γενικά", allocation_method: "per_mill",
    };
    const manual = { ...bill, public_uuid: "manual", allocation_profile_uuid: null,
      allocation_profile_name: null, allocation_method: "manual", manual_amounts: { a: "60", b: "82.75" } };
    const items = [bill, manual, { ...bill, public_uuid: "dated", bill_date: "2027-02-03" },
      { ...bill, public_uuid: "reserved" }, { ...bill, public_uuid: "private", silo: "ownership" },
      { ...bill, public_uuid: "metered", allocation_method: "submeter" }];
    const host = document.querySelector("#dialogs");
    let query, saved = 0;
    const posts = [];
    window.fetch = async (input, init) => {
      const url = new URL(input, location.href);
      if (url.pathname === "/api/v2/expenses" && init.method === "GET") {
        query = url.searchParams;
        return Response.json({ building_uuid: "building", base_currency: "EUR", items });
      }
      if (url.pathname === "/api/v2/expenses/advances" && init.method === "POST") {
        posts.push(JSON.parse(init.body));
        return Response.json({ public_uuid: "advance", ...posts[0] }, { status: 201 });
      }
      return nativeFetch(input, init);
    };
    const open = async (item = null) => {
      await openAdvanceDraftDialog({
        dialogHost: host, buildingUuid: "building", onSaved: () => { saved += 1; },
        item, allAdvances: [{ public_uuid: "other", expense_bill_uuid: "reserved" },
          ...(item ? [item] : [])],
      });
      await new Promise(requestAnimationFrame);
      const dialog = host.querySelector("dialog[open]");
      check(dialog?.matches(":modal"), "Missing advance dialog");
      return dialog;
    };
    const first = await open();
    check(query.get("building_uuid") === "building" && query.get("scope") === "all" &&
      query.get("status") === "draft" && query.get("collection_mode") === "standalone", "Wrong query " + query);
    first.dispatchEvent(new MouseEvent("click", { bubbles: true, clientX: -2, clientY: -2 }));
    check(!first.open && !posts.length && !saved, "Backdrop click should close without saving");
    const dialog = await open();
    const field = (name) => dialog.querySelector('[data-field="' + name + '"]');
    const select = field("expense_bill_uuid");
    check(!field("purpose_type") && select?.required && !dialog.querySelector("form").checkValidity(),
      "A future expense must be selected");
    check([...select.options].map((o) => o.value).join(",") === ",repair,manual", "Incorrect target list");
    select.value = bill.public_uuid;
    select.dispatchEvent(new Event("change", { bubbles: true }));
    check(field("title").value === bill.title && field("due_date").value === bill.due_date &&
      Number(parseDecimalInput(field("total_requested").value)) === 142.75, "Expense defaults");
    check(dialog.textContent.includes(bill.allocation_profile_name) &&
      dialog.textContent.includes(t("payments.payer_type_owner")), "Missing allocation and payer");
    const footer = dialog.querySelector(".dialog-footer");
    check(getComputedStyle(footer).justifyContent === "flex-end", "Actions should align right");
    field("total_requested").value = "87,25";
    footer.querySelector('button[type="submit"]').click();
    for (let i = 0; i < 80 && !saved; ++i) await new Promise((resolve) => setTimeout(resolve, 25));
    const [payload] = posts;
    check(posts.length === 1 && saved === 1 && !dialog.open, "Save did not complete " + dialog.textContent);
    check(payload.building_uuid === "building" && payload.expense_bill_uuid === bill.public_uuid &&
      payload.title === bill.title && payload.due_date === bill.due_date && Number(payload.total_requested) === 87.25 &&
      !("purpose_type" in payload) && !("payer_responsibility" in payload) && !("allocation_profile_uuid" in payload),
      "Incorrect advance payload " + JSON.stringify(payload));
    const edit = await open({
      public_uuid: "draft-advance", title: "Existing advance", total_requested: "1200.00",
      expense_bill_uuid: manual.public_uuid,
    });
    check(edit.querySelector('[data-field="expense_bill_uuid"]').value === manual.public_uuid
      && !edit.querySelector('button[type="submit"]').disabled, "Linked manual expense missing during edit");
    await report("passed");
  } catch (error) {
    await report(String(error) + String(error.stack));
  }
</script>
""", width=540)


def test_expense_target_date_currency_and_allocation_dialog(tmp_path: Path) -> None:
    _run_frontend_browser_page(tmp_path, """<!doctype html>
<meta charset="utf-8">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<link rel="stylesheet" href="/css/workspace.css">
<body><div id="dialogs"></div>
<script type="module">
  try {
    const { registerLocaleDictionary, getLanguage, t } = await import("/js/core/i18n.js");
    const { bindGlobalNumericAndCurrencyEnhancements } = await import("/js/_shell_enhancements.js");
    const { openExpenseFormDialog } = await import("/js/views/_expenses_modals.js");
    const { buildExpensesTable } = await import("/js/views/_expenses_renderers.js");
    const { formatCurrency } = await import("/js/utils.js");
    const lang = getLanguage();
    registerLocaleDictionary(lang, await (await fetch("/locales/" + lang + ".json")).json());
    bindGlobalNumericAndCurrencyEnhancements();
    const host = document.querySelector("#dialogs");
    const check = (v, msg) => { if (!v) throw Error(msg); };
    const change = (field, value) => { field.value = value; field.dispatchEvent(new Event("change")); };
    const options = {
      dialogHost: host, buildingUuid: "b", year: 2026, month: 9, currency: "GBP", canWriteBuilding: true,
      allocationProfiles: [{ public_uuid: "p", name: "Heat", allocation_method: "equal", default_collection_mode: "common_charges" }],
      apartments: [{ public_uuid: "a", name: "A1" }, { public_uuid: "b-apt", name: "A2" }],
    };
    const originalFetch = window.fetch;
    let payload;
    window.fetch = async (url, init) => {
      if (!String(url).endsWith("/api/v2/expenses")) return originalFetch(url, init);
      payload = JSON.parse(init.body);
      return new Response(JSON.stringify({ public_uuid: "bill" }), { status: 201, headers: { "Content-Type": "application/json" } });
    };
    openExpenseFormDialog(options);
    await new Promise(requestAnimationFrame);
    const form = host.querySelector("form");
    check(form.querySelector(".currency-input-suffix")?.textContent === "£", "Missing building currency");
    check(form.querySelectorAll('input[type="checkbox"]').length === 1, "Only recurring should be a checkbox");
    const recurringCheck = form.querySelector('input[type="checkbox"]');
    const recurringHelp = form.querySelector('[popovertarget="expense-recurring-help"]');
    check(recurringHelp.querySelector("svg"), "Recurring help must have the standard info icon");
    recurringHelp.click();
    check(form.querySelector("#expense-recurring-help").matches(":popover-open"), "Recurring help must open");
    check(form.querySelector("#expense-recurring-help").textContent.includes(t("expenses.recurring_help_drafts"))
      && !recurringCheck.checked, "Help must explain drafts without toggling recurrence");
    form.querySelector('#expense-recurring-help [popovertargetaction="hide"]').click();
    check(!form.querySelector("#expense-recurring-help").matches(":popover-open"), "Recurring help must close");
    const { collection_mode: mode, apartment_uuid: apt, allocation_profile_uuid: profile, bill_date: date } = form.elements;
    check(mode.value === "common_charges" && apt.closest("label").hidden, "Monthly target");
    change(mode, "standalone");
    change(profile, "p");
    check(profile.required && mode.value === "standalone", "Profile must preserve the collection mode");
    change(apt, "a");
    check(!profile.required && profile.closest("label").hidden, "Apartment must replace the profile");
    change(date, "");
    check(form.textContent.includes(t("expenses.bill_date_hint")), "Missing scheduled expense hint");
    form.querySelector('input[maxlength="200"]').value = "Repair";
    form.querySelector("input[data-currency]").value = "25";
    check(form.checkValidity(), "Invalid fields " + [...form.querySelectorAll(":invalid")].map((e) => e.outerHTML).join(", "));
    let submitError;
    window.addEventListener("unhandledrejection", (event) => { submitError = String(event.reason); });
    form.requestSubmit();
    await new Promise((resolve) => setTimeout(resolve, 80));
    check(payload?.apartment_uuid === "a" && payload.allocation_profile_uuid === null && payload.collection_mode === "standalone"
      && payload.bill_date === null && payload.status === "draft" && payload.currency === "GBP" && payload.silo === "building"
      && Number(payload.amount_base) === 25
      && !("category" in payload), "Unexpected creation payload " + JSON.stringify(payload) + submitError);
    const allocations = Array.from({ length: 6 }, (_, index) => ({
      public_uuid: "line-" + index, apartment_name: "A" + index, amount_due: 1234.56, share_pct: 5,
      payer_name: index === 1 ? "LongApartmentPayerName".repeat(4) : "Payer",
      collection_mode: index === 2 ? "common_charges" : "standalone", balance_due: index === 0 ? 0 : 987.65,
    }));
    const item = { ...payload, public_uuid: "bill", base_currency: "GBP", can_write: true,
      origin_type: "oil_purchase", allocation_method: "equal", allocations };
    openExpenseFormDialog({ ...options, item });
    check(host.querySelector('[name="bill_date"]').value === "", "Draft date changed during edit");
    host.querySelector("dialog").close();
    const table = buildExpensesTable([item], lang, { dialogHost: host });
    document.body.append(table);
    check(table.textContent.includes(t("profiles.method_equal")), "Missing allocation method translation");
    check(!table.textContent.includes(t("expenses.action_edit_oil_settlement")), "Purchase has no settlement");
    check(!table.querySelector("tbody td:first-child button"), "Title contains the allocation action");
    table.querySelector(".expense-allocation-trigger").click();
    const dialog = host.querySelector("dialog[open]");
    check(dialog.matches(":modal") && dialog.querySelector(".dialog-title") && dialog.textContent.includes("Payer")
      && dialog.querySelectorAll("[data-dialog-close]").length === 2, "Incomplete modal");
    const bounds = dialog.getBoundingClientRect();
    check(Math.abs(bounds.left + bounds.width / 2 - innerWidth / 2) < 15, "Off-center dialog");
    const rows = dialog.querySelectorAll(".expense-allocation-row");
    check(rows.length === 6 && dialog.scrollHeight <= dialog.clientHeight + 1,
      `List that fits must open at full height (${dialog.scrollHeight}/${dialog.clientHeight}, viewport ${innerHeight})`);
    check(parseFloat(getComputedStyle(dialog).maxBlockSize) >= innerHeight - 33, "Dialog height is capped below the viewport");
    const apartmentName = rows[0].querySelector(".expense-allocation-apartment strong").getBoundingClientRect();
    const share = rows[0].querySelector(".expense-allocation-share").getBoundingClientRect();
    check(share.left >= apartmentName.right && Math.abs(share.top - apartmentName.top) < 8,
      "Share must sit beside the apartment name");
    check(dialog.scrollWidth <= dialog.clientWidth + 1, "Long payer name overflows dialog");
    check(rows[0].getBoundingClientRect().height <= 64, "Allocation row takes more than two compact lines");
    check(rows[0].textContent.includes(t("reports.kpi_balance")) && rows[0].textContent.includes(formatCurrency(0, "GBP", lang)),
      "Zero standalone balance must remain visible");
    check(!rows[2].textContent.includes(t("reports.kpi_balance")), "Monthly lines have no standalone balance");
    dialog.querySelector(".dialog-footer button").click();
    check(!dialog.open, "Footer must close dialog");
    openExpenseFormDialog(options);
    const manualForm = host.querySelector("dialog[open] form");
    change(manualForm.elements.collection_mode, "standalone");
    change(manualForm.elements.apartment_uuid, "manual");
    const manualRows = manualForm.querySelectorAll("[data-manual-allocation]");
    check(manualRows.length === 2 && manualForm.elements.allocation_profile_uuid.closest("label").hidden,
      "Manual mode must show two amounts and hide the profile");
    manualRows[0].querySelector("select").value = "a";
    manualRows[1].querySelector("select").value = "b-apt";
    manualRows[0].querySelector("input").value = "60";
    manualRows[1].querySelector("input").value = "90";
    manualForm.querySelector('input[maxlength="200"]').value = "Shared repair";
    manualForm.querySelector("input[data-currency]").value = "150";
    manualForm.requestSubmit();
    await new Promise((resolve) => setTimeout(resolve, 80));
    check(payload?.manual_amounts?.a === "60" && payload.manual_amounts["b-apt"] === "90"
      && payload.apartment_uuid === null && payload.allocation_profile_uuid === null,
      "Manual amounts missing from create payload " + JSON.stringify(payload));
    await fetch("/result", { method: "POST", body: "passed" });
  } catch (error) {
    await fetch("/result", { method: "POST", body: String(error) + String(error.stack) });
  }
</script>
""", width=390)


def test_tenant_expense_offset_styles_inputs_and_tracks_charge_currency(tmp_path: Path) -> None:
    _run_frontend_browser_page(tmp_path, """<!doctype html>
<meta charset="utf-8">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<body>
<script type="module">
  try {
    const { bindGlobalNumericAndCurrencyEnhancements } = await import("/js/_shell_enhancements.js");
    const { openTenantExpenseOffset } = await import("/js/views/_unit_expense_offset.js");
    bindGlobalNumericAndCurrencyEnhancements();
    openTenantExpenseOffset({
      host: document.body,
      card: {
        apartment_uuid: "unit", reference_date: "2026-02-20",
        rent_summary: { lease_uuid: "lease", start_date: "2026-01-01" },
        quick_rent_targets: ["EUR", "GBP"].map((currency) => ({
          lease_uuid: "lease", payer_name: "Payer", period_start: "2026-02-01",
          balance_due: "300.00", currency,
        })),
      },
    });
    await new Promise(requestAnimationFrame);
    const dialog = document.querySelector("dialog[open]");
    const title = dialog.querySelector('input[maxlength="200"]');
    const amount = dialog.querySelector("input[data-currency]");
    const suffix = dialog.querySelector(".currency-input-suffix");
    if (![title, amount].every((field) => field.matches('input[type="text"]')
      && parseFloat(getComputedStyle(field).minBlockSize) > 0)) throw Error("Offset fields must use styled text inputs");
    if (suffix?.textContent !== "€") throw Error("Expected the first charge currency symbol");
    const target = dialog.querySelector("select");
    target.value = "1";
    target.dispatchEvent(new Event("change"));
    if (amount.dataset.currency !== "GBP" || suffix.textContent !== "£") {
      throw Error("The symbol must follow the selected charge");
    }
    await fetch("/result", { method: "POST", body: "passed" });
  } catch (error) {
    await fetch("/result", { method: "POST", body: String(error.stack || error) });
  }
</script>
""")


def test_units_collection_actions_and_drawer_tabs_follow_collection_capabilities(tmp_path: Path) -> None:
    _run_frontend_browser_page(tmp_path, """<!doctype html>
<meta charset="utf-8">
<body>
<script type="module">
  const nativeFetch = window.fetch.bind(window);
  try {
    const { mount } = await import("/js/views/units.js");
    const { t } = await import("/js/core/i18n.js");
    const unit = { apartment_uuid: "unit", apartment_name: "Unit A" };
    const period = { year: 2026, month: 2 };
    const features = (common, rent) => ({
      can_collect_common_charges: common, can_collect_rent: rent, can_view_rent: rent,
    });
    const labels = {
      common: t("actions.record_common_collection"), rent: t("actions.record_rent_collection"),
    };
    const nativeRole = (role) => ({
      getState: () => ({ buildingUuid: "building", activeRole: role }),
      getPeriod: () => period,
      on: () => () => {},
    });
    let vm, card;
    window.fetch = (input, options) => {
      const { pathname } = new URL(input, location.href);
      if (pathname === "/api/v2/ui/units") return Promise.resolve(Response.json(vm));
      if (pathname === "/api/v2/ui/units/unit") return Promise.resolve(Response.json(card));
      return nativeFetch(input, options);
    };
    const buttons = (container) => [...container.querySelectorAll("button")].map((button) => button.textContent);
    for (const [role, common, rent] of [
      ["building_admin", true, false], ["unit_owner", false, true], ["org_admin", true, true],
    ]) {
      const permissions = features(common, rent);
      vm = { ...period, ...permissions, active_role: role, building_name: "Building", building_uuid: "building",
        apartment_count: 1, occupied_apartment_count: 1, density: "compact_grid", base_currency: "EUR",
        show_financials: true, items: [{ ...unit, category_breakdown: [
          { category: "common_charges", can_record_payment: common },
          { category: "rent", can_record_payment: rent },
        ] }] };
      card = { ...unit, ...period, ...permissions, effective_role: role, building_uuid: "building",
        building_name: "Building", reference_date: "2026-02-20", occupancy_kind: "occupied",
        show_financials: true, base_currency: "EUR", rent_summary: { lease_uuid: "lease",
          tenant_name: "Tenant", monthly_rent: "300.00", amount_due: "300.00", amount_paid: "0.00",
          balance_due: "300.00", can_record_payment: true },
        rent_cycles: [{ lease_uuid: "lease", charge_uuid: "charge", lease_payer_uuid: "payer",
          currency: "EUR", period_start: "2026-02-01", period_end: "2026-03-01",
          balance_due: "300.00", can_record_payment: true }],
        unpaid_period_assessments: [{ ...period, assessment_uuid: "assessment", balance_due: "25.00",
          can_record_payment: true }],
      };
      const root = document.createElement("main");
      document.body.append(root);
      const unmount = await mount({ root, store: nativeRole(role) });
      const header = root.querySelector(".page-header-actions");
      const row = root.querySelector("tbody td:last-child");
      if (!header || !row) throw Error("Units did not render for " + role);
      for (const section of [header, row]) {
        if (buttons(section).includes(labels.common) !== common || buttons(section).includes(labels.rent) !== rent) {
          throw Error("Incorrect collection actions for " + role);
        }
      }
      if (buttons(row)[0] !== t("actions.view_unit_short")) throw Error("The apartment card must be the first action");
      row.querySelector("button").click();
      const deadline = Date.now() + 5000;
      while (!root.querySelector("#unit-card-tab-occupancy") && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 25));
      }
      const drawer = root.querySelector("#unit-card-drawer[open]");
      if (!drawer?.querySelector("#unit-card-tab-occupancy")) throw Error("The unit drawer did not open for " + role);
      const rentTab = drawer.querySelector("#unit-card-tab-rent");
      const rentHeading = [...drawer.querySelectorAll("h3")].some((node) => node.textContent === t("unit_card.section_rent"));
      if (Boolean(rentTab) !== rent || rentHeading !== rent || buttons(drawer).includes(labels.rent) !== rent) {
        throw Error("Incorrect rent visibility for " + role);
      }
      drawer.querySelector("#unit-card-tab-debts").click();
      if (Boolean(drawer.querySelector('[data-drawer-focus="assessment"]')) !== common) {
        throw Error("Incorrect common-charge collection on the unpaid period for " + role);
      }
      if (rentTab) {
        drawer.querySelector("#unit-card-tab-rent").click();
        if (!drawer.querySelector('[data-drawer-focus="rent-charge-payer"]')) {
          throw Error("Missing rent collection on the unpaid period for " + role);
        }
      }
      unmount();
      root.remove();
    }
    await nativeFetch("/result", { method: "POST", body: "passed" });
  } catch (error) {
    await nativeFetch("/result", { method: "POST", body: String(error.stack || error) });
  }
</script>
""")
