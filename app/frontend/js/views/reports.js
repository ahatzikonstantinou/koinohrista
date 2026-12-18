/**
 * Reports View (Phase 5E, Step 12)
 *
 * Strictly Read-Only Silo-scoped financial reports for accountant, org_admin,
 * building_admin (BUILDING_SILO) and unit_owner / co_owner (OWNERSHIP_SILO).
 */

import { fetchReportSummary } from "../core/api.js";
import { createEl, setChildren } from "../core/_ui_dom.js";
import { t } from "../core/i18n.js";
import { formatCurrency } from "../utils.js";

function clear(node) {
  setChildren(node, []);
}

function el(tag, attrs = {}, ...children) {
  return createEl(tag, attrs, children);
}

function _monthName(monthNumber) {
  const idx = Number(monthNumber);
  if (!Number.isInteger(idx) || idx < 1 || idx > 12) return String(monthNumber ?? "");
  return t(`months.${idx}`);
}

function _buildKpiGrid(data) {
  const currency = data?.base_currency || "EUR";
  const kpis = [
    {
      label: t("reports.kpi_expenses"),
      value: formatCurrency(data?.total_expenses ?? 0, currency),
      guide: "reports-kpi-expenses",
    },
    {
      label: t("reports.kpi_assessed"),
      value: formatCurrency(data?.total_charges_assessed ?? 0, currency),
      guide: "reports-kpi-assessed",
    },
    {
      label: t("reports.kpi_collected"),
      value: formatCurrency(data?.total_payments_collected ?? 0, currency),
      guide: "reports-kpi-collected",
    },
    {
      label: t("reports.kpi_balance"),
      value: formatCurrency(data?.total_outstanding_balance ?? 0, currency),
      guide: "reports-kpi-balance",
    },
  ];

  return el(
    "div",
    { className: "kpi-grid", "data-guide-id": "reports-kpis" },
    ...kpis.map((item) =>
      el(
        "article",
        { className: "kpi-card", "data-guide-id": item.guide },
        el("span", { className: "kpi-label" }, item.label),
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
        { className: "responsive-table" },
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
                `${row.category || "-"} (${row.bill_count ?? 0})`,
              ),
              el(
                "td",
                { "data-label": t("reports.col_amount") },
                `${formatCurrency(row.total_amount ?? 0, currency)} (${row.share_percent ?? 0}%)`,
              ),
            ),
          ),
        ),
      )
    : el("p", { className: "muted" }, t("reports.empty_state"));

  return el(
    "section",
    { className: "card", "data-guide-id": "reports-category-section" },
    el("h2", { className: "section-title" }, t("reports.section_by_category")),
    body,
  );
}

function _buildMonthlySection(data) {
  const currency = data?.base_currency || "EUR";
  const rows = Array.isArray(data?.monthly_breakdown) ? data.monthly_breakdown : [];

  const body = rows.length
    ? el(
        "table",
        { className: "responsive-table" },
        el(
          "thead",
          {},
          el(
            "tr",
            {},
            el("th", {}, t("reports.col_month")),
            el("th", {}, t("reports.col_assessed")),
            el("th", {}, t("reports.col_collected")),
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
                formatCurrency(row.charges_assessed ?? 0, currency),
              ),
              el(
                "td",
                { "data-label": t("reports.col_collected") },
                formatCurrency(row.payments_collected ?? 0, currency),
              ),
              el(
                "td",
                { "data-label": t("reports.col_balance") },
                formatCurrency(row.outstanding_balance ?? 0, currency),
              ),
            ),
          ),
        ),
      )
    : el("p", { className: "muted" }, t("reports.empty_state"));

  return el(
    "section",
    { className: "card", "data-guide-id": "reports-monthly-section" },
    el("h2", { className: "section-title" }, t("reports.section_monthly")),
    body,
  );
}

export async function mount({ root, context, store, navigate }) {
  const initialState = store?.getState?.() || {};
  const state = {
    scope: "period",
    year: initialState.year ?? context?.year ?? new Date().getFullYear(),
    month: initialState.month ?? context?.month ?? (new Date().getMonth() + 1),
    buildingUuid: initialState.buildingUuid ?? context?.building_uuid ?? null,
    loading: false,
  };

  const scopePeriodBtn = el(
    "button",
    {
      type: "button",
      className: "btn btn-sm btn-primary",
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
      className: "btn btn-sm btn-secondary",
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
      className: "btn btn-sm btn-secondary",
      href: "#",
      download: "",
      "data-guide-id": "reports-export-xlsx",
    },
    t("reports.export_xlsx_btn"),
  );

  const contentHost = el("div", { className: "stack-md" });

  const header = el(
    "header",
    { className: "view-header", "data-guide-id": "reports-header" },
    el(
      "div",
      {},
      el("h1", { className: "view-title" }, t("reports.title")),
      el("p", { className: "view-subtitle muted" }, t("reports.subtitle")),
    ),
    el(
      "div",
      { className: "toolbar-actions" },
      scopePeriodBtn,
      scopeYearBtn,
      exportLink,
    ),
  );

  clear(root);
  root.appendChild(el("div", { className: "view-stack" }, header, contentHost));

  function _syncScopeButtons() {
    scopePeriodBtn.className = `btn btn-sm ${state.scope === "period" ? "btn-primary" : "btn-secondary"}`;
    scopeYearBtn.className = `btn btn-sm ${state.scope === "year" ? "btn-primary" : "btn-secondary"}`;
  }

  async function load() {
    if (state.loading) return;
    state.loading = true;
    _syncScopeButtons();
    clear(contentHost);
    contentHost.appendChild(el("p", { className: "muted" }, "..."));

    try {
      const data = await fetchReportSummary({
        buildingUuid: state.buildingUuid,
        year: state.year,
        month: state.scope === "period" ? state.month : null,
        scope: state.scope,
      });

      if (data?.export_xlsx_url) {
        exportLink.setAttribute("href", data.export_xlsx_url);
      }

      clear(contentHost);
      contentHost.appendChild(_buildKpiGrid(data));
      contentHost.appendChild(_buildCategorySection(data));
      contentHost.appendChild(_buildMonthlySection(data));
    } catch (err) {
      clear(contentHost);
      contentHost.appendChild(
        el("div", { className: "alert alert-danger" }, err?.message || t("reports.empty_state")),
      );
    } finally {
      state.loading = false;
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
    window.removeEventListener("periodChanged", onPeriodChanged);
  };
}
