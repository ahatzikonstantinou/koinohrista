import {
  ApiError, createPayment, deletePaymentAllocation, getPaymentReceiptPdfUrl,
  reversePayment, updatePayment, withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay, parseDecimalInput } from "../utils.js";

export const PAYMENT_METHODS = ["bank_transfer", "cash", "card", "standing_order", "check", "sepa", "other"];

export function todayIsoDate() { return new Date().toISOString().slice(0, 10); }
export function toMinor(value) { return Math.round(Number(value || 0) * 100); }
export function parsePositiveAmount(raw) {
  const n = parseDecimalInput(raw);
  return n !== null && Number.isFinite(Number(n)) && Number(n) > 0 ? Number(n) : null;
}

export function buildSelect(options, selectedValue, attrs = {}) {
  const select = createEl("select", { className: "input", ...attrs });
  for (const option of options) {
    const node = createEl("option", { value: option.value, text: option.label });
    node.selected = String(option.value) === String(selectedValue ?? "");
    select.appendChild(node);
  }
  return select;
}

export function fieldGroup(label, control) {
  return createEl("label", { className: "field" }, [
    createEl("span", { className: "field-label", text: label }), control,
  ]);
}

export function receivableLabel(rec, lang) {
  const kind = rec.collection_mode === "standalone"
    ? (rec.title || t("finance_v2.filter_standalone"))
    : t("finance_v2.filter_common_charges");
  const period = rec.billing_year && rec.billing_month
    ? ` (${String(rec.billing_month).padStart(2, "0")}/${rec.billing_year})` : "";
  return `${kind}${period} · ${formatCurrency(rec.balance_due, rec.currency || "EUR", lang)}`;
}

export function createDialog(title, body, dialogHost, ariaLabel = null) {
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

export function showError(box, message) { box.textContent = message; box.hidden = false; }

export function matchingReceivablesForParty(vm, apartmentUuid, payer, { silo = null, oppositeSilo = null, currency = null, beneficiaryUuid = null } = {}) {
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

export function openReasonDialog({ dialogHost, title, label, ariaLabel, toastKey, onSubmit, onCommitted }) {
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

function sortReceivablesFifo(recs) {
  return [...recs].sort((a, b) =>
    (a.billing_year || 9999) - (b.billing_year || 9999)
    || (a.billing_month || 99) - (b.billing_month || 99)
    || String(a.due_date || "9999-12-31").localeCompare(String(b.due_date || "9999-12-31"))
  );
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

function populatePayerSelect(select, apartment) {
  setChildren(select, (apartment?.payers || []).map((payer, index) => {
    const typeLabel = t(`payments.payer_type_${payer.payer_type}`);
    const partyLabel = payer.payer_name ? `${payer.payer_name} (${typeLabel})` : typeLabel;
    const text = payer.collection_beneficiary ? `${partyLabel} · ${payer.collection_beneficiary}` : partyLabel;
    return createEl("option", { value: String(index), text });
  }));
}

function scopedCollectionApartments(apartments, receivables, collectionType) {
  const groupsByApartment = new Map();
  for (const receivable of receivables) {
    const { apartment_uuid, payer_responsibility, lease_uuid, lease_payer_uuid,
      unit_owner_uuid, silo, beneficiary_uuid } = receivable;
    const groups = groupsByApartment.get(apartment_uuid) || new Map();
    const relationship = [payer_responsibility, lease_uuid, lease_payer_uuid, unit_owner_uuid, silo, beneficiary_uuid].join(":");
    const group = groups.get(relationship) || [];
    group.push(receivable);
    groups.set(relationship, group);
    groupsByApartment.set(apartment_uuid, groups);
  }
  return apartments.filter((apt) => groupsByApartment.has(apt.public_uuid)).map((apt) => ({
    ...apt,
    payers: [...groupsByApartment.get(apt.public_uuid).values()].map((receivables) => {
      const rec = receivables[0];
      const existing = (apt.payers || []).find((payer) =>
        (payer.payer_type === "owner") === (rec.payer_responsibility === "owner")
        && (payer.lease_uuid || null) === (rec.lease_uuid || null)
        && (payer.lease_payer_uuid || null) === (rec.lease_payer_uuid || null)
        && (payer.unit_owner_uuid || null) === (rec.unit_owner_uuid || null),
      );
      return {
        payer_type: existing?.payer_type || rec.payer_responsibility,
        payer_name: rec.payer_name || existing?.payer_name,
        lease_uuid: rec.lease_uuid, lease_payer_uuid: rec.lease_payer_uuid,
        unit_owner_uuid: rec.unit_owner_uuid,
        collection_beneficiary: collectionType === "specific_bill" ? rec.beneficiary_name : null,
        receivables,
      };
    }),
  }));
}

export function openCreatePaymentDialog({
  dialogHost, vm, onCommitted, lockedApartmentUuid = null, collectionType = null,
  preferredTargetUuid = null, returnFocusTo = null,
}) {
  const lang = getLanguage();
  const currency = vm.base_currency || "EUR";
  const writableApartments = (vm.apartments || []).filter((apt) => apt.can_write);
  const receivableType = collectionType === "specific_bill" ? "expense_allocation" : collectionType;
  const receivables = collectionType ? (vm.open_receivables || []).filter((rec) =>
    rec.can_record_payment && rec.target_type === receivableType
    && rec.currency === currency && Number(rec.balance_due) > 0) : [];
  const apartments = collectionType
    ? scopedCollectionApartments(writableApartments, receivables, collectionType)
    : writableApartments;
  const preferred = preferredTargetUuid
    ? receivables.find((rec) => rec.target_uuid === preferredTargetUuid
      && (!lockedApartmentUuid || rec.apartment_uuid === lockedApartmentUuid))
    : null;
  const lockedApt = lockedApartmentUuid ? apartments.find((item) => item.public_uuid === lockedApartmentUuid) : null;
  const initialApt = lockedApt || (preferred && apartments.find((item) => item.public_uuid === preferred.apartment_uuid))
    || apartments[0];
  const preferredPayerIndex = preferred ? initialApt?.payers.findIndex((payer) => payer.receivables.includes(preferred)) : 0;
  if (!initialApt || (collectionType && (
    (lockedApartmentUuid && !lockedApt) || (preferredTargetUuid && (!preferred || preferredPayerIndex < 0))
  ))) {
    const message = collectionType ? "finance_v2.receipt_no_open_targets" : "quick_payment.no_writable_units";
    showToast(t(message), { variant: "warning" });
    return;
  }

  const error = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const aptSelect = buildSelect(apartments.map((item) => ({ value: item.public_uuid, label: item.name })), initialApt.public_uuid, { "data-field": "payment-apartment", disabled: Boolean(lockedApt) });
  const payerSelect = createEl("select", { className: "input", "data-field": "payment-payer" });
  const modeSelect = buildSelect([
    { value: "fifo", label: t("finance_v2.receipt_allocation_fifo") },
    { value: "manual", label: t("finance_v2.receipt_allocation_manual") },
  ], preferred ? "manual" : "fifo", { "data-field": "payment-mode" });
  const amountInput = createEl("input", { type: "text", className: "input", inputmode: "decimal", required: true, autocomplete: "off", "data-currency": currency, "data-field": "payment-amount", placeholder: t("quick_payment.amount_placeholder") });
  const dateInput = createEl("input", { type: "date", className: "input", required: true, "data-field": "payment-date", value: todayIsoDate() });
  const methodSelect = buildSelect(PAYMENT_METHODS.map((value) => ({ value, label: t(`quick_payment.method_${value}`) })), "bank_transfer", { "data-field": "payment-method" });
  const refInput = createEl("input", { type: "text", className: "input", maxlength: "128", "data-field": "payment-reference", placeholder: t("quick_payment.reference_placeholder") });
  const notesInput = createEl("input", { type: "text", className: "input", maxlength: "500", "data-field": "payment-notes" });
  const actualPayer = createEl("input", { type: "text", maxlength: "200" });
  const targetsBox = createEl("div", { className: "stack-xs", hidden: true });
  const previewBox = createEl("div", { className: "text-sm text-muted", "aria-live": "polite" });
  const selectedRows = new Map();

  function currentAptAndPayer() {
    const apt = apartments.find((item) => item.public_uuid === aptSelect.value);
    const payer = apt?.payers?.[Number(payerSelect.value || 0)] || null;
    return { apt, payer };
  }

  function currentReceivables() {
    const { apt, payer } = currentAptAndPayer();
    return collectionType ? payer?.receivables || []
      : matchingReceivablesForParty(vm, apt?.public_uuid, payer, { currency });
  }

  function refreshPreview() {
    const amount = parsePositiveAmount(amountInput.value) ?? 0;
    if (modeSelect.value === "manual") {
      let selTotal = 0;
      for (const entry of selectedRows.values()) {
        if (!entry.checkbox.checked) continue;
        const val = parsePositiveAmount(entry.input.value);
        if (val !== null) selTotal += val;
      }
      const surplus = Math.max(0, (toMinor(amount) - toMinor(selTotal)) / 100);
      const parts = [t("finance_v2.receipt_selected_total", { amount: formatCurrency(selTotal, currency, lang) })];
      if (surplus > 0) parts.push(t("finance_v2.receipt_surplus_preview", { amount: formatCurrency(surplus, currency, lang) }));
      previewBox.textContent = parts.join(" · ");
      return;
    }
    const openSum = currentReceivables()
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
    const recs = currentReceivables();
    if (!recs.length) {
      setChildren(targetsBox, [createEl("p", { className: "text-xs text-muted", text: t("finance_v2.receipt_no_open_targets") })]);
      refreshPreview();
      return;
    }
    const rows = recs.map((rec) => {
      const label = receivableLabel(rec, lang);
      const checked = rec === preferred;
      const checkbox = createEl("input", { type: "checkbox", checked,
        "aria-label": t("finance_v2.receipt_select_target_label", { target: label }), "data-target-uuid": rec.target_uuid });
      const input = createEl("input", {
        type: "text", className: "input input-sm", inputmode: "decimal", autocomplete: "off",
        "aria-label": `${t("payments.field_amount")} · ${label}`,
        "data-currency": rec.currency || currency,
        disabled: !checked, value: formatDecimalDisplay(rec.balance_due, lang, { decimals: 2, useGrouping: false }),
      });
      const amountEditor = createEl("div", { hidden: !checked }, [input]);
      checkbox.addEventListener("change", () => {
        amountEditor.hidden = !checkbox.checked;
        input.disabled = !checkbox.checked;
        refreshPreview();
      });
      input.addEventListener("input", refreshPreview);
      selectedRows.set(rec.target_uuid, { rec, checkbox, input });
      return createEl("div", { className: "cluster-between" }, [
        createEl("label", { className: "cluster" }, [checkbox, createEl("span", { className: "text-sm", text: label })]),
        amountEditor,
      ]);
    });
    setChildren(targetsBox, rows);
    refreshPreview();
  }

  function prefillPayerAmount() {
    const amt = currentReceivables().reduce((acc, rec) => acc + Number(rec.balance_due || 0), 0);
    amountInput.value = amt > 0 ? formatDecimalDisplay(amt, lang, { useGrouping: false }) : "";
  }

  populatePayerSelect(payerSelect, initialApt);
  if (preferred) {
    payerSelect.value = String(preferredPayerIndex);
    amountInput.value = formatDecimalDisplay(preferred.balance_due, lang, { useGrouping: false });
  } else {
    prefillPayerAmount();
  }
  aptSelect.addEventListener("change", () => {
    populatePayerSelect(payerSelect, apartments.find((item) => item.public_uuid === aptSelect.value));
    prefillPayerAmount();
    renderTargets();
  });
  payerSelect.addEventListener("change", () => {
    prefillPayerAmount();
    renderTargets();
  });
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
    fieldGroup(t("payments.actual_payer_name"), actualPayer),
    createEl("div", { className: "dialog-footer" }, [
      createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }),
      submitBtn,
    ]),
  ]);
  const titleKey = collectionType === "common_charge_assessment"
    ? "actions.record_common_collection" : "payments.modal_create_title";
  const dialog = createDialog(t(titleKey), form, dialogHost);

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    error.hidden = true;
    const parsedAmt = parsePositiveAmount(amountInput.value);
    if (parsedAmt === null || !dateInput.value) {
      showError(error, t("quick_payment.invalid_amount")); return;
    }
    const { apt, payer } = currentAptAndPayer();
    const payload = {
      building_uuid: vm.building_uuid, apartment_uuid: apt.public_uuid,
      lease_uuid: payer?.lease_uuid || null, lease_payer_uuid: payer?.lease_payer_uuid || null,
      unit_owner_uuid: payer?.unit_owner_uuid || null, amount_base: parsedAmt.toFixed(2),
      currency, payment_date: dateInput.value, payment_method: methodSelect.value,
      reference_code: refInput.value.trim() || null, notes: notesInput.value.trim() || null,
      actual_payer_name: actualPayer.value.trim() || null,
      target_type: collectionType || "mixed",
    };
    if (modeSelect.value === "manual") {
      const selectedAmounts = {};
      let sumMinor = 0;
      for (const { rec, checkbox, input } of selectedRows.values()) {
        if (!checkbox.checked) continue;
        const val = parsePositiveAmount(input.value);
        if (val === null) { showError(error, t("quick_payment.invalid_amount")); return; }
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
    } else {
      const recs = sortReceivablesFifo(currentReceivables());
      const selectedAmounts = {};
      let remMinor = toMinor(parsedAmt);
      for (const rec of recs) {
        if (remMinor <= 0) break;
        const dueMinor = toMinor(rec.balance_due);
        if (dueMinor <= 0 || selectedAmounts[rec.target_uuid]) continue;
        const applyMinor = Math.min(remMinor, dueMinor);
        selectedAmounts[rec.target_uuid] = (applyMinor / 100).toFixed(2);
        remMinor -= applyMinor;
      }
      if (Object.keys(selectedAmounts).length) payload.selected_amounts = selectedAmounts;
      if (remMinor > 0) payload.credit_amount = (remMinor / 100).toFixed(2);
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
          openDialog(dialogHost.querySelector("dialog"), { returnFocusTo });
        }
        await onCommitted?.();
      } catch (failure) {
        showError(error, failure instanceof ApiError ? failure.userMessage : t("errors.unknown_error"));
      }
    });
  });
  openDialog(dialog, { returnFocusTo });
}

export function openEditPaymentDialog({ dialogHost, item, onCommitted }) {
  const lang = getLanguage(); const currency = item.base_currency || "EUR";
  const error = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  let allocations = Array.isArray(item.allocations) ? [...item.allocations] : [];
  const amount = createEl("input", { type: "text", className: "input", inputmode: "decimal", required: true, "data-currency": currency, value: formatDecimalDisplay(item.amount_base ?? "", lang, { useGrouping: false }) });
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
    event.preventDefault(); const parsed = parsePositiveAmount(amount.value);
    if (parsed === null || !date.value) { showError(error, t("quick_payment.invalid_amount")); return; }
    void withButtonLock(submit, async () => {
      try {
        await updatePayment(item.public_uuid, { amount_base: parsed.toFixed(2), payment_date: date.value, payment_method: method.value, reference_code: reference.value.trim(), notes: notes.value.trim() });
        closeDialog(dialog); showToast(t("payments.updated_toast"), { variant: "success" }); await onCommitted?.();
      } catch (failure) { showError(error, failure instanceof ApiError ? failure.userMessage : t("errors.unknown_error")); }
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
