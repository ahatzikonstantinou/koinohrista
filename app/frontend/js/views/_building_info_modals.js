/**
 * Koinohrista v2 — Building Info Form & Step-Up IBAN / New Building Modals (`<dialog>`).
 * Keeps `data-guide-id` strictly outside `<dialog>` modals.
 */

import {
  ApiError, createBuilding, discoverBuildingAddress, previewBuildingJurisdiction,
  redeemUnitJoinCode, requestBuildingLink, switchOrganization, withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { formatDecimalDisplay, parseDecimalInput } from "../utils.js";
import { mountUnitForm, unitFormField } from "./_unit_occupancy_modal.js";

export { createIbanStepUpDialog } from "./_building_iban_modal.js";
export { createReserveFundEntryDialog } from "./_building_reserve_modal.js";

function jurisdictionSummary(jurisdiction) {
  const { country_code, subdivision, locality, base_currency, time_zone } = jurisdiction;
  const area = [country_code, subdivision, locality].filter(Boolean).join(" / ");
  return t("building.jurisdiction_summary", { area, currency: base_currency, zone: time_zone });
}

function buildJurisdictionFields({ initial, prefix, cityInput, postalInput }) {
  const summary = createEl("p", { className: "text-sm", role: "status" });
  if (initial) {
    summary.textContent = jurisdictionSummary(initial);
    return { element: summary, collect: () => ({}) };
  }

  const country = createEl("select", { id: `${prefix}-country` });
  const exception = createEl("details", { hidden: true }, [
    createEl("summary", { text: t("building.country_exception") }),
    createEl("div", { className: "field" }, [
      createEl("label", { for: country.id, text: t("building.country_label") }),
      country,
    ]),
  ]);
  const choice = createEl("select", { id: `${prefix}-jurisdiction-choice`, required: true });
  const choiceField = createEl("div", { className: "field", hidden: true }, [
    createEl("label", { for: choice.id, text: t("building.jurisdiction_choice") }),
    choice,
  ]);
  let choices = [];
  let preview = null;
  let pending = null;
  let controller;
  let timer;

  function selection() {
    return choices[Number.parseInt(choice.value, 10)] || {};
  }

  async function refresh() {
    globalThis.clearTimeout(timer);
    controller?.abort();
    const request = new AbortController();
    controller = request;
    preview = null;
    const countryCode = country.value;
    const payload = {
      city: cityInput.value.trim() || null,
      postal_code: postalInput.value.trim() || null,
      ...(countryCode ? { country_code: countryCode } : {}),
      ...selection(),
    };
    summary.textContent = t("building.jurisdiction_loading");
    try {
      const result = await previewBuildingJurisdiction(payload, { signal: request.signal });
      if (request.signal.aborted) return;
      const countries = result.exception_countries;
      setChildren(country, [
        createEl("option", { value: "", text: t("building.organization_country") }),
        ...countries.map((code) => createEl("option", { value: code, text: code })),
      ]);
      exception.hidden = countries.length === 0;
      country.value = countries.includes(countryCode) ? countryCode : "";
      if (result.choices.length) {
        choices = result.choices;
        setChildren(choice, [
          createEl("option", { value: "", text: t("building.jurisdiction_choose"), selected: true }),
          ...choices.map(({ subdivision, locality }, index) => createEl("option", {
            value: String(index),
            text: [subdivision, locality].filter(Boolean).join(" / "),
          })),
        ]);
        choiceField.hidden = false;
      }
      preview = result.jurisdiction;
      summary.textContent = preview ? jurisdictionSummary(preview) : t("building.jurisdiction_required");
    } catch (err) {
      if (request.signal.aborted) return;
      summary.textContent = err instanceof ApiError && !err.isValidationError
        ? err.userMessage
        : t("building.jurisdiction_invalid");
    }
  }

  function scheduleRefresh() {
    controller?.abort();
    globalThis.clearTimeout(timer);
    preview = null;
    pending = null;
    choices = [];
    setChildren(choice, []);
    choiceField.hidden = true;
    summary.textContent = t("building.jurisdiction_loading");
    timer = globalThis.setTimeout(() => { pending = refresh(); }, 250);
  }

  for (const input of [cityInput, postalInput]) input.addEventListener("input", scheduleRefresh);
  country.addEventListener("change", scheduleRefresh);
  choice.addEventListener("change", () => { pending = refresh(); });
  pending = refresh();
  return {
    element: createEl("div", { className: "stack" }, [summary, choiceField, exception]),
    refresh: scheduleRefresh,
    async collect() {
      const needsReview = country.value && !preview;
      if (!pending) pending = refresh();
      const submittedPreview = pending;
      await submittedPreview;
      if (submittedPreview !== pending) return { error: t("building.jurisdiction_loading") };
      if (!preview) {
        if (choiceField.hidden) pending = null;
        else choice.focus();
        return { error: summary.textContent };
      }
      if (needsReview) return { error: t("building.jurisdiction_review") };
      return {
        payload: {
          ...(country.value ? { country_code: country.value } : {}),
          ...selection(),
          expected_jurisdiction: preview,
        },
      };
    },
  };
}

export function dispatchBuildingContextRefresh(buildingUuid = null) {
  globalThis.window?.dispatchEvent(
    new globalThis.CustomEvent("buildingContextRefreshRequested", {
      detail: { buildingUuid },
    }),
  );
}

export function buildJoinByCodeButton(dialogHost, organizationUuid) {
  return createEl("button", {
    type: "button", className: "btn btn-secondary", text: t("unit_roles.join_by_code"),
    onClick: (event) => {
      const modal = mountUnitForm(dialogHost, t("unit_roles.join_by_code"), event.currentTarget);
      const code = createEl("input", { required: true, maxlength: 128, autocomplete: "off", spellcheck: "false" });
      modal.body.append(unitFormField(t("unit_roles.code"), code));
      modal.submit.textContent = t("unit_roles.join_by_code");
      let joined;
      modal.bindSave(async () => {
        joined ??= await redeemUnitJoinCode(code.value.trim());
        code.readOnly = true;
        if (joined.organization_uuid !== organizationUuid) await switchOrganization(joined.organization_uuid);
        showToast(t("unit_roles.joined"), { variant: "success" });
        closeDialog(modal.dialog, "saved");
        dispatchBuildingContextRefresh(joined.building_uuid);
      });
    },
  });
}

export async function createBuildingWithDiscovery(payload, dialogHost, trigger) {
  if (payload.address) {
    const { match_found, request_token } = await discoverBuildingAddress({
      address: payload.address, city: payload.city, postal_code: payload.postal_code,
      country_code: payload.expected_jurisdiction.country_code,
    });
    if (!dialogHost.isConnected) return {};
    if (match_found && request_token) {
      const choice = await new Promise((resolve) => {
        const modal = mountUnitForm(dialogHost, t("unit_roles.discovery_title"), trigger,
          () => resolve(modal.dialog.returnValue));
        const apartment = createEl("input", { required: true, maxlength: 120 });
        const independent = createEl("button", {
          type: "button", className: "btn btn-secondary", text: t("unit_roles.continue_creation"),
          onClick: () => closeDialog(modal.dialog, "independent"),
        });
        modal.body.append(
          createEl("p", { text: t("unit_roles.discovery_notice") }),
          unitFormField(t("unit_roles.apartment_label"), apartment),
          independent,
        );
        modal.submit.textContent = t("unit_roles.request_link");
        modal.bindSave(async () => {
          independent.disabled = true;
          try {
            await requestBuildingLink({ request_token, apartment_label: apartment.value.trim() });
            showToast(t("unit_roles.request_sent"), { variant: "success" });
            closeDialog(modal.dialog, "requested");
          } finally {
            independent.disabled = false;
          }
        });
      });
      if (choice !== "independent") return { requested: choice === "requested" };
    }
  }
  return { created: await createBuilding(payload) };
}

export function buildBuildingFormFields({ initial = null, readOnly = false, prefix = "bld" } = {}) {
  const lang = getLanguage();
  const hasOilInitial = Boolean(initial?.has_oil_tank);

  const nameInput = createEl("input", {
    type: "text",
    id: `${prefix}-name`,
    required: true,
    maxlength: "200",
    disabled: readOnly,
    value: initial?.name || "",
    placeholder: t("building.name_placeholder"),
  });
  const addressInput = createEl("input", {
    type: "text",
    id: `${prefix}-address`,
    maxlength: "300",
    disabled: readOnly,
    value: initial?.address || "",
  });
  const cityInput = createEl("input", {
    type: "text",
    id: `${prefix}-city`,
    maxlength: "120",
    disabled: readOnly,
    value: initial?.city || "",
  });
  const postalInput = createEl("input", {
    type: "text",
    id: `${prefix}-postal`,
    maxlength: "32",
    disabled: readOnly,
    value: initial?.postal_code || "",
  });
  const jurisdiction = buildJurisdictionFields({ initial, prefix, cityInput, postalInput });
  const correctionMode = createEl("select", { id: `${prefix}-correction`, disabled: readOnly },
    ["reissue", "carryover_adjustment"].map((mode) =>
      createEl("option", { value: mode, text: t(`unit_roles.correction_${mode}`) })));
  correctionMode.value = initial?.post_issue_correction_mode ?? "reissue";
  const hasOilCheckbox = createEl("input", {
    type: "checkbox",
    id: `${prefix}-has-oil`,
    disabled: readOnly,
    checked: hasOilInitial,
  });
  const decInput = (id, val, decimals = 1) =>
    createEl("input", {
      type: "text", id, inputmode: "decimal", disabled: readOnly || !hasOilInitial,
      value: val != null ? formatDecimalDisplay(val, lang, { decimals }) : "",
    });
  const lengthInput = decInput(`${prefix}-oil-length`, initial?.oil_tank_length_cm);
  const widthInput = decInput(`${prefix}-oil-width`, initial?.oil_tank_width_cm);

  const oilTankFieldsWrap = createEl("div", { className: "form-grid-2", hidden: !hasOilInitial }, [
    createEl("div", { className: "field" }, [createEl("label", { for: `${prefix}-oil-length`, text: t("building.oil_length_label") }), lengthInput]),
    createEl("div", { className: "field" }, [createEl("label", { for: `${prefix}-oil-width`, text: t("building.oil_width_label") }), widthInput]),
  ]);

  hasOilCheckbox.addEventListener("change", () => {
    const enabled = Boolean(hasOilCheckbox.checked);
    oilTankFieldsWrap.hidden = !enabled;
    for (const el of [lengthInput, widthInput]) el.disabled = readOnly || !enabled;
  });

  const gridEl = createEl("div", { className: "stack" }, [
    createEl("div", { className: "field" }, [
      createEl("label", { for: `${prefix}-name`, text: t("building.name_label") }),
      nameInput,
    ]),
    jurisdiction.element,
    unitFormField(t("unit_roles.correction_mode"), correctionMode),
    createEl("div", { className: "field" }, [
      createEl("label", { for: `${prefix}-address`, text: t("building.address_label") }),
      addressInput,
    ]),
    createEl("div", { className: "form-grid-2" }, [
      createEl("div", { className: "field" }, [
        createEl("label", { for: `${prefix}-city`, text: t("building.city_label") }),
        cityInput,
      ]),
      createEl("div", { className: "field" }, [
        createEl("label", { for: `${prefix}-postal`, text: t("building.postal_code_label") }),
        postalInput,
      ]),
    ]),
    createEl("label", { className: "checkbox-field", for: `${prefix}-has-oil` }, [
      hasOilCheckbox,
      createEl("span", { text: t("building.has_oil_tank_label") }),
    ]),
    oilTankFieldsWrap,
  ]);

  async function collectPayload() {
    const name = nameInput.value.trim();
    if (!name) {
      return { error: t("building.name_required") };
    }

    const hasOil = Boolean(hasOilCheckbox.checked);
    const parsePos = (el) => {
      const raw = el.value.trim();
      if (!hasOil || !raw) return { val: null, err: false };
      const parsed = parseDecimalInput(raw);
      return parsed === null || Number(parsed) <= 0 ? { val: null, err: true } : { val: parsed, err: false };
    };
    const [lenRes, widRes] = [lengthInput, widthInput].map(parsePos);
    if (lenRes.err || widRes.err) {
      return { error: t("building.invalid_number") };
    }

    const resolved = await jurisdiction.collect();
    if (resolved.error) return resolved;
    return {
      payload: {
        name,
        address: addressInput.value.trim() || null,
        city: cityInput.value.trim() || null,
        postal_code: postalInput.value.trim() || null,
        ...resolved.payload,
        post_issue_correction_mode: correctionMode.value,
        has_oil_tank: hasOil,
        oil_tank_length_cm: lenRes.val,
        oil_tank_width_cm: widRes.val,
      },
    };
  }

  function refreshJurisdictionOnError(error) {
    if (error instanceof ApiError && (error.isConflict || error.detail?.code === "building_jurisdiction_selection_required")) {
      jurisdiction.refresh?.();
    }
  }

  return { gridEl, collectPayload, refreshJurisdictionOnError };
}

export function createNewBuildingDialog({ dialogHost }) {
  const titleEl = createEl("h2", { id: "new-building-modal-title", text: t("building.create_new_title") });
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    "data-dialog-close": true,
    "aria-label": t("actions.close"),
    text: "×",
  });
  const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const fieldsHost = createEl("div", { className: "dialog-body stack" });
  const saveBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("actions.save") });

  let formController = null;
  const formEl = createEl("form", { id: "new-building-form", novalidate: true }, [
    fieldsHost,
    createEl("div", { className: "dialog-footer" }, [
      createEl("button", {
        type: "button",
        className: "btn btn-secondary",
        "data-dialog-close": true,
        text: t("actions.cancel"),
      }),
      saveBtn,
    ]),
  ]);

  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id: "new-building-modal", "aria-labelledby": "new-building-modal-title" }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      formEl,
    ])
  );
  dialogHost.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop: true });

  formEl.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!formController) {
      return;
    }
    errorEl.hidden = true;
    await withButtonLock(saveBtn, async () => {
      const { error, payload } = await formController.collectPayload();
      if (error) {
        errorEl.textContent = error;
        errorEl.hidden = false;
        return;
      }
      try {
        const { created, requested } = await createBuildingWithDiscovery(payload, dialogHost, saveBtn);
        if (!created) {
          if (requested) closeDialog(dialogEl, "requested");
          return;
        }
        showToast(t("building.created_toast"), { variant: "success" });
        closeDialog(dialogEl, "saved");
        dispatchBuildingContextRefresh(created.public_uuid);
      } catch (err) {
        formController.refreshJurisdictionOnError(err);
        errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        errorEl.hidden = false;
      }
    });
  });

  return {
    open() {
      errorEl.hidden = true;
      formController = buildBuildingFormFields({ prefix: "new-bld" });
      setChildren(fieldsHost, [errorEl, formController.gridEl]);
      openDialog(dialogEl);
    },
    destroy() {
      teardown();
      dialogEl.remove();
    },
  };
}
