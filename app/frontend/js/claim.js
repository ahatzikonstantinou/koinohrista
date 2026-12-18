/**
 * Koinohrista v2 — Invite-to-Claim shell (Vanilla ES6+).
 * Reads the invite token from the query string (fallback: manual field),
 * sets the new password via POST /api/v2/auth/claim-invite and redirects.
 */

import { claimInvite, withButtonLock } from "./core/api.js";
import { getLanguage, setLanguage, t } from "./core/i18n.js";

const doc = globalThis.document;
const byId = (id) => doc.getElementById(id);

function showError(message) {
  const box = byId("claim-error");
  box.textContent = message;
  box.hidden = !message;
}

function readToken() {
  const params = new URLSearchParams(globalThis.location.search);
  return (params.get("token") || "").trim();
}

function currentToken() {
  return byId("claim-token").value.trim();
}

function validate() {
  const form = byId("claim-form");
  if (!currentToken()) {
    showError(t("onboarding.claim_token_missing"));
    byId("claim-token-field").hidden = false;
    byId("claim-token").focus();
    return false;
  }
  if (!form.checkValidity()) {
    form.reportValidity();
    return false;
  }
  if (byId("claim-password").value !== byId("claim-password-confirm").value) {
    showError(t("onboarding.password_mismatch"));
    return false;
  }
  return true;
}

async function onSubmit(event) {
  event.preventDefault();
  showError("");
  if (!validate()) return;
  const submit = byId("claim-submit");
  await withButtonLock(submit, async () => {
    try {
      const res = await claimInvite({
        token: currentToken(),
        password: byId("claim-password").value,
      });
      submit.textContent = t("onboarding.success_redirect");
      globalThis.location.assign(res?.shell_url || "/");
    } catch (err) {
      showError(err?.userMessage || err?.message || t("onboarding.claim_invalid"));
    }
  });
}

async function init() {
  await setLanguage(getLanguage(), { hydrate: true });
  byId("claim-language").value = getLanguage();
  byId("claim-language").addEventListener("change", () =>
    setLanguage(byId("claim-language").value, { hydrate: true }),
  );
  byId("claim-form").addEventListener("submit", onSubmit);

  const token = readToken();
  byId("claim-token").value = token;
  if (!token) {
    byId("claim-token-field").hidden = false;
    showError(t("onboarding.claim_token_missing"));
  } else {
    // Drop the one-time token from the address bar / history.
    globalThis.history.replaceState(null, "", globalThis.location.pathname);
  }
}

init();
