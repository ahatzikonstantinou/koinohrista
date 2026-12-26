import { formatLocalizedDate, t } from "../core/i18n.js";
import { createEl } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay } from "../utils.js";

export const FILTER_KEYS = ["all", "common", "specific", "future", "unpaid_provider"];

export function filterItems(items, activeFilter) {
  if (!Array.isArray(items)) return [];
  switch (activeFilter) {
    case "common":
      return items.filter((item) => item.collection_mode === "common_charges");
    case "specific":
      return items.filter((item) => item.collection_mode === "standalone");
    case "future":
      return items.filter((item) => Boolean(item.is_future));
    case "unpaid_provider":
      return items.filter((item) => item.status !== "void" && item.provider_payment_status !== "paid");
    default:
      return items;
  }
}

export function buildFilterCountLabel(vm, key) {
  const baseLabel = t(`expenses.filter_${key}`);
  if (key === "future" && Number(vm.future_count) > 0) return `${baseLabel} (${vm.future_count})`;
  if (key === "unpaid_provider" && Number(vm.unpaid_provider_count) > 0) return `${baseLabel} (${vm.unpaid_provider_count})`;
  return baseLabel;
}

function resolveProviderStatusBadge(item) {
  if (item.is_future) {
    return { className: "badge badge-info", label: t("expenses.status_future") };
  }
  if (item.provider_payment_status === "paid") {
    return { className: "badge badge-success", label: t("expenses.status_provider_paid") };
  }
  if (item.provider_payment_status === "partially_paid") {
    return { className: "badge badge-warning", label: t("common_charges.status_partial") };
  }
  return { className: "badge badge-warning", label: t("expenses.status_provider_unpaid") };
}

function buildStatusBadges(item) {
  const badges = [];
  const providerStatus = resolveProviderStatusBadge(item);
  badges.push(createEl("span", {
    className: providerStatus.className,
    "aria-label": t("finance_v2.aria_status_badge", { status: providerStatus.label }),
    text: providerStatus.label,
  }));
  const lifecycleLabel = item.status === "draft"
    ? t("finance_v2.advance_status_draft")
    : t("finance_v2.advance_status_issued");
  badges.push(createEl("span", {
    className: item.status === "draft" ? "badge badge-neutral" : "badge badge-info",
    text: lifecycleLabel,
  }));
  badges.push(createEl("span", {
    className: item.entry_direction === "refund" ? "badge badge-info" : "badge badge-neutral",
    text: t(item.entry_direction === "refund" ? "expenses.entry_direction_refund" : "expenses.entry_direction_charge"),
  }));
  if (item.manual_override) badges.push(createEl("span", { className: "badge badge-warning", text: t("expenses.manual_override_badge") }));
  if (item.desync_warning) badges.push(createEl("span", { className: "badge badge-danger", text: t("expenses.desync_warning") }));
  return createEl("div", { className: "cluster" }, badges);
}

function isOilLinkedExpense(item) {
  return ["oil_purchase", "oil_move_in", "oil_move_out"].includes(item.origin_type);
}

function buildAllocationCell(item, lang) {
  const expense_allocations = Array.isArray(item.allocations) ? item.allocations : [];
  if (!expense_allocations.length) return createEl("span", { className: "text-xs text-muted", text: t("expenses.no_allocations") });
  return createEl("div", { className: "stack text-sm" }, expense_allocations.map((allocation) => {
    const currency = allocation.currency || item.base_currency || "EUR";
    const isStandalone = allocation.collection_mode === "standalone";
    const hasOpenBalance = isStandalone && allocation.balance_due !== null && allocation.balance_due !== undefined && Number(allocation.balance_due) > 0;
    const rightChildren = [createEl("span", { className: "num", text: formatCurrency(allocation.amount_due, currency, lang) })];
    if (hasOpenBalance) {
      rightChildren.push(createEl("span", {
        className: "text-xs text-muted num",
        text: `${t("reports.kpi_balance")}: ${formatCurrency(allocation.balance_due, currency, lang)}`,
      }));
    }
    return createEl("div", { className: "cluster-between", "data-expense-allocation-uuid": allocation.public_uuid }, [
      createEl("span", {}, [
        createEl("strong", { text: allocation.payer_name }),
        createEl("span", { className: "text-xs text-muted", text: ` · ${t("expenses.allocation_share", { pct: formatDecimalDisplay(allocation.share_pct, lang, { decimals: 2 }) })}` }),
      ]),
      createEl("div", { className: "stack-xs" }, rightChildren),
    ]);
  }));
}

export function buildExpensesTable(items, lang, { onEdit, onSplit, onUploadReceipt, onDelete, onEditOil }) {
  const rows = items.map((item) => {
    const currency = item.base_currency || "EUR";
    const metaParts = [item.apartment_name, item.allocation_profile_name].filter(Boolean);
    const titleCellChildren = [createEl("strong", { text: item.title })];
    if (metaParts.length) titleCellChildren.push(createEl("div", { className: "text-xs text-muted", text: metaParts.join(" · ") }));
    const modeLabel = item.collection_mode === "standalone"
      ? t("finance_v2.collection_mode_standalone")
      : t("finance_v2.collection_mode_monthly");
    const modeChildren = [createEl("div", { text: modeLabel })];
    if (item.allocation_method) {
      modeChildren.push(createEl("div", { className: "text-xs text-muted", text: item.allocation_method }));
    }
    const dateLabel = item.is_future ? t("expenses.status_future") : formatLocalizedDate(item.bill_date, lang);
    const payerKey = `ingestion.payer_${item.payer_responsibility}`;
    const payerLabel = t(payerKey) === payerKey ? item.payer_responsibility : t(payerKey);
    const amountChildren = [createEl("strong", { className: "num", text: formatCurrency(item.amount_base, currency, lang) })];
    if (item.status !== "void" && Number(item.provider_balance_due || 0) > 0) {
      amountChildren.push(createEl("div", {
        className: "text-xs text-muted num",
        text: `${t("finance_v2.provider_remaining_label")}: ${formatCurrency(item.provider_balance_due, currency, lang)}`,
      }));
    }
    const actionBtns = [];
    if (item.has_receipt && item.receipt_download_url) actionBtns.push(createEl("a", {
      className: "btn btn-secondary btn-sm", href: item.receipt_download_url, target: "_blank", rel: "noopener", text: t("expenses.action_view_receipt"),
    }));
    if (item.can_write) {
      actionBtns.push(
        createEl("button", { type: "button", className: "btn btn-secondary btn-sm", text: t("expenses.action_edit"), onClick: () => onEdit(item) }),
        createEl("button", { type: "button", className: "btn btn-secondary btn-sm", text: t("expenses.action_split"), onClick: () => onSplit(item) }),
        createEl("button", { type: "button", className: "btn btn-secondary btn-sm", text: t("expenses.action_upload_receipt"), onClick: () => onUploadReceipt(item) }),
        createEl("button", { type: "button", className: "btn btn-danger btn-sm", text: t("expenses.action_delete"), onClick: () => onDelete(item) }),
      );
      if (isOilLinkedExpense(item)) actionBtns.push(createEl("button", {
        type: "button", className: "btn btn-secondary btn-sm", text: t("expenses.action_edit_oil_settlement"), onClick: () => onEditOil(item),
      }));
    }
    return createEl("tr", { "data-expense-uuid": item.public_uuid, "data-collection-mode": item.collection_mode }, [
      createEl("td", { "data-label": t("expenses.col_title") }, titleCellChildren),
      createEl("td", { "data-label": t("finance_v2.collection_mode_label") }, modeChildren),
      createEl("td", { "data-label": t("expenses.col_amount") }, amountChildren),
      createEl("td", { "data-label": t("expenses.col_date"), text: dateLabel }),
      createEl("td", { "data-label": t("expenses.col_payer"), text: payerLabel }),
      createEl("td", { "data-label": t("expenses.col_allocations") }, [buildAllocationCell(item, lang)]),
      createEl("td", { "data-label": t("expenses.col_status") }, [buildStatusBadges(item)]),
      createEl("td", { "data-label": t("expenses.col_actions") }, [actionBtns.length ? createEl("div", { className: "cluster" }, actionBtns) : createEl("span", { className: "text-xs text-muted", text: t("expenses.no_allocations") })]),
    ]);
  });
  const headerLabels = [
    t("expenses.col_title"),
    t("finance_v2.collection_mode_label"),
    t("expenses.col_amount"),
    t("expenses.col_date"),
    t("expenses.col_payer"),
    t("expenses.col_allocations"),
    t("expenses.col_status"),
    t("expenses.col_actions"),
  ];
  return createEl("div", { className: "data-table-wrap" }, [createEl("table", { className: "data-table", "data-guide-id": "expenses-table" }, [
    createEl("thead", {}, [createEl("tr", {}, headerLabels.map((label) => createEl("th", { text: label })))]),
    createEl("tbody", {}, rows),
  ])]);
}
