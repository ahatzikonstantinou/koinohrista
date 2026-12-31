/**
 * Koinohrista v2 — Native `<dialog>` Modals for Apartment & UnitOwner CRUD.
 * Supports country-aware property identifiers (e.g. KAEK/ATAK for GR), utility meters,
 * decimal input parsing, and step-up IBAN verification.
 * Keeps `data-guide-id` strictly outside `<dialog>`.
 */

import {
  ApiError,
  createApartment,
  deleteApartment,
  updateApartment,
  withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { formatDecimalDisplay, parseDecimalInput } from "../utils.js";

export { createOwnerCrudDialog } from "./_unit_owner_modal.js";

function makeField(id, labelText, inputEl) {
  return createEl("div", { className: "field" }, [
    createEl("label", { for: id, text: labelText }),
    inputEl,
  ]);
}

function makeDecimalInput(id, initialVal, { disabled = false, decimals = 2, placeholder = "" } = {}) {
  const lang = getLanguage();
  const textVal =
    initialVal !== null && initialVal !== undefined && initialVal !== ""
      ? formatDecimalDisplay(initialVal, lang, { decimals })
      : "";
  return createEl("input", {
    type: "text",
    id,
    inputmode: "decimal",
    disabled,
    value: textVal,
    placeholder,
  });
}

function parseOptionalNonNegDecimal(raw, { integer = false } = {}) {
  const trimmed = String(raw || "").trim();
  if (!trimmed) {
    return { empty: true, value: null };
  }
  const parsed = parseDecimalInput(trimmed);
  if (parsed === null) {
    return { empty: false, error: true };
  }
  const num = Number(parsed);
  if (!Number.isFinite(num) || num < 0) {
    return { empty: false, error: true };
  }
  if (integer && !Number.isInteger(num)) {
    return { empty: false, error: true };
  }
  return { empty: false, value: integer ? num : parsed };
}

/**
 * Create an Apartment Create/Edit `<dialog>` controller.
 *
 * @param {{ hostContainer: HTMLElement, onSaved: (res?: { deleted?: boolean }) => Promise<void> | void }} opts
 */
export function createApartmentCrudDialog({ hostContainer, onSaved }) {
  const titleEl = createEl("h2", { id: "apt-crud-modal-title", text: t("unit_crud.add_title") });
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    "data-dialog-close": true,
    "aria-label": t("actions.close"),
    text: "×",
  });
  const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const bodyHost = createEl("div", { className: "dialog-body stack" });
  const deleteBtn = createEl("button", { type: "button", className: "btn btn-danger", text: t("actions.delete"), hidden: true });
  const saveBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("actions.save") });

  const formEl = createEl("form", { id: "apartment-crud-form", novalidate: true }, [
    bodyHost,
    createEl("div", { className: "dialog-footer" }, [
      deleteBtn,
      createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true, text: t("actions.cancel") }),
      saveBtn,
    ]),
  ]);

  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id: "apartment-crud-modal", "aria-labelledby": "apt-crud-modal-title" }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      formEl,
    ])
  );
  hostContainer.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop: true });

  let ctx = null;

  function renderForm() {
    const { apartment, countryCode, canEditBuildingFields, canViewOwnershipFields, canEditOwnershipFields } = ctx;
    const isEdit = Boolean(apartment);
    const bldDisabled = !canEditBuildingFields;
    const showOwnershipFields = canViewOwnershipFields || canEditOwnershipFields;
    const ownDisabled = !canEditOwnershipFields;
    const canSave = canEditBuildingFields || canEditOwnershipFields;
    const ids = apartment?.property_identifiers || {};

    titleEl.textContent = t(!isEdit ? "unit_crud.add_title" : canSave ? "unit_crud.edit_title" : "unit_crud.view_apartment");
    saveBtn.hidden = !canSave;
    saveBtn.disabled = !canSave;
    deleteBtn.hidden = !(isEdit && canEditBuildingFields);
    errorEl.hidden = true;

    const nameInput = createEl("input", {
      type: "text",
      id: "apt-crud-name",
      required: true,
      maxlength: "120",
      disabled: bldDisabled,
      value: apartment?.apartment_name || "",
      placeholder: t("unit_crud.name_placeholder"),
    });
    const floorInput = createEl("input", {
      type: "text",
      id: "apt-crud-floor",
      maxlength: "32",
      disabled: bldDisabled,
      value: apartment?.floor || "",
    });
    const sqmInput = makeDecimalInput("apt-crud-sqm", apartment?.sqm, { disabled: bldDisabled, decimals: 2 });
    const occInput = showOwnershipFields
      ? makeDecimalInput("apt-crud-occupants", apartment?.occupant_count ?? 1, { disabled: ownDisabled, decimals: 0 })
      : null;

    const isGr = (countryCode || "GR").toUpperCase() === "GR";
    const kaekInput = showOwnershipFields && isGr
      ? createEl("input", { type: "text", id: "apt-crud-kaek", maxlength: "12", disabled: ownDisabled, value: ids.kaek || "" })
      : null;
    const atakInput = showOwnershipFields && isGr
      ? createEl("input", { type: "text", id: "apt-crud-atak", maxlength: "11", disabled: ownDisabled, value: ids.atak || "" })
      : null;
    const propNumInput = showOwnershipFields
      ? createEl("input", {
          type: "text",
          id: "apt-crud-prop-num",
          maxlength: "64",
          disabled: ownDisabled,
          value: ids.property_number || "",
        })
      : null;

    const idFields = showOwnershipFields
      ? isGr
        ? [
            makeField("apt-crud-kaek", t("unit_crud.id_kaek"), kaekInput),
            makeField("apt-crud-atak", t("unit_crud.id_atak"), atakInput),
            makeField("apt-crud-prop-num", t("unit_crud.id_property_number"), propNumInput),
          ]
        : [makeField("apt-crud-prop-num", t("unit_crud.id_property_number"), propNumInput)]
      : [];

    const sqmRow = showOwnershipFields
      ? createEl("div", { className: "form-grid-2" }, [
          makeField("apt-crud-sqm", t("unit_crud.sqm_label"), sqmInput),
          makeField("apt-crud-occupants", t("unit_crud.occupants_label"), occInput),
        ])
      : makeField("apt-crud-sqm", t("unit_crud.sqm_label"), sqmInput);

    const bodyNodes = [
      errorEl,
      createEl("div", { className: "form-grid-2" }, [
        makeField("apt-crud-name", t("unit_crud.name_label"), nameInput),
        makeField("apt-crud-floor", t("unit_crud.floor_label"), floorInput),
      ]),
      sqmRow,
    ];
    if (idFields.length > 0) {
      bodyNodes.push(createEl("div", { className: "form-grid-3" }, idFields));
    }
    setChildren(bodyHost, bodyNodes);

    ctx.collect = canSave ? () => {
      const payload = {};

      if (canEditOwnershipFields) {
        const occParsed = parseOptionalNonNegDecimal(occInput.value, { integer: true });
        if (occParsed.error || occParsed.empty) {
          return { error: t("unit_crud.invalid_number") };
        }

        const nextIds = { ...(apartment?.property_identifiers || {}) };
        if (isGr) {
          if (kaekInput.value.trim()) nextIds.kaek = kaekInput.value.trim();
          else delete nextIds.kaek;
          if (atakInput.value.trim()) nextIds.atak = atakInput.value.trim();
          else delete nextIds.atak;
        }
        if (propNumInput.value.trim()) nextIds.property_number = propNumInput.value.trim();
        else delete nextIds.property_number;

        payload.occupant_count = occParsed.value;
        payload.property_identifiers = nextIds;
      }

      if (canEditBuildingFields) {
        const cleanName = nameInput.value.trim();
        if (!cleanName) {
          return { error: t("unit_crud.name_required") };
        }
        const sqmParsed = parseOptionalNonNegDecimal(sqmInput.value);
        if (sqmParsed.error) {
          return { error: t("unit_crud.invalid_number") };
        }
        payload.name = cleanName;
        payload.floor = floorInput.value.trim() || null;
        payload.sqm = sqmParsed.empty ? null : sqmParsed.value;
      }

      return { payload };
    } : null;
  }

  formEl.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!ctx?.collect) {
      return;
    }
    errorEl.hidden = true;
    const { error, payload } = ctx.collect();
    if (error) {
      errorEl.textContent = error;
      errorEl.hidden = false;
      return;
    }
    await withButtonLock(saveBtn, async () => {
      try {
        if (ctx.apartment) {
          await updateApartment(ctx.buildingUuid, ctx.apartment.apartment_uuid, payload);
          showToast(t("unit_crud.updated_toast"), { variant: "success" });
        } else {
          await createApartment(ctx.buildingUuid, payload);
          showToast(t("unit_crud.created_toast"), { variant: "success" });
        }
        closeDialog(dialogEl, "saved");
        await onSaved?.({ deleted: false });
      } catch (err) {
        errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        errorEl.hidden = false;
      }
    });
  });

  deleteBtn.addEventListener("click", async () => {
    if (!ctx?.apartment || !globalThis.confirm(t("unit_crud.delete_confirm"))) {
      return;
    }
    await withButtonLock(deleteBtn, async () => {
      try {
        await deleteApartment(ctx.buildingUuid, ctx.apartment.apartment_uuid);
        showToast(t("unit_crud.deleted_toast"), { variant: "success" });
        closeDialog(dialogEl, "deleted");
        await onSaved?.({ deleted: true });
      } catch (err) {
        errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        errorEl.hidden = false;
      }
    });
  });

  return {
    openCreate({ buildingUuid, countryCode = "GR", canEditOwnershipFields = false }, returnFocusTo = null) {
      ctx = { buildingUuid, countryCode, apartment: null, canEditBuildingFields: true, canEditOwnershipFields: Boolean(canEditOwnershipFields), collect: null };
      renderForm();
      openDialog(dialogEl, { closeOnBackdrop: true, returnFocusTo });
    },
    openEdit({ buildingUuid, countryCode = "GR", apartment, canEditBuildingFields, canViewOwnershipFields, canEditOwnershipFields }, returnFocusTo = null) {
      ctx = { buildingUuid, countryCode, apartment, canEditBuildingFields, canViewOwnershipFields, canEditOwnershipFields, collect: null };
      renderForm();
      openDialog(dialogEl, { closeOnBackdrop: true, returnFocusTo });
    },
    destroy() {
      teardown();
      dialogEl.remove();
    },
  };
}
