/**
 * Koinohrista v2 — Building Step-Up IBAN & Unified Payment Profile Modal (`<dialog>`).
 * Keeps `data-guide-id` strictly outside `<dialog>` modals.
 */

import { ApiError, savePaymentProfiles, updateBuilding, withButtonLock } from "../core/api.js";
import { t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setupDialog, showToast } from "../core/ui_primitives.js";

export function createIbanStepUpDialog({ dialogHost, detail, onSaved }) {
  const titleEl = createEl("h2", { id: "iban-modal-title", text: t("building.iban_modal_title") });
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    "data-dialog-close": true,
    "aria-label": t("actions.close"),
    text: "×",
  });
  const requiresTotp = Boolean(detail?.requires_totp);
  const currency = detail?.base_currency || "EUR";
  const euro = currency === "EUR";
  const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const ibanInput = createEl("input", {
    type: "text",
    id: "iban-new-input",
    maxlength: "64",
    autocomplete: "off",
    spellcheck: false,
    autocapitalize: "characters",
  });
  const beneficiaryInput = createEl("input", {
    type: "text",
    id: "iban-beneficiary-input",
    maxlength: "200",
    required: true,
    autocomplete: "off",
    value: detail?.name || "",
  });
  const methodSelect = createEl("select", { id: "iban-method-select" }, [
    createEl("option", { value: "bank_transfer", text: t("payment_profiles.bank_transfer") }),
    createEl("option", { value: "epc_sct", text: t("payment_profiles.epc_sct"), disabled: !euro }),
  ]);
  methodSelect.value = euro ? "epc_sct" : "bank_transfer";
  const totpInput = requiresTotp ? createEl("input", {
    type: "text",
    id: "iban-totp-input",
    inputmode: "numeric",
    maxlength: "16",
    autocomplete: "one-time-code",
  }) : null;
  const pwdInput = createEl("input", {
    type: "password",
    id: "iban-pwd-input",
    maxlength: "256",
    autocomplete: "current-password",
  });
  const saveBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("actions.save") });

  const authFields = requiresTotp
    ? createEl("div", { className: "form-grid-2" }, [
        createEl("div", { className: "field" }, [
          createEl("label", { for: "iban-totp-input", text: t("building.totp_code_label") }),
          totpInput,
        ]),
        createEl("div", { className: "field" }, [
          createEl("label", { for: "iban-pwd-input", text: t("building.current_password_label") }),
          pwdInput,
        ]),
      ])
    : createEl("div", { className: "field" }, [
        createEl("label", { for: "iban-pwd-input", text: t("building.current_password_label") }),
        pwdInput,
      ]);

  const formEl = createEl("form", { id: "iban-stepup-form", autocomplete: "off", novalidate: true }, [
    createEl("div", { className: "dialog-body stack" }, [
      errorEl,
      createEl("p", {
        className: "text-xs text-secondary",
        text: t(requiresTotp ? "building.iban_stepup_hint_totp" : "building.iban_stepup_hint_password"),
      }),
      createEl("div", { className: "field" }, [
        createEl("label", { for: "iban-new-input", text: t("building.iban_new_label") }),
        ibanInput,
      ]),
      createEl("div", { className: "form-grid-2" }, [
        createEl("div", { className: "field" }, [
          createEl("label", { for: "iban-beneficiary-input", text: t("payment_profiles.beneficiary_name") }),
          beneficiaryInput,
        ]),
        createEl("div", { className: "field" }, [
          createEl("label", { for: "iban-method-select", text: t("payment_profiles.bank_method") }),
          methodSelect,
        ]),
      ]),
      authFields,
    ]),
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
    createEl("dialog", { id: "building-iban-modal", "aria-labelledby": "iban-modal-title" }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      formEl,
    ])
  );
  dialogHost.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop: true });

  formEl.addEventListener("submit", async (event) => {
    event.preventDefault();
    errorEl.hidden = true;
    const iban = ibanInput.value.trim() || null;
    if (!iban) {
      errorEl.textContent = t("building.iban_required");
      errorEl.hidden = false;
      return;
    }
    const beneficiaryName = beneficiaryInput.value.trim();
    if (!beneficiaryName) {
      errorEl.textContent = t("building.beneficiary_required");
      errorEl.hidden = false;
      return;
    }
    const totp = requiresTotp ? (totpInput.value.trim() || null) : null;
    const pwd = pwdInput.value || null;
    if (!totp && !pwd) {
      errorEl.textContent = t(requiresTotp ? "building.stepup_required" : "building.password_required");
      errorEl.hidden = false;
      return;
    }

    await withButtonLock(saveBtn, async () => {
      try {
        await updateBuilding(detail.building_uuid, {
          iban,
          totp_code: totp,
          current_password: pwd,
        });
        await savePaymentProfiles(detail.building_uuid, {
          payment_domain: "common_charges",
          currency,
          apply_to_all_domains: true,
          approval: {
            beneficiary_name: beneficiaryName,
            iban,
            verified: true,
            bank_method: methodSelect.value || "bank_transfer",
            iris_mode: "keep",
            iris_verified: false,
          },
          ...(totp ? { totp_code: totp } : {}),
          ...(pwd ? { current_password: pwd } : {}),
        });
        showToast(t("building.iban_updated"), { variant: "success" });
        closeDialog(dialogEl, "saved");
        await onSaved?.();
      } catch (err) {
        errorEl.textContent = err instanceof ApiError ? err.userMessage : t("errors.unknown_error");
        errorEl.hidden = false;
      }
    });
  });

  return {
    open() {
      errorEl.hidden = true;
      ibanInput.value = detail?.iban_full || "";
      beneficiaryInput.value = detail?.name || "";
      methodSelect.value = euro ? "epc_sct" : "bank_transfer";
      if (totpInput) totpInput.value = "";
      pwdInput.value = "";
      openDialog(dialogEl);
    },
    destroy() {
      teardown();
      dialogEl.remove();
    },
  };
}
