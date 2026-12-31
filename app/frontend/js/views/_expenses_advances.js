/**
 * Koinohrista v2 — Earmarked Advances Section & Native `<dialog>` Workflows.
 * Covers draft create/edit, issue, partial/full earmarked collection, purchase + settlement preview/commit,
 * and cancellation under `/api/v2/expenses/advances*`.
 * Strictly uses `type="text" inputmode="decimal"` + `parseDecimalInput()` and zero `data-guide-id` inside `<dialog>`.
 */

import {
  ApiError,
  createAdvanceRequest,
  deleteAdvanceRequest,
  fetchExpenses,
  issueAdvanceRequest,
  recordAdvanceCollection,
  updateAdvanceRequest,
  withButtonLock,
} from "../core/api.js";
import { formatLocalizedDate, getLanguage, t } from "../core/i18n.js";
import { createEl, openDialog, setChildren, showToast } from "../core/ui_primitives.js";
import { createTableWithViewToggle } from "../core/view_mode_toggle.js";
import { formatCurrency, formatDecimalDisplay, parseDecimalInput } from "../utils.js";
import { openAdvanceCancelDialog, openAdvancePurchaseSettleDialog, withOwnerConfirmation } from "./_expenses_advances_settle.js";

const STATUS_FILTERS = [
  { key: "", labelKey: "finance_v2.filter_all" },
  { key: "draft", labelKey: "finance_v2.advance_status_draft" },
  { key: "issued", labelKey: "finance_v2.advance_status_issued" },
  { key: "settled", labelKey: "finance_v2.advance_status_settled" },
  { key: "cancelled", labelKey: "finance_v2.advance_status_cancelled" },
];

function advanceStatusLabel(req) {
  if (req.status === "issued" && Number(req.total_collected || 0) > 0 && Number(req.total_remaining_requested || 0) > 0) {
    return t("finance_v2.advance_status_partially_collected");
  }
  const key = `finance_v2.advance_status_${req.status}`;
  return t(key) === key ? req.status : t(key);
}

function mountDialog(dialogHost, ariaLabel, buildContent) {
  const dialog = createEl("dialog", { className: "modal", "aria-label": ariaLabel });
  const close = () => {
    if (dialog.open) dialog.close();
    dialog.remove();
  };
  dialog.addEventListener("close", () => dialog.remove());
  dialog.addEventListener("cancel", () => dialog.remove());
  setChildren(dialog, [buildContent(close)]);
  setChildren(dialogHost, [dialog]);
  openDialog(dialog);
}

export async function openAdvanceDraftDialog({ dialogHost, buildingUuid, allAdvances, item = null, onSaved }) {
  const lang = getLanguage();
  let expenses;
  try {
    const vm = await fetchExpenses({ buildingUuid, scope: "all", collectionMode: "standalone", status: "draft" });
    const reserved = new Set(allAdvances.filter((req) => req.public_uuid !== item?.public_uuid)
      .map((req) => req.expense_bill_uuid));
    expenses = vm.items.filter((bill) =>
      bill.bill_date == null && bill.silo === "building" && bill.entry_direction === "charge" &&
      bill.currency_original === vm.base_currency && bill.base_currency === vm.base_currency &&
      (bill.apartment_uuid || bill.allocation_profile_uuid || bill.manual_amounts) && bill.allocation_method !== "submeter" &&
      !bill.allocations?.length && !reserved.has(bill.public_uuid));
  } catch (err) {
    showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
    return;
  }
  if (!dialogHost.isConnected) return;
  mountDialog(dialogHost, t("finance_v2.aria_advance_dialog"), (close) => {
    const errorBox = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
    const titleInput = createEl("input", { type: "text", className: "input", required: true, maxlength: "200", value: item?.title || "", "data-field": "title" });
    const expenseSelect = createEl("select", { className: "input", required: true, "data-field": "expense_bill_uuid" }, [
      createEl("option", { value: "", text: t("finance_v2.advance_select_expense") }),
      ...expenses.map((bill) => createEl("option", {
        value: bill.public_uuid, selected: bill.public_uuid === item?.expense_bill_uuid,
        text: `${bill.title} · ${bill.billing_month}/${bill.billing_year} · ${formatCurrency(bill.amount_base, bill.base_currency, lang)}`,
      })),
    ]);
    const allocationInfo = createEl("span", { className: "text-sm text-muted" });
    const amountInput = createEl("input", {
      type: "text", inputmode: "decimal", className: "input", required: true, autocomplete: "off",
      value: item ? formatDecimalDisplay(item.total_requested, lang, { decimals: 2, useGrouping: false }) : "", "data-field": "total_requested",
    });
    const dueInput = createEl("input", { type: "date", className: "input", value: item?.due_date || "", "data-field": "due_date" });
    const notesInput = createEl("input", { type: "text", className: "input", maxlength: "1000", value: item?.notes || "", "data-field": "notes" });
    const submitBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("actions.save"), disabled: !expenses.length });
    const syncExpense = (fillDefaults) => {
      const bill = expenses.find((expense) => expense.public_uuid === expenseSelect.value);
      allocationInfo.textContent = bill
        ? [bill.apartment_name || bill.allocation_profile_name || t("expenses.manual_allocation"), bill.payer_responsibility === "shared"
          ? t("finance_v2.advance_shared") : t(`payments.payer_type_${bill.payer_responsibility}`)].join(" · ")
        : t("finance_v2.advance_invalid_expense");
      if (!fillDefaults || !bill) return;
      titleInput.value = bill.title;
      amountInput.value = formatDecimalDisplay(bill.amount_base, lang, { decimals: 2, useGrouping: false });
      dueInput.value = bill.due_date || "";
    };
    syncExpense(false);
    expenseSelect.addEventListener("change", () => syncExpense(true));

    return createEl("form", {
      className: "stack",
      "data-form": "advance-draft",
      onSubmit: async (ev) => {
        ev.preventDefault();
        errorBox.hidden = true;
        const parsed = parseDecimalInput(amountInput.value);
        if (!parsed || Number(parsed) <= 0) {
          errorBox.hidden = false;
          errorBox.textContent = t("finance_v2.validation_positive_amount");
          return;
        }
        const payload = {
          title: titleInput.value.trim(),
          expense_bill_uuid: expenseSelect.value,
          total_requested: parsed,
          due_date: dueInput.value || null,
          notes: notesInput.value.trim() || null,
        };
        await withButtonLock(submitBtn, async () => {
          try {
            if (item) {
              await updateAdvanceRequest(item.public_uuid, payload);
            } else {
              await createAdvanceRequest({ building_uuid: buildingUuid, ...payload });
            }
            showToast(t("finance_v2.advance_saved_toast"), { variant: "success" });
            close();
            await onSaved?.();
          } catch (err) {
            errorBox.hidden = false;
            errorBox.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
          }
        });
      },
    }, [
      createEl("div", { className: "cluster-between" }, [
        createEl("h2", { className: "section-title", text: item ? t("finance_v2.advance_edit_title") : t("finance_v2.advance_add_btn") }),
        createEl("button", { type: "button", className: "btn btn-ghost btn-sm", "aria-label": t("actions.close"), text: "×", onClick: close }),
      ]),
      errorBox,
      createEl("label", { className: "stack" }, [
        createEl("span", { className: "text-sm", text: t("finance_v2.advance_future_expense") }), expenseSelect, allocationInfo,
      ]),
      createEl("div", { className: "grid-2" }, [
        createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("expenses.field_title") }), titleInput]),
        createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("finance_v2.advance_requested_total") }), amountInput]),
      ]),
      createEl("div", { className: "grid-2" }, [
        createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("finance_v2.advance_due_date_label") }), dueInput]),
        createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("reserve_fund.notes_label") }), notesInput]),
      ]),
      createEl("div", { className: "dialog-footer" }, [
        submitBtn,
        createEl("button", { type: "button", className: "btn btn-secondary", text: t("actions.cancel"), onClick: close }),
      ]),
    ]);
  });
}

function openAdvanceCollectionDialog({ dialogHost, req, onSaved }) {
  const lang = getLanguage();
  const today = new Date().toISOString().slice(0, 10);
  const openCommitments = (req.commitments || []).filter((c) => Number(c.remaining_requested || 0) > 0);
  if (!openCommitments.length) return;
  mountDialog(dialogHost, t("finance_v2.aria_advance_dialog"), (close) => {
    const errorBox = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
    const commitSelect = createEl("select", { className: "input", "data-field": "commitment_uuid" }, openCommitments.map((c) =>
      createEl("option", {
        value: c.public_uuid,
        text: `${c.apartment_name} · ${c.payer_name} (${formatCurrency(c.remaining_requested, c.currency, lang)})`,
      }),
    ));
    const amountInput = createEl("input", {
      type: "text", inputmode: "decimal", className: "input", required: true, autocomplete: "off",
      value: formatDecimalDisplay(openCommitments[0].remaining_requested, lang, { decimals: 2, useGrouping: false }), "data-field": "amount",
    });
    commitSelect.addEventListener("change", () => {
      const sel = openCommitments.find((c) => c.public_uuid === commitSelect.value);
      if (sel) amountInput.value = formatDecimalDisplay(sel.remaining_requested, lang, { decimals: 2, useGrouping: false });
    });
    const dateInput = createEl("input", { type: "date", className: "input", required: true, value: today, "data-field": "payment_date" });
    const notesInput = createEl("input", { type: "text", className: "input", maxlength: "500", "data-field": "notes" });
    const submitBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("finance_v2.receipt_confirm_action") });

    return createEl("form", {
      className: "stack",
      "data-form": "advance-collection",
      onSubmit: async (ev) => {
        ev.preventDefault();
        errorBox.hidden = true;
        const parsed = parseDecimalInput(amountInput.value);
        if (!parsed || Number(parsed) <= 0) {
          errorBox.hidden = false;
          errorBox.textContent = t("finance_v2.validation_positive_amount");
          return;
        }
        await withButtonLock(submitBtn, async () => {
          try {
            await recordAdvanceCollection(req.public_uuid, {
              commitment_uuid: commitSelect.value,
              amount: parsed,
              payment_date: dateInput.value || today,
              payment_method: "bank_transfer",
              notes: notesInput.value.trim() || null,
            });
            showToast(t("finance_v2.advance_collected_toast"), { variant: "success" });
            close();
            await onSaved?.();
          } catch (err) {
            errorBox.hidden = false;
            errorBox.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
          }
        });
      },
    }, [
      createEl("div", { className: "cluster-between" }, [
        createEl("h2", { className: "section-title", text: `${t("finance_v2.advance_collect_action")} — ${req.title}` }),
        createEl("button", { type: "button", className: "btn btn-ghost btn-sm", "aria-label": t("actions.close"), text: "×", onClick: close }),
      ]),
      errorBox,
      createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("payments.col_payer") }), commitSelect]),
      createEl("div", { className: "grid-2" }, [
        createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("payments.field_amount") }), amountInput]),
        createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("payments.field_payment_date") }), dateInput]),
      ]),
      createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("payments.field_notes") }), notesInput]),
      createEl("div", { className: "dialog-footer" }, [
        submitBtn,
        createEl("button", { type: "button", className: "btn btn-secondary", text: t("actions.cancel"), onClick: close }),
      ]),
    ]);
  });
}

export function renderAdvancesSection({
  advances,
  statusFilter,
  onStatusFilter,
  allAdvances,
  respFilter = "",
  onRespFilter,
  scopeControls = [],
  canWriteBuilding,
  buildingUuid,
  onSaved,
  dialogHost,
}) {
  const lang = getLanguage();
  const filterBtns = STATUS_FILTERS.map((s) =>
    createEl("button", {
      type: "button",
      className: "filter-pill",
      "aria-pressed": String(statusFilter === s.key),
      "data-advance-status-filter": s.key || "all",
      text: t(s.labelKey),
      onClick: () => onStatusFilter(s.key),
    }),
  );
  const respSelect = createEl("select", {
    className: "input-sm",
    "aria-label": t("expenses.field_payer_responsibility"),
    "data-filter": "advance_payer_responsibility",
    onChange: (ev) => onRespFilter?.(ev.target.value || ""),
  }, [
    createEl("option", { value: "", selected: respFilter === "", text: t("finance_v2.filter_all") }),
    createEl("option", { value: "tenant", selected: respFilter === "tenant", text: t("payments.payer_type_tenant") }),
    createEl("option", { value: "owner", selected: respFilter === "owner", text: t("payments.payer_type_owner") }),
    createEl("option", { value: "shared", selected: respFilter === "shared", text: t("finance_v2.advance_shared") }),
  ]);
  const toolbar = createEl("section", { className: "card filter-toolbar", "data-guide-id": "advances-filters" }, [
    createEl("div", { className: "filter-pills" }, filterBtns),
    createEl("div", { className: "cluster" }, [
      createEl("label", { className: "filter-select-group" }, [
        createEl("span", { text: t("expenses.field_payer_responsibility") }),
        respSelect,
      ]),
      ...scopeControls,
    ]),
  ]);

  if (!Array.isArray(advances) || !advances.length) {
    return createEl("div", { className: "stack" }, [
      toolbar,
      createEl("div", { className: "card empty-state" }, [
        createEl("p", { className: "text-muted", text: t("finance_v2.advance_empty_state") }),
      ]),
    ]);
  }

  const headers = [
    t("expenses.col_title"), t("finance_v2.advance_requested_total"),
    t("finance_v2.advance_collected_total"), t("finance_v2.advance_remaining_total"),
    t("expenses.col_status"), t("expenses.col_actions"),
  ];

  const rows = advances.map((req) => {
    const actions = [];
    if (canWriteBuilding && req.status === "draft") {
      actions.push(
        createEl("button", {
          type: "button", className: "btn btn-primary btn-sm", "data-action": "issue-advance",
          text: t("finance_v2.advance_issue_action"),
          onClick: async (ev) => {
            await withButtonLock(ev.currentTarget, async () => {
              try {
                const issued = await withOwnerConfirmation(
                  (payload) => issueAdvanceRequest(req.public_uuid, payload), {},
                );
                if (!issued) return;
                showToast(t("finance_v2.advance_issued_toast"), { variant: "success" });
                await onSaved?.();
              } catch (err) {
                showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
              }
            });
          },
        }),
        createEl("button", {
          type: "button", className: "btn btn-secondary btn-sm", "data-action": "edit-advance",
          text: t("actions.edit"),
          onClick: () => openAdvanceDraftDialog({ dialogHost, buildingUuid, allAdvances, item: req, onSaved }),
        }),
      );
    }
    const missingBreakdown = req.status === "issued" && !req.commitments?.length;
    if (canWriteBuilding && req.status === "issued" && !missingBreakdown) {
      if (Number(req.total_remaining_requested || 0) > 0) {
        actions.push(createEl("button", {
          type: "button", className: "btn btn-secondary btn-sm", "data-action": "collect-advance",
          text: t("finance_v2.advance_collect_action"),
          onClick: () => openAdvanceCollectionDialog({ dialogHost, req, onSaved }),
        }));
      }
      actions.push(createEl("button", {
        type: "button", className: "btn btn-primary btn-sm", "data-action": "settle-advance",
        text: t("finance_v2.advance_purchase_action"),
        onClick: () => openAdvancePurchaseSettleDialog({ dialogHost, req, onSaved }),
      }));
    }
    if (canWriteBuilding && !missingBreakdown && (req.status === "draft" || req.status === "issued")) {
      actions.push(createEl("button", {
        type: "button", className: "btn btn-danger btn-sm", "data-action": "cancel-advance",
        text: t("finance_v2.advance_cancel_action"),
        onClick: () => openAdvanceCancelDialog({ dialogHost, req, onSaved }),
      }));
    }

    if (canWriteBuilding && req.can_delete) {
      actions.push(createEl("button", {
        type: "button", className: "btn btn-danger btn-sm", "data-action": "delete-advance",
        text: t("actions.delete"),
        onClick: (ev) => {
          if (!window.confirm(t("finance_v2.advance_delete_confirm", { title: req.title }))) return;
          return withButtonLock(ev.currentTarget, async () => {
            try {
              await deleteAdvanceRequest(req.public_uuid);
              showToast(t("finance_v2.advance_deleted_toast"), { variant: "success" });
              await onSaved?.();
            } catch (err) {
              showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
            }
          });
        },
      }));
    }

    const commitDetails = (req.commitments || []).length
      ? createEl("details", { className: "disclosure" }, [
          createEl("summary", { className: "text-xs", text: t("finance_v2.advance_commitments_summary", { count: req.commitments.length }) }),
          createEl("div", { className: "stack-2xs" }, req.commitments.map((c) =>
            createEl("span", {
              className: "text-xs",
              text: `${c.apartment_name} · ${c.payer_name}: ${formatCurrency(c.collected_amount, c.currency, lang)} / ${formatCurrency(c.requested_amount, c.currency, lang)}`,
            }),
          )),
        ])
      : null;

    return createEl("tr", { "data-advance-uuid": req.public_uuid }, [
      createEl("td", { "data-label": headers[0] }, [
        createEl("div", { className: "stack-2xs" }, [
          createEl("span", { text: req.title }),
          createEl("span", { className: "text-xs text-muted", text: [
            req.expense_bill_title || req.allocation_profile_name,
            req.due_date ? formatLocalizedDate(req.due_date, lang) : "",
          ].filter(Boolean).join(" · ") }),
          missingBreakdown && createEl("span", { className: "text-xs", text: t("finance_v2.advance_missing_breakdown") }),
          req.notes && createEl("span", { className: "text-xs text-muted", text: req.notes }),
          commitDetails,
        ]),
      ]),
      createEl("td", { "data-label": headers[1], className: "num", text: formatCurrency(req.total_requested, req.currency, lang) }),
      createEl("td", { "data-label": headers[2], className: "num", text: missingBreakdown ? "—" : formatCurrency(req.total_collected, req.currency, lang) }),
      createEl("td", { "data-label": headers[3], className: "num", text: missingBreakdown ? "—" : formatCurrency(req.total_remaining_requested, req.currency, lang) }),
      createEl("td", { "data-label": headers[4] }, [createEl("span", { className: "badge badge-neutral", text: advanceStatusLabel(req) })]),
      createEl("td", { "data-label": headers[5] }, actions.length ? [createEl("div", { className: "cluster" }, actions)] : []),
    ]);
  });

  const table = createEl("div", { className: "card table-wrap" }, [
    createEl("table", { className: "table table-responsive-cards" }, [
      createEl("thead", {}, [createEl("tr", {}, headers.map((h) => createEl("th", { text: h })))]),
      createEl("tbody", {}, rows),
    ]),
  ]);
  return createEl("div", { className: "stack" }, [
    toolbar,
    createTableWithViewToggle({
      tableKey: "expenses_advances",
      tableEl: table,
      guideId: "expenses-advances-density-toggle",
    }),
  ]);
}
