import { t } from "./core/i18n.js";
import { createEl, setChildren } from "./core/ui_primitives.js";
import { PENDING_EXPENSE_CREATE_KEY, PENDING_QUICK_PAYMENT_KEY } from "./_shell_controls.js";

function triggerQuickPayment(store) {
  const { year, month } = store.getPeriod();
  const { buildingUuid, activeView } = store.getState();
  const ev = new globalThis.CustomEvent("quickPaymentRequested", {
    cancelable: true,
    detail: { buildingUuid, year, month },
  });
  const notCancelled = globalThis.window?.dispatchEvent(ev);
  if (notCancelled && activeView !== "units") {
    try {
      globalThis.sessionStorage?.setItem(PENDING_QUICK_PAYMENT_KEY, "1");
    } catch {
      // Ignore sessionStorage restrictions.
    }
    globalThis.location.hash = "#units";
  }
}

export function renderFabActionMenu(refs, store) {
  if (!refs.fabQuickAction || !refs.fabActionMenu) {
    return;
  }
  const state = store.getState();
  const items = Array.isArray(state.context?.navigation_items) ? state.context.navigation_items : [];
  const canUse = (id) => Boolean(items.find((item) => item.id === id && !item.is_read_only));
  const actions = [];

  if (canUse("units")) {
    actions.push(createEl("button", {
      type: "button",
      className: "fab-action-menu-item",
      text: t("topbar.action_record_payment"),
      onClick: () => {
        refs.fabActionPopover?.hidePopover?.();
        triggerQuickPayment(store);
      },
    }));
  }
  if (canUse("common_charges") || canUse("ingestion")) {
    actions.push(createEl("button", {
      type: "button",
      className: "fab-action-menu-item",
      text: t("topbar.action_new_expense"),
      onClick: () => {
        refs.fabActionPopover?.hidePopover?.();
        try {
          globalThis.sessionStorage?.setItem(PENDING_EXPENSE_CREATE_KEY, "1");
        } catch {
          // Ignore sessionStorage restrictions.
        }
        const expenseRoute = "#common-charges?tab=expenses";
        if (globalThis.location.hash === expenseRoute) {
          globalThis.window?.dispatchEvent(new globalThis.CustomEvent("expenseCreateRequested"));
        } else {
          globalThis.location.hash = expenseRoute;
        }
      },
    }));
  }
  if (canUse("ingestion")) {
    actions.push(createEl("button", {
      type: "button",
      className: "fab-action-menu-item",
      text: t("topbar.action_scan_bill"),
      onClick: () => {
        refs.fabActionPopover?.hidePopover?.();
        globalThis.location.hash = "#ingestion";
      },
    }));
  }
  setChildren(refs.fabActionMenu, actions);
  refs.fabQuickAction.hidden = actions.length === 0;
}
