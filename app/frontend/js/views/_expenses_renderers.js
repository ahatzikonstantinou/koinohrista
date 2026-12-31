import { ApiError, createPayment, withButtonLock } from "../core/api.js";
import { formatLocalizedDate, getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay, parseDecimalInput } from "../utils.js";
import { collectionModeLabel, methodLabel } from "./_building_profiles_helpers.js";

const PAYMENT_METHODS = ["bank_transfer", "cash", "card", "standing_order", "check", "sepa", "other"];

function todayIsoDate() { return new Date().toISOString().slice(0, 10); }
function toMinor(value) { return Math.round(Number(value || 0) * 100); }

export function getOpenStandaloneAllocations(item) {
  if (!item || item.status !== "issued" || item.collection_mode !== "standalone") return [];
  const allocs = Array.isArray(item.allocations) ? item.allocations : [];
  return allocs.filter((a) =>
    a.collection_mode === "standalone"
    && a.balance_due !== null
    && a.balance_due !== undefined
    && Number(a.balance_due) > 0,
  );
}

export const FILTER_KEYS = ["all", "common", "specific", "future", "unpaid_provider"];

export function filterItems(items, activeFilters) {
  if (!Array.isArray(items)) return [];
  if (activeFilters.size === FILTER_KEYS.length - 1) return items;
  return items.filter((item) =>
    (activeFilters.has("common") && item.collection_mode === "common_charges")
    || (activeFilters.has("specific") && item.collection_mode === "standalone")
    || (activeFilters.has("future") && item.is_future)
    || (activeFilters.has("unpaid_provider") && item.status !== "void" && Number(item.provider_balance_due) > 0),
  );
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

function buildAllocationList(item, lang) {
  return createEl("ul", { className: "expense-allocation-list", role: "list" }, item.allocations.map((allocation) => {
    const currency = allocation.currency || item.base_currency || "EUR";
    const hasBalance = allocation.collection_mode === "standalone" && allocation.balance_due != null;
    return createEl("li", { className: "expense-allocation-row", "data-expense-allocation-uuid": allocation.public_uuid }, [
      createEl("div", { className: "expense-allocation-unit" }, [
        createEl("div", { className: "expense-allocation-apartment" }, [
          createEl("strong", { text: allocation.apartment_name }),
          " ",
          createEl("span", {
            className: "expense-allocation-share num",
            text: t("expenses.allocation_share", { pct: formatDecimalDisplay(allocation.share_pct, lang, { decimals: 2 }) }),
          }),
        ]),
        allocation.payer_name ? createEl("div", { className: "text-secondary", text: allocation.payer_name }) : null,
      ]),
      createEl("div", { className: "expense-allocation-values" }, [
        createEl("strong", { className: "num", text: formatCurrency(allocation.amount_due, currency, lang) }),
        hasBalance ? createEl("div", { className: "text-secondary" }, [
          `${t("reports.kpi_balance")} `,
          createEl("span", { className: "num", text: formatCurrency(allocation.balance_due, currency, lang) }),
        ]) : null,
      ]),
    ]);
  }));
}

function openAllocationDialog(dialogHost, item, lang) {
  const label = t("expenses.col_allocations");
  const dialog = createEl("dialog", { className: "dialog expense-allocations", "aria-label": label }, [
    createEl("div", { className: "dialog-header" }, [
      createEl("div", { className: "expense-allocation-heading" }, [
        createEl("h2", { className: "dialog-title", text: label }),
        createEl("p", { className: "text-secondary", text: item.title }),
      ]),
      createEl("button", { type: "button", className: "btn btn-ghost btn-icon", "data-dialog-close": true, "aria-label": t("actions.close"), text: "×" }),
    ]),
    createEl("div", { className: "dialog-body" }, [buildAllocationList(item, lang)]),
    createEl("div", { className: "dialog-footer" }, [
      createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.close") }),
    ]),
  ]);
  dialogHost.append(dialog);
  setupDialog(dialog, { onClose: () => dialog.remove() });
  openDialog(dialog);
}

export function buildExpensesTable(items, lang, { dialogHost, onEdit, onSplit, onUploadReceipt, onDelete, onEditOil, onRecordPayment, showActions = true }) {
  const rows = items.map((item) => {
    const currency = item.base_currency || "EUR";
    const metaParts = [item.apartment_name, item.allocation_profile_name].filter(Boolean);
    const titleCellChildren = [createEl("strong", { text: item.title })];
    if (metaParts.length) titleCellChildren.push(createEl("div", { className: "text-xs text-muted", text: metaParts.join(" · ") }));
    const modeLabel = collectionModeLabel(item.collection_mode);
    const modeChildren = [createEl("div", { text: modeLabel })];
    if (item.allocation_method) {
      modeChildren.push(createEl("div", { className: "text-xs text-muted", text: item.allocation_method === "manual"
        ? t("expenses.manual_allocation") : methodLabel(item.allocation_method) }));
    }
    const dateLabel = item.is_future ? t("expenses.status_future") : formatLocalizedDate(item.bill_date, lang);
    const payerKey = `ingestion.payer_${item.payer_responsibility}`;
    const payerLabel = t(payerKey) === payerKey ? item.payer_responsibility : t(payerKey);
    const amountChildren = [createEl("strong", { className: "num", text: formatCurrency(item.amount_base, currency, lang) })];
    if (item.allocations?.length) {
      amountChildren.push(createEl("button", {
        type: "button", className: "btn btn-ghost btn-sm expense-allocation-trigger",
        "aria-haspopup": "dialog", "aria-label": `${t("expenses.col_allocations")} · ${item.title}`,
        onClick: () => openAllocationDialog(dialogHost, item, lang),
      }, [createEl("span", { "aria-hidden": true }), t("expenses.col_allocations")]));
    }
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
      const openAllocs = getOpenStandaloneAllocations(item);
      if (openAllocs.length > 0 && typeof onRecordPayment === "function") {
        actionBtns.push(createEl("button", {
          type: "button", className: "btn btn-primary btn-sm", "data-action": "record-expense-payment",
          text: t("finance_v2.expense_record_payment_action"), onClick: () => onRecordPayment(item),
        }));
      }
      actionBtns.push(
        createEl("button", { type: "button", className: "btn btn-secondary btn-sm", text: t("expenses.action_edit"), onClick: () => onEdit(item) }),
        ...(item.allocation_method === "manual" ? [] : [createEl("button", { type: "button", className: "btn btn-secondary btn-sm", text: t("expenses.action_split"), onClick: () => onSplit(item) })]),
        createEl("button", { type: "button", className: "btn btn-secondary btn-sm", text: t("expenses.action_upload_receipt"), onClick: () => onUploadReceipt(item) }),
        createEl("button", { type: "button", className: "btn btn-danger btn-sm", text: t("expenses.action_delete"), onClick: () => onDelete(item) }),
      );
      if (item.oil_settlement_uuid && ["oil_move_in", "oil_move_out"].includes(item.origin_type)) actionBtns.push(createEl("button", {
        type: "button", className: "btn btn-secondary btn-sm", text: t("expenses.action_edit_oil_settlement"), onClick: () => onEditOil(item),
      }));
    }
    return createEl("tr", { "data-expense-uuid": item.public_uuid, "data-collection-mode": item.collection_mode }, [
      createEl("td", { "data-label": t("expenses.col_title") }, titleCellChildren),
      createEl("td", { "data-label": t("expenses.collection_mode") }, modeChildren),
      createEl("td", { "data-label": t("expenses.col_amount") }, [createEl("div", { className: "expense-amount" }, amountChildren)]),
      createEl("td", { "data-label": t("expenses.col_date"), text: dateLabel }),
      createEl("td", { "data-label": t("expenses.col_payer"), text: payerLabel }),
      createEl("td", { "data-label": t("expenses.col_status") }, [buildStatusBadges(item)]),
      ...(showActions ? [createEl("td", { "data-label": t("expenses.col_actions") }, [createEl("div", { className: "cluster" }, actionBtns)])] : []),
    ]);
  });
  const headerLabels = [
    t("expenses.col_title"),
    t("expenses.collection_mode"),
    t("expenses.col_amount"),
    t("expenses.col_date"),
    t("expenses.col_payer"),
    t("expenses.col_status"),
    ...(showActions ? [t("expenses.col_actions")] : []),
  ];
  return createEl("div", { className: "data-table-wrap" }, [createEl("table", { className: "data-table", "data-guide-id": "expenses-table" }, [
    createEl("thead", {}, [createEl("tr", {}, headerLabels.map((label) => createEl("th", { text: label })))]),
    createEl("tbody", {}, rows),
  ])]);
}

function fieldGroup(label, control) {
  return createEl("label", { className: "field" }, [
    createEl("span", { className: "field-label", text: label }),
    control,
  ]);
}

export function openExpensePaymentDialog({ dialogHost, buildingUuid, item, onSaved }) {
  const openAllocs = getOpenStandaloneAllocations(item);
  if (!openAllocs.length) {
    showToast(t("finance_v2.expense_payment_no_open_allocations"), { variant: "warning" });
    return;
  }
  const lang = getLanguage();
  const error = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const allocLabel = (alloc) => {
    const cur = alloc.currency || item.base_currency || "EUR";
    const prefix = alloc.apartment_name ? `${alloc.apartment_name} · ` : "";
    return `${prefix}${alloc.payer_name} · ${formatCurrency(alloc.balance_due, cur, lang)}`;
  };
  const allocSelect = createEl("select", { className: "input", "data-field": "expense-payment-allocation", disabled: openAllocs.length === 1 });
  for (const alloc of openAllocs) {
    allocSelect.appendChild(createEl("option", { value: alloc.public_uuid, text: allocLabel(alloc) }));
  }
  const initialAlloc = openAllocs[0];
  const initialCurrency = initialAlloc.currency || item.base_currency || "EUR";
  const amountInput = createEl("input", {
    type: "text", className: "input", inputmode: "decimal", required: true, autocomplete: "off",
    "data-currency": initialCurrency, "data-field": "expense-payment-amount",
    value: formatDecimalDisplay(initialAlloc.balance_due, lang, { useGrouping: false }),
  });
  const dateInput = createEl("input", {
    type: "date", className: "input", required: true, "data-field": "expense-payment-date", value: todayIsoDate(),
  });
  const methodSelect = createEl("select", { className: "input", "data-field": "expense-payment-method" });
  for (const value of PAYMENT_METHODS) {
    const opt = createEl("option", { value, text: t(`quick_payment.method_${value}`) });
    opt.selected = value === "bank_transfer";
    methodSelect.appendChild(opt);
  }
  const notesInput = createEl("input", { type: "text", className: "input", maxlength: "500", "data-field": "expense-payment-notes" });
  allocSelect.addEventListener("change", () => {
    const chosen = openAllocs.find((a) => a.public_uuid === allocSelect.value);
    if (!chosen) return;
    amountInput.dataset.currency = chosen.currency || item.base_currency || "EUR";
    amountInput.value = formatDecimalDisplay(chosen.balance_due, lang, { useGrouping: false });
  });

  const submitBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("finance_v2.receipt_confirm_action") });
  const form = createEl("form", { className: "stack", "data-form": "expense-linked-payment" }, [
    error,
    createEl("p", { className: "text-sm text-muted", text: item.title }),
    fieldGroup(t("finance_v2.expense_payment_allocation_label"), allocSelect),
    createEl("div", { className: "form-grid-2" }, [
      fieldGroup(t("payments.field_amount"), amountInput),
      fieldGroup(t("payments.field_payment_date"), dateInput),
    ]),
    fieldGroup(t("payments.field_payment_method"), methodSelect),
    fieldGroup(t("payments.field_notes"), notesInput),
    createEl("div", { className: "dialog-footer" }, [
      createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }),
      submitBtn,
    ]),
  ]);
  const dialog = createEl("dialog", { className: "dialog", "aria-label": t("finance_v2.expense_record_payment_title") }, [
    createEl("div", { className: "dialog-header" }, [
      createEl("h2", { className: "dialog-title", text: t("finance_v2.expense_record_payment_title") }),
      createEl("button", { type: "button", className: "btn btn-ghost", "data-dialog-close": true, "aria-label": t("actions.close"), text: "×" }),
    ]),
    form,
  ]);
  setChildren(dialogHost, [dialog]);
  setupDialog(dialog);

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    error.hidden = true;
    const chosen = openAllocs.find((a) => a.public_uuid === allocSelect.value);
    const parsedRaw = parseDecimalInput(amountInput.value);
    const parsed = parsedRaw !== null && Number.isFinite(Number(parsedRaw)) && Number(parsedRaw) > 0 ? Number(parsedRaw) : null;
    if (!chosen || parsed === null || !dateInput.value) {
      error.textContent = t("quick_payment.invalid_amount");
      error.hidden = false;
      return;
    }
    const allocCurrency = chosen.currency || item.base_currency || "EUR";
    if (toMinor(parsed) > toMinor(chosen.balance_due)) {
      error.textContent = t("finance_v2.error_amount_exceeds_balance", {
        balance: formatCurrency(chosen.balance_due, allocCurrency, lang),
      });
      error.hidden = false;
      return;
    }
    void withButtonLock(submitBtn, async () => {
      try {
        await createPayment({
          building_uuid: buildingUuid,
          apartment_uuid: chosen.apartment_uuid || item.apartment_uuid || null,
          lease_payer_uuid: chosen.lease_payer_uuid || null,
          unit_owner_uuid: chosen.unit_owner_uuid || null,
          amount_base: parsed.toFixed(2),
          currency: allocCurrency,
          payment_date: dateInput.value,
          payment_method: methodSelect.value,
          target_type: "specific_bill",
          target_uuid: chosen.public_uuid,
          notes: notesInput.value.trim() || null,
        });
        closeDialog(dialog);
        showToast(t("payments.created_toast", { amount: formatCurrency(parsed, allocCurrency, lang) }), { variant: "success" });
        await onSaved?.();
      } catch (failure) {
        error.textContent = failure instanceof ApiError ? failure.userMessage : t("errors.unknown_error");
        error.hidden = false;
      }
    });
  });
  openDialog(dialog);
}
