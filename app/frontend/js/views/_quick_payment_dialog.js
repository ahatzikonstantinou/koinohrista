/**
 * Koinohrista v2 — Smart Pre-filled Quick Payment `<dialog>` & 8s Delayed-Commit Undo.
 * Uses strictly `type="text" inputmode="decimal"` + `parseDecimalInput()`,
 * native `<details>` Progressive Disclosure, and `scheduleUndoCommit()` (`Idempotency-Key` + `keepalive`).
 * Keeps guide attributes strictly outside `<dialog>` per Top-Layer guide contract.
 */

import { fetchUnitCard } from "../core/api.js";
import { formatLocalizedDate, formatLocalizedMonth, getLanguage, t } from "../core/i18n.js";
import {
  closeDialog,
  createEl,
  openDialog,
  scheduleUndoCommit,
  setChildren,
  setupDialog,
} from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay, parseDecimalInput } from "../utils.js";

const TARGET_LABELS = {
  common_charge_assessment: "quick_payment.target_common_charges",
  specific_bill: "quick_payment.target_specific_bill",
  expense_allocation: "quick_payment.target_specific_bill",
  rent: "quick_payment.target_rent",
  advance_commitment: "finance_v2.filter_advances",
};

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
  let listPeriod = null;
  let referenceDate = todayIsoDate();
  let destroyed = false;
  let session = null;
  let targets = [];
  let targetStatus = "quick_payment.select_target";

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
        createEl("div", { className: "field" }, [targetLabelEl, targetSelect]),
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

  function renderTargets(selected = "") {
    const lang = getLanguage();
    const options = [createEl("option", { value: "", text: t(targetStatus) })];
    targets.forEach((target, index) => {
      const { payload, label, payer, balance, currency } = target;
      options.push(createEl("option", {
        value: String(index),
        text: [
          t(TARGET_LABELS[payload.target_type]),
          label(lang),
          payer,
          formatCurrency(balance, currency, lang),
        ].filter(Boolean).join(" · "),
      }));
    });
    setChildren(targetSelect, options);
    targetSelect.value = selected;
    targetSelect.disabled = targets.length === 0 || (Boolean(session?.targetUuid) && targets.length === 1);
    submitBtn.disabled = targetSelect.value === "";
  }

  function selectTarget() {
    const target = targets[targetSelect.value];
    submitBtn.disabled = !target;
    amountInput.value = target ? formatDecimalDisplay(target.balance, getLanguage(), { useGrouping: false }) : "";
    hideError();
  }

  function collectTargets(card) {
    const options = [];
    function add(type, uuid, year, month, currency, payer, label, leaseUuid = null, extra = {}) {
      if (!(Number(payer.balance_due) > 0)) {
        return;
      }
      options.push({
        payload: {
          apartment_uuid: card.apartment_uuid,
          target_type: type,
          target_uuid: uuid,
          year,
          month,
          payer_type: payer.payer_responsibility === "owner" ? "owner" : null,
          lease_payer_uuid: payer.lease_payer_uuid || null,
          unit_owner_uuid: payer.unit_owner_uuid || null,
          ...(extra.advance_request_uuid ? { advance_request_uuid: extra.advance_request_uuid } : {}),
        },
        balance: payer.balance_due,
        currency: currency || card.base_currency,
        payer: payer.payer_name || card.display_payer_name,
        label,
        leaseUuid,
      });
    }

    for (const assessment of card.unpaid_period_assessments || []) {
      if (assessment.can_record_payment) {
        add("common_charge_assessment", assessment.assessment_uuid, assessment.year, assessment.month,
          assessment.currency, assessment, (lang) => `${formatLocalizedMonth(assessment.month, lang)} ${assessment.year}`);
      }
    }
    if (card.effective_role === "tenant" || card.visible_silos?.includes("OWNERSHIP_SILO")) {
      for (const bill of card.specific_bills || []) {
        if (!bill.can_record_payment) {
          continue;
        }
        const payers = bill.payer_settlements || [];
        for (const payer of payers) {
          if (payers.length === 1 || payer.lease_payer_uuid || payer.unit_owner_uuid) {
            add("specific_bill", bill.bill_uuid, bill.billing_year, bill.billing_month,
              bill.currency, payer, () => bill.title);
          }
        }
      }
    }
    for (const rent of card.quick_rent_targets || []) {
      add("rent", rent.charge_uuid, card.year, card.month, rent.currency, rent,
        (lang) => formatLocalizedDate(rent.period_start, lang), rent.lease_uuid);
    }
    for (const adv of card.advance_commitments || []) {
      if (!adv.can_record_payment) {
        continue;
      }
      const remaining = Number(adv.requested_amount || 0) - Number(adv.collected_amount || 0);
      if (remaining > 0) {
        add(
          "advance_commitment",
          adv.commitment_uuid,
          card.year,
          card.month,
          adv.currency,
          { ...adv, balance_due: remaining },
          () => adv.title || t("finance_v2.filter_advances"),
          null,
          { advance_request_uuid: adv.advance_request_uuid || null },
        );
      }
    }
    return options;
  }

  async function loadTargets(apartmentUuid, prefilledCard) {
    const opened = session;
    const { period } = opened;
    const loadId = Symbol();
    opened.loadId = loadId;
    targets = [];
    targetStatus = apartmentUuid ? "quick_payment.loading_targets" : "quick_payment.select_target";
    renderTargets();
    selectTarget();
    if (!apartmentUuid) {
      return;
    }
    try {
      const matchesPeriod = prefilledCard?.year === period.year && prefilledCard?.month === period.month;
      const card = matchesPeriod && prefilledCard.apartment_uuid === apartmentUuid
        ? prefilledCard
        : await fetchUnitCard(apartmentUuid, period);
      if (destroyed || !dialogEl.open || session !== opened || opened.loadId !== loadId) {
        return;
      }
      targets = collectTargets(card).filter(({ payload, leaseUuid }) =>
        (!opened.targetType || payload.target_type === opened.targetType)
        && (!opened.targetUuid || payload.target_uuid === opened.targetUuid || leaseUuid === opened.targetUuid)
        && (!opened.leasePayerUuid || payload.lease_payer_uuid === opened.leasePayerUuid)
        && (!opened.unitOwnerUuid || payload.unit_owner_uuid === opened.unitOwnerUuid),
      );
      targetStatus = targets.length ? "quick_payment.select_target" : "quick_payment.no_open_targets";
      renderTargets(targets.length === 1 ? "0" : "");
      selectTarget();
    } catch {
      if (session === opened && opened.loadId === loadId && dialogEl.open) {
        targetStatus = "quick_payment.select_target";
        renderTargets();
        showError(t("quick_payment.targets_load_failed"));
      }
    }
  }

  amountInput.addEventListener("input", hideError);
  unitSelect.addEventListener("change", () => loadTargets(unitSelect.value));
  targetSelect.addEventListener("change", selectTarget);

  formEl.addEventListener("submit", (event) => {
    event.preventDefault();
    hideError();
    const target = targets[targetSelect.value];
    if (!target || !dialogEl.open) {
      return;
    }
    const normalizedAmount = parseDecimalInput(amountInput.value);
    const amount = Number(normalizedAmount);
    if (!Number.isFinite(amount) || amount <= 0 || amount > Number(target.balance)) {
      showError(t("quick_payment.invalid_amount"));
      amountInput.focus();
      return;
    }
    const payload = {
      ...target.payload,
      amount: normalizedAmount,
      payment_date: dateInput.value || null,
      payment_method: methodSelect.value,
      reference_code: referenceInput.value.trim() || null,
      notes: notesInput.value.trim() || null,
    };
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
      messageParams: { amount: formatCurrency(normalizedAmount, target.currency, getLanguage()) },
      onCommitted: () => {
        if (!destroyed) {
          onPaymentCommitted?.(payload.apartment_uuid);
        }
      },
    });
  });

  return {
    getTargetTypes(card) {
      return new Set(collectTargets(card).map(({ payload }) => payload.target_type));
    },
    setContext(unitsListVm) {
      const items = Array.isArray(unitsListVm?.items) ? unitsListVm.items : [];
      writableUnits = items.filter((it) => !it.is_read_only && it.show_financials);
      listPeriod = unitsListVm ? { year: unitsListVm.year, month: unitsListVm.month } : null;
      referenceDate = unitsListVm?.reference_date || todayIsoDate();
    },
    open(prefill = {}, returnFocusTo = null) {
      if (destroyed || dialogEl.open) {
        return;
      }
      hideError();
      disclosureEl.open = false;

      const lockedUnit = Boolean(prefill.apartment_uuid);
      const card = prefill.unit_card;
      const drawerUnit = card?.apartment_uuid === prefill.apartment_uuid && card?.show_financials && !card.is_read_only
        ? card
        : null;
      const preferredUnit = lockedUnit
        ? drawerUnit || writableUnits.find((unit) => unit.apartment_uuid === prefill.apartment_uuid)
        : writableUnits.find((unit) => unit.quick_action?.action_type === "record_payment") || writableUnits[0];
      const units = lockedUnit ? [preferredUnit].filter(Boolean) : writableUnits;
      setChildren(unitSelect, units.length ? units.map((unit) => createEl("option", {
        value: unit.apartment_uuid,
        text: unit.apartment_name,
      })) : [createEl("option", { value: "", text: t("quick_payment.no_writable_units") })]);
      unitSelect.disabled = lockedUnit || units.length === 0;
      unitSelect.value = preferredUnit?.apartment_uuid || "";

      const period = listPeriod || store.getPeriod();
      session = {
        period: { year: prefill.year ?? period.year, month: prefill.month ?? period.month },
        targetType: TARGET_LABELS[prefill.target_type] ? prefill.target_type : null,
        targetUuid: TARGET_LABELS[prefill.target_type] ? prefill.target_uuid : null,
        leasePayerUuid: prefill.lease_payer_uuid,
        unitOwnerUuid: prefill.unit_owner_uuid,
      };
      const qa = preferredUnit?.quick_action;
      dateInput.value = prefill.payment_date || qa?.smart_prefill_date || referenceDate;
      populateMethodOptions(prefill.payment_method || qa?.smart_prefill_method);
      referenceInput.value = prefill.reference_code || "";
      notesInput.value = prefill.notes || "";

      openDialog(dialogEl, { closeOnBackdrop: true, returnFocusTo });
      loadTargets(unitSelect.value, prefill.unit_card);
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
      referenceLabelEl.textContent = t("quick_payment.reference_label");
      referenceInput.setAttribute("placeholder", t("quick_payment.reference_placeholder"));
      notesLabelEl.textContent = t("quick_payment.notes_label");
      notesInput.setAttribute("placeholder", t("quick_payment.notes_placeholder"));
      cancelBtn.textContent = t("actions.cancel");
      submitBtn.textContent = t("quick_payment.submit_button");
      populateMethodOptions(methodSelect.value);
      const selected = targets[targetSelect.value];
      if (selected) {
        amountInput.value = formatDecimalDisplay(amountInput.value, getLanguage(), { useGrouping: false });
      }
      renderTargets(targetSelect.value);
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
