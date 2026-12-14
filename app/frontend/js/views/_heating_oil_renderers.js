/**
 * Koinohrista v2 — Heating Oil Bidirectional & What-If View Renderers (Vanilla ES6+).
 * Internal cohesive module imported by `./heating_oil.js` (unidirectional DAG).
 */

import { formatLocalizedMonth, getLanguage, t } from "../core/i18n.js";
import { createEl, setChildren } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay } from "../utils.js";

export const OUTPUT_FOR_IDS = "oil-liters-input oil-unit-price-input oil-total-cost-input";

export const FIELD_SPECS = [
  {
    key: "liters",
    inputId: "oil-liters-input",
    outputId: "oil-liters-output",
    guideId: "heating-oil-liters",
    labelKey: "heating_oil_whatif.liters_label",
    placeholderKey: "heating_oil_whatif.liters_placeholder",
    outputLabelKey: "heating_oil_whatif.total_liters_preview",
    decimals: 2,
  },
  {
    key: "unit_price",
    inputId: "oil-unit-price-input",
    outputId: "oil-unit-price-output",
    guideId: "heating-oil-unit-price",
    labelKey: "heating_oil_whatif.unit_price_label",
    placeholderKey: "heating_oil_whatif.unit_price_placeholder",
    outputLabelKey: "heating_oil_whatif.unit_price_preview",
    decimals: 4,
  },
  {
    key: "total_cost",
    inputId: "oil-total-cost-input",
    outputId: "oil-total-cost-output",
    guideId: "heating-oil-total-cost",
    labelKey: "heating_oil_whatif.total_cost_label",
    placeholderKey: "heating_oil_whatif.total_cost_placeholder",
    outputLabelKey: "heating_oil_whatif.total_cost_preview",
    decimals: 2,
  },
];

export const FIELD_BY_KEY = Object.fromEntries(FIELD_SPECS.map((spec) => [spec.key, spec]));

export function formatFieldForInput(field, value, lang) {
  const decimals = FIELD_BY_KEY[field]?.decimals ?? 2;
  return formatDecimalDisplay(value, lang, { minimumFractionDigits: 2, maximumFractionDigits: decimals });
}

function formatOutputValue(field, value, currency, lang) {
  if (!value) {
    return "—";
  }
  if (field === "liters") {
    return t("units.liters_unit", { liters: formatDecimalDisplay(value, lang, { decimals: 2 }) });
  }
  return formatCurrency(value, currency, lang, {
    minimumFractionDigits: 2,
    maximumFractionDigits: field === "unit_price" ? 4 : 2,
  });
}

export function renderDisabledOilView(root, state, navigate) {
  const lang = getLanguage();
  const periodLabel = `${formatLocalizedMonth(state.month, lang)} ${state.year}`;
  const navItems = Array.isArray(state.navigationItems) ? state.navigationItems : [];
  const hasDashboard = navItems.some((it) => it.id === "dashboard" || it.route === "#dashboard");

  setChildren(root, [
    createEl("div", { className: "stack" }, [
      createEl("section", { className: "view-toolbar", "data-guide-id": "heating-oil-header" }, [
        createEl("div", {}, [
          createEl("h1", { text: t("heating_oil_whatif.title") }),
          state.buildingName
            ? createEl("div", { className: "text-sm text-secondary", text: `${state.buildingName} · ${periodLabel}` })
            : null,
        ]),
      ]),
      createEl("section", { className: "card stack empty-state-card", "data-guide-id": "heating-oil-disabled" }, [
        createEl("h2", { text: t("heating_oil_whatif.disabled_title") }),
        createEl("p", { className: "text-secondary", text: t("heating_oil_whatif.disabled_desc") }),
        hasDashboard
          ? createEl("div", { className: "cluster", style: { justifyContent: "center" } }, [
              createEl("button", {
                type: "button",
                className: "btn btn-secondary",
                text: t("nav.dashboard"),
                onClick: () => navigate?.("dashboard"),
              }),
            ])
          : null,
      ]),
    ]),
  ]);
}

export function renderOilOutputs(hostEl, { values, computedField, currency, lang }) {
  setChildren(
    hostEl,
    FIELD_SPECS.map((spec) => {
      const badge =
        computedField === spec.key
          ? createEl("span", { className: "badge badge-info", text: t("heating_oil_whatif.auto_calculated") })
          : null;
      return createEl("div", { className: "summary-metric" }, [
        createEl("div", { className: "cluster", style: { justifyContent: "space-between" } }, [
          createEl("span", { className: "text-xs text-secondary", text: t(spec.outputLabelKey) }),
          badge,
        ]),
        createEl("output", {
          id: spec.outputId,
          className: "oil-output",
          for: OUTPUT_FOR_IDS,
          text: formatOutputValue(spec.key, values[spec.key], currency, lang),
        }),
      ]);
    }),
  );
}

export function renderIdleOilPreview(hostEl) {
  setChildren(hostEl, [
    createEl("div", { className: "card-header" }, [
      createEl("div", {}, [
        createEl("h2", { text: t("heating_oil_whatif.preview_title") }),
        createEl("p", { className: "text-sm text-secondary", text: t("heating_oil_whatif.preview_subtitle") }),
      ]),
    ]),
    createEl("p", { className: "text-secondary", text: t("heating_oil_whatif.calculate_hint") }),
  ]);
}

function buildSharesTable(shares, currency, lang) {
  const cols = ["apartment_col", "occupancy_col", "share_pct_col", "payer_col", "total_share_col"];
  const headers = cols.map((colKey) => createEl("th", { scope: "col", text: t(`heating_oil_whatif.${colKey}`) }));

  const rows = shares.map((share) => {
    const unitMeta = share.floor ? t("units.floor_label", { floor: share.floor }) : "";
    const statusBadge = createEl("span", {
      className: share.is_occupied ? "badge badge-success" : "badge badge-neutral",
      text: share.is_occupied ? t("status.occupied") : t("status.vacant"),
    });
    const sharePct = `${formatDecimalDisplay(share.effective_share_pct, lang, { decimals: 2 })}%`;
    const payerText =
      share.payer_responsibility === "tenant"
        ? t("unit_card.responsibility_tenant")
        : t("unit_card.responsibility_owner");

    return createEl("tr", { "data-apartment-uuid": share.apartment_uuid }, [
      createEl("td", { "data-label": t("heating_oil_whatif.apartment_col") }, [
        createEl("div", {}, [
          createEl("strong", { text: share.apartment_name }),
          unitMeta ? createEl("div", { className: "text-xs text-secondary", text: unitMeta }) : null,
        ]),
      ]),
      createEl("td", { "data-label": t("heating_oil_whatif.occupancy_col") }, [statusBadge]),
      createEl("td", { className: "num", "data-label": t("heating_oil_whatif.share_pct_col"), text: sharePct }),
      createEl("td", { "data-label": t("heating_oil_whatif.payer_col"), text: payerText }),
      createEl("td", { "data-label": t("heating_oil_whatif.total_share_col") }, [
        createEl("strong", { className: "num", text: formatCurrency(share.total_charge, currency, lang) }),
      ]),
    ]);
  });

  return createEl("div", { className: "data-table-wrap" }, [
    createEl("table", { className: "data-table" }, [
      createEl("thead", {}, [createEl("tr", {}, headers)]),
      createEl("tbody", {}, rows),
    ]),
  ]);
}

export function renderOilWhatIfPreview(hostEl, data, fallbackCurrency, lang) {
  const currency = data.currency || fallbackCurrency || "EUR";
  const closedBadge = data.closed_unit_rule_applied
    ? createEl("span", {
        className: "badge badge-neutral num",
        text: t("heating_oil_whatif.closed_rule_badge", {
          pct: formatDecimalDisplay(data.closed_unit_owner_pct, lang, { decimals: 0 }),
        }),
      })
    : null;

  const summaryMetrics = [
    ["heating_oil_whatif.total_cost_preview", data.total_allocated],
    ["heating_oil_whatif.total_tenant_preview", data.total_tenant_charge],
    ["heating_oil_whatif.total_owner_preview", data.total_owner_charge],
  ].map(([labelKey, amount]) =>
    createEl("div", { className: "summary-metric" }, [
      createEl("span", { className: "text-xs text-secondary", text: t(labelKey) }),
      createEl("strong", { className: "num", text: formatCurrency(amount, currency, lang) }),
    ]),
  );

  const siloNotice =
    data.visible_apartments_count < data.total_apartments_count
      ? createEl("p", {
          className: "text-xs text-secondary",
          text: t("heating_oil_whatif.silo_filtered_note", {
            visible: data.visible_apartments_count,
            total: data.total_apartments_count,
          }),
        })
      : null;

  setChildren(hostEl, [
    createEl("div", { className: "card-header" }, [
      createEl("div", {}, [
        createEl("h2", { text: t("heating_oil_whatif.preview_title") }),
        createEl("p", { className: "text-sm text-secondary", text: t("heating_oil_whatif.preview_subtitle") }),
      ]),
      closedBadge ? createEl("div", { className: "cluster" }, [closedBadge]) : null,
    ]),
    createEl("div", { className: "summary-metrics" }, summaryMetrics),
    siloNotice,
    Array.isArray(data.shares) && data.shares.length > 0
      ? buildSharesTable(data.shares, currency, lang)
      : createEl("p", { className: "text-secondary", text: t("heating_oil_whatif.no_apartments") }),
  ]);
}
