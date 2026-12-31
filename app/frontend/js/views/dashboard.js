/**
 * Silo-scoped overview for the selected building and billing period.
 */

import { ApiError, fetchDashboard } from "../core/api.js";
import { formatLocalizedDate, formatLocalizedMonth, getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { createEl, renderSkeleton, setChildren } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay } from "../utils.js";

const PENDING_QUICK_PAYMENT_PREFILL_KEY = "koinohrista.v2.pending_quick_payment_prefill";
const PENDING_UNIT_DRAWER_KEY = "koinohrista.v2.pending_unit_drawer";
const VISIBLE_PENDING_ACTIONS = 5;
const VISIBLE_KPIS = 4;
const COMMON_CHARGE_TABS = { "#expenses": "expenses", "#payments": "collections" };

function setSessionJson(key, value) {
  try {
    globalThis.sessionStorage?.setItem(key, JSON.stringify(value));
  } catch {
    // Session storage is optional in restricted browser contexts.
  }
}

function getEnabledHashRoutes(store) {
  const items = store.getState()?.navigationItems || [];
  return new Set(items.map((item) => item.route).filter((route) => typeof route === "string" && route.startsWith("#")));
}

function getOpenRoute(route, enabledHashRoutes) {
  if (!route) {
    return null;
  }
  if (COMMON_CHARGE_TABS[route] && enabledHashRoutes.has("#common-charges")) {
    return "#common-charges?tab=" + COMMON_CHARGE_TABS[route];
  }
  return route.startsWith("/") || enabledHashRoutes.has(route) ? route : null;
}

function navigateToTarget(route, navigate, enabledHashRoutes) {
  const target = getOpenRoute(route, enabledHashRoutes);
  if (target) {
    if (target.startsWith("/")) {
      globalThis.location.assign(target);
    } else {
      navigate(target.slice(1).replace(/-/g, "_"));
    }
  }
}

function chevron() {
  return createEl("span", { className: "dashboard-chevron", "aria-hidden": "true" });
}

function buildDisclosure(className, label, openLabel, expanded, content) {
  return createEl("details", { className: "dashboard-disclosure " + className, open: expanded }, [
    createEl("summary", {}, [
      createEl("span", { className: "dashboard-more-label", text: label }),
      createEl("span", { className: "dashboard-less-label", text: openLabel }),
      chevron(),
    ]),
    content,
  ]);
}

function formatKpiValue(kpi, fallbackCurrency, lang) {
  if (kpi.value_type === "currency") {
    return formatCurrency(kpi.value, kpi.currency || fallbackCurrency || "EUR", lang);
  }
  if (kpi.value_type === "percentage") {
    return formatDecimalDisplay(kpi.value, lang, { decimals: 1 }) + "%";
  }
  if (kpi.value_type === "liters") {
    return formatLiters(kpi.value, lang);
  }
  return formatDecimalDisplay(kpi.value, lang, { decimals: 0 });
}

function formatLiters(liters, lang) {
  return t("units.liters_unit", { liters: formatDecimalDisplay(liters, lang, { decimals: 2 }) });
}

function buildHeader(data, lang, enabledHashRoutes) {
  const period = data.month && data.year ? formatLocalizedMonth(data.month, lang) + " " + data.year : null;
  const subtitle = [data.building_name, period].filter(Boolean).join(" · ");
  const units = enabledHashRoutes.has("#units")
    ? createEl("a", {
      className: "dashboard-link",
      "data-guide-id": "dashboard-open-units",
      href: "#units",
    }, [t("dashboard.open_units"), chevron()])
    : null;

  return createEl("header", { className: "dashboard-header", "data-guide-id": "dashboard-header" }, [
    createEl("div", { className: "dashboard-context" }, [
      createEl("h1", { text: t("nav.dashboard") }),
      subtitle ? createEl("p", { className: "dashboard-meta", text: subtitle }) : null,
    ]),
    data.apartment_count != null || units ? createEl("div", { className: "dashboard-units" }, [
      data.apartment_count != null ? createEl("span", {
        className: "dashboard-meta",
        text: t("dashboard.units_summary", {
          occupied: formatDecimalDisplay(data.occupied_apartment_count, lang, { decimals: 0 }),
          total: formatDecimalDisplay(data.apartment_count, lang, { decimals: 0 }),
        }),
      }) : null,
      units,
    ]) : null,
  ]);
}

function buildKpiCard(kpi, data, lang, enabledHashRoutes) {
  const target = getOpenRoute(kpi.route, enabledHashRoutes);
  const secondary = kpi.secondary_value != null && kpi.secondary_label_key
    ? createEl("span", { className: "dashboard-kpi-secondary" }, [
      t(kpi.secondary_label_key) + " ",
      createEl("strong", { text: formatCurrency(kpi.secondary_value, kpi.currency || data.base_currency, lang) }),
    ])
    : null;

  return createEl(target ? "a" : "article", {
    className: "dashboard-kpi",
    "data-tone": kpi.tone || "neutral",
    "data-guide-id": kpi.guide_id || "kpi-" + kpi.id,
    href: target,
  }, [
    createEl("span", { className: "dashboard-kpi-heading" }, [
      createEl("span", { text: t(kpi.label_key) }),
      target ? chevron() : null,
    ]),
    createEl("strong", { className: "dashboard-kpi-value", text: formatKpiValue(kpi, data.base_currency, lang) }),
    kpi.count != null ? createEl("span", { className: "dashboard-kpi-count" }, [
      t("dashboard.kpi_count", { count: formatDecimalDisplay(kpi.count, lang, { decimals: 0 }) }),
    ]) : null,
    secondary,
  ]);
}

function buildKpiSection(data, lang, enabledHashRoutes, expanded) {
  const kpis = data.kpis || [];
  if (!kpis.length) {
    return null;
  }
  const renderCard = (kpi) => buildKpiCard(kpi, data, lang, enabledHashRoutes);
  const extra = kpis.slice(VISIBLE_KPIS);
  return createEl("section", {
    className: "dashboard-kpis",
    "data-guide-id": "dashboard-kpis",
    "aria-label": t("dashboard.kpis_section"),
  }, [
    ...kpis.slice(0, VISIBLE_KPIS).map(renderCard),
    extra.length ? buildDisclosure(
      "dashboard-kpi-more",
      t("dashboard.kpis_more", { count: formatDecimalDisplay(extra.length, lang, { decimals: 0 }) }),
      t("dashboard.kpis_less"),
      expanded,
      createEl("div", { className: "dashboard-kpis" }, extra.map(renderCard)),
    ) : null,
  ]);
}

function handlePendingActionClick(item, navigate, enabledHashRoutes) {
  if (item.route?.startsWith("/")) {
    navigateToTarget(item.route, navigate, enabledHashRoutes);
    return;
  }
  if (item.apartment_uuid && enabledHashRoutes.has("#units")) {
    if (!item.is_read_only && item.action_label_key === "actions.record_payment") {
      const targetType = {
        assessment: "common_charge_assessment",
        expense_bill: "specific_bill",
      }[item.entity_type] || "mixed";
      setSessionJson(PENDING_QUICK_PAYMENT_PREFILL_KEY, {
        apartment_uuid: item.apartment_uuid,
        amount: item.amount,
        target_type: targetType,
        target_uuid: item.entity_uuid,
        year: item.billing_year,
        month: item.billing_month,
      });
    } else {
      setSessionJson(PENDING_UNIT_DRAWER_KEY, { apartment_uuid: item.apartment_uuid });
    }
    navigate("units");
    return;
  }
  navigateToTarget(item.route, navigate, enabledHashRoutes);
}

function buildPendingActionRow(item, data, lang, navigate, enabledHashRoutes) {
  const title = item.title || t(item.title_key);
  const people = [item.apartment_name, item.payer_name]
    .filter((name) => name && name !== title).join(" · ");
  const timing = [
    item.billing_year && item.billing_month
      ? formatLocalizedMonth(item.billing_month, lang) + " " + item.billing_year : null,
    item.due_date ? t(
      item.action_type === "pending_review_payment" ? "dashboard.payment_date" : "dashboard.due_on",
      { date: formatLocalizedDate(item.due_date, lang) },
    ) : null,
  ].filter(Boolean).join(" · ");
  const overdue = item.days_overdue > 0;
  const status = [
    item.title ? createEl("span", { className: "dashboard-action-status", text: t(item.title_key) }) : null,
    overdue ? createEl("span", {
      className: "dashboard-overdue",
      text: t("dashboard.days_overdue", { days: formatDecimalDisplay(item.days_overdue, lang, { decimals: 0 }) }),
    }) : null,
  ];
  const canAct = item.action_label_key && (
    (item.apartment_uuid && enabledHashRoutes.has("#units")) || getOpenRoute(item.route, enabledHashRoutes)
  );
  const isPayment = item.action_label_key === "actions.record_payment";
  const actionLabel = isPayment
    ? (item.is_read_only ? "actions.view_statement" : "actions.record_collection")
    : item.action_label_key;

  return createEl("li", {
    className: "dashboard-action",
    "data-tone": item.severity,
    "data-guide-id": item.guide_id || "pending-" + item.action_type,
  }, [
    createEl("div", { className: "dashboard-action-detail" }, [
      createEl("h3", { text: title }),
      people ? createEl("span", { className: "dashboard-meta", text: people }) : null,
      timing ? createEl("span", { className: "dashboard-meta", text: timing }) : null,
      status.some(Boolean) ? createEl("div", { className: "dashboard-action-statuses" }, status) : null,
    ]),
    createEl("div", { className: "dashboard-action-side" }, [
      createEl("strong", {
        className: "dashboard-action-amount",
        text: formatCurrency(item.amount, item.currency || data.base_currency, lang),
      }),
      canAct ? createEl("button", {
        type: "button",
        className: isPayment && !item.is_read_only ? "btn dashboard-action-pay" : "btn btn-secondary",
        text: t(actionLabel),
        "aria-label": t("dashboard.item_action", { action: t(actionLabel), title }),
        onClick: () => handlePendingActionClick(item, navigate, enabledHashRoutes),
      }) : null,
    ]),
  ]);
}

function buildPendingSection(data, lang, navigate, enabledHashRoutes, expanded) {
  const items = data.pending_actions || [];
  const count = data.pending_actions_count ?? items.length;
  const renderList = (rows) => createEl("ul", { className: "dashboard-list", role: "list" },
    rows.map((item) => buildPendingActionRow(item, data, lang, navigate, enabledHashRoutes)));
  const extraCount = items.length - VISIBLE_PENDING_ACTIONS;
  const more = extraCount > 0 ? buildDisclosure(
    "dashboard-more",
    t("dashboard.pending_more", { count: formatDecimalDisplay(extraCount, lang, { decimals: 0 }) }),
    t("dashboard.pending_less"),
    expanded,
    renderList(items.slice(VISIBLE_PENDING_ACTIONS)),
  ) : null;

  return createEl("section", {
    className: "dashboard-panel dashboard-pending",
    "data-guide-id": "dashboard-pending-actions",
    "aria-labelledby": "dashboard-pending-heading",
  }, [
    createEl("div", { className: "dashboard-panel-heading" }, [
      createEl("h2", { id: "dashboard-pending-heading", text: t("dashboard.pending_section") }),
      createEl("span", {
        className: count > 0 ? "badge badge-warning" : "badge badge-success",
        text: formatDecimalDisplay(count, lang, { decimals: 0 }),
      }),
    ]),
    items.length ? renderList(items.slice(0, VISIBLE_PENDING_ACTIONS)) : createEl("p", {
      className: "dashboard-empty dashboard-meta",
      text: t("dashboard.pending_empty"),
    }),
    more,
  ]);
}

function buildOilSummaryCard(oil, lang, enabledHashRoutes) {
  const target = getOpenRoute(oil.route, enabledHashRoutes);
  const fill = Number(oil.fill_pct);
  const hasFill = oil.fill_pct != null && Number.isFinite(fill);
  const boundedFill = Math.min(100, Math.max(0, fill));
  const fillText = new Intl.NumberFormat(lang, { style: "percent", maximumFractionDigits: 2 }).format(fill / 100);
  const metric = (label, text) => createEl("div", {}, [
    createEl("dt", { text: t(label) }),
    createEl("dd", { text }),
  ]);
  const currency = (amount) => formatCurrency(amount, oil.currency, lang);

  return createEl("section", {
    className: "dashboard-panel",
    "data-guide-id": oil.guide_id || "dashboard-oil-summary",
    "aria-labelledby": "dashboard-oil-heading",
  }, [
    createEl("div", { className: "dashboard-panel-heading" }, [
      createEl("h2", { id: "dashboard-oil-heading", text: t("dashboard.oil.title") }),
    ]),
    createEl("div", { className: "dashboard-oil-content" }, [
      createEl("div", { className: "dashboard-oil-stock" }, [
        createEl("strong", { text: formatLiters(oil.remaining_liters, lang) }),
        createEl("span", { className: "dashboard-meta", text: t("dashboard.oil.stock_liters") }),
      ]),
      hasFill ? createEl("div", { className: "dashboard-oil-level" }, [
        createEl("div", { className: "dashboard-oil-caption", "aria-hidden": "true" }, [
          createEl("span", { text: t("dashboard.oil.tank_fill") }),
          createEl("strong", { text: fillText }),
        ]),
        createEl("div", {
          className: "dashboard-oil-meter",
          role: "meter",
          "aria-label": t("dashboard.oil.tank_fill"),
          "aria-valuemin": 0,
          "aria-valuemax": 100,
          "aria-valuenow": boundedFill,
          "aria-valuetext": fillText,
        }, [createEl("span", { style: { inlineSize: boundedFill + "%" } })]),
      ]) : null,
      createEl("dl", { className: "dashboard-oil-metrics" }, [
        metric("dashboard.oil.estimated_value", currency(oil.estimated_value)),
        oil.effective_unit_price != null ? metric("dashboard.oil.unit_price", currency(oil.effective_unit_price)) : null,
        Number(oil.period_purchases_liters) > 0 ? metric("dashboard.oil.period_purchases",
          formatLiters(oil.period_purchases_liters, lang) + " · " + currency(oil.period_purchases_cost)) : null,
      ]),
      target ? createEl("a", {
        className: "dashboard-link", href: target,
      }, [t("dashboard.oil.open_calculator"), chevron()]) : null,
    ]),
  ]);
}

function buildLeaseReminders(items, lang, expiry) {
  if (!items.length) {
    return null;
  }
  return createEl("section", {
    className: "dashboard-panel",
    "data-guide-id": expiry ? "dashboard-lease-expiry" : null,
  }, [
    createEl("div", { className: "dashboard-panel-heading" }, [
      createEl("h2", { text: t(expiry ? "lease_filing.expiry_reminders" : "lease_filing.reminders") }),
    ]),
    createEl("ul", { className: "dashboard-list", role: "list" }, items.map((item) => {
      const query = new URLSearchParams({ lease: item.lease_uuid });
      if (!expiry) {
        query.set("filing", item.change_uuid);
      }
      const date = expiry ? item.end_date : item.effective_from;
      const detail = expiry ? t(
        item.days_remaining === 0 ? "lease_filing.expiry_today" : "lease_filing.expiry_days",
        { days: formatDecimalDisplay(item.days_remaining, lang, { decimals: 0 }) },
      ) : t("lease_filing." + item.action);

      return createEl("li", {}, [
        createEl("a", { className: "dashboard-reminder", href: "#leases?" + query }, [
          createEl("span", {}, [
            createEl("strong", { text: item.apartment_name }),
            createEl("span", { className: "dashboard-meta" }, [
              createEl("time", { datetime: date, text: formatLocalizedDate(date, lang) }),
              " · " + detail,
            ]),
          ]),
          chevron(),
        ]),
      ]);
    })),
  ]);
}

export async function mount({ root, store, navigate }) {
  let unmounted = false;
  let activeController = null;
  let lastData = null;
  let lastError = null;

  function renderDashboard(data) {
    const lang = getLanguage();
    const enabledHashRoutes = getEnabledHashRoutes(store);
    const expanded = root.querySelector(".dashboard-more")?.open;
    const expandedKpis = root.querySelector(".dashboard-kpi-more")?.open;
    const secondary = [
      data.has_oil_tank && data.oil_summary ? buildOilSummaryCard(data.oil_summary, lang, enabledHashRoutes) : null,
      enabledHashRoutes.has("#leases") ? buildLeaseReminders(data.lease_expiry_reminders || [], lang, true) : null,
      enabledHashRoutes.has("#leases") ? buildLeaseReminders(data.lease_filing_reminders || [], lang, false) : null,
    ].filter(Boolean);

    setChildren(root, [createEl("div", { className: "dashboard" }, [
      buildHeader(data, lang, enabledHashRoutes),
      buildKpiSection(data, lang, enabledHashRoutes, expandedKpis),
      createEl("div", {
        className: secondary.length ? "dashboard-content dashboard-content-split" : "dashboard-content",
      }, [
        buildPendingSection(data, lang, navigate, enabledHashRoutes, expanded),
        secondary.length ? createEl("div", { className: "dashboard-secondary" }, secondary) : null,
      ]),
    ])]);
  }

  function renderState() {
    const enabledHashRoutes = getEnabledHashRoutes(store);
    const header = buildHeader(store.getPeriod(), getLanguage(), enabledHashRoutes);
    if (lastError) {
      const message = lastError instanceof ApiError ? lastError.userMessage : t("errors.unknown_error");
      setChildren(root, [createEl("div", { className: "dashboard" }, [
        header,
        createEl("div", { className: "dashboard-panel dashboard-state" }, [
          createEl("p", { className: "alert alert-danger", role: "alert", text: message }),
          createEl("button", {
            type: "button", className: "btn btn-secondary", text: t("actions.retry"), onClick: loadDashboard,
          }),
        ]),
      ])]);
      return;
    }
    const skeletons = createEl("div", { className: "dashboard-kpis", "aria-hidden": "true" });
    renderSkeleton(skeletons, 4, "card");
    setChildren(root, [createEl("div", { className: "dashboard" }, [
      header,
      createEl("span", { className: "sr-only", role: "status", text: t("dashboard.loading") }),
      skeletons,
    ])]);
  }

  async function loadDashboard() {
    const { buildingUuid } = store.getState();
    if (unmounted || !buildingUuid) {
      return;
    }
    const { year, month } = store.getPeriod();

    activeController?.abort();
    const controller = new AbortController();
    activeController = controller;
    lastData = null;
    lastError = null;
    renderState();

    try {
      const data = await fetchDashboard({ buildingUuid, year, month }, { signal: controller.signal });
      if (unmounted || controller.signal.aborted) {
        return;
      }
      renderDashboard(data);
      lastData = data;
    } catch (err) {
      if (unmounted || controller.signal.aborted || (err instanceof ApiError && (err.isAborted || err.isAuthError))) {
        return;
      }
      lastError = err;
      renderState();
    }
  }

  const unsubPeriod = store.on("periodChanged", loadDashboard);
  const unsubLanguage = onLanguageChange(() => {
    if (!unmounted) {
      if (lastData) {
        renderDashboard(lastData);
      } else {
        renderState();
      }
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
