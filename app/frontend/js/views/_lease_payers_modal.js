/**
 * Koinohrista v2 — Native `<dialog>` Modal for Lease Payers (Roommates / Third-Party Payers).
 * Schedules payer responsibility changes and shows their validity history.
 * Keeps `data-guide-id` strictly outside `<dialog>`.
 */

import {
  ApiError,
  createLeasePayer,
  deleteLeasePayer,
  updateLeasePayer,
  withButtonLock,
} from "../core/api.js";
import { formatLocalizedDate, getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { currencyNumberFormat, formatCurrency, formatDecimalDisplay, parseDecimalInput } from "../utils.js";

const PAYER_ROLES = ["primary_tenant", "roommate", "guarantor", "third_party"];
const CHARGE_CATEGORIES = ["all", "rent", "common_charges", "heating", "utilities"];
const SPLIT_TYPES = ["percentage", "fixed_amount"];

function makeField(id, labelText, inputEl) {
  return createEl("div", { className: "field" }, [
    createEl("label", { for: id, text: labelText }),
    inputEl,
  ]);
}

function makeDecimalInput(id, initialVal, { decimals = 2, placeholder = "" } = {}) {
  const lang = getLanguage();
  const val =
    initialVal !== null && initialVal !== undefined && initialVal !== ""
      ? formatDecimalDisplay(initialVal, lang, { maximumFractionDigits: decimals, useGrouping: false })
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

/**
 * Lease Payers (Roommates / Third-Party Payers) CRUD `<dialog>` controller.
 */
export function createLeasePayersDialog({ hostContainer, onSaved }) {
  const titleEl = createEl("h2", { id: "lease-payers-modal-title", text: t("leases.payers_title") });
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    "data-dialog-close": true,
    "aria-label": t("actions.close"),
    text: "×",
  });
  const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const bodyHost = createEl("div", { className: "dialog-body stack" });
  const saveBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("actions.save") });
  const formEl = createEl("form", { novalidate: true }, [
    bodyHost,
    createEl("div", { className: "dialog-footer" }, [
      createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.close") }),
      saveBtn,
    ]),
  ]);
  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id: "lease-payers-modal", "aria-labelledby": "lease-payers-modal-title" }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      formEl,
    ])
  );
  hostContainer.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop: true });

  let currentLease = null;
  let propertyToday = "";
  let editingPayer = null;
  let closing = false;
  let refs = null;

  function render() {
    const lang = getLanguage();
    errorEl.hidden = true;
    const payers = Array.isArray(currentLease?.payers) ? currentLease.payers : [];
    const lease = currentLease;
    const writable = lease.is_active && (!lease.end_date || propertyToday <= lease.end_date);
    const canChange = (p) => writable && p.is_active && (!p.valid_to || propertyToday < p.valid_to);
    saveBtn.hidden = !writable;
    saveBtn.textContent = t(closing ? "leases.payer_close" : "actions.save");

    function choose(payer, close = false) {
      editingPayer = payer;
      closing = close;
      render();
      (close ? refs?.startInput : refs?.nameInput)?.focus();
    }

    const payerRows = payers.map((p) => {
      const state = !p.is_active && !p.valid_to ? "cancelled"
        : p.valid_from && propertyToday < p.valid_from ? "scheduled"
        : p.valid_to && propertyToday >= p.valid_to ? "ended" : "current";
      const split = p.split_type === "percentage"
        ? formatDecimalDisplay(p.split_value, lang) + "%"
        : formatCurrency(p.split_value, p.preferred_currency || lease.currency, lang);
      return createEl("div", { className: "card row", style: { justifyContent: "space-between", alignItems: "center" } }, [
        createEl("div", {}, [
          createEl("strong", { text: p.payer_name }),
          createEl("div", {
            className: "text-xs text-secondary",
            text: `${t(`leases.payer_role_${p.payer_role}`)} · ${t(`leases.charge_${p.charge_category}`)} · ${split} · ${t("leases.grace_days_short", { days: p.grace_days })}`,
          }),
          createEl("div", {
            className: "text-xs text-secondary",
            text: t("leases.payer_validity_summary", {
              start: formatLocalizedDate(p.valid_from || lease.start_date, lang),
              end: p.valid_to ? formatLocalizedDate(p.valid_to, lang) : t("leases.open_ended"),
              state: t(`leases.payer_state_${state}`),
            }),
          }),
        ]),
        canChange(p) ? createEl("div", { className: "cluster" }, [
          createEl("button", {
            type: "button",
            className: "btn btn-secondary btn-sm",
            text: t("actions.edit"),
            onClick: () => choose(p),
          }),
          createEl("button", {
            type: "button",
            className: "btn btn-danger btn-sm",
            text: t("leases.payer_close"),
            onClick: () => choose(p, true),
          }),
        ]) : null,
      ]);
    });

    const header = [
      errorEl,
      createEl("p", { className: "text-sm text-secondary", text: lease.apartment_name }),
      ...(payerRows.length ? payerRows : [createEl("p", { text: t("leases.no_payers") })]),
    ];
    refs = null;
    if (!writable) {
      setChildren(bodyHost, header);
      return;
    }

    const earliest = editingPayer?.valid_from || lease.start_date;
    const startInput = createEl("input", {
      type: "date", id: "payer-valid-from", min: earliest, max: lease.end_date, required: true,
      value: propertyToday > earliest ? propertyToday : earliest,
    });
    const endInput = createEl("input", {
      type: "date", id: "payer-valid-to", value: editingPayer?.valid_to || "",
      "aria-describedby": "payer-valid-to-help",
    });
    const formHeading = createEl("h3", {
      text: closing ? t("leases.payer_close_title", { name: editingPayer.payer_name })
        : t(editingPayer ? "leases.edit_payer_title" : "leases.add_payer_title"),
    });
    const resetButton = editingPayer ? createEl("button", {
      type: "button", className: "btn btn-secondary btn-sm", text: t("leases.add_payer_title"),
      onClick: () => choose(null),
    }) : null;
    const startField = makeField(
      startInput.id, t(editingPayer ? "leases.effective_from" : "leases.payer_valid_from"), startInput,
    );
    if (closing) {
      refs = { startInput };
      setChildren(bodyHost, [
        ...header, formHeading, startField, createEl("p", { text: t("leases.payer_close_help") }), resetButton,
      ]);
      return;
    }

    const nameInput = createEl("input", {
      type: "text",
      id: "payer-full-name",
      required: true,
      maxlength: "200",
      value: editingPayer?.payer_name || "",
    });
    const roleSelect = createEl(
      "select",
      { id: "payer-role" },
      PAYER_ROLES.map((r) =>
        createEl("option", { value: r, selected: (editingPayer?.payer_role || "roommate") === r, text: t(`leases.payer_role_${r}`) }),
      ),
    );
    const catSelect = createEl(
      "select",
      { id: "payer-charge-cat" },
      CHARGE_CATEGORIES.map((c) =>
        createEl("option", { value: c, selected: (editingPayer?.charge_category || "all") === c, text: t(`leases.charge_${c}`) }),
      ),
    );
    const splitTypeSelect = createEl(
      "select",
      { id: "payer-split-type" },
      SPLIT_TYPES.map((s) =>
        createEl("option", { value: s, selected: (editingPayer?.split_type || "percentage") === s, text: t(`leases.split_${s}`) }),
      ),
    );
    const decimals = editingPayer?.split_type === "fixed_amount"
      ? currencyNumberFormat(lease.currency).resolvedOptions().maximumFractionDigits : 2;
    const splitValInput = makeDecimalInput("payer-split-value", editingPayer?.split_value ?? "50", { decimals });
    const graceInput = makeDecimalInput("payer-grace-days", editingPayer?.grace_days ?? 0, { decimals: 0 });
    refs = { nameInput, roleSelect, catSelect, splitTypeSelect, splitValInput, graceInput, startInput, endInput };
    setChildren(bodyHost, [
      ...header,
      formHeading,
      makeField("payer-full-name", t("leases.payer_name_label"), nameInput),
      createEl("div", { className: "form-grid-2" }, [
        makeField("payer-role", t("leases.payer_role_label"), roleSelect),
        makeField("payer-charge-cat", t("leases.charge_category_label"), catSelect),
      ]),
      createEl("div", { className: "form-grid-2" }, [
        makeField("payer-split-type", t("leases.split_type_label"), splitTypeSelect),
        makeField("payer-split-value", t("leases.split_value_label"), splitValInput),
      ]),
      makeField("payer-grace-days", t("leases.grace_days_label"), graceInput),
      createEl("div", { className: "form-grid-2" }, [
        startField, makeField(endInput.id, t("leases.payer_valid_to"), endInput),
      ]),
      createEl("p", { id: "payer-valid-to-help", className: "text-sm", text: t("leases.payer_valid_to_help") }),
      resetButton,
    ]);
  }

  formEl.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!currentLease || !refs) return;
    errorEl.hidden = true;
    const leaseUuid = currentLease.public_uuid;
    const payerUuid = editingPayer?.public_uuid;
    const date = refs.startInput.value;
    const isClosing = closing;
    if (!refs.startInput.checkValidity() || (editingPayer?.valid_to && date >= editingPayer.valid_to)) {
      errorEl.textContent = t("leases.validation_error");
      errorEl.hidden = false;
      return;
    }

    let payload;
    if (!isClosing) {
      const fullName = refs.nameInput.value.trim();
      const splitVal = parseNonNegDecimal(refs.splitValInput.value, { required: true });
      const grace = parseNonNegDecimal(refs.graceInput.value, { required: false, integer: true });
      const graceDays = grace.value ?? 0;
      const end = refs.endInput.value || null;
      const exceedsPercentage = refs.splitTypeSelect.value === "percentage" && Number(splitVal.value) > 100;
      if (!fullName || splitVal.error || exceedsPercentage || grace.error || graceDays > 90 || (end && end <= date)) {
        errorEl.textContent = t("leases.validation_error");
        errorEl.hidden = false;
        return;
      }

      payload = {
        full_name: fullName,
        payer_role: refs.roleSelect.value,
        charge_category: refs.catSelect.value,
        split_type: refs.splitTypeSelect.value,
        split_value: splitVal.value,
        grace_days: graceDays,
        valid_to: end,
        ...(payerUuid ? { effective_from: date } : { valid_from: date }),
      };
    }

    await withButtonLock(saveBtn, async () => {
      try {
        if (isClosing) {
          await deleteLeasePayer(leaseUuid, payerUuid, { params: { effective_from: date } });
          showToast(t("leases.payer_deleted_toast"), { variant: "success" });
        } else if (payerUuid) {
          await updateLeasePayer(leaseUuid, payerUuid, payload);
          showToast(t("leases.payer_updated_toast"), { variant: "success" });
        } else {
          await createLeasePayer(leaseUuid, payload);
          showToast(t("leases.payer_added_toast"), { variant: "success" });
        }
        closeDialog(dialogEl);
        await onSaved?.();
      } catch (err) {
        const code = err instanceof ApiError && err.detail?.code;
        if (code === "leases.payer_overlapping" || code === "leases.payer_issued_conflict") {
          errorEl.textContent = t(code);
        } else {
          errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        }
        errorEl.hidden = false;
      }
    });
  });

  return {
    open(lease, today) {
      currentLease = lease;
      propertyToday = today;
      editingPayer = null;
      closing = false;
      render();
      openDialog(dialogEl);
    },
    destroy() {
      teardown();
      dialogEl.remove();
    },
  };
}
