/**
 * Koinohrista v2 — Heating Oil Purchases & Tank Balances Tables (Vanilla ES6+).
 * Extracted from `_building_oil_tab.js` to keep view modules <= 450 lines.
 */
import { ApiError, deleteOilBalance, deleteOilPurchase, withButtonLock } from "../core/api.js";
import { t } from "../core/i18n.js";
import { createEl, showToast } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay } from "../utils.js";

export function buildPurchasesTable(purchases, currency, lang, canEdit, purchaseModal, buildingUuid, onRefresh) {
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
    createEl("tr", {}, [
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
  { hasLinkedRecords = false } = {},
) {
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
    const deleteBlocked = Boolean(b.has_linked_records || b.is_locked || (hasLinkedRecords && idx > 0));
    return createEl("tr", {}, [
      createEl("td", { "data-label": t("oil_crud.measurement_date"), text: String(b.measured_at).slice(0, 10) }),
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
      canEdit
        ? createEl("td", { "data-label": t("actions.edit") }, [
          createEl("div", { className: "cluster" }, [
            createEl("button", {
              type: "button",
              className: "btn btn-secondary btn-sm",
              text: t("actions.edit"),
              onClick: () => balanceModal?.open(b),
            }),
            createEl("button", {
              type: "button",
              className: "btn btn-ghost btn-sm",
              disabled: deleteBlocked,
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
          ]),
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
              createEl("th", { scope: "col", text: t("oil_crud.height_cm_label") }),
              createEl("th", { scope: "col", text: t("heating_oil_whatif.liters_label") }),
              createEl("th", { scope: "col", text: t("oil_crud.notes") }),
              canEdit ? createEl("th", { scope: "col", text: t("actions.edit") }) : null,
            ]),
          ]),
          createEl("tbody", {}, rows),
        ]),
      ]),
  ]);
}

