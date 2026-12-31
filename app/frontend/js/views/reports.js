/**
 * Reports View (Phase 5E, Step 12)
 *
 * Strictly Read-Only Silo-scoped financial reports for accountant, org_admin,
 * building_admin (BUILDING_SILO) and unit_owner / co_owner (OWNERSHIP_SILO).
 */

import { fetchReportSummary } from "../core/api.js";
import { createEl, setChildren } from "../core/_ui_dom.js";
import { getLanguage, t } from "../core/i18n.js";
import { createTableWithViewToggle } from "../core/view_mode_toggle.js";
import { formatCurrency } from "../utils.js";

function clear(node) {
  setChildren(node, []);
}

function el(tag, attrs = {}, ...children) {
  return createEl(tag, attrs, children);
}

function money(value, currency) {
  return formatCurrency(value, currency, getLanguage());
}

function _monthName(monthNumber) {
  const idx = Number(monthNumber);
  if (!Number.isInteger(idx) || idx < 1 || idx > 12) return String(monthNumber ?? "");
  return t(`months.${idx}`);
}

function _categoryLabel(category) {
  if (!category) return "-";
  const key = `report_categories.${category}`;
  const translated = t(key);
  return translated === key ? category : translated;
}

function _buildKpiGrid(data) {
  const currency = data?.base_currency || "EUR";
  const kpis = [
    {
      label: t("reports.kpi_expenses"),
      value: money(data.total_expenses, currency),
      guide: "reports-kpi-expenses",
    },
    {
      label: t("reports.kpi_assessed"),
      value: money(data.total_charges_assessed, currency),
      guide: "reports-kpi-assessed",
    },
    {
      label: t("reports.kpi_balance"),
      value: money(data.total_outstanding_balance, currency),
      guide: "reports-kpi-balance",
    },
  ];

  return el(
    "div",
    { className: "bento-grid", "data-guide-id": "reports-kpis" },
    ...kpis.map((item) =>
      el(
        "article",
        { className: "card kpi-card", "data-guide-id": item.guide },
        el("span", { className: "text-sm text-secondary" }, item.label),
        el("strong", { className: "kpi-value" }, item.value),
      ),
    ),
  );
}

function _buildCategorySection(data) {
  const currency = data?.base_currency || "EUR";
  const rows = Array.isArray(data?.expenses_by_category) ? data.expenses_by_category : [];

  const body = rows.length
    ? el(
        "table",
        { className: "data-table" },
        el(
          "thead",
          {},
          el(
            "tr",
            {},
            el("th", {}, t("reports.col_category")),
            el("th", {}, t("reports.col_amount")),
          ),
        ),
        el(
          "tbody",
          {},
          ...rows.map((row) =>
            el(
              "tr",
              {},
              el(
                "td",
                { "data-label": t("reports.col_category") },
                `${_categoryLabel(row.category)} (${row.bill_count ?? 0})`,
              ),
              el(
                "td",
                { "data-label": t("reports.col_amount") },
                `${money(row.total_amount, currency)} (${row.share_percent}%)`,
              ),
            ),
          ),
        ),
      )
    : el("p", { className: "muted" }, t("reports.empty_state"));

  const titleEl = el("h2", { className: "section-title" }, t("reports.section_by_category"));
  return el(
    "section",
    { className: "card stack", "data-guide-id": "reports-category-section" },
    rows.length
      ? createTableWithViewToggle({
        tableKey: "reports_categories",
        guideId: "reports-categories-density-toggle",
        leftContent: titleEl,
        tableEl: el("div", { className: "data-table-wrap" }, body),
      })
      : el("div", { className: "stack-sm" }, titleEl, body),
  );
}

function _buildMonthlySection(data) {
  const currency = data?.base_currency || "EUR";
  const rows = Array.isArray(data?.monthly_breakdown) ? data.monthly_breakdown : [];

  const body = rows.length
    ? el(
        "table",
        { className: "data-table" },
        el(
          "thead",
          {},
          el(
            "tr",
            {},
            el("th", {}, t("reports.col_month")),
            el("th", {}, t("reports.col_assessed")),
            el("th", {}, t("reports.col_balance")),
          ),
        ),
        el(
          "tbody",
          {},
          ...rows.map((row) =>
            el(
              "tr",
              {},
              el(
                "td",
                { "data-label": t("reports.col_month") },
                `${_monthName(row.billing_month)} ${row.billing_year}`,
              ),
              el(
                "td",
                { "data-label": t("reports.col_assessed") },
                money(row.charges_assessed, currency),
              ),
              el(
                "td",
                { "data-label": t("reports.col_balance") },
                money(row.outstanding_balance, currency),
              ),
            ),
          ),
        ),
      )
    : el("p", { className: "muted" }, t("reports.empty_state"));

  const titleEl = el("h2", { className: "section-title" }, t("reports.section_monthly"));
  return el(
    "section",
    { className: "card stack", "data-guide-id": "reports-monthly-section" },
    rows.length
      ? createTableWithViewToggle({
        tableKey: "reports_monthly",
        guideId: "reports-monthly-density-toggle",
        leftContent: titleEl,
        tableEl: el("div", { className: "data-table-wrap" }, body),
      })
      : el("div", { className: "stack-sm" }, titleEl, body),
  );
}

function ledgerSection(title, rows, columns, empty = "empty_state", tableKey = null) {
  const headers = columns.map(([label]) => t(`reports.${label}`));
  const titleEl = el("h2", { className: "section-title" }, t(`reports.${title}`));
  if (!rows.length) {
    return el("section", { className: "card stack" }, titleEl, el("p", { className: "muted" }, t(`reports.${empty}`)));
  }
  const tableEl = el("div", { className: "data-table-wrap" }, el(
    "table", { className: "data-table" },
    el("thead", {}, el("tr", {}, ...headers.map((header) => el("th", { scope: "col" }, header)))),
    el("tbody", {}, ...rows.map((row) => el(
      "tr", {}, ...columns.map(([, value], index) => el("td", { "data-label": headers[index] }, value(row))),
    ))),
  ));
  return el(
    "section",
    { className: "card stack" },
    tableKey
      ? createTableWithViewToggle({ tableKey, leftContent: titleEl, tableEl })
      : el("div", { className: "stack-sm" }, titleEl, tableEl),
  );
}

const monthColumn = ["col_month", (row) => _monthName(row.month)];
const currencyColumn = ["col_currency", (row) => row.currency];
const moneyColumn = (label, field) => [label, (row) => money(row[field], row.currency)];

function rentSection(data) {
  return ledgerSection("section_rent_cycles", data.rent_cycles, [
    monthColumn, currencyColumn,
    moneyColumn("col_assessed", "assessed"), moneyColumn("col_applied", "payments_applied"),
    moneyColumn("col_credits_applied", "credits_applied"),
    moneyColumn("col_historical", "historical"), moneyColumn("col_deposit_offset", "deposit_offset"),
    moneyColumn("col_correction", "correction"), moneyColumn("col_balance", "outstanding"),
    moneyColumn("col_credit_balance", "credit_balance"),
  ], "no_rent_cycles", "reports_rent_cycles");
}

function cashSections(data) {
  const receipts = ledgerSection("section_cash_receipts", data.cash_receipts, [
    monthColumn, ["col_domain", (row) => t(`reports.domain_${row.domain}`)], currencyColumn,
    moneyColumn("col_collected", "collected"), moneyColumn("col_unallocated_credit", "unallocated_credit"),
  ], "no_cash_receipts", "reports_cash_receipts");
  if (!data.can_view_rent) return [receipts];
  return [receipts, ledgerSection("section_beneficiary_receipts", data.beneficiary_receipts, [
    monthColumn, ["col_beneficiary", (row) => row.beneficiary_name], currencyColumn,
    moneyColumn("col_collected", "collected"),
  ], "no_beneficiary_receipts", "reports_beneficiary_receipts")];
}

export async function mount({ root, context, store }) {
  const initialState = store?.getState?.() || {};
  const state = {
    scope: "period",
    year: initialState.year ?? context?.year ?? new Date().getFullYear(),
    month: initialState.month ?? context?.month ?? (new Date().getMonth() + 1),
    buildingUuid: initialState.buildingUuid ?? context?.building_uuid ?? null,
    view: "accrual",
  };
  let request;
  let data;

  const scopePeriodBtn = el(
    "button",
    {
      type: "button",
      className: "scope-pill",
      "aria-pressed": "true",
      "data-guide-id": "reports-scope-period",
      onClick: () => {
        if (state.scope === "period") return;
        state.scope = "period";
        void load();
      },
    },
    t("reports.scope_period"),
  );

  const scopeYearBtn = el(
    "button",
    {
      type: "button",
      className: "scope-pill",
      "aria-pressed": "false",
      "data-guide-id": "reports-scope-year",
      onClick: () => {
        if (state.scope === "year") return;
        state.scope = "year";
        void load();
      },
    },
    t("reports.scope_year"),
  );

  const exportLink = el(
    "a",
    {
      className: "btn btn-primary",
      download: "",
      hidden: true,
      "data-guide-id": "reports-export-xlsx",
    },
    t("reports.export_xlsx_btn"),
  );

  const contentHost = el("div", { className: "stack" });
  const accrualButton = el("button", {
    type: "button", role: "tab", className: "page-tab", "aria-selected": "true",
    onClick: () => selectView("accrual"),
  }, t("reports.tab_accrual"));
  const cashButton = el("button", {
    type: "button", role: "tab", className: "page-tab", "aria-selected": "false",
    onClick: () => selectView("cash"),
  }, t("reports.tab_cash"));

  const header = el(
    "header",
    { className: "page-header", "data-guide-id": "reports-header" },
    el(
      "div",
      { className: "page-header-main" },
      el("h1", { className: "view-title" }, t("reports.title")),
      el("p", { className: "view-subtitle muted" }, t("reports.subtitle")),
    ),
    el(
      "div",
      { className: "page-header-actions" },
      el("div", { className: "scope-segmented" }, scopePeriodBtn, scopeYearBtn),
      exportLink,
    ),
  );

  clear(root);
  root.appendChild(el(
    "div", { className: "view-stack" }, header,
    el("div", { className: "page-tabs", role: "tablist" }, accrualButton, cashButton),
    contentHost,
  ));

  function setSelected(button, selected) {
    button.setAttribute("aria-pressed", String(selected));
    button.setAttribute("aria-selected", String(selected));
  }

  function selectView(view) {
    state.view = view;
    setSelected(accrualButton, view === "accrual");
    setSelected(cashButton, view === "cash");
    exportLink.hidden = view !== "accrual" || !data?.export_xlsx_url;
    if (!data) return;
    if (view === "cash") {
      setChildren(contentHost, cashSections(data));
    } else {
      const sections = [_buildKpiGrid(data), _buildCategorySection(data), _buildMonthlySection(data)];
      if (data.can_view_rent) sections.push(rentSection(data));
      setChildren(contentHost, sections);
    }
  }

  async function load() {
    request?.abort();
    const controller = new AbortController();
    request = controller;
    data = undefined;
    exportLink.removeAttribute("href");
    setSelected(scopePeriodBtn, state.scope === "period");
    setSelected(scopeYearBtn, state.scope === "year");
    selectView(state.view);
    setChildren(contentHost, [el("p", { className: "muted", role: "status" }, t("reports.loading"))]);

    try {
      const response = await fetchReportSummary({
        buildingUuid: state.buildingUuid,
        year: state.year,
        month: state.scope === "period" ? state.month : null,
        scope: state.scope,
      }, { signal: controller.signal });
      if (controller.signal.aborted) return;
      data = response;
      if (data?.export_xlsx_url) {
        exportLink.setAttribute("href", data.export_xlsx_url);
      }

      selectView(state.view);
    } catch {
      if (controller.signal.aborted) return;
      setChildren(contentHost, [el("div", { className: "alert alert-danger", role: "alert" }, t("reports.load_failed"))]);
    }
  }

  const onPeriodChanged = (ev) => {
    const detail = ev?.detail || {};
    if (detail.year) state.year = detail.year;
    if (detail.month) state.month = detail.month;
    if (detail.buildingUuid !== undefined) state.buildingUuid = detail.buildingUuid;
    void load();
  };

  window.addEventListener("periodChanged", onPeriodChanged);
  await load();

  return () => {
    request?.abort();
    window.removeEventListener("periodChanged", onPeriodChanged);
  };
}
