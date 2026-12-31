import { generateIdempotencyKey, recordTenantExpenseOffset } from "../core/api.js";
import { formatLocalizedDate, getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, showToast } from "../core/ui_primitives.js";
import { currencyNumberFormat, formatCurrency, parseDecimalInput } from "../utils.js";
import { mountUnitForm, unitFormField } from "./_unit_occupancy_modal.js";

export function openTenantExpenseOffset({ host, card, trigger, onSaved }) {
  const targets = card.quick_rent_targets.filter((target) => target.lease_uuid === card.rent_summary.lease_uuid);
  const lang = getLanguage();
  const modal = mountUnitForm(host, t("unit_roles.offset"), trigger);
  const targetInput = createEl("select", {}, targets.map((target, index) => createEl("option", {
    value: index,
    text: [
      target.payer_name, formatLocalizedDate(target.period_start, lang),
      formatCurrency(target.balance_due, target.currency, lang),
    ].join(" · "),
  })));
  const title = createEl("input", { type: "text", required: true, maxlength: 200 });
  const { start_date: start, end_date: end } = card.rent_summary;
  const referenceDate = card.reference_date < start ? start : card.reference_date;
  const date = createEl("input", {
    type: "date", required: true, value: end && referenceDate > end ? end : referenceDate,
    min: start, max: end,
  });
  const amount = createEl("input", {
    type: "text", required: true, inputmode: "decimal", "data-currency": targets[0].currency,
  });
  targetInput.addEventListener("change", () => {
    const { currency } = targets[Number(targetInput.value)];
    amount.dataset.currency = currency;
    const suffix = amount.parentElement.querySelector(".currency-input-suffix");
    if (suffix) {
      suffix.textContent = currencyNumberFormat(currency, getLanguage())
        .formatToParts(0).find((part) => part.type === "currency")?.value ?? currency;
    }
  });
  const validateAmount = () => {
    const value = Number(parseDecimalInput(amount.value));
    const limit = Number(targets[Number(targetInput.value)].balance_due);
    amount.setCustomValidity(value > 0 && value <= limit ? "" : t("unit_roles.offset_amount_invalid"));
    return amount.reportValidity();
  };
  for (const input of [amount, targetInput]) input.addEventListener("input", () => amount.setCustomValidity(""));
  modal.body.append(
    unitFormField(t("unit_roles.offset_target"), targetInput),
    unitFormField(t("unit_roles.expense_title"), title),
    unitFormField(t("unit_roles.payment_date"), date),
    unitFormField(t("unit_card.amount_paid"), amount),
  );
  let submitted;
  let key;
  modal.bindSave(async () => {
    if (!validateAmount()) return;
    const target = targets[Number(targetInput.value)];
    const payload = {
      apartment_uuid: card.apartment_uuid, charge_uuid: target.charge_uuid,
      lease_payer_uuid: target.lease_payer_uuid, title: title.value.trim(),
      amount: parseDecimalInput(amount.value), payment_date: date.value,
    };
    const serialized = JSON.stringify(payload);
    if (submitted !== serialized) {
      submitted = serialized;
      key = generateIdempotencyKey();
    }
    await recordTenantExpenseOffset(payload, { idempotencyKey: key });
    showToast(t("unit_roles.offset_saved"), { variant: "success" });
    closeDialog(modal.dialog, "saved");
    onSaved();
  });
}
