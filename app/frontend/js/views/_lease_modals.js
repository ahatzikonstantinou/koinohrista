/**
 * Koinohrista v2 — Native `<dialog>` Modals for Leases & Lease Payers.
 * Supports Create/Edit Lease, Renew Lease, and LeasePayer CRUD.
 * Keeps `data-guide-id` strictly outside `<dialog>` and uses `inputmode="decimal"`.
 */

import {
  ApiError,
  createLease,
  renewLease,
  updateLease,
  withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { currencyNumberFormat, formatDecimalDisplay, parseDecimalInput } from "../utils.js";
import { createHistoryFields, createLeaseChangeReview, createTermFields, makeField } from "./_lease_terms_fields.js";

export { createLeasePayersDialog } from "./_lease_payers_modal.js";

function makeDecimalInput(id, initialVal, { decimals = 2, placeholder = "" } = {}) {
  const lang = getLanguage();
  const val =
    initialVal !== null && initialVal !== undefined && initialVal !== ""
      ? formatDecimalDisplay(initialVal, lang, { decimals, useGrouping: false })
      : "";
  return createEl("input", {
    type: "text",
    id,
    inputmode: "decimal",
    value: val,
    placeholder,
  });
}

function parseNonNegDecimal(raw, { required = false, integer = false } = {}) {
  const trimmed = String(raw || "").trim();
  if (!trimmed) {
    return required ? { error: true, value: null } : { error: false, value: null };
  }
  const parsed = parseDecimalInput(trimmed);
  if (parsed === null) {
    return { error: true, value: null };
  }
  const num = Number(parsed);
  if (!Number.isFinite(num) || num < 0 || (integer && !Number.isInteger(num))) {
    return { error: true, value: null };
  }
  return { error: false, value: integer ? num : parsed };
}

export function createBaseDialog({ hostContainer, id, titleId, initialTitle, closeOnBackdrop = true }) {
  const titleEl = createEl("h2", { id: titleId, text: initialTitle });
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    "data-dialog-close": true,
    "aria-label": t("actions.close"),
    text: "×",
  });
  const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const bodyHost = createEl("div", { className: "dialog-body stack" });
  const footerHost = createEl("div", { className: "dialog-footer" });
  const formEl = createEl("form", { novalidate: true }, [bodyHost, footerHost]);
  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id, "aria-labelledby": titleId }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      formEl,
    ])
  );
  hostContainer.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop });
  return { dialogEl, titleEl, closeBtn, errorEl, bodyHost, footerHost, formEl, teardown };
}

/**
 * Create/Edit Lease `<dialog>` controller.
 */
export function createLeaseFormDialog({ hostContainer, onSaved, onBackdatedCreated }) {
  const dlg = createBaseDialog({
    hostContainer,
    id: "lease-form-modal",
    titleId: "lease-form-modal-title",
    initialTitle: t("leases.add_title"),
  });
  const saveBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("actions.save") });
  const review = createLeaseChangeReview(dlg, saveBtn);
  setChildren(dlg.footerHost, [
    createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }),
    saveBtn,
  ]);

  let ctx = null;
  let refs = null;

  function render() {
    const { lease, apartments, defaultCurrency, propertyToday, allowedStrategies } = ctx;
    const isEdit = Boolean(lease);
    dlg.titleEl.textContent = isEdit ? t("leases.edit_title") : t("leases.add_title");
    dlg.errorEl.hidden = true;

    const aptSelect = isEdit
      ? createEl("input", { type: "text", id: "lease-apt-ro", disabled: true, value: lease.apartment_name || "" })
      : createEl(
          "select",
          { id: "lease-apt-select", required: true },
          apartments
            .filter((a) => a.can_write)
            .map((a) =>
              createEl("option", {
                value: a.public_uuid,
                text: a.floor ? `${a.name} (${a.floor})` : a.name,
              }),
            ),
        );

    const startInput = createEl("input", { type: "date", id: "lease-start-date", required: true, readonly: isEdit, value: lease?.start_date || "" });
    const endInput = createEl("input", { type: "date", id: "lease-end-date", value: lease?.end_date || "" });
    const currency = lease?.currency || defaultCurrency || "EUR";
    const decimals = currencyNumberFormat(currency).resolvedOptions().maximumFractionDigits;
    const rentInput = makeDecimalInput("lease-monthly-rent", lease?.monthly_rent ?? "0", { decimals });
    const depositInput = makeDecimalInput("lease-deposit-amount", lease?.deposit_amount ?? "0", { decimals });
    const currencyInput = createEl("input", {
      type: "text",
      id: "lease-currency",
      maxlength: "8",
      value: currency,
    });
    const tenantInput = !isEdit
      ? createEl("input", {
          type: "text",
          id: "lease-primary-tenant",
          maxlength: "200",
          placeholder: t("leases.primary_tenant_placeholder"),
        })
      : null;
    const notesInput = createEl("textarea", {
      id: "lease-notes",
      rows: "2",
      maxlength: "500",
    }, lease?.notes || "");

    const terms = createTermFields({ lease, strategies: lease?.allowed_strategies ?? allowedStrategies, end: endInput });
    const history = !isEdit && createHistoryFields(startInput, endInput, propertyToday);
    refs = { aptSelect, startInput, endInput, rentInput, depositInput, currencyInput, tenantInput, notesInput, terms, history };
    const fields = [
      makeField(isEdit ? "lease-apt-ro" : "lease-apt-select", t("leases.apartment_label"), aptSelect),
      createEl("div", { className: "form-grid-2" }, [
        makeField("lease-start-date", t("leases.start_date_label"), startInput),
        makeField("lease-end-date", t("leases.end_date_label"), endInput),
      ]),
      createEl("div", { className: "form-grid-2" }, [
        makeField("lease-monthly-rent", t("leases.monthly_rent_label"), rentInput),
        makeField("lease-deposit-amount", t("leases.deposit_label"), depositInput),
      ]),
      makeField("lease-currency", t("leases.currency_label"), currencyInput),
    ];
    if (tenantInput) {
      fields.push(makeField("lease-primary-tenant", t("leases.primary_tenant_label"), tenantInput));
    }
    fields.push(makeField("lease-notes", t("leases.notes_label"), notesInput));
    setChildren(dlg.bodyHost, [dlg.errorEl, ...fields, terms.element, history?.element, review.element]);
  }

  dlg.formEl.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!ctx || !refs) return;
    dlg.errorEl.hidden = true;

    const startDate = refs.startInput.value.trim();
    const endDate = refs.endInput.value.trim() || null;
    const rent = parseNonNegDecimal(refs.rentInput.value, { required: true });
    const deposit = parseNonNegDecimal(refs.depositInput.value, { required: false });
    const currency = refs.currencyInput.value.trim().toUpperCase() || "EUR";
    if (refs.history && !refs.history.isValid()) {
      dlg.errorEl.textContent = t("leases.history_required");
      dlg.errorEl.hidden = false;
      return;
    }
    if (!startDate || rent.error || deposit.error || (endDate && endDate < startDate) || !refs.terms.isValid()) {
      dlg.errorEl.textContent = t("leases.validation_error");
      dlg.errorEl.hidden = false;
      return;
    }

    await withButtonLock(saveBtn, async () => {
      const submittedContext = ctx;
      let backdatedLease = null;
      try {
        const lease = ctx.lease;
        if (lease) {
          const saved = await review.submit((payload) => updateLease(lease.public_uuid, payload), {
            end_date: endDate,
            ...(refs.rentInput.value !== refs.rentInput.defaultValue ? { monthly_rent: rent.value } : {}),
            ...(refs.depositInput.value !== refs.depositInput.defaultValue ? { deposit_amount: deposit.value ?? "0" } : {}),
            ...(currency !== lease.currency ? { currency } : {}),
            notes: refs.notesInput.value.trim() || null,
            ...refs.terms.payload(),
          });
          if (!saved) return;
          showToast(t("leases.updated_toast"), { variant: "success" });
        } else {
          const tenantName = refs.tenantInput?.value.trim() || "";
          const payers = tenantName
            ? [
                {
                  full_name: tenantName,
                  payer_role: "primary_tenant",
                  charge_category: "all",
                  split_type: "percentage",
                  split_value: "100",
                  grace_days: 0,
                },
              ]
            : [];
          const created = await createLease({
            apartment_uuid: refs.aptSelect.value,
            start_date: startDate,
            end_date: endDate,
            monthly_rent: rent.value,
            deposit_amount: deposit.value ?? "0",
            currency,
            notes: refs.notesInput.value.trim() || null,
            payers,
            effective_from: startDate,
            ...refs.terms.payload(),
            ...refs.history.payload(),
          });
          showToast(t("leases.created_toast"), { variant: "success" });
          if (startDate < submittedContext.propertyToday) backdatedLease = created;
        }
        const stillOpen = ctx === submittedContext && dlg.dialogEl.open;
        if (stillOpen) closeDialog(dlg.dialogEl);
        if (stillOpen && backdatedLease && onBackdatedCreated) {
          await onBackdatedCreated(backdatedLease, submittedContext.propertyToday);
          return;
        }
        await onSaved?.();
      } catch (err) {
        dlg.errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        dlg.errorEl.hidden = false;
      }
    });
  });

  return {
    open(options) {
      ctx = options;
      review.reset();
      render();
      openDialog(dlg.dialogEl);
    },
    destroy() {
      dlg.teardown();
      dlg.dialogEl.remove();
    },
  };
}
/**
 * Renew Lease `<dialog>` controller.
 */
export function createLeaseRenewDialog({ hostContainer, onSaved }) {
  const dlg = createBaseDialog({
    hostContainer,
    id: "lease-renew-modal",
    titleId: "lease-renew-modal-title",
    initialTitle: t("leases.renew_title"),
  });
  const saveBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("leases.renew_btn") });
  const review = createLeaseChangeReview(dlg, saveBtn);
  setChildren(dlg.footerHost, [
    createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }),
    saveBtn,
  ]);

  let currentLease = null;
  let refs = null;

  dlg.formEl.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!currentLease || !refs) return;
    dlg.errorEl.hidden = true;
    const newEnd = refs.endInput.value.trim();
    const newRent = parseNonNegDecimal(refs.rentInput.value, { required: false });
    if (!newEnd || newRent.error || !refs.terms.isValid()) {
      dlg.errorEl.textContent = t("leases.validation_error");
      dlg.errorEl.hidden = false;
      return;
    }
    await withButtonLock(saveBtn, async () => {
      try {
        const leaseUuid = currentLease.public_uuid;
        const saved = await review.submit((payload) => renewLease(leaseUuid, payload), {
          new_end_date: newEnd,
          new_monthly_rent: newRent.value,
          notes: refs.notesInput.value.trim() || null,
          ...refs.terms.payload(),
        });
        if (!saved) return;
        closeDialog(dlg.dialogEl);
        showToast(t("leases.renewed_toast"), { variant: "success" });
        await onSaved?.();
      } catch (err) {
        dlg.errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        dlg.errorEl.hidden = false;
      }
    });
  });

  return {
    open(lease) {
      currentLease = lease;
      review.reset();
      dlg.errorEl.hidden = true;
      const endInput = createEl("input", { type: "date", id: "lease-renew-end", required: true, value: lease.end_date || "" });
      const rentInput = makeDecimalInput("lease-renew-rent", "", { placeholder: t("leases.keep_term_value") });
      const notesInput = createEl("textarea", { id: "lease-renew-notes", rows: "2", maxlength: "500" }, lease.notes || "");
      const terms = createTermFields({ lease, strategies: lease.allowed_strategies, renew: true, end: endInput });
      refs = { endInput, rentInput, notesInput, terms };
      setChildren(dlg.bodyHost, [
        dlg.errorEl,
        createEl("p", { className: "text-sm text-secondary", text: `${lease.apartment_name} — ${lease.tenant_name}` }),
        makeField("lease-renew-end", t("leases.new_end_date_label"), endInput),
        makeField("lease-renew-rent", t("leases.new_monthly_rent_label"), rentInput),
        makeField("lease-renew-notes", t("leases.notes_label"), notesInput),
        terms.element,
        review.element,
      ]);
      openDialog(dlg.dialogEl);
    },
    destroy() {
      dlg.teardown();
      dlg.dialogEl.remove();
    },
  };
}
