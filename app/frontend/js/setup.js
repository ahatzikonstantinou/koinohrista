/**
 * Koinohrista v2 — First-Run Setup / Self-Registration shell (Vanilla ES6+).
 * Detects mode via GET /api/v2/auth/setup-status and submits to
 * first-run-setup or register, then redirects to the returned shell URL.
 */

import {
  fetchSetupStatus,
  submitFirstRunSetup,
  submitSelfRegister,
  withButtonLock,
} from "./core/api.js";
import { getLanguage, hydrateDom, setLanguage, t } from "./core/i18n.js";

const doc = globalThis.document;
const byId = (id) => doc.getElementById(id);

/** @type {"setup" | "register" | null} */
let mode = null;

function showError(message) {
  const box = byId("setup-error");
  box.textContent = message;
  box.hidden = !message;
}

function applyMode(next) {
  mode = next;
  const suffix = next === "setup" ? "setup" : "register";
  byId("setup-title").dataset.i18n = `onboarding.${suffix}_title`;
  byId("setup-subtitle").dataset.i18n = `onboarding.${suffix}_subtitle`;
  byId("setup-submit").dataset.i18n = `onboarding.submit_${suffix}`;
  byId("setup-form").hidden = false;
  hydrateDom(doc);
  doc.title = t(`onboarding.${suffix}_title`);
}

function buildPayload() {
  return {
    organization_name: byId("setup-organization").value.trim(),
    email: byId("setup-email").value.trim(),
    password: byId("setup-password").value,
    ui_language: byId("setup-language").value,
  };
}

function validate() {
  const form = byId("setup-form");
  if (!form.checkValidity()) {
    form.reportValidity();
    return false;
  }
  if (byId("setup-password").value !== byId("setup-password-confirm").value) {
    showError(t("onboarding.password_mismatch"));
    return false;
  }
  return true;
}

async function onSubmit(event) {
  event.preventDefault();
  showError("");
  if (!validate()) return;
  const submit = byId("setup-submit");
  await withButtonLock(submit, async () => {
    try {
      const payload = buildPayload();
      const res =
        mode === "setup"
          ? await submitFirstRunSetup(payload)
          : await submitSelfRegister(payload);
      showError("");
      submit.textContent = t("onboarding.success_redirect");
      globalThis.location.assign(res?.shell_url || "/");
    } catch (err) {
      showError(err?.userMessage || err?.message || t("onboarding.setup_unavailable"));
    }
  });
}

async function onLanguageChange() {
  await setLanguage(byId("setup-language").value, { hydrate: true });
  if (mode) doc.title = t(`onboarding.${mode === "setup" ? "setup" : "register"}_title`);
}

async function init() {
  await setLanguage(getLanguage(), { hydrate: true });
  byId("setup-language").value = getLanguage();
  byId("setup-language").addEventListener("change", onLanguageChange);
  byId("setup-form").addEventListener("submit", onSubmit);
  try {
    const status = await fetchSetupStatus();
    if (status?.setup_required) {
      applyMode("setup");
    } else if (status?.self_registration_enabled) {
      applyMode("register");
    } else {
      showError(t("onboarding.setup_unavailable"));
    }
  } catch (err) {
    showError(err?.userMessage || t("onboarding.setup_unavailable"));
  }
}

init();
