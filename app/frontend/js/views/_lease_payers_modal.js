/**
 * Koinohrista v2 — Native `<dialog>` Modal for Lease Payers (Roommates / Third-Party Payers).
 * Supports listing, adding, editing, and deleting LeasePayer records with `inputmode="decimal"`.
 * Keeps `data-guide-id` strictly outside `<dialog>`.
 */

import {
  ApiError,
  createLeasePayer,
  deleteLeasePayer,
  updateLeasePayer,
  withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { formatDecimalDisplay, parseDecimalInput } from "../utils.js";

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
  let editingPayer = null;
  let refs = null;

  function render() {
    const lang = getLanguage();
    errorEl.hidden = true;
    const payers = Array.isArray(currentLease?.payers) ? currentLease.payers : [];

    const payerRows = payers.map((p) =>
      createEl("div", { className: "card row", style: { justifyContent: "space-between", alignItems: "center" } }, [
        createEl("div", {}, [
          createEl("strong", { text: p.payer_name }),
          createEl("div", {
            className: "text-xs text-secondary",
            text: `${t(`leases.payer_role_${p.payer_role}`)} · ${t(`leases.charge_${p.charge_category}`)} · ${formatDecimalDisplay(p.split_value, lang, { decimals: 2 })}${p.split_type === "percentage" ? "%" : ""} · ${t("leases.grace_days_short", { days: p.grace_days })}`,
          }),
        ]),
        createEl("div", { className: "cluster" }, [
          createEl("button", {
            type: "button",
            className: "btn btn-secondary btn-sm",
            text: t("actions.edit"),
            onClick: () => {
              editingPayer = p;
              render();
            },
          }),
          createEl("button", {
            type: "button",
            className: "btn btn-danger btn-sm",
            text: t("actions.delete"),
            onClick: async () => {
              try {
                await deleteLeasePayer(currentLease.public_uuid, p.public_uuid);
                currentLease = { ...currentLease, payers: payers.filter((x) => x.public_uuid !== p.public_uuid) };
                if (editingPayer?.public_uuid === p.public_uuid) editingPayer = null;
                showToast(t("leases.payer_deleted_toast"), { variant: "success" });
                render();
                await onSaved?.();
              } catch (err) {
                errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
                errorEl.hidden = false;
              }
            },
          }),
        ]),
      ]),
    );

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
    const splitValInput = makeDecimalInput("payer-split-value", editingPayer?.split_value ?? "50");
    const graceInput = makeDecimalInput("payer-grace-days", editingPayer?.grace_days ?? 0, { decimals: 0 });
    refs = { nameInput, roleSelect, catSelect, splitTypeSelect, splitValInput, graceInput };

    const formHeading = createEl("h3", {
      style: { marginBlockEnd: "0" },
      text: editingPayer ? t("leases.edit_payer_title") : t("leases.add_payer_title"),
    });
    setChildren(bodyHost, [
      errorEl,
      createEl("p", { className: "text-sm text-secondary", text: `${currentLease.apartment_name} — ${currentLease.tenant_name}` }),
      ...(payerRows.length > 0 ? payerRows : [createEl("p", { className: "text-sm text-secondary", text: t("leases.no_payers") })]),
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
    ]);
  }

  formEl.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!currentLease || !refs) return;
    errorEl.hidden = true;
    const fullName = refs.nameInput.value.trim();
    const splitVal = parseNonNegDecimal(refs.splitValInput.value, { required: true });
    const grace = parseNonNegDecimal(refs.graceInput.value, { required: false, integer: true });
    const graceDays = grace.value ?? 0;
    if (!fullName || splitVal.error || grace.error || graceDays > 90) {
      errorEl.textContent = t("leases.validation_error");
      errorEl.hidden = false;
      return;
    }

    const payload = {
      full_name: fullName,
      payer_role: refs.roleSelect.value,
      charge_category: refs.catSelect.value,
      split_type: refs.splitTypeSelect.value,
      split_value: splitVal.value,
      grace_days: graceDays,
    };

    await withButtonLock(saveBtn, async () => {
      try {
        if (editingPayer) {
          await updateLeasePayer(currentLease.public_uuid, editingPayer.public_uuid, payload);
          showToast(t("leases.payer_updated_toast"), { variant: "success" });
        } else {
          await createLeasePayer(currentLease.public_uuid, payload);
          showToast(t("leases.payer_added_toast"), { variant: "success" });
        }
        closeDialog(dialogEl);
        await onSaved?.();
      } catch (err) {
        errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        errorEl.hidden = false;
      }
    });
  });

  return {
    open(lease) {
      currentLease = lease;
      editingPayer = null;
      render();
      openDialog(dialogEl);
    },
    destroy() {
      teardown();
      dialogEl.remove();
    },
  };
}
