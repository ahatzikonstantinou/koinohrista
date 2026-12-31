/**
 * Koinohrista v2 — Advance Purchase/Settlement & Cancel Native `<dialog>` Workflows.
 * Cohesive internal module imported by `./_expenses_advances.js` (unidirectional DAG).
 * Zero `data-guide-id` inside `<dialog>`.
 */

import {
  ApiError,
  cancelAdvanceRequest,
  previewAdvanceSettlement,
  recordAdvancePurchase,
  settleAdvanceRequest,
  withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { createEl, openDialog, setChildren, showToast } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay, parseDecimalInput } from "../utils.js";

export async function withOwnerConfirmation(action, payload) {
  try {
    return await action(payload);
  } catch (err) {
    if (err?.detail?.error_key !== "finance_v2.advance_confirm_owners") throw err;
    const apartments = err.detail.apartments;
    if (!window.confirm(t("finance_v2.advance_confirm_owners", {
      apartments: apartments.map((apartment) => apartment.name).join(", "),
    }))) return null;
    payload.confirmed_owner_apartments = apartments.map((apartment) => apartment.public_uuid);
    return action(payload);
  }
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

export function openAdvancePurchaseSettleDialog({ dialogHost, req, onSaved }) {
  const lang = getLanguage();
  const today = new Date().toISOString().slice(0, 10);
  mountDialog(dialogHost, t("finance_v2.aria_advance_dialog"), (close) => {
    let linkedSource = null;
    const errorBox = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
    const previewHost = createEl("div", { className: "stack" });
    const kindSelect = createEl("select", { className: "input", "data-field": "purchase_kind" }, [
      createEl("option", { value: "expense_bill", selected: req.purpose_type !== "oil_purchase", text: t("finance_v2.advance_purchase_kind_bill") }),
      createEl("option", { value: "oil_purchase", selected: req.purpose_type === "oil_purchase", text: t("finance_v2.advance_purchase_kind_oil") }),
    ]);
    const dateInput = createEl("input", { type: "date", className: "input", required: true, value: today, "data-field": "purchase_date" });
    const totalInput = createEl("input", { type: "text", inputmode: "decimal", className: "input", autocomplete: "off", value: formatDecimalDisplay(req.expense_bill_amount ?? req.total_requested, lang, { decimals: 2, useGrouping: false }), "data-field": "total_cost" });
    const litersInput = createEl("input", { type: "text", inputmode: "decimal", className: "input", autocomplete: "off", "data-field": "liters" });
    const priceInput = createEl("input", { type: "text", inputmode: "decimal", className: "input", autocomplete: "off", "data-field": "price_per_liter" });
    const existingUuidInput = createEl("input", { type: "text", className: "input", maxlength: "64", "data-field": "existing_uuid" });
    const oilFields = createEl("div", { className: "grid-2", hidden: kindSelect.value !== "oil_purchase" }, [
      createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("finance_v2.advance_purchase_liters") }), litersInput]),
      createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("finance_v2.advance_purchase_unit_price") }), priceInput]),
    ]);
    kindSelect.addEventListener("change", () => { oilFields.hidden = kindSelect.value !== "oil_purchase"; });

    const settleBtn = createEl("button", { type: "button", className: "btn btn-primary", hidden: true, text: t("finance_v2.advance_settle_action") });
    for (const field of [dateInput, kindSelect, totalInput, litersInput, priceInput, existingUuidInput]) {
      field.addEventListener("input", () => {
        linkedSource = null;
        settleBtn.hidden = true;
        setChildren(previewHost, []);
      });
    }
    const renderPreview = (preview) => {
      const headers = [
        t("payments.col_apartment"), t("payments.col_payer"), t("finance_v2.col_paid_collected"),
        t("finance_v2.advance_actual_share"), t("expenses.col_status"), t("expenses.col_amount"),
      ];
      const rows = (preview.lines || []).map((ln) => {
        const outcomeText = ln.outcome === "credit"
          ? t("finance_v2.advance_outcome_credit")
          : (ln.outcome === "receivable" ? t("finance_v2.advance_outcome_receivable") : t("finance_v2.advance_outcome_exact"));
        const resAmt = ln.outcome === "credit" ? ln.credit_amount : ln.receivable_amount;
        return createEl("tr", {}, [
          createEl("td", { "data-label": headers[0], text: ln.apartment_name }),
          createEl("td", { "data-label": headers[1], text: ln.payer_name }),
          createEl("td", { "data-label": headers[2], className: "num", text: formatCurrency(ln.collected_amount, preview.currency, lang) }),
          createEl("td", { "data-label": headers[3], className: "num", text: formatCurrency(ln.actual_share_amount, preview.currency, lang) }),
          createEl("td", { "data-label": headers[4], text: outcomeText }),
          createEl("td", { "data-label": headers[5], className: "num", text: formatCurrency(resAmt, preview.currency, lang) }),
        ]);
      });
      settleBtn.hidden = false;
      setChildren(previewHost, [
        createEl("h3", { className: "text-base", text: t("finance_v2.advance_settlement_preview_title") }),
        createEl("div", { className: "data-table-wrap" }, [
          createEl("table", { className: "data-table table-responsive-cards" }, [
            createEl("thead", {}, [createEl("tr", {}, headers.map((h) => createEl("th", { text: h })))]),
            createEl("tbody", {}, rows),
          ]),
        ]),
      ]);
    };

    const previewBtn = createEl("button", {
      type: "button",
      className: "btn btn-secondary",
      text: t(req.expense_bill_uuid ? "finance_v2.advance_preview" : "finance_v2.advance_purchase_record_preview_btn"),
      onClick: async (ev) => {
        errorBox.hidden = true;
        await withButtonLock(ev.currentTarget, async () => {
          try {
            if (req.expense_bill_uuid) {
              const actual = parseDecimalInput(totalInput.value);
              if (!actual || Number(actual) <= 0 || !dateInput.reportValidity()) {
                errorBox.hidden = false;
                errorBox.textContent = t("finance_v2.validation_positive_amount");
                return;
              }
              linkedSource = { expense_bill_uuid: req.expense_bill_uuid, actual_total_amount: actual, settlement_date: dateInput.value };
              const preview = await withOwnerConfirmation(
                (source) => previewAdvanceSettlement(req.public_uuid, source), linkedSource,
              );
              if (linkedSource && preview) renderPreview(preview);
              return;
            }
            const existingUuid = existingUuidInput.value.trim();
            if (existingUuid) {
              linkedSource = kindSelect.value === "oil_purchase" ? { oil_purchase_uuid: existingUuid } : { expense_bill_uuid: existingUuid };
              const prev = await previewAdvanceSettlement(req.public_uuid, { ...linkedSource, settlement_date: dateInput.value || today });
              renderPreview(prev);
              return;
            }
            const parsedTotal = parseDecimalInput(totalInput.value);
            const parsedLiters = parseDecimalInput(litersInput.value);
            const parsedPrice = parseDecimalInput(priceInput.value);
            const purchased = await recordAdvancePurchase(req.public_uuid, {
              purchase_kind: kindSelect.value,
              purchase_date: dateInput.value || today,
              title: req.title,
              total_cost: parsedTotal || null,
              liters: kindSelect.value === "oil_purchase" ? (parsedLiters || null) : null,
              price_per_liter: kindSelect.value === "oil_purchase" ? (parsedPrice || null) : null,
              auto_settle: false,
            });
            linkedSource = purchased.oil_purchase_uuid ? { oil_purchase_uuid: purchased.oil_purchase_uuid } : { expense_bill_uuid: purchased.expense_bill_uuid };
            renderPreview(purchased.preview);
          } catch (err) {
            errorBox.hidden = false;
            errorBox.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
          }
        });
      },
    });

    settleBtn.addEventListener("click", async () => {
      if (!linkedSource) return;
      errorBox.hidden = true;
      await withButtonLock(settleBtn, async () => {
        try {
          if (req.expense_bill_uuid && kindSelect.value === "oil_purchase") {
            await recordAdvancePurchase(req.public_uuid, {
              purchase_kind: "oil_purchase", purchase_date: dateInput.value,
              confirmed_owner_apartments: linkedSource.confirmed_owner_apartments,
              total_cost: linkedSource.actual_total_amount, liters: parseDecimalInput(litersInput.value),
              price_per_liter: parseDecimalInput(priceInput.value), auto_settle: true,
            });
          } else {
            await settleAdvanceRequest(req.public_uuid, { ...linkedSource, settlement_date: dateInput.value || today });
          }
          showToast(t("finance_v2.advance_settled_toast"), { variant: "success" });
          close();
          await onSaved?.();
        } catch (err) {
          errorBox.hidden = false;
          errorBox.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        }
      });
    });

    return createEl("div", { className: "stack" }, [
      createEl("div", { className: "cluster-between" }, [
        createEl("h2", { className: "section-title", text: `${t("finance_v2.advance_settle_action")} — ${req.title}` }),
        createEl("button", { type: "button", className: "btn btn-ghost btn-sm", "aria-label": t("actions.close"), text: "×", onClick: close }),
      ]),
      errorBox,
      createEl("div", { className: "grid-2" }, [
        createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("finance_v2.advance_purchase_kind_label") }), kindSelect]),
        createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("expenses.field_bill_date") }), dateInput]),
      ]),
      oilFields,
      createEl("div", { className: "grid-2" }, [
        createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("expenses.field_amount") }), totalInput]),
        req.expense_bill_uuid
          ? createEl("span", { className: "text-sm", text: req.expense_bill_title })
          : createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("finance_v2.advance_existing_purchase_uuid") }), existingUuidInput]),
      ]),
      previewHost,
      createEl("div", { className: "dialog-footer" }, [
        previewBtn,
        settleBtn,
        createEl("button", { type: "button", className: "btn btn-ghost", text: t("actions.cancel"), onClick: close }),
      ]),
    ]);
  });
}

export function openAdvanceCancelDialog({ dialogHost, req, onSaved }) {
  const today = new Date().toISOString().slice(0, 10);
  mountDialog(dialogHost, t("finance_v2.aria_advance_dialog"), (close) => {
    const errorBox = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
    const reasonInput = createEl("input", { type: "text", className: "input", required: true, maxlength: "500", "data-field": "reason" });
    const submitBtn = createEl("button", { type: "submit", className: "btn btn-danger", text: t("finance_v2.advance_cancel_action") });
    return createEl("form", {
      className: "stack",
      "data-form": "advance-cancel",
      onSubmit: async (ev) => {
        ev.preventDefault();
        errorBox.hidden = true;
        await withButtonLock(submitBtn, async () => {
          try {
            await cancelAdvanceRequest(req.public_uuid, { reason: reasonInput.value.trim(), cancel_date: today });
            showToast(t("finance_v2.advance_cancelled_toast"), { variant: "success" });
            close();
            await onSaved?.();
          } catch (err) {
            errorBox.hidden = false;
            errorBox.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
          }
        });
      },
    }, [
      createEl("h2", { className: "section-title", text: `${t("finance_v2.advance_cancel_action")} — ${req.title}` }),
      errorBox,
      createEl("label", { className: "stack" }, [createEl("span", { className: "text-sm", text: t("finance_v2.advance_cancel_reason_label") }), reasonInput]),
      createEl("div", { className: "dialog-footer" }, [
        submitBtn,
        createEl("button", { type: "button", className: "btn btn-secondary", text: t("actions.cancel"), onClick: close }),
      ]),
    ]);
  });
}
