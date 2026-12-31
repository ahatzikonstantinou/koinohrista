"""Browser coverage for the responsive dashboard and its existing workspace actions."""

from html import escape
from pathlib import Path

import pytest

from test_frontend_foundation import _run_frontend_browser_page


def dashboard_page(checks: str = "") -> str:
    """Mount the real dashboard against local assets and a representative API response."""
    return """<!doctype html>
<html lang="el">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/css/tokens.css">
<link rel="stylesheet" href="/css/base.css">
<link rel="stylesheet" href="/css/workspace.css">
<main class="workspace-main" id="view-root"></main>
<script type="module">
import { setLanguage, t, formatLocalizedMonth } from "/js/core/i18n.js";
import { createStore } from "/js/core/store.js";
import { viewIdToHash } from "/js/_shell_controls.js";
import { mount } from "/js/views/dashboard.js";

const root = document.querySelector("#view-root");
const buildingName = "Αγίου Δημητρίου 24";
const routes = ["#dashboard", "#units", "#common-charges", "#heating-oil", "#leases"];
const calls = [];
const navigation = [];
const prefillKey = "koinohrista.v2.pending_quick_payment_prefill";
const drawerKey = "koinohrista.v2.pending_unit_drawer";
const response = (data) => Response.json(data);
const makeStore = (enabledRoutes) => createStore({
  buildingUuid: "demo-building", year: 2026, month: 12,
  navigationItems: enabledRoutes.map((route) => ({ id: route.slice(1).replaceAll("-", "_"), route })),
});

const kpi = (id, value, count, tone, route, extra = {}) => ({
  id, value, count, tone, route, currency: "EUR", value_type: "currency",
  label_key: `dashboard.kpi.${id}`, ...extra,
});
const kpis = [
  kpi("monthly_common_charges", "2846.15", null, "neutral", "#common-charges"),
  kpi("unpaid_common_charges", "1284.70", 8, "danger", "#units", {
    secondary_value: "472.35", secondary_label_key: "dashboard.kpi.rent_earlier_outstanding",
  }),
  kpi("unpaid_specific_bills", "326.90", 4, "warning", "#expenses"),
  kpi("rent_cash_received", "7450.00", null, "success", null),
  kpi("rent_expected", "9820.00", null, "neutral", "#leases"),
  kpi("pending_review_payments", "124.50", 1, "warning", "#payments"),
];

const names = ["Μαρία Παπαδοπούλου", "Γιώργος Νικολαΐδης", "Ελένη Κωνσταντινίδου",
  "Σοφία Δημητρίου", "Δημήτρης Λάμπρου", "Αντώνης Γεωργίου", "Άννα Σταματίου"];
const pending = names.map((payer, index) => {
  const isBill = index % 2 === 1;
  const actionType = isBill ? "unpaid_specific_bill" : "overdue_assessment";
  return {
    id: `demo-action-${index}`, action_type: actionType, guide_id: `demo-pending-${index}`,
    title_key: `dashboard.pending.${actionType}`, title: isBill ? "Συντήρηση ανελκυστήρα" : null,
    entity_type: isBill ? "expense_bill" : "assessment", entity_uuid: `obligation-${index}`,
    severity: isBill ? "warning" : "danger", amount: index === 0 ? "87.26" : "124.50", currency: "EUR",
    apartment_uuid: `unit-${index}`, apartment_name: `${index + 1}Α`, payer_name: payer,
    billing_year: 2026, billing_month: 11, due_date: "2026-12-10", days_overdue: isBill ? 0 : 21,
    is_read_only: index === 1,
    action_label_key: index === 1 ? "actions.view_statement" : "actions.record_payment",
    route: "#units",
  };
});
Object.assign(pending[3], {
  action_type: "upcoming_reminder", title_key: "dashboard.pending.upcoming_reminder",
  title: "Έλεγχος πυρασφάλειας", apartment_uuid: null, apartment_name: null, payer_name: null,
  route: "#expenses", action_label_key: "actions.view_bill", due_date: "2027-01-08", days_overdue: 0,
});
Object.assign(pending[4], {
  action_type: "pending_review_payment", title_key: "dashboard.pending.pending_review_payment",
  route: "#payments", action_label_key: "actions.verify_payment", entity_type: "payment",
  apartment_uuid: null, apartment_name: null, days_overdue: 0,
});

function dashboardData(year, month) {
  return {
    building_name: buildingName, building_uuid: "demo-building", year, month,
    base_currency: "EUR", apartment_count: 16, occupied_apartment_count: 14,
    has_oil_tank: true, kpis,
    pending_actions: pending, pending_actions_count: pending.length + 2,
    oil_summary: {
      currency: "EUR", remaining_liters: "1380.75", estimated_value: "1725.94",
      effective_unit_price: "1.25", fill_pct: "62.45", capacity_liters: "2200",
      period_purchases_liters: "950.00", period_purchases_cost: "1187.50",
      route: "#heating-oil", guide_id: "dashboard-oil-summary",
    },
    lease_filing_reminders: [{
      change_uuid: "change-1", lease_uuid: "lease-1", apartment_name: "Γ2",
      effective_from: "2026-12-10", action: "amendment_filing", authority: "myAADE",
    }],
    lease_expiry_reminders: [{
      lease_uuid: "lease-2", apartment_name: "Α3", end_date: "2027-01-12", days_remaining: 12,
    }],
  };
}

const deferredMonths = new Map();
const nativeFetch = fetch.bind(window);
window.fetch = (input, options) => {
  const url = new URL(input, document.baseURI);
  if (url.pathname.startsWith("/static/")) {
    return nativeFetch(url.pathname.slice("/static".length), options);
  }
  if (url.pathname === "/api/v2/ui/dashboard") {
    const year = Number(url.searchParams.get("year"));
    const month = Number(url.searchParams.get("month"));
    calls.push({ year, month, signal: options.signal, building: url.searchParams.get("building_uuid") });
    const data = dashboardData(year, month);
    if (deferredMonths.has(month)) {
      return new Promise((resolve) => deferredMonths.set(month, () => resolve(response(data))));
    }
    return Promise.resolve(response(data));
  }
  return nativeFetch(input, options);
};

const store = makeStore(routes);
const navigate = (target) => navigation.push(viewIdToHash(target));
try {
  await setLanguage("el");
  const unmount = await mount({ root, store, navigate });
  """ + checks + """
} catch (error) {
  console.error(error);
  await nativeFetch("/result", { method: "POST", body: String(error) + (error.stack ? "\\n" + error.stack : "") });
}
</script>
"""


_BROWSER_CHECKS = """
  const check = (condition, message) => { if (!condition) throw new Error(message); };
  const guided = (id) => root.querySelector(`[data-guide-id="${id}"]`);
  const action = (index) => guided(`demo-pending-${index}`);
  const controls = 'a[href], button, input, select, textarea, [tabindex]:not([tabindex="-1"])';
  const control = (node) => node?.matches(controls) ? node : node?.querySelector(controls);
  const visible = (node) => node?.getClientRects().length > 0 && !node.closest("details:not([open])");
  const waitFor = async (predicate, message) => {
    for (let attempt = 0; attempt < 60; attempt += 1) {
      if (predicate()) return;
      await new Promise((resolve) => setTimeout(resolve, 20));
    }
    throw new Error(message);
  };
  const pass = () => nativeFetch("/result", { method: "POST", body: "passed" });
"""


@pytest.mark.parametrize("width", (390, 1280))
def test_dashboard_responsive_layout_and_actions(tmp_path: Path, width: int) -> None:
    page = dashboard_page(_BROWSER_CHECKS + f"const expectedWidth = {width};" + """
  check(Math.abs(innerWidth - expectedWidth) <= 2, `Unexpected browser width: ${innerWidth}`);
  await document.fonts.ready;
  const noOverflow = () => {
    for (const element of [document.documentElement, root, guided("dashboard-kpis"), guided("dashboard-pending-actions")]) {
      check(element.scrollWidth <= element.clientWidth + 1, `Horizontal overflow in ${element.dataset.guideId || element.id || "document"}`);
    }
  };
  const card = guided("kpi-monthly_common_charges");
  check(card.matches('a[href]') && card.tabIndex === 0, "Whole KPI card must be a keyboard-focusable link");
  check(!card.querySelector(controls), "The KPI link contains a nested interactive element");
  check(card.textContent.includes(t(kpis[0].label_key)), "KPI link has no readable label");
  card.focus({ preventScroll: true });
  check(document.activeElement === card, "KPI card could not receive focus");
  check(new URL(card.href).hash.startsWith("#common-charges"), "KPI link has the wrong destination");
  check(!control(guided("kpi-rent_cash_received")), "Static KPI is interactive");
  const aliasedKpi = control(guided("kpi-unpaid_specific_bills"));
  check(aliasedKpi?.matches('a[href]') && new URL(aliasedKpi.href).hash === "#common-charges?tab=expenses",
    "Expenses KPI has no destination in the enabled Common Charges workspace");
  const oil = guided("dashboard-oil-summary");
  const pendingSection = guided("dashboard-pending-actions");
  if (expectedWidth < 768) {
    const cards = kpis.slice(0, 4).map(({ id }) => guided(`kpi-${id}`).getBoundingClientRect());
    check(Math.abs(cards[0].top - cards[1].top) < 2 && cards[1].left >= cards[0].right - 1
      && Math.abs(cards[2].top - cards[3].top) < 2 && cards[2].top >= cards[0].bottom - 1,
      "Mobile KPIs are not in two columns");
    check(pendingSection.getBoundingClientRect().bottom <= oil.getBoundingClientRect().top + 1,
      "Oil precedes pending actions on mobile");
  }
  const meter = oil.querySelector('[role="meter"], meter, progress');
  check(meter && Math.abs(Number(meter.getAttribute("aria-valuenow") ?? meter.value) - 62.45) < 1,
    "Oil gauge does not expose its reported fill");

  const visibleKpis = () => kpis.filter(({ id }) => visible(guided(`kpi-${id}`))).length;
  const kpiToggle = guided("dashboard-kpis").querySelector("details > summary");
  check(kpiToggle && visibleKpis() === 4, "Extra KPIs push the pending section down by default");
  kpiToggle.click();
  check(visibleKpis() === kpis.length, "Expansion did not reveal the remaining KPIs");
  noOverflow();
  kpiToggle.click();
  check(visibleKpis() === 4, "Collapsing the extra KPIs hid a primary metric");

  const showing = () => pending.map((_, index) => index).filter((index) => visible(action(index))).join(",");
  const toggle = pendingSection.querySelector("details > summary");
  check(toggle && showing() === "0,1,2,3,4", "Collapsed list should contain just the first five actions");
  noOverflow();
  toggle.click();
  check(showing() === "0,1,2,3,4,5,6", "Expansion must reveal all remaining actions");
  noOverflow();
  toggle.click();
  check(showing() === "0,1,2,3,4", "Collapsing the list hid a priority action");

  const checkPayment = (index, type) => {
    const priorNavigations = navigation.length;
    control(action(index)).click();
    const actual = JSON.parse(sessionStorage.getItem(prefillKey));
    const item = pending[index];
    check(navigation.length === priorNavigations + 1 && navigation.at(-1) === "#units", "Payment did not open Units");
    check(actual?.apartment_uuid === item.apartment_uuid && actual?.amount === item.amount
      && actual?.target_type === type && actual?.target_uuid === item.entity_uuid
      && actual?.year === item.billing_year && actual?.month === item.billing_month,
      "Payment did not pass the exact liability and billing period");
    sessionStorage.removeItem(prefillKey);
  };
  checkPayment(0, "common_charge_assessment");
  toggle.click();
  checkPayment(5, "specific_bill");

  const priorNavigations = navigation.length;
  control(action(1)).click();
  const drawer = JSON.parse(sessionStorage.getItem(drawerKey));
  check(navigation.length === priorNavigations + 1 && navigation.at(-1) === "#units", "Read-only action did not open Units");
  check(drawer?.apartment_uuid === pending[1].apartment_uuid, "Read permission did not open the correct unit");
  check(sessionStorage.getItem(prefillKey) === null, "A read-only item prepared a payment");
  sessionStorage.removeItem(drawerKey);
  control(action(3))?.click();
  check(navigation.at(-1) === "#common-charges?tab=expenses", "Expense reminder did not open Expenses");
  control(action(4))?.click();
  check(navigation.at(-1) === "#common-charges?tab=collections", "Pending payment did not open Collections");
  const reminders = [...root.querySelectorAll('a[href^="#leases?"]')].map((link) => new URL(link.href).hash);
  check(reminders.includes("#leases?lease=lease-1&filing=change-1"), "Filing reminder lost its deep link");
  check(reminders.includes("#leases?lease=lease-2"), "Expiry reminder lost its deep link");

  unmount();
  const restrictedStore = makeStore(["#dashboard"]);
  const unmountRestricted = await mount({ root, store: restrictedStore, navigate });
  check(!root.querySelector('a[href^="#leases?"]'), "Unavailable Leases route left dead reminder links");
  check(!root.textContent.includes(t("lease_filing.reminders"))
    && !root.textContent.includes(t("lease_filing.expiry_reminders")), "Unavailable Leases route left empty reminder sections");
  check(!control(guided("kpi-monthly_common_charges")) && !control(guided("kpi-unpaid_specific_bills"))
    && ![0, 1, 3, 4].some((index) => control(action(index))), "Unavailable route has a live dashboard action");
  check(!guided("dashboard-open-units"), "Unavailable Units route has a header action");
  unmountRestricted();
  await pass();
""")
    # Headless browsers may enforce a minimum top-level window width on Windows.
    # A same-origin frame sets the dashboard's viewport independently of that limit.
    frame = f"""<!doctype html><meta charset="utf-8">
<iframe style="width:{width}px;height:750px;border:0" srcdoc="{escape(page, quote=True)}"></iframe>"""
    _run_frontend_browser_page(tmp_path, frame, width=max(width, 540))


def test_dashboard_period_and_language_updates(tmp_path: Path) -> None:
    page = dashboard_page(_BROWSER_CHECKS + """
  const header = () => guided("dashboard-header")?.textContent ?? "";
  const periodLabel = (month, year, lang) => `${formatLocalizedMonth(month, lang)} ${year}`;
  check(header().includes(periodLabel(12, 2026, "el")), "Initial Dashboard period is missing");
  check(calls.length === 1 && calls[0].building === "demo-building", "Unexpected initial Dashboard fetch");
  await setLanguage("en");
  check(header().includes(periodLabel(12, 2026, "en")), "Language change did not localize the period");
  check(calls.length === 1, "Language change fetched dashboard data again");

  deferredMonths.set(1, null);
  deferredMonths.set(2, null);
  store.setPeriod(2027, 1);
  await waitFor(() => deferredMonths.get(1), "January request did not start");
  store.setPeriod(2027, 2);
  await waitFor(() => deferredMonths.get(2), "February request did not start");
  check(calls.at(-2).signal.aborted && calls.at(-1).year === 2027 && calls.at(-1).month === 2,
    "A new period did not cancel the old request or carried the wrong period");
  await setLanguage("el");
  check(!header().includes(periodLabel(12, 2026, "el")), "Language change exposed the prior period while loading");
  deferredMonths.get(2)();
  await waitFor(() => header().includes(periodLabel(2, 2027, "el")),
    "February did not render using the current language");
  deferredMonths.get(1)();
  await new Promise((resolve) => setTimeout(resolve, 50));
  check(header().includes(periodLabel(2, 2027, "el")), "A late response overwrote February");
  unmount();
  store.setPeriod(2027, 3);
  await setLanguage("en");
  check(calls.length === 3 && header().includes(periodLabel(2, 2027, "el")),
    "Unmount left an active period or language subscription");
  await pass();
""")
    _run_frontend_browser_page(tmp_path, page)
