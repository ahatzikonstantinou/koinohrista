import {
  ApiError, applyCredit, createInterSiloSettlement, fetchCreditSourceSummary, refundCredit,
  reverseCreditSource, reverseInterSiloSettlement, settleInterSiloCash, withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, showToast } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay } from "../utils.js";

import {
  PAYMENT_METHODS, buildSelect, createDialog, fieldGroup, matchingReceivablesForParty,
  openReasonDialog, parsePositiveAmount, receivableLabel, showError, todayIsoDate, toMinor,
} from "./_payments_modals.js";

function matchingAdvancesForParty(vm, apartmentUuid, payer, { silo = null, currency = null } = {}) {
  if (silo !== "building") return [];
  return (vm.earmarked_advances || []).filter((adv) => {
    if (adv.status !== "issued" || Number(adv.remaining_requested || 0) <= 0) return false;
    if (adv.apartment_uuid !== apartmentUuid) return false;
    if (currency && adv.currency !== currency) return false;
    if (payer?.lease_payer_uuid && adv.lease_payer_uuid && adv.lease_payer_uuid !== payer.lease_payer_uuid) return false;
    if (payer?.unit_owner_uuid && adv.unit_owner_uuid && adv.unit_owner_uuid !== payer.unit_owner_uuid) return false;
    if (payer?.payer_type === "owner" && adv.payer_responsibility !== "owner") return false;
    if (payer && payer.payer_type !== "owner" && adv.payer_responsibility !== "tenant") return false;
    return true;
  });
}

export function openReverseCreditSourceDialog({ dialogHost, source, onCommitted }) {
  openReasonDialog({
    dialogHost, title: t("finance_v2.credit_reverse_title"), label: t("finance_v2.credit_reverse_reason_label"),
    ariaLabel: t("finance_v2.aria_credit_dialog"), toastKey: "finance_v2.credit_reversed_toast",
    onSubmit: (reason) => reverseCreditSource(source.public_uuid, { reason }), onCommitted,
  });
}

export function openReverseInterSiloDialog({ dialogHost, settlement, onCommitted }) {
  openReasonDialog({
    dialogHost, title: t("finance_v2.offset_reverse_title"), label: t("finance_v2.receipt_reverse_reason_label"),
    ariaLabel: t("finance_v2.aria_offset_dialog"), toastKey: "finance_v2.offset_reversed_toast",
    onSubmit: (reason) => reverseInterSiloSettlement(settlement.public_uuid, { reason }), onCommitted,
  });
}

export async function openApplyCreditDialog({ dialogHost, source, vm, onCommitted }) {
  const lang = getLanguage();
  let fresh;
  try { fresh = await fetchCreditSourceSummary(source.public_uuid); }
  catch (err) { showToast(err instanceof ApiError ? err.userMessage : t("errors.not_found"), { variant: "danger" }); return; }
  const party = {
    payer_type: source.payer_responsibility === "owner" ? "owner" : "tenant",
    lease_payer_uuid: source.lease_payer_uuid,
    unit_owner_uuid: source.unit_owner_uuid,
  };
  const receivableTargets = matchingReceivablesForParty(vm, source.apartment_uuid, party, {
    silo: source.silo,
    currency: fresh.currency,
    beneficiaryUuid: source.beneficiary_uuid,
  }).map((rec) => ({
    target_type: rec.target_type,
    target_uuid: rec.target_uuid,
    balance_due: rec.balance_due,
    currency: rec.currency,
    label: receivableLabel(rec, lang),
  }));
  const advanceTargets = matchingAdvancesForParty(vm, source.apartment_uuid, party, {
    silo: source.silo,
    currency: fresh.currency,
  }).map((adv) => ({
    target_type: "advance_request_payer",
    target_uuid: adv.advance_commitment_uuid,
    balance_due: adv.remaining_requested,
    currency: adv.currency,
    label: t("finance_v2.credit_target_advance_label", {
      title: adv.title || t("finance_v2.filter_advances"),
      amount: formatCurrency(adv.remaining_requested, adv.currency || fresh.currency, lang),
    }),
  }));
  const targets = [...receivableTargets, ...advanceTargets];
  if (!targets.length) { showToast(t("finance_v2.credit_no_matching_targets"), { variant: "warning" }); return; }
  const error = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const targetSel = buildSelect(targets.map((item) => ({ value: item.target_uuid, label: item.label })), targets[0].target_uuid);
  const amount = createEl("input", { type: "text", className: "input", inputmode: "decimal", required: true, "data-currency": fresh.currency, value: formatDecimalDisplay(Math.min(Number(fresh.available_amount), Number(targets[0].balance_due)), lang, { decimals: 2, useGrouping: false }) });
  targetSel.addEventListener("change", () => {
    const chosen = targets.find((item) => item.target_uuid === targetSel.value);
    if (!chosen) return;
    amount.value = formatDecimalDisplay(Math.min(Number(fresh.available_amount), Number(chosen.balance_due)), lang, { decimals: 2, useGrouping: false });
  });
  const dateInput = createEl("input", { type: "date", className: "input", required: true, value: todayIsoDate() });
  const notes = createEl("input", { type: "text", className: "input", maxlength: "500" });
  const submit = createEl("button", { type: "submit", className: "btn btn-primary", text: t("finance_v2.payer_credit_apply") });
  const form = createEl("form", { className: "stack" }, [
    error, createEl("p", { className: "text-sm text-muted", text: `${t("finance_v2.payer_credit_available")}: ${formatCurrency(fresh.available_amount, fresh.currency, lang)}` }),
    fieldGroup(t("finance_v2.manual_offset_target"), targetSel),
    createEl("div", { className: "form-grid-2" }, [fieldGroup(t("payments.field_amount"), amount), fieldGroup(t("payments.field_payment_date"), dateInput)]),
    fieldGroup(t("payments.field_notes"), notes),
    createEl("div", { className: "dialog-footer" }, [createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }), submit]),
  ]);
  const dialog = createDialog(t("finance_v2.payer_credit_apply"), form, dialogHost, t("finance_v2.aria_credit_dialog"));
  form.addEventListener("submit", (ev) => {
    ev.preventDefault(); const parsed = parsePositiveAmount(amount.value);
    const chosen = targets.find((rec) => rec.target_uuid === targetSel.value);
    if (!chosen || parsed === null) { showError(error, t("quick_payment.invalid_amount")); return; }
    if (toMinor(parsed) > toMinor(fresh.available_amount)) { showError(error, t("finance_v2.error_insufficient_credit", { available: formatCurrency(fresh.available_amount, fresh.currency, lang), requested: formatCurrency(parsed, fresh.currency, lang) })); return; }
    void withButtonLock(submit, async () => {
      try {
        await applyCredit({ credit_source_uuid: source.public_uuid, target_type: chosen.target_type, target_uuid: chosen.target_uuid, amount_base: parsed.toFixed(2), currency: fresh.currency, entry_date: dateInput.value, notes: notes.value.trim() || null });
        closeDialog(dialog); showToast(t("finance_v2.credit_applied_toast"), { variant: "success" }); await onCommitted?.();
      } catch (failure) { showError(error, failure instanceof ApiError ? failure.userMessage : t("errors.unknown_error")); }
    });
  });
  openDialog(dialog);
}

export async function openRefundCreditDialog({ dialogHost, source, onCommitted }) {
  const lang = getLanguage();
  let fresh;
  try { fresh = await fetchCreditSourceSummary(source.public_uuid); }
  catch (err) { showToast(err instanceof ApiError ? err.userMessage : t("errors.not_found"), { variant: "danger" }); return; }
  const error = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const amount = createEl("input", { type: "text", className: "input", inputmode: "decimal", required: true, "data-currency": fresh.currency, value: formatDecimalDisplay(fresh.available_amount, lang, { decimals: 2, useGrouping: false }) });
  const dateInput = createEl("input", { type: "date", className: "input", required: true, value: todayIsoDate() });
  const method = buildSelect(PAYMENT_METHODS.map((value) => ({ value, label: t(`quick_payment.method_${value}`) })), "bank_transfer");
  const notes = createEl("input", { type: "text", className: "input", maxlength: "500" });
  const submit = createEl("button", { type: "submit", className: "btn btn-primary", text: t("finance_v2.payer_credit_refund") });
  const form = createEl("form", { className: "stack" }, [
    error, createEl("p", { className: "text-sm text-muted", text: `${t("finance_v2.payer_credit_available")}: ${formatCurrency(fresh.available_amount, fresh.currency, lang)}` }),
    createEl("div", { className: "form-grid-2" }, [fieldGroup(t("payments.field_amount"), amount), fieldGroup(t("payments.field_payment_date"), dateInput)]),
    createEl("div", { className: "form-grid-2" }, [fieldGroup(t("payments.field_payment_method"), method), fieldGroup(t("payments.field_notes"), notes)]),
    createEl("div", { className: "dialog-footer" }, [createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }), submit]),
  ]);
  const dialog = createDialog(t("finance_v2.payer_credit_refund"), form, dialogHost, t("finance_v2.aria_credit_dialog"));
  form.addEventListener("submit", (ev) => {
    ev.preventDefault(); const parsed = parsePositiveAmount(amount.value);
    if (parsed === null) { showError(error, t("quick_payment.invalid_amount")); return; }
    if (toMinor(parsed) > toMinor(fresh.available_amount)) { showError(error, t("finance_v2.error_insufficient_credit", { available: formatCurrency(fresh.available_amount, fresh.currency, lang), requested: formatCurrency(parsed, fresh.currency, lang) })); return; }
    void withButtonLock(submit, async () => {
      try {
        await refundCredit({ credit_source_uuid: source.public_uuid, amount_base: parsed.toFixed(2), currency: fresh.currency, refund_date: dateInput.value, payment_method: method.value, notes: notes.value.trim() || null });
        closeDialog(dialog); showToast(t("finance_v2.credit_refunded_toast"), { variant: "success" }); await onCommitted?.();
      } catch (failure) { showError(error, failure instanceof ApiError ? failure.userMessage : t("errors.unknown_error")); }
    });
  });
  openDialog(dialog);
}

export async function openInterSiloOffsetDialog({ dialogHost, source, vm, onCommitted }) {
  const lang = getLanguage();
  let fresh;
  try { fresh = await fetchCreditSourceSummary(source.public_uuid); }
  catch (err) { showToast(err instanceof ApiError ? err.userMessage : t("errors.not_found"), { variant: "danger" }); return; }
  const targets = matchingReceivablesForParty(vm, source.apartment_uuid, {
    payer_type: source.payer_responsibility === "owner" ? "owner" : "tenant",
    lease_payer_uuid: source.lease_payer_uuid, unit_owner_uuid: source.unit_owner_uuid,
  }, { oppositeSilo: source.silo, currency: fresh.currency });
  if (!targets.length) { showToast(t("finance_v2.offset_no_opposite_targets"), { variant: "warning" }); return; }
  const error = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const targetSel = buildSelect(targets.map((rec) => ({ value: rec.target_uuid, label: receivableLabel(rec, lang) })), targets[0].target_uuid);
  const amount = createEl("input", { type: "text", className: "input", inputmode: "decimal", required: true, "data-currency": fresh.currency, value: formatDecimalDisplay(Math.min(Number(fresh.available_amount), Number(targets[0].balance_due)), lang, { decimals: 2, useGrouping: false }) });
  const dateInput = createEl("input", { type: "date", className: "input", required: true, value: todayIsoDate() });
  const notes = createEl("input", { type: "text", className: "input", maxlength: "500" });
  const submit = createEl("button", { type: "submit", className: "btn btn-primary", text: t("finance_v2.manual_offset_confirm") });
  const form = createEl("form", { className: "stack" }, [
    error, fieldGroup(t("finance_v2.manual_offset_target"), targetSel),
    createEl("div", { className: "form-grid-2" }, [fieldGroup(t("finance_v2.manual_offset_amount"), amount), fieldGroup(t("payments.field_payment_date"), dateInput)]),
    fieldGroup(t("finance_v2.manual_offset_note"), notes),
    createEl("div", { className: "dialog-footer" }, [createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }), submit]),
  ]);
  const dialog = createDialog(t("finance_v2.manual_offset_title"), form, dialogHost, t("finance_v2.aria_offset_dialog"));
  form.addEventListener("submit", (ev) => {
    ev.preventDefault(); const parsed = parsePositiveAmount(amount.value);
    const chosen = targets.find((rec) => rec.target_uuid === targetSel.value);
    if (!chosen || parsed === null) { showError(error, t("quick_payment.invalid_amount")); return; }
    void withButtonLock(submit, async () => {
      try {
        await createInterSiloSettlement({ credit_source_uuid: source.public_uuid, target_type: chosen.target_type, target_uuid: chosen.target_uuid, amount_base: parsed.toFixed(2), currency: fresh.currency, settlement_date: dateInput.value, notes: notes.value.trim() || null });
        closeDialog(dialog); showToast(t("finance_v2.offset_created_toast"), { variant: "success" }); await onCommitted?.();
      } catch (failure) { showError(error, failure instanceof ApiError ? failure.userMessage : t("errors.unknown_error")); }
    });
  });
  openDialog(dialog);
}

export function openInterSiloCashDialog({ dialogHost, settlement, onCommitted }) {
  const error = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const dateInput = createEl("input", { type: "date", className: "input", required: true, value: todayIsoDate() });
  const method = buildSelect(PAYMENT_METHODS.map((value) => ({ value, label: t(`quick_payment.method_${value}`) })), "bank_transfer");
  const ref = createEl("input", { type: "text", className: "input", maxlength: "120" });
  const submit = createEl("button", { type: "submit", className: "btn btn-primary", text: t("finance_v2.offset_cash_settle_action") });
  const form = createEl("form", { className: "stack" }, [
    error, createEl("div", { className: "form-grid-2" }, [fieldGroup(t("payments.field_payment_date"), dateInput), fieldGroup(t("payments.field_payment_method"), method)]),
    fieldGroup(t("payments.field_reference"), ref),
    createEl("div", { className: "dialog-footer" }, [createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }), submit]),
  ]);
  const dialog = createDialog(t("finance_v2.offset_cash_title"), form, dialogHost, t("finance_v2.aria_offset_dialog"));
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    void withButtonLock(submit, async () => {
      try {
        await settleInterSiloCash(settlement.public_uuid, { settlement_date: dateInput.value, payment_method: method.value, reference_code: ref.value.trim() || null });
        closeDialog(dialog); showToast(t("finance_v2.offset_cash_settled_toast"), { variant: "success" }); await onCommitted?.();
      } catch (failure) { showError(error, failure instanceof ApiError ? failure.userMessage : t("errors.unknown_error")); }
    });
  });
  openDialog(dialog);
}
