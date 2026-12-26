import { ApiError, fetchPaymentProfiles, savePaymentProfiles } from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";

const PROFILE_KEY = "payment_profiles";
const label = (key, values) => t(`${PROFILE_KEY}.${key}`, values);

/**
 * Shared capability-aware entry point used by lease and unit views.
 * The reason stays visible when the actor can see a destination but cannot edit it.
 */
export function buildPaymentProfileAction({ targetUuid, canEdit = true, reason = null, onOpen }) {
  const button = createEl("button", {
    type: "button", className: "btn btn-secondary", text: label("title"),
    disabled: !canEdit, "aria-disabled": String(!canEdit),
    onClick: (event) => onOpen?.(targetUuid, event.currentTarget),
  });
  if (canEdit || !reason) return button;
  return createEl("div", { className: "stack", style: { gap: "var(--space-1)" } }, [
    button,
    createEl("span", { className: "text-xs text-secondary", text: reason }),
  ]);
}

function field(key, input) {
  input.id = `payment-profile-${key}`;
  return createEl("div", { className: "field" }, [
    createEl("label", { for: input.id, text: label(key) }), input,
  ]);
}

function checkbox(key, input) {
  return createEl("label", { className: "checkbox-field" }, [
    input, createEl("span", { text: label(key) }),
  ]);
}

function select(options) {
  return createEl("select", {}, options.map((value) =>
    createEl("option", { value, text: label(value) }),
  ));
}

function errorMessage(error) {
  if (!(error instanceof ApiError)) return t("errors.unknown_error");
  return typeof error.detail === "string" && error.detail.startsWith(`${PROFILE_KEY}.error_`)
    ? t(error.detail)
    : error.userMessage;
}

function imageBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",", 2)[1]);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

export function createPaymentProfilesDialog({ hostContainer }) {
  const title = createEl("h2", { id: "payment-profiles-title", text: label("title") });
  const body = createEl("div", { className: "dialog-body stack" });
  const dialog = createEl("dialog", { id: "payment-profiles", "aria-labelledby": title.id }, [
    createEl("div", { className: "dialog-header" }, [
      title,
      createEl("button", {
        type: "button", className: "btn btn-ghost", "data-dialog-close": true, text: t("actions.close"),
      }),
    ]),
    body,
  ]);
  hostContainer.appendChild(dialog);
  let controller;

  const teardown = setupDialog(dialog, {
    onClose: () => {
      if (!dialog.open) {
        controller?.abort();
        setChildren(body, []);
      }
    },
  });

  function render(target, signal, selection = {}) {
    const domain = select(target.allowed_domains);
    domain.value = selection.domain || target.allowed_domains[0];
    const currency = createEl("input", {
      value: selection.currency || target.currency, maxlength: "3", pattern: "[A-Z]{3}", required: true,
      spellcheck: false, autocapitalize: "characters",
    });
    const current = createEl("ul", { className: "stack", "aria-live": "polite" });
    const errorEl = createEl("p", { className: "alert alert-danger", role: "alert", hidden: true });
    const instructions = createEl("p", {
      text: target.iban_masked ? label("linked_account", { iban: target.iban_masked }) : label("error_iban_unavailable"),
    });
    const capabilityHint = createEl("p", {
      className: "alert alert-info", role: "status", hidden: target.can_edit,
      text: label("read_only_reason"),
    });
    const name = createEl("input", { maxlength: "200", required: true, autocomplete: "off" });
    const iban = createEl("input", {
      maxlength: "80", required: true, autocomplete: "off", spellcheck: false, autocapitalize: "characters",
    });
    const verified = createEl("input", { type: "checkbox", required: true });
    const method = select(["bank_transfer", "epc_sct"]);
    const irisMode = select(["keep", "replace", "remove"]);
    const irisFile = createEl("input", { type: "file", accept: "image/png,.png" });
    const irisVerified = createEl("input", { type: "checkbox" });
    const irisEvidence = createEl("div", { className: "stack" }, [
      createEl("p", { className: "text-sm text-secondary", text: label("iris_help") }),
      field("iris_png", irisFile), checkbox("iris_verified", irisVerified),
    ]);
    const irisFields = createEl("div", { className: "stack" }, [field("iris_mode", irisMode), irisEvidence]);
    const credential = createEl("input", target.requires_totp ? {
      type: "text", inputmode: "numeric", autocomplete: "one-time-code", maxlength: "16", required: true,
    } : { type: "password", autocomplete: "current-password", maxlength: "1024", required: true });
    const credentialField = field(target.requires_totp ? "totp_code" : "current_password", credential);
    const save = createEl("button", { type: "submit", className: "btn btn-primary", text: label("approve") });
    const revoke = createEl("button", { type: "button", className: "btn btn-secondary", text: label("revoke") });
    const bankFields = createEl("fieldset", { className: "stack" }, [
      createEl("legend", { text: label("bank_details") }),
      createEl("div", { className: "form-grid" }, [field("beneficiary_name", name), field("iban", iban)]),
      field("bank_method", method), checkbox("verified", verified), irisFields,
    ]);
    const actions = createEl("div", { className: "dialog-footer cluster" }, [revoke, save]);
    const form = createEl("form", { className: "stack" }, [
      errorEl, instructions, capabilityHint,
      createEl("div", { className: "form-grid" }, [field("domain", domain), field("currency", currency)]),
      current, bankFields, credentialField, actions,
    ]);
    setChildren(body, [form]);

    function updateIrisEvidence() {
      const upload = !irisFields.hidden && irisMode.value === "replace";
      irisEvidence.hidden = !upload;
      irisFile.disabled = irisVerified.disabled = !upload;
      irisFile.required = irisVerified.required = upload;
      if (!upload) {
        irisFile.value = "";
        irisVerified.checked = false;
      }
    }

    function updateSelection() {
      const domainProfiles = target.profiles.filter((item) => item.payment_domain === domain.value);
      const methods = domainProfiles.filter((item) => item.currency === currency.value);
      const bank = methods.find((item) => item.method !== "iris_static");
      const iris = methods.find((item) => item.method === "iris_static");
      const euro = currency.value === "EUR";
      setChildren(current, domainProfiles.length ? domainProfiles.map((item) => createEl("li", {
        text: label("approved_method", {
          method: label(item.method), beneficiary: item.beneficiary_name, currency: item.currency,
          date: new Intl.DateTimeFormat(getLanguage(), { dateStyle: "medium" }).format(new Date(item.approved_at)),
        }),
      })) : [createEl("li", { text: label("empty") })]);
      name.value = target.beneficiary_name || bank?.beneficiary_name || iris?.beneficiary_name || "";
      name.readOnly = Boolean(target.beneficiary_name);
      iban.value = "";
      credential.value = "";
      verified.checked = false;
      method.value = euro && bank?.method === "epc_sct" ? "epc_sct" : "bank_transfer";
      method.options[1].disabled = !euro;
      const canAddIris = target.iris_available && euro;
      irisFields.hidden = !canAddIris && !iris;
      irisMode.options[1].disabled = !canAddIris;
      irisMode.options[2].disabled = !iris;
      irisMode.value = iris && !canAddIris ? "remove" : "keep";
      updateIrisEvidence();
      const canApprove = target.can_edit && Boolean(target.iban_masked);
      bankFields.hidden = bankFields.disabled = !canApprove;
      save.hidden = !canApprove;
      revoke.hidden = !target.can_edit || methods.length === 0;
      credentialField.hidden = save.hidden && revoke.hidden;
      credential.disabled = credentialField.hidden;
      actions.hidden = credentialField.hidden;
      errorEl.hidden = true;
    }

    domain.addEventListener("change", updateSelection);
    currency.addEventListener("change", () => {
      currency.value = currency.value.trim().toUpperCase();
      updateSelection();
    });
    irisMode.addEventListener("change", updateIrisEvidence);
    updateSelection();

    async function submit(revoking) {
      const button = revoking ? revoke : save;
      const selectedDomain = domain.value;
      const selectedCurrency = currency.value;
      const file = irisMode.value === "replace" ? irisFile.files[0] : null;
      const payload = {
        payment_domain: selectedDomain, currency: selectedCurrency, approval: null,
        [target.requires_totp ? "totp_code" : "current_password"]: credential.value,
      };
      if (!revoking) {
        payload.approval = {
          beneficiary_name: name.value.trim(), iban: iban.value, verified: verified.checked,
          bank_method: method.value, iris_mode: irisMode.value, iris_verified: irisVerified.checked,
        };
      }
      errorEl.hidden = true;
      save.disabled = revoke.disabled = true;
      button.setAttribute("aria-busy", "true");
      try {
        // Re-read the destination immediately before step-up and approval. A changed
        // IBAN must never receive a profile based on the stale form state.
        const freshTarget = await fetchPaymentProfiles(target.target_uuid, { signal });
        if (signal.aborted) return;
        if (!freshTarget.can_edit || freshTarget.iban_masked !== target.iban_masked) {
          errorEl.textContent = label("destination_changed");
          errorEl.hidden = false;
          return;
        }
        if (!revoking && file) {
          if (file.size > target.max_iris_png_bytes) {
            errorEl.textContent = label("error_qr");
            errorEl.hidden = false;
            return;
          }
          payload.approval.iris_png = await imageBase64(file);
        }
        if (signal.aborted) return;
        const updated = await savePaymentProfiles(target.target_uuid, payload, { signal });
        if (signal.aborted) return;
        render(updated, signal, { domain: selectedDomain, currency: selectedCurrency });
        dialog.querySelector("#payment-profile-domain")?.focus();
        showToast(label(revoking ? "revoked" : "saved"), { variant: "success" });
      } catch (error) {
        if (signal.aborted) return;
        errorEl.textContent = errorMessage(error);
        errorEl.hidden = false;
      } finally {
        save.disabled = revoke.disabled = false;
        button.removeAttribute("aria-busy");
      }
    }

    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!save.hidden && !save.disabled) void submit(false);
    });
    revoke.addEventListener("click", () => {
      if (!currency.reportValidity() || !credential.reportValidity()) return;
      if (globalThis.confirm(label("confirm_revoke"))) void submit(true);
    });
  }

  return {
    async open(targetUuid, trigger) {
      controller?.abort();
      controller = new AbortController();
      const { signal } = controller;
      setChildren(body, [createEl("p", { role: "status", text: label("loading") })]);
      openDialog(dialog, { returnFocusTo: trigger });
      try {
        const target = await fetchPaymentProfiles(targetUuid, { signal });
        if (!signal.aborted) render(target, signal);
      } catch (error) {
        if (!signal.aborted) setChildren(body, [createEl("p", { role: "alert", text: errorMessage(error) })]);
      }
    },
    close() {
      closeDialog(dialog, "close");
    },
    destroy() {
      controller?.abort();
      closeDialog(dialog, "destroy");
      teardown();
      dialog.remove();
    },
  };
}
