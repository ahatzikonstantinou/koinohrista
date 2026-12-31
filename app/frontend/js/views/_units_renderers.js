/**
 * Koinohrista v2 — Units View Renderers (Bento Cards & Compact Data Grid).
 * Internal cohesive module imported by `./units.js` (unidirectional DAG).
 */

import { t } from "../core/i18n.js";
import { createEl } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay } from "../utils.js";

const STATUS_BADGE_MAP = {
  paid: "badge badge-success",
  partially_paid: "badge badge-warning",
  unpaid: "badge badge-danger",
};

function buildStatusBadges(item, lang) {
  const badges = [
    createEl("span", {
      className: item.is_occupied ? "badge badge-success" : "badge badge-neutral",
      text: item.is_occupied ? t("status.occupied") : t("status.vacant"),
    }),
  ];
  if (item.is_first_month) {
    badges.push(createEl("span", { className: "badge badge-info", text: t("status.first_month") }));
  }
  if (item.show_financials && item.status) {
    badges.push(createEl("span", { className: STATUS_BADGE_MAP[item.status] || "badge badge-neutral", text: t(`status.${item.status}`) }));
  }
  if (item.has_overdue) {
    const overdueText = item.max_days_overdue ? t("dashboard.days_overdue", { days: item.max_days_overdue }) : t("status.overdue");
    badges.push(createEl("span", { className: "badge badge-danger", text: overdueText }));
  }
  if (item.is_read_only && !item.show_financials) {
    badges.push(createEl("span", { className: "badge badge-neutral", text: t("status.read_only") }));
  }
  if (Number(item.pending_review_amount || 0) > 0) {
    badges.push(
      createEl("span", {
        className: "badge badge-warning num",
        text: `${t("status.pending_review")}: ${formatCurrency(item.pending_review_amount, item.currency || "EUR", lang)}`,
      }),
    );
  }
  return badges;
}

function buildCollectionActions(item, idx, onQuickPayment, onRentCollection) {
  const canCollect = (category) => item.category_breakdown?.some((part) =>
    part.category === category && part.can_record_payment,
  );
  return [
    canCollect("common_charges") ? createEl("button", {
      type: "button", className: "btn btn-primary",
      "data-guide-id": idx === 0 ? "unit-quick-action" : null,
      text: t("actions.record_common_collection"),
      onClick: (event) => onQuickPayment({
        apartment_uuid: item.apartment_uuid, target_type: "common_charge_assessment",
      }, event.currentTarget),
    }) : null,
    canCollect("rent") ? createEl("button", {
      type: "button", className: "btn btn-secondary", text: t("actions.record_rent_collection"),
      onClick: (event) => onRentCollection(item.apartment_uuid, event.currentTarget),
    }) : null,
  ].filter(Boolean);
}

/**
 * Render an Adaptive Bento Card for a single unit (1-4 units or user-chosen card mode).
 */
export function buildUnitBentoCard(item, idx, data, lang, { onOpenDrawer, onQuickPayment, onRentCollection }) {
  const cur = item.currency || data.base_currency || "EUR";
  const subtitleParts = [];
  if (item.floor) {
    subtitleParts.push(t("units.floor_label", { floor: item.floor }));
  }
  if (item.sqm !== null && item.sqm !== undefined) {
    subtitleParts.push(t("units.sqm_unit", { sqm: formatDecimalDisplay(item.sqm, lang, { decimals: 1 }) }));
  }
  if (item.display_payer_name) {
    subtitleParts.push(item.display_payer_name);
  }

  const children = [
    createEl("div", { className: "card-header" }, [
      createEl("div", {}, [
        createEl("h2", { text: item.apartment_name }),
        subtitleParts.length > 0 ? createEl("div", { className: "text-sm text-secondary", text: subtitleParts.join(" · ") }) : null,
      ]),
      createEl("div", { className: "cluster" }, buildStatusBadges(item, lang)),
    ]),
  ];

  if (item.show_financials) {
    const breakdownParts = [
      `${t("units.col_common_charges")}: ${formatCurrency(item.common_charges_balance_due ?? 0, cur, lang)}`,
      `${t("units.col_specific_bills")}: ${formatCurrency(item.specific_bills_balance_due ?? 0, cur, lang)}`,
    ];
    if (item.rent_balance_due !== null && item.rent_balance_due !== undefined) {
      breakdownParts.push(`${t("units.col_rent")}: ${formatCurrency(item.rent_balance_due, cur, lang)}`);
    }
    children.push(
      createEl("div", { className: "stack", style: { gap: "var(--space-1)" } }, [
        createEl("span", { className: "text-xs text-secondary", text: t("units.col_total_balance") }),
        createEl("div", { className: "kpi-value num", text: formatCurrency(item.total_balance_due ?? 0, cur, lang) }),
        createEl("div", { className: "text-xs text-secondary num", text: breakdownParts.join(" · ") }),
      ]),
    );
  }

  const actionButtons = buildCollectionActions(item, idx, onQuickPayment, onRentCollection);
  actionButtons.push(
    createEl("button", {
      type: "button",
      className: "btn btn-secondary",
      "data-guide-id": idx === 0 ? "unit-open-card-btn" : null,
      text: t("actions.view_unit"),
      onClick: (ev) => onOpenDrawer(item.apartment_uuid, ev.currentTarget),
    }),
  );
  children.push(createEl("div", { className: "cluster unit-card-section" }, actionButtons));

  return createEl(
    "article",
    {
      className: "card unit-card",
      "data-apartment-uuid": item.apartment_uuid,
      "data-guide-id": idx === 0 ? item.guide_id || "unit-summary-card" : null,
    },
    children,
  );
}

/**
 * Render the Compact Data Grid with `data-label` attributes for mobile Table-to-Card layout.
 */
export function buildUnitsCompactGrid(items, data, lang, { onOpenDrawer, onQuickPayment, onRentCollection, onLinkOwner }) {
  const showFinancials = Boolean(data.show_financials);
  const showRentCol = showFinancials && items.some((it) => it.rent_balance_due !== null && it.rent_balance_due !== undefined);

  const headers = [
    createEl("th", { scope: "col", text: t("units.col_unit") }),
    createEl("th", { scope: "col", text: t("units.col_status") }),
  ];
  if (showFinancials) {
    headers.push(createEl("th", { scope: "col", text: t("units.col_payer") }));
    headers.push(createEl("th", { scope: "col", text: t("units.col_common_charges") }));
    headers.push(createEl("th", { scope: "col", text: t("units.col_specific_bills") }));
    if (showRentCol) {
      headers.push(createEl("th", { scope: "col", text: t("units.col_rent") }));
    }
    headers.push(createEl("th", { scope: "col", text: t("units.col_total_balance") }));
  }
  headers.push(createEl("th", { scope: "col", text: t("units.col_actions") }));

  const rows = items.map((item, idx) => {
    const cur = item.currency || data.base_currency || "EUR";
    const unitMeta = item.floor ? t("units.floor_label", { floor: item.floor }) : "";
    const cells = [
      createEl("td", { "data-label": t("units.col_unit") }, [
        createEl("div", {}, [
          createEl("strong", { className: "unit-table-name" }, [
            item.has_linked_owner === false ? createEl("button", {
              type: "button", className: "badge badge-warning unit-owner-warning",
              title: t("units.no_linked_owner"),
              "aria-label": t("units.no_linked_owner"), "aria-haspopup": "dialog",
              text: "\u26A0",
              onClick: (event) => onLinkOwner(item.apartment_uuid, event.currentTarget),
            }) : null,
            createEl("span", { text: item.apartment_name }),
          ]),
          unitMeta ? createEl("div", { className: "text-xs text-secondary", text: unitMeta }) : null,
        ]),
      ]),
      createEl("td", { "data-label": t("units.col_status") }, [createEl("div", { className: "cluster" }, buildStatusBadges(item, lang))]),
    ];

    if (showFinancials) {
      cells.push(createEl("td", { "data-label": t("units.col_payer"), text: item.display_payer_name || "—" }));
      cells.push(createEl("td", { className: "num", "data-label": t("units.col_common_charges"), text: formatCurrency(item.common_charges_balance_due ?? 0, cur, lang) }));
      cells.push(createEl("td", { className: "num", "data-label": t("units.col_specific_bills"), text: formatCurrency(item.specific_bills_balance_due ?? 0, cur, lang) }));
      if (showRentCol) {
        const rentTxt = item.rent_balance_due !== null && item.rent_balance_due !== undefined ? formatCurrency(item.rent_balance_due, cur, lang) : "—";
        cells.push(createEl("td", { className: "num", "data-label": t("units.col_rent"), text: rentTxt }));
      }
      cells.push(
        createEl("td", { "data-label": t("units.col_total_balance") }, [
          createEl("strong", { className: "num", text: formatCurrency(item.total_balance_due ?? 0, cur, lang) }),
        ]),
      );
    }

    const rowActions = [
      createEl("button", {
        type: "button",
        className: "btn btn-secondary",
        "data-guide-id": idx === 0 ? "unit-open-card-btn" : null,
        text: t("actions.view_unit_short"),
        onClick: (ev) => onOpenDrawer(item.apartment_uuid, ev.currentTarget),
      }),
      ...buildCollectionActions(item, idx, onQuickPayment, onRentCollection),
    ];
    cells.push(
      createEl("td", { "data-label": t("units.col_actions") }, [
        createEl("div", { className: "cluster" }, rowActions),
      ]),
    );

    return createEl("tr", { "data-apartment-uuid": item.apartment_uuid }, cells);
  });

  return createEl("div", { className: "data-table-wrap", "data-guide-id": "units-compact-grid" }, [
    createEl("table", { className: "data-table" }, [
      createEl("thead", {}, [createEl("tr", {}, headers)]),
      createEl("tbody", {}, rows),
    ]),
  ]);
}
