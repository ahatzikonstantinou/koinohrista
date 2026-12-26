/**
 * Koinohrista v2 — Lazy Dashboard View (Vanilla ES6+).
 * Renders Silo-scoped Bento KPIs, Pending Actions, and conditional OilSummaryCard
 * (Zero Dead UI) with live refresh on Global Period (`periodChanged`) & language changes.
 */

import { ApiError, fetchDashboard } from "../core/api.js";
import { formatLocalizedDate, formatLocalizedMonth, getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { createEl, renderSkeleton, setChildren } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay } from "../utils.js";

const PENDING_QUICK_PAYMENT_PREFILL_KEY = "koinohrista.v2.pending_quick_payment_prefill";
const PENDING_UNIT_DRAWER_KEY = "koinohrista.v2.pending_unit_drawer";

const TONE_BADGE_MAP = {
  success: "badge badge-success",
  warning: "badge badge-warning",
  danger: "badge badge-danger",
  info: "badge badge-info",
  neutral: "badge badge-neutral",
};

function setSessionJson(key, value) {
  try {
    globalThis.sessionStorage?.setItem(key, JSON.stringify(value));
  } catch {
    // Ignore sessionStorage restrictions.
  }
}

function getEnabledHashRoutes(store) {
  const items = store.getState()?.navigationItems || [];
  return new Set(items.map((it) => it.route).filter((r) => typeof r === "string" && r.startsWith("#")));
}

function navigateToTarget(route, navigate, enabledHashRoutes) {
  if (!route) {
    return;
  }
  if (route.startsWith("/")) {
    globalThis.location.assign(route);
    return;
  }
  if (route.startsWith("#") && enabledHashRoutes.has(route)) {
    navigate(route.slice(1).replace(/-/g, "_"));
  }
}

function formatKpiValue(kpi, fallbackCurrency, lang) {
  const currency = kpi.currency || fallbackCurrency || "EUR";
  if (kpi.value_type === "currency") {
    return formatCurrency(kpi.value, currency, lang);
  }
  if (kpi.value_type === "percentage") {
    return `${formatDecimalDisplay(kpi.value, lang, { decimals: 1 })}%`;
  }
  if (kpi.value_type === "liters") {
    return t("units.liters_unit", { liters: formatDecimalDisplay(kpi.value, lang, { decimals: 2 }) });
  }
  return formatDecimalDisplay(kpi.value, lang, { decimals: 0 });
}

function buildMetricCell(label, text) {
  return createEl("div", { className: "summary-metric" }, [
    createEl("span", { className: "text-xs text-secondary", text: label }),
    createEl("strong", { className: "num", text }),
  ]);
}

function buildKpiCard(kpi, data, lang, navigate, enabledHashRoutes) {
  const badgeClass = TONE_BADGE_MAP[kpi.tone] || TONE_BADGE_MAP.neutral;
  const headerChildren = [createEl("span", { className: "text-sm text-secondary", text: t(kpi.label_key) })];
  if (kpi.count !== null && kpi.count !== undefined) {
    headerChildren.push(createEl("span", { className: badgeClass, text: formatDecimalDisplay(kpi.count, lang, { decimals: 0 }) }));
  }

  const cardChildren = [
    createEl("div", { className: "card-header" }, headerChildren),
    createEl("div", { className: "kpi-value num", text: formatKpiValue(kpi, data.base_currency, lang) }),
  ];

  if (kpi.secondary_value !== null && kpi.secondary_value !== undefined && kpi.secondary_label_key) {
    const secText = formatCurrency(kpi.secondary_value, kpi.currency || data.base_currency, lang);
    cardChildren.push(
      createEl("div", { className: "text-sm text-secondary" }, [
        `${t(kpi.secondary_label_key)}: `,
        createEl("span", { className: "num", text: secText }),
      ]),
    );
  }

  const canNavigate = Boolean(kpi.route) && (kpi.route.startsWith("/") || enabledHashRoutes.has(kpi.route));
  if (canNavigate) {
    const label = kpi.route === "#heating-oil" ? t("dashboard.oil.open_calculator") : t("actions.view_statement");
    cardChildren.push(
      createEl("div", { className: "cluster" }, [
        createEl("button", {
          type: "button",
          className: "btn btn-ghost text-sm",
          text: label,
          onClick: () => navigateToTarget(kpi.route, navigate, enabledHashRoutes),
        }),
      ]),
    );
  }

  return createEl("article", { className: "card kpi-card", "data-guide-id": kpi.guide_id || `kpi-${kpi.id}` }, cardChildren);
}

function buildOilSummaryCard(oil, lang, navigate, enabledHashRoutes) {
  const metrics = [
    buildMetricCell(
      t("dashboard.oil.stock_liters"),
      t("units.liters_unit", { liters: formatDecimalDisplay(oil.remaining_liters, lang, { decimals: 2 }) }),
    ),
    buildMetricCell(t("dashboard.oil.estimated_value"), formatCurrency(oil.estimated_value, oil.currency, lang)),
  ];
  if (oil.effective_unit_price !== null && oil.effective_unit_price !== undefined) {
    metrics.push(buildMetricCell(t("dashboard.oil.unit_price"), formatCurrency(oil.effective_unit_price, oil.currency, lang)));
  }
  if (Number(oil.period_purchases_liters) > 0) {
    const pText = `${formatDecimalDisplay(oil.period_purchases_liters, lang, { decimals: 1 })} L · ${formatCurrency(oil.period_purchases_cost, oil.currency, lang)}`;
    metrics.push(buildMetricCell(t("dashboard.oil.period_purchases"), pText));
  }

  const headerChildren = [createEl("h2", { text: t("dashboard.oil.title") })];
  if (oil.fill_pct !== null && oil.fill_pct !== undefined) {
    headerChildren.push(
      createEl("span", {
        className: "badge badge-info num",
        text: `${t("dashboard.oil.tank_fill")}: ${formatDecimalDisplay(oil.fill_pct, lang, { decimals: 0 })}%`,
      }),
    );
  }

  const children = [
    createEl("div", { className: "card-header" }, headerChildren),
    createEl("div", { className: "summary-metrics" }, metrics),
  ];

  if (oil.route && (oil.route.startsWith("/") || enabledHashRoutes.has(oil.route))) {
    children.push(
      createEl("div", { className: "cluster" }, [
        createEl("button", {
          type: "button",
          className: "btn btn-secondary",
          text: t("dashboard.oil.open_calculator"),
          onClick: () => navigateToTarget(oil.route, navigate, enabledHashRoutes),
        }),
      ]),
    );
  }

  return createEl("article", { className: "card stack", "data-guide-id": oil.guide_id || "dashboard-oil-summary" }, children);
}

function handlePendingActionClick(item, navigate, enabledHashRoutes) {
  if (item.route && item.route.startsWith("/")) {
    globalThis.location.assign(item.route);
    return;
  }
  const canOpenUnits = enabledHashRoutes.has("#units");
  if (!item.is_read_only && item.action_label_key === "actions.record_payment" && item.apartment_uuid && canOpenUnits) {
    const targetType =
      item.entity_type === "assessment"
        ? "common_charge_assessment"
        : item.entity_type === "expense_bill"
          ? "specific_bill"
          : "mixed";
    setSessionJson(PENDING_QUICK_PAYMENT_PREFILL_KEY, {
      apartment_uuid: item.apartment_uuid,
      amount: item.amount,
      target_type: targetType,
      target_uuid: item.entity_uuid,
      year: item.billing_year,
      month: item.billing_month,
    });
    navigate("units");
    return;
  }
  if (item.apartment_uuid && canOpenUnits) {
    setSessionJson(PENDING_UNIT_DRAWER_KEY, { apartment_uuid: item.apartment_uuid });
    navigate("units");
    return;
  }
  navigateToTarget(item.route, navigate, enabledHashRoutes);
}

function buildPendingActionRow(item, data, lang, navigate, enabledHashRoutes) {
  const badgeCls = TONE_BADGE_MAP[item.severity] || TONE_BADGE_MAP.info;
  const metaParts = [];
  if (item.apartment_name) {
    metaParts.push(item.apartment_name);
  }
  if (item.payer_name) {
    metaParts.push(item.payer_name);
  }
  if (item.billing_year && item.billing_month) {
    metaParts.push(`${formatLocalizedMonth(item.billing_month, lang)} ${item.billing_year}`);
  }
  if (item.due_date) {
    metaParts.push(`${t("unit_card.due_date")}: ${formatLocalizedDate(item.due_date, lang)}`);
  }

  const badges = [createEl("span", { className: badgeCls, text: t(item.title_key) })];
  if (item.days_overdue && item.days_overdue > 0) {
    badges.push(createEl("span", { className: "badge badge-danger", text: t("dashboard.days_overdue", { days: item.days_overdue }) }));
  }

  const leftCol = createEl("div", { className: "stack", style: { gap: "var(--space-1)" } }, [
    createEl("div", { className: "cluster" }, badges),
    item.title ? createEl("strong", { text: item.title }) : null,
    metaParts.length > 0 ? createEl("span", { className: "text-sm text-secondary", text: metaParts.join(" · ") }) : null,
  ]);

  const rightChildren = [
    createEl("strong", { className: "num", text: formatCurrency(item.amount, item.currency || data.base_currency, lang) }),
  ];

  const canAct =
    Boolean(item.action_label_key) &&
    (Boolean(item.apartment_uuid && enabledHashRoutes.has("#units")) ||
      Boolean(item.route && (item.route.startsWith("/") || enabledHashRoutes.has(item.route))));
  if (canAct) {
    const isPay = !item.is_read_only && item.action_label_key === "actions.record_payment";
    rightChildren.push(
      createEl("button", {
        type: "button",
        className: isPay ? "btn btn-primary" : "btn btn-secondary",
        text: t(item.action_label_key),
        onClick: () => handlePendingActionClick(item, navigate, enabledHashRoutes),
      }),
    );
  }

  return createEl("article", { className: "bill-row", "data-guide-id": item.guide_id || `pending-${item.action_type}` }, [
    leftCol,
    createEl("div", { className: "cluster" }, rightChildren),
  ]);
}

/**
 * Mount the lazy Dashboard View inside `root`.
 *
 * @param {{ root: HTMLElement, store: any, navigate: (viewId: string) => void }} ctx
 * @returns {Promise<() => void>}
 */
export async function mount({ root, store, navigate }) {
  let unmounted = false;
  let activeController = null;
  let lastData = null;

  function renderError(err) {
    const msg = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
    setChildren(root, [
      createEl("section", { className: "card stack empty-state-card" }, [
        createEl("div", { className: "alert alert-danger", role: "alert", text: msg }),
        createEl("div", { className: "cluster", style: { justifyContent: "center" } }, [
          createEl("button", { type: "button", className: "btn btn-primary", text: t("actions.retry"), onClick: () => loadDashboard() }),
        ]),
      ]),
    ]);
  }

  function renderDashboard(data) {
    lastData = data;
    const lang = getLanguage();
    const enabledHashRoutes = getEnabledHashRoutes(store);
    const periodLabel = `${formatLocalizedMonth(data.month, lang)} ${data.year}`;

    const headerActions = enabledHashRoutes.has("#units")
      ? [
          createEl("button", {
            type: "button",
            className: "btn btn-secondary",
            "data-guide-id": "dashboard-open-units",
            text: t("dashboard.open_units"),
            onClick: () => navigate("units"),
          }),
        ]
      : [];

    const toolbar = createEl("section", { className: "page-header", "data-guide-id": "dashboard-header" }, [
      createEl("div", { className: "page-header-main" }, [
        createEl("h1", { text: t("nav.dashboard") }),
        createEl("div", { className: "cluster text-sm text-secondary" }, [
          createEl("span", { text: `${data.building_name} · ${periodLabel}` }),
          createEl("span", {
            className: "badge badge-neutral",
            text: t("dashboard.units_summary", { occupied: data.occupied_apartment_count, total: data.apartment_count }),
          }),
        ]),
      ]),
      headerActions.length > 0 ? createEl("div", { className: "page-header-actions" }, headerActions) : null,
    ]);

    const kpiGrid = createEl(
      "section",
      { className: "bento-grid", "data-guide-id": "dashboard-kpis", "aria-label": t("dashboard.kpis_section") },
      (data.kpis || []).map((kpi) => buildKpiCard(kpi, data, lang, navigate, enabledHashRoutes)),
    );

    const oilCard = data.has_oil_tank && data.oil_summary ? buildOilSummaryCard(data.oil_summary, lang, navigate, enabledHashRoutes) : null;

    const pendingItems = data.pending_actions || [];
    const pendingList =
      pendingItems.length > 0
        ? pendingItems.map((item) => buildPendingActionRow(item, data, lang, navigate, enabledHashRoutes))
        : [createEl("p", { className: "text-secondary", text: t("dashboard.pending_empty") })];

    const pendingSection = createEl("section", { className: "card stack", "data-guide-id": "dashboard-pending-actions" }, [
      createEl("div", { className: "card-header" }, [
        createEl("h2", { text: t("dashboard.pending_section") }),
        createEl("span", {
          className: data.pending_actions_count > 0 ? "badge badge-warning num" : "badge badge-success num",
          text: formatDecimalDisplay(data.pending_actions_count ?? pendingItems.length, lang, { decimals: 0 }),
        }),
      ]),
      createEl("div", { className: "stack" }, pendingList),
    ]);

    setChildren(root, [createEl("div", { className: "stack" }, [toolbar, kpiGrid, oilCard, pendingSection])]);
  }

  async function loadDashboard() {
    if (unmounted) {
      return;
    }
    const { buildingUuid } = store.getState();
    if (!buildingUuid) {
      return;
    }
    const { year, month } = store.getPeriod();

    activeController?.abort();
    const controller = new AbortController();
    activeController = controller;
    renderSkeleton(root, 4, "card");

    try {
      const data = await fetchDashboard({ buildingUuid, year, month }, { signal: controller.signal });
      if (unmounted || controller.signal.aborted) {
        return;
      }
      renderDashboard(data);
    } catch (err) {
      if (unmounted || (err instanceof ApiError && (err.isAborted || err.isAuthError))) {
        return;
      }
      renderError(err);
    }
  }

  const unsubPeriod = store.on("periodChanged", () => loadDashboard());
  const unsubLanguage = onLanguageChange(() => {
    if (!unmounted && lastData) {
      renderDashboard(lastData);
    }
  });

  await loadDashboard();

  return () => {
    unmounted = true;
    activeController?.abort();
    unsubPeriod();
    unsubLanguage();
  };
}

export default mount;
