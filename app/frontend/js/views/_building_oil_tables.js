/**
 * Koinohrista v2 — Heating Oil Purchases & Tank Balances Tables (Vanilla ES6+).
 * Extracted from `_building_oil_tab.js` to keep view modules <= 450 lines.
 */
import { ApiError, deleteOilBalance, deleteOilPurchase, withButtonLock } from "../core/api.js";
import { t } from "../core/i18n.js";
import { createEl, showToast } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay } from "../utils.js";

const MEASUREMENT_TYPE_I18N = {
  periodic: "oil_crud.type_periodic",
  initial: "oil_crud.type_initial",
  move_in: "oil_crud.type_move_in",
  move_out: "oil_crud.type_move_out",
  handover: "oil_crud.type_handover",
  purchase_before: "oil_crud.type_purchase_before",
  purchase_after: "oil_crud.type_purchase_after",
};

function renderMeasurementTypeCell(balance, onNavigateToPurchase) {
  const measurementType = balance.measurement_type;
  const key = MEASUREMENT_TYPE_I18N[measurementType] || "oil_crud.type_periodic";
  const isPurchase = measurementType === "purchase_before" || measurementType === "purchase_after";
  const badge = createEl("span", {
    className: isPurchase ? "badge badge-info" : "badge",
    text: t(key),
  });
  if (balance.source_purchase_uuid && onNavigateToPurchase) {
    return createEl("td", { "data-label": t("oil_crud.measurement_type_col") }, [
      createEl("button", {
        type: "button",
        className: "btn btn-ghost btn-sm oil-link-btn",
        title: t("oil_crud.go_to_purchase_title"),
        "data-purchase-target": balance.source_purchase_uuid,
        onClick: () => onNavigateToPurchase(balance.source_purchase_uuid),
      }, [badge]),
    ]);
  }
  return createEl("td", { "data-label": t("oil_crud.measurement_type_col") }, [badge]);
}

function renderPurchaseBalanceCell(balanceRef, lang, labelKey, onNavigateToBalance) {
  if (!balanceRef) {
    return createEl("td", { className: "num", "data-label": t(labelKey), text: "—" });
  }
  const litersText = t("units.liters_unit", {
    liters: formatDecimalDisplay(balanceRef.liters, lang, { decimals: 2 }),
  });
  const cmText = balanceRef.level_cm != null
    ? ` (${formatDecimalDisplay(balanceRef.level_cm, lang, { decimals: 1 })} cm)`
    : "";
  const display = `${litersText}${cmText}`;
  if (!onNavigateToBalance) {
    return createEl("td", { className: "num", "data-label": t(labelKey), text: display });
  }
  return createEl("td", { className: "num", "data-label": t(labelKey) }, [
    createEl("button", {
      type: "button",
      className: "btn btn-ghost btn-sm oil-link-btn",
      title: t("oil_crud.go_to_balance_title"),
      "data-balance-target": balanceRef.public_uuid,
      text: display,
      onClick: () => onNavigateToBalance(balanceRef.public_uuid),
    }),
  ]);
}

export function buildPurchasesTable(
  purchases,
  currency,
  lang,
  canEdit,
  purchaseModal,
  buildingUuid,
  onRefresh,
  { onNavigateToBalance = null } = {},
) {
  const addPurchaseBtn = canEdit
    ? createEl("button", {
      type: "button",
      className: "btn btn-primary",
      "data-guide-id": "building-add-oil-purchase",
      text: t("oil_crud.add_purchase_btn"),
      onClick: () => purchaseModal?.open(null),
    })
    : null;
  const rows = purchases.map((p) =>
    createEl("tr", { "data-purchase-uuid": p.public_uuid }, [
      createEl("td", { "data-label": t("oil_crud.purchase_date"), text: p.purchase_date }),
      createEl("td", {
        className: "num",
        "data-label": t("heating_oil_whatif.liters_label"),
        text: formatDecimalDisplay(p.liters, lang, { decimals: 2 }),
      }),
      createEl("td", {
        className: "num",
        "data-label": t("heating_oil_whatif.unit_price_label"),
        text: formatCurrency(p.price_per_liter, currency, lang, {
          minimumFractionDigits: 4,
          maximumFractionDigits: 4,
        }),
      }),
      createEl("td", {
        className: "num",
        "data-label": t("heating_oil_whatif.total_cost_label"),
        text: formatCurrency(p.total_cost, currency, lang),
      }),
      renderPurchaseBalanceCell(p.before_balance, lang, "oil_crud.level_before_col", onNavigateToBalance),
      renderPurchaseBalanceCell(p.after_balance, lang, "oil_crud.level_after_col", onNavigateToBalance),
      createEl("td", { "data-label": t("oil_crud.supplier"), text: p.supplier_name || "—" }),
      canEdit
        ? createEl("td", { "data-label": t("actions.edit") }, [
          createEl("div", { className: "cluster" }, [
            createEl("button", {
              type: "button",
              className: "btn btn-secondary btn-sm",
              text: t("actions.edit"),
              onClick: () => purchaseModal?.open(p),
            }),
            createEl("button", {
              type: "button",
              className: "btn btn-ghost btn-sm",
              text: t("actions.delete"),
              onClick: async (ev) => {
                if (!globalThis.confirm(t("oil_crud.confirm_delete_purchase"))) return;
                const btn = /** @type {HTMLElement} */ (ev.currentTarget);
                await withButtonLock(btn, async () => {
                  try {
                    await deleteOilPurchase(buildingUuid, p.public_uuid);
                    showToast(t("oil_crud.purchase_deleted"), { variant: "success" });
                    await onRefresh?.();
                  } catch (err) {
                    showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
                      variant: "danger",
                    });
                  }
                });
              },
            }),
          ]),
        ])
        : null,
    ]),
  );
  return createEl("section", { className: "card stack", "data-guide-id": "building-oil-purchases" }, [
    createEl("div", { className: "card-header" }, [
      createEl("h2", { text: t("oil_crud.purchases_history_title") }),
      addPurchaseBtn,
    ]),
    purchases.length === 0
      ? createEl("p", { className: "text-secondary", text: t("oil_crud.no_purchases") })
      : createEl("div", { className: "data-table-wrap" }, [
        createEl("table", { className: "data-table" }, [
          createEl("thead", {}, [
            createEl("tr", {}, [
              createEl("th", { scope: "col", text: t("oil_crud.purchase_date") }),
              createEl("th", { scope: "col", text: t("heating_oil_whatif.liters_label") }),
              createEl("th", { scope: "col", text: t("heating_oil_whatif.unit_price_label") }),
              createEl("th", { scope: "col", text: t("heating_oil_whatif.total_cost_label") }),
              createEl("th", { scope: "col", text: t("oil_crud.level_before_col") }),
              createEl("th", { scope: "col", text: t("oil_crud.level_after_col") }),
              createEl("th", { scope: "col", text: t("oil_crud.supplier") }),
              canEdit ? createEl("th", { scope: "col", text: t("actions.edit") }) : null,
            ]),
          ]),
          createEl("tbody", {}, rows),
        ]),
      ]),
  ]);
}

export function buildBalancesTable(
  balances,
  lang,
  canEdit,
  balanceModal,
  buildingUuid,
  onRefresh,
  { hasLinkedRecords = false, onNavigateToPurchase = null } = {},
) {
  const showActionsCol = canEdit || Boolean(onNavigateToPurchase);
  const addBalanceBtn = canEdit
    ? createEl("button", {
      type: "button",
      className: "btn btn-primary",
      "data-guide-id": "building-add-oil-balance",
      text: t("oil_crud.add_balance_btn"),
      onClick: () => balanceModal?.open(null),
    })
    : null;
  const rows = balances.map((b, idx) => {
    const isLinkedPurchase = Boolean(b.source_purchase_uuid);
    const deleteBlocked = Boolean(
      isLinkedPurchase || b.has_linked_records || b.is_locked || (hasLinkedRecords && idx > 0),
    );
    const actionButtons = [];
    if (canEdit) {
      actionButtons.push(
        createEl("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          text: t("actions.edit"),
          onClick: () => balanceModal?.open(b),
        }),
      );
    }
    if (onNavigateToPurchase) {
      actionButtons.push(
        createEl("button", {
          type: "button",
          className: "btn btn-ghost btn-sm",
          disabled: !isLinkedPurchase,
          title: isLinkedPurchase ? t("oil_crud.go_to_purchase_title") : t("oil_crud.no_linked_purchase_title"),
          text: t("oil_crud.linked_purchase_btn"),
          onClick: () => {
            if (isLinkedPurchase) onNavigateToPurchase(b.source_purchase_uuid);
          },
        }),
      );
    }
    if (canEdit) {
      actionButtons.push(
        createEl("button", {
          type: "button",
          className: "btn btn-ghost btn-sm",
          disabled: deleteBlocked,
          title: isLinkedPurchase ? t("oil_crud.delete_linked_balance_disabled") : undefined,
          text: t("actions.delete"),
          onClick: async (ev) => {
            if (deleteBlocked || !buildingUuid) return;
            if (!globalThis.confirm(t("oil_crud.confirm_delete_balance"))) return;
            const btn = /** @type {HTMLElement} */ (ev.currentTarget);
            await withButtonLock(btn, async () => {
              try {
                await deleteOilBalance(buildingUuid, b.public_uuid);
                showToast(t("oil_crud.balance_deleted"), { variant: "success" });
                await onRefresh?.();
              } catch (err) {
                showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
                  variant: "danger",
                });
              }
            });
          },
        }),
      );
    }
    return createEl("tr", { "data-balance-uuid": b.public_uuid }, [
      createEl("td", { "data-label": t("oil_crud.measurement_date"), text: String(b.measured_at).slice(0, 10) }),
      renderMeasurementTypeCell(b, onNavigateToPurchase),
      createEl("td", {
        className: "num",
        "data-label": t("oil_crud.height_cm_label"),
        text: b.level_cm != null ? formatDecimalDisplay(b.level_cm, lang, { decimals: 1 }) : "—",
      }),
      createEl("td", {
        className: "num",
        "data-label": t("heating_oil_whatif.liters_label"),
        text: formatDecimalDisplay(b.liters, lang, { decimals: 2 }),
      }),
      createEl("td", { "data-label": t("oil_crud.notes"), text: b.notes || "—" }),
      showActionsCol
        ? createEl("td", { "data-label": t("actions.edit") }, [
          createEl("div", { className: "cluster" }, actionButtons),
        ])
        : null,
    ]);
  });

  return createEl("section", { className: "card stack", "data-guide-id": "building-oil-balances" }, [
    createEl("div", { className: "card-header" }, [
      createEl("h2", { text: t("oil_crud.balances_history_title") }),
      addBalanceBtn,
    ]),
    balances.length === 0
      ? createEl("p", { className: "text-secondary", text: t("oil_crud.no_balances") })
      : createEl("div", { className: "data-table-wrap" }, [
        createEl("table", { className: "data-table" }, [
          createEl("thead", {}, [
            createEl("tr", {}, [
              createEl("th", { scope: "col", text: t("oil_crud.measurement_date") }),
              createEl("th", { scope: "col", text: t("oil_crud.measurement_type_col") }),
              createEl("th", { scope: "col", text: t("oil_crud.height_cm_label") }),
              createEl("th", { scope: "col", text: t("heating_oil_whatif.liters_label") }),
              createEl("th", { scope: "col", text: t("oil_crud.notes") }),
              showActionsCol ? createEl("th", { scope: "col", text: t("actions.edit") }) : null,
            ]),
          ]),
          createEl("tbody", {}, rows),
        ]),
      ]),
  ]);
}

