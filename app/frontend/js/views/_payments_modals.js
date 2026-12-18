/**
 * Koinohrista v2 — Payments Recording Modal (Vanilla ES6+).
 * Strict contract: zero `data-guide-id` inside `<dialog>`, `inputmode="decimal"`
 * with `parseDecimalInput`, 8s Delayed-Commit Undo Toast (`scheduleUndoCommit`),
 * and all text via `t()`.
 */

import { getLanguage, t } from "../core/i18n.js";
import {
  closeDialog,
  createEl,
  openDialog,
  scheduleUndoCommit,
  setChildren,
  setupDialog,
  showToast,
} from "../core/ui_primitives.js";
import { formatCurrency, parseDecimalInput } from "../utils.js";

const PAYMENT_METHODS = [
  "bank_transfer",
  "cash",
  "card",
  "standing_order",
  "check",
  "sepa",
  "other",
];

function todayIsoDate() {
  return new Date().toISOString().slice(0, 10);
}

function buildSelect(options, selectedValue) {
  const select = createEl("select", { className: "input" });
  for (const opt of options) {
    const optionEl = createEl("option", { value: opt.value, text: opt.label });
    if (String(opt.value) === String(selectedValue ?? "")) {
      optionEl.selected = true;
    }
    select.appendChild(optionEl);
  }
  return select;
}

function fieldGroup(labelText, control) {
  return createEl("label", { className: "field" }, [
    createEl("span", { className: "field-label", text: labelText }),
    control,
  ]);
}

function populatePayerSelect(payerSelect, apartment) {
  const payers = apartment?.payers || [];
  const options = payers.map((payer, idx) => ({
    value: String(idx),
    label: `${payer.payer_name} (${payer.payer_type})`,
  }));
  const nodes = options.map((opt) =>
    createEl("option", { value: opt.value, text: opt.label }),
  );
  setChildren(payerSelect, nodes);
}

export function openCreatePaymentDialog({ dialogHost, vm, onCommitted }) {
  const writableApartments = (vm.apartments || []).filter((apt) => apt.can_write);
  if (writableApartments.length === 0) {
    showToast(t("quick_payment.no_writable_units"), { variant: "warning" });
    return;
  }

  const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const aptSelect = buildSelect(
    writableApartments.map((apt) => ({ value: apt.public_uuid, label: apt.name })),
    writableApartments[0]?.public_uuid,
  );
  const payerSelect = createEl("select", { className: "input" });
  populatePayerSelect(payerSelect, writableApartments[0]);

  aptSelect.addEventListener("change", () => {
    const selectedApt = writableApartments.find((a) => a.public_uuid === aptSelect.value);
    populatePayerSelect(payerSelect, selectedApt);
  });

  const amountInput = createEl("input", {
    type: "text",
    inputmode: "decimal",
    className: "input",
    required: true,
    autocomplete: "off",
    placeholder: t("quick_payment.amount_placeholder"),
  });
  const dateInput = createEl("input", {
    type: "date",
    className: "input",
    required: true,
    value: todayIsoDate(),
  });
  const methodSelect = buildSelect(
    PAYMENT_METHODS.map((method) => ({
      value: method,
      label: t(`quick_payment.method_${method}`),
    })),
    "bank_transfer",
  );
  const referenceInput = createEl("input", {
    type: "text",
    className: "input",
    maxlength: "128",
    placeholder: t("quick_payment.reference_placeholder"),
  });

  const form = createEl("form", { className: "stack" }, [
    errorEl,
    createEl("div", { className: "form-grid-2" }, [
      fieldGroup(t("payments.field_apartment"), aptSelect),
      fieldGroup(t("quick_payment.payer_label"), payerSelect),
    ]),
    createEl("div", { className: "form-grid-2" }, [
      fieldGroup(t("payments.field_amount"), amountInput),
      fieldGroup(t("payments.field_payment_date"), dateInput),
    ]),
    createEl("div", { className: "form-grid-2" }, [
      fieldGroup(t("payments.field_payment_method"), methodSelect),
      fieldGroup(t("payments.field_reference"), referenceInput),
    ]),
    createEl("div", { className: "dialog-footer" }, [
      createEl("button", {
        type: "button",
        className: "btn btn-secondary",
        "data-dialog-close": true,
        text: t("actions.cancel"),
      }),
      createEl("button", {
        type: "submit",
        className: "btn btn-primary",
        text: t("quick_payment.submit_button"),
      }),
    ]),
  ]);

  const dialog = createEl("dialog", { className: "dialog" }, [
    createEl("div", { className: "dialog-header" }, [
      createEl("h2", { className: "dialog-title", text: t("payments.modal_create_title") }),
      createEl("button", {
        type: "button",
        className: "btn btn-ghost",
        "data-dialog-close": true,
        "aria-label": t("actions.close"),
        text: "×",
      }),
    ]),
    form,
  ]);

  setChildren(dialogHost, [dialog]);
  setupDialog(dialog);

  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    errorEl.hidden = true;
    const parsedAmount = parseDecimalInput(amountInput.value);
    if (parsedAmount === null || !Number.isFinite(parsedAmount) || parsedAmount <= 0 || !dateInput.value) {
      errorEl.textContent = t("quick_payment.invalid_amount");
      errorEl.hidden = false;
      return;
    }

    const selectedApt = writableApartments.find((a) => a.public_uuid === aptSelect.value);
    const payerIdx = Number(payerSelect.value || 0);
    const selectedPayer = selectedApt?.payers?.[payerIdx] || null;

    const payload = {
      building_uuid: vm.building_uuid,
      apartment_uuid: aptSelect.value,
      lease_uuid: selectedPayer?.lease_uuid || null,
      lease_payer_uuid: selectedPayer?.lease_payer_uuid || null,
      unit_owner_uuid: selectedPayer?.unit_owner_uuid || null,
      amount_base: parsedAmount.toFixed(2),
      currency: vm.base_currency || "EUR",
      payment_date: dateInput.value,
      payment_method: methodSelect.value,
      reference_code: referenceInput.value.trim() || null,
    };

    closeDialog(dialog);
    scheduleUndoCommit({
      endpoint: "/api/v2/payments",
      method: "POST",
      body: payload,
      successMessageKey: "payments.created_toast",
      messageParams: {
        amount: formatCurrency(parsedAmount, vm.base_currency || "EUR", getLanguage()),
      },
      onCommitted: () => {
        onCommitted?.();
      },
    });
  });

  openDialog(dialog);
}
