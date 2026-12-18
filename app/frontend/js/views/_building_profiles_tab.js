/**
 * Koinohrista v2 — Building Allocation Profiles Tab (Vanilla ES6+).
 * Supports country-filtered allocation methods, 1000‰ shares, metered consumption
 * (previous/current reading -> auto delta + rollover), and 1-click auto-fill helpers.
 * Keeps `data-guide-id` strictly in main DOM (never inside `<dialog>`).
 */

import {
  ApiError,
  createAllocationProfile,
  updateAllocationProfile,
  withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import {
  closeDialog,
  createEl,
  openDialog,
  setChildren,
  setupDialog,
  showToast,
} from "../core/ui_primitives.js";
import { formatDecimalDisplay, parseDecimalInput } from "../utils.js";
import {
  MILLS_TOLERANCE,
  TARGET_MILLS,
  buildProfileCard,
  computeAutoFillValues,
  computeMeterDelta,
  getAllowedMethods,
  methodLabel,
  renderProfileSharesTable,
} from "./_building_profiles_helpers.js";

function createProfileModalController({ dialogHost, detail, onSaved }) {
  let editingProfile = null;
  let shareControls = new Map();

  const titleEl = createEl("h2", { id: "profile-modal-title" });
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    "data-dialog-close": true,
    "aria-label": t("actions.close"),
    text: "×",
  });
  const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const bodyEl = createEl("div", { className: "dialog-body stack" });
  const cancelBtn = createEl("button", {
    type: "button",
    className: "btn btn-secondary",
    "data-dialog-close": true,
    text: t("actions.cancel"),
  });
  const saveBtn = createEl("button", {
    type: "submit",
    className: "btn btn-primary",
    text: t("actions.save"),
  });

  const formEl = /** @type {HTMLFormElement} */ (
    createEl("form", { id: "allocation-profile-form", novalidate: true }, [
      bodyEl,
      createEl("div", { className: "dialog-footer" }, [cancelBtn, saveBtn]),
    ])
  );

  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl(
      "dialog",
      { id: "allocation-profile-modal", "aria-labelledby": "profile-modal-title" },
      [createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]), formEl],
    )
  );
  dialogHost.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop: true });

  let nameInput = null;
  let methodSelect = null;
  let closedPctInput = null;
  let defaultCheckbox = null;
  let sumBadgeEl = null;
  let tableContainerEl = null;
  let autoFillBarEl = null;

  function showError(msg) {
    errorEl.textContent = msg || "";
    errorEl.hidden = !msg;
  }
  function updateLiveSum() {
    if (!sumBadgeEl) {
      return;
    }
    const lang = getLanguage();
    const method = methodSelect?.value || "per_mill";
    let sum = 0;

    for (const ctrl of shareControls.values()) {
      if (method === "metered") {
        const prevParsed = parseDecimalInput(ctrl.prevInput?.value || "");
        const currParsed = parseDecimalInput(ctrl.currInput?.value || "");
        const rollParsed = parseDecimalInput(ctrl.rollInput?.value || "");
        const delta = computeMeterDelta(
          prevParsed !== null ? Number(prevParsed) : 0,
          currParsed !== null ? Number(currParsed) : null,
          rollParsed !== null ? Number(rollParsed) : null,
        );
        if (ctrl.deltaOutput) {
          ctrl.deltaOutput.textContent = delta !== null
            ? formatDecimalDisplay(delta, lang, { decimals: 2 })
            : "—";
        }
        if (delta !== null) {
          sum += delta;
        }
      } else {
        const parsed = parseDecimalInput(ctrl.shareInput?.value || "");
        if (parsed !== null) {
          sum += Number(parsed);
        }
      }
    }

    const formatted = formatDecimalDisplay(sum, lang, { decimals: 2 });
    if (method === "per_mill") {
      const isBalanced = Math.abs(sum - TARGET_MILLS) <= MILLS_TOLERANCE;
      sumBadgeEl.className = isBalanced ? "badge badge-success num" : "badge badge-warning num";
      sumBadgeEl.textContent = t("profiles.live_sum_mills", {
        sum: formatted,
        target: formatDecimalDisplay(TARGET_MILLS, lang, { decimals: 0 }),
      });
    } else if (method === "metered") {
      sumBadgeEl.className = "badge badge-info num";
      sumBadgeEl.textContent = t("profiles.live_sum_metered", { sum: formatted });
    } else {
      sumBadgeEl.className = "badge badge-info num";
      sumBadgeEl.textContent = t("profiles.live_sum_generic", { sum: formatted });
    }
  }

  function renderSharesTable(profile) {
    shareControls = renderProfileSharesTable({
      tableContainerEl,
      autoFillBarEl,
      detail,
      profile,
      method: methodSelect?.value || "per_mill",
      onInputChange: updateLiveSum,
    });
    updateLiveSum();
  }

  function applyAutoFill(source) {
    const lang = getLanguage();
    const method = methodSelect?.value || "per_mill";
    if (method === "metered") {
      return;
    }
    const apartments = Array.isArray(detail.apartments) ? detail.apartments : [];
    const values = computeAutoFillValues(apartments, source, method === "per_mill");
    apartments.forEach((apt, idx) => {
      const ctrl = shareControls.get(apt.public_uuid);
      if (ctrl?.shareInput) {
        ctrl.shareInput.value = formatDecimalDisplay(values[idx], lang, { decimals: 2 });
      }
    });
    updateLiveSum();
  }

  function renderFormFields(profile) {
    const lang = getLanguage();
    const allowedMethods = getAllowedMethods(detail);
    const currentMethod = profile?.allocation_method === "submeter"
      ? "metered"
      : (profile?.allocation_method || allowedMethods[0] || "per_mill");
    const methodOptions = allowedMethods.includes(currentMethod)
      ? allowedMethods
      : [currentMethod, ...allowedMethods];

    nameInput = /** @type {HTMLInputElement} */ (
      createEl("input", {
        type: "text",
        id: "profile-name-input",
        required: true,
        maxlength: "150",
        value: profile?.name || "",
        placeholder: t("profiles.name_placeholder"),
      })
    );

    methodSelect = /** @type {HTMLSelectElement} */ (
      createEl(
        "select",
        { id: "profile-method-select", onChange: () => renderSharesTable(profile) },
        methodOptions.map((m) =>
          createEl("option", { value: m, selected: currentMethod === m, text: methodLabel(m) }),
        ),
      )
    );

    closedPctInput = /** @type {HTMLInputElement} */ (
      createEl("input", {
        type: "text",
        id: "profile-closed-pct-input",
        inputmode: "decimal",
        value: formatDecimalDisplay(profile?.closed_unit_owner_pct ?? 100, lang, { decimals: 2 }),
      })
    );

    defaultCheckbox = /** @type {HTMLInputElement} */ (
      createEl("input", {
        type: "checkbox",
        id: "profile-default-checkbox",
        checked: Boolean(profile?.is_default),
      })
    );

    sumBadgeEl = createEl("output", { id: "profile-shares-sum", className: "badge badge-neutral num" });

    const apartments = Array.isArray(detail.apartments) ? detail.apartments : [];
    const fillSources = ["per_sqm", "per_occupant", "equal"].filter(
      (s) => allowedMethods.includes(s) || s === "equal",
    );
    autoFillBarEl = createEl("div", { className: "cluster" }, [
      createEl("span", { className: "text-xs text-secondary", text: t("profiles.autofill_label") }),
      ...fillSources.map((src) =>
        createEl("button", {
          type: "button",
          className: "btn btn-ghost btn-sm",
          text: t(`profiles.autofill_${src}`),
          onClick: () => applyAutoFill(src),
        }),
      ),
    ]);

    tableContainerEl = createEl("div", { className: "data-table-wrap" });

    const sharesSection =
      apartments.length > 0
        ? createEl("div", { className: "stack" }, [
          createEl("div", { className: "cluster", style: { justifyContent: "space-between" } }, [
            createEl("span", { className: "text-sm", text: t("profiles.shares_title") }),
            sumBadgeEl,
          ]),
          autoFillBarEl,
          tableContainerEl,
        ])
        : createEl("p", { className: "text-sm text-secondary", text: t("profiles.no_apartments_hint") });

    setChildren(bodyEl, [
      errorEl,
      createEl("div", { className: "field" }, [
        createEl("label", { for: "profile-name-input", text: t("profiles.name_label") }),
        nameInput,
      ]),
      createEl("div", { className: "form-grid-2" }, [
        createEl("div", { className: "field" }, [
          createEl("label", { for: "profile-method-select", text: t("profiles.method_label") }),
          methodSelect,
        ]),
        createEl("div", { className: "field" }, [
          createEl("label", { for: "profile-closed-pct-input", text: t("profiles.closed_pct_label") }),
          closedPctInput,
        ]),
      ]),
      createEl("label", { className: "checkbox-field", for: "profile-default-checkbox" }, [
        defaultCheckbox,
        createEl("span", { text: t("profiles.is_default_label") }),
      ]),
      sharesSection,
    ]);
    if (apartments.length > 0) {
      renderSharesTable(profile);
    }
  }

  formEl.addEventListener("submit", async (event) => {
    event.preventDefault();
    showError("");

    const name = nameInput?.value.trim() || "";
    if (!name) {
      showError(t("profiles.name_required"));
      return;
    }

    const closedPctStr = parseDecimalInput(closedPctInput?.value || "");
    if (closedPctStr === null || Number(closedPctStr) < 0 || Number(closedPctStr) > 100) {
      showError(t("profiles.invalid_closed_pct"));
      return;
    }

    const method = methodSelect?.value || "per_mill";
    const shares = [];
    let sum = 0;

    for (const [apartmentUuid, ctrl] of shareControls.entries()) {
      if (method === "metered") {
        const prevStr = parseDecimalInput(ctrl.prevInput?.value || "0");
        const currStr = parseDecimalInput(ctrl.currInput?.value || "");
        const rollRaw = (ctrl.rollInput?.value || "").trim();
        const rollStr = rollRaw ? parseDecimalInput(rollRaw) : null;
        if (prevStr === null || currStr === null || (rollRaw && rollStr === null)) {
          showError(t("profiles.invalid_meter_reading"));
          return;
        }
        const delta = computeMeterDelta(
          Number(prevStr),
          Number(currStr),
          rollStr !== null ? Number(rollStr) : null,
        );
        if (delta === null) {
          showError(t("profiles.invalid_meter_reading"));
          return;
        }
        sum += delta;
        shares.push({
          apartment_uuid: apartmentUuid,
          previous_reading: prevStr,
          current_reading: currStr,
          rollover_max: rollStr,
        });
      } else {
        const parsed = parseDecimalInput(ctrl.shareInput?.value || "");
        if (parsed === null || Number(parsed) < 0) {
          showError(t("profiles.invalid_share_value"));
          return;
        }
        sum += Number(parsed);
        shares.push({ apartment_uuid: apartmentUuid, share_value: parsed });
      }
    }

    if (method === "per_mill" && shares.length > 0 && Math.abs(sum - TARGET_MILLS) > MILLS_TOLERANCE) {
      showError(t("profiles.sum_must_be_1000"));
      return;
    }

    const payload = {
      name,
      allocation_method: method,
      closed_unit_owner_pct: closedPctStr,
      is_default: Boolean(defaultCheckbox?.checked),
      shares,
    };

    await withButtonLock(saveBtn, async () => {
      try {
        if (editingProfile) {
          await updateAllocationProfile(detail.building_uuid, editingProfile.public_uuid, payload);
          showToast(t("profiles.updated_toast"), { variant: "success" });
        } else {
          await createAllocationProfile(detail.building_uuid, payload);
          showToast(t("profiles.created_toast"), { variant: "success" });
        }
        closeDialog(dialogEl, "saved");
        await onSaved?.();
      } catch (err) {
        showError(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"));
      }
    });
  });

  return {
    open(profile = null) {
      editingProfile = profile;
      titleEl.textContent = profile ? t("profiles.edit_title") : t("profiles.create_title");
      showError("");
      renderFormFields(profile);
      openDialog(dialogEl);
    },
    destroy() {
      teardown();
      dialogEl.remove();
    },
  };
}
export function renderProfilesTab({ host, detail, canEdit, dialogHost, onRefresh }) {
  const lang = getLanguage();
  const modalCtrl = canEdit
    ? createProfileModalController({ dialogHost, detail, onSaved: onRefresh })
    : null;

  const profiles = Array.isArray(detail.allocation_profiles) ? detail.allocation_profiles : [];

  const headerEl = createEl("div", { className: "card-header" }, [
    createEl("div", {}, [
      createEl("h2", { text: t("profiles.tab_title") }),
      createEl("p", { className: "text-sm text-secondary", text: t("profiles.tab_subtitle") }),
    ]),
    canEdit
      ? createEl("button", {
        type: "button",
        className: "btn btn-primary",
        "data-guide-id": "building-add-profile",
        text: t("profiles.add_btn"),
        onClick: () => modalCtrl?.open(null),
      })
      : null,
  ]);

  const listNodes =
    profiles.length === 0
      ? [createEl("p", { className: "text-secondary", text: t("profiles.empty") })]
      : profiles.map((prof) =>
          buildProfileCard({
            prof,
            buildingUuid: detail.building_uuid,
            lang,
            canEdit,
            onEdit: (p) => modalCtrl?.open(p),
            onRefresh,
          }),
        );

  setChildren(host, [
    createEl("section", { className: "card stack", "data-guide-id": "building-profiles-section" }, [
      headerEl,
      ...listNodes,
    ]),
  ]);

  return () => {
    modalCtrl?.destroy();
  };
}
