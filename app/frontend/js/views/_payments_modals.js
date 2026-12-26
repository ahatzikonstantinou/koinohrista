/**
 * Unified receipt recording, editing, reversal, credit & inter-silo settlement dialogs.
 * All visible text uses i18n keys (`t(...)`), decimal fields use `inputmode="decimal"`,
 * and zero `data-guide-id` attributes are placed inside `<dialog>`.
 */

import {
  ApiError, applyCredit, createInterSiloSettlement, createPayment, deletePaymentAllocation,
  fetchCreditSourceSummary, getPaymentReceiptPdfUrl, refundCredit, reverseCreditSource,
  reverseInterSiloSettlement, reversePayment, settleInterSiloCash, updatePayment, withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay, parseDecimalInput } from "../utils.js";

const PAYMENT_METHODS = ["bank_transfer", "cash", "card", "standing_order", "check", "sepa", "other"];

function todayIsoDate() { return new Date().toISOString().slice(0, 10); }
function toMinor(value) { return Math.round(Number(value || 0) * 100); }

function buildSelect(options, selectedValue, attrs = {}) {
  const select = createEl("select", { className: "input", ...attrs });
  for (const option of options) {
    const node = createEl("option", { value: option.value, text: option.label });
    node.selected = String(option.value) === String(selectedValue ?? "");
    select.appendChild(node);
  }
  return select;
}

function fieldGroup(label, control) {
  return createEl("label", { className: "field" }, [
    createEl("span", { className: "field-label", text: label }), control,
  ]);
}

function receivableLabel(rec, lang) {
  const kind = rec.collection_mode === "standalone"
    ? (rec.title || t("finance_v2.filter_standalone"))
    : t("finance_v2.filter_common_charges");
  const period = rec.billing_year && rec.billing_month
    ? ` (${String(rec.billing_month).padStart(2, "0")}/${rec.billing_year})` : "";
  return `${kind}${period} · ${formatCurrency(rec.balance_due, rec.currency || "EUR", lang)}`;
}

function allocationTargetLabel(allocation) {
  if (allocation.expense_bill_title) return allocation.expense_bill_title;
  if (allocation.target_type === "specific_bill") return t("payments.allocation_target_bill");
  if (allocation.target_type === "rent") return t("payments.allocation_target_rent");
  if (allocation.common_charge_assessment_uuid) return t("payments.allocation_target_common_charges");
  return t("payments.allocation_target_unassigned");
}

function formatAllocationTarget(allocation) {
  const period = allocation.billing_year && allocation.billing_month
    ? ` (${String(allocation.billing_month).padStart(2, "0")}/${allocation.billing_year})` : "";
  return `${allocationTargetLabel(allocation)}${period}`;
}

function createDialog(title, body, dialogHost, ariaLabel = null) {
  const dialog = createEl("dialog", { className: "dialog", ...(ariaLabel ? { "aria-label": ariaLabel } : {}) }, [
    createEl("div", { className: "dialog-header" }, [
      createEl("h2", { className: "dialog-title", text: title }),
      createEl("button", { type: "button", className: "btn btn-ghost", "data-dialog-close": true, "aria-label": t("actions.close"), text: "×" }),
    ]),
    body,
  ]);
  setChildren(dialogHost, [dialog]);
  setupDialog(dialog);
  return dialog;
}

function populatePayerSelect(select, apartment) {
  setChildren(select, (apartment?.payers || []).map((payer, index) =>
    createEl("option", { value: String(index), text: `${payer.payer_name} (${t(`payments.payer_type_${payer.payer_type}`)})` }),
  ));
}

function showError(box, message) { box.textContent = message; box.hidden = false; }

function matchingReceivablesForParty(vm, apartmentUuid, payer, { silo = null, oppositeSilo = null, currency = null, beneficiaryUuid = null } = {}) {
  return (vm.open_receivables || []).filter((rec) => {
    if (rec.apartment_uuid !== apartmentUuid || Number(rec.balance_due || 0) <= 0) return false;
    if (currency && rec.currency !== currency) return false;
    if (silo && rec.silo !== silo) return false;
    if (oppositeSilo && (rec.silo === oppositeSilo || !["building", "ownership"].includes(rec.silo))) return false;
    if (beneficiaryUuid && rec.beneficiary_uuid !== beneficiaryUuid) return false;
    if (payer?.lease_payer_uuid && rec.lease_payer_uuid && rec.lease_payer_uuid !== payer.lease_payer_uuid) return false;
    if (payer?.unit_owner_uuid && rec.unit_owner_uuid && rec.unit_owner_uuid !== payer.unit_owner_uuid) return false;
    if (payer?.payer_type === "owner" && rec.payer_responsibility !== "owner") return false;
    if (payer && payer.payer_type !== "owner" && rec.payer_responsibility !== "tenant") return false;
    return true;
  });
}

export function openCreatePaymentDialog({ dialogHost, vm, onCommitted }) {
  const apartments = (vm.apartments || []).filter((apt) => apt.can_write);
  if (!apartments.length) { showToast(t("quick_payment.no_writable_units"), { variant: "warning" }); return; }
  const lang = getLanguage();
  const currency = vm.base_currency || "EUR";
  const error = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const aptSelect = buildSelect(apartments.map((item) => ({ value: item.public_uuid, label: item.name })), apartments[0].public_uuid, { "data-field": "payment-apartment" });
  const payerSelect = createEl("select", { className: "input", "data-field": "payment-payer" });
  const modeSelect = buildSelect([
    { value: "fifo", label: t("finance_v2.receipt_allocation_fifo") },
    { value: "manual", label: t("finance_v2.receipt_allocation_manual") },
  ], "fifo", { "data-field": "payment-mode" });
  const amountInput = createEl("input", { type: "text", className: "input", inputmode: "decimal", required: true, autocomplete: "off", "data-field": "payment-amount", placeholder: t("quick_payment.amount_placeholder") });
  const dateInput = createEl("input", { type: "date", className: "input", required: true, "data-field": "payment-date", value: todayIsoDate() });
  const methodSelect = buildSelect(PAYMENT_METHODS.map((value) => ({ value, label: t(`quick_payment.method_${value}`) })), "bank_transfer", { "data-field": "payment-method" });
  const refInput = createEl("input", { type: "text", className: "input", maxlength: "128", "data-field": "payment-reference", placeholder: t("quick_payment.reference_placeholder") });
  const notesInput = createEl("input", { type: "text", className: "input", maxlength: "500", "data-field": "payment-notes" });
  const targetsBox = createEl("div", { className: "stack-xs", hidden: true });
  const previewBox = createEl("div", { className: "text-sm text-muted", "aria-live": "polite" });
  const selectedRows = new Map();

  function currentAptAndPayer() {
    const apt = apartments.find((item) => item.public_uuid === aptSelect.value);
    const payer = apt?.payers?.[Number(payerSelect.value || 0)] || null;
    return { apt, payer };
  }

  function refreshPreview() {
    const parsedAmt = parseDecimalInput(amountInput.value);
    const amount = parsedAmt !== null && Number.isFinite(parsedAmt) && parsedAmt > 0 ? parsedAmt : 0;
    if (modeSelect.value === "manual") {
      let selTotal = 0;
      for (const entry of selectedRows.values()) {
        if (!entry.checkbox.checked) continue;
        const val = parseDecimalInput(entry.input.value);
        if (val !== null && Number.isFinite(val) && val > 0) selTotal += val;
      }
      const surplus = Math.max(0, (toMinor(amount) - toMinor(selTotal)) / 100);
      const parts = [t("finance_v2.receipt_selected_total", { amount: formatCurrency(selTotal, currency, lang) })];
      if (surplus > 0) parts.push(t("finance_v2.receipt_surplus_preview", { amount: formatCurrency(surplus, currency, lang) }));
      previewBox.textContent = parts.join(" · ");
      return;
    }
    const { apt, payer } = currentAptAndPayer();
    const openSum = matchingReceivablesForParty(vm, apt?.public_uuid, payer, { currency })
      .reduce((acc, rec) => acc + Number(rec.balance_due || 0), 0);
    const surplus = amount > openSum ? (toMinor(amount) - toMinor(openSum)) / 100 : 0;
    previewBox.textContent = surplus > 0
      ? t("finance_v2.receipt_surplus_preview", { amount: formatCurrency(surplus, currency, lang) }) : "";
  }

  function renderTargets() {
    selectedRows.clear();
    const isManual = modeSelect.value === "manual";
    targetsBox.hidden = !isManual;
    if (!isManual) { setChildren(targetsBox, []); refreshPreview(); return; }
    const { apt, payer } = currentAptAndPayer();
    const recs = matchingReceivablesForParty(vm, apt?.public_uuid, payer, { currency });
    if (!recs.length) {
      setChildren(targetsBox, [createEl("p", { className: "text-xs text-muted", text: t("finance_v2.receipt_no_open_targets") })]);
      refreshPreview();
      return;
    }
    const rows = recs.map((rec) => {
      const label = receivableLabel(rec, lang);
      const checkbox = createEl("input", { type: "checkbox", "aria-label": t("finance_v2.receipt_select_target_label", { target: label }), "data-target-uuid": rec.target_uuid });
      const input = createEl("input", {
        type: "text", className: "input input-sm", inputmode: "decimal", autocomplete: "off",
        disabled: true, value: formatDecimalDisplay(rec.balance_due, 2, lang),
      });
      checkbox.addEventListener("change", () => { input.disabled = !checkbox.checked; refreshPreview(); });
      input.addEventListener("input", refreshPreview);
      selectedRows.set(rec.target_uuid, { rec, checkbox, input });
      return createEl("div", { className: "cluster-between" }, [
        createEl("label", { className: "cluster" }, [checkbox, createEl("span", { className: "text-sm", text: label })]),
        input,
      ]);
    });
    setChildren(targetsBox, rows);
    refreshPreview();
  }

  populatePayerSelect(payerSelect, apartments[0]);
  aptSelect.addEventListener("change", () => {
    populatePayerSelect(payerSelect, apartments.find((item) => item.public_uuid === aptSelect.value));
    renderTargets();
  });
  payerSelect.addEventListener("change", renderTargets);
  modeSelect.addEventListener("change", renderTargets);
  amountInput.addEventListener("input", refreshPreview);
  renderTargets();

  const submitBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("finance_v2.receipt_confirm_action") });
  const form = createEl("form", { className: "stack", "data-form": "unified-payment" }, [
    error,
    createEl("div", { className: "form-grid-2" }, [fieldGroup(t("payments.field_apartment"), aptSelect), fieldGroup(t("quick_payment.payer_label"), payerSelect)]),
    createEl("div", { className: "form-grid-2" }, [fieldGroup(t("finance_v2.receipt_allocation_mode_label"), modeSelect), fieldGroup(`${t("payments.field_amount")} (${currency})`, amountInput)]),
    targetsBox,
    previewBox,
    createEl("div", { className: "form-grid-2" }, [fieldGroup(t("payments.field_payment_date"), dateInput), fieldGroup(t("payments.field_payment_method"), methodSelect)]),
    createEl("div", { className: "form-grid-2" }, [fieldGroup(t("payments.field_reference"), refInput), fieldGroup(t("payments.field_notes"), notesInput)]),
    createEl("div", { className: "dialog-footer" }, [
      createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }),
      submitBtn,
    ]),
  ]);
  const dialog = createDialog(t("payments.modal_create_title"), form, dialogHost);

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    error.hidden = true;
    const parsedAmt = parseDecimalInput(amountInput.value);
    if (parsedAmt === null || !Number.isFinite(parsedAmt) || parsedAmt <= 0 || !dateInput.value) {
      showError(error, t("quick_payment.invalid_amount")); return;
    }
    const { apt, payer } = currentAptAndPayer();
    const payload = {
      building_uuid: vm.building_uuid, apartment_uuid: apt.public_uuid,
      lease_uuid: payer?.lease_uuid || null, lease_payer_uuid: payer?.lease_payer_uuid || null,
      unit_owner_uuid: payer?.unit_owner_uuid || null, amount_base: parsedAmt.toFixed(2),
      currency, payment_date: dateInput.value, payment_method: methodSelect.value,
      reference_code: refInput.value.trim() || null, notes: notesInput.value.trim() || null,
      target_type: "mixed",
    };
    if (modeSelect.value === "manual") {
      const selectedAmounts = {};
      let sumMinor = 0;
      for (const { rec, checkbox, input } of selectedRows.values()) {
        if (!checkbox.checked) continue;
        const val = parseDecimalInput(input.value);
        if (val === null || !Number.isFinite(val) || val <= 0) { showError(error, t("quick_payment.invalid_amount")); return; }
        if (toMinor(val) > toMinor(rec.balance_due)) {
          showError(error, t("finance_v2.error_amount_exceeds_balance", { balance: formatCurrency(rec.balance_due, rec.currency || currency, lang) })); return;
        }
        selectedAmounts[rec.target_uuid] = val.toFixed(2);
        sumMinor += toMinor(val);
      }
      if (!Object.keys(selectedAmounts).length) { showError(error, t("finance_v2.error_missing_target")); return; }
      if (sumMinor > toMinor(parsedAmt)) { showError(error, t("quick_payment.invalid_amount")); return; }
      payload.selected_amounts = selectedAmounts;
      const surplusMinor = toMinor(parsedAmt) - sumMinor;
      if (surplusMinor > 0) payload.credit_amount = (surplusMinor / 100).toFixed(2);
    }
    void withButtonLock(submitBtn, async () => {
      try {
        const created = await createPayment(payload);
        closeDialog(dialog);
        showToast(t("payments.created_toast", { amount: formatCurrency(parsedAmt, currency, lang) }), { variant: "success" });
        if (created?.verification_status === "verified" && created?.public_uuid) {
          const receiptUrl = getPaymentReceiptPdfUrl(created.public_uuid);
          const link = createEl("a", { className: "btn btn-secondary btn-sm", href: receiptUrl, target: "_blank", rel: "noopener", text: t("finance_v2.receipt_open_receipt_pdf") });
          setChildren(dialogHost, [createDialog(t("payments.created_toast", { amount: formatCurrency(parsedAmt, currency, lang) }), createEl("div", { className: "stack" }, [link]), dialogHost)]);
          openDialog(dialogHost.querySelector("dialog"));
        }
        await onCommitted?.();
      } catch (failure) {
        showError(error, failure instanceof ApiError ? failure.userMessage : t("errors.unknown_error"));
      }
    });
  });
  openDialog(dialog);
}

export function openEditPaymentDialog({ dialogHost, item, onCommitted }) {
  const lang = getLanguage(); const currency = item.base_currency || "EUR";
  const error = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  let allocations = Array.isArray(item.allocations) ? [...item.allocations] : [];
  const amount = createEl("input", { type: "text", className: "input", inputmode: "decimal", required: true, value: String(item.amount_base ?? "") });
  const date = createEl("input", { type: "date", className: "input", required: true, value: String(item.payment_date || "").slice(0, 10) });
  const method = buildSelect(PAYMENT_METHODS.map((value) => ({ value, label: t(`quick_payment.method_${value}`) })), item.payment_method || "bank_transfer");
  const reference = createEl("input", { type: "text", className: "input", maxlength: "128", value: item.reference_code || "", placeholder: t("quick_payment.reference_placeholder") });
  const notes = createEl("input", { type: "text", className: "input", maxlength: "500", value: item.notes || "" });
  const links = createEl("div", { className: "stack-xs" });
  function renderAllocations() {
    if (!allocations.length) { setChildren(links, [createEl("p", { className: "text-xs text-muted", text: t("payments.allocations_none") })]); return; }
    const rows = allocations.map((allocation) => {
      const unlink = createEl("button", { type: "button", className: "btn btn-danger btn-sm", text: t("payments.action_unlink") });
      unlink.addEventListener("click", () => void withButtonLock(unlink, async () => {
        try {
          await deletePaymentAllocation(item.public_uuid, allocation.public_uuid);
          allocations = allocations.filter((entry) => entry.public_uuid !== allocation.public_uuid);
          renderAllocations(); showToast(t("payments.unlink_toast"), { variant: "success" }); await onCommitted?.();
        } catch (failure) { showError(error, failure instanceof ApiError ? failure.userMessage : t("errors.unknown_error")); }
      }));
      return createEl("div", { className: "cluster-between" }, [
        createEl("span", { className: "text-sm", text: formatAllocationTarget(allocation) }),
        createEl("div", { className: "cluster" }, [createEl("strong", { className: "text-sm numeric", text: formatCurrency(allocation.allocated_amount ?? 0, currency, lang) }), unlink]),
      ]);
    });
    setChildren(links, [createEl("span", { className: "field-label", text: t("payments.allocations_title") }), ...rows]);
  }
  renderAllocations();
  const submit = createEl("button", { type: "submit", className: "btn btn-primary", text: t("actions.save") });
  const form = createEl("form", { className: "stack" }, [
    error,
    createEl("div", { className: "form-grid-2" }, [fieldGroup(t("payments.field_amount"), amount), fieldGroup(t("payments.field_payment_date"), date)]),
    createEl("div", { className: "form-grid-2" }, [fieldGroup(t("payments.field_payment_method"), method), fieldGroup(t("payments.field_reference"), reference)]),
    fieldGroup(t("payments.field_notes"), notes), links,
    createEl("div", { className: "dialog-footer" }, [createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }), submit]),
  ]);
  const dialog = createDialog(t("payments.modal_edit_title"), form, dialogHost);
  form.addEventListener("submit", (event) => {
    event.preventDefault(); const parsed = parseDecimalInput(amount.value);
    if (parsed === null || !Number.isFinite(parsed) || parsed <= 0 || !date.value) { showError(error, t("quick_payment.invalid_amount")); return; }
    void withButtonLock(submit, async () => {
      try {
        await updatePayment(item.public_uuid, { amount_base: parsed.toFixed(2), payment_date: date.value, payment_method: method.value, reference_code: reference.value.trim(), notes: notes.value.trim() });
        closeDialog(dialog); showToast(t("payments.updated_toast"), { variant: "success" }); await onCommitted?.();
      } catch (failure) { showError(error, failure instanceof ApiError ? failure.userMessage : t("errors.unknown_error")); }
    });
  });
  openDialog(dialog);
}

function openReasonDialog({ dialogHost, title, label, ariaLabel, toastKey, onSubmit, onCommitted }) {
  const error = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const reason = createEl("input", { type: "text", className: "input", required: true, maxlength: "500" });
  const submit = createEl("button", { type: "submit", className: "btn btn-danger", text: t("finance_v2.payer_credit_reverse") });
  const form = createEl("form", { className: "stack" }, [
    error, fieldGroup(label, reason),
    createEl("div", { className: "dialog-footer" }, [createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }), submit]),
  ]);
  const dialog = createDialog(title, form, dialogHost, ariaLabel);
  form.addEventListener("submit", (ev) => {
    ev.preventDefault(); const trimmed = reason.value.trim();
    if (!trimmed) { showError(error, t("errors.validation_error")); return; }
    void withButtonLock(submit, async () => {
      try { await onSubmit(trimmed); closeDialog(dialog); showToast(t(toastKey), { variant: "success" }); await onCommitted?.(); }
      catch (failure) { showError(error, failure instanceof ApiError ? failure.userMessage : t("errors.unknown_error")); }
    });
  });
  openDialog(dialog);
}

export function openReversePaymentDialog({ dialogHost, item, onCommitted }) {
  openReasonDialog({
    dialogHost, title: t("finance_v2.receipt_reverse_title"), label: t("finance_v2.receipt_reverse_reason_label"),
    ariaLabel: t("finance_v2.receipt_reverse_title"), toastKey: "finance_v2.receipt_reversed_toast",
    onSubmit: (reason) => reversePayment(item.public_uuid, reason), onCommitted,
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
  const targets = matchingReceivablesForParty(vm, source.apartment_uuid, {
    payer_type: source.payer_responsibility === "owner" ? "owner" : "tenant",
    lease_payer_uuid: source.lease_payer_uuid, unit_owner_uuid: source.unit_owner_uuid,
  }, { silo: source.silo, currency: fresh.currency, beneficiaryUuid: source.beneficiary_uuid });
  if (!targets.length) { showToast(t("finance_v2.credit_no_matching_targets"), { variant: "warning" }); return; }
  const error = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const targetSel = buildSelect(targets.map((rec) => ({ value: rec.target_uuid, label: receivableLabel(rec, lang) })), targets[0].target_uuid);
  const amount = createEl("input", { type: "text", className: "input", inputmode: "decimal", required: true, value: formatDecimalDisplay(Math.min(Number(fresh.available_amount), Number(targets[0].balance_due)), 2, lang) });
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
    ev.preventDefault(); const parsed = parseDecimalInput(amount.value);
    const chosen = targets.find((rec) => rec.target_uuid === targetSel.value);
    if (!chosen || parsed === null || !Number.isFinite(parsed) || parsed <= 0) { showError(error, t("quick_payment.invalid_amount")); return; }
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
  const amount = createEl("input", { type: "text", className: "input", inputmode: "decimal", required: true, value: formatDecimalDisplay(fresh.available_amount, 2, lang) });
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
    ev.preventDefault(); const parsed = parseDecimalInput(amount.value);
    if (parsed === null || !Number.isFinite(parsed) || parsed <= 0) { showError(error, t("quick_payment.invalid_amount")); return; }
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
  const amount = createEl("input", { type: "text", className: "input", inputmode: "decimal", required: true, value: formatDecimalDisplay(Math.min(Number(fresh.available_amount), Number(targets[0].balance_due)), 2, lang) });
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
    ev.preventDefault(); const parsed = parseDecimalInput(amount.value);
    const chosen = targets.find((rec) => rec.target_uuid === targetSel.value);
    if (!chosen || parsed === null || !Number.isFinite(parsed) || parsed <= 0) { showError(error, t("quick_payment.invalid_amount")); return; }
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
