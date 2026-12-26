import { ApiError, generateIdempotencyKey, previewLeaseSettlement, recordLeaseDepositReceipt, terminateLease } from "../core/api.js";
import { formatLocalizedDate, getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, showToast } from "../core/ui_primitives.js";
import { formatCurrency, parseDecimalInput } from "../utils.js";
import { createBaseDialog } from "./_lease_modals.js";
import { makeField } from "./_lease_terms_fields.js";

const nonRentCategories = ["damages", "unpaid_utilities", "cleaning", "other"];
const label = (key, params) => t(`lease_settlement.${key}`, params);
const money = (amount, currency) => formatCurrency(amount, currency, getLanguage());
const button = (text, onClick, className = "btn btn-secondary") =>
  createEl("button", { type: "button", className, text, onClick });
const field = (key, input) => makeField(input.id, label(key), input);

function amountInput(id, currency) {
  return createEl("input", { id, type: "text", inputmode: "decimal", dataset: { currency }, required: true });
}

function positiveAmount(input) {
  const amount = parseDecimalInput(input.value);
  return Number(amount) > 0 ? amount : null;
}

function targetName(target, lease) {
  const payer = lease.payers.find((item) => item.public_uuid === target.payer_uuid);
  return label("cycle_payer", {
    cycle: formatLocalizedDate(target.cycle_start),
    payer: payer?.payer_name || label("payer"),
  });
}

function renderBalances(balances, lease) {
  const headers = ["target", "outstanding", "offset", "remaining"].map((key) => label(key));
  return createEl("div", { className: "data-table-wrap" }, [
    createEl("table", { className: "data-table" }, [
      createEl("caption", { className: "sr-only", text: label("balances") }),
      createEl("thead", {}, createEl("tr", {}, headers.map((text) => createEl("th", { scope: "col", text })))),
      createEl("tbody", {}, balances.map((row) => {
        const values = [targetName(row, lease), ...[row.outstanding_amount, row.applied_offset, row.remaining_due]
          .map((amount) => money(amount, row.currency))];
        return createEl("tr", {}, values.map((text, index) => createEl("td", { "data-label": headers[index], text })));
      })),
    ]),
  ]);
}

function renderPayerSummaries(summaries) {
  if (!Array.isArray(summaries) || !summaries.length) return null;
  return createEl("section", { className: "stack" }, [
    createEl("h4", { text: label("payer_summaries_title") }),
    ...summaries.map((summary) => createEl("div", { className: "card stack" }, [
      createEl("strong", { text: [summary.payer_name, summary.payer_role].filter(Boolean).join(" · ") }),
      createEl("dl", { className: "form-grid-2" }, [
        ["open_rent_label", summary.open_rent_balance],
        ["open_oil_label", summary.open_oil_balance],
        ["free_credit_label", summary.total_free_credit],
        ["earmarked_advances_label", summary.total_earmarked_collected],
      ].map(([key, amount]) => createEl("div", {}, [
        createEl("dt", { text: label(key) }),
        createEl("dd", { className: "num", text: money(amount ?? 0, summary.currency) }),
      ]))),
    ])),
  ]);
}

function renderOpenOilPreview(expenses) {
  if (!Array.isArray(expenses) || !expenses.length) return null;
  return createEl("section", { className: "stack" }, [
    createEl("h4", { text: label("open_oil_preview_title") }),
    createEl("ul", { className: "stack" }, expenses.map((exp) => createEl("li", { className: "cluster-between" }, [
      createEl("span", { text: [exp.title, exp.payer_name].filter(Boolean).join(" · ") }),
      createEl("span", { className: "num", text: money(exp.outstanding_amount, exp.currency) }),
    ]))),
  ]);
}

function renderPreview(preview, lease) {
  const { currency, rent_balances: balances, applied_items: applied, lease_change: change } = preview;
  const totals = [
    ["principal", preview.principal_amount], ["interest", preview.accrued_interest],
    ["available", preview.available_deposit], ["refund", preview.refund_to_tenant], ["additional_due", preview.additional_owed_by_tenant],
  ];
  return [
    createEl("h3", { text: label("preview") }),
    createEl("p", { className: "text-sm text-secondary", text: label("deposit_only_via_settlement") }),
    createEl("dl", { className: "form-grid-2" }, totals.map(([key, amount]) => createEl("div", {}, [
      createEl("dt", { text: label(key) }), createEl("dd", { className: "num", text: money(amount, currency) }),
    ]))),
    Number(preview.refund_to_tenant) > 0 ? createEl("p", { className: "text-sm", text: label("refund_note") }) : null,
    renderPayerSummaries(preview.payer_summaries),
    renderOpenOilPreview(preview.open_oil_expenses),
    change.corrections.length ? createEl("details", {}, [
      createEl("summary", { text: t("leases.review_summary", {
        count: change.charge_uuids.length, date: formatLocalizedDate(change.effective_from),
      }) }),
      createEl("ul", {}, change.corrections.map((row) => createEl("li", {
        text: t("leases.review_difference", {
          previous: money(row.previous, row.currency), proposed: money(row.proposed, row.currency),
        }),
      }))),
    ]) : null,
    balances.length ? createEl("h4", { text: label("balances") }) : null,
    balances.length ? renderBalances(balances, lease) : null,
    applied.length ? createEl("h4", { text: label("applied") }) : null,
    applied.length ? createEl("ul", {}, applied.map((item) => {
      const target = balances.find((row) => row.charge_payer_uuid === item.charge_payer_uuid);
      return createEl("li", { text: [
        label(item.category), target && targetName(target, lease), item.description, money(item.amount, currency),
      ].filter(Boolean).join(" · ") });
    })) : null,
  ];
}

function renderOilLedger(lease, onOilSettlement) {
  const settlements = Array.isArray(lease.oil_settlements) ? lease.oil_settlements : [];
  const expenses = Array.isArray(lease.open_oil_expenses) ? lease.open_oil_expenses : [];
  const item = (text, amount, options) => createEl("li", { className: "cluster" }, [
    createEl("span", { text }),
    createEl("span", { className: "num", text: money(amount, options.currency || lease.currency) }),
    options.manual_override ? createEl("span", { className: "badge badge-warning", text: t("oil_settlement.badge_manual_override") }) : null,
    lease.can_write ? button(t("actions.edit"), () => onOilSettlement?.(options)) : null,
  ]);
  const entries = [
    ...settlements.map((settlement) => item(
      t(settlement.settlement_type === "move_out" ? "oil_settlement.badge_move_out" : "oil_settlement.badge_move_in"),
      settlement.net_amount,
      { settlement, currency: settlement.currency, manual_override: settlement.manual_override },
    )),
    ...expenses.map((expense) => item(
      expense.title,
      expense.balance_due,
      { expenseBillUuid: expense.public_uuid, originType: expense.origin_type, currency: expense.currency },
    )),
  ];
  return entries.length ? createEl("section", { id: "lease-oil-ledger", className: "stack" }, [
    createEl("h3", { text: t("oil_settlement.prioritize_oil_debts_label") }),
    createEl("ul", { className: "stack" }, entries),
  ]) : null;
}

export function createLeaseSettlementDialog({ hostContainer, onSaved, onOilSettlement }) {
  const dlg = createBaseDialog({
    hostContainer, id: "lease-terminate-modal", titleId: "lease-terminate-modal-title", initialTitle: label("title"),
  });
  let state;
  const action = button(label("preview"), reviewOrConfirm, "btn btn-primary");
  setChildren(dlg.footerHost, [
    createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }),
    action,
  ]);
  // Only the explicit footer and receipt buttons dispatch requests.
  dlg.formEl.addEventListener("submit", (event) => event.preventDefault());

  function isCurrent(context) {
    return state === context && dlg.dialogEl.open;
  }

  function invalidate(context) {
    context.reviewed = null;
    context.summary.hidden = true;
    action.className = "btn btn-primary";
    action.textContent = label("preview");
    dlg.errorEl.hidden = true;
  }

  function error(text) {
    dlg.errorEl.textContent = text;
    dlg.errorEl.hidden = false;
    dlg.errorEl.focus();
  }
  dlg.errorEl.tabIndex = -1;

  function refreshTargets(context, balances) {
    context.targets = balances.filter((row) => row.offset_eligible);
    for (const row of context.deductions) renderTargets(context, row);
  }

  function renderTargets(context, row) {
    const selected = row.target.value;
    setChildren(row.target, [
      createEl("option", { value: "", text: label("select_target") }),
      ...context.targets.map((target) => createEl("option", {
        value: target.charge_payer_uuid,
        text: `${targetName(target, context.lease)} · ${money(target.outstanding_amount, target.currency)}`,
      })),
    ]);
    row.target.value = context.targets.some((target) => target.charge_payer_uuid === selected) ? selected : "";
    row.rentOption.disabled = !context.targets.length;
  }

  function addDeduction(context) {
    const id = `settlement-deduction-${++context.nextRow}`;
    const rentOption = createEl("option", { value: "unpaid_rent", text: label("unpaid_rent") });
    const category = createEl("select", { id: `${id}-category` }, [
      ...nonRentCategories.map((value) => createEl("option", { value, text: label(value) })),
      rentOption,
    ]);
    const target = createEl("select", { id: `${id}-target`, required: true });
    const targetField = field("target", target);
    targetField.hidden = true;
    category.addEventListener("change", () => { targetField.hidden = category.value !== "unpaid_rent"; });
    const amount = amountInput(`${id}-amount`, context.lease.currency);
    const description = createEl("input", { id: `${id}-reason`, type: "text", required: true, maxlength: 500 });
    const row = { category, target, amount, description, rentOption };
    const node = createEl("div", { className: "card stack" }, [
      createEl("div", { className: "form-grid-2" }, [field("category", category), field("amount", amount)]),
      targetField, field("reason", description),
      createEl("div", { className: "cluster" }, button(label("remove_deduction"), () => {
        context.deductions = context.deductions.filter((item) => item !== row);
        node.remove();
        invalidate(context);
        context.addButton.focus();
      })),
    ]);
    context.deductions.push(row);
    renderTargets(context, row);
    context.rows.appendChild(node);
    invalidate(context);
    category.focus();
  }

  function requestPayload(context) {
    if (!context.end.reportValidity()) return null;
    const deductions = [];
    for (const row of context.deductions) {
      const category = row.category.value;
      const chargePayer = category === "unpaid_rent" ? row.target.value : null;
      const amount = positiveAmount(row.amount);
      const description = row.description.value.trim();
      if (!amount || !description || chargePayer === "") {
        error(label("invalid_deduction"));
        return null;
      }
      deductions.push({ category, amount, description, charge_payer_uuid: chargePayer });
    }
    return {
      termination_date: context.end.value, notes: context.notes.value.trim() || null,
      deductions, allow_rent_offset: deductions.some((item) => item.charge_payer_uuid),
    };
  }

  async function run(context, task, onError) {
    if (!isCurrent(context) || context.inputs.disabled) return;
    context.inputs.disabled = true;
    action.disabled = true;
    dlg.errorEl.hidden = true;
    try {
      await task();
    } catch (err) {
      if (isCurrent(context)) {
        error(onError?.(err) || (err instanceof ApiError ? err.userMessage : t("errors.unknown_error")));
      }
    } finally {
      context.inputs.disabled = false;
      if (isCurrent(context)) action.disabled = false;
    }
  }

  function reviewOrConfirm() {
    const context = state;
    if (!context) return;
    const payload = requestPayload(context);
    if (!payload) return;
    const reviewed = context.reviewed;
    const matchesReview = reviewed && JSON.stringify(payload) === JSON.stringify(reviewed.payload);
    const uuid = context.lease.public_uuid;
    return run(context, async () => {
      if (matchesReview) {
        await terminateLease(uuid, { ...reviewed.payload, preview_fingerprint: reviewed.fingerprint });
        if (isCurrent(context)) closeDialog(dlg.dialogEl);
        showToast(t("leases.terminated_toast"), { variant: "success" });
        await onSaved?.();
        return;
      }
      invalidate(context);
      const preview = await previewLeaseSettlement(uuid, payload);
      if (!isCurrent(context)) return;
      refreshTargets(context, preview.rent_balances);
      context.reviewed = { payload, fingerprint: preview.fingerprint };
      setChildren(context.summary, renderPreview(preview, context.lease));
      context.summary.hidden = false;
      action.className = "btn btn-danger";
      action.textContent = label("confirm");
      context.summary.focus();
    }, (err) => {
      if (matchesReview && err?.isConflict) {
        invalidate(context);
        return label("changed");
      }
      return null;
    });
  }

  function receiptFields(context, today) {
    const amount = amountInput("settlement-receipt-amount", context.lease.currency);
    const date = createEl("input", { id: "settlement-receipt-date", type: "date", value: today, max: today, required: true });
    const reason = createEl("input", { id: "settlement-receipt-reason", type: "text", maxlength: 500, required: true });
    const details = createEl("details", {}, [
      createEl("summary", { text: label("record_receipt") }),
      createEl("div", { className: "stack" }, [
        createEl("p", { className: "text-sm", text: label("receipt_help") }),
        createEl("div", { className: "form-grid-2" }, [field("amount", amount), field("received_on", date)]),
        field("reason", reason),
        createEl("div", { className: "cluster" }, button(label("save_receipt"), () => {
          const payload = { amount: positiveAmount(amount), received_on: date.value, reason: reason.value.trim() };
          if (!payload.amount || !date.checkValidity() || !payload.reason) {
            error(label("invalid_receipt"));
            return;
          }
          const signature = JSON.stringify(payload);
          if (context.receiptRetry?.signature !== signature) {
            context.receiptRetry = { signature, key: generateIdempotencyKey() };
          }
          invalidate(context);
          return run(context, async () => {
            await recordLeaseDepositReceipt(context.lease.public_uuid, payload, { idempotencyKey: context.receiptRetry.key });
            if (isCurrent(context)) {
              context.receiptRetry = null;
              amount.value = "";
              reason.value = "";
              details.open = false;
              details.querySelector("summary").focus();
            }
            showToast(label("receipt_saved"), { variant: "success" });
          });
        })),
      ]),
    ]);
    return details;
  }

  return {
    open(lease, today) {
      if (!lease || lease.can_write === false) {
        showToast(t("finance_v2.error_unauthorized_silo"), { variant: "danger" });
        return;
      }
      const end = createEl("input", {
        id: "lease-term-date", type: "date", required: true, min: lease.start_date, max: lease.end_date,
        value: lease.end_date && lease.end_date < today ? lease.end_date : (today < lease.start_date ? lease.start_date : today),
      });
      const notes = createEl("textarea", { id: "lease-term-notes", rows: 2, maxlength: 500 });
      const summary = createEl("section", { className: "stack", tabindex: -1, hidden: true });
      const rows = createEl("div", { className: "stack" });
      const inputs = createEl("fieldset", { className: "stack" });
      const context = { lease, end, notes, summary, rows, inputs, targets: [], deductions: [], nextRow: 0 };
      context.addButton = button(label("add_deduction"), () => addDeduction(context));
      state = context;
      action.disabled = false;
      invalidate(context);
      setChildren(inputs, [
        createEl("legend", { className: "sr-only", text: label("title") }),
        makeField(end.id, t("leases.termination_date_label"), end),
        makeField(notes.id, t("leases.notes_label"), notes),
        receiptFields(context, today),
        createEl("h3", { text: label("deductions") }),
        createEl("p", { className: "text-sm", text: label("deductions_help") }),
        rows,
        createEl("div", { className: "cluster" }, context.addButton),
      ]);
      inputs.addEventListener("input", (event) => {
        if (!event.target.closest("details")) invalidate(context);
      });
      setChildren(dlg.bodyHost, [
        dlg.errorEl,
        createEl("p", { className: "text-sm text-secondary", text: [lease.apartment_name, lease.tenant_name].filter(Boolean).join(" · ") }),
        inputs, summary,
        renderOilLedger(lease, (options) => onOilSettlement?.(lease, options)),
      ]);
      dlg.titleEl.textContent = label("title");
      openDialog(dlg.dialogEl);
    },
    destroy() {
      dlg.teardown();
      dlg.dialogEl.remove();
    },
  };
}
