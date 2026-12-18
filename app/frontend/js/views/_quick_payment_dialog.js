/**
 * Koinohrista v2 — Smart Pre-filled Quick Payment `<dialog>` & 8s Delayed-Commit Undo.
 * Uses strictly `type="text" inputmode="decimal"` + `parseDecimalInput()`,
 * native `<details>` Progressive Disclosure, and `scheduleUndoCommit()` (`Idempotency-Key` + `keepalive`).
 * Keeps guide attributes strictly outside `<dialog>` per Top-Layer guide contract.
 */

import { fetchUnitCard } from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import {
  closeDialog,
  createEl,
  openDialog,
  scheduleUndoCommit,
  setChildren,
  setupDialog,
} from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay, parseDecimalInput } from "../utils.js";

const PAYMENT_METHODS = ["bank_transfer", "cash", "card", "standing_order", "check", "sepa", "other"];

function todayIsoDate() {
  return new Date().toISOString().slice(0, 10);
}

/**
 * Create a Quick Payment modal controller mounted inside `hostContainer`.
 *
 * @param {{ hostContainer: HTMLElement, store: any, onPaymentCommitted?: (apartmentUuid: string) => void }} opts
 */
export function createQuickPaymentController({ hostContainer, store, onPaymentCommitted }) {
  let writableUnits = [];
  let visibleSilos = [];
  let baseCurrency = "EUR";
  let referenceDate = todayIsoDate();
  let activeSpecificBills = [];
  let destroyed = false;
  let amountDirty = false;
  let lockedTargetYear = null;
  let lockedTargetMonth = null;
  let explicitTargetUuid = null;

  const titleEl = createEl("h2", { id: "quick-payment-title", text: t("quick_payment.dialog_title") });
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    "data-dialog-close": true,
    "aria-label": t("actions.close"),
    text: "×",
  });
  const errorAlert = createEl("div", { id: "quick-payment-error", className: "alert alert-danger", role: "alert", hidden: true });

  const unitSelect = /** @type {HTMLSelectElement} */ (createEl("select", { id: "quick-payment-unit", required: true }));
  const amountInput = /** @type {HTMLInputElement} */ (
    createEl("input", {
      type: "text",
      inputmode: "decimal",
      id: "quick-payment-amount",
      required: true,
      autocomplete: "off",
      placeholder: t("quick_payment.amount_placeholder"),
    })
  );
  const dateInput = /** @type {HTMLInputElement} */ (createEl("input", { type: "date", id: "quick-payment-date" }));
  const methodSelect = /** @type {HTMLSelectElement} */ (createEl("select", { id: "quick-payment-method" }));
  const targetSelect = /** @type {HTMLSelectElement} */ (createEl("select", { id: "quick-payment-target" }));
  const billSelect = /** @type {HTMLSelectElement} */ (createEl("select", { id: "quick-payment-bill" }));

  const billLabelEl = createEl("label", { for: "quick-payment-bill", text: t("quick_payment.specific_bill_label") });
  const billFieldWrap = createEl("div", { className: "field", hidden: true }, [billLabelEl, billSelect]);

  const referenceInput = /** @type {HTMLInputElement} */ (
    createEl("input", { type: "text", id: "quick-payment-reference", maxlength: "120", placeholder: t("quick_payment.reference_placeholder") })
  );
  const notesInput = /** @type {HTMLTextAreaElement} */ (
    createEl("textarea", { id: "quick-payment-notes", rows: "2", maxlength: "1000", placeholder: t("quick_payment.notes_placeholder") })
  );

  const unitLabelEl = createEl("label", { for: "quick-payment-unit", text: t("quick_payment.unit_label") });
  const amountLabelEl = createEl("label", { for: "quick-payment-amount", text: t("quick_payment.amount_label") });
  const dateLabelEl = createEl("label", { for: "quick-payment-date", text: t("quick_payment.payment_date_label") });
  const methodLabelEl = createEl("label", { for: "quick-payment-method", text: t("quick_payment.payment_method_label") });
  const moreOptionsSummaryEl = createEl("summary", { text: t("actions.more_options") });
  const targetLabelEl = createEl("label", { for: "quick-payment-target", text: t("quick_payment.allocation_target_label") });
  const referenceLabelEl = createEl("label", { for: "quick-payment-reference", text: t("quick_payment.reference_label") });
  const notesLabelEl = createEl("label", { for: "quick-payment-notes", text: t("quick_payment.notes_label") });

  const disclosureEl = /** @type {HTMLDetailsElement} */ (
    createEl("details", { className: "disclosure" }, [
      moreOptionsSummaryEl,
      createEl("div", { className: "stack" }, [
        createEl("div", { className: "field" }, [targetLabelEl, targetSelect]),
        billFieldWrap,
        createEl("div", { className: "field" }, [referenceLabelEl, referenceInput]),
        createEl("div", { className: "field" }, [notesLabelEl, notesInput]),
      ]),
    ])
  );

  const cancelBtn = createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") });
  const submitBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("quick_payment.submit_button") });

  const formEl = /** @type {HTMLFormElement} */ (
    createEl("form", { id: "quick-payment-form", novalidate: true }, [
      createEl("div", { className: "dialog-body stack" }, [
        errorAlert,
        createEl("div", { className: "form-grid-2" }, [
          createEl("div", { className: "field" }, [unitLabelEl, unitSelect]),
          createEl("div", { className: "field" }, [amountLabelEl, amountInput]),
        ]),
        createEl("div", { className: "form-grid-2" }, [
          createEl("div", { className: "field" }, [dateLabelEl, dateInput]),
          createEl("div", { className: "field" }, [methodLabelEl, methodSelect]),
        ]),
        disclosureEl,
      ]),
      createEl("div", { className: "dialog-footer" }, [cancelBtn, submitBtn]),
    ])
  );



  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id: "quick-payment-dialog", "aria-labelledby": "quick-payment-title" }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      formEl,
    ])
  );
  hostContainer.appendChild(dialogEl);
  const teardownDialog = setupDialog(dialogEl, { closeOnBackdrop: true });

  function hideError() {
    errorAlert.hidden = true;
    errorAlert.textContent = "";
  }

  function showError(msg) {
    errorAlert.textContent = msg;
    errorAlert.hidden = false;
  }

  function populateMethodOptions(selectedMethod) {
    setChildren(
      methodSelect,
      PAYMENT_METHODS.map((m) => createEl("option", { value: m, text: t(`quick_payment.method_${m}`) })),
    );
    methodSelect.value = PAYMENT_METHODS.includes(selectedMethod) ? selectedMethod : "bank_transfer";
  }

  function syncSpecificBillVisibility() {
    const isSpec = targetSelect.value === "specific_bill";
    const openCount = activeSpecificBills.filter((b) => Number(b.balance_due) > 0 && !b.is_read_only).length;
    billFieldWrap.hidden = !isSpec || openCount === 0;
  }

  function populateBillSelect(selectedUuid = null) {
    const openBills = activeSpecificBills.filter((b) => Number(b.balance_due) > 0 && !b.is_read_only);
    const opts = [createEl("option", { value: "", text: t("quick_payment.all_open_bills") })];
    for (const bill of openBills) {
      opts.push(
        createEl("option", {
          value: bill.bill_uuid,
          text: `${bill.title} (${formatCurrency(bill.balance_due, bill.currency || baseCurrency, getLanguage())})`,
        }),
      );
    }
    setChildren(billSelect, opts);
    billSelect.value = selectedUuid && openBills.some((b) => b.bill_uuid === selectedUuid) ? selectedUuid : "";
    syncSpecificBillVisibility();
  }

  function populateTargetOptions(selectedTarget) {
    const allowRent = visibleSilos.includes("OWNERSHIP_SILO") || visibleSilos.includes("TENANCY_SILO");
    const opts = [
      createEl("option", { value: "mixed", text: t("quick_payment.target_auto") }),
      createEl("option", { value: "common_charge_assessment", text: t("quick_payment.target_common_charges") }),
    ];
    if (allowRent) {
      opts.push(createEl("option", { value: "rent", text: t("quick_payment.target_rent") }));
    }
    opts.push(createEl("option", { value: "specific_bill", text: t("quick_payment.target_specific_bill") }));
    setChildren(targetSelect, opts);
    const valid = new Set(opts.map((o) => o.getAttribute("value")));
    targetSelect.value = valid.has(selectedTarget) ? selectedTarget : "mixed";
    syncSpecificBillVisibility();
  }

  function applyUnitDefaults(apartmentUuid, forceAmount = false) {
    const item = writableUnits.find((u) => u.apartment_uuid === apartmentUuid);
    if (!item) {
      return;
    }
    const qa = item.quick_action;
    if ((forceAmount || !amountDirty) && qa?.smart_prefill_amount) {
      amountInput.value = formatDecimalDisplay(qa.smart_prefill_amount, getLanguage(), { decimals: 2 });
    }
    if (qa?.smart_prefill_method) {
      populateMethodOptions(qa.smart_prefill_method);
    }
    if (qa?.smart_prefill_date) {
      dateInput.value = qa.smart_prefill_date;
    }
    populateTargetOptions(qa?.smart_prefill_target_type || "mixed");
    explicitTargetUuid = qa?.smart_prefill_target_uuid || null;
  }

  async function maybeLoadUnitBills(apartmentUuid) {
    if (!apartmentUuid || activeSpecificBills.length > 0) {
      return;
    }
    try {
      const card = await fetchUnitCard(apartmentUuid, store.getPeriod());
      if (destroyed || !dialogEl.open || unitSelect.value !== apartmentUuid) {
        return;
      }
      activeSpecificBills = Array.isArray(card?.specific_bills) ? card.specific_bills : [];
      populateBillSelect(explicitTargetUuid);
    } catch {
      // Non-blocking fallback: FIFO allocation still works with target_uuid = null.
    }
  }

  amountInput.addEventListener("input", () => {
    amountDirty = true;
    hideError();
  });
  unitSelect.addEventListener("change", () => {
    activeSpecificBills = [];
    explicitTargetUuid = null;
    applyUnitDefaults(unitSelect.value, false);
    populateBillSelect(null);
  });
  targetSelect.addEventListener("change", () => {
    explicitTargetUuid = null;
    syncSpecificBillVisibility();
    if (targetSelect.value === "specific_bill") {
      maybeLoadUnitBills(unitSelect.value);
    }
  });

  formEl.addEventListener("submit", (event) => {
    event.preventDefault();
    hideError();
    const selectedUnit = unitSelect.value;
    if (!selectedUnit) {
      showError(t("quick_payment.select_unit"));
      unitSelect.focus();
      return;
    }
    const normalizedAmount = parseDecimalInput(amountInput.value);
    const roundedNum = normalizedAmount !== null ? Math.round(Number(normalizedAmount) * 100) / 100 : 0;
    if (normalizedAmount === null || !Number.isFinite(roundedNum) || roundedNum < 0.01) {
      showError(t("quick_payment.invalid_amount"));
      amountInput.focus();
      return;
    }

    const { year, month } = store.getPeriod();
    const targetType = targetSelect.value || "mixed";
    let targetUuid = explicitTargetUuid;
    if (targetType === "specific_bill") {
      targetUuid = billSelect.value || explicitTargetUuid || null;
    } else if (targetType === "mixed") {
      targetUuid = null;
    }

    const payload = {
      apartment_uuid: selectedUnit,
      amount: normalizedAmount,
      payment_date: dateInput.value || null,
      payment_method: methodSelect.value || "bank_transfer",
      target_type: targetType,
      target_uuid: targetUuid || null,
      year: lockedTargetYear ?? year,
      month: lockedTargetMonth ?? month,
      reference_code: referenceInput.value.trim() || null,
      notes: notesInput.value.trim() || null,
    };

    const unitItem = writableUnits.find((u) => u.apartment_uuid === selectedUnit);
    const currency = unitItem?.currency || baseCurrency;
    closeDialog(dialogEl, "submitted");

    scheduleUndoCommit({
      endpoint: "/api/v2/ui/payments/quick",
      method: "POST",
      body: payload,
      pendingMessageKey: "undo_toast.pending_message",
      cancelledMessageKey: "undo_toast.cancelled_message",
      flushingMessageKey: "undo_toast.flushing_message",
      failedMessageKey: "undo_toast.commit_failed",
      successMessageKey: "quick_payment.success_committed",
      messageParams: { amount: formatCurrency(normalizedAmount, currency, getLanguage()) },
      onCommitted: () => {
        if (!destroyed) {
          onPaymentCommitted?.(selectedUnit);
        }
      },
    });
  });

  return {
    setContext(unitsListVm) {
      const items = Array.isArray(unitsListVm?.items) ? unitsListVm.items : [];
      writableUnits = items.filter((it) => !it.is_read_only && it.show_financials);
      visibleSilos = Array.isArray(unitsListVm?.visible_silos) ? unitsListVm.visible_silos : [];
      baseCurrency = unitsListVm?.base_currency || "EUR";
      referenceDate = unitsListVm?.reference_date || todayIsoDate();
    },
    open(prefill = {}, returnFocusTo = null) {
      if (destroyed) {
        return;
      }
      hideError();
      amountDirty = false;
      disclosureEl.open = false;

      if (writableUnits.length === 0) {
        setChildren(unitSelect, [createEl("option", { value: "", text: t("quick_payment.no_writable_units") })]);
        unitSelect.disabled = true;
        submitBtn.disabled = true;
      } else {
        setChildren(
          unitSelect,
          writableUnits.map((u) =>
            createEl("option", {
              value: u.apartment_uuid,
              text: u.display_payer_name ? `${u.apartment_name} — ${u.display_payer_name}` : u.apartment_name,
            }),
          ),
        );
        unitSelect.disabled = false;
        submitBtn.disabled = false;
      }

      const preferredUnit =
        prefill.apartment_uuid && writableUnits.some((u) => u.apartment_uuid === prefill.apartment_uuid)
          ? prefill.apartment_uuid
          : writableUnits.find((u) => u.quick_action?.action_type === "record_payment")?.apartment_uuid ||
            writableUnits[0]?.apartment_uuid ||
            "";
      if (preferredUnit) {
        unitSelect.value = preferredUnit;
      }

      activeSpecificBills = Array.isArray(prefill.unit_card?.specific_bills) ? prefill.unit_card.specific_bills : [];
      lockedTargetYear = prefill.year ?? null;
      lockedTargetMonth = prefill.month ?? null;

      const selectedItem = writableUnits.find((u) => u.apartment_uuid === preferredUnit);
      const qa = selectedItem?.quick_action;
      const prefillAmount = prefill.amount ?? qa?.smart_prefill_amount ?? "";
      amountInput.value =
        prefillAmount !== "" && prefillAmount !== null && prefillAmount !== undefined
          ? formatDecimalDisplay(prefillAmount, getLanguage(), { decimals: 2 })
          : "";
      dateInput.value = prefill.payment_date || qa?.smart_prefill_date || referenceDate || todayIsoDate();
      populateMethodOptions(prefill.payment_method || qa?.smart_prefill_method || "bank_transfer");

      const targetType = prefill.target_type || qa?.smart_prefill_target_type || "mixed";
      explicitTargetUuid = prefill.target_uuid ?? qa?.smart_prefill_target_uuid ?? null;
      populateTargetOptions(targetType);
      populateBillSelect(targetType === "specific_bill" ? explicitTargetUuid : null);

      referenceInput.value = prefill.reference_code || "";
      notesInput.value = prefill.notes || "";

      openDialog(dialogEl, { closeOnBackdrop: true, returnFocusTo });
      if (amountInput.value) {
        submitBtn.focus();
      } else {
        amountInput.focus();
      }
    },
    rerenderLocale() {
      titleEl.textContent = t("quick_payment.dialog_title");
      closeBtn.setAttribute("aria-label", t("actions.close"));
      unitLabelEl.textContent = t("quick_payment.unit_label");
      amountLabelEl.textContent = t("quick_payment.amount_label");
      amountInput.setAttribute("placeholder", t("quick_payment.amount_placeholder"));
      dateLabelEl.textContent = t("quick_payment.payment_date_label");
      methodLabelEl.textContent = t("quick_payment.payment_method_label");
      moreOptionsSummaryEl.textContent = t("actions.more_options");
      targetLabelEl.textContent = t("quick_payment.allocation_target_label");
      billLabelEl.textContent = t("quick_payment.specific_bill_label");
      referenceLabelEl.textContent = t("quick_payment.reference_label");
      referenceInput.setAttribute("placeholder", t("quick_payment.reference_placeholder"));
      notesLabelEl.textContent = t("quick_payment.notes_label");
      notesInput.setAttribute("placeholder", t("quick_payment.notes_placeholder"));
      cancelBtn.textContent = t("actions.cancel");
      submitBtn.textContent = t("quick_payment.submit_button");
      populateMethodOptions(methodSelect.value);
      populateTargetOptions(targetSelect.value);
      populateBillSelect(billSelect.value);
    },
    close() {
      closeDialog(dialogEl, "close");
    },
    destroy() {
      destroyed = true;
      closeDialog(dialogEl, "destroy");
      teardownDialog();
      dialogEl.remove();
    },
  };
}
