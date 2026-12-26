/**
 * Koinohrista v2 — Provider Payments Native `<dialog>` for an Expense Bill.
 * Strictly uses `type="text" inputmode="decimal"` + `parseDecimalInput()`,
 * synchronized i18n keys, and zero `data-guide-id` inside `<dialog>`.
 */

import {
  ApiError,
  fetchProviderPayments,
  recordProviderPayment,
  reverseProviderPayment,
} from "../core/api.js";
import { formatLocalizedDate, getLanguage, t } from "../core/i18n.js";
import { createEl, renderSkeleton, setChildren, showToast } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay, parseDecimalInput } from "../utils.js";

function fundingSourceLabel(source) {
  if (source === "building_bank") return t("finance_v2.source_building_bank");
  if (source === "building_cash") return t("finance_v2.source_building_cash");
  if (source === "manager_personal") return t("finance_v2.source_personal_funds");
  if (source === "third_party") return t("finance_v2.source_third_party");
  if (source === "reserve_fund") return t("reserve_fund.title");
  if (source === "other") return t("finance_v2.source_other");
  return t("finance_v2.source_building_fund");
}

export async function openProviderPaymentsDialog({ dialogHost, item, onSaved }) {
  const lang = getLanguage();
  const today = new Date().toISOString().slice(0, 10);
  const dialog = createEl("dialog", {
    className: "modal",
    "aria-label": t("finance_v2.aria_provider_payment_dialog"),
  });
  const body = createEl("div", { className: "stack" });
  const close = () => {
    if (dialog.open) dialog.close();
    dialog.remove();
  };
  dialog.addEventListener("close", () => dialog.remove());
  dialog.addEventListener("cancel", () => dialog.remove());
  setChildren(dialogHost, [dialog]);
  setChildren(dialog, [body]);
  renderSkeleton(body, 3, "card");
  dialog.showModal();

  const renderSummary = (summary) => {
    const currency = summary.currency || item.base_currency || "EUR";
    const remaining = Number(summary.outstanding_amount || 0);
    const header = createEl("div", { className: "cluster-between" }, [
      createEl("h2", { className: "section-title", text: `${t("finance_v2.provider_payments_title")} — ${item.title}` }),
      createEl("button", { type: "button", className: "btn btn-ghost btn-sm", text: t("actions.close"), onClick: close }),
    ]);
    const kpis = createEl("div", { className: "cluster" }, [
      createEl("span", { className: "badge badge-neutral", text: `${t("finance_v2.provider_payable_label")}: ${formatCurrency(summary.bill_amount, currency, lang)}` }),
      createEl("span", { className: "badge badge-success", text: `${t("finance_v2.provider_paid_label")}: ${formatCurrency(summary.paid_amount, currency, lang)}` }),
      createEl("span", { className: remaining > 0 ? "badge badge-warning" : "badge badge-success", text: `${t("finance_v2.provider_remaining_label")}: ${formatCurrency(summary.outstanding_amount, currency, lang)}` }),
    ]);

    const errorBox = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
    const dateInput = createEl("input", { type: "date", className: "input", value: today, required: true, "data-field": "payment_date" });
    const amountInput = createEl("input", {
      type: "text",
      inputmode: "decimal",
      className: "input",
      autocomplete: "off",
      value: remaining > 0 ? formatDecimalDisplay(summary.outstanding_amount, 2, lang) : "",
      required: true,
      "data-field": "amount",
    });
    const sourceSelect = createEl("select", { className: "input", "data-field": "funding_source" }, [
      createEl("option", { value: "building_bank", text: t("finance_v2.source_building_bank") }),
      createEl("option", { value: "building_cash", text: t("finance_v2.source_building_cash") }),
      createEl("option", { value: "reserve_fund", text: t("reserve_fund.title") }),
      createEl("option", { value: "manager_personal", text: t("finance_v2.source_personal_funds") }),
      createEl("option", { value: "third_party", text: t("finance_v2.source_third_party") }),
      createEl("option", { value: "other", text: t("finance_v2.source_other") }),
    ]);
    const payerInput = createEl("input", { type: "text", className: "input", maxlength: "200", "data-field": "payer_name" });
    const payerRow = createEl("label", { className: "stack", hidden: true }, [
      createEl("span", { className: "text-sm", text: t("expenses.col_payer") }),
      payerInput,
    ]);
    sourceSelect.addEventListener("change", () => {
      payerRow.hidden = sourceSelect.value !== "third_party";
      payerInput.required = sourceSelect.value === "third_party";
    });
    const notesInput = createEl("input", { type: "text", className: "input", maxlength: "500", "data-field": "notes" });

    const form = remaining > 0 && item.can_write
      ? createEl("form", {
          className: "card stack",
          "data-form": "provider-payment",
          onSubmit: async (ev) => {
            ev.preventDefault();
            errorBox.hidden = true;
            const parsedAmt = parseDecimalInput(amountInput.value);
            if (!parsedAmt || Number(parsedAmt) <= 0) {
              errorBox.hidden = false;
              errorBox.textContent = t("finance_v2.validation_positive_amount");
              return;
            }
            try {
              await recordProviderPayment(item.public_uuid, {
                payment_date: dateInput.value,
                amount: parsedAmt,
                funding_source: sourceSelect.value,
                payment_method: "bank_transfer",
                payer_name: sourceSelect.value === "third_party" ? payerInput.value.trim() : null,
                notes: notesInput.value.trim() || null,
              });
              showToast(t("expenses.saved_toast"), { variant: "success" });
              const fresh = await fetchProviderPayments(item.public_uuid);
              renderSummary(fresh);
              await onSaved?.();
            } catch (err) {
              errorBox.hidden = false;
              errorBox.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
            }
          },
        }, [
          createEl("h3", { className: "text-base", text: t("finance_v2.record_provider_payment") }),
          errorBox,
          createEl("div", { className: "grid-2" }, [
            createEl("label", { className: "stack" }, [
              createEl("span", { className: "text-sm", text: t("expenses.field_provider_paid_date") }),
              dateInput,
            ]),
            createEl("label", { className: "stack" }, [
              createEl("span", { className: "text-sm", text: t("expenses.field_amount") }),
              amountInput,
            ]),
          ]),
          createEl("label", { className: "stack" }, [
            createEl("span", { className: "text-sm", text: t("finance_v2.provider_payment_source") }),
            sourceSelect,
          ]),
          payerRow,
          createEl("label", { className: "stack" }, [
            createEl("span", { className: "text-sm", text: t("reserve_fund.notes_label") }),
            notesInput,
          ]),
          createEl("div", { className: "cluster" }, [
            createEl("button", { type: "submit", className: "btn btn-primary btn-sm", text: t("actions.save") }),
            createEl("button", { type: "button", className: "btn btn-secondary btn-sm", text: t("actions.cancel"), onClick: close }),
          ]),
        ])
      : createEl("div", {});

    const headers = [
      t("expenses.col_date"), t("expenses.col_amount"),
      t("finance_v2.provider_payment_source"), t("expenses.col_status"), t("expenses.col_actions"),
    ];
    const paymentRows = (summary.payments || []).map((pp) => {
      const actions = [];
      if (item.can_write && !pp.is_reversal) {
        actions.push(createEl("button", {
          type: "button",
          className: "btn btn-danger btn-sm",
          "data-action": "reverse-provider-payment",
          "data-provider-payment-uuid": pp.public_uuid,
          text: t("finance_v2.payer_credit_reverse"),
          onClick: async () => {
            try {
              await reverseProviderPayment(item.public_uuid, pp.public_uuid, {
                reason: t("finance_v2.payer_credit_reverse"),
                payment_date: today,
              });
              showToast(t("expenses.saved_toast"), { variant: "success" });
              const fresh = await fetchProviderPayments(item.public_uuid);
              renderSummary(fresh);
              await onSaved?.();
            } catch (err) {
              showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
            }
          },
        }));
      }
      return createEl("tr", { "data-provider-payment-uuid": pp.public_uuid }, [
        createEl("td", { "data-label": headers[0], text: formatLocalizedDate(pp.payment_date, lang) }),
        createEl("td", { "data-label": headers[1], className: "num", text: `${pp.is_reversal ? "−" : ""}${formatCurrency(pp.amount, pp.currency || currency, lang)}` }),
        createEl("td", { "data-label": headers[2], text: fundingSourceLabel(pp.funding_source) }),
        createEl("td", { "data-label": headers[3], text: pp.is_reversal ? t("finance_v2.payer_credit_reverse") : t("expenses.status_provider_paid") }),
        createEl("td", { "data-label": headers[4] }, actions.length ? [createEl("div", { className: "cluster" }, actions)] : []),
      ]);
    });

    const history = paymentRows.length
      ? createEl("div", { className: "data-table-wrap" }, [
          createEl("table", { className: "data-table table-responsive-cards" }, [
            createEl("thead", {}, [createEl("tr", {}, headers.map((h) => createEl("th", { text: h })))]),
            createEl("tbody", {}, paymentRows),
          ]),
        ])
      : createEl("p", { className: "text-sm text-muted", text: t("expenses.empty_state") });

    setChildren(body, [header, kpis, form, history]);
  };

  try {
    const summary = await fetchProviderPayments(item.public_uuid);
    renderSummary(summary);
  } catch (err) {
    setChildren(body, [
      createEl("div", { className: "alert alert-danger", text: err instanceof ApiError ? err.userMessage : t("errors.unknown_error") }),
      createEl("button", { type: "button", className: "btn btn-secondary btn-sm", text: t("actions.close"), onClick: close }),
    ]);
  }
}
