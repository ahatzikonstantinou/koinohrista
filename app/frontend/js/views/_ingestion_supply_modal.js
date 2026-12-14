/**
 * Koinohrista v2 — Country-Aware Supply Account Creation Modal (`<dialog>`).
 * Fetches `GET /api/v2/ingestion/connectors?building_id=...` on open so only
 * compatible connectors for the active building's country are offered (Zero Dead UI).
 * Keeps guide attributes strictly outside `<dialog>`.
 */

import { ApiError, createSupplyAccount, fetchBillConnectors, withButtonLock } from "../core/api.js";
import { t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import {
  CATEGORY_LABEL_KEYS,
  formatCategoryLabel,
  formatFieldLabel,
  formatProviderLabel,
} from "./_ingestion_supply_accounts.js";

const POLLING_INTERVAL_OPTIONS = [24, 48, 72];

const FIELD_INPUT_SPECS = {
  contract_number: { inputType: "text", inputmode: "numeric", maxlength: "12", required: true, placeholder: "123456789012" },
  am_prefix: { inputType: "text", inputmode: "numeric", maxlength: "7", required: true, placeholder: "1234567" },
  imap_host: { inputType: "text", required: true, placeholder: "imap.example.com" },
  imap_port: { inputType: "text", inputmode: "numeric", required: true, defaultValue: "993", placeholder: "993" },
  username: { inputType: "text", required: true, placeholder: "bills@example.com" },
  password: { inputType: "password", required: true, autocomplete: "new-password", placeholder: "••••••••" },
  folder: { inputType: "text", required: false, defaultValue: "INBOX", placeholder: "INBOX" },
  sender_filter: { inputType: "text", required: false, placeholder: "billing@provider.gr" },
  subject_filter: { inputType: "text", required: false, placeholder: "" },
  unseen_only: { inputType: "checkbox", required: false, defaultChecked: false },
};

/**
 * Create a native `<dialog>` controller for connecting a country-aware utility supply account.
 * @param {{ hostContainer: HTMLElement }} opts
 */
export function createSupplyAccountModalController({ hostContainer }) {
  let activeContext = null;
  let activeOnCreated = null;
  let connectors = [];
  let selectedProviderCode = "";
  let fieldRefs = {};
  let loadController = null;
  let destroyed = false;

  const titleEl = createEl("h2", { id: "supply-modal-title", text: t("ingestion.supply_modal_title") });
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    "data-dialog-close": true,
    "aria-label": t("actions.close"),
    text: "×",
  });
  const countryBadgeEl = createEl("span", { className: "badge badge-info" });
  const errorAlertEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const bodyHostEl = createEl("div", { className: "dialog-body stack" });
  const cancelBtn = createEl("button", {
    type: "button",
    className: "btn btn-secondary",
    "data-dialog-close": true,
    text: t("actions.cancel"),
  });
  const saveBtn = createEl("button", {
    type: "submit",
    className: "btn btn-primary",
    text: t("ingestion.supply_save_action"),
  });

  let scopeSelectEl = null;
  let providerSelectEl = null;
  let categorySelectEl = null;
  let intervalSelectEl = null;
  let pollingCheckboxEl = null;
  let dynamicFieldsHost = null;

  const formEl = /** @type {HTMLFormElement} */ (
    createEl("form", { id: "supply-account-form", novalidate: true }, [
      bodyHostEl,
      createEl("div", { className: "dialog-footer" }, [cancelBtn, saveBtn]),
    ])
  );

  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl(
      "dialog",
      { id: "supply-account-modal", "aria-labelledby": "supply-modal-title" },
      [createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]), formEl],
    )
  );
  hostContainer.appendChild(dialogEl);

  const teardownDialog = setupDialog(dialogEl, {
    closeOnBackdrop: true,
    onClose: () => loadController?.abort(),
  });

  function showError(msg) {
    errorAlertEl.textContent = msg || "";
    errorAlertEl.hidden = !msg;
  }

  function renderDynamicConfigFields() {
    if (!dynamicFieldsHost) {
      return;
    }
    const connector = connectors.find((c) => c.provider_code === selectedProviderCode);
    const fields = Array.isArray(connector?.config_fields) ? connector.config_fields : [];
    fieldRefs = {};

    const nodes = fields.map((fieldName) => {
      const spec = FIELD_INPUT_SPECS[fieldName] || { inputType: "text", required: true };
      const inputId = `supply-cfg-${fieldName}`;
      if (spec.inputType === "checkbox") {
        const inputEl = /** @type {HTMLInputElement} */ (
          createEl("input", { type: "checkbox", id: inputId, checked: Boolean(spec.defaultChecked) })
        );
        fieldRefs[fieldName] = { type: "checkbox", el: inputEl, required: false };
        return createEl("label", { className: "checkbox-field", for: inputId }, [
          inputEl,
          createEl("span", { text: formatFieldLabel(fieldName) }),
        ]);
      }

      const inputEl = /** @type {HTMLInputElement} */ (
        createEl("input", {
          type: spec.inputType || "text",
          id: inputId,
          inputmode: spec.inputmode || null,
          maxlength: spec.maxlength || null,
          autocomplete: spec.autocomplete || "off",
          placeholder: spec.placeholder || "",
          value: spec.defaultValue || "",
          required: Boolean(spec.required),
        })
      );
      fieldRefs[fieldName] = { type: spec.inputType || "text", el: inputEl, required: Boolean(spec.required) };
      return createEl("div", { className: "field", style: { marginBlockEnd: "0" } }, [
        createEl("label", { for: inputId, text: formatFieldLabel(fieldName) }),
        inputEl,
      ]);
    });

    setChildren(dynamicFieldsHost, nodes);
  }

  function renderFormBody(resolvedCountry) {
    const countryLabel = resolvedCountry || activeContext?.country_code || "GR";
    countryBadgeEl.textContent = t("ingestion.supply_modal_country_label", { country: countryLabel });

    if (connectors.length === 0) {
      saveBtn.disabled = true;
      setChildren(bodyHostEl, [
        createEl("div", { className: "cluster" }, [countryBadgeEl]),
        createEl("div", { className: "alert alert-info", text: t("ingestion.supply_no_connectors") }),
      ]);
      return;
    }

    saveBtn.disabled = false;
    if (!connectors.some((c) => c.provider_code === selectedProviderCode)) {
      selectedProviderCode = connectors[0].provider_code;
    }
    const activeConnector = connectors.find((c) => c.provider_code === selectedProviderCode) || connectors[0];

    const targets = Array.isArray(activeContext?.upload_targets) ? activeContext.upload_targets : [];
    scopeSelectEl = /** @type {HTMLSelectElement} */ (
      createEl(
        "select",
        { id: "supply-modal-scope", disabled: targets.length <= 1 },
        targets.map((tgt) => {
          const typeLabel = tgt.scope_type === "apartment" ? t("ingestion.scope_apartment") : t("ingestion.scope_building");
          return createEl("option", { value: `${tgt.scope_type}:${tgt.scope_uuid}`, text: `${typeLabel}: ${tgt.label}` });
        }),
      )
    );
    if (activeContext?.default_scope_type && activeContext?.default_scope_uuid) {
      scopeSelectEl.value = `${activeContext.default_scope_type}:${activeContext.default_scope_uuid}`;
    }

    providerSelectEl = /** @type {HTMLSelectElement} */ (
      createEl(
        "select",
        {
          id: "supply-modal-provider",
          onChange: (ev) => {
            selectedProviderCode = ev.target.value;
            const nextConn = connectors.find((c) => c.provider_code === selectedProviderCode);
            if (nextConn && categorySelectEl) {
              categorySelectEl.value = nextConn.default_supply_category || "general";
            }
            showError("");
            renderDynamicConfigFields();
          },
        },
        connectors.map((c) => createEl("option", { value: c.provider_code, text: formatProviderLabel(c.provider_code) })),
      )
    );
    providerSelectEl.value = selectedProviderCode;

    categorySelectEl = /** @type {HTMLSelectElement} */ (
      createEl(
        "select",
        { id: "supply-modal-category" },
        Object.keys(CATEGORY_LABEL_KEYS).map((cat) => createEl("option", { value: cat, text: formatCategoryLabel(cat) })),
      )
    );
    categorySelectEl.value = activeConnector.default_supply_category || "general";

    intervalSelectEl = /** @type {HTMLSelectElement} */ (
      createEl(
        "select",
        { id: "supply-modal-interval" },
        POLLING_INTERVAL_OPTIONS.map((hrs) =>
          createEl("option", { value: String(hrs), text: t("ingestion.supply_interval_hours", { hours: hrs }) }),
        ),
      )
    );
    intervalSelectEl.value = "24";

    pollingCheckboxEl = /** @type {HTMLInputElement} */ (
      createEl("input", { type: "checkbox", id: "supply-modal-polling-enabled", checked: true })
    );
    dynamicFieldsHost = createEl("div", { className: "stack" });
    renderDynamicConfigFields();

    setChildren(bodyHostEl, [
      createEl("div", { className: "cluster" }, [countryBadgeEl]),
      errorAlertEl,
      targets.length > 0
        ? createEl("div", { className: "field", style: { marginBlockEnd: "0" } }, [
            createEl("label", { for: "supply-modal-scope", text: t("ingestion.target_scope_label") }),
            scopeSelectEl,
          ])
        : null,
      createEl("div", { className: "field", style: { marginBlockEnd: "0" } }, [
        createEl("label", { for: "supply-modal-provider", text: t("ingestion.supply_provider_label") }),
        providerSelectEl,
      ]),
      createEl("div", { className: "supply-modal-grid" }, [
        createEl("div", { className: "field" }, [
          createEl("label", { for: "supply-modal-category", text: t("ingestion.supply_category_label") }),
          categorySelectEl,
        ]),
        createEl("div", { className: "field" }, [
          createEl("label", { for: "supply-modal-interval", text: t("ingestion.supply_interval_label") }),
          intervalSelectEl,
        ]),
      ]),
      dynamicFieldsHost,
      createEl("label", { className: "checkbox-field", for: "supply-modal-polling-enabled" }, [
        pollingCheckboxEl,
        createEl("span", { text: t("ingestion.supply_polling_enabled_label") }),
      ]),
    ]);
  }

  formEl.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    showError("");
    if (!selectedProviderCode || connectors.length === 0) {
      showError(t("ingestion.supply_error_no_connector"));
      return;
    }

    const targets = Array.isArray(activeContext?.upload_targets) ? activeContext.upload_targets : [];
    const scopeParts = String(scopeSelectEl?.value || "").split(":");
    const scopeType = scopeParts[0] || targets[0]?.scope_type || "building";
    const scopeUuid = scopeParts[1] || targets[0]?.scope_uuid || activeContext?.building_uuid;

    const config = {};
    for (const [fieldName, meta] of Object.entries(fieldRefs)) {
      if (meta.type === "checkbox") {
        config[fieldName] = Boolean(meta.el.checked);
        continue;
      }
      const rawVal = meta.type === "password" ? meta.el.value : String(meta.el.value || "").trim();
      if (meta.required && !rawVal) {
        showError(t("ingestion.supply_error_required_field", { field: formatFieldLabel(fieldName) }));
        meta.el.focus();
        return;
      }
      if (!rawVal) {
        continue;
      }
      if (fieldName === "imap_port") {
        if (!/^\d+$/.test(rawVal)) {
          showError(t("ingestion.supply_error_invalid_port"));
          meta.el.focus();
          return;
        }
        const portNum = Number.parseInt(rawVal, 10);
        if (portNum < 1 || portNum > 65535) {
          showError(t("ingestion.supply_error_invalid_port"));
          meta.el.focus();
          return;
        }
        config[fieldName] = portNum;
      } else {
        config[fieldName] = rawVal;
      }
    }

    const payload = {
      scope_type: scopeType,
      scope_uuid: scopeUuid,
      provider_code: selectedProviderCode,
      supply_category: categorySelectEl?.value || "general",
      polling_enabled: Boolean(pollingCheckboxEl?.checked),
      polling_interval_hours: Number.parseInt(intervalSelectEl?.value || "24", 10) || 24,
      config,
    };

    await withButtonLock(saveBtn, async () => {
      try {
        await createSupplyAccount(payload);
        closeDialog(dialogEl, "saved");
        showToast(t("ingestion.supply_create_success"), { variant: "success" });
        await activeOnCreated?.();
      } catch (err) {
        const msg =
          err instanceof ApiError && err.detail && typeof err.detail === "string" && err.status === 422
            ? err.detail
            : err instanceof ApiError
              ? err.userMessage
              : t("errors.unknown_error");
        showError(msg);
      }
    });
  });

  async function open({ context, triggerBtn, onCreated }) {
    if (destroyed || !context?.building_uuid) {
      return;
    }
    activeContext = context;
    activeOnCreated = onCreated || null;
    connectors = [];
    selectedProviderCode = "";
    showError("");
    saveBtn.disabled = true;

    setChildren(bodyHostEl, [
      createEl("p", { className: "text-sm text-secondary", text: t("ingestion.supply_modal_loading") }),
      createEl("div", { className: "skeleton skeleton-line", "aria-hidden": "true" }),
      createEl("div", { className: "skeleton skeleton-line", "aria-hidden": "true" }),
    ]);
    openDialog(dialogEl, { returnFocusTo: triggerBtn });

    loadController?.abort();
    const controller = new AbortController();
    loadController = controller;
    try {
      const resp = await fetchBillConnectors({ buildingId: context.building_uuid }, { signal: controller.signal });
      if (destroyed || controller.signal.aborted) {
        return;
      }
      connectors = Array.isArray(resp?.items) ? resp.items : [];
      renderFormBody(resp?.country_code || context.country_code);
    } catch (err) {
      if (destroyed || (err instanceof ApiError && (err.isAborted || err.isAuthError))) {
        return;
      }
      showError(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"));
      setChildren(bodyHostEl, [errorAlertEl]);
    }
  }

  function rerenderLocale() {
    titleEl.textContent = t("ingestion.supply_modal_title");
    closeBtn.setAttribute("aria-label", t("actions.close"));
    cancelBtn.textContent = t("actions.cancel");
    saveBtn.textContent = t("ingestion.supply_save_action");
    if (dialogEl.open && activeContext) {
      renderFormBody(activeContext.country_code);
    }
  }

  function destroy() {
    destroyed = true;
    loadController?.abort();
    closeDialog(dialogEl);
    teardownDialog();
    dialogEl.remove();
  }

  return { open, rerenderLocale, destroy };
}